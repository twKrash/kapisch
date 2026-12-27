"""Which decisions were established, and so superseded, at a past claim or gate.

Decisions carry no publication order. These rules use only what a persisted record
proves: the approvals and completions a claim followed, the releases it bound, and
the decision set a completion names.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ._multi_task_effects import release_decision_ids, releases
from ._multi_task_records import History
from ._multi_task_review_gate import review_decision_ids
from ._multi_task_schema import task_entries
from ._multi_task_store import Stored, TaskRecords, slot_number
from ._protocol_formats import is_sha256_digest
from ._review_decisions import REVIEW_DECISION_TYPES, validate_review_decision_target
from ._task_artifacts import ContractError, _required_id
from ._task_decisions import _DecisionRecord

INVALID_GATE = "invalid gate record"

_COMPLETION_FIELDS = frozenset({"complete", "reason", "decision_set"})


def _valid_decision_set(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    ids = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {
            "decision_id",
            "decision_digest",
        }:
            return False
        try:
            _required_id(item, "decision_id", "decision identity")
        except ContractError:
            return False
        if not is_sha256_digest(item["decision_digest"]):
            return False
        ids.append(item["decision_id"])
    return all(left < right for left, right in zip(ids, ids[1:]))


def valid_completion_shape(completion: Any) -> bool:
    return (
        isinstance(completion, dict)
        and set(completion) == _COMPLETION_FIELDS
        and completion["complete"] is True
        and isinstance(completion["reason"], str)
        and bool(completion["reason"].strip())
        and _valid_decision_set(completion["decision_set"])
    )


def _supersession_edges(history: History) -> dict[str, list[str]]:
    """Decision id to the ids it supersedes; ``load_history`` validated the graph."""
    return {
        record.decision["decision_id"]: [
            entry["decision_id"] for entry in record.decision.get("supersedes", [])
        ]
        for record in history.decisions.values()
    }


def _lineage(decision_ids: Iterable[str], edges: dict[str, list[str]]) -> set[str]:
    """Every decision the given ones supersede, directly or transitively."""
    found: set[str] = set()
    pending = list(decision_ids)
    while pending:
        for target in edges.get(pending.pop(), ()):
            if target not in found:
                found.add(target)
                pending.append(target)
    return found


def _completion_decisions(gate: Stored, history: History) -> list[str]:
    """Decision ids of an earlier gate's completion, refused if it is not valid."""
    completion = gate.record.get("completion")
    if completion is None:
        return []
    known = {(r.decision["decision_id"], r.digest) for r in history.decisions.values()}
    if not valid_completion_shape(completion) or any(
        (item["decision_id"], item["decision_digest"]) not in known
        for item in completion["decision_set"]
    ):
        raise ContractError(INVALID_GATE)
    return [item["decision_id"] for item in completion["decision_set"]]


def _superseded_within(
    history: History, established: set[str], through: int
) -> set[str]:
    """Ids the ``established`` decisions supersede. A review decision among either
    existed at the transition, so it names only reports inside its prefix."""
    superseded = _lineage(established, _supersession_edges(history))
    existed = established | superseded
    for record in history.decisions.values():
        decision = record.decision
        if (
            decision["decision_id"] in existed
            and decision["decision_type"] in REVIEW_DECISION_TYPES
        ):
            validate_review_decision_target(decision, history.reviews[:through])
    return superseded


def _superseded_at_claim(
    history: History,
    claim_work: Stored,
    gate: Stored | None,
    gates: list[Stored],
    released: Iterable[str],
    through: int,
) -> set[str]:
    """Ids superseded by the decisions known to precede a claim: approvals through its
    WorkOrder, completions through its gate, and ``released``, the decisions this and
    the task's earlier claims bind as effect releases."""
    established = {
        revision.record["decision_id"]
        for revision in history.revisions[: slot_number(claim_work)]
    }
    established.update(released)
    gate_slot = 0 if gate is None else slot_number(gate)
    established.update(_established_by_gates(history, gates, gate_slot))
    return _superseded_within(history, established, through)


def _established_by_gates(
    history: History, gates: list[Stored], through: int
) -> set[str]:
    """Decisions the gates in slots up to ``through`` named or consumed."""
    established: set[str] = set()
    for gate in gates:
        if slot_number(gate) <= through:
            established.update(_completion_decisions(gate, history))
            tasks = gate.record.get("tasks")
            for entry in tasks if isinstance(tasks, list) else []:
                established.update(review_decision_ids(entry, history))
    return established


def _superseded_at_gate(
    history: History,
    report_work: Stored,
    gate: Stored,
    gates: list[Stored],
    released: Iterable[str],
    through: int,
) -> set[str]:
    """Ids superseded by the decisions known to precede ``gate``; a later
    superseder never invalidates it."""
    established = {
        revision.record["decision_id"]
        for revision in history.revisions[: slot_number(report_work)]
    }
    established.update(released)
    established.update(_established_by_gates(history, gates, slot_number(gate)))
    return _superseded_within(history, established, through)


def _usable_at_claim(
    history: History, claim: Stored, claim_work: Stored, superseded: set[str]
) -> bool:
    """The claim's approval, its bound releases and those its dependencies need were
    not superseded yet."""
    bound = {claim_work.record["decision_id"], *release_decision_ids(claim)}
    if bound & superseded:
        return False
    entry = task_entries(claim_work.record)[claim.record["task_id"]]
    tips = (history.tasks.get(t, TaskRecords()).tip for t in entry["depends_on"])
    return all(
        None not in releases(tip, history.decisions, superseded)
        for tip in tips
        if tip is not None
    )


def _decisions_at_gate(
    gate: dict[str, Any], history: History
) -> tuple[dict[str, _DecisionRecord], set[str]]:
    """The decisions a gate could count, and those superseded among them.

    Only a completion names its decisions; for any other gate the order is unknown.
    """
    if "completion" not in gate:
        return history.decisions, set()
    ids = {item["decision_id"] for item in gate["completion"]["decision_set"]}
    counted = {
        ref: record
        for ref, record in history.decisions.items()
        if record.decision["decision_id"] in ids
    }
    return counted, _lineage(ids, _supersession_edges(history))
