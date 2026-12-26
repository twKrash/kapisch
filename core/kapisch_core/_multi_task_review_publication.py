"""Publication and reading of immutable attempt review reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_records import open_run
from ._multi_task_reviews import validate_stored_review
from ._multi_task_snapshot import load_snapshot
from ._multi_task_store import (
    Stored,
    canonical_digest,
    check_run_root,
    locked,
    open_for_write,
    owned_json_outcome,
    publish,
    slot_number,
)
from ._task_artifacts import ContractError

REVIEW_NOT_FOUND = "review report is not in this Run"


def _current_slot(reviews: list[Stored], report: dict[str, Any]) -> int | None:
    """The slot holding these exact bytes, while no later report replaces them."""
    digest = canonical_digest(report)
    result = report["target"]["result_ref"]
    lenses = {entry["lens"] for entry in report["lenses"]}
    for review in reversed(reviews):
        if review.digest == digest:
            return slot_number(review)
        if review.record["target"]["result_ref"] == result and lenses & {
            entry["lens"] for entry in review.record["lenses"]
        }:
            return None
    return None


def record_review_report(
    state_root: str | Path,
    run_ref: str,
    report: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish ``report`` as the next review slot.

    Resubmitting the report that is still current on its lenses writes nothing.
    """
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(report)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        history = load_snapshot(run).history
        number = len(history.reviews) + 1
        validate_stored_review(
            Stored(f"{run.directory}/reviews/{number}.json", "", owned), history.tasks
        )
        number = _current_slot(history.reviews, owned) or number
        return publish(run, f"reviews/{number}.json", owned)


def load_review_report(
    state_root: str | Path,
    run_ref: str,
    report: dict[str, str],
    *,
    source_root: str | Path,
) -> Stored:
    """The stored report a ``{ref, digest}`` binding names; a closed Run reads too."""
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(report)
    with locked(run):
        check_run_root(run)
        if failure is not None:
            raise failure
        for review in load_snapshot(run).history.reviews:
            if owned == {"ref": review.ref, "digest": review.digest}:
                return review
    raise ContractError(REVIEW_NOT_FOUND)
