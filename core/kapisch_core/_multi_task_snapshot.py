"""One validated read of every persisted record that derived Run state depends on."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._multi_task_attempt_view import check_earlier
from ._multi_task_attempts import INVALID_CLAIM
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
    """Every claim's gate is still the persisted gate it names, judging its own report."""
    for task_id, records in history.tasks.items():
        for attempt in records.attempts:
            record = attempt.claim.record
            bound = (record["gate_ref"], record["gate_digest"])
            if bound == (None, None):
                continue
            gate = next((g for g in gates if (g.ref, g.digest) == bound), None)
            if gate is None or _judged_report(gate, reports, history) is None:
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")


def _valid_issue(issue: dict[str, Any]) -> bool:
    ids = issue.get("affected_task_ids")
    return issue.get("run_wide") is True or (
        isinstance(ids, list)
        and bool(ids)
        and all(isinstance(item, str) for item in ids)
    )


def _has_task_ids(record: dict[str, Any]) -> bool:
    return _valid_list(record, "tasks") and all(
        isinstance(entry.get("task_id"), str) for entry in record["tasks"]
    )


def _attempts_valid(report: Stored, history: History) -> bool:
    """A persisted report's earlier attempts still name persisted attempts exactly."""
    if not _has_task_ids(report.record):
        return False
    try:
        for entry in report.record["tasks"]:
            if "earlier_attempts" in entry:
                records = history.tasks.get(entry["task_id"], TaskRecords())
                check_earlier(entry, records)
    except ContractError:
        return False
    return True


def require_report_attempts(report: Stored, history: History) -> None:
    if not _attempts_valid(report, history):
        raise ContractError(INVALID_REPORT)


def _check_latest_report(report: Stored, history: History) -> None:
    if not _has_task_ids(report.record):
        raise ContractError(INVALID_REPORT)
    require_report_attempts(report, history)


def _judged_report(
    gate: Stored, reports: list[Stored], history: History
) -> Stored | None:
    """The report in the gate's own slot that the gate names by ref and digest."""
    record = gate.record
    report = next((r for r in reports if r.ref == record.get("report_ref")), None)
    valid = (
        report is not None
        and _has_task_ids(report.record)
        and _attempts_valid(report, history)
        and report.digest == record.get("report_digest")
        and slot_number(report) == slot_number(gate)
    )
    return report if valid else None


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


def _check_latest_gate(gate: Stored, reports: list[Stored], history: History) -> None:
    record = gate.record
    report = _judged_report(gate, reports, history)
    if (
        report is None
        or not _has_task_ids(record)
        or not _valid_list(record, "issues")
        or not all(_valid_issue(issue) for issue in record["issues"])
    ):
        raise ContractError(INVALID_GATE)
    reported = {e.get("task_id"): e.get("status") for e in report.record["tasks"]}
    for entry in record["tasks"]:
        if entry.get("eligibility") == "eligible" and not _eligible_is_admissible(
            entry, reported, history
        ):
            raise ContractError(INVALID_GATE)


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
