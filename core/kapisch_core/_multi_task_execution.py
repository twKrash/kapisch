"""Attempts: ``claim_task`` starts one, ``record_attempt_result`` ends it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import _multi_task_status
from ._multi_task_attempts import claimed_task, new_attempt_id, valid_report
from ._multi_task_outputs import (
    collect_evidence,
    has_staged_changes,
    require_ancestor,
    workspace_changes,
    workspace_outputs,
)
from ._multi_task_records import open_run
from ._multi_task_schema import _LOCAL_EXECUTION_ONLY, task_entries
from ._multi_task_snapshot import load_snapshot
from ._multi_task_store import (
    Attempt,
    Stored,
    TaskRecords,
    open_for_write,
    publish,
    require_object,
)
from ._task_artifacts import ContractError, _required_id
from ._task_governing_inputs import _git, _validate_governing_inputs
from .task_contract import _validate_capabilities

WORKSPACE_OCCUPIED = "workspace is occupied by an open claim"
DIRTY_WORKSPACE = "workspace has uncommitted changes"
NO_CLAIM = "task has no claim"
WORKSPACE_MISMATCH = "workspace_id does not match the claim"
INVALID_ATTEMPT_REPORT = "invalid attempt report"
UNKNOWN_ATTEMPT = "claim binding does not name an attempt of the task"
RESULT_CONFLICT = "report conflicts with the recorded result"

_REPORT_FIELDS = frozenset({"status", "worker_invoked", "reason"})


def _check_occupancy(
    tasks: dict[str, TaskRecords], workspace_id: str, mode: str
) -> None:
    """A write claim is exclusive on a workspace; read claims share (§4.3)."""
    for records in tasks.values():
        tip = records.tip
        open_claim = tip.claim if tip and tip.result is None else None
        if (
            open_claim is not None
            and open_claim.record["workspace_id"] == workspace_id
            and "write" in (mode, open_claim.record["mode"])
        ):
            raise ContractError(WORKSPACE_OCCUPIED)


def claim_task(
    state_root: str | Path,
    run_ref: str,
    task_id: str,
    *,
    source_root: str | Path,
    workspace_id: str,
    capabilities: dict[str, dict[str, str]],
) -> Stored:
    """Start the task's one attempt; the published claim is the commit point."""
    if type(task_id) is not str:
        raise ContractError(_multi_task_status.NOT_IN_HEAD)
    run = open_run(state_root, run_ref, source_root)
    # Own the validated declaration: the caller's mapping may change before publish.
    # Two levels only, so a malformed value cannot raise from the copy itself.
    if isinstance(capabilities, dict):
        capabilities = {
            name: dict(entry) if isinstance(entry, dict) else entry
            for name, entry in capabilities.items()
        }
    with open_for_write(run):
        snap = load_snapshot(run)
        if reasons := _multi_task_status.readiness_reasons(snap, task_id):
            raise ContractError(reasons[0])
        head, gate = snap.head, snap.latest_gate
        assert head is not None  # readiness refuses a task without a head WorkOrder
        task = task_entries(head.record)[task_id]
        _validate_governing_inputs(run.source, head.record["governing_inputs"])
        _validate_capabilities(
            {
                "required_capabilities": [
                    *task["required_capabilities"],
                    _LOCAL_EXECUTION_ONLY,
                ]
            },
            capabilities,
        )
        _required_id({"id": workspace_id}, "id", "workspace identity")
        mode = task["repository_access"]["mode"]
        _check_occupancy(snap.history.tasks, workspace_id, mode)
        base_commit = _git(run.source, "rev-parse", "HEAD")
        # A clean checkout makes the commit stand for the Git baseline (tracked and
        # non-ignored files), for read and write tasks; other inputs are not covered.
        if workspace_changes(run.source, base_commit) or has_staged_changes(run.source):
            raise ContractError(DIRTY_WORKSPACE)
        attempt_id = new_attempt_id()
        claim = {
            "run_id": run.run_id,
            "task_id": task_id,
            "attempt_seq": 1,
            "attempt_id": attempt_id,
            "output_ref": f"{run.directory}/tasks/{task_id}/outputs/{attempt_id}/",
            "mode": mode,
            "workorder_ref": head.ref,
            "workorder_digest": head.digest,
            "gate_ref": None if gate is None else gate.ref,
            "gate_digest": None if gate is None else gate.digest,
            "workspace_id": workspace_id,
            "base_commit": base_commit,
            "capabilities": capabilities,
        }
        return publish(run, f"tasks/{task_id}/claims/1.json", claim)


