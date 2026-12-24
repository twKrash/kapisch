"""One validated read of every persisted record that derived Run state depends on."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from pathlib import PurePosixPath
from typing import Any

from ._multi_task_attempt_view import (
    REPORT_FIELDS,
    check_entry_shape,
    check_report_entry,
    reported_attempt,
    reported_count,
    valid_text_list,
    valid_trigger_shape,
)
from ._multi_task_attempts import INVALID_CLAIM, claimed_task, claimed_workorder
from ._multi_task_carry_forward import check_claim_edges, check_entry
from ._multi_task_effects import release_decision_ids, releases
from ._multi_task_records import History, load_history
from ._multi_task_review_flow import ancestor_review_reasons
from ._multi_task_review_gate import check_entry_reviews, review_decision_ids
from ._multi_task_reviews import review_sequence
from ._multi_task_schema import task_entries, valid_gate_issue
from ._multi_task_store import (
    Attempt,
    RunPaths,
    Stored,
    TaskRecords,
    is_closed,
    load_gates,
    load_numbered,
    slot_number,
)
from ._multi_task_supersession import (
    INVALID_GATE,
    _decisions_at_gate,
    _superseded_at_claim,
    _superseded_at_gate,
    _supersession_edges,
    _usable_at_claim,
    valid_completion_shape,
)
from ._task_artifacts import ContractError
from ._task_decisions import _DecisionRecord

INVALID_REPORT = "invalid aggregation report record"

_GATE_REQUIRED = frozenset({"report_ref", "report_digest", "tasks", "issues"})
_TASK_REQUIRED = frozenset({"task_id", "eligibility", "reason"})
_TASK_ACCEPTED = frozenset({"accepted_result_ref", "accepted_result_digest"})
_TASK_OPTIONAL = frozenset({"carry_forward", "reviews"})
_ELIGIBILITIES = frozenset({"eligible", "ineligible", "pending"})


@dataclass(frozen=True)
class Snapshot:
    """Every persisted record the derived state depends on, read once."""

    run: RunPaths
    history: History
    reports: list[Stored]
    gates: list[Stored]
    closed: bool

    @property
    def head(self) -> Stored | None:
        return self.history.revisions[-1] if self.history.revisions else None

    @property
    def latest_gate(self) -> Stored | None:
        return self.gates[-1] if self.gates else None

    @property
    def latest_report(self) -> Stored | None:
        return self.reports[-1] if self.reports else None


def _valid_list(record: dict[str, Any], key: str) -> bool:
    items = record.get(key)
    return isinstance(items, list) and all(isinstance(item, dict) for item in items)


def _check_claim_gates(
    history: History, reports: list[Stored], gates: list[Stored]
) -> None:
    """Resolve each claim's own gate and replay any assessments it consumed."""
    by_binding = {(gate.ref, gate.digest): gate for gate in gates}
    bindings: list[tuple[str, int, int, int]] = []
    for task_id, records in history.tasks.items():
        previous = None
        released: set[str] = set()
        for attempt in records.attempts:
            record = attempt.claim.record
            bound = (record["gate_ref"], record["gate_digest"])
            gate = by_binding.get(bound)
            report = _judged_report(gate, reports, history) if gate else None
            if bound != (None, None) and (gate is None or report is None):
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")
            claim_work = claimed_workorder(history.revisions, attempt.claim)
            if gate is not None:
                assert report is not None
                _check_gate_record(gate, report, history, gates)
                report_work = _report_target(report.record, history)[1]
                if slot_number(report_work) > slot_number(claim_work):
                    raise ContractError(f"{INVALID_CLAIM}: {task_id}")
            released |= release_decision_ids(attempt.claim)
            superseded = _superseded_at_claim(
                history, claim_work, gate, gates, released
            )
            if not _usable_at_claim(history, attempt.claim, claim_work, superseded):
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")
            through = _claim_review_prefix(history, task_id, record, gate)
            if ancestor_review_reasons(
                history,
                claim_work,
                gate,
                task_id,
                through,
                superseded,
                replay=True,
            ):
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")
            try:
                check_claim_edges(history, attempt.claim, previous, gate, report)
            except ContractError as exc:
                raise ContractError(f"{INVALID_CLAIM}: {task_id}") from exc
            gate_slot = 0 if gate is None else slot_number(gate)
            bindings.append((task_id, slot_number(claim_work), gate_slot, through))
            previous = attempt
    _check_cross_task_gate_order(bindings)


