"""Attempt chains: every claim and result of a task, judged from persisted values.

Layering: this module sits above the store and the schema and below the records
module. It reads no Git, report or gate; a claim's gate binding is checked here only
for shape and order, and the snapshot resolves it against the persisted gates.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from ._multi_task_effects import (
    _EFFECT_RELEASES,
    _UNCERTAIN_EFFECTS,
    valid_effects,
)
from ._multi_task_schema import (
    _LOCAL_EXECUTION_ONLY,
    REPOSITORY_MODES,
    task_entries,
    within_write_targets,
)
from ._multi_task_schema import OUTSIDE_TARGETS as _OUTSIDE_TARGETS
from ._multi_task_store import Attempt, RunPaths, Stored, TaskRecords, slot_number
from ._protocol_formats import is_capability_supported, is_sha256_digest
from ._review_decisions import _is_binding
from ._task_artifacts import _REF, ContractError, _is_commit, _required_id
from ._task_governing_inputs import merge_governing_inputs
from .review_report import REVIEW_LENSES

RESULT_STATUSES = frozenset({"succeeded", "failed", "interrupted", "cancelled"})
# Only these may be followed by a retry. A cancelled attempt is never retried: the
# kernel cannot tell an operator stop from an adapter cancel.
RETRYABLE_STATUSES = frozenset({"failed", "interrupted"})
# Total attempts per task, counting every published claim. Not stored in the Run.
MAX_ATTEMPTS = 3

INVALID_CLAIM = "invalid claim record"
INVALID_RESULT = "invalid result record"
UNKNOWN_CLAIM_WORKORDER = "claim binds an unknown WorkOrder"
ATTEMPT_LIMIT = "attempt limit exceeded"
NOT_RETRYABLE = "attempt is not retryable"
BROKEN_RETRY_LINK = "retry does not link the preceding result"
BASELINE_CHANGED = "retry changes the base commit"
INPUTS_CHANGED = "retry changes a governing input"
BINDING_MOVED_BACK = "retry binds an earlier WorkOrder or gate"
DUPLICATE_ATTEMPT = "attempt identity is not unique in the Run"
WORKSPACE_OCCUPIED = "workspace is occupied by an open claim"

_REMEDIATION = "review_remediation"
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
_RESULT_FIELDS = frozenset(
    {
        "run_id",
        "task_id",
        "attempt_seq",
        "attempt_id",
        "claim_ref",
        "claim_digest",
        "status",
        "worker_invoked",
        "reason",
        "evidence",
        "scope_violations",
    }
)
_RESULT_FIELDS_WRITE = _RESULT_FIELDS | {"outputs"}
_ATTEMPT_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_SLOT = re.compile(r"[1-9][0-9]*")
# (WorkOrder revision slot, gate slot, review prefix); 0 for no gate or no review.
_Bound = tuple[int, int, int]
_Index = dict[tuple[str, str], Stored]  # (ref, digest) -> WorkOrder revision


def new_attempt_id() -> str:
    """A time-ordered UUIDv7, so attempt identities sort by creation."""
    return str(uuid.uuid7())


def _is_slot(value: Any, slot: int) -> bool:
    """An exact integer; ``True`` and ``1.0`` never stand for slot 1."""
    return type(value) is int and value == slot


def _gate_slot(run: RunPaths, claim: dict[str, Any]) -> int | None:
    """0 for no gate, the gate's slot for a well-formed binding, else ``None``."""
    ref, digest = claim["gate_ref"], claim["gate_digest"]
    if (ref, digest) == (None, None):
        return 0
    prefix, suffix = f"{run.directory}/gates/", ".json"
    if not (
        isinstance(ref, str)
        and ref.startswith(prefix)
        and ref.endswith(suffix)
        and _SLOT.fullmatch(ref[len(prefix) : -len(suffix)])
        and is_sha256_digest(digest)
    ):
        return None
    try:
        return int(ref[len(prefix) : -len(suffix)])
    except ValueError:  # beyond Python's integer-string digit limit
        return None


