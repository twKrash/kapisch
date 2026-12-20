"""One validated read of every persisted record that derived Run state depends on."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._multi_task_attempt_view import check_entry_shape, check_report_entry
from ._multi_task_attempts import INVALID_CLAIM
from ._multi_task_carry_forward import check_claim_edges, check_entry
from ._multi_task_records import History, load_history
from ._multi_task_schema import task_entries
from ._multi_task_store import (
    RunPaths,
    Stored,
    TaskRecords,
    is_closed,
    load_gates,
    load_numbered,
    slot_number,
)
from ._task_artifacts import ContractError

INVALID_GATE = "invalid gate record"
INVALID_REPORT = "invalid aggregation report record"

_GATE_REQUIRED = frozenset({"report_ref", "report_digest", "tasks", "issues"})
_TASK_REQUIRED = frozenset({"task_id", "eligibility", "reason"})
_TASK_ACCEPTED = frozenset({"accepted_result_ref", "accepted_result_digest"})
_TASK_OPTIONAL = frozenset({"carry_forward"})
_ELIGIBILITIES = frozenset({"eligible", "ineligible", "pending"})


@dataclass(frozen=True)
class Snapshot:
    """Every persisted record the derived state depends on, read once."""

    run: RunPaths
    history: History
    reports: list[Stored]
    gates: list[Stored]
    closed: bool

    @property
    def head(self) -> Stored | None:
        return self.history.revisions[-1] if self.history.revisions else None

    @property
    def latest_gate(self) -> Stored | None:
        return self.gates[-1] if self.gates else None

    @property
    def latest_report(self) -> Stored | None:
        return self.reports[-1] if self.reports else None


def _valid_list(record: dict[str, Any], key: str) -> bool:
    items = record.get(key)
    return isinstance(items, list) and all(isinstance(item, dict) for item in items)


def _check_claim_gates(
    history: History, reports: list[Stored], gates: list[Stored]
) -> None:
    """Resolve each claim's own gate and replay any assessments it consumed."""
    by_binding = {(gate.ref, gate.digest): gate for gate in gates}
    for task_id, records in history.tasks.items():
        previous = None
        for attempt in records.attempts:
            record = attempt.claim.record
            bound = (record["gate_ref"], record["gate_digest"])
            gate = by_binding.get(bound)
            report = _judged_report(gate, reports, history) if gate else None
            if bound != (None, None) and (gate is None or report is None):
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")
            if gate is not None:
                assert report is not None
                _check_gate_record(gate, report, history)
            try:
                check_claim_edges(history, attempt.claim, previous, gate, report)
            except ContractError as exc:
                raise ContractError(f"{INVALID_CLAIM}: {task_id}") from exc
            previous = attempt


def _valid_issue(issue: dict[str, Any]) -> bool:
    ids = issue.get("affected_task_ids")
    return issue.get("run_wide") is True or (
        isinstance(ids, list)
        and bool(ids)
        and all(isinstance(item, str) for item in ids)
    )


def _report_rules(report: Stored, history: History) -> None:
    """Validate a persisted report against the attempts and WorkOrder it describes."""
    record = report.record
    tasks = record.get("tasks")
    if not isinstance(tasks, list):
        raise ContractError(INVALID_REPORT)
    for entry in tasks:
        check_entry_shape(entry)
    target = next(
        (
            (index, work)
            for index, work in enumerate(history.revisions)
            if (work.ref, work.digest)
            == (record.get("workorder_ref"), record.get("workorder_digest"))
        ),
        None,
    )
    if target is None:
        raise ContractError(INVALID_REPORT)
    index, work = target
    expected_ids = {
        task["task_id"]
        for revision in history.revisions[: index + 1]
        for task in revision.record["tasks"]
    }
    ids = [entry["task_id"] for entry in tasks]
    if len(ids) != len(set(ids)) or set(ids) != expected_ids:
        raise ContractError(INVALID_REPORT)
    in_head = set(task_entries(work.record))
    for entry in tasks:
        task_id = entry["task_id"]
        records = history.tasks.get(task_id, TaskRecords())
        check_report_entry(entry, records, task_id in in_head)


def _validate_report(report: Stored, history: History) -> None:
    try:
        _report_rules(report, history)
    except ContractError as exc:
        raise ContractError(INVALID_REPORT) from exc


def require_report_attempts(report: Stored, history: History) -> None:
    _validate_report(report, history)


