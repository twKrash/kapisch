"""The one precedence relation replay orders a Run by (spec §8.3).

An edge ``(earlier, later)`` joins two record refs where an immutable binding the
producer validated, or slot order, proves ``earlier`` was published first. Everything
replay knows about a transition is read from the closure of these edges. Records may
not be validated yet: a malformed binding adds no edge and its own check refuses it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import pairwise
from typing import Any

from ._multi_task_attempts import claimed_task
from ._multi_task_records import History
from ._multi_task_report_check import _claim_gate_slot
from ._multi_task_schema import task_lineage
from ._multi_task_store import Attempt, Stored, TaskRecords, slot_number
from ._multi_task_supersession import _completion_decisions, _lineage
from ._review_decisions import (
    REVIEW_DECISION_TYPES,
    _subject,
    review_decision_scope,
)

_Edges = Iterator[tuple[str, str]]


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _ref(value: Any) -> str | None:
    """The ``ref`` of a binding, if it is shaped like one."""
    ref = value.get("ref") if isinstance(value, dict) else None
    return ref if isinstance(ref, str) else None


def _cited(entry: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """``(field, ref)`` of every report and decision a gate entry cites."""
    for citation in _dicts(entry.get("reviews")):
        for field in ("report", "exception", "override"):
            if ref := _ref(citation.get(field)):
                yield field, ref
        for binding in _dicts(citation.get("disputes")):
            if ref := _ref(binding):
                yield "dispute", ref


class _Run:
    """The records the edge rules read, indexed once."""

    def __init__(
        self, history: History, reports: list[Stored], gates: list[Stored]
    ) -> None:
        self.history, self.reports, self.gates = history, reports, gates
        self.tasks: dict[str, TaskRecords] = history.tasks
        self.attempts: list[Attempt] = [
            a for records in history.tasks.values() for a in records.attempts
        ]
        self.decision_refs = {
            r.decision["decision_id"]: ref for ref, r in history.decisions.items()
        }
        self.next_revision = {a.ref: b.ref for a, b in pairwise(history.revisions)}
        self.next_review = {a.ref: b.ref for a, b in pairwise(history.reviews)}
        records = [
            *history.revisions,
            *history.applicability,
            *history.decisions.values(),
            *history.reviews,
            *reports,
            *gates,
            *(a.claim for a in self.attempts),
            *(a.result for a in self.attempts if a.result is not None),
            *(o for a in self.attempts for o in a.observations),
        ]
        self.nodes = {record.ref for record in records}
        self.by_binding = {
            (record.ref, record.digest): record.ref for record in records
        }

    def decision_ids(self, refs: Iterable[str]) -> set[str]:
        return {
            self.history.decisions[ref].decision["decision_id"]
            for ref in refs
            if ref in self.history.decisions
        }

    def dispositions(self, entry: dict[str, Any]) -> set[str]:
        """Ids of the review decisions a gate entry cites."""
        return self.decision_ids([ref for _, ref in _cited(entry)])


# --- Slot order -----------------------------------------------------------------


def _slot_order(run: _Run) -> _Edges:
    """A record slot precedes the next: revisions, applicability, reviews,
    aggregations, gates."""
    history = run.history
    for slots in (
        history.revisions,
        history.applicability,
        history.reviews,
        run.reports,
        run.gates,
    ):
        yield from ((a.ref, b.ref) for a, b in pairwise(slots))


def _attempt_order(run: _Run) -> _Edges:
    """Claim, its result, its observations; the result and observations precede the
    task's next claim."""
    for records in run.tasks.values():
        for attempt in records.attempts:
            if attempt.result is not None:
                yield attempt.claim.ref, attempt.result.ref
                for observation in attempt.observations:
                    yield attempt.result.ref, observation.ref
        for before, after in pairwise(records.attempts):
            for stored in (before.claim, before.result, *before.observations):
                if stored is not None:
                    yield stored.ref, after.claim.ref


# --- A record names what already existed ----------------------------------------


def _decision_targets(run: _Run) -> _Edges:
    """A superseded decision precedes its superseder."""
    for ref, record in run.history.decisions.items():
        for target in record.decision.get("supersedes", []):
            yield run.decision_refs[target["decision_id"]], ref


def _decision_reports(run: _Run) -> _Edges:
    """The review reports a review decision names precede it."""
    reviews = run.history.reviews
    subjects = {_subject(review): review.ref for review in reviews}
    for ref, record in run.history.decisions.items():
        if record.decision["decision_type"] in REVIEW_DECISION_TYPES:
            yield subjects[record.decision["subject"]], ref
            scope = review_decision_scope(record.decision)
            if failed := _ref(scope.get("failed_report")):
                yield failed, ref


def _applicability_decisions(run: _Run) -> _Edges:
    for assessment in run.history.applicability:
        yield assessment.record["decision_ref"], assessment.ref


