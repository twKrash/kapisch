"""Attempts: ``claim_task`` and ``retry_task`` start one, ``record_attempt_result`` ends it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    _multi_task_attempts,
    _multi_task_carry_forward,
    _multi_task_effects,
    _multi_task_status,
)
from ._multi_task_attempts import (
    MAX_ATTEMPTS,
    RETRYABLE_STATUSES,
    WORKSPACE_OCCUPIED,
    claimed_task,
    inputs_compatible,
    new_attempt_id,
    require_valid_result,
    valid_remediation,
    valid_report,
    workspace_conflicts,
)
from ._multi_task_carry_forward import checkpoint_current
from ._multi_task_effects import _EFFECT_RELEASES, _UNCERTAIN_EFFECTS
from ._multi_task_outputs import (
    collect_evidence,
    has_staged_changes,
    require_ancestor,
    workspace_changes,
    workspace_outputs,
)
from ._multi_task_records import open_run
from ._multi_task_review_flow import (
    REVIEW_DEPENDENT_CLAIMED,
    check_remediation,
    dependent_claimed,
)
from ._multi_task_schema import _LOCAL_EXECUTION_ONLY, task_entries
from ._multi_task_snapshot import Snapshot, head_tasks, load_snapshot
from ._multi_task_store import (
    Attempt,
    Stored,
    TaskRecords,
    open_for_write,
    owned_json,
    owned_json_outcome,
    publish,
)
from ._review_decisions import INVALID_REVIEW_DECISION
from ._task_artifacts import ContractError, _required_id
from ._task_governing_inputs import _git, _validate_governing_inputs
from ._task_roots import _validated_roots
from .task_contract import _validate_capabilities

DIRTY_WORKSPACE = "workspace has uncommitted changes"
NO_CLAIM = "task has no claim"
WORKSPACE_MISMATCH = "workspace_id does not match the claim"
INVALID_ATTEMPT_REPORT = "invalid attempt report"
ADMISSION_CHANGED = "workspace changed during admission"
UNKNOWN_ATTEMPT = "claim binding does not name an attempt of the task"
RESULT_CONFLICT = "report conflicts with the recorded result"
EXPECTED_WORKORDER = "expected WorkOrder does not match the head"
EXPECTED_RESULT = "expected result does not match the latest attempt"

_REPORT_FIELDS = frozenset({"status", "worker_invoked", "reason"})


def _check_occupancy(
    tasks: dict[str, TaskRecords], workspace_id: str, mode: str
) -> None:
    """A write claim is exclusive on a workspace; read claims share (§4.3)."""
    for records in tasks.values():
        tip = records.tip
        open_claim = tip.claim if tip and tip.result is None else None
        if open_claim is not None and workspace_conflicts(
            workspace_id,
            mode,
            open_claim.record["workspace_id"],
            open_claim.record["mode"],
        ):
            raise ContractError(WORKSPACE_OCCUPIED)


@dataclass(frozen=True)
class _Expected:
    """What a retry request believes about the head and the attempt it follows."""

    workorder_ref: Any
    workorder_digest: Any
    result_ref: Any
    result_digest: Any
    remediation: dict[str, Any] | None


def _names(stored: Stored | None, ref: Any, digest: Any) -> bool:
    # Exact built-in strings: a subclass could override equality and match anything.
    return (
        stored is not None
        and type(ref) is str
        and type(digest) is str
        and (stored.ref, stored.digest) == (ref, digest)
    )


def _prior_attempt(snap: Snapshot, task_id: str, expected: _Expected) -> Attempt:
    """The task's newest attempt if the request names it exactly and it may be retried."""
    if not _names(snap.head, expected.workorder_ref, expected.workorder_digest):
        raise ContractError(EXPECTED_WORKORDER)
    if type(task_id) is not str or task_id not in head_tasks(snap):
        raise ContractError(_multi_task_status.NOT_IN_HEAD)
    records = snap.history.tasks.get(task_id, TaskRecords())
    tip = records.tip
    if tip is None:
        raise ContractError(NO_CLAIM)
    if tip.result is None:
        raise ContractError(f"{_multi_task_status.CLAIM_WITHOUT_RESULT}: {task_id}")
    if not _names(tip.result, expected.result_ref, expected.result_digest):
        raise ContractError(EXPECTED_RESULT)
    if _multi_task_status.open_effects(snap, tip):
        raise ContractError(f"{_multi_task_effects.UNRESOLVED_EFFECT}: {task_id}")
    status = tip.result.record["status"]
    if status == "succeeded" and expected.remediation is not None:
        _check_direction(snap, task_id, tip, expected.remediation)
    elif status not in RETRYABLE_STATUSES:
        raise ContractError(f"{_multi_task_attempts.NOT_RETRYABLE}: {task_id}")
    elif expected.remediation is not None:
        raise ContractError(f"{INVALID_REVIEW_DECISION}: {task_id}")
    if len(records.attempts) >= MAX_ATTEMPTS:
        raise ContractError(f"{_multi_task_attempts.ATTEMPT_LIMIT}: {task_id}")
    return tip