def _check_latest_report(report: Stored, history: History) -> None:
    _validate_report(report, history)


def _judged_report(
    gate: Stored, reports: list[Stored], history: History
) -> Stored | None:
    """The report in the gate's own slot that the gate names by ref and digest."""
    record = gate.record
    report = next((r for r in reports if r.ref == record.get("report_ref")), None)
    if (
        report is None
        or report.digest != record.get("report_digest")
        or slot_number(report) != slot_number(gate)
    ):
        return None
    try:
        _validate_report(report, history)
    except ContractError:
        return None
    return report


def _eligible_is_admissible(
    entry: dict[str, Any], reported: dict[Any, Any], history: History
) -> bool:
    """An ``eligible`` entry cites the persisted result of a succeeded, clean task."""
    records = history.tasks.get(entry["task_id"])
    tip = records.tip if records else None
    result = tip.result if tip else None
    accepted = (entry.get("accepted_result_ref"), entry.get("accepted_result_digest"))
    return (
        result is not None
        and accepted == (result.ref, result.digest)
        and reported.get(entry["task_id"]) == "succeeded"
        and result.record["status"] == "succeeded"
        and not result.record["scope_violations"]
    )


def valid_gate_task_shape(entry: Any, known: set[str]) -> bool:
    if (
        not isinstance(entry, dict)
        or not _TASK_REQUIRED
        <= set(entry)
        <= _TASK_REQUIRED | _TASK_ACCEPTED | _TASK_OPTIONAL
        or type(entry["task_id"]) is not str
        or entry["task_id"] not in known
        or type(entry["eligibility"]) is not str
        or entry["eligibility"] not in _ELIGIBILITIES
        or type(entry["reason"]) is not str
        or not entry["reason"].strip()
    ):
        return False
    accepted = set(entry) & _TASK_ACCEPTED
    return accepted == (_TASK_ACCEPTED if entry["eligibility"] == "eligible" else set())


def _check_gate_record(gate: Stored, report: Stored, history: History) -> None:
    try:
        record = gate.record
        tasks = record.get("tasks")
        if (
            not _GATE_REQUIRED <= set(record) <= _GATE_REQUIRED | {"completion"}
            or not isinstance(tasks, list)
            or not _valid_list(record, "issues")
            or not all(_valid_issue(issue) for issue in record["issues"])
        ):
            raise ContractError(INVALID_GATE)
        report_ids = [entry["task_id"] for entry in report.record["tasks"]]
        known = set(report_ids)
        ids = []
        for entry in tasks:
            if not valid_gate_task_shape(entry, known):
                raise ContractError(INVALID_GATE)
            ids.append(entry["task_id"])
        if len(ids) != len(set(ids)) or set(ids) != known:
            raise ContractError(INVALID_GATE)
        reported = {e["task_id"]: e["status"] for e in report.record["tasks"]}
        for entry in tasks:
            if entry["eligibility"] == "eligible" and not _eligible_is_admissible(
                entry, reported, history
            ):
                raise ContractError(INVALID_GATE)
            check_entry(entry, report, history)
    except ContractError as exc:
        raise ContractError(INVALID_GATE) from exc


def _check_latest_gate(gate: Stored, reports: list[Stored], history: History) -> None:
    report = _judged_report(gate, reports, history)
    if report is None:
        raise ContractError(INVALID_GATE)
    _check_gate_record(gate, report, history)


def load_snapshot(run: RunPaths, *, allow_retries: bool = False) -> Snapshot:
    """Read and shape-check the records status depends on; fail closed.

    ``allow_retries`` lifts the interim single-attempt boundary for a consumer that
    understands more than one attempt.
    """
    history = load_history(run, allow_retries=allow_retries)
    reports = load_numbered(run, "aggregations")
    gates = load_gates(run)
    _check_claim_gates(history, reports, gates)
    if reports:
        _check_latest_report(reports[-1], history)
    if gates:
        _check_latest_gate(gates[-1], reports, history)
    return Snapshot(run, history, reports, gates, is_closed(run))


def head_tasks(snap: Snapshot) -> dict[str, dict[str, Any]]:
    return task_entries(snap.head.record) if snap.head else {}


def ever_task_ids(snap: Snapshot) -> list[str]:
    """Every task ID that appeared in any revision, sorted."""
    return sorted(
        {
            task["task_id"]
            for revision in snap.history.revisions
            for task in revision.record["tasks"]
        }
    )