def _claim_review_prefix(
    history: History, task_id: str, claim: dict[str, Any], gate: Stored | None
) -> int:
    """The claim's review prefix, which its bound gate's cannot exceed."""
    try:
        through = review_sequence(claim, len(history.reviews))
    except ContractError as exc:
        raise ContractError(f"{INVALID_CLAIM}: {task_id}") from exc
    if gate is not None and through < review_sequence(
        gate.record, len(history.reviews)
    ):
        raise ContractError(f"{INVALID_CLAIM}: {task_id}")
    return through


def _check_cross_task_gate_order(bindings: list[tuple[str, int, int, int]]) -> None:
    """A claim at a later WorkOrder cannot bind an older gate than an earlier one did.

    The earlier claim proves its gate existed while its WorkOrder was still the head,
    so before the later WorkOrder. Claims at one WorkOrder have no persisted order.
    """
    gate_floor = review_floor = 0
    for _, group in groupby(sorted(bindings, key=itemgetter(1)), key=itemgetter(1)):
        claims = list(group)
        for task_id, _, gate_slot, through in claims:
            if gate_slot < gate_floor or through < review_floor:
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")
        gate_floor = max(gate_floor, *(claim[2] for claim in claims))
        review_floor = max(review_floor, *(claim[3] for claim in claims))


def _report_header(report: Stored) -> dict[str, Any]:
    """Validate the static report fields without re-reading mutable files."""
    record = report.record
    if not isinstance(record, dict) or set(record) != REPORT_FIELDS:
        raise ContractError(INVALID_REPORT)
    if type(record.get("sequence")) is not int or record["sequence"] != slot_number(
        report
    ):
        raise ContractError(INVALID_REPORT)
    if not (
        valid_text_list(record.get("contradictions"))
        and valid_text_list(record.get("unresolved_questions"))
        and valid_trigger_shape(record.get("trigger"))
    ):
        raise ContractError(INVALID_REPORT)
    tasks = record.get("tasks")
    if not isinstance(tasks, list):
        raise ContractError(INVALID_REPORT)
    for entry in tasks:
        check_entry_shape(entry)
    return record


def _report_target(
    record: dict[str, Any], history: History
) -> tuple[int, Stored, list[Any]]:
    target = next(
        (
            (index, work)
            for index, work in enumerate(history.revisions)
            if (work.ref, work.digest)
            == (record.get("workorder_ref"), record.get("workorder_digest"))
        ),
        None,
    )
    if target is None:
        raise ContractError(INVALID_REPORT)
    index, work = target
    if record.get("run_id") != work.record["run_id"]:
        raise ContractError(INVALID_REPORT)
    trigger = record["trigger"]
    if "ref" in trigger and not trigger["ref"].startswith(
        f".kapisch/runs/{work.record['run_id']}/"
    ):
        raise ContractError(INVALID_REPORT)
    tasks = record["tasks"]
    expected_ids = {
        task["task_id"]
        for revision in history.revisions[: index + 1]
        for task in revision.record["tasks"]
    }
    ids = [entry["task_id"] for entry in tasks]
    if len(ids) != len(set(ids)) or set(ids) != expected_ids:
        raise ContractError(INVALID_REPORT)
    return index, work, tasks


def _claim_gate_slot(claim: dict[str, Any]) -> int | None:
    ref = claim["gate_ref"]
    return None if ref is None else int(PurePosixPath(ref).stem)


def _report_rules(report: Stored, history: History) -> None:
    """Validate a persisted report against the attempts and WorkOrder it describes."""
    record = _report_header(report)
    index, work, tasks = _report_target(record, history)
    in_head = set(task_entries(work.record))
    target_slot = index + 1
    report_slot = slot_number(report)
    for entry in tasks:
        task_id = entry["task_id"]
        records = history.tasks.get(task_id, TaskRecords())
        check_report_entry(entry, records, task_id in in_head)
        count = reported_count(entry)
        for attempt in records.attempts[:count]:
            claim_work = claimed_workorder(history.revisions, attempt.claim)
            if slot_number(claim_work) > target_slot:
                raise ContractError(INVALID_REPORT)
            gate_slot = _claim_gate_slot(attempt.claim.record)
            if gate_slot is not None and gate_slot >= report_slot:
                raise ContractError(INVALID_REPORT)