def _checked_report(report: Any) -> dict[str, Any]:
    # Own the validated report: the caller's mapping may change before publish.
    report = dict(require_object(report))
    if set(report) != _REPORT_FIELDS or not valid_report(report):
        raise ContractError(INVALID_ATTEMPT_REPORT)
    return report


def _named_attempt(
    records: TaskRecords, claim_ref: Any, claim_digest: Any
) -> tuple[int, Attempt]:
    """The attempt whose claim is exactly this ref and digest, with its slot.

    A report never resolves to the latest attempt by default.
    """
    # Exact built-in strings: a subclass could override equality and match any claim.
    if type(claim_ref) is str and type(claim_digest) is str:
        for slot, attempt in enumerate(records.attempts, start=1):
            if (attempt.claim.ref, attempt.claim.digest) == (claim_ref, claim_digest):
                return slot, attempt
    raise ContractError(UNKNOWN_ATTEMPT)


def _acknowledge(attempt: Attempt, report: dict[str, Any]) -> Stored:
    """A report for an already-ended earlier attempt: equal to the record, or refused."""
    stored = attempt.result
    # The chain validator requires a result before any successor claim.
    assert stored is not None
    if {field: stored.record[field] for field in _REPORT_FIELDS} != report:
        raise ContractError(RESULT_CONFLICT)
    return stored


def record_attempt_result(
    state_root: str | Path,
    run_ref: str,
    task_id: str,
    report: dict[str, Any],
    *,
    source_root: str | Path,
    workspace_id: str,
    claim_ref: str,
    claim_digest: str,
) -> Stored:
    """End the named attempt with the adapter's report plus kernel-computed facts.

    The claim binding is checked before anything is collected. For an attempt that
    is not the latest the call only acknowledges the stored result: nothing is
    recollected, so a stale call cannot record a later attempt's workspace facts.
    """
    run = open_run(state_root, run_ref, source_root)
    with open_for_write(run):
        report = _checked_report(report)
        snap = load_snapshot(run, allow_retries=True)
        records = snap.history.tasks.get(task_id) if type(task_id) is str else None
        if records is None or records.tip is None:
            raise ContractError(NO_CLAIM)
        slot, attempt = _named_attempt(records, claim_ref, claim_digest)
        claim = attempt.claim
        if workspace_id != claim.record["workspace_id"]:
            raise ContractError(WORKSPACE_MISMATCH)
        if slot < len(records.attempts):
            return _acknowledge(attempt, report)
        evidence, violations = collect_evidence(
            run.state / claim.record["output_ref"], claim.record["output_ref"]
        )
        result: dict[str, Any] = {
            "run_id": run.run_id,
            "task_id": task_id,
            "attempt_seq": slot,
            "attempt_id": claim.record["attempt_id"],
            "claim_ref": claim.ref,
            "claim_digest": claim.digest,
            **report,
            "evidence": evidence,
        }
        if claim.record["mode"] == "write":
            base_commit = claim.record["base_commit"]
            require_ancestor(run.source, base_commit)
            targets = claimed_task(snap.history.revisions, claim)["write_targets"]
            result["outputs"], bad_outputs = workspace_outputs(
                run.source, base_commit, targets
            )
            violations = bad_outputs + violations
        result["scope_violations"] = violations
        return publish(run, f"tasks/{task_id}/results/{slot}.json", result)