def _check_direction(
    snap: Snapshot, task_id: str, tip: Attempt, request: dict[str, Any]
) -> None:
    """A succeeded result is retried only as a human directed for a rejected review."""
    if not valid_remediation(request):
        raise ContractError(INVALID_REVIEW_DECISION)
    through = len(snap.history.reviews)
    superseded = _multi_task_status.current_superseded(snap)
    check_remediation(snap.history, tip, request, through, superseded)
    if dependent_claimed(snap.history, task_id):
        raise ContractError(f"{REVIEW_DEPENDENT_CLAIMED}: {task_id}")


def _check_retry_authority(snap: Snapshot, task_id: str, tip: Attempt) -> None:
    head = snap.head
    assert head is not None  # _prior_attempt matched the head
    attempts = snap.history.tasks[task_id].attempts
    if not inputs_compatible(snap.history.revisions, attempts, head):
        raise ContractError(f"{_multi_task_attempts.INPUTS_CHANGED}: {task_id}")
    if not checkpoint_current(snap.history, snap.latest_gate, tip, head):
        raise ContractError(_multi_task_carry_forward.CHECKPOINT_UNASSESSED)


def _preflight(
    run: Any,
    snap: Snapshot,
    task: dict[str, Any],
    workspace_id: str,
    capabilities: dict[str, dict[str, str]],
    prior: Attempt | None,
) -> str:
    """The live checks of a claim; returns the checkout's commit, its Git baseline."""
    head = snap.head
    assert head is not None  # readiness refuses a task without a head WorkOrder
    base_commit = _git(run.source, "rev-parse", "--verify", "HEAD^{commit}", exact=True)
    if prior is not None and base_commit != prior.claim.record["base_commit"]:
        raise ContractError(
            f"{_multi_task_attempts.BASELINE_CHANGED}: {task['task_id']}"
        )
    _validate_governing_inputs(
        run.source, head.record["governing_inputs"], base_commit, exact=True
    )
    _validate_capabilities(
        {
            "required_capabilities": [
                *task["required_capabilities"],
                _LOCAL_EXECUTION_ONLY,
            ]
        },
        capabilities,
    )
    # An exact built-in string: occupancy compares the value that is persisted.
    exact_id = workspace_id if type(workspace_id) is str else None
    _required_id({"id": exact_id}, "id", "workspace identity")
    _check_occupancy(
        snap.history.tasks, workspace_id, task["repository_access"]["mode"]
    )
    # A clean checkout makes the commit stand for the Git baseline (tracked and
    # non-ignored files), for read and write tasks; other inputs are not covered.
    if workspace_changes(run.source, base_commit) or has_staged_changes(
        run.source, base_commit
    ):
        raise ContractError(DIRTY_WORKSPACE)
    return base_commit


def _confirm_checkout(run: Any, base_commit: str) -> None:
    """Repository identity and HEAD are still what admission resolved, before publish."""
    _validated_roots(run.state, run.source, exact=True)
    head = _git(run.source, "rev-parse", "--verify", "HEAD^{commit}", exact=True)
    if head != base_commit:
        raise ContractError(ADMISSION_CHANGED)


def _admit(snap: Snapshot, task_id: str, expected: _Expected | None) -> Attempt | None:
    """Persisted admission: the attempt a retry follows, None for a first claim."""
    prior = None if expected is None else _prior_attempt(snap, task_id, expected)
    retry = prior is not None
    if reasons := _multi_task_status.readiness_reasons(snap, task_id, retry=retry):
        raise ContractError(reasons[0])
    if prior is not None:
        _check_retry_authority(snap, task_id, prior)
    return prior


def _claim_record(
    run: Any,
    snap: Snapshot,
    task: dict[str, Any],
    claim_facts: dict[str, Any],
    prior: Attempt | None,
) -> dict[str, Any]:
    head, gate = snap.head, snap.latest_gate
    assert head is not None  # readiness refuses a task without a head WorkOrder
    attempt_id = new_attempt_id()
    task_id = task["task_id"]
    claim: dict[str, Any] = {
        "run_id": run.run_id,
        "task_id": task_id,
        "attempt_id": attempt_id,
        "output_ref": f"{run.directory}/tasks/{task_id}/outputs/{attempt_id}/",
        "mode": task["repository_access"]["mode"],
        "workorder_ref": head.ref,
        "workorder_digest": head.digest,
        "gate_ref": None if gate is None else gate.ref,
        "gate_digest": None if gate is None else gate.digest,
        **claim_facts,
    }
    if snap.history.reviews:  # read under the Run lock: the reports before this claim
        claim["review_seq"] = len(snap.history.reviews)
    if prior is not None and prior.result is not None:
        claim["retry_of"] = {"ref": prior.result.ref, "digest": prior.result.digest}
        if bound := _multi_task_status.effect_releases(snap, prior):
            claim[_EFFECT_RELEASES] = bound
    return claim


