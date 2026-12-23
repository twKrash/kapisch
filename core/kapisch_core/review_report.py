"""The portable ``review_report/1`` contract: pure validation and canonical bytes.

A report is reviewer evidence, never approval. Validation does no I/O, opens no
Run and never dereferences a ref.
"""

from __future__ import annotations

import re
from typing import Any

from ._task_artifacts import (
    _DIGEST,
    _RUN_ID,
    ContractError,
    _owned_json_copy,
    _serialize_json,
)

REVIEW_REPORT_VERSION: str = "review_report/1"
REVIEW_LENSES: frozenset[str] = frozenset(
    {
        "intent_requirements",
        "research_documentation",
        "architecture_contracts",
        "decision_readiness",
        "code_quality",
        "security_privacy",
        "testing_verification",
        "operations_deployment",
    }
)

INVALID_REVIEW_REPORT = "invalid review report"
UNSUPPORTED_REVIEW_VERSION = "unsupported review report version"
INVALID_REVIEW_TARGET = "invalid review target"
INVALID_REVIEW_LENS = "invalid review lens"
INVALID_REVIEW_FINDING = "invalid review finding"
INCONSISTENT_REVIEW_VERDICT = "inconsistent review verdict"
INVALID_REVIEW_PROVENANCE = "invalid review provenance"

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_RESULT_REF = re.compile(
    r"\.kapisch/runs/([^/]+)/tasks/([^/]+)/results/[1-9][0-9]*\.json"
)

_ROOT_FIELDS = frozenset(
    {
        "version",
        "target",
        "lenses",
        "findings",
        "unresolved_issues",
        "recommendation",
        "escalation",
        "verification_done",
        "verification_omitted",
        "limitations",
        "provenance",
    }
)
_REVISION_FIELDS = frozenset({"base", "head", "working_tree_digest"})
_ATTEMPT_FIELDS = frozenset(
    {"kind", "task_id", "result_ref", "result_digest", "revision"}
)
_ARTIFACTS_FIELDS = frozenset({"kind", "artifacts", "governing_sources"})
_ARTIFACT_FIELDS = frozenset({"ref", "version", "digest"})
_LENS_FIELDS = frozenset({"lens", "verdict", "criteria", "evidence"})
_FINDING_TEXTS = (
    "location",
    "trigger",
    "impact",
    "required_fix",
    "required_regression_coverage",
)
_FINDING_FIELDS = frozenset(_FINDING_TEXTS) | {
    "finding_id",
    "lens",
    "severity",
    "blocking",
    "confidence",
    "evidence",
    "restriction",
}
_PROVENANCE_FIELDS = frozenset({"reviewer_role", "independent_context", "read_only"})
_REPORT_TEXT_LISTS = (
    "unresolved_issues",
    "escalation",
    "verification_done",
    "verification_omitted",
    "limitations",
)
_VERDICTS = ("pass", "fail", "inconclusive")
_CONFIDENCES = ("high", "medium", "low")
_RESTRICTIONS = ("none", "normative", "security")
_READ_ONLY = ("enforced", "instructed", "unavailable")
# The blocking values each severity allows.
_BLOCKING = {"P0": (True,), "P1": (True,), "P2": (True, False), "P3": (False,)}


def validate_review_report(report: dict[str, Any]) -> None:
    """Refuse anything but a complete ``review_report/1`` value."""
    _validate(_owned(report))


def review_report_bytes(report: dict[str, Any]) -> bytes:
    """The canonical task-first bytes of a validated, owned copy of ``report``."""
    record = _owned(report)
    _validate(record)
    return _serialize_json(record, INVALID_REVIEW_REPORT)


def _owned(report: dict[str, Any]) -> Any:
    try:
        return _owned_json_copy(report, INVALID_REVIEW_REPORT)
    except ContractError as exc:
        raise ContractError(INVALID_REVIEW_REPORT) from exc


def _validate(report: Any) -> None:
    _require(type(report) is dict, INVALID_REVIEW_REPORT)
    version = report.get("version", REVIEW_REPORT_VERSION)
    _require(version == REVIEW_REPORT_VERSION, UNSUPPORTED_REVIEW_VERSION)
    _closed(report, _ROOT_FIELDS, INVALID_REVIEW_REPORT)
    _validate_target(report["target"])
    for name in _REPORT_TEXT_LISTS:
        _require(_is_texts(report[name]), INVALID_REVIEW_REPORT)
    _require(_is_text(report["recommendation"]), INVALID_REVIEW_REPORT)
    verdicts = _validate_lenses(report)
    for lens in _validate_findings(report["findings"], verdicts):
        _require(verdicts[lens] != "pass", INCONSISTENT_REVIEW_VERDICT)
    _validate_provenance(report["provenance"])


def _require(condition: bool, error: str) -> None:
    if not condition:
        raise ContractError(error)


def _closed(value: Any, fields: frozenset[str], error: str) -> dict[str, Any]:
    _require(type(value) is dict and value.keys() == fields, error)
    return value


