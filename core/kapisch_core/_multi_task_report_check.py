"""Whether a persisted aggregation report still describes the Run it was built on."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from ._multi_task_attempt_view import (
    REPORT_FIELDS,
    check_entry_shape,
    check_report_entry,
    reported_count,
    valid_text_list,
    valid_trigger_shape,
)
from ._multi_task_attempts import claimed_workorder
from ._multi_task_records import History
from ._multi_task_schema import task_entries
from ._multi_task_store import Stored, TaskRecords, slot_number
from ._task_artifacts import ContractError

INVALID_REPORT = "invalid aggregation report record"


def _report_header(report: Stored) -> dict[str, Any]:
    """Validate the static report fields without re-reading mutable files."""
    record = report.record
    if not isinstance(record, dict) or set(record) != REPORT_FIELDS:
        raise ContractError(INVALID_REPORT)
    if type(record.get("sequence")) is not int or record["sequence"] != slot_number(
        report
    ):
        raise ContractError(INVALID_REPORT)
    if not (
        valid_text_list(record.get("contradictions"))
        and valid_text_list(record.get("unresolved_questions"))
        and valid_trigger_shape(record.get("trigger"))
    ):
        raise ContractError(INVALID_REPORT)
    tasks = record.get("tasks")
    if not isinstance(tasks, list):
        raise ContractError(INVALID_REPORT)
    for entry in tasks:
        check_entry_shape(entry)
    return record


def report_target(
    record: dict[str, Any], history: History
) -> tuple[int, Stored, list[Any]]:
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
    if record.get("run_id") != work.record["run_id"]:
        raise ContractError(INVALID_REPORT)
    trigger = record["trigger"]
    if "ref" in trigger and not trigger["ref"].startswith(
        f".kapisch/runs/{work.record['run_id']}/"
    ):
        raise ContractError(INVALID_REPORT)
    tasks = record["tasks"]
    expected_ids = {
        task["task_id"]
        for revision in history.revisions[: index + 1]
        for task in revision.record["tasks"]
    }
    ids = [entry["task_id"] for entry in tasks]
    if len(ids) != len(set(ids)) or set(ids) != expected_ids:
        raise ContractError(INVALID_REPORT)
    return index, work, tasks


def _claim_gate_slot(claim: dict[str, Any]) -> int | None:
    ref = claim["gate_ref"]
    return None if ref is None else int(PurePosixPath(ref).stem)


def _report_rules(report: Stored, history: History) -> None:
    """Validate a persisted report against the attempts and WorkOrder it describes."""
    record = _report_header(report)
    index, work, tasks = report_target(record, history)
    in_head = set(task_entries(work.record))
    target_slot = index + 1
    report_slot = slot_number(report)
    for entry in tasks:
        task_id = entry["task_id"]
        records = history.tasks.get(task_id, TaskRecords())
        check_report_entry(entry, records, task_id in in_head)
        count = reported_count(entry)
        for attempt in records.attempts[:count]:
            claim_work = claimed_workorder(history.revisions, attempt.claim)
            if slot_number(claim_work) > target_slot:
                raise ContractError(INVALID_REPORT)
            gate_slot = _claim_gate_slot(attempt.claim.record)
            if gate_slot is not None and gate_slot >= report_slot:
                raise ContractError(INVALID_REPORT)


def require_report_attempts(report: Stored, history: History) -> None:
    try:
        _report_rules(report, history)
    except ContractError as exc:
        raise ContractError(INVALID_REPORT) from exc
