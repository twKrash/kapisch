"""Aggregation reports (spec §4.5).

The aggregator supplies the report; the kernel checks shape, identity, coverage and
digests. A report is evidence, never acceptance, and may lag persisted state.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_attempts import RESULT_STATUSES
from ._multi_task_records import open_run
from ._multi_task_snapshot import Snapshot, load_snapshot
from ._multi_task_status import expected_entries
from ._multi_task_store import (
    RunPaths,
    Stored,
    open_for_write,
    publish,
    require_object,
)
from ._task_artifacts import ContractError, _load_with_digest, _required_text, _resolve

REPORT_STATUSES = frozenset({"not_started", "missing", *RESULT_STATUSES})
INVALID_REPORT_FIELDS = "invalid aggregation report fields"
REPORT_RUN_MISMATCH = "aggregation run mismatch"
REPORT_SLOT_MISMATCH = "aggregation sequence does not match its slot"
REPORT_STALE_HEAD = "aggregation does not name the head WorkOrder"
INVALID_TRIGGER = "invalid aggregation trigger"
TRIGGER_MISMATCH = "aggregation trigger does not match persisted bytes"
INVALID_REPORT_LISTS = "invalid aggregation lists"
INVALID_REPORT_TASKS = "invalid aggregation tasks"
INVALID_REPORT_ENTRY = "invalid aggregation task entry"
COVERAGE = "aggregation does not cover every task ever published"
IN_HEAD_MISMATCH = "aggregation in_head does not match the head WorkOrder"
STATUS_AHEAD = "aggregation status is ahead of persisted state"
TERMINAL_INEXACT = "terminal aggregation status must equal the persisted result"
TERMINAL_NEEDS_RESULT = "terminal aggregation status needs result_ref"
REFERENCE_MISMATCH = "aggregation reference or digest does not match persisted bytes"
EVIDENCE_MISMATCH = "aggregation evidence does not match the persisted result"

_REPORT_FIELDS = frozenset(
    {
        "run_id",
        "sequence",
        "workorder_ref",
        "workorder_digest",
        "trigger",
        "tasks",
        "contradictions",
        "unresolved_questions",
    }
)
_ENTRY_REQUIRED = frozenset(
    {"task_id", "status", "in_head", "evidence_refs", "findings"}
)
_ENTRY_OPTIONAL = frozenset(
    {"claim_ref", "claim_digest", "result_ref", "result_digest"}
)
# Status only moves forward: not_started, missing, then a terminal status (rank 2).
_STATUS_RANK = {"not_started": 0, "missing": 1}


def _text_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _check_trigger(run: RunPaths, trigger: Any) -> None:
    if not isinstance(trigger, dict) or not set(trigger) <= {"text", "ref", "digest"}:
        raise ContractError(INVALID_TRIGGER)
    _required_text(trigger, "text", "aggregation trigger text")
    if ("ref" in trigger) != ("digest" in trigger):
        raise ContractError(INVALID_TRIGGER)
    if "ref" in trigger:
        _check_trigger_ref(run, trigger["ref"], trigger["digest"])


def _check_trigger_ref(run: RunPaths, ref: Any, digest: Any) -> None:
    if not isinstance(ref, str) or not isinstance(digest, str):
        raise ContractError(INVALID_TRIGGER)
    # Spec §3: the ref is spelled inside this Run and resolves inside it.
    if not ref.startswith(f"{run.directory}/") or not _resolve(
        run.state / ref, "trigger"
    ).is_relative_to(_resolve(run.state / run.directory, "run")):
        raise ContractError(INVALID_TRIGGER)
    if _load_with_digest(run.state, ref, require_digest=False)[1] != digest:
        raise ContractError(TRIGGER_MISMATCH)


def _check_identity(
    run: RunPaths, snap: Snapshot, report: dict[str, Any], number: int
) -> None:
    head = snap.head
    if report["run_id"] != run.run_id:
        raise ContractError(REPORT_RUN_MISMATCH)
    if type(report["sequence"]) is not int or report["sequence"] != number:
        raise ContractError(REPORT_SLOT_MISMATCH)
    if (
        head is None
        or report["workorder_ref"] != head.ref
        or report["workorder_digest"] != head.digest
    ):
        raise ContractError(REPORT_STALE_HEAD)


def _check_header(
    run: RunPaths, snap: Snapshot, report: dict[str, Any], number: int
) -> None:
    if set(report) != _REPORT_FIELDS:
        raise ContractError(INVALID_REPORT_FIELDS)
    _check_identity(run, snap, report, number)
    _check_trigger(run, report["trigger"])
    if not (
        _text_list(report["contradictions"])
        and _text_list(report["unresolved_questions"])
    ):
        raise ContractError(INVALID_REPORT_LISTS)


def _check_entry_shape(entry: Any) -> None:
    if (
        not isinstance(entry, dict)
        or not _ENTRY_REQUIRED <= set(entry) <= _ENTRY_REQUIRED | _ENTRY_OPTIONAL
        or not isinstance(entry["task_id"], str)
        or type(entry["in_head"]) is not bool
        or not isinstance(entry["status"], str)
        or entry["status"] not in REPORT_STATUSES
        or not isinstance(entry["findings"], str)
        or not isinstance(entry["evidence_refs"], list)
    ):
        raise ContractError(INVALID_REPORT_ENTRY)


def _check_entry_status(entry: dict[str, Any], expected: dict[str, Any]) -> None:
    """A terminal status must be exact; others may lag but never run ahead (V2R-003)."""
    status, persisted = entry["status"], expected["status"]
    if entry["in_head"] != expected["in_head"]:
        raise ContractError(IN_HEAD_MISMATCH)
    if status in RESULT_STATUSES:
        if status != persisted:
            raise ContractError(TERMINAL_INEXACT)
    elif _STATUS_RANK[status] > _STATUS_RANK.get(persisted, 2):
        raise ContractError(STATUS_AHEAD)


def _check_entry_refs(entry: dict[str, Any], expected: dict[str, Any]) -> None:
    """Refs appear exactly when the reported status implies them, and are exact."""
    status = entry["status"]
    for label, implied in (
        ("claim", status != "not_started"),
        ("result", status in RESULT_STATUSES),
    ):
        given = (entry.get(f"{label}_ref"), entry.get(f"{label}_digest"))
        wanted = (None, None)
        if implied:
            wanted = (expected.get(f"{label}_ref"), expected.get(f"{label}_digest"))
        if given != wanted:
            missing = label == "result" and implied and given == (None, None)
            raise ContractError(
                TERMINAL_NEEDS_RESULT if missing else REFERENCE_MISMATCH
            )


def _check_entry_evidence(entry: dict[str, Any], result: Stored | None) -> None:
    """Cited evidence is a subset of what the kernel hashed into the result."""
    persisted = [] if result is None else result.record["evidence"]
    cited = entry["evidence_refs"]
    if (
        not all(
            isinstance(item, dict) and set(item) == {"ref", "sha256"} for item in cited
        )
        or any(item not in persisted for item in cited)
        or (cited and "result_ref" not in entry)
    ):
        raise ContractError(EVIDENCE_MISMATCH)


def _check_tasks(snap: Snapshot, report: dict[str, Any]) -> None:
    given = report["tasks"]
    if not isinstance(given, list):
        raise ContractError(INVALID_REPORT_TASKS)
    for entry in given:
        _check_entry_shape(entry)
    ids = [entry["task_id"] for entry in given]
    expected = expected_entries(snap)
    if len(ids) != len(set(ids)) or set(ids) != set(expected):
        raise ContractError(COVERAGE)
    for entry in given:
        task_id = entry["task_id"]
        _check_entry_status(entry, expected[task_id])
        _check_entry_refs(entry, expected[task_id])
        records = snap.history.tasks.get(task_id)
        tip = records.tip if records else None
        _check_entry_evidence(entry, tip.result if tip else None)


def record_aggregation(
    state_root: str | Path,
    run_ref: str,
    report: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish report ``sequence`` as the next slot; it may lag persisted state."""
    run = open_run(state_root, run_ref, source_root)
    with open_for_write(run):
        report = require_object(report)
        snap = load_snapshot(run)
        sequence = report.get("sequence")
        if type(sequence) is int and 1 <= sequence <= len(snap.reports):
            return publish(run, f"aggregations/{sequence}.json", report)
        _check_header(run, snap, report, len(snap.reports) + 1)
        _check_tasks(snap, report)
        return publish(run, f"aggregations/{sequence}.json", report)
