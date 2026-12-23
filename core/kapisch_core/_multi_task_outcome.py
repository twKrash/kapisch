"""The kernel-computed Outcome and its closure validation (spec §4.7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_effects import _EFFECT_RELEASES
from ._multi_task_records import open_run, validate_envelope
from ._multi_task_snapshot import Snapshot, load_snapshot
from ._multi_task_status import completion_failure, effect_releases, expected_entries
from ._multi_task_store import (
    RunPaths,
    Stored,
    TaskRecords,
    check_run_root,
    load_outcome,
    open_for_write,
    publish,
)
from ._task_artifacts import ContractError

OUTCOME_MISSING = "Run has no Outcome"
OUTCOME_MISMATCH = "persisted Outcome does not match validated artifacts"

_BOUND = ("claim_ref", "claim_digest", "result_ref", "result_digest")


def _bound(stored: Stored, label: str) -> dict[str, str]:
    return {f"{label}_ref": stored.ref, f"{label}_digest": stored.digest}


def _bound_releases(snap: Snapshot, task_id: str) -> dict[str, Any]:
    """What released the final attempt's effects; nothing for one without effects."""
    tip = snap.history.tasks.get(task_id, TaskRecords()).tip
    found = effect_releases(snap, tip)
    return {_EFFECT_RELEASES: found} if found else {}


def compute_outcome(snap: Snapshot) -> dict[str, Any]:
    """The Outcome implied by persisted state; the caller proved conditions 1-8."""
    head, report, gate = snap.head, snap.latest_report, snap.latest_gate
    assert head and report and gate  # conditions 1-3 guarantee all three
    tasks = [
        {
            "task_id": task_id,
            "disposition": "accepted" if entry["in_head"] else "removed",
            **{key: entry[key] for key in _BOUND if key in entry},
            **_bound_releases(snap, task_id),
        }
        for task_id, entry in expected_entries(snap).items()
    ]
    return {
        "run_id": snap.run.run_id,
        **_bound(head, "workorder"),
        **_bound(report, "report"),
        **_bound(gate, "gate"),
        "decision_set": gate.record["completion"]["decision_set"],
        "tasks": tasks,
    }


def _computed(snap: Snapshot) -> dict[str, Any]:
    if (failure := completion_failure(snap)) is not None:
        raise ContractError(failure["message"])
    return compute_outcome(snap)


def publish_multi_task_outcome(
    state_root: str | Path, run_ref: str, *, source_root: str | Path
) -> Stored:
    """Close the Run; nothing is taken from the coordinator."""
    run = open_run(state_root, run_ref, source_root)
    with open_for_write(run):
        snap = load_snapshot(run)
        return publish(run, "outcome.json", _computed(snap))


def validate_expanded_outcome(
    state_root: Path, source_root: Path, run_ref: str, envelope: dict[str, Any]
) -> dict[str, Any]:
    """Re-evaluate conditions 1-8 on disk and compare with ``outcome.json`` (V2R-109).

    Governing-input freshness is deliberately not re-checked (V2-13).
    """
    validate_envelope(state_root, run_ref, envelope)
    run = RunPaths(state_root, source_root, envelope["run_id"])
    check_run_root(run)
    persisted = load_outcome(run)
    if persisted is None:
        raise ContractError(OUTCOME_MISSING)
    snap = load_snapshot(run)
    if persisted.record != _computed(snap):
        raise ContractError(OUTCOME_MISMATCH)
    return persisted.record
