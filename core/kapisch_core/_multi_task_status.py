"""Derived task and Run state: the one readiness rule and the Outcome predicate.

Status and ``claim_task`` share ``readiness_reasons``; status and ``aggregation``
share ``completion_failure`` (conditions 1-8 of spec §4.7). Nothing here writes.
"""

from __future__ import annotations

from typing import Any

from . import _multi_task_effects
from ._multi_task_attempt_view import attempt_entry
from ._multi_task_attempts import claimed_task
from ._multi_task_carry_forward import reuse_current
from ._multi_task_effects import releases, reported_effects
from ._multi_task_review_flow import (
    ancestor_review_reasons,
    latest_result,
    lens_blockers,
    lens_evidence,
)
from ._multi_task_schema import issue_lineage
from ._multi_task_snapshot import Snapshot, ever_task_ids, head_tasks
from ._multi_task_store import CLOSED, Attempt, Stored, TaskRecords, slot_number
from ._task_artifacts import ContractError
from ._task_supersession import (
    _validate_decision_eligibility,
    _validate_supersession_graph,
)

NOT_IN_HEAD = "task is not in the head WorkOrder"
NOT_IN_SCOPE = "task is not in scope"
ALREADY_CLAIMED = "task already claimed"
PREDECESSOR_NOT_ELIGIBLE = "predecessor is not eligible"
PREDECESSOR_UNRESOLVED = "predecessor has an unresolved remote effect"
REUSE_NOT_ASSESSED = "predecessor result needs a current reuse assessment"
RUN_WIDE_ISSUE = "latest gate lists a run-wide issue"
ISSUE_AFFECTS = "latest gate lists an issue affecting"
NO_COMPLETION = "latest gate does not declare completion"
GATE_NOT_LATEST_REPORT = "latest gate does not judge the latest report"
REPORT_NOT_CURRENT = "latest report is not current"
CLAIM_WITHOUT_RESULT = "claim has no result"
CLAIM_FOR_UNPUBLISHED_TASK = "claim belongs to a task that was never published"
HEAD_TASK_NOT_ELIGIBLE = "head task is not eligible"
GATE_HAS_ISSUES = "latest gate lists open issues"
DECISION_SET_STALE = "gate decision set differs from the current decisions"
NEWER_APPLICABILITY = "an applicability record is newer than the head WorkOrder's"

_COMPARED = (
    "status",
    "in_head",
    "claim_ref",
    "claim_digest",
    "result_ref",
    "result_digest",
)


def persisted_status(records: TaskRecords | None) -> str:
    tip = records.tip if records else None
    if tip is None:
        return "not_started"
    return "missing" if tip.result is None else tip.result.record["status"]


def gate_entries(snap: Snapshot) -> dict[str, dict[str, Any]]:
    gate = snap.latest_gate
    return {} if gate is None else {t["task_id"]: t for t in gate.record["tasks"]}


def effect_releases(
    snap: Snapshot, attempt: Attempt | None
) -> list[dict[str, str] | None]:
    """Per effect the attempt reports, the evidence that releases it now."""
    if attempt is None or not reported_effects(attempt.result):
        return []
    return releases(attempt, snap.history.decisions, current_superseded(snap))


def current_superseded(snap: Snapshot) -> set[str]:
    """Every decision id the Run's decisions supersede now."""
    return _validate_supersession_graph(
        snap.run.state, snap.run.directory, snap.history.decisions
    )


def open_effects(snap: Snapshot, attempt: Attempt | None) -> list[dict[str, str]]:
    """The reported effects nothing releases; an attempt without any is settled."""
    found = effect_releases(snap, attempt)
    if attempt is None or not found:
        return []
    effects = reported_effects(attempt.result)
    return [effect for effect, release in zip(effects, found) if release is None]


def _dependency_reasons(
    snap: Snapshot, dependencies: list[str], head: Stored
) -> list[str]:
    entries = gate_entries(snap)
    reasons = []
    for dependency in dependencies:
        entry = entries.get(dependency, {})
        if entry.get("eligibility") != "eligible":
            reasons.append(f"{PREDECESSOR_NOT_ELIGIBLE}: {dependency}")
        # Its authorization can be superseded after the gate accepted the result.
        elif open_effects(snap, snap.history.tasks[dependency].tip):
            reasons.append(f"{PREDECESSOR_UNRESOLVED}: {dependency}")
        elif not reuse_current(entry, snap.history, head):
            reasons.append(f"{REUSE_NOT_ASSESSED}: {dependency}")
    return reasons


