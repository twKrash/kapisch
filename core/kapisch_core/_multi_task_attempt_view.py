"""The report-facing view of a task's persisted attempts (spec §4.5).

Status and aggregation both ask what a report may say about attempt ``k``; this is
the one place that derives it, from the persisted attempts alone.
"""

from __future__ import annotations

from typing import Any

from ._multi_task_attempts import RESULT_STATUSES
from ._multi_task_store import Attempt, Stored, TaskRecords
from ._protocol_formats import is_sha256_digest
from ._task_artifacts import _REF, ContractError

REPORT_STATUSES = frozenset({"not_started", "missing", *RESULT_STATUSES})
INVALID_REPORT_ENTRY = "invalid aggregation task entry"
STATUS_AHEAD = "aggregation status is ahead of persisted state"
EVIDENCE_MISMATCH = "aggregation evidence does not match the persisted result"
EARLIER_MISMATCH = "aggregation earlier attempts do not match persisted attempts"
IN_HEAD_MISMATCH = "aggregation in_head does not match the head WorkOrder"
TERMINAL_INEXACT = "terminal aggregation status must equal the persisted result"
TERMINAL_NEEDS_RESULT = "terminal aggregation status needs result_ref"
REFERENCE_MISMATCH = "aggregation reference or digest does not match persisted bytes"

