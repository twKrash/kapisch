"""Whether one cited review and its human decisions accept a lens."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from ._multi_task_records import History
from ._multi_task_reviews import latest_review
from ._multi_task_store import Attempt, Stored, slot_number
from ._review_decisions import (
    INVALID_REVIEW_DECISION,
    review_decision_request,
    review_decision_scope,
)
from ._task_artifacts import ContractError
from ._task_decisions import _DecisionRecord

INVALID_REVIEW_BINDINGS = "invalid gate review bindings"
REVIEW_NOT_INDEPENDENT = "review is not independent"
REVIEW_FAILED = "required review failed"
REVIEW_INCONCLUSIVE = "required review is inconclusive"
REVIEW_OVERRIDE_REQUIRED = "review override is required"
REVIEW_DECISION_STALE = "review decision is not current"
REVIEW_EXCEPTION_PROHIBITED = "review exception is prohibited"
REVIEW_DISPUTE_PROHIBITED = "review dispute is prohibited"
REVIEW_MISSING = "required review is missing"
REVIEW_STALE = "review is not current"

_SINGLE_DECISIONS = ("exception", "override")
_CITATION_REQUIRED = frozenset({"lens", "report"})
_CITATION_OPTIONAL = frozenset({*_SINGLE_DECISIONS, "disputes"})


def _require(condition: bool, error: str) -> None:
    if not condition:
        raise ContractError(error)


@dataclass(frozen=True)
class _Lens:
    """The selected review and lens a citation's decisions must bind."""

    review: Stored
    lens: str
    decisions: dict[str, _DecisionRecord]
    superseded: set[str]

    def cited(
        self,
        decision_type: str,
        binding: dict[str, str],
        failed_report: Stored | None = None,
    ) -> dict[str, Any]:
        """The scope of the cited decision, if it binds exactly this review."""
        record = self.decisions.get(binding["ref"])
        if (
            record is None
            or record.digest != binding["digest"]
            or record.decision["decision_type"] != decision_type
        ):
            raise ContractError(INVALID_REVIEW_DECISION)
        scope = review_decision_scope(record.decision)
        expected = review_decision_request(
            decision_type,
            self.review,
            self.lens,
            finding_ids=scope.get("finding_ids"),
            failed_report=failed_report,
            reason=scope.get("reason"),
        )
        _require(
            all(record.decision[name] == value for name, value in expected.items()),
            INVALID_REVIEW_DECISION,
        )
        _require(
            record.decision["decision_id"] not in self.superseded,
            REVIEW_DECISION_STALE,
        )
        return scope


def _check_pass(
    citation: dict[str, Any], selected: _Lens, failed_report: Stored | None
) -> None:
    _require(not citation.keys() & {"exception", "disputes"}, INVALID_REVIEW_BINDINGS)
    if failed_report is None:
        _require("override" not in citation, INVALID_REVIEW_BINDINGS)
        return
    _require("override" in citation, REVIEW_OVERRIDE_REQUIRED)
    selected.cited("review_override", citation["override"], failed_report)


def _undisputed(citation: dict[str, Any], selected: _Lens) -> dict[str, dict[str, Any]]:
    """The blocking findings of a failure that no cited dispute removes."""
    blockers = {
        finding["finding_id"]: finding
        for finding in selected.review.record["findings"]
        if finding["lens"] == selected.lens and finding["blocking"]
    }
    _require(bool(blockers), REVIEW_FAILED)
    if "disputes" not in citation:
        return blockers
    _require(bool(citation["disputes"]), REVIEW_DISPUTE_PROHIBITED)
    for binding in citation["disputes"]:
        disputed = set(selected.cited("review_dispute", binding)["finding_ids"])
        _require(
            disputed <= blockers.keys()
            and all(
                blockers[item]["severity"] != "P0"
                and blockers[item]["restriction"] == "none"
                for item in disputed
            ),
            REVIEW_DISPUTE_PROHIBITED,
        )
        for item in disputed:
            del blockers[item]
    return blockers


def _check_fail(
    citation: dict[str, Any], selected: _Lens, requirement: dict[str, Any]
) -> None:
    _require("override" not in citation, INVALID_REVIEW_BINDINGS)
    blockers = _undisputed(citation, selected)
    if "exception" not in citation:
        _require(not blockers, REVIEW_FAILED)
        return
    scope = selected.cited("review_exception", citation["exception"])
    _require(
        requirement["exceptions"] == "blocking_p2"
        and bool(blockers)
        and set(scope["finding_ids"]) == blockers.keys()
        and all(
            finding["severity"] == "P2" and finding["restriction"] == "none"
            for finding in blockers.values()
        ),
        REVIEW_EXCEPTION_PROHIBITED,
    )


def check_lens_disposition(
    citation: dict[str, Any],
    review: Stored,
    requirement: dict[str, Any],
    decisions: dict[str, _DecisionRecord],
    superseded: set[str],
    *,
    failed_report: Stored | None,
) -> None:
    """Refuse unless ``citation`` carries exactly the authority ``review`` needs.

    ``failed_report`` is the latest earlier failure on the same result and lens.
    """
    lens = citation["lens"]
    _require(review.record["provenance"]["independent_context"], REVIEW_NOT_INDEPENDENT)
    verdict = next(
        (e["verdict"] for e in review.record["lenses"] if e["lens"] == lens), None
    )
    _require(verdict is not None, INVALID_REVIEW_BINDINGS)
    _require(verdict != "inconclusive", REVIEW_INCONCLUSIVE)
    selected = _Lens(review, lens, decisions, superseded)
    if verdict == "pass":
        _check_pass(citation, selected, failed_report)
    else:
        _check_fail(citation, selected, requirement)


