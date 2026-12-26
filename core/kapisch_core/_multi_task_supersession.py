"""Supersession lineage and the completion decision sets replay reads."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ._multi_task_records import History
from ._multi_task_store import Stored
from ._protocol_formats import is_sha256_digest
from ._task_artifacts import ContractError, _required_id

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


def _lineage(refs: Iterable[str], edges: dict[str, list[str]]) -> set[str]:
    """Everything reachable from ``refs`` along ``edges``, directly or transitively."""
    found: set[str] = set()
    pending = list(refs)
    while pending:
        for target in edges.get(pending.pop(), ()):
            if target not in found:
                found.add(target)
                pending.append(target)
    return found


def _completion_decisions(gate: Stored, history: History) -> list[str]:
    """Decision ids of a gate's completion, refused if it is not valid."""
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
