"""Validate coordinator assessments and replay the edges that consumed them."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ._multi_task_attempt_view import reported_attempt
from ._multi_task_attempts import (
    RETRYABLE_STATUSES,
    claimed_task,
    claimed_workorder,
)
from ._multi_task_records import History
from ._multi_task_review_flow import rejects
from ._multi_task_reviews import review_sequence
from ._multi_task_schema import authority_binding, issue_lineage, task_entries
from ._multi_task_store import Attempt, Stored, TaskRecords
from ._task_artifacts import ContractError

INVALID_CARRY_FORWARD = "invalid carry-forward assessment"
CARRY_FORWARD_UNBOUND = "carry-forward assessment does not bind the report"
CARRY_FORWARD_PURPOSE = "carry-forward purpose does not match the result status"
ELIGIBLE_ASSESSMENT = "carry-forward assessment cannot support gate eligibility"
REUSE_UNASSESSED = "result needs a current reuse assessment"
CHECKPOINT_UNASSESSED = "retry needs a current checkpoint assessment"

_REUSE = "reuse_result"
_RETRY = "retry_checkpoint"
_SOURCE = "source_result"
_TARGET = "target_workorder"
_FIELDS = frozenset(
    {
        "purpose",
        "verdict",
        "reason",
        "source_result_ref",
        "source_result_digest",
        "target_workorder_ref",
        "target_workorder_digest",
    }
)


def _names(record: dict[str, Any], prefix: str, stored: Stored) -> bool:
    return (record.get(f"{prefix}_ref"), record.get(f"{prefix}_digest")) == (
        stored.ref,
        stored.digest,
    )


def authority_changed(history: History, source_claim: Stored, target: Stored) -> bool:
    source = claimed_workorder(history.revisions, source_claim)
    return source.ref != target.ref and (
        authority_binding(source.record) != authority_binding(target.record)
    )


def _verdict(
    entry: dict[str, Any], purpose: str, result: Stored, target: Stored
) -> Any:
    """The verdict of the entry's assessment if it names exactly this edge."""
    assessment = entry.get("carry_forward")
    if (
        isinstance(assessment, dict)
        and assessment.get("purpose") == purpose
        and _names(assessment, _SOURCE, result)
        and _names(assessment, _TARGET, target)
    ):
        return assessment.get("verdict")
    return None


def carries(
    entry: dict[str, Any], purpose: str, result: Stored, target: Stored
) -> bool:
    return _verdict(entry, purpose, result, target) == "compatible"


def _validate_shape(entry: dict[str, Any]) -> None:
    assessment = entry["carry_forward"]
    if entry.get("eligibility") not in ("pending", "ineligible", "eligible"):
        raise ContractError(INVALID_CARRY_FORWARD)
    if (
        not isinstance(assessment, dict)
        or set(assessment) != _FIELDS
        or not all(
            isinstance(value, str) and value.strip() for value in assessment.values()
        )
        or assessment["purpose"] not in (_RETRY, _REUSE)
        or assessment["verdict"] not in ("compatible", "incompatible")
    ):
        raise ContractError(INVALID_CARRY_FORWARD)


def _find_entry(record: dict[str, Any], task_id: str) -> dict[str, Any]:
    tasks = record.get("tasks")
    if not isinstance(tasks, list):
        return {}
    entries = [e for e in tasks if isinstance(e, dict) and e.get("task_id") == task_id]
    return entries[0] if len(entries) == 1 else {}


def _reported_result(
    assessment: dict[str, Any], reported: dict[str, Any], attempts: tuple[Attempt, ...]
) -> Stored | None:
    for attempt in attempts:
        result = attempt.result
        if (
            result is not None
            and _names(assessment, _SOURCE, result)
            and any(
                _names(item, "result", result)
                for item in (reported, *reported.get("earlier_attempts", []))
            )
        ):
            return result
    return None


def _supports_eligibility(
    entry: dict[str, Any], reported: dict[str, Any], result: Stored, target: Stored
) -> bool:
    return (
        carries(entry, _REUSE, result, target)
        and _names(entry, "accepted_result", result)
        and _names(reported, "result", result)
        and reported.get("status") == "succeeded"
        and not result.record["scope_violations"]
    )


def _rejected(history: History, attempt: Attempt, through: int) -> bool:
    """Whether a review in the prefix rejects a success its task requires reviewed."""
    requirement = claimed_task(history.revisions, attempt.claim).get("review")
    result = attempt.result
    return (
        requirement is not None
        and result is not None
        and rejects(history, result, requirement["lenses"], through)
    )


def _check_assessment(
    entry: dict[str, Any],
    report: Stored,
    history: History,
    target: Stored,
    through: int,
) -> None:
    assessment = entry["carry_forward"]
    _validate_shape(entry)
    task_id = entry["task_id"]
    records = history.tasks.get(task_id)
    reported = _find_entry(report.record, task_id)
    result = (
        _reported_result(assessment, reported, records.attempts) if records else None
    )
    if (
        result is None
        or not _names(assessment, _TARGET, target)
        or task_id not in task_entries(target.record)
    ):
        raise ContractError(CARRY_FORWARD_UNBOUND)
    purpose = assessment["purpose"]
    statuses = RETRYABLE_STATUSES if purpose == _RETRY else ("succeeded",)
    # A success is a checkpoint only for a remediation of a rejected review.
    if result.record["status"] not in statuses and not (
        purpose == _RETRY
        and any(
            attempt.result == result and _rejected(history, attempt, through)
            for attempt in records.attempts
        )
    ):
        raise ContractError(CARRY_FORWARD_PURPOSE)
    if entry.get("eligibility") == "eligible" and not _supports_eligibility(
        entry, reported, result, target
    ):
        raise ContractError(ELIGIBLE_ASSESSMENT)


