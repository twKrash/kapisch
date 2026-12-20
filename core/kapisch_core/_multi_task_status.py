"""Derived task and Run state: the one readiness rule and the Outcome predicate.

Status and ``claim_task`` share ``readiness_reasons``; status and ``aggregation``
share ``completion_failure`` (conditions 1-8 of spec §4.7). Nothing here writes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_attempt_view import attempt_entry
from ._multi_task_carry_forward import reuse_current
from ._multi_task_records import open_run
from ._multi_task_snapshot import (
    Snapshot,
    ever_task_ids,
    head_tasks,
    load_snapshot,
)
from ._multi_task_store import (
    CLOSED,
    Stored,
    TaskRecords,
    check_run_root,
    slot_number,
)
from ._task_artifacts import ContractError
from ._task_supersession import _validate_decision_eligibility

NOT_IN_HEAD = "task is not in the head WorkOrder"
NOT_IN_SCOPE = "task is not in scope"
ALREADY_CLAIMED = "task already claimed"
PREDECESSOR_NOT_ELIGIBLE = "predecessor is not eligible"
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


def _gate_tasks(snap: Snapshot) -> dict[str, dict[str, Any]]:
    gate = snap.latest_gate
    return {} if gate is None else {t["task_id"]: t for t in gate.record["tasks"]}


def _dependency_reasons(
    snap: Snapshot, dependencies: list[str], head: Stored
) -> list[str]:
    entries = _gate_tasks(snap)
    reasons = []
    for dependency in dependencies:
        entry = entries.get(dependency, {})
        if entry.get("eligibility") != "eligible":
            reasons.append(f"{PREDECESSOR_NOT_ELIGIBLE}: {dependency}")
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


def _lineage(tasks: dict[str, dict[str, Any]], task_id: str) -> set[str]:
    """``task_id`` and its transitive dependencies in the head DAG."""
    seen: set[str] = set()
    pending = [task_id]
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending.extend(tasks.get(current, {}).get("depends_on", []))
    return seen


def _issue_reasons(
    snap: Snapshot, tasks: dict[str, dict[str, Any]], task_id: str
) -> list[str]:
    gate = snap.latest_gate
    reasons: list[str] = []
    lineage = _lineage(tasks, task_id)
    for issue in [] if gate is None else gate.record["issues"]:
        if issue.get("run_wide") is True:
            reasons.append(RUN_WIDE_ISSUE)
        elif hit := lineage & set(issue.get("affected_task_ids", [])):
            reasons.append(f"{ISSUE_AFFECTS}: {', '.join(sorted(hit))}")
    return reasons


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
    if task["scope_result"] != "in_scope":
        reasons.append(NOT_IN_SCOPE)
    if (superseded := _decision_reason(snap, head)) is not None:
        reasons.append(superseded)
    if not retry and snap.history.tasks.get(task_id, TaskRecords()).tip is not None:
        reasons.append(ALREADY_CLAIMED)
    reasons.extend(_dependency_reasons(snap, task["depends_on"], head))
    return reasons + _issue_reasons(snap, tasks, task_id)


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
    entries = _gate_tasks(snap)
    for task_id, task in head_tasks(snap).items():
        if task["scope_result"] != "in_scope" or not reuse_current(
            entries.get(task_id, {}), snap.history, head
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


def _task_state(snap: Snapshot, task_id: str, reasons: list[str]) -> str:
    records = snap.history.tasks.get(task_id)
    if records is not None and records.tip is not None:
        return persisted_status(records)
    if task_id not in head_tasks(snap):
        return "not_started"
    return "blocked" if reasons else "ready"


def multi_task_status(
    state_root: str | Path, run_ref: str, *, source_root: str | Path
) -> dict[str, Any]:
    """Read-only derived state; never authority (spec §5)."""
    run = open_run(state_root, run_ref, source_root)
    check_run_root(run)
    snap = load_snapshot(run)
    in_head = head_tasks(snap)
    tasks: dict[str, dict[str, Any]] = {}
    for task_id in ever_task_ids(snap):
        reasons = readiness_reasons(snap, task_id)
        gate_entry = _gate_tasks(snap).get(task_id)
        tasks[task_id] = {
            "in_head": task_id in in_head,
            "scope_result": in_head.get(task_id, {}).get("scope_result"),
            "state": _task_state(snap, task_id, reasons),
            "eligibility": None
            if gate_entry is None
            else gate_entry.get("eligibility"),
            "blocking_reasons": reasons,
        }
    report, gate = snap.latest_report, snap.latest_gate
    return {
        "tasks": tasks,
        "ready": [t for t in in_head if tasks[t]["state"] == "ready"],
        "awaiting_aggregation": (
            bool(snap.history.revisions)
            if report is None
            else not report_is_current(snap, report)
        ),
        "awaiting_gate": report is not None
        and (gate is None or slot_number(gate) != slot_number(report)),
        "completion_possible": completion_failure(snap) is None,
        "closed": snap.closed,
    }