def _workorder_bindings(run: _Run) -> _Edges:
    """A revision follows its approval and applicability."""
    for work in run.history.revisions:
        for field in ("decision_ref", "applicability_ref"):
            yield str(work.record.get(field)), work.ref


def _claim_bindings(run: _Run) -> _Edges:
    """A claim follows its WorkOrder, gate, effect releases and remediation."""
    for attempt in run.attempts:
        record, ref = attempt.claim.record, attempt.claim.ref
        yield from (
            (source, ref)
            for field in ("workorder_ref", "gate_ref")
            if isinstance(source := record.get(field), str)
        )
        fix = record.get("review_remediation") or {}
        bound = [*_dicts(record.get("effect_releases")), *fix.values()]
        yield from ((source, ref) for item in bound if (source := _ref(item)))


def _review_results(run: _Run) -> _Edges:
    """The result a review targets precedes it."""
    for review in run.history.reviews:
        yield review.record["target"]["result_ref"], review.ref


def _report_bindings(run: _Run) -> _Edges:
    """An aggregation follows its WorkOrder and the claims and results it reports."""
    for report in run.reports:
        record = report.record
        named = [record.get("workorder_ref")]
        for entry in _dicts(record.get("tasks")):
            for item in (entry, *_dicts(entry.get("earlier_attempts"))):
                named += [item.get("claim_ref"), item.get("result_ref")]
        yield from ((ref, report.ref) for ref in named if isinstance(ref, str))


def _report_triggers(run: _Run) -> _Edges:
    """Any stored record a trigger names by ref and digest precedes the aggregation.
    Other trigger files are not evidence and are never reread."""
    for report in run.reports:
        trigger = report.record.get("trigger")
        if isinstance(trigger, dict) and (ref := _ref(trigger)):
            if found := run.by_binding.get((ref, str(trigger.get("digest")))):
                yield found, report.ref


def _gate_bindings(run: _Run) -> _Edges:
    """A gate follows its aggregation, citations, completion decisions, accepted and
    carried results, and the revision that first had each task an issue names."""
    introduced: dict[str, str] = {}
    for work in run.history.revisions:
        for task in work.record["tasks"]:
            introduced.setdefault(task["task_id"], work.ref)
    for gate in run.gates:
        record = gate.record
        named = [record.get("report_ref")]
        named += [
            run.decision_refs[i] for i in _completion_decisions(gate, run.history)
        ]
        for entry in _dicts(record.get("tasks")):
            carried = entry.get("carry_forward")
            carried = carried if isinstance(carried, dict) else {}
            named += [ref for _, ref in _cited(entry)]
            named += [entry.get("accepted_result_ref")]
            named += [carried.get("source_result_ref")]
            named += [carried.get("target_workorder_ref")]
        for issue in _dicts(record.get("issues")):
            ids = issue.get("affected_task_ids")
            named += [
                introduced.get(task_id)
                for task_id in (ids if isinstance(ids, list) else [])
                if isinstance(task_id, str)
            ]
        yield from ((ref, gate.ref) for ref in named if isinstance(ref, str))


# --- A record precedes what did not exist yet -----------------------------------


def _review_count(run: _Run) -> _Edges:
    """A claim or gate with ``review_seq`` N follows review N and precedes N+1."""
    reviews = run.history.reviews
    for stored in (*(a.claim for a in run.attempts), *run.gates):
        count = stored.record.get("review_seq", 0)
        if type(count) is not int or not 0 <= count <= len(reviews):
            continue
        if count:
            yield reviews[count - 1].ref, stored.ref
        if count < len(reviews):
            yield stored.ref, reviews[count].ref


def _head_succession(run: _Run) -> _Edges:
    """Claims and aggregations require the head, so they precede the next revision."""
    for stored in (*(a.claim for a in run.attempts), *run.reports):
        ref = stored.record.get("workorder_ref")
        if isinstance(ref, str) and ref in run.next_revision:
            yield stored.ref, run.next_revision[ref]


def _next_gate(run: _Run) -> _Edges:
    """A claim binds the latest gate, so it precedes the gate after that one."""
    for attempt in run.attempts:
        bound = _claim_gate_slot(attempt.claim.record) or 0
        for gate in run.gates:
            if slot_number(gate) > bound:
                yield attempt.claim.ref, gate.ref
                break


def _accepted_tips(run: _Run) -> _Edges:
    """A gate accepts only the newest attempt, so it precedes the task's next one."""
    following = {
        before.result.ref: after.claim.ref
        for records in run.tasks.values()
        for before, after in pairwise(records.attempts)
        if before.result is not None
    }
    for gate in run.gates:
        for entry in _dicts(gate.record.get("tasks")):
            ref = entry.get("accepted_result_ref")
            if isinstance(ref, str) and ref in following:
                yield gate.ref, following[ref]


def _completion_set(run: _Run) -> _Edges:
    """A completion names every decision, so it precedes those it does not name."""
    for gate in run.gates:
        if gate.record.get("completion") is not None:
            named = set(_completion_decisions(gate, run.history))
            for decision_id, ref in run.decision_refs.items():
                if decision_id not in named:
                    yield gate.ref, ref


