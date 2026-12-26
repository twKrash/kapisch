"""The four human review decisions: exact subject, scope and report binding."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ._task_artifacts import _DIGEST, ContractError, _serialize_json
from .review_report import (
    _ID,
    REVIEW_LENSES,
    _is_text,
    _matches,
    validate_review_report,
)

if TYPE_CHECKING:
    from ._multi_task_store import Stored

INVALID_REVIEW_DECISION = "invalid review decision"

# The scope fields of each type beyond the common task, result and lens.
_VARIANTS = {
    "review_remediation": frozenset(),
    "review_exception": frozenset({"finding_ids"}),
    "review_override": frozenset({"failed_report", "reason"}),
    "review_dispute": frozenset({"finding_ids", "reason"}),
}
REVIEW_DECISION_TYPES = frozenset(_VARIANTS)
_COMMON = frozenset({"task_id", "result", "lens"})
_REQUIRED = frozenset(
    {
        "decision_id",
        "run_id",
        "question_id",
        "question",
        "answer",
        "subject",
        "scope",
        "decision_type",
        "source_kind",
        "governing_inputs",
    }
)
_OPTIONAL = frozenset({"source_ref", "approving_party", "supersedes"})


def _require(condition: bool) -> None:
    if not condition:
        raise ContractError(INVALID_REVIEW_DECISION)


def _subject(report: Stored) -> str:
    return f"review report {report.ref} sha256:{report.digest}"


def _binding(report: Stored) -> dict[str, str]:
    return {"ref": report.ref, "digest": report.digest}


def _scope_text(scope: dict[str, Any]) -> str:
    return _serialize_json(scope, INVALID_REVIEW_DECISION).decode().removesuffix("\n")


def _is_binding(value: Any) -> bool:
    return (
        type(value) is dict
        and value.keys() == {"ref", "digest"}
        and _is_text(value["ref"])
        and _matches(_DIGEST, value["digest"])
    )


def _check_scope(decision_type: str, scope: Any) -> None:
    _require(decision_type in _VARIANTS and type(scope) is dict)
    _require(scope.keys() == _COMMON | _VARIANTS[decision_type])
    _require(_matches(_ID, scope["task_id"]) and _is_binding(scope["result"]))
    _require(isinstance(scope["lens"], str) and scope["lens"] in REVIEW_LENSES)
    if "failed_report" in scope:
        _require(_is_binding(scope["failed_report"]))
    if "reason" in scope:
        _require(_is_text(scope["reason"]))
    if "finding_ids" in scope:
        ids = scope["finding_ids"]
        _require(type(ids) is list and bool(ids))
        _require(all(_matches(_ID, item) for item in ids))
        _require(all(before < after for before, after in zip(ids, ids[1:])))


def review_decision_scope(decision: dict[str, Any]) -> dict[str, Any]:
    """The parsed scope of a review decision, refused unless canonical."""
    text = decision["scope"]
    try:
        scope = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ContractError(INVALID_REVIEW_DECISION) from exc
    _check_scope(decision["decision_type"], scope)
    # Equality also refuses duplicate keys, which parsing would collapse.
    _require(_scope_text(scope) == text)
    return scope


def validate_review_decision_shape(decision: dict[str, Any]) -> None:
    """The closed field set of the four review types, after the common checks."""
    _require(_REQUIRED <= decision.keys() <= _REQUIRED | _OPTIONAL)
    _require(decision["answer"] == "authorize")
    review_decision_scope(decision)


def review_decision_request(
    decision_type: str,
    report: Stored,
    lens: str,
    *,
    finding_ids: list[str] | None = None,
    failed_report: Stored | None = None,
    reason: str | None = None,
) -> dict[str, str]:
    """The exact ``subject``, ``scope`` and ``answer`` a human is asked to give.

    This builds no decision: the coordinator records the human's direction.
    """
    target = _attempt_target(report)
    scope: dict[str, Any] = {
        "task_id": target["task_id"],
        "result": {"ref": target["result_ref"], "digest": target["result_digest"]},
        "lens": lens,
    }
    if finding_ids is not None:
        # Before sorting, which would split a string or fail on mixed types.
        _require(type(finding_ids) is list)
        _require(all(_matches(_ID, item) for item in finding_ids))
        scope["finding_ids"] = sorted(finding_ids)
    if failed_report is not None:
        _attempt_target(failed_report)
        scope["failed_report"] = _binding(failed_report)
    if reason is not None:
        scope["reason"] = reason
    _check_scope(decision_type, scope)
    return {
        "subject": _subject(report),
        "scope": _scope_text(scope),
        "answer": "authorize",
    }


def _attempt_target(report: Stored) -> dict[str, Any]:
    """The target of a valid attempt review report; refuses any other record."""
    validate_review_report(report.record)
    target = report.record["target"]
    _require(target["kind"] == "attempt")
    return target


def _verdict(report: Stored, scope: dict[str, Any]) -> str:
    """The report's verdict on the scope's lens, for the scope's exact result."""
    target = _attempt_target(report)
    result = {"ref": target["result_ref"], "digest": target["result_digest"]}
    _require(target["task_id"] == scope["task_id"] and result == scope["result"])
    verdict = next(
        (
            entry["verdict"]
            for entry in report.record["lenses"]
            if entry["lens"] == scope["lens"]
        ),
        None,
    )
    _require(verdict is not None)
    return verdict


def validate_review_decision_target(
    decision: dict[str, Any], reviews: list[Stored]
) -> None:
    """The decision names stored reports, in slot order, that can carry its type."""
    scope = review_decision_scope(decision)
    report = next((r for r in reviews if _subject(r) == decision["subject"]), None)
    _require(report is not None)
    verdict = _verdict(report, scope)
    decision_type = decision["decision_type"]
    if decision_type == "review_remediation":
        _require(verdict != "pass")
        return
    if decision_type == "review_override":
        failed = next(
            (r for r in reviews if _binding(r) == scope["failed_report"]), None
        )
        _require(failed is not None and verdict == "pass")
        _require(_verdict(failed, scope) == "fail")
        _require(reviews.index(failed) < reviews.index(report))
        return
    named = {
        finding["finding_id"]
        for finding in report.record["findings"]
        if finding["lens"] == scope["lens"]
    }
    _require(verdict == "fail" and set(scope["finding_ids"]) <= named)