def override_published(
    decisions: dict[str, _DecisionRecord],
    review: Stored,
    lens: str,
    failed_report: Stored,
    superseded: set[str],
) -> bool:
    """Whether a current override already binds this pass and its failure."""
    selected = _Lens(review, lens, decisions, superseded)
    for ref, record in decisions.items():
        with suppress(ContractError):
            selected.cited(
                "review_override",
                {"ref": ref, "digest": record.digest},
                failed_report,
            )
            return True
    return False


def dispositions_published(
    decisions: dict[str, _DecisionRecord],
    review: Stored,
    lens: str,
    requirement: dict[str, Any],
    superseded: set[str],
) -> bool:
    """Whether current exceptions and disputes already let a gate accept this failure."""
    selected = _Lens(review, lens, decisions, superseded)
    cited: dict[str, list[tuple[set[str], dict[str, str]]]] = {
        "review_dispute": [],
        "review_exception": [],
    }
    for ref, record in decisions.items():
        kind = record.decision["decision_type"]
        if kind in cited:
            with suppress(ContractError):
                binding = {"ref": ref, "digest": record.digest}
                scope = selected.cited(kind, binding)
                cited[kind].append((set(scope["finding_ids"]), binding))
    by_size = sorted(cited["review_dispute"], key=lambda item: -len(item[0]))
    for excepted, exception in [(set(), None), *cited["review_exception"]]:
        disputes: list[dict[str, str]] = []
        # shortcut: greedy, so overlapping disputes can read as still failed; try
        # subsets if humans start publishing overlapping ones.
        for ids, binding in by_size:
            if ids & excepted:
                continue
            with suppress(ContractError):
                _undisputed({"disputes": [*disputes, binding]}, selected)
                disputes.append(binding)
        citation: dict[str, Any] = {"disputes": disputes} if disputes else {}
        if exception is not None:
            citation["exception"] = exception
        with suppress(ContractError):
            _check_fail(citation, selected, requirement)
            return True
    return False


def _is_binding(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"ref", "digest"}
        and all(type(item) is str for item in value.values())
    )


def _valid_citation(citation: Any) -> bool:
    if not (
        isinstance(citation, dict)
        and _CITATION_REQUIRED
        <= set(citation)
        <= _CITATION_REQUIRED | _CITATION_OPTIONAL
        and type(citation["lens"]) is str
        and _is_binding(citation["report"])
        and all(_is_binding(citation[k]) for k in _SINGLE_DECISIONS if k in citation)
    ):
        return False
    disputes = citation.get("disputes", [])
    if not isinstance(disputes, list) or not all(map(_is_binding, disputes)):
        return False
    refs = [item["ref"] for item in disputes]
    return refs == sorted(set(refs))


def failed_before(
    reviews: list[Stored], result: Stored, lens: str, through: int
) -> Stored | None:
    """The newest failure among the reports on ``result`` and ``lens``."""
    while (review := latest_review(reviews, result, lens, through)) is not None:
        if any(
            e["lens"] == lens and e["verdict"] == "fail"
            for e in review.record["lenses"]
        ):
            return review
        through = slot_number(review) - 1
    return None


def _check_citation(
    citation: dict[str, Any],
    result: Stored,
    requirement: dict[str, Any],
    history: History,
    through: int,
    superseded: set[str],
) -> None:
    lens = citation["lens"]
    review = latest_review(history.reviews, result, lens, through)
    if review is None:
        raise ContractError(REVIEW_MISSING)
    _require(
        citation["report"] == {"ref": review.ref, "digest": review.digest},
        REVIEW_STALE,
    )
    check_lens_disposition(
        citation,
        review,
        requirement,
        history.decisions,
        superseded,
        failed_report=failed_before(
            history.reviews, result, lens, slot_number(review) - 1
        ),
    )


def check_entry_reviews(
    entry: dict[str, Any],
    attempt: Attempt,
    requirement: dict[str, Any] | None,
    history: History,
    through: int,
    superseded: set[str],
) -> None:
    """An eligible entry cites one accepting review per required lens, in order."""
    if requirement is None:
        _require("reviews" not in entry, INVALID_REVIEW_BINDINGS)
        return
    citations = entry.get("reviews")
    _require(
        isinstance(citations, list)
        and all(map(_valid_citation, citations))
        and [c["lens"] for c in citations] == requirement["lenses"],
        INVALID_REVIEW_BINDINGS,
    )
    assert attempt.result is not None and isinstance(citations, list)
    for citation in citations:
        try:
            _check_citation(
                citation, attempt.result, requirement, history, through, superseded
            )
        except ContractError as exc:
            where = f"{entry['task_id']}: {citation['lens']}"
            raise ContractError(f"{exc}: {where}") from exc


def review_decision_ids(entry: Any, history: History) -> set[str]:
    """The ids of the decisions a gate entry's citations consume.

    Callers collect these before the entry is validated, so a malformed citation
    contributes nothing here and is refused by ``check_entry_reviews``.
    """
    citations = entry.get("reviews") if isinstance(entry, dict) else None
    if not isinstance(citations, list):
        return set()
    bound = [
        binding
        for citation in filter(_valid_citation, citations)
        for binding in (
            *(citation[k] for k in _SINGLE_DECISIONS if k in citation),
            *citation.get("disputes", []),
        )
    ]
    return {
        history.decisions[item["ref"]].decision["decision_id"]
        for item in bound
        if item["ref"] in history.decisions
    }