def _decision_reason(snap: Snapshot, head: Stored) -> str | None:
    """The supersession diagnostic for the head decision, if it is superseded."""
    try:
        _validate_decision_eligibility(
            snap.run.state,
            snap.run.directory,
            head.record["decision_id"],
            snap.history.decisions,
        )
    except ContractError as exc:
        return str(exc)
    return None


def _issue_reasons(
    snap: Snapshot, tasks: dict[str, dict[str, Any]], task_id: str
) -> list[str]:
    gate = snap.latest_gate
    reasons: list[str] = []
    for issue in [] if gate is None else gate.record["issues"]:
        run_wide, hit = issue_lineage(issue, tasks, task_id)
        if run_wide:
            reasons.append(RUN_WIDE_ISSUE)
        elif hit:
            reasons.append(f"{ISSUE_AFFECTS}: {', '.join(hit)}")
    return reasons


def authority_reasons(snap: Snapshot, head: Stored, task: dict[str, Any]) -> list[str]:
    """Why the head's authority no longer covers ``task``: scope and supersession."""
    reasons = [] if task["scope_result"] == "in_scope" else [NOT_IN_SCOPE]
    superseded = _decision_reason(snap, head)
    return reasons if superseded is None else [*reasons, superseded]


def flow_reasons(
    snap: Snapshot, tasks: dict[str, dict[str, Any]], task_id: str, head: Stored
) -> list[str]:
    """Dependencies not eligible or not reusable, then open gate issues, then
    reviewed ancestors the latest gate no longer releases."""
    return (
        _dependency_reasons(snap, tasks[task_id]["depends_on"], head)
        + _issue_reasons(snap, tasks, task_id)
        + ancestor_review_reasons(
            snap.history,
            head,
            snap.latest_gate,
            task_id,
            len(snap.history.reviews),
            current_superseded(snap),
        )
    )


def _required_review(
    snap: Snapshot, task_id: str
) -> tuple[Stored, dict[str, Any]] | None:
    """A succeeded result and the review its claimed task requires of it."""
    tip = snap.history.tasks.get(task_id, TaskRecords()).tip
    result = latest_result(snap.history, task_id)
    if tip is None or result is None:
        return None
    requirement = claimed_task(snap.history.revisions, tip.claim).get("review")
    return None if requirement is None else (result, requirement)


def task_review_evidence(snap: Snapshot, task_id: str) -> list[dict[str, Any]] | None:
    """What a coordinator cites for each required lens; ``None`` when none is."""
    required = _required_review(snap, task_id)
    if required is None:
        return None
    result, requirement = required
    return lens_evidence(snap.history, requirement, result, current_superseded(snap))


def task_review_blockers(
    snap: Snapshot, task_id: str, *, new_gate: bool = False
) -> list[tuple[str, str]] | None:
    """``(lens, blocker)`` for a succeeded result its task requires review of;
    ``None`` when there is nothing to review. ``new_gate`` ignores what the
    latest gate cited, so the answer is what the next gate would find."""
    required = _required_review(snap, task_id)
    if required is None:
        return None
    result, requirement = required
    return lens_blockers(
        snap.history,
        None if new_gate else snap.latest_gate,
        task_id,
        requirement,
        result,
        len(snap.history.reviews),
        current_superseded(snap),
    )


def readiness_reasons(
    snap: Snapshot, task_id: Any, *, retry: bool = False
) -> list[str]:
    """Why ``task_id`` cannot be claimed now, in the order of spec §4.3; empty if ready.

    A retry omits only ``ALREADY_CLAIMED``: the task has its earlier attempts.
    """
    reasons = [CLOSED] if snap.closed else []
    head, tasks = snap.head, head_tasks(snap)
    task = tasks.get(task_id) if type(task_id) is str else None
    if head is None or task is None:
        return [*reasons, NOT_IN_HEAD]
    reasons.extend(authority_reasons(snap, head, task))
    if not retry and snap.history.tasks.get(task_id, TaskRecords()).tip is not None:
        reasons.append(ALREADY_CLAIMED)
    return reasons + flow_reasons(snap, tasks, task_id, head)


def expected_entries(snap: Snapshot) -> dict[str, dict[str, Any]]:
    """The exact report entry persisted state implies for every task ever published."""
    in_head = set(head_tasks(snap))
    entries: dict[str, dict[str, Any]] = {}
    for task_id in ever_task_ids(snap):
        records = snap.history.tasks.get(task_id, TaskRecords())
        entry: dict[str, Any] = {
            "task_id": task_id,
            "in_head": task_id in in_head,
            **attempt_entry(records, len(records.attempts)),
        }
        entries[task_id] = entry
    return entries