def _matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _is_text(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_texts(value: Any) -> bool:
    return type(value) is list and all(_is_text(item) for item in value)


def _validate_lenses(report: dict[str, Any]) -> dict[str, str]:
    """Each evaluated lens and its original verdict."""
    lenses = report["lenses"]
    _require(type(lenses) is list and bool(lenses), INVALID_REVIEW_LENS)
    verdicts: dict[str, str] = {}
    named_gap = bool(report["verification_omitted"] or report["limitations"])
    for value in lenses:
        entry = _closed(value, _LENS_FIELDS, INVALID_REVIEW_LENS)
        lens, verdict = entry["lens"], entry["verdict"]
        _require(
            isinstance(lens, str)
            and lens in REVIEW_LENSES
            and lens not in verdicts
            and verdict in _VERDICTS
            and bool(entry["criteria"])
            and _is_texts(entry["criteria"])
            and _is_texts(entry["evidence"]),
            INVALID_REVIEW_LENS,
        )
        # A conclusive verdict rests on evidence; an inconclusive one names a gap.
        _require(
            bool(entry["evidence"]) or (verdict == "inconclusive" and named_gap),
            INVALID_REVIEW_LENS,
        )
        verdicts[lens] = verdict
    return verdicts


def _validate_findings(findings: Any, verdicts: dict[str, str]) -> set[str]:
    """Check every finding; return the lenses that have a blocking one."""
    _require(type(findings) is list, INVALID_REVIEW_FINDING)
    seen: set[str] = set()
    blocked: set[str] = set()
    for value in findings:
        item = _closed(value, _FINDING_FIELDS, INVALID_REVIEW_FINDING)
        finding_id, lens = item["finding_id"], item["lens"]
        severity, blocking = item["severity"], item["blocking"]
        _require(
            _matches(_ID, finding_id)
            and finding_id not in seen
            and isinstance(lens, str)
            and lens in verdicts
            and isinstance(severity, str)
            and type(blocking) is bool
            and blocking in _BLOCKING.get(severity, ())
            and item["confidence"] in _CONFIDENCES
            and item["restriction"] in _RESTRICTIONS
            and all(_is_text(item[name]) for name in _FINDING_TEXTS)
            and bool(item["evidence"])
            and _is_texts(item["evidence"]),
            INVALID_REVIEW_FINDING,
        )
        seen.add(finding_id)
        if blocking:
            blocked.add(lens)
    return blocked


def _validate_provenance(value: Any) -> None:
    provenance = _closed(value, _PROVENANCE_FIELDS, INVALID_REVIEW_PROVENANCE)
    _require(
        provenance["reviewer_role"] == "kapisch-reviewer"
        and type(provenance["independent_context"]) is bool
        and provenance["read_only"] in _READ_ONLY,
        INVALID_REVIEW_PROVENANCE,
    )


def _validate_target(target: Any) -> None:
    kind = target.get("kind") if type(target) is dict else None
    if kind == "revision":
        _closed(target, _REVISION_FIELDS | {"kind"}, INVALID_REVIEW_TARGET)
        _validate_revision({key: target[key] for key in _REVISION_FIELDS})
    elif kind == "attempt":
        _validate_attempt(target)
    else:
        _require(kind == "artifacts", INVALID_REVIEW_TARGET)
        _validate_artifacts(target)


def _validate_revision(value: Any) -> None:
    revision = _closed(value, _REVISION_FIELDS, INVALID_REVIEW_TARGET)
    base, head = revision["base"], revision["head"]
    _require(
        _matches(_COMMIT, base)
        and _matches(_COMMIT, head)
        and len(base) == len(head)
        and _matches(_DIGEST, revision["working_tree_digest"]),
        INVALID_REVIEW_TARGET,
    )


def _validate_attempt(value: dict[str, Any]) -> None:
    target = _closed(value, _ATTEMPT_FIELDS, INVALID_REVIEW_TARGET)
    ref = target["result_ref"]
    path = _RESULT_REF.fullmatch(ref) if isinstance(ref, str) else None
    _require(
        _matches(_ID, target["task_id"])
        and path is not None
        and _matches(_RUN_ID, path[1])
        and path[2] == target["task_id"]
        and _matches(_DIGEST, target["result_digest"]),
        INVALID_REVIEW_TARGET,
    )
    if target["revision"] is not None:
        _validate_revision(target["revision"])


def _validate_artifacts(value: dict[str, Any]) -> None:
    target = _closed(value, _ARTIFACTS_FIELDS, INVALID_REVIEW_TARGET)
    _require(bool(target["artifacts"]), INVALID_REVIEW_TARGET)
    digests: dict[tuple[str, str], str] = {}
    for name in ("artifacts", "governing_sources"):
        items = target[name]
        _require(type(items) is list, INVALID_REVIEW_TARGET)
        seen: set[tuple[str, str]] = set()
        for value in items:
            item = _closed(value, _ARTIFACT_FIELDS, INVALID_REVIEW_TARGET)
            _require(
                _is_text(item["ref"])
                and _is_text(item["version"])
                and _matches(_DIGEST, item["digest"]),
                INVALID_REVIEW_TARGET,
            )
            identity = (item["ref"], item["version"])
            _require(
                identity not in seen
                and digests.setdefault(identity, item["digest"]) == item["digest"],
                INVALID_REVIEW_TARGET,
            )
            seen.add(identity)
