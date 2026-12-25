"""Whether a required review still lets a result be built on or completed.

One rule for live status and admission and for cold replay of a claim: the gate
accepted the result, no later report on it is a non-pass, and the decisions the
gate consumed still hold, all judged inside one review prefix.
"""

from __future__ import annotations

from typing import Any

from ._multi_task_attempts import claimed_task
from ._multi_task_records import History
from ._multi_task_review_gate import (
    REVIEW_DECISION_STALE,
    REVIEW_FAILED,
    REVIEW_INCONCLUSIVE,
    REVIEW_MISSING,
    REVIEW_NOT_INDEPENDENT,
    REVIEW_OVERRIDE_REQUIRED,
    dispositions_published,
    failed_before,
    override_published,
    review_decision_ids,
)
from ._multi_task_reviews import latest_review, lens_verdict, review_sequence
from ._multi_task_schema import task_entries, task_lineage
from ._multi_task_store import Attempt, Stored, TaskRecords, slot_number
from ._review_decisions import (
    REVIEW_DECISION_TYPES,
    _binding,
    _subject,
    review_decision_request,
    review_decision_scope,
)
from ._task_artifacts import ContractError
from .review_report import REVIEW_LENSES

REVIEW_GATE_REQUIRED = "a new review gate is required"
REVIEW_REMEDIATION_REQUIRED = "review remediation direction is required"
REVIEW_DEPENDENT_CLAIMED = "a dependent of the rejected result is already claimed"

_DIRECTION = "review_remediation"
_NONPASS = ("fail", "inconclusive")


def _accepted(
    history: History, gate: Stored | None, task_id: str
) -> tuple[Stored, list[dict[str, Any]]] | None:
    """The result a validated gate accepted for ``task_id`` and what it cited."""
    entry = next(
        (e for e in (gate.record["tasks"] if gate else []) if e["task_id"] == task_id),
        None,
    )
    if entry is None or entry["eligibility"] != "eligible":
        return None
    binding = (entry["accepted_result_ref"], entry["accepted_result_digest"])
    for attempt in history.tasks[task_id].attempts:
        result = attempt.result
        if result is not None and (result.ref, result.digest) == binding:
            return result, entry.get("reviews", [])
    return None


def _cited_blocker(
    history: History,
    gate: Stored,
    result: Stored,
    citation: dict[str, Any],
    through: int,
    superseded: set[str],
) -> str | None:
    if review_decision_ids({"reviews": [citation]}, history) & superseded:
        return REVIEW_DECISION_STALE
    judged = review_sequence(gate.record, len(history.reviews))
    later = history.reviews[judged:through]
    # A later pass does not clear a later non-pass; only an accepting gate does.
    if any(
        lens_verdict(review, result, citation["lens"]) not in (None, "pass")
        for review in later
    ):
        return REVIEW_GATE_REQUIRED
    return None


def _uncited_blocker(
    history: History,
    result: Stored,
    lens: str,
    requirement: dict[str, Any],
    through: int,
    superseded: set[str],
) -> str:
    """Why no gate accepts ``result`` yet, from the report a gate would select."""
    review = latest_review(history.reviews, result, lens, through)
    if review is None:
        return REVIEW_MISSING
    if not review.record["provenance"]["independent_context"]:
        return REVIEW_NOT_INDEPENDENT
    verdict = lens_verdict(review, result, lens)
    failed = failed_before(history.reviews, result, lens, slot_number(review) - 1)
    if verdict == "inconclusive":
        # It does not settle an earlier failure.
        return REVIEW_INCONCLUSIVE if failed is None else REVIEW_FAILED
    if verdict == "fail":
        if dispositions_published(
            history.decisions, review, lens, requirement, superseded
        ):
            return REVIEW_GATE_REQUIRED
        return REVIEW_FAILED
    if failed is None or override_published(
        history.decisions, review, lens, failed, superseded
    ):
        return REVIEW_GATE_REQUIRED
    return REVIEW_OVERRIDE_REQUIRED


def lens_blockers(
    history: History,
    gate: Stored | None,
    task_id: str,
    requirement: dict[str, Any],
    result: Stored | None,
    through: int,
    superseded: set[str],
) -> list[tuple[str, str]]:
    """``(lens, blocker)`` per required lens that does not accept ``result``."""
    lenses = requirement["lenses"]
    accepted = _accepted(history, gate, task_id)
    if result is None:
        return [(lens, REVIEW_MISSING) for lens in lenses]
    cited = {}
    if accepted is not None and accepted[0] == result:
        cited = {citation["lens"]: citation for citation in accepted[1]}
    found = []
    for lens in lenses:
        if lens in cited:
            assert gate is not None
            blocker = _cited_blocker(
                history, gate, result, cited[lens], through, superseded
            )
        else:
            blocker = _uncited_blocker(
                history, result, lens, requirement, through, superseded
            )
        if blocker is not None:
            found.append((lens, blocker))
    return found


