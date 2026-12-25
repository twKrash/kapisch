"""The recovery view: per task, whether a retry is possible and what comes next.

Derived from persisted records only, never authority. It states "eligible, subject
to preflight": live Git, adapter capability and occupancy stay admission checks.
The first matching row of the WS-5 design table wins; ``retry_task`` admits exactly
the tasks this view marks eligible (and applies the live checks on top).
"""

from __future__ import annotations

from typing import Any

from ._multi_task_attempts import MAX_ATTEMPTS, RETRYABLE_STATUSES, inputs_compatible
from ._multi_task_carry_forward import (
    checkpoint_current,
    checkpoint_rejected,
    reuse_assessment,
)
from ._multi_task_review_flow import (
    REVIEW_GATE_REQUIRED,
    dependent_claimed,
    directed_fix,
)
from ._multi_task_review_gate import (
    REVIEW_FAILED,
    REVIEW_INCONCLUSIVE,
    REVIEW_MISSING,
    REVIEW_NOT_INDEPENDENT,
    REVIEW_OVERRIDE_REQUIRED,
)
from ._multi_task_snapshot import Snapshot, head_tasks
from ._multi_task_status import (
    REUSE_NOT_ASSESSED,
    authority_reasons,
    current_superseded,
    flow_reasons,
    gate_entries,
    open_effects,
    report_is_current,
    task_review_blockers,
)
from ._multi_task_store import Attempt, Stored, TaskRecords, slot_number

# Blockers (``retry_blocker``). A readiness blocker is the existing diagnostic text.
CLOSED = "closed"
OPEN_CLAIM = "open_claim"
UNCERTAIN_EFFECT = "uncertain_effect"
REMOVED = "removed"
NOT_RETRYABLE = "not_retryable"
CANCELLED = "cancelled"
EXHAUSTED = "exhausted"
AUTHORITY = "authority"
INPUTS_CHANGED = "inputs_changed"
ASSESSMENT = "assessment"
AWAITING_REVIEW = "review_missing"
AWAITING_OVERRIDE = "review_override_required"
AWAITING_GATE = "review_gate_required"
DIRECTION_REQUIRED = "review_remediation_required"
DEPENDENT_CLAIMED = "review_dependent_claimed"

# Next actions (``next_action``); ``None`` means retry recovery adds nothing.
ADAPTER_RESULT = "adapter_result"
RESOLVE_EFFECT = "resolve_effect"
REPLACE_TASK = "replace_task"
REMOVE_TASK = "remove_task"
REASSESS_OR_DECIDE = "reassess_or_decide"
PUBLISH_REPORT_AND_GATE = "publish_report_and_gate"
PUBLISH_GATE = "publish_gate"
RETRY_TASK = "retry_task"
RECORD_REVIEW = "record_review_report"


def _view(eligible: bool, blocker: str | None, action: str | None) -> dict[str, Any]:
    return {"retry_eligible": eligible, "retry_blocker": blocker, "next_action": action}


def _assessment_action(snap: Snapshot) -> str:
    """Published gates are immutable: a gate that exists for the report cannot be
    amended, so only a current report that is not yet gated takes a gate alone."""
    report, gate = snap.latest_report, snap.latest_gate
    if report is None or not report_is_current(snap, report):
        return PUBLISH_REPORT_AND_GATE
    if gate is None or slot_number(gate) != slot_number(report):
        return PUBLISH_GATE
    return PUBLISH_REPORT_AND_GATE


def _attempt_end(records: TaskRecords, status: str) -> dict[str, Any] | None:
    """Rows 6 to 8: the latest attempt ended in a way that forbids another."""
    if status == "cancelled":
        return _view(False, CANCELLED, REPLACE_TASK)
    if status not in RETRYABLE_STATUSES:
        return _view(False, NOT_RETRYABLE, None)
    if len(records.attempts) >= MAX_ATTEMPTS:
        return _view(False, EXHAUSTED, REMOVE_TASK)
    return None


def _readiness_action(
    snap: Snapshot, head: Stored, task: dict[str, Any], reasons: list[str]
) -> str | None:
    """Row 11: a rejected dependency reuse needs a human; a missing one, a gate."""
    state = reuse_assessment(snap.history, gate_entries(snap), task["depends_on"], head)
    if state == "incompatible":
        return REPLACE_TASK
    if state == "missing" or any(
        reason.startswith(REUSE_NOT_ASSESSED) for reason in reasons
    ):
        return _assessment_action(snap)
    return None