def _validate_report(report: Stored, history: History) -> None:
    try:
        _report_rules(report, history)
    except ContractError as exc:
        raise ContractError(INVALID_REPORT) from exc


def require_report_attempts(report: Stored, history: History) -> None:
    _validate_report(report, history)


def _judged_report(
    gate: Stored, reports: list[Stored], history: History
) -> Stored | None:
    """The report in the gate's own slot that the gate names by ref and digest."""
    record = gate.record
    report = next((r for r in reports if r.ref == record.get("report_ref")), None)
    if (
        report is None
        or report.digest != record.get("report_digest")
        or slot_number(report) != slot_number(gate)
    ):
        return None
    try:
        _validate_report(report, history)
    except ContractError:
        return None
    return report


def _accepted_attempt(
    entry: dict[str, Any],
    reported: dict[str, Any],
    history: History,
    at_gate: tuple[dict[str, _DecisionRecord], set[str]],
) -> Attempt | None:
    """The judged attempt an ``eligible`` entry may accept: the one its report
    describes, succeeded and clean, with its uncertain effects released."""
    records = history.tasks.get(entry["task_id"], TaskRecords())
    attempt = reported_attempt(reported, records)
    result = attempt.result if attempt else None
    accepted = (entry.get("accepted_result_ref"), entry.get("accepted_result_digest"))
    if (
        attempt is None
        or result is None
        or accepted != (result.ref, result.digest)
        or reported["status"] != "succeeded"
        or result.record["status"] != "succeeded"
        or result.record["scope_violations"]
        or None in releases(attempt, *at_gate)
    ):
        return None
    return attempt


def valid_gate_task_shape(entry: Any, known: set[str]) -> bool:
    if (
        not isinstance(entry, dict)
        or not _TASK_REQUIRED
        <= set(entry)
        <= _TASK_REQUIRED | _TASK_ACCEPTED | _TASK_OPTIONAL
        or type(entry["task_id"]) is not str
        or entry["task_id"] not in known
        or type(entry["eligibility"]) is not str
        or entry["eligibility"] not in _ELIGIBILITIES
        or type(entry["reason"]) is not str
        or not entry["reason"].strip()
    ):
        return False
    accepted = set(entry) & _TASK_ACCEPTED
    eligible = entry["eligibility"] == "eligible"
    return accepted == (_TASK_ACCEPTED if eligible else set()) and (
        eligible or "reviews" not in entry
    )


def _gate_structure(
    record: dict[str, Any], report: Stored, history: History
) -> list[Any]:
    tasks = record.get("tasks")
    if (
        not _GATE_REQUIRED
        <= set(record)
        <= _GATE_REQUIRED | {"completion", "review_seq"}
        or not isinstance(tasks, list)
        or not _valid_list(record, "issues")
    ):
        raise ContractError(INVALID_GATE)
    report_ids = [entry["task_id"] for entry in report.record["tasks"]]
    known = set(report_ids)
    ever = {
        task["task_id"]
        for revision in history.revisions
        for task in revision.record["tasks"]
    }
    if not all(valid_gate_issue(issue, ever) for issue in record["issues"]):
        raise ContractError(INVALID_GATE)
    if "completion" in record and not valid_completion_shape(record["completion"]):
        raise ContractError(INVALID_GATE)
    ids = []
    for entry in tasks:
        if not valid_gate_task_shape(entry, known):
            raise ContractError(INVALID_GATE)
        ids.append(entry["task_id"])
    if len(ids) != len(set(ids)) or set(ids) != known:
        raise ContractError(INVALID_GATE)
    return tasks


def _check_gate_entry(
    entry: dict[str, Any],
    reported: dict[str, Any],
    history: History,
    at_gate: tuple[dict[str, _DecisionRecord], set[str]],
    through: int,
    superseded: set[str],
) -> None:
    if entry["eligibility"] != "eligible":
        return
    attempt = _accepted_attempt(entry, reported, history, at_gate)
    if attempt is None:
        raise ContractError(INVALID_GATE)
    requirement = claimed_task(history.revisions, attempt.claim).get("review")
    check_entry_reviews(entry, attempt, requirement, history, through, superseded)