def lens_evidence(
    history: History,
    requirement: dict[str, Any],
    result: Stored,
    superseded: set[str],
) -> list[dict[str, Any]]:
    """Per required lens, the bindings a gate citation or a decision is built from."""
    reviews = history.reviews
    subjects = {_subject(review): review for review in reviews}
    target = _binding(result)
    current = [
        (ref, record, review_decision_scope(record.decision))
        for ref, record in sorted(history.decisions.items())
        if record.decision["decision_type"] in REVIEW_DECISION_TYPES
        and record.decision["decision_id"] not in superseded
    ]
    found = []
    for lens in requirement["lenses"]:
        entry: dict[str, Any] = {"lens": lens}
        review = latest_review(reviews, result, lens, len(reviews))
        if review is not None:
            entry["report"] = _binding(review)
            failed = failed_before(reviews, result, lens, slot_number(review) - 1)
            if failed is not None:
                entry["failed_report"] = _binding(failed)
        # Any report of the result may carry a decision, not only the latest.
        entry["decisions"] = [
            {
                "decision_type": record.decision["decision_type"],
                "ref": ref,
                "digest": record.digest,
                "report": _binding(subjects[record.decision["subject"]]),
                "scope": scope,
            }
            for ref, record, scope in current
            if scope["result"] == target and scope["lens"] == lens
        ]
        found.append(entry)
    return found


def latest_result(history: History, task_id: str) -> Stored | None:
    """The succeeded result of the task's newest attempt, if it has one."""
    tip = history.tasks.get(task_id, TaskRecords()).tip
    result = tip.result if tip else None
    if result is None or result.record["status"] != "succeeded":
        return None
    return result


def rejects(history: History, result: Stored, lenses: list[str], through: int) -> bool:
    """Whether any report in the prefix is a non-pass of ``result`` on a lens."""
    return any(
        lens_verdict(review, result, lens) in _NONPASS
        for review in history.reviews[:through]
        for lens in lenses
    )


def _directs(
    history: History,
    predecessor: Attempt,
    request: dict[str, Any],
    through: int,
    superseded: set[str],
) -> bool:
    """Whether ``request`` names a required lens, a non-pass report of the result
    on it and the current human direction to fix exactly that."""
    result, lens = predecessor.result, request["lens"]
    requirement = claimed_task(history.revisions, predecessor.claim).get("review")
    report = next(
        (r for r in history.reviews[:through] if _binding(r) == request["report"]),
        None,
    )
    record = history.decisions.get(request["decision"]["ref"])
    if (
        result is None
        or requirement is None
        or lens not in requirement["lenses"]
        or report is None
        or lens_verdict(report, result, lens) not in _NONPASS
        or record is None
        or record.digest != request["decision"]["digest"]
        or record.decision["decision_type"] != _DIRECTION
        or record.decision["decision_id"] in superseded
    ):
        return False
    asked = review_decision_request(_DIRECTION, report, lens)
    return all(record.decision[key] == value for key, value in asked.items())


def check_remediation(
    history: History,
    predecessor: Attempt,
    request: dict[str, Any],
    through: int,
    superseded: set[str],
) -> None:
    if not _directs(history, predecessor, request, through, superseded):
        task_id = predecessor.claim.record["task_id"]
        raise ContractError(
            f"{REVIEW_REMEDIATION_REQUIRED}: {task_id}: {request['lens']}"
        )


def directed_fix(history: History, predecessor: Attempt, superseded: set[str]) -> bool:
    """Whether some stored report and direction would admit a remediation."""
    return any(
        _directs(
            history,
            predecessor,
            {
                "lens": lens,
                "report": _binding(report),
                "decision": {"ref": ref, "digest": record.digest},
            },
            len(history.reviews),
            superseded,
        )
        for ref, record in history.decisions.items()
        if record.decision["decision_type"] == _DIRECTION
        for report in history.reviews
        for lens in REVIEW_LENSES
    )


def dependent_claimed(history: History, task_id: str) -> bool:
    """Whether any claim, of a removed task too, was built on ``task_id``."""
    return any(
        task_id in claimed_task(history.revisions, attempt.claim)["depends_on"]
        for records in history.tasks.values()
        for attempt in records.attempts
    )


def review_text(task_id: str, blockers: list[tuple[str, str]]) -> list[str]:
    return [f"{blocker}: {task_id}: {lens}" for lens, blocker in blockers]


def ancestor_review_reasons(
    history: History,
    work: Stored,
    gate: Stored | None,
    task_id: str,
    through: int,
    superseded: set[str],
    *,
    replay: bool = False,
) -> list[str]:
    """Why a reviewed ancestor of ``task_id`` in ``work`` does not release it."""
    tasks = task_entries(work.record)
    reasons = []
    for ancestor in sorted(task_lineage(tasks, task_id) - {task_id}):
        requirement = tasks[ancestor].get("review")
        if requirement is None:
            continue
        lenses = requirement["lenses"]
        if replay:
            # Replay judges what the bound gate accepted: a later attempt on the
            # ancestor must not revoke it. A gate that accepted nothing released
            # nothing.
            accepted = _accepted(history, gate, ancestor)
            if accepted is None:
                blockers = [(lens, REVIEW_GATE_REQUIRED) for lens in lenses]
                reasons.extend(review_text(ancestor, blockers))
                continue
            result = accepted[0]
        else:
            result = latest_result(history, ancestor)
        blockers = lens_blockers(
            history, gate, ancestor, requirement, result, through, superseded
        )
        reasons.extend(review_text(ancestor, blockers))
    return reasons
