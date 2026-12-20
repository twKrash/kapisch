"""Aggregation reports (spec §4.5).

The aggregator supplies the report; the kernel checks shape, identity, coverage and
digests. A report is evidence, never acceptance, and may lag persisted state.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_attempt_view import check_entry_shape, check_report_entry
from ._multi_task_records import open_run
from ._multi_task_snapshot import Snapshot, load_snapshot
from ._multi_task_status import expected_entries
from ._multi_task_store import (
    RunPaths,
    Stored,
    TaskRecords,
    open_for_write,
    owned_json_outcome,
    publish,
)
from ._task_artifacts import ContractError, _load_with_digest, _required_text, _resolve

INVALID_REPORT_FIELDS = "invalid aggregation report fields"
REPORT_RUN_MISMATCH = "aggregation run mismatch"
REPORT_SLOT_MISMATCH = "aggregation sequence does not match its slot"
REPORT_STALE_HEAD = "aggregation does not name the head WorkOrder"
INVALID_TRIGGER = "invalid aggregation trigger"
TRIGGER_MISMATCH = "aggregation trigger does not match persisted bytes"
INVALID_REPORT_LISTS = "invalid aggregation lists"
INVALID_REPORT_TASKS = "invalid aggregation tasks"
COVERAGE = "aggregation does not cover every task ever published"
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


def _check_tasks(snap: Snapshot, report: dict[str, Any]) -> None:
    given = report["tasks"]
    if not isinstance(given, list):
        raise ContractError(INVALID_REPORT_TASKS)
    for entry in given:
        check_entry_shape(entry)
    expected = expected_entries(snap)
    ids = [entry["task_id"] for entry in given]
    if len(ids) != len(set(ids)) or set(ids) != set(expected):
        raise ContractError(COVERAGE)
    for entry in given:
        task_id = entry["task_id"]
        records = snap.history.tasks.get(task_id, TaskRecords())
        check_report_entry(entry, records, expected[task_id]["in_head"])


def record_aggregation(
    state_root: str | Path,
    run_ref: str,
    report: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish report ``sequence`` as the next slot; it may lag persisted state."""
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(report)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        report = owned
        snap = load_snapshot(run)
        sequence = report.get("sequence")
        if type(sequence) is int and 1 <= sequence <= len(snap.reports):
            return publish(run, f"aggregations/{sequence}.json", report)
        _check_header(run, snap, report, len(snap.reports) + 1)
        _check_tasks(snap, report)
        return publish(run, f"aggregations/{sequence}.json", report)