REPORT_FIELDS = frozenset(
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
_REPORT_ENTRY_REQUIRED = frozenset(
    {"task_id", "status", "in_head", "evidence_refs", "findings"}
)
_REPORT_ENTRY_OPTIONAL = frozenset(
    {"claim_ref", "claim_digest", "result_ref", "result_digest", "earlier_attempts"}
)
_STATUS_RANK = {"not_started": 0, "missing": 1}

# What identifies an attempt in a report, without the aggregator's own citations.
ATTEMPT_KEYS = (
    "claim_ref",
    "claim_digest",
    "result_ref",
    "result_digest",
    "status",
)


def attempt_entry(records: TaskRecords, count: int) -> dict[str, Any]:
    """Status and refs of the task after its first ``count`` attempts.

    ``count`` is 0 (not started) or at most the persisted attempt count. An open
    attempt is ``missing`` and has no result refs.
    """
    if count == 0:
        return {"status": "not_started"}
    attempt = records.attempts[count - 1]
    entry: dict[str, Any] = {
        "status": "missing",
        "claim_ref": attempt.claim.ref,
        "claim_digest": attempt.claim.digest,
    }
    if attempt.result is not None:
        entry |= {
            "status": attempt.result.record["status"],
            "result_ref": attempt.result.ref,
            "result_digest": attempt.result.digest,
        }
    return entry


_ITEM_FIELDS = frozenset({*ATTEMPT_KEYS, "evidence_refs"})


def reported_count(entry: dict[str, Any]) -> int:
    """The attempt an entry describes: 0 when not started, else its earlier ones plus one."""
    if entry.get("status") == "not_started":
        return 0
    return len(entry.get("earlier_attempts", [])) + 1


def reported_attempt(reported: dict[str, Any], records: TaskRecords) -> Attempt | None:
    """The attempt a validated report entry describes, which may be behind the tip."""
    count = reported_count(reported)
    return records.attempts[count - 1] if 0 < count <= len(records.attempts) else None


def valid_earlier_shape(entry: dict[str, Any]) -> bool:
    """``earlier_attempts`` is absent, or non-empty and after a started attempt."""
    if "earlier_attempts" not in entry:
        return True
    items = entry["earlier_attempts"]
    return (
        entry.get("status") != "not_started"
        and isinstance(items, list)
        and bool(items)
        and all(
            isinstance(item, dict)
            and set(item) == _ITEM_FIELDS
            and all(type(item[key]) is str for key in ATTEMPT_KEYS)
            and isinstance(item["evidence_refs"], list)
            for item in items
        )
    )


def check_cited(cited: list[Any], result: Stored | None) -> None:
    """Cited evidence is a subset of what the kernel hashed into the result."""
    persisted = [] if result is None else result.record["evidence"]
    if not all(
        isinstance(item, dict) and set(item) == {"ref", "sha256"} for item in cited
    ) or any(item not in persisted for item in cited):
        raise ContractError(EVIDENCE_MISMATCH)


def check_earlier(entry: dict[str, Any], records: TaskRecords) -> None:
    """An entry's earlier attempts are the persisted ones and cite only their own evidence.

    Also refuses an entry that describes an attempt beyond the persisted ones.
    """
    if not valid_earlier_shape(entry):
        raise ContractError(INVALID_REPORT_ENTRY)
    if reported_count(entry) > len(records.attempts):
        raise ContractError(STATUS_AHEAD)
    for count, item in enumerate(entry.get("earlier_attempts", []), start=1):
        if {key: item[key] for key in ATTEMPT_KEYS} != attempt_entry(records, count):
            raise ContractError(EARLIER_MISMATCH)
        check_cited(item["evidence_refs"], records.attempts[count - 1].result)


def _valid_report_entry_types(entry: dict[str, Any]) -> bool:
    return (
        isinstance(entry["task_id"], str)
        and type(entry["in_head"]) is bool
        and isinstance(entry["status"], str)
        and entry["status"] in REPORT_STATUSES
        and isinstance(entry["findings"], str)
        and isinstance(entry["evidence_refs"], list)
    )


def valid_text_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def valid_trigger_shape(trigger: Any) -> bool:
    if not isinstance(trigger, dict) or not set(trigger) <= {"text", "ref", "digest"}:
        return False
    text = trigger.get("text")
    if not isinstance(text, str) or not text.strip():
        return False
    if ("ref" in trigger) != ("digest" in trigger):
        return False
    if "ref" not in trigger:
        return True
    ref, digest = trigger["ref"], trigger["digest"]
    return (
        isinstance(ref, str)
        and _REF.fullmatch(ref) is not None
        and is_sha256_digest(digest)
    )


def check_entry_shape(entry: Any) -> None:
    if (
        not isinstance(entry, dict)
        or not _REPORT_ENTRY_REQUIRED
        <= set(entry)
        <= _REPORT_ENTRY_REQUIRED | _REPORT_ENTRY_OPTIONAL
        or not _valid_report_entry_types(entry)
        or not valid_earlier_shape(entry)
    ):
        raise ContractError(INVALID_REPORT_ENTRY)


def _check_entry_status(entry: dict[str, Any], expected: dict[str, Any]) -> None:
    """A terminal status must be exact; others may lag but never run ahead."""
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
        keys = (f"{label}_ref", f"{label}_digest")
        given = tuple(entry.get(key) for key in keys)
        if not implied:
            if any(key in entry for key in keys):
                raise ContractError(REFERENCE_MISMATCH)
            continue
        if given != tuple(expected.get(key) for key in keys):
            missing = label == "result" and given == (None, None)
            raise ContractError(
                TERMINAL_NEEDS_RESULT if missing else REFERENCE_MISMATCH
            )


def _check_entry_evidence(entry: dict[str, Any], result: Stored | None) -> None:
    """The entry cites evidence only through a result binding it also names."""
    if entry["evidence_refs"] and "result_ref" not in entry:
        raise ContractError(EVIDENCE_MISMATCH)
    check_cited(entry["evidence_refs"], result)


def check_report_entry(entry: Any, records: TaskRecords, in_head: bool) -> None:
    """Reconstruct one report entry from persisted attempts, preserving lag."""
    check_entry_shape(entry)
    check_earlier(entry, records)
    count = reported_count(entry)
    expected = {"in_head": in_head, **attempt_entry(records, count)}
    _check_entry_status(entry, expected)
    _check_entry_refs(entry, expected)
    _check_entry_evidence(entry, records.attempts[count - 1].result if count else None)
