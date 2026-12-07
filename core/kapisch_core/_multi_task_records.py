"""Expanded Run envelope, format routing and WorkOrder record rules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ._multi_task_schema import DUPLICATE_TASK, task_entries, validate_workorder_shape
from ._multi_task_store import (
    RunPaths,
    Stored,
    TaskRecords,
    check_run_root,
    load_decisions,
    load_numbered,
    load_tasks,
    slot_number,
)
from ._task_artifacts import (
    _RUN_ID,
    ContractError,
    _load,
    _serialize_json,
)
from ._task_authority import _validate_workorder_binding
from ._task_decisions import (
    _MISSING_DECISION,
    _DecisionRecord,
    _validate_decision_fields,
)
from ._task_governing_inputs import (
    _validate_governing_inputs,
    _validated_governing_inputs,
)
from ._task_roots import _validated_roots

FORMAT = "multi_task_dag_v1"

INVALID_RUN_IDENTITY = "invalid Run identity"
RUN_REF_MISMATCH = "Run identity and portable reference mismatch"
INVALID_FORMAT = "invalid expanded Run format"
INVALID_ENVELOPE = "invalid expanded Run envelope"
INVALID_INITIAL_WORKORDER = "invalid initial WorkOrder reference"
EXPANDED_REJECTED = "expanded Runs require the multi-task API"
WORKORDER_IDENTITY_CHANGED = "WorkOrder identity changed between revisions"
DECISION_REFERENCE_MISMATCH = "decision reference mismatch"
APPLICABILITY_MISSING = "decision applicability is missing, stale, or not applicable"
UNKNOWN_CLAIM_WORKORDER = "claim binds an unknown WorkOrder"
CLAIMED_TASK_FROZEN = "claimed task is frozen"
NEW_APPROVAL_REQUIRED = "revision requires a new approval decision"
DECISION_ALREADY_BOUND = "decision is already bound by an earlier revision"

_ENVELOPE_FIELDS = frozenset({"run_id", "format", "workorder_ref"})
# Edits to these fields never need a new approval (V2R-018/106); frozen when claimed.
_FREE_EDIT_FIELDS = frozenset({"depends_on", "scope_reason"})


def run_directory(run_id: str) -> str:
    return f".kapisch/runs/{run_id}"


def new_envelope(run_id: str) -> dict[str, str]:
    return {
        "run_id": run_id,
        "format": FORMAT,
        "workorder_ref": f"{run_directory(run_id)}/workorders/1.json",
    }


def is_expanded_run(run: dict[str, Any]) -> bool:
    """Route by the Run alone: a revisioned ``workorder_ref`` selects expanded.

    A canonical legacy ``workorder.json`` stays single-task even when the format
    marker is present. A revisioned reference without the exact marker fails closed.
    The format is never inferred from WorkOrder shape.
    """
    ref = run.get("workorder_ref")
    parts = PurePosixPath(ref).parts if isinstance(ref, str) else ()
    revisioned = (
        len(parts) == 5
        and parts[:2] == (".kapisch", "runs")
        and parts[3] == "workorders"
    )
    if revisioned and run.get("format") != FORMAT:
        raise ContractError(INVALID_FORMAT)
    return revisioned


def validate_envelope(
    state_root: Path, run_ref: str, envelope: dict[str, Any] | None = None
) -> dict[str, Any]:
    if envelope is None:
        envelope = _load(state_root, run_ref, require_digest=False)
    run_id = envelope.get("run_id")
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ContractError(INVALID_RUN_IDENTITY)
    if run_ref != f"{run_directory(run_id)}/run.json":
        raise ContractError(RUN_REF_MISMATCH)
    if envelope.get("format") != FORMAT:
        raise ContractError(INVALID_FORMAT)
    if set(envelope) != _ENVELOPE_FIELDS:
        raise ContractError(INVALID_ENVELOPE)
    if envelope["workorder_ref"] != new_envelope(run_id)["workorder_ref"]:
        raise ContractError(INVALID_INITIAL_WORKORDER)
    return envelope


def open_run(state_root: str | Path, run_ref: str, source_root: str | Path) -> RunPaths:
    """The one root opener: validate both roots, then the Run envelope."""
    state, source = _validated_roots(state_root, source_root)
    envelope = validate_envelope(state, run_ref)
    return RunPaths(state, source, envelope["run_id"])


@dataclass(frozen=True)
class History:
    """Persisted authority a WorkOrder revision is judged against."""

    revisions: list[Stored]
    applicability: list[Stored]
    decisions: dict[str, _DecisionRecord]
    tasks: dict[str, TaskRecords]


def decision_records(run: RunPaths) -> dict[str, _DecisionRecord]:
    """Every decision of the Run, validated, keyed by portable reference."""
    records = {}
    for stored in load_decisions(run):
        _validate_decision_fields(stored.record, run.directory, stored.ref)
        records[stored.ref] = _DecisionRecord(stored.ref, stored.digest, stored.record)
    return records


def load_history(run: RunPaths) -> History:
    revisions = load_numbered(run, "workorders")
    for stored in revisions:
        validate_workorder_shape(stored.record, run.run_id, slot_number(stored))
    history = History(
        revisions,
        load_numbered(run, "applicability"),
        decision_records(run),
        load_tasks(run),
    )
    for stored in revisions:
        decision, applicability = _bound_records(history, stored.record)
        # No freshness check: a recorded WorkOrder is judged on its binding alone.
        _validate_workorder_binding(
            run.state,
            stored.record,
            decision.decision,
            decision.digest,
            applicability.record,
        )
    return history


def validate_expanded_run(
    state_root: Path, source_root: Path, run_ref: str, envelope: dict[str, Any]
) -> dict[str, Any]:
    """The validated envelope and the head WorkOrder (``None`` before revision 1)."""
    validate_envelope(state_root, run_ref, envelope)
    run = RunPaths(state_root, source_root, envelope["run_id"])
    check_run_root(run)
    revisions = load_history(run).revisions
    return {"run": envelope, "workorder": revisions[-1].record if revisions else None}


def _canonical(value: dict[str, Any]) -> bytes:
    return _serialize_json(value, "invalid canonical JSON")


def _check_global_task_ids(work: dict[str, Any], history: History) -> None:
    """A task ID never changes case between revisions: no task is ever forgotten."""
    ever = {
        task["task_id"]
        for revision in history.revisions
        for task in revision.record["tasks"]
    }
    folded = {task_id.casefold(): task_id for task_id in ever}
    for task_id in task_entries(work):
        if folded.get(task_id.casefold(), task_id) != task_id:
            raise ContractError(DUPLICATE_TASK)


def _bound_records(
    history: History, work: dict[str, Any]
) -> tuple[_DecisionRecord, Stored]:
    """The persisted decision and applicability a WorkOrder names, by ref and digest."""
    decision = history.decisions.get(work["decision_ref"])
    if decision is None or decision.digest != work["decision_digest"]:
        raise ContractError(_MISSING_DECISION)
    if work["decision_id"] != decision.decision["decision_id"]:
        raise ContractError(DECISION_REFERENCE_MISMATCH)
    applicability = next(
        (s for s in history.applicability if s.ref == work["applicability_ref"]), None
    )
    if applicability is None or applicability.digest != work["applicability_digest"]:
        raise ContractError(APPLICABILITY_MISSING)
    return decision, applicability


def _check_binding(run: RunPaths, history: History, work: dict[str, Any]) -> None:
    decision, applicability = _bound_records(history, work)
    _validated_governing_inputs(decision.decision["governing_inputs"])
    _validate_workorder_binding(
        run.state, work, decision.decision, decision.digest, applicability.record
    )
    _validate_governing_inputs(run.source, work["governing_inputs"])


def _check_claimed_tasks_frozen(work: dict[str, Any], history: History) -> None:
    """A claimed task reappears byte-for-byte as its claim's WorkOrder had it."""
    revisions = {stored.ref: stored.record for stored in history.revisions}
    entries = task_entries(work)
    for task_id, records in history.tasks.items():
        if records.claim is None or task_id not in entries:
            continue
        claim_ref = records.claim.record.get("workorder_ref")
        claimed_work = revisions.get(claim_ref) if isinstance(claim_ref, str) else None
        if claimed_work is None:
            raise ContractError(UNKNOWN_CLAIM_WORKORDER)
        claimed = task_entries(claimed_work).get(task_id)
        if claimed is None or _canonical(claimed) != _canonical(entries[task_id]):
            raise ContractError(f"{CLAIMED_TASK_FROZEN}: {task_id}")