def reuse_current(entry: dict[str, Any], history: History, target: Stored) -> bool:
    """Whether the entry accepts a result that can be used at this revision."""
    if entry.get("eligibility") != "eligible":
        return False
    records = history.tasks.get(entry["task_id"])
    return _reuses(entry, history, records.tip if records else None, target)


def _reuses(
    entry: dict[str, Any], history: History, attempt: Attempt | None, target: Stored
) -> bool:
    if (
        attempt is None
        or attempt.result is None
        or not _names(entry, "accepted_result", attempt.result)
    ):
        return False
    return not authority_changed(history, attempt.claim, target) or carries(
        entry, _REUSE, attempt.result, target
    )


def check_entry(
    entry: dict[str, Any], report: Stored, history: History, through: int
) -> None:
    """Assess a gate entry against its own report, never the head WorkOrder."""
    has_assessment = "carry_forward" in entry
    eligible = entry.get("eligibility") == "eligible"
    if not (has_assessment or eligible):
        return
    target = next(
        (
            work
            for work in history.revisions
            if _names(report.record, "workorder", work)
        ),
        None,
    )
    if target is None:
        raise ContractError(CARRY_FORWARD_UNBOUND)
    if has_assessment:
        _check_assessment(entry, report, history, target, through)
    if eligible:
        records = history.tasks.get(entry["task_id"], TaskRecords())
        judged = reported_attempt(_find_entry(report.record, entry["task_id"]), records)
        if not _reuses(entry, history, judged, target):
            raise ContractError(REUSE_UNASSESSED)


def checkpoint_current(
    history: History, gate: Stored | None, tip: Attempt, target: Stored
) -> bool:
    """Whether a retry of ``tip`` at ``target`` needs no assessment or has one.

    The entry may stay ineligible: a checkpoint assessment never accepts the failure.
    """
    result = tip.result
    if result is None or not authority_changed(history, tip.claim, target):
        return result is not None
    entry = _find_entry(gate.record, tip.claim.record["task_id"]) if gate else {}
    return carries(entry, _RETRY, result, target)


def checkpoint_rejected(
    history: History, gate: Stored | None, tip: Attempt, target: Stored
) -> bool:
    """Whether the latest gate says, for this exact edge, the checkpoint is unusable."""
    result = tip.result
    if gate is None or result is None:
        return False
    if not authority_changed(history, tip.claim, target):
        return False
    entry = _find_entry(gate.record, tip.claim.record["task_id"])
    return _verdict(entry, _RETRY, result, target) == "incompatible"


def reuse_assessment(
    history: History,
    entries: dict[str, dict[str, Any]],
    dependencies: list[str],
    target: Stored,
) -> str | None:
    """The dependency reuse assessment state at ``target``, independent of eligibility.

    ``"incompatible"`` for an exact current negative verdict, ``"missing"`` for a
    needed assessment with no current compatible one, otherwise ``None``.
    """
    missing = False
    for dependency in dependencies:
        records = history.tasks.get(dependency)
        tip = records.tip if records else None
        if tip is None or tip.result is None:
            continue
        result = tip.result
        if result.record["status"] != "succeeded":
            continue
        if not authority_changed(history, tip.claim, target):
            continue
        verdict = _verdict(entries.get(dependency, {}), _REUSE, result, target)
        if verdict == "incompatible":
            return "incompatible"
        if verdict != "compatible":
            missing = True
    return "missing" if missing else None


def _sources(
    history: History, claim: Stored, previous: Attempt | None
) -> Iterator[tuple[str, str, Attempt]]:
    if previous is not None:
        yield claim.record["task_id"], _RETRY, previous
    for task_id in claimed_task(history.revisions, claim)["depends_on"]:
        records = history.tasks.get(task_id)
        tip = records.tip if records else None
        if tip and tip.result and tip.result.record["status"] == "succeeded":
            yield task_id, _REUSE, tip


def _replay_gate_decision(
    history: History, claim: Stored, target: Stored, gate: Stored | None
) -> None:
    """Replay the bound gate's issue and dependency decisions for this claim."""
    tasks = task_entries(target.record)
    task_id = claim.record["task_id"]
    entries = {} if gate is None else {e["task_id"]: e for e in gate.record["tasks"]}
    if gate is not None:
        for issue in gate.record["issues"]:
            run_wide, hit = issue_lineage(issue, tasks, task_id)
            if run_wide:
                raise ContractError("latest gate lists a run-wide issue")
            if hit:
                raise ContractError(
                    f"latest gate lists an issue affecting: {', '.join(hit)}"
                )
    for dependency in tasks[task_id]["depends_on"]:
        if not reuse_current(entries.get(dependency, {}), history, target):
            raise ContractError(REUSE_UNASSESSED)


def check_claim_edges(
    history: History,
    claim: Stored,
    previous: Attempt | None,
    gate: Stored | None,
    report: Stored | None,
) -> None:
    """Replay the claim's original gate decision and changed-authority edges."""
    target = claimed_workorder(history.revisions, claim)
    _replay_gate_decision(history, claim, target, gate)
    for task_id, purpose, source in _sources(history, claim, previous):
        if not authority_changed(history, source.claim, target):
            continue
        entry = _find_entry(gate.record, task_id) if gate else {}
        result = source.result
        if (
            report is None
            or result is None
            or not carries(entry, purpose, result, target)
            or (purpose == _REUSE and entry.get("eligibility") != "eligible")
        ):
            raise ContractError(REUSE_UNASSESSED)
        through = review_sequence(gate.record, len(history.reviews)) if gate else 0
        check_entry(entry, report, history, through)
