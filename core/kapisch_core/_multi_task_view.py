"""``multi_task_status``: the one public read of derived Run and task state.

Read-only and never authority (spec §5): readiness, the recovery view, the
bindings of current records and the Run-level flags, all derived from one
snapshot taken under the Run lock.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._multi_task_effects import authorization_request
from ._multi_task_records import open_run
from ._multi_task_recovery import recovery_view
from ._multi_task_review_flow import review_text
from ._multi_task_snapshot import Snapshot, ever_task_ids, head_tasks, load_snapshot
from ._multi_task_status import (
    completion_failure,
    gate_entries,
    open_effects,
    persisted_status,
    readiness_reasons,
    report_is_current,
    task_review_blockers,
    task_review_evidence,
)
from ._multi_task_store import (
    TaskRecords,
    _load,
    check_run_root,
    locked,
    slot_number,
)
from ._review_decisions import _binding


def _task_state(snap: Snapshot, task_id: str, reasons: list[str]) -> str:
    records = snap.history.tasks.get(task_id)
    if records is not None and records.tip is not None:
        return persisted_status(records)
    if task_id not in head_tasks(snap):
        return "not_started"
    return "blocked" if reasons else "ready"


def _unresolved_effects(snap: Snapshot, task_id: str) -> list[dict[str, str]]:
    """Each open effect with the exact text an authorization must carry."""
    tip = snap.history.tasks.get(task_id, TaskRecords()).tip
    if tip is None or tip.result is None:
        return []
    return [
        {**effect, **authorization_request(tip.result, effect)}
        for effect in open_effects(snap, tip)
    ]


def _attempt_bindings(snap: Snapshot, task_id: str) -> list[dict[str, Any]]:
    found = []
    for attempt in snap.history.tasks.get(task_id, TaskRecords()).attempts:
        entry: dict[str, Any] = {"claim": _binding(attempt.claim)}
        if attempt.result is not None:
            entry["result"] = _binding(attempt.result)
        if attempt.observations:
            entry["observations"] = [_binding(o) for o in attempt.observations]
        found.append(entry)
    return found


def _record_bindings(snap: Snapshot) -> dict[str, Any]:
    """Every Run-level record a later call can name, lists oldest first."""
    history = snap.history
    numbered = {
        "applicability": history.applicability,
        "workorders": history.revisions,
        "aggregations": snap.reports,
        "gates": snap.gates,
        "reviews": history.reviews,
    }
    # A completion gate names decisions by ID, in ID order.
    decisions = sorted(
        history.decisions.values(), key=lambda r: r.decision["decision_id"]
    )
    return {
        "run": _binding(_load(snap.run, "run.json")),
        "decisions": [
            {
                "decision_id": r.decision["decision_id"],
                "ref": r.ref,
                "digest": r.digest,
            }
            for r in decisions
        ],
        **{kind: [_binding(r) for r in records] for kind, records in numbered.items()},
    }


def multi_task_status(
    state_root: str | Path, run_ref: str, *, source_root: str | Path
) -> dict[str, Any]:
    """Read-only derived state; never authority (spec §5).

    One generation: the snapshot and everything derived from it are read under
    the Run lock (a closed Run is still readable), so a concurrent producer
    cannot interleave its records.
    """
    run = open_run(state_root, run_ref, source_root)
    with locked(run):
        check_run_root(run)
        return _derive_status(load_snapshot(run))


def _derive_status(snap: Snapshot) -> dict[str, Any]:
    in_head = head_tasks(snap)
    entries = gate_entries(snap)
    tasks: dict[str, dict[str, Any]] = {}
    for task_id in ever_task_ids(snap):
        reasons = readiness_reasons(snap, task_id)
        gate_entry = entries.get(task_id)
        blockers = task_review_blockers(snap, task_id)
        tasks[task_id] = {
            "in_head": task_id in in_head,
            "scope_result": in_head.get(task_id, {}).get("scope_result"),
            "state": _task_state(snap, task_id, reasons),
            "eligibility": None
            if gate_entry is None
            else gate_entry.get("eligibility"),
            "blocking_reasons": reasons,
            **recovery_view(snap, task_id),
            "unresolved_effects": _unresolved_effects(snap, task_id),
        }
        attempts = _attempt_bindings(snap, task_id)
        if attempts:
            tasks[task_id]["attempts"] = attempts
        if blockers is not None:
            tasks[task_id]["review_blockers"] = review_text(task_id, blockers)
            tasks[task_id]["review_evidence"] = task_review_evidence(snap, task_id)
    report, gate = snap.latest_report, snap.latest_gate
    return {
        "records": _record_bindings(snap),
        "tasks": tasks,
        "ready": [t for t in in_head if tasks[t]["state"] == "ready"],
        "awaiting_aggregation": (
            bool(snap.history.revisions)
            if report is None
            else not report_is_current(snap, report)
        ),
        "awaiting_gate": report is not None
        and (gate is None or slot_number(gate) != slot_number(report)),
        "completion_possible": completion_failure(snap) is None,
        "closed": snap.closed,
    }