def _frozen_dependencies(run: _Run) -> _Edges:
    """A remediation is refused once a dependent is claimed, so it precedes them."""
    dependents: dict[str, list[str]] = {}
    for attempt in run.attempts:
        for task_id in claimed_task(run.history.revisions, attempt.claim)["depends_on"]:
            dependents.setdefault(task_id, []).append(attempt.claim.ref)
    for task_id, records in run.tasks.items():
        for attempt in records.attempts:
            if "review_remediation" in attempt.claim.record:
                for ref in dependents.get(task_id, []):
                    yield attempt.claim.ref, ref


def _consumed_authority(run: _Run) -> _Edges:
    """A claim or gate consumes only current decisions, so it precedes their
    superseders: a claim its approval, releases, remediation direction and reviewed
    ancestors' dispositions under its gate; a gate the dispositions it cites."""
    superseders: dict[str, list[str]] = {}
    for ref, record in run.history.decisions.items():
        for target in record.decision.get("supersedes", []):
            superseders.setdefault(target["decision_id"], []).append(ref)
    consumed = [
        (
            gate.ref,
            set().union(*map(run.dispositions, _dicts(gate.record.get("tasks")))),
        )
        for gate in run.gates
    ]
    consumed += [(a.claim.ref, consumed_at_claim(run, a.claim)) for a in run.attempts]
    for ref, decision_ids in consumed:
        for decision_id in decision_ids:
            yield from ((ref, later) for later in superseders.get(decision_id, []))


def consumed_at_claim(run: _Run, claim: Stored) -> set[str]:
    """Ids of the decisions a claim needed current."""
    record = claim.record
    works = {work.ref: work for work in run.history.revisions}
    work = works.get(str(record.get("workorder_ref")))
    if work is None:
        return set()
    fix = record.get("review_remediation") or {}
    bound = [*_dicts(record.get("effect_releases")), fix.get("decision")]
    consumed = run.decision_ids([ref for item in bound if (ref := _ref(item))])
    consumed.add(work.record["decision_id"])
    tasks = {task["task_id"]: task for task in work.record["tasks"]}
    if record.get("task_id") not in tasks:
        return consumed
    ancestors = task_lineage(tasks, record["task_id"]) - {record["task_id"]}
    for gate in run.gates:
        if gate.ref == record.get("gate_ref"):
            for entry in _dicts(gate.record.get("tasks")):
                if str(entry.get("task_id")) in ancestors:
                    consumed |= run.dispositions(entry)
    return consumed


_EDGE_RULES = (
    _slot_order,
    _attempt_order,
    _decision_targets,
    _decision_reports,
    _applicability_decisions,
    _workorder_bindings,
    _claim_bindings,
    _review_results,
    _report_bindings,
    _report_triggers,
    _gate_bindings,
    _review_count,
    _head_succession,
    _next_gate,
    _accepted_tips,
    _completion_set,
    _frozen_dependencies,
    _consumed_authority,
)


class Precedence:
    """The closure of every edge rule over one snapshot."""

    def __init__(
        self, history: History, reports: list[Stored], gates: list[Stored]
    ) -> None:
        self._run = _Run(history, reports, gates)
        self._earlier: dict[str, list[str]] = {ref: [] for ref in self._run.nodes}
        self._later: dict[str, list[str]] = {ref: [] for ref in self._run.nodes}
        for rule in _EDGE_RULES:
            for earlier, later in rule(self._run):
                if earlier in self._run.nodes and later in self._run.nodes:
                    self._earlier[later].append(earlier)
                    self._later[earlier].append(later)

    def consumed(self, claim: Stored) -> set[str]:
        return consumed_at_claim(self._run, claim)

    def superseded(self, ref: str) -> set[str]:
        """Ids superseded by the decisions published before record ``ref``."""
        return {
            target["decision_id"]
            for earlier in _lineage([ref], self._earlier)
            if (record := self._run.history.decisions.get(earlier)) is not None
            for target in record.decision.get("supersedes", [])
        }

    def unreleasable(self, ref: str, superseded: set[str]) -> set[str]:
        """Ids that could release nothing at ``ref``: ``superseded`` before it, or
        published after it."""
        return superseded | self._run.decision_ids(_lineage([ref], self._later))

    def impossible(self) -> set[str]:
        """Records some chain of edges places before themselves."""
        waiting = {ref: len(earlier) for ref, earlier in self._earlier.items()}
        ready = [ref for ref, count in waiting.items() if not count]
        while ready:
            for later in self._later[ready.pop()]:
                waiting[later] -= 1
                if not waiting[later]:
                    ready.append(later)
        # What is left is on a cycle or after one.
        return {
            ref
            for ref, count in waiting.items()
            if count and ref in _lineage([ref], self._later)
        }