def _publish_claim(
    state_root: str | Path,
    run_ref: str,
    task_id: str,
    source_root: str | Path,
    workspace_id: str,
    capabilities: dict[str, dict[str, str]],
    expected: _Expected | None,
) -> Stored:
    """One claim path: a first claim, or a retry when ``expected`` names its predecessor."""
    # A retry reports a bad task identity at its place in the refusal order, under the lock.
    if expected is None and type(task_id) is not str:
        raise ContractError(_multi_task_status.NOT_IN_HEAD)
    run = open_run(state_root, run_ref, source_root)
    # Own the declaration as plain JSON: what is validated is what is published, so a
    # caller's mutation or an overridden ``__eq__`` cannot pass here and fail on restart.
    # A value that cannot be owned is never published: an empty declaration fails
    # the capability check below, at its place in the refusal order.
    try:
        capabilities = owned_json(capabilities)
    except ContractError:
        capabilities = {}
    with open_for_write(run):
        snap = load_snapshot(run)
        prior = _admit(snap, task_id, expected)
        fix = None if expected is None else expected.remediation
        assert (
            snap.head is not None
        )  # readiness refuses a task without a head WorkOrder
        task = task_entries(snap.head.record)[task_id]
        base_commit = _preflight(run, snap, task, workspace_id, capabilities, prior)
        _confirm_checkout(run, base_commit)
        slot = len(snap.history.tasks.get(task_id, TaskRecords()).attempts) + 1
        facts = {
            "attempt_seq": slot,
            "workspace_id": workspace_id,
            "base_commit": base_commit,
            "capabilities": capabilities,
        }
        claim = _claim_record(run, snap, task, facts, prior)
        if fix is not None:  # admission validated it
            claim["review_remediation"] = fix
        return publish(run, f"tasks/{task_id}/claims/{slot}.json", claim)


def claim_task(
    state_root: str | Path,
    run_ref: str,
    task_id: str,
    *,
    source_root: str | Path,
    workspace_id: str,
    capabilities: dict[str, dict[str, str]],
) -> Stored:
    """Start the task's first attempt; the published claim is the commit point."""
    return _publish_claim(
        state_root, run_ref, task_id, source_root, workspace_id, capabilities, None
    )


def retry_task(
    state_root: str | Path,
    run_ref: str,
    task_id: str,
    *,
    source_root: str | Path,
    workspace_id: str,
    capabilities: dict[str, dict[str, str]],
    expected_result_ref: str,
    expected_result_digest: str,
    expected_workorder_ref: str,
    expected_workorder_digest: str,
    review_remediation: dict[str, Any] | None = None,
) -> Stored:
    """Start the next attempt after a failed or interrupted one, or publish nothing.

    A succeeded attempt is followed only with ``review_remediation``: the lens, the
    non-pass report and the human's direction to fix it, each bound exactly.

    The request names the result it follows and the head WorkOrder; anything else is
    refused. Publication is not idempotent: after a lost response, read the Run to find
    the claim instead of asking again, and never relaunch the worker for it.
    """
    # Owned like the capabilities: a value that cannot be owned fails the shape check.
    if review_remediation is not None:
        try:
            review_remediation = owned_json(review_remediation)
        except ContractError:
            review_remediation = {}
    expected = _Expected(
        expected_workorder_ref,
        expected_workorder_digest,
        expected_result_ref,
        expected_result_digest,
        review_remediation,
    )
    return _publish_claim(
        state_root, run_ref, task_id, source_root, workspace_id, capabilities, expected
    )


def _checked_report(report: dict[str, Any]) -> dict[str, Any]:
    """The owned report has both the exact fields and valid values."""
    if set(report) - {_UNCERTAIN_EFFECTS} != _REPORT_FIELDS or not valid_report(report):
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
    # Whether effects were reported is part of the report, so absence counts too.
    fields = (_REPORT_FIELDS | {_UNCERTAIN_EFFECTS}) & set(stored.record)
    if {field: stored.record[field] for field in fields} != report:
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
    owned, failure = owned_json_outcome(report)
    with open_for_write(run):
        if failure is not None:
            raise failure
        assert owned is not None
        report = _checked_report(owned)
        snap = load_snapshot(run)
        records = snap.history.tasks.get(task_id) if type(task_id) is str else None
        if records is None or records.tip is None:
            raise ContractError(NO_CLAIM)
        slot, attempt = _named_attempt(records, claim_ref, claim_digest)
        claim = attempt.claim
        exact_id = workspace_id if type(workspace_id) is str else None
        _required_id({"id": exact_id}, "id", "workspace identity")
        if workspace_id != claim.record["workspace_id"]:
            raise ContractError(WORKSPACE_MISMATCH)
        if slot < len(records.attempts):
            return _acknowledge(attempt, report)
        evidence, violations = collect_evidence(
            run.state / claim.record["output_ref"], claim.record["output_ref"]
        )
        entry = claimed_task(snap.history.revisions, claim)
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
            result["outputs"], bad_outputs = workspace_outputs(
                run.source, base_commit, entry["write_targets"]
            )
            violations = bad_outputs + violations
        result["scope_violations"] = violations
        require_valid_result(claim, result, task_id, slot, entry)
        return publish(run, f"tasks/{task_id}/results/{slot}.json", result)
