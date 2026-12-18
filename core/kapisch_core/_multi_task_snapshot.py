"""One validated read of every persisted record that derived Run state depends on."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._multi_task_records import UNKNOWN_CLAIM_WORKORDER, History, load_history
from ._multi_task_schema import _LOCAL_EXECUTION_ONLY, REPOSITORY_MODES, task_entries
from ._multi_task_store import (
    RunPaths,
    Stored,
    is_closed,
    load_gates,
    load_numbered,
    slot_number,
)
from ._protocol_formats import is_capability_supported
from ._task_artifacts import _RUN_ID, ContractError

RESULT_STATUSES = frozenset({"succeeded", "failed", "interrupted", "cancelled"})
INVALID_CLAIM = "invalid claim record"
INVALID_RESULT = "invalid result record"
INVALID_GATE = "invalid gate record"
INVALID_REPORT = "invalid aggregation report record"
_CLAIM_FIELDS = frozenset(
    {
        "run_id",
        "task_id",
        "attempt_seq",
        "attempt_id",
        "output_ref",
        "mode",
        "workorder_ref",
        "workorder_digest",
        "gate_ref",
        "gate_digest",
        "workspace_id",
        "base_commit",
        "capabilities",
    }
)
_COMMIT = frozenset("0123456789abcdef")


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


def _is_commit(value: Any) -> bool:
    return isinstance(value, str) and len(value) in (40, 64) and set(value) <= _COMMIT


def _claim_identity(run: RunPaths, task_id: str, claim: dict[str, Any]) -> bool:
    attempt = claim["attempt_id"]
    return (
        claim["run_id"] == run.run_id
        and claim["task_id"] == task_id
        and claim["attempt_seq"] == 1
        and isinstance(attempt, str)
        and bool(_RUN_ID.fullmatch(attempt))
        and claim["output_ref"] == f"{run.directory}/tasks/{task_id}/outputs/{attempt}/"
    )


def _valid_claim(run: RunPaths, task_id: str, claim: dict[str, Any]) -> bool:
    return (
        set(claim) == _CLAIM_FIELDS
        and _claim_identity(run, task_id, claim)
        and claim["mode"] in REPOSITORY_MODES
        and all(
            isinstance(claim[key], str)
            for key in ("workorder_ref", "workorder_digest", "workspace_id")
        )
        and _is_commit(claim["base_commit"])
        and isinstance(claim["capabilities"], dict)
        and is_capability_supported(claim["capabilities"].get(_LOCAL_EXECUTION_ONLY))
    )


def _valid_list(record: dict[str, Any], key: str) -> bool:
    items = record.get(key)
    return isinstance(items, list) and all(isinstance(item, dict) for item in items)


def _valid_result(claim: Stored, result: Stored, task_id: str) -> bool:
    """A result names its own task and attempt and the exact claim it ends."""
    record, claimed = result.record, claim.record
    status = record.get("status")
    return (
        isinstance(status, str)
        and status in RESULT_STATUSES
        and isinstance(record.get("evidence"), list)
        and isinstance(record.get("scope_violations"), list)
        and record.get("task_id") == task_id
        and record.get("run_id") == claimed["run_id"]
        and record.get("attempt_id") == claimed["attempt_id"]
        and (record.get("claim_ref"), record.get("claim_digest"))
        == (claim.ref, claim.digest)
    )


def claimed_task(history: History, claim: Stored) -> dict[str, Any]:
    """The task entry exactly as the WorkOrder its claim binds had it."""
    work = next(
        (
            revision
            for revision in history.revisions
            if revision.ref == claim.record["workorder_ref"]
            and revision.digest == claim.record["workorder_digest"]
        ),
        None,
    )
    entry = (
        None if work is None else task_entries(work.record).get(claim.record["task_id"])
    )
    if entry is None:
        raise ContractError(UNKNOWN_CLAIM_WORKORDER)
    return entry


def _check_task_records(run: RunPaths, history: History) -> None:
    for task_id, records in history.tasks.items():
        if records.claim and not _valid_claim(run, task_id, records.claim.record):
            raise ContractError(f"{INVALID_CLAIM}: {task_id}")
        if (
            records.claim
            and claimed_task(history, records.claim)["repository_access"]["mode"]
            != records.claim.record["mode"]
        ):
            raise ContractError(f"{INVALID_CLAIM}: {task_id}")
        if (
            records.claim
            and records.result
            and not _valid_result(records.claim, records.result, task_id)
        ):
            raise ContractError(f"{INVALID_RESULT}: {task_id}")


def _check_claim_gates(
    history: History, reports: list[Stored], gates: list[Stored]
) -> None:
    """A claim's gate is still the persisted gate it names, judging its own report."""
    for task_id, records in history.tasks.items():
        bound = (
            None
            if records.claim is None
            else (records.claim.record["gate_ref"], records.claim.record["gate_digest"])
        )
        if bound is None or bound == (None, None):
            continue
        gate = next((g for g in gates if (g.ref, g.digest) == bound), None)
        if gate is None or _judged_report(gate, reports) is None:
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


def _check_latest_report(report: Stored) -> None:
    if not _has_task_ids(report.record):
        raise ContractError(INVALID_REPORT)


def _judged_report(gate: Stored, reports: list[Stored]) -> Stored | None:
    """The report in the gate's own slot that the gate names by ref and digest."""
    record = gate.record
    report = next((r for r in reports if r.ref == record.get("report_ref")), None)
    valid = (
        report is not None
        and _has_task_ids(report.record)
        and report.digest == record.get("report_digest")
        and slot_number(report) == slot_number(gate)
    )
    return report if valid else None


def _eligible_is_admissible(
    entry: dict[str, Any], reported: dict[Any, Any], history: History
) -> bool:
    """An ``eligible`` entry cites the persisted result of a succeeded, clean task."""
    records = history.tasks.get(entry["task_id"])
    result = records.result if records else None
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
    report = _judged_report(gate, reports)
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


def load_snapshot(run: RunPaths) -> Snapshot:
    """Read and shape-check the records status depends on; fail closed."""
    history = load_history(run)
    reports = load_numbered(run, "aggregations")
    gates = load_gates(run)
    _check_task_records(run, history)
    _check_claim_gates(history, reports, gates)
    if reports:
        _check_latest_report(reports[-1])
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