def _approval_relevant(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if k not in _FREE_EDIT_FIELDS}


def _approval_required(work: dict[str, Any], history: History) -> bool:
    """Rule 4: removal, reintroduction with a changed entry, or a changed task other
    than its edges or scope reason. A changed subject or scope cannot reach here:
    the caller's binding check already ties them to this same decision."""
    head = history.revisions[-1].record
    head_entries, entries = task_entries(head), task_entries(work)
    if set(head_entries) - set(entries):
        return True
    last_seen: dict[str, dict[str, Any]] = {}
    for revision in history.revisions:
        last_seen.update(task_entries(revision.record))
    for task_id, entry in entries.items():
        if task_id in head_entries:
            before, after = (
                _approval_relevant(head_entries[task_id]),
                _approval_relevant(entry),
            )
            if _canonical(before) != _canonical(after):
                return True
        elif task_id in last_seen and _canonical(last_seen[task_id]) != _canonical(
            entry
        ):
            return True
    return False


def _check_approval(work: dict[str, Any], history: History) -> None:
    head = history.revisions[-1].record
    bound = {revision.record["decision_id"] for revision in history.revisions}
    if work["decision_id"] == head["decision_id"]:
        if _approval_required(work, history):
            raise ContractError(NEW_APPROVAL_REQUIRED)
    elif work["decision_id"] in bound:
        raise ContractError(DECISION_ALREADY_BOUND)


def validate_revision(run: RunPaths, history: History, work: dict[str, Any]) -> None:
    """Revision rules 1-5 against persisted history; the caller holds the lock."""
    validate_workorder_shape(work, run.run_id, len(history.revisions) + 1)
    if history.revisions:
        first = history.revisions[0].record
        if work["workorder_id"] != first["workorder_id"]:
            raise ContractError(WORKORDER_IDENTITY_CHANGED)
        _check_global_task_ids(work, history)
    _check_binding(run, history, work)
    if history.revisions:
        _check_claimed_tasks_frozen(work, history)
        _check_approval(work, history)
