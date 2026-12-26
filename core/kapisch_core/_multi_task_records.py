"""Expanded Run envelope, format routing and WorkOrder record rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from ._multi_task_attempts import (
    _bound_entry,
    _revision_index,
    validate_attempts,
)
from ._multi_task_effects import validate_observations, validate_releases
from ._multi_task_reviews import validate_stored_review
from ._multi_task_schema import (
    DUPLICATE_TASK,
    task_entries,
    task_lineage,
    validate_workorder_shape,
)
from ._multi_task_store import (
    RunPaths,
    Stored,
    TaskRecords,
    check_run_root,
    load_decisions,
    load_numbered,
    load_tasks,
    locked,
    slot_number,
)
from ._review_decisions import (
    REVIEW_DECISION_TYPES,
    validate_review_decision_target,
)
from ._task_artifacts import (
    _RUN_ID,
    ContractError,
    _load,
    _serialize_json,
)
from ._task_authority import (
    _validate_applicability,
    _validate_governing_binding,
    _validate_workorder_binding,
)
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
from ._task_supersession import _validate_supersession_graph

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
    state, source = _validated_roots(state_root, source_root, exact=True)
    envelope = validate_envelope(state, run_ref)
    return RunPaths(state, source, envelope["run_id"])


@dataclass(frozen=True)
class History:
    """Persisted authority a WorkOrder revision is judged against."""

    revisions: list[Stored]
    applicability: list[Stored]
    decisions: dict[str, _DecisionRecord]
    tasks: dict[str, TaskRecords]
    reviews: list[Stored] = field(default_factory=list)


def decision_records(run: RunPaths) -> dict[str, _DecisionRecord]:
    """Every decision of the Run, validated, keyed by portable reference."""
    records = {}
    for stored in load_decisions(run):
        _validate_decision_fields(stored.record, run.directory, stored.ref)
        records[stored.ref] = _DecisionRecord(stored.ref, stored.digest, stored.record)
    # The one canonical graph rules, so historical replay can read the edges unchecked.
    _validate_supersession_graph(run.state, run.directory, records)
    return records


def validate_applicability_record(
    run: RunPaths,
    decisions: dict[str, _DecisionRecord],
    applicability: dict[str, Any],
) -> None:
    """The static checks every published applicability passed; no Git freshness."""
    ref = applicability.get("decision_ref")
    record = decisions.get(ref) if isinstance(ref, str) else None
    if record is None:
        raise ContractError(_MISSING_DECISION)
    decision = record.decision
    work = {
        "decision_ref": f"{run.directory}/decisions/{decision['decision_id']}.json",
        "subject": decision["subject"],
        "scope": decision["scope"],
        "governing_inputs": applicability.get("governing_inputs"),
    }
    _validated_governing_inputs(work["governing_inputs"])
    _validate_applicability(applicability, work, decision, record.digest)
    _validate_governing_binding(run.state, work, decision, applicability)


def load_history(run: RunPaths) -> History:
    revisions = load_numbered(run, "workorders")
    for stored in revisions:
        validate_workorder_shape(stored.record, run.run_id, slot_number(stored))
    history = History(
        revisions,
        load_numbered(run, "applicability"),
        decision_records(run),
        load_tasks(run),
        load_numbered(run, "reviews"),
    )
    for assessment in history.applicability:
        validate_applicability_record(run, history.decisions, assessment.record)
    for stored in revisions:
        # No freshness check: a recorded WorkOrder is judged on its binding alone.
        _validate_static_binding(run, history, stored.record)
    validate_attempts(run, history.tasks, revisions)
    validate_observations(run, history.tasks)
    validate_releases(history.tasks, history.decisions)
    for review in history.reviews:
        validate_stored_review(review, history.tasks)
    for record in history.decisions.values():
        if record.decision["decision_type"] in REVIEW_DECISION_TYPES:
            validate_review_decision_target(record.decision, history.reviews)
    # Rules 1, 2 and 4 again for every stored transition, so reconstruction cannot
    # accept a history that publication would have refused.
    if revisions:
        _check_stored_transitions(revisions, history.tasks)
    return history


def validate_expanded_run(
    state_root: Path, source_root: Path, run_ref: str, envelope: dict[str, Any]
) -> dict[str, Any]:
    """The validated envelope and the head WorkOrder (``None`` before revision 1).

    The history is one generation, read under the Run lock. That also takes the
    repository lock, so the caller must not hold the lock of any Run in this root.
    """
    validate_envelope(state_root, run_ref, envelope)
    run = RunPaths(state_root, source_root, envelope["run_id"])
    with locked(run):
        check_run_root(run)
        revisions = load_history(run).revisions
    return {"run": envelope, "workorder": revisions[-1].record if revisions else None}


def _canonical(value: dict[str, Any]) -> bytes:
    return _serialize_json(value, "invalid canonical JSON")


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


def _validate_static_binding(
    run: RunPaths, history: History, work: dict[str, Any]
) -> None:
    decision, applicability = _bound_records(history, work)
    _validated_governing_inputs(decision.decision["governing_inputs"])
    _validate_workorder_binding(
        run.state, work, decision.decision, decision.digest, applicability.record
    )


def _check_binding(run: RunPaths, history: History, work: dict[str, Any]) -> None:
    _validate_static_binding(run, history, work)
    _validate_governing_inputs(run.source, work["governing_inputs"], exact=True)


def _check_claimed_tasks_frozen(work: dict[str, Any], history: History) -> None:
    """A claimed task reappears byte-for-byte as its claim's WorkOrder had it."""
    entries = task_entries(work)
    index = _revision_index(history.revisions)
    for task_id, records in history.tasks.items():
        if records.first_claim is None or task_id not in entries:
            continue
        # The first claim froze the entry; load_history proved its WorkOrder exists.
        _, claimed = _bound_entry(index, records.first_claim.record)
        if _canonical(claimed) != _canonical(entries[task_id]):
            raise ContractError(f"{CLAIMED_TASK_FROZEN}: {task_id}")


