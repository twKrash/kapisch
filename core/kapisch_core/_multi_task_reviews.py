"""Stored attempt reviews: target bindings, selection and prefix numbers."""

from __future__ import annotations

from typing import Any

from ._multi_task_store import Attempt, Stored, TaskRecords, slot_number
from ._task_artifacts import ContractError
from .review_report import validate_review_report

REVIEW_RESULT_MISMATCH = "review does not bind a stored attempt result"
REVIEW_REVISION_MISMATCH = "review revision does not match the claimed baseline"
INVALID_REVIEW_SEQUENCE = "invalid review sequence"


def _reviewed_attempt(
    target: dict[str, Any], tasks: dict[str, TaskRecords]
) -> Attempt | None:
    if target["kind"] != "attempt":
        return None
    records = tasks.get(target["task_id"], TaskRecords())
    return next(
        (
            attempt
            for attempt in records.attempts
            if attempt.result is not None
            and attempt.result.ref == target["result_ref"]
            and attempt.result.digest == target["result_digest"]
        ),
        None,
    )


def validate_stored_review(review: Stored, tasks: dict[str, TaskRecords]) -> None:
    """A persisted report must name a stored result of this Run and its baseline."""
    validate_review_report(review.record)
    target = review.record["target"]
    attempt = _reviewed_attempt(target, tasks)
    if attempt is None:
        raise ContractError(REVIEW_RESULT_MISMATCH)
    revision = target["revision"]
    if revision is None or revision["base"] != attempt.claim.record["base_commit"]:
        raise ContractError(REVIEW_REVISION_MISMATCH)
    # A claim precedes every report on its own result.
    if attempt.claim.record.get("review_seq", 0) >= slot_number(review):
        raise ContractError(INVALID_REVIEW_SEQUENCE)


def lens_verdict(review: Stored, result: Stored, lens: str) -> str | None:
    """The verdict on ``lens``, if ``review`` targets ``result`` and evaluates it."""
    target = review.record["target"]
    if (target.get("result_ref"), target.get("result_digest")) != (
        result.ref,
        result.digest,
    ):
        return None
    return next(
        (e["verdict"] for e in review.record["lenses"] if e["lens"] == lens), None
    )


def latest_review(
    reviews: list[Stored], result: Stored, lens: str, through: int
) -> Stored | None:
    """The newest report on ``result`` and ``lens`` among slots ``1..through``."""
    for review in reversed(reviews):
        if slot_number(review) <= through and lens_verdict(review, result, lens):
            return review
    return None


def review_sequence(record: dict[str, Any], available: int) -> int:
    """The record's review prefix: absent is zero, else ``1..available``."""
    if "review_seq" not in record:
        return 0
    value = record["review_seq"]
    if type(value) is not int or not 1 <= value <= available:
        raise ContractError(INVALID_REVIEW_SEQUENCE)
    return value