def _authority_view(
    snap: Snapshot,
    records: TaskRecords,
    tip: Attempt,
    head: Stored,
    task: dict[str, Any],
) -> dict[str, Any]:
    """Rows 9 to 13, in order: authority, inputs, readiness, then the checkpoint."""
    if authority_reasons(snap, head, task):
        return _view(False, AUTHORITY, REASSESS_OR_DECIDE)
    if not inputs_compatible(snap.history.revisions, records.attempts, head):
        return _view(False, INPUTS_CHANGED, REPLACE_TASK)
    if reasons := flow_reasons(snap, head_tasks(snap), task["task_id"], head):
        return _view(False, reasons[0], _readiness_action(snap, head, task, reasons))
    if checkpoint_rejected(snap.history, snap.latest_gate, tip, head):
        return _view(False, ASSESSMENT, REPLACE_TASK)
    if not checkpoint_current(snap.history, snap.latest_gate, tip, head):
        return _view(False, ASSESSMENT, _assessment_action(snap))
    return _view(True, None, RETRY_TASK)


def _fix_view(
    snap: Snapshot, records: TaskRecords, tip: Attempt, rejected: bool
) -> tuple[bool, dict[str, Any] | None]:
    """Whether a rejected result or a directed fix decides the view; a ``None``
    view leaves the fix to the ordinary retry rows."""
    task_id = tip.claim.record["task_id"]
    directed = directed_fix(snap.history, tip, current_superseded(snap))
    if not (directed or rejected):
        return False, None
    claimed = dependent_claimed(snap.history, task_id)
    exhausted = len(records.attempts) >= MAX_ATTEMPTS
    # An old direction cannot be used here, and a gate can still accept the result.
    if not rejected and (claimed or exhausted):
        return False, None
    if claimed:
        return True, _view(False, DEPENDENT_CLAIMED, REASSESS_OR_DECIDE)
    if exhausted:
        return True, _view(False, EXHAUSTED, REMOVE_TASK)
    if not directed:
        return True, _view(False, DIRECTION_REQUIRED, REASSESS_OR_DECIDE)
    return True, None


def _review_view(
    snap: Snapshot, records: TaskRecords, head: Stored, task: dict[str, Any]
) -> dict[str, Any] | None:
    """A succeeded result whose required review is not yet accepted."""
    tip = records.tip
    assert tip is not None and tip.result is not None
    task_id = task["task_id"]
    if not task_review_blockers(snap, task_id):
        return None
    # The latest gate only says a step is pending; which step is what the next
    # gate would find, without that gate's citations.
    fresh = task_review_blockers(snap, task_id, new_gate=True) or []
    found = {blocker for _, blocker in fresh}
    # An inconclusive review needs another review, unless no gate can accept the result.
    out_of_scope = bool(tip.result.record.get("scope_violations"))
    rejected = REVIEW_FAILED in found or (out_of_scope and REVIEW_INCONCLUSIVE in found)
    decided, view = _fix_view(snap, records, tip, rejected)
    if decided:
        return view or _authority_view(snap, records, tip, head, task)
    # No gate can accept an out-of-scope result, so no review step helps it.
    if out_of_scope:
        return None
    if found & {REVIEW_MISSING, REVIEW_NOT_INDEPENDENT, REVIEW_INCONCLUSIVE}:
        return _view(False, AWAITING_REVIEW, RECORD_REVIEW)
    if REVIEW_OVERRIDE_REQUIRED in found:
        return _view(False, AWAITING_OVERRIDE, REASSESS_OR_DECIDE)
    if REVIEW_GATE_REQUIRED in found:
        return _view(False, AWAITING_GATE, _assessment_action(snap))
    return None


def recovery_view(snap: Snapshot, task_id: str) -> dict[str, Any]:
    if snap.closed:
        return _view(False, CLOSED, None)
    records = snap.history.tasks.get(task_id)
    if records is None or records.tip is None:
        return _view(False, None, None)  # not a retry: first-claim readiness applies
    tip = records.tip
    if tip.result is None:
        return _view(False, OPEN_CLAIM, ADAPTER_RESULT)
    # Before every other row: removal, success, cancellation or exhaustion settles nothing.
    if open_effects(snap, tip):
        return _view(False, UNCERTAIN_EFFECT, RESOLVE_EFFECT)
    head, task = snap.head, head_tasks(snap).get(task_id)
    if head is None or task is None:
        return _view(False, REMOVED, None)
    if pending := _review_view(snap, records, head, task):
        return pending
    ended = _attempt_end(records, tip.result.record["status"])
    return ended or _authority_view(snap, records, tip, head, task)