def _claim_identity(
    run: RunPaths, task_id: str, slot: int, claim: dict[str, Any]
) -> bool:
    attempt = claim["attempt_id"]
    return (
        claim["run_id"] == run.run_id
        and claim["task_id"] == task_id
        and _is_slot(claim["attempt_seq"], slot)
        and isinstance(attempt, str)
        and bool(_ATTEMPT_ID.fullmatch(attempt))
        and claim["output_ref"] == f"{run.directory}/tasks/{task_id}/outputs/{attempt}/"
    )


def _valid_workspace_id(value: Any) -> bool:
    if type(value) is not str:
        return False
    try:
        _required_id({"workspace_id": value}, "workspace_id", "workspace identity")
    except ContractError:
        return False
    return True


def valid_remediation(value: Any) -> bool:
    """The exact shape of a claim's ``review_remediation``."""
    return (
        type(value) is dict
        and value.keys() == {"lens", "report", "decision"}
        and type(value["lens"]) is str
        and value["lens"] in REVIEW_LENSES
        and _is_binding(value["report"])
        and _is_binding(value["decision"])
    )


def _valid_claim(run: RunPaths, task_id: str, slot: int, claim: dict[str, Any]) -> bool:
    # Slot 1 has no ``retry_of``; every later slot links its predecessor, and binds
    # releases when that reported effects (``validate_releases`` checks them).
    fields = _CLAIM_FIELDS if slot == 1 else _CLAIM_FIELDS | {"retry_of"}
    optional = {"review_seq"}
    if slot > 1:
        optional |= {_EFFECT_RELEASES, _REMEDIATION}
    if _REMEDIATION in claim and not valid_remediation(claim[_REMEDIATION]):
        return False
    review_seq = claim.get("review_seq", 1)
    return (
        set(claim) - optional == fields
        and type(review_seq) is int
        and review_seq >= 1
        and _claim_identity(run, task_id, slot, claim)
        and claim["mode"] in REPOSITORY_MODES
        and all(
            isinstance(claim[key], str) for key in ("workorder_ref", "workorder_digest")
        )
        and _valid_workspace_id(claim["workspace_id"])
        and _is_commit(claim["base_commit"])
        and isinstance(claim["capabilities"], dict)
        and is_capability_supported(claim["capabilities"].get(_LOCAL_EXECUTION_ONLY))
        and _gate_slot(run, claim) is not None
    )


def valid_report(record: dict[str, Any]) -> bool:
    """The adapter's report fields: one rule for recording a result and reading it back."""
    status, reason = record.get("status"), record.get("reason")
    return (
        isinstance(status, str)
        and status in RESULT_STATUSES
        and type(record.get("worker_invoked")) is bool
        and isinstance(reason, str)
        and bool(reason.strip())
        and (
            _UNCERTAIN_EFFECTS not in record
            or valid_effects(record[_UNCERTAIN_EFFECTS])
        )
    )


def _valid_evidence(value: Any, output_ref: str) -> bool:
    if not isinstance(value, list):
        return False
    seen: set[str] = set()
    for item in value:
        if not (
            isinstance(item, dict)
            and set(item) == {"ref", "sha256"}
            and type(item["ref"]) is str
            and _REF.fullmatch(item["ref"]) is not None
            and item["ref"].startswith(output_ref)
            and is_sha256_digest(item["sha256"])
        ):
            return False
        if item["ref"] in seen:
            return False
        seen.add(item["ref"])
    return True


def _valid_violations(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, dict)
        and set(item) == {"path", "reason"}
        and type(item["path"]) is str
        and bool(item["path"])
        and type(item["reason"]) is str
        and bool(item["reason"].strip())
        for item in value
    )


