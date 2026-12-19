"""Coordinator gates (spec §4.6).

The coordinator alone decides eligibility. The kernel checks shape, identity,
coverage, digests and the three facts that make ``eligible`` admissible.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_records import open_run
from ._multi_task_snapshot import (
    Snapshot,
    ever_task_ids,
    load_snapshot,
    require_report_attempts,
)
from ._multi_task_status import DECISION_SET_STALE, current_decision_set
from ._multi_task_store import (
    Stored,
    open_for_write,
    owned_json,
    publish,
    slot_number,
)
from ._task_artifacts import ContractError, _required_text

ELIGIBILITIES = frozenset({"eligible", "ineligible", "pending"})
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
_TASK_REQUIRED = frozenset({"task_id", "eligibility", "reason"})
_TASK_ACCEPTED = frozenset({"accepted_result_ref", "accepted_result_digest"})
_COMPLETION_FIELDS = frozenset({"complete", "reason", "decision_set"})


def _judged_report(snap: Snapshot, gate: dict[str, Any]) -> Stored:
    report = next((r for r in snap.reports if r.ref == gate.get("report_ref")), None)
    if report is None or report.digest != gate.get("report_digest"):
        raise ContractError(GATE_REPORT_MISSING)
    require_report_attempts(report, snap.history)
    return report


def _check_task_shape(entry: Any, known: set[str]) -> None:
    if (
        not isinstance(entry, dict)
        or not _TASK_REQUIRED <= set(entry) <= _TASK_REQUIRED | _TASK_ACCEPTED
        or not isinstance(entry["task_id"], str)
        or entry["task_id"] not in known
        or not isinstance(entry["eligibility"], str)
        or entry["eligibility"] not in ELIGIBILITIES
    ):
        raise ContractError(INVALID_GATE_TASKS)
    _required_text(entry, "reason", "gate task reason")
    accepted = set(entry) & _TASK_ACCEPTED
    if accepted != (_TASK_ACCEPTED if entry["eligibility"] == "eligible" else set()):
        raise ContractError(INVALID_GATE_TASKS)


def _check_eligible(
    snap: Snapshot, entry: dict[str, Any], reported: dict[str, Any]
) -> None:
    """``eligible`` needs a succeeded report entry, the persisted result, no violations."""
    records = snap.history.tasks.get(entry["task_id"])
    tip = records.tip if records else None
    result = tip.result if tip else None
    if (
        reported["status"] != "succeeded"
        or result is None
        or result.record["status"] != "succeeded"
    ):
        raise ContractError(NOT_SUCCEEDED)
    given = (entry["accepted_result_ref"], entry["accepted_result_digest"])
    if given != (result.ref, result.digest):
        raise ContractError(RESULT_MISMATCH)
    if result.record["scope_violations"]:
        raise ContractError(HAS_VIOLATIONS)


def _known_ids(value: Any, known: set[str]) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, str) and item in known for item in value)
    )


def _check_issue(issue: Any, known: set[str]) -> None:
    """An issue is run-wide or names a non-empty set of known tasks (V2R-016)."""
    if not isinstance(issue, dict):
        raise ContractError(INVALID_ISSUE)
    _required_text(issue, "description", "gate issue description")
    scope = set(issue) - {"description"}
    if scope == {"run_wide"}:
        valid = issue["run_wide"] is True
    else:
        valid = scope == {"affected_task_ids"} and _known_ids(
            issue["affected_task_ids"], known
        )
    if not valid:
        raise ContractError(INVALID_ISSUE)


def _check_completion(snap: Snapshot, completion: Any) -> None:
    if (
        not isinstance(completion, dict)
        or set(completion) != _COMPLETION_FIELDS
        or completion["complete"] is not True
    ):
        raise ContractError(INVALID_COMPLETION)
    _required_text(completion, "reason", "gate completion reason")
    if completion["decision_set"] != current_decision_set(snap):
        raise ContractError(DECISION_SET_STALE)


def _check_tasks(snap: Snapshot, tasks: list[Any], reported: dict[str, Any]) -> None:
    for entry in tasks:
        _check_task_shape(entry, set(reported))
        if entry["eligibility"] == "eligible":
            _check_eligible(snap, entry, reported[entry["task_id"]])
    ids = [entry["task_id"] for entry in tasks]
    if len(ids) != len(set(ids)) or set(ids) != set(reported):
        raise ContractError(GATE_COVERAGE)


def _check_gate(snap: Snapshot, gate: dict[str, Any], report: Stored) -> None:
    if not _GATE_REQUIRED <= set(gate) <= _GATE_REQUIRED | {"completion"}:
        raise ContractError(INVALID_GATE_FIELDS)
    if not isinstance(gate["tasks"], list) or not isinstance(gate["issues"], list):
        raise ContractError(INVALID_GATE_TASKS)
    _check_tasks(snap, gate["tasks"], {e["task_id"]: e for e in report.record["tasks"]})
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
    with open_for_write(run):
        gate = owned_json(gate)
        snap = load_snapshot(run, allow_retries=True)
        report = _judged_report(snap, gate)
        number = slot_number(report)
        existing = [slot_number(stored) for stored in snap.gates]
        if number in existing:
            return publish(run, f"gates/{number}.json", gate)
        if existing and number < max(existing):
            raise ContractError(GATE_NOT_NEWER)
        _check_gate(snap, gate, report)
        return publish(run, f"gates/{number}.json", gate)