def _approval_relevant(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if k not in _FREE_EDIT_FIELDS}


class _Transitions:
    """What revision rules 1 and 4 compare a new WorkOrder with, grown one revision
    at a time so a replay of the whole history stays linear."""

    def __init__(self, revisions: list[Stored]) -> None:
        self.workorder_id = revisions[0].record["workorder_id"]
        self.decisions: set[str] = set()
        self.last_seen: dict[str, dict[str, Any]] = {}
        self.folded: dict[str, str] = {}
        for stored in revisions:
            self.add(stored.record)

    def add(self, work: dict[str, Any]) -> None:
        self.head, self.head_entries = work, task_entries(work)
        self.decisions.add(work["decision_id"])
        for task_id, entry in self.head_entries.items():
            self.last_seen[task_id] = entry
            self.folded.setdefault(task_id.casefold(), task_id)

    def check_identity(self, work: dict[str, Any]) -> None:
        """Rule 1: one WorkOrder identity; a task ID never changes case."""
        if work["workorder_id"] != self.workorder_id:
            raise ContractError(WORKORDER_IDENTITY_CHANGED)
        for task_id in task_entries(work):
            if self.folded.get(task_id.casefold(), task_id) != task_id:
                raise ContractError(DUPLICATE_TASK)

    def _approval_required(self, work: dict[str, Any]) -> bool:
        """Rule 4: removal, reintroduction with a changed entry, or a changed task
        other than its edges or scope reason, or an edge change that drops a reviewed
        dependency. A changed subject or scope cannot reach here: the caller's
        binding check already ties them to this same decision."""
        entries = task_entries(work)
        if set(self.head_entries) - set(entries):
            return True
        for task_id, entry in entries.items():
            if task_id in self.head_entries:
                before, after = (
                    _approval_relevant(self.head_entries[task_id]),
                    _approval_relevant(entry),
                )
                if _canonical(before) != _canonical(after):
                    return True
                lost = task_lineage(self.head_entries, task_id) - task_lineage(
                    entries, task_id
                )
                if any("review" in self.head_entries[other] for other in lost):
                    return True
            elif task_id in self.last_seen and _canonical(
                self.last_seen[task_id]
            ) != _canonical(entry):
                return True
        return False

    def check_approval(self, work: dict[str, Any]) -> None:
        if work["decision_id"] == self.head["decision_id"]:
            if self._approval_required(work):
                raise ContractError(NEW_APPROVAL_REQUIRED)
        elif work["decision_id"] in self.decisions:
            raise ContractError(DECISION_ALREADY_BOUND)


def _claimed_entries(
    revisions: list[Stored],
    entries: list[dict[str, Any]],
    tasks: dict[str, TaskRecords],
) -> dict[str, tuple[int, bytes]]:
    """Each claimed task's bound revision number and its canonical entry there.
    The first claim freezes the entry; every claim was validated against a revision."""
    index = {stored.ref: number for number, stored in enumerate(revisions)}
    claimed: dict[str, tuple[int, bytes]] = {}
    for task_id, records in tasks.items():
        if records.first_claim is not None:
            start = index[records.first_claim.record["workorder_ref"]]
            claimed[task_id] = (start, _canonical(entries[start][task_id]))
    return claimed


def _check_stored_frozen(
    revisions: list[Stored], tasks: dict[str, TaskRecords]
) -> None:
    """Rule 2 on stored history: after its claim's WorkOrder, a claimed task is
    byte-equal to the claimed entry or absent. One pass over the stored entries, so
    the cost stays linear in stored history."""
    entries = [task_entries(stored.record) for stored in revisions]
    claimed = _claimed_entries(revisions, entries, tasks)
    for number, present in enumerate(entries):
        for task_id, entry in present.items():
            start, frozen = claimed.get(task_id, (number, b""))
            if number > start and _canonical(entry) != frozen:
                raise ContractError(f"{CLAIMED_TASK_FROZEN}: {task_id}")


def _check_stored_transitions(
    revisions: list[Stored], tasks: dict[str, TaskRecords]
) -> None:
    state = _Transitions(revisions[:1])
    for stored in revisions[1:]:
        state.check_identity(stored.record)
        state.check_approval(stored.record)
        state.add(stored.record)
    _check_stored_frozen(revisions, tasks)


def validate_revision(run: RunPaths, history: History, work: dict[str, Any]) -> None:
    """Revision rules 1-5 against persisted history; the caller holds the lock."""
    validate_workorder_shape(work, run.run_id, len(history.revisions) + 1)
    state = _Transitions(history.revisions) if history.revisions else None
    if state:
        state.check_identity(work)
    _check_binding(run, history, work)
    if state:
        _check_claimed_tasks_frozen(work, history)
        state.check_approval(work)
