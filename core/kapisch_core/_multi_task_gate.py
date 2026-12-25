"""Coordinator gates (spec §4.6).

The coordinator alone decides eligibility. The kernel checks shape, identity,
coverage, digests and the facts that make ``eligible`` admissible.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_attempt_view import reported_attempt
from ._multi_task_attempts import claimed_task
from ._multi_task_carry_forward import check_entry
from ._multi_task_effects import UNRESOLVED_EFFECT
from ._multi_task_records import open_run
from ._multi_task_report_check import require_report_attempts
from ._multi_task_review_gate import check_entry_reviews
from ._multi_task_schema import valid_gate_issue
from ._multi_task_snapshot import (
    Snapshot,
    ever_task_ids,
    load_snapshot,
    valid_gate_task_shape,
)
from ._multi_task_status import (
    DECISION_SET_STALE,
    current_decision_set,
    current_superseded,
    open_effects,
)
from ._multi_task_store import (
    Stored,
    TaskRecords,
    open_for_write,
    owned_json_outcome,
    publish,
    slot_number,
)
from ._multi_task_supersession import valid_completion_shape
from ._task_artifacts import ContractError, _required_text

INVALID_GATE_FIELDS = "invalid gate fields"
GATE_REPORT_MISSING = "gate judges a missing aggregation report"
GATE_NOT_NEWER = "gate must judge a newer report than every existing gate"
INVALID_GATE_TASKS = "invalid gate tasks"
GATE_COVERAGE = "gate does not cover every task in its report"
NOT_SUCCEEDED = "eligible task is not succeeded in the report"
RESULT_MISMATCH = "accepted result differs from the persisted result"
HAS_VIOLATIONS = "eligible task has scope violations"
INVALID_ISSUE = "invalid gate issue"
INVALID_COMPLETION = "invalid gate completion"

_GATE_REQUIRED = frozenset({"report_ref", "report_digest", "tasks", "issues"})
_COMPLETION_FIELDS = frozenset({"complete", "reason", "decision_set"})


def _judged_report(snap: Snapshot, gate: dict[str, Any]) -> Stored:
    report = next((r for r in snap.reports if r.ref == gate.get("report_ref")), None)
    if report is None or report.digest != gate.get("report_digest"):
        raise ContractError(GATE_REPORT_MISSING)
    require_report_attempts(report, snap.history)
    return report


def _check_task_shape(entry: Any, known: set[str]) -> None:
    if isinstance(entry, dict) and "reason" in entry:
        _required_text(entry, "reason", "gate task reason")
    if not valid_gate_task_shape(entry, known):
        raise ContractError(INVALID_GATE_TASKS)


def _check_eligible(
    snap: Snapshot, entry: dict[str, Any], reported: dict[str, Any]
) -> None:
    """``eligible`` needs a succeeded report entry, the persisted result, no violations,
    no unresolved remote effect and an accepting review per required lens."""
    records = snap.history.tasks.get(entry["task_id"], TaskRecords())
    tip = records.tip
    result = tip.result if tip else None
    if (
        reported["status"] != "succeeded"
        or result is None
        or result.record["status"] != "succeeded"
    ):
        raise ContractError(NOT_SUCCEEDED)
    assert tip is not None  # only a tip has a result
    given = (entry["accepted_result_ref"], entry["accepted_result_digest"])
    if reported_attempt(reported, records) != tip or given != (
        result.ref,
        result.digest,
    ):
        raise ContractError(RESULT_MISMATCH)
    if result.record["scope_violations"]:
        raise ContractError(HAS_VIOLATIONS)
    if open_effects(snap, tip):
        raise ContractError(f"{UNRESOLVED_EFFECT}: {entry['task_id']}")
    check_entry_reviews(
        entry,
        tip,
        claimed_task(snap.history.revisions, tip.claim).get("review"),
        snap.history,
        len(snap.history.reviews),
        current_superseded(snap),
    )


def _check_issue(issue: Any, known: set[str]) -> None:
    """An issue is run-wide or names a non-empty set of known tasks (V2R-016)."""
    if not valid_gate_issue(issue, known):
        raise ContractError(INVALID_ISSUE)


def _check_completion(snap: Snapshot, completion: Any) -> None:
    if (
        not isinstance(completion, dict)
        or set(completion) != _COMPLETION_FIELDS
        or completion["complete"] is not True
    ):
        raise ContractError(INVALID_COMPLETION)
    _required_text(completion, "reason", "gate completion reason")
    if not valid_completion_shape(completion):
        raise ContractError(INVALID_COMPLETION)
    if completion["decision_set"] != current_decision_set(snap):
        raise ContractError(DECISION_SET_STALE)


def _check_tasks(snap: Snapshot, tasks: list[Any], report: Stored) -> None:
    reported = {e["task_id"]: e for e in report.record["tasks"]}
    for entry in tasks:
        _check_task_shape(entry, set(reported))
        if entry["eligibility"] == "eligible":
            _check_eligible(snap, entry, reported[entry["task_id"]])
        check_entry(entry, report, snap.history, len(snap.history.reviews))
    ids = [entry["task_id"] for entry in tasks]
    if len(ids) != len(set(ids)) or set(ids) != set(reported):
        raise ContractError(GATE_COVERAGE)


def _check_gate(snap: Snapshot, gate: dict[str, Any], report: Stored) -> None:
    if not _GATE_REQUIRED <= set(gate) <= _GATE_REQUIRED | {"completion"}:
        raise ContractError(INVALID_GATE_FIELDS)
    if not isinstance(gate["tasks"], list) or not isinstance(gate["issues"], list):
        raise ContractError(INVALID_GATE_TASKS)
    _check_tasks(snap, gate["tasks"], report)
    for issue in gate["issues"]:
        _check_issue(issue, set(ever_task_ids(snap)))
    if "completion" in gate:
        _check_completion(snap, gate["completion"])


def record_gate(
    state_root: str | Path,
    run_ref: str,
    gate: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish the gate judging report ``n`` as ``gates/<n>.json``."""
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(gate)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        gate = owned
        if "review_seq" in gate:
            raise ContractError(INVALID_GATE_FIELDS)
        snap = load_snapshot(run)
        report = _judged_report(snap, gate)
        number = slot_number(report)
        existing = {slot_number(stored): stored.record for stored in snap.gates}
        if number in existing:
            # Compare the caller's content under the marker the gate was stamped with.
            if "review_seq" in existing[number]:
                gate = {**gate, "review_seq": existing[number]["review_seq"]}
            return publish(run, f"gates/{number}.json", gate)
        if existing and number < max(existing):
            raise ContractError(GATE_NOT_NEWER)
        _check_gate(snap, gate, report)
        if snap.history.reviews:
            gate = {**gate, "review_seq": len(snap.history.reviews)}
        return publish(run, f"gates/{number}.json", gate)
