"""``record_effect_observation``: what an adapter learned about an uncertain effect."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import _multi_task_effects
from ._multi_task_effects import (
    check_observation_shape,
    names_result,
    observed_position,
)
from ._multi_task_records import load_history, open_run
from ._multi_task_store import (
    Attempt,
    Stored,
    TaskRecords,
    open_for_write,
    owned_json_outcome,
    publish,
    slot_number,
)
from ._task_artifacts import ContractError


def _named_attempt(
    tasks: dict[str, TaskRecords], record: dict[str, Any]
) -> tuple[str, int, Attempt]:
    """The task, slot and attempt whose result the observation names exactly."""
    for task_id, records in tasks.items():
        for slot, attempt in enumerate(records.attempts, start=1):
            if names_result(record, attempt.result):
                return task_id, slot, attempt
    raise ContractError(_multi_task_effects.UNKNOWN_EFFECT)


def record_effect_observation(
    state_root: str | Path,
    run_ref: str,
    observation: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored:
    """Record whether one reported remote effect occurred; this releases it.

    The content is the adapter's authoritative query result; the kernel derives the
    slot, so an effect has at most one observation. An attempt that was already retried
    takes no first observation: its effects were settled when the retry was admitted.
    """
    run = open_run(state_root, run_ref, source_root)
    owned, failure = owned_json_outcome(observation)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        tasks = load_history(run).tasks
        check_observation_shape(run, owned)
        task_id, slot, attempt = _named_attempt(tasks, owned)
        position = observed_position(attempt, owned)
        recorded = {slot_number(stored) for stored in attempt.observations}
        if slot < len(tasks[task_id].attempts) and position not in recorded:
            raise ContractError(_multi_task_effects.ALREADY_RETRIED)
        return publish(
            run, f"tasks/{task_id}/observations/{slot}/{position}.json", owned
        )
