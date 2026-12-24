"""Publication of immutable attempt review reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_records import open_run
from ._multi_task_reviews import validate_stored_review
from ._multi_task_snapshot import load_snapshot
from ._multi_task_store import Stored, open_for_write, owned_json_outcome, publish


def record_review_report(
    state_root: str | Path,
    run_ref: str,
    report: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Publish ``report`` as the next review slot. A repeated call is a new report."""
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(report)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        history = load_snapshot(run).history
        relative = f"reviews/{len(history.reviews) + 1}.json"
        validate_stored_review(
            Stored(f"{run.directory}/{relative}", "", owned), history.tasks
        )
        return publish(run, relative, owned)