def _check_gate_record(
    gate: Stored, report: Stored, history: History, gates: list[Stored]
) -> None:
    try:
        tasks = _gate_structure(gate.record, report, history)
        reported = {e["task_id"]: e for e in report.record["tasks"]}
        at_gate = _decisions_at_gate(gate.record, history)
        through = review_sequence(gate.record, len(history.reviews))
        accounted = _accounted_releases(report, history)
        report_work = _report_target(report.record, history)[1]
        superseded = _superseded_at_gate(history, report_work, gate, gates, accounted)
        # The claims a gate judges precede it.
        if any(
            attempt.claim.record.get("review_seq", 0) > through
            for entry in report.record["tasks"]
            for attempt in history.tasks.get(entry["task_id"], TaskRecords()).attempts[
                : reported_count(entry)
            ]
        ):
            raise ContractError(INVALID_GATE)
        for entry in tasks:
            _check_gate_entry(
                entry,
                reported[entry["task_id"]],
                history,
                at_gate,
                through,
                superseded,
            )
            check_entry(entry, report, history)
        if "completion" in gate.record:
            _check_completion_history(gate.record, report, history)
    except ContractError as exc:
        raise ContractError(INVALID_GATE) from exc


def _accounted_releases(report: Stored, history: History) -> set[str]:
    """Every effect authorization a claim the report accounts for consumed."""
    return {
        decision_id
        for entry in report.record["tasks"]
        for attempt in history.tasks.get(entry["task_id"], TaskRecords()).attempts[
            : reported_count(entry)
        ]
        for decision_id in release_decision_ids(attempt.claim)
    }


def _check_completion_history(
    gate: dict[str, Any], report: Stored, history: History
) -> None:
    """Historical completions name real decisions, including dependencies and lineage,
    the approvals through the report's WorkOrder and every authorization a claim the
    report accounts for consumed, and the gate's review dispositions."""
    completion = gate["completion"]
    edges = _supersession_edges(history)
    digests = {r.decision["decision_id"]: r.digest for r in history.decisions.values()}
    given = {
        (i["decision_id"], i["decision_digest"]) for i in completion["decision_set"]
    }
    for decision_id, digest in given:
        if digests.get(decision_id) != digest:
            raise ContractError(INVALID_GATE)
        # Each named decision's direct targets in the set make the closure transitive.
        if any((target, digests[target]) not in given for target in edges[decision_id]):
            raise ContractError(INVALID_GATE)
    target_index = _report_target(report.record, history)[0]
    required = {
        (revision.record["decision_id"], revision.record["decision_digest"])
        for revision in history.revisions[: target_index + 1]
    }
    consumed = _accounted_releases(report, history)
    for entry in gate["tasks"]:
        consumed |= review_decision_ids(entry, history)
    if not required <= given or not consumed <= {named for named, _ in given}:
        raise ContractError(INVALID_GATE)


def load_snapshot(run: RunPaths) -> Snapshot:
    """Read and shape-check the records status depends on; fail closed."""
    history = load_history(run)
    reports = load_numbered(run, "aggregations")
    gates = load_gates(run)
    _check_claim_gates(history, reports, gates)
    if reports:
        _validate_report(reports[-1], history)
    established: set[tuple[str, str]] = set()
    watermark = 0
    for gate in gates:
        report = _judged_report(gate, reports, history)
        if report is None:
            raise ContractError(INVALID_GATE)
        _check_gate_record(gate, report, history, gates)
        previous, watermark = (
            watermark,
            review_sequence(gate.record, len(history.reviews)),
        )
        if watermark < previous:
            raise ContractError(INVALID_GATE)
        completion = gate.record.get("completion")
        if isinstance(completion, dict):
            given = {
                (item["decision_id"], item["decision_digest"])
                for item in completion["decision_set"]
            }
            if not established <= given:
                raise ContractError(INVALID_GATE)
            established |= given
    targets = []
    for report in reports:
        _validate_report(report, history)
        targets.append(_report_target(report.record, history)[0])
    if targets != sorted(targets):
        raise ContractError(INVALID_REPORT)
    return Snapshot(run, history, reports, gates, is_closed(run))


def head_tasks(snap: Snapshot) -> dict[str, dict[str, Any]]:
    return task_entries(snap.head.record) if snap.head else {}


def ever_task_ids(snap: Snapshot) -> list[str]:
    """Every task ID that appeared in any revision, sorted."""
    return sorted(
        {
            task["task_id"]
            for revision in snap.history.revisions
            for task in revision.record["tasks"]
        }
    )
