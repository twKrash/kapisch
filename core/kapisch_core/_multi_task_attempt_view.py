"""The report-facing view of a task's persisted attempts (spec §4.5).

Status and aggregation both ask what a report may say about attempt ``k``; this is
the one place that derives it, from the persisted attempts alone.
"""

from __future__ import annotations

from typing import Any

from ._multi_task_store import Stored, TaskRecords
from ._task_artifacts import ContractError

INVALID_REPORT_ENTRY = "invalid aggregation task entry"
STATUS_AHEAD = "aggregation status is ahead of persisted state"
EVIDENCE_MISMATCH = "aggregation evidence does not match the persisted result"
EARLIER_MISMATCH = "aggregation earlier attempts do not match persisted attempts"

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