def report_is_current(snap: Snapshot, report: Stored) -> bool:
    """The report names the head and matches persisted task state with no lag."""
    head = snap.head
    given = report.record["tasks"]
    entries = {entry.get("task_id"): entry for entry in given}
    expected = expected_entries(snap)
    return (
        head is not None
        and report.record.get("workorder_ref") == head.ref
        and report.record.get("workorder_digest") == head.digest
        and len(given) == len(entries)
        and set(entries) == set(expected)
        and all(
            entries[task_id].get(key) == entry.get(key)
            for task_id, entry in expected.items()
            for key in _COMPARED
        )
        and all(  # every earlier attempt is accounted; their items are validated on load
            len(entries.get(task_id, {}).get("earlier_attempts", []))
            == max(len(records.attempts) - 1, 0)
            for task_id, records in snap.history.tasks.items()
        )
    )


def _claim_failure(snap: Snapshot) -> str | None:
    published = set(ever_task_ids(snap))
    for task_id, records in sorted(snap.history.tasks.items()):
        if records.tip is None:
            continue
        if task_id not in published:
            return f"{CLAIM_FOR_UNPUBLISHED_TASK}: {task_id}"
        if records.tip.result is None:
            return f"{CLAIM_WITHOUT_RESULT}: {task_id}"
        if open_effects(snap, records.tip):
            return f"{_multi_task_effects.UNRESOLVED_EFFECT}: {task_id}"
    return None


def current_decision_set(snap: Snapshot) -> list[dict[str, str]]:
    return sorted(
        (
            {"decision_id": r.decision["decision_id"], "decision_digest": r.digest}
            for r in snap.history.decisions.values()
        ),
        key=lambda item: item["decision_id"],
    )


def _declared(snap: Snapshot, gate: Stored, report: Stored, head: Stored) -> str | None:
    completion = gate.record.get("completion")
    complete = isinstance(completion, dict) and completion.get("complete") is True
    return None if complete else NO_COMPLETION


def _judges_latest(
    snap: Snapshot, gate: Stored, report: Stored, head: Stored
) -> str | None:
    return None if slot_number(gate) == slot_number(report) else GATE_NOT_LATEST_REPORT


def _current(snap: Snapshot, gate: Stored, report: Stored, head: Stored) -> str | None:
    return None if report_is_current(snap, report) else REPORT_NOT_CURRENT


def _claims_resolved(
    snap: Snapshot, gate: Stored, report: Stored, head: Stored
) -> str | None:
    return _claim_failure(snap)


def _head_eligible(
    snap: Snapshot, gate: Stored, report: Stored, head: Stored
) -> str | None:
    entries = gate_entries(snap)
    for task_id, task in head_tasks(snap).items():
        if (
            task["scope_result"] != "in_scope"
            or not reuse_current(entries.get(task_id, {}), snap.history, head)
            or task_review_blockers(snap, task_id)
        ):
            return f"{HEAD_TASK_NOT_ELIGIBLE}: {task_id}"
    return None


def _no_issues(
    snap: Snapshot, gate: Stored, report: Stored, head: Stored
) -> str | None:
    return GATE_HAS_ISSUES if gate.record["issues"] else None


def _decisions_current(
    snap: Snapshot, gate: Stored, report: Stored, head: Stored
) -> str | None:
    if gate.record["completion"].get("decision_set") != current_decision_set(snap):
        return DECISION_SET_STALE
    return _decision_reason(snap, head)


def _applicability_current(
    snap: Snapshot, gate: Stored, report: Stored, head: Stored
) -> str | None:
    latest = snap.history.applicability[-1]
    return (
        None if latest.ref == head.record["applicability_ref"] else NEWER_APPLICABILITY
    )


_CONDITIONS = (
    (1, _declared),
    (2, _judges_latest),
    (3, _current),
    (4, _claims_resolved),
    (5, _head_eligible),
    (6, _no_issues),
    (7, _decisions_current),
    (8, _applicability_current),
)


def completion_failure(snap: Snapshot) -> dict[str, Any] | None:
    """The first failing Outcome condition as ``{condition, message}``, else ``None``."""
    gate, report, head = snap.latest_gate, snap.latest_report, snap.head
    if gate is None or report is None or head is None:
        return {"condition": 1, "message": NO_COMPLETION}
    for condition, check in _CONDITIONS:
        if (message := check(snap, gate, report, head)) is not None:
            return {"condition": condition, "message": message}
    return None
