"""Publishers for Run creation, decisions, applicability and WorkOrder revisions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_records import (
    decision_records,
    load_history,
    new_envelope,
    open_run,
    validate_revision,
)
from ._multi_task_store import (
    RunPaths,
    Stored,
    canonical_digest,
    load_numbered,
    locked,
    open_for_write,
    owned_json_outcome,
    publish,
)
from ._review_decisions import (
    REVIEW_DECISION_TYPES,
    validate_review_decision_target,
)
from ._task_artifacts import ContractError, _required_id, _serialize_json
from ._task_authority import _validate_applicability, _validate_governing_binding
from ._task_decisions import (
    _MISSING_DECISION,
    _DecisionRecord,
    _validate_decision_fields,
)
from ._task_governing_inputs import _validated_governing_inputs
from ._task_roots import _validated_roots
from ._task_supersession import _validate_supersession_graph
from .task_contract import create_run


def create_multi_task_run(state_root: str | Path, *, source_root: str | Path) -> str:
    """Create an expanded Run and return its explicit Run reference."""
    state, source = _validated_roots(state_root, source_root, exact=True)
    run = RunPaths(state, source, create_run(state))
    with locked(run):
        publish(run, "run.json", new_envelope(run.run_id))
    return f"{run.directory}/run.json"


def publish_multi_task_decision(
    state_root: str | Path,
    run_ref: str,
    decision: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish a WS-2 HumanDecision keyed by its ID, serialized with the Outcome."""
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(decision)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        owned_decision = owned
        decision_id = _required_id(owned_decision, "decision_id", "decision identity")
        ref = f"{run.directory}/decisions/{decision_id}.json"
        _validate_decision_fields(owned_decision, run.directory, ref)
        if owned_decision["decision_type"] in REVIEW_DECISION_TYPES:
            validate_review_decision_target(
                owned_decision, load_numbered(run, "reviews")
            )
        records = decision_records(run)
        if ref not in records:
            staged = {
                **records,
                ref: _DecisionRecord(
                    ref, canonical_digest(owned_decision), owned_decision
                ),
            }
            _validate_supersession_graph(run.state, run.directory, staged)
        return publish(run, f"decisions/{decision_id}.json", owned_decision)


def _expected_applicability_work(
    run: RunPaths, applicability: dict[str, Any], decision: dict[str, Any]
) -> dict[str, Any]:
    """The WorkOrder-shaped facts an applicability must restate, taken from the decision."""
    return {
        "decision_ref": f"{run.directory}/decisions/{decision['decision_id']}.json",
        "subject": decision["subject"],
        "scope": decision["scope"],
        "governing_inputs": applicability.get("governing_inputs"),
    }


def publish_multi_task_applicability(
    state_root: str | Path,
    run_ref: str,
    applicability: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish a WS-2 applicability record as the next numbered slot."""
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(applicability)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        owned_applicability = owned
        decisions = decision_records(run)
        ref = owned_applicability.get("decision_ref")
        record = decisions.get(ref) if isinstance(ref, str) else None
        if record is None:
            raise ContractError(_MISSING_DECISION)
        work = _expected_applicability_work(run, owned_applicability, record.decision)
        _validated_governing_inputs(work["governing_inputs"])
        _validate_applicability(
            owned_applicability, work, record.decision, record.digest
        )
        _validate_governing_binding(
            run.state, work, record.decision, owned_applicability
        )
        slots = load_numbered(run, "applicability")
        data = _serialize_json(owned_applicability, "invalid canonical JSON")
        for slot in slots:
            if _serialize_json(slot.record, "invalid canonical JSON") == data:
                return slot
        return publish(run, f"applicability/{len(slots) + 1}.json", owned_applicability)


def publish_workorder_revision(
    state_root: str | Path,
    run_ref: str,
    workorder: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish revision ``revision_seq`` after the revision rules pass."""
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(workorder)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        owned_workorder = owned
        history = load_history(run)
        sequence = owned_workorder.get("revision_seq")
        if type(sequence) is int and 1 <= sequence <= len(history.revisions):
            return publish(run, f"workorders/{sequence}.json", owned_workorder)
        validate_revision(run, history, owned_workorder)
        return publish(run, f"workorders/{sequence}.json", owned_workorder)