def _valid_outputs(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    previous: str | None = None
    for item in value:
        if not isinstance(item, dict):
            return False
        path, kind = item.get("path"), item.get("kind")
        if type(path) is not str:
            return False
        try:
            path.encode("utf-8")
        except UnicodeEncodeError:
            return False
        parts = path.split("/")
        if "\x00" in path or any(part in ("", ".", "..") for part in parts):
            return False
        # Strictly ascending also excludes a duplicate path.
        if previous is not None and path <= previous:
            return False
        previous = path
        if kind == "deletion":
            if set(item) != {"path", "kind"}:
                return False
        elif kind == "file":
            if not {"path", "kind"} <= set(item) <= {"path", "kind", "sha256"}:
                return False
            if "sha256" in item and not is_sha256_digest(item["sha256"]):
                return False
        else:
            return False
    return True


def _valid_output_scope(
    outputs: list[dict[str, Any]], violations: list[dict[str, Any]], targets: list[str]
) -> bool:
    declared = {(item["path"], item["reason"]) for item in violations}
    return all(
        within_write_targets(item["path"], targets)
        or (item["path"], _OUTSIDE_TARGETS) in declared
        for item in outputs
    )


def _valid_result(
    claim: Stored,
    result: Stored,
    task_id: str,
    slot: int,
    task_entry: dict[str, Any],
) -> bool:
    """A result names its own task and attempt and the exact claim it ends."""
    record, claimed = result.record, claim.record
    if not isinstance(record, dict):
        return False
    fields = _RESULT_FIELDS_WRITE if claimed["mode"] == "write" else _RESULT_FIELDS
    if not (
        set(record) - {_UNCERTAIN_EFFECTS} == fields
        and valid_report(record)
        and _valid_evidence(record.get("evidence"), claimed["output_ref"])
        and _valid_violations(record.get("scope_violations"))
    ):
        return False
    if claimed["mode"] == "write":
        outputs = record["outputs"]
        if not _valid_outputs(outputs) or not _valid_output_scope(
            outputs, record["scope_violations"], task_entry["write_targets"]
        ):
            return False
    return (
        record.get("task_id") == task_id
        and record.get("run_id") == claimed["run_id"]
        and _is_slot(record.get("attempt_seq"), slot)
        and record.get("attempt_id") == claimed["attempt_id"]
        and (record.get("claim_ref"), record.get("claim_digest"))
        == (claim.ref, claim.digest)
    )


def require_valid_result(
    claim: Stored,
    record: dict[str, Any],
    task_id: str,
    slot: int,
    task_entry: dict[str, Any],
) -> None:
    """Refuse a result replay would reject: producer and replay share one validator.

    Only ``record`` is read, so the not yet published result needs no ref or digest.
    """
    if not _valid_result(claim, Stored("", "", record), task_id, slot, task_entry):
        raise ContractError(f"{INVALID_RESULT}: {task_id}")


def _revision_index(revisions: list[Stored]) -> _Index:
    return {(stored.ref, stored.digest): stored for stored in revisions}


def _bound_entry(index: _Index, claim: dict[str, Any]) -> tuple[Stored, dict[str, Any]]:
    """The WorkOrder a claim binds by ref and digest, and the task entry in it."""
    work = index.get((claim["workorder_ref"], claim["workorder_digest"]))
    entry = None if work is None else task_entries(work.record).get(claim["task_id"])
    if work is None or entry is None:
        raise ContractError(UNKNOWN_CLAIM_WORKORDER)
    return work, entry


def claimed_workorder(revisions: list[Stored], claim: Stored) -> Stored:
    """The exact revision a persisted claim binds."""
    return _bound_entry(_revision_index(revisions), claim.record)[0]


def claimed_task(revisions: list[Stored], claim: Stored) -> dict[str, Any]:
    """The task entry exactly as the WorkOrder its claim binds had it."""
    return _bound_entry(_revision_index(revisions), claim.record)[1]


def _check_claim(
    run: RunPaths,
    task_id: str,
    slot: int,
    claim: Stored,
    index: _Index,
    seen: set[str],
) -> _Bound:
    """Shape, identity, WorkOrder binding and Run-wide uniqueness of one claim."""
    record = claim.record
    if not _valid_claim(run, task_id, slot, record):
        raise ContractError(f"{INVALID_CLAIM}: {task_id}")
    work, entry = _bound_entry(index, record)
    if (
        entry["repository_access"]["mode"] != record["mode"]
        or entry["scope_result"] != "in_scope"
    ):
        raise ContractError(f"{INVALID_CLAIM}: {task_id}")
    if not all(
        is_capability_supported(record["capabilities"].get(name))
        for name in [*entry["required_capabilities"], _LOCAL_EXECUTION_ONLY]
    ):
        raise ContractError(f"{INVALID_CLAIM}: {task_id}")
    if record["attempt_id"] in seen:
        raise ContractError(f"{DUPLICATE_ATTEMPT}: {task_id}")
    seen.add(record["attempt_id"])
    gate = _gate_slot(run, record)
    assert gate is not None  # _valid_claim accepted the binding
    return slot_number(work), gate, record.get("review_seq", 0)


def _check_successor(
    task_id: str,
    previous: Attempt,
    claim: Stored,
    bound: _Bound,
    previous_bound: _Bound,
) -> None:
    """A retry follows a failed or interrupted result, or a success a review
    remediation names, and keeps its baseline."""
    result = previous.result
    followed = ("succeeded",) if _REMEDIATION in claim.record else RETRYABLE_STATUSES
    if result is None or result.record["status"] not in followed:
        raise ContractError(f"{NOT_RETRYABLE}: {task_id}")
    # The digest is over the raw bytes of the stored result, never a re-encoding.
    if claim.record["retry_of"] != {"ref": result.ref, "digest": result.digest}:
        raise ContractError(f"{BROKEN_RETRY_LINK}: {task_id}")
    if claim.record["base_commit"] != previous.claim.record["base_commit"]:
        raise ContractError(f"{BASELINE_CHANGED}: {task_id}")
    if any(now < before for now, before in zip(bound, previous_bound)):
        raise ContractError(f"{BINDING_MOVED_BACK}: {task_id}")


def _check_chain(
    run: RunPaths,
    task_id: str,
    attempts: tuple[Attempt, ...],
    index: _Index,
    seen: set[str],
) -> None:
    if len(attempts) > MAX_ATTEMPTS:
        raise ContractError(f"{ATTEMPT_LIMIT}: {task_id}")
    previous: tuple[Attempt, _Bound] | None = None
    inputs: dict[str, str] = {}
    for slot, attempt in enumerate(attempts, start=1):
        bound = _check_claim(run, task_id, slot, attempt.claim, index, seen)
        if previous is not None:
            _check_successor(task_id, previous[0], attempt.claim, bound, previous[1])
        work, entry = _bound_entry(index, attempt.claim.record)
        merged = merge_governing_inputs(inputs, work.record["governing_inputs"])
        if merged is None:
            raise ContractError(f"{INPUTS_CHANGED}: {task_id}")
        inputs = merged
        if attempt.result is not None and not _valid_result(
            attempt.claim, attempt.result, task_id, slot, entry
        ):
            raise ContractError(f"{INVALID_RESULT}: {task_id}")
        previous = (attempt, bound)


def inputs_compatible(
    revisions: list[Stored], attempts: tuple[Attempt, ...], head: Stored
) -> bool:
    """Whether the head keeps every governing path the attempts bound at its digest.

    The cumulative rule of ``_check_chain``, applied before a claim is published.
    """
    inputs: dict[str, str] = {}
    for work in [*(claimed_workorder(revisions, a.claim) for a in attempts), head]:
        merged = merge_governing_inputs(inputs, work.record["governing_inputs"])
        if merged is None:
            return False
        inputs = merged
    return True


def workspace_conflicts(
    workspace_id: str,
    mode: str,
    other_workspace_id: str,
    other_mode: str,
) -> bool:
    """Whether a claim and another open claim conflict on one workspace."""
    return workspace_id == other_workspace_id and "write" in (mode, other_mode)


def validate_attempts(
    run: RunPaths, tasks: dict[str, TaskRecords], revisions: list[Stored]
) -> None:
    """Fail closed unless every task's attempts form a valid chain.

    Attempt identities are unique across the whole Run, not only within one task;
    open workspace tips obey the same exclusivity rule as live admission.
    """
    index = _revision_index(revisions)
    seen: set[str] = set()
    for task_id, records in tasks.items():
        _check_chain(run, task_id, records.attempts, index, seen)
    open_claims: list[Stored] = []
    for records in tasks.values():
        tip = records.tip
        if tip is not None and tip.result is None:
            open_claims.append(tip.claim)
    for position, claim in enumerate(open_claims):
        record = claim.record
        for other in open_claims[:position]:
            other_record = other.record
            if workspace_conflicts(
                record["workspace_id"],
                record["mode"],
                other_record["workspace_id"],
                other_record["mode"],
            ):
                raise ContractError(WORKSPACE_OCCUPIED)
