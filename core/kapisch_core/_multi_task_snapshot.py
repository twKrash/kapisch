"""One validated read of every persisted record that derived Run state depends on."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from pathlib import PurePosixPath
from typing import Any

from ._multi_task_attempt_view import (
    REPORT_FIELDS,
    check_entry_shape,
    check_report_entry,
    reported_count,
    valid_text_list,
    valid_trigger_shape,
)
from ._multi_task_attempts import INVALID_CLAIM, claimed_workorder
from ._multi_task_carry_forward import check_claim_edges, check_entry
from ._multi_task_records import History, load_history
from ._multi_task_schema import task_entries, valid_gate_issue
from ._multi_task_store import (
    RunPaths,
    Stored,
    TaskRecords,
    is_closed,
    load_gates,
    load_numbered,
    slot_number,
)
from ._protocol_formats import is_sha256_digest
from ._task_artifacts import ContractError, _required_id

INVALID_GATE = "invalid gate record"
INVALID_REPORT = "invalid aggregation report record"

_GATE_REQUIRED = frozenset({"report_ref", "report_digest", "tasks", "issues"})
_TASK_REQUIRED = frozenset({"task_id", "eligibility", "reason"})
_TASK_ACCEPTED = frozenset({"accepted_result_ref", "accepted_result_digest"})
_TASK_OPTIONAL = frozenset({"carry_forward"})
_ELIGIBILITIES = frozenset({"eligible", "ineligible", "pending"})
_COMPLETION_FIELDS = frozenset({"complete", "reason", "decision_set"})


def _valid_decision_set(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    ids = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {
            "decision_id",
            "decision_digest",
        }:
            return False
        try:
            _required_id(item, "decision_id", "decision identity")
        except ContractError:
            return False
        if not is_sha256_digest(item["decision_digest"]):
            return False
        ids.append(item["decision_id"])
    return all(left < right for left, right in zip(ids, ids[1:]))


def valid_completion_shape(completion: Any) -> bool:
    return (
        isinstance(completion, dict)
        and set(completion) == _COMPLETION_FIELDS
        and completion["complete"] is True
        and isinstance(completion["reason"], str)
        and bool(completion["reason"].strip())
        and _valid_decision_set(completion["decision_set"])
    )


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
    bindings: list[tuple[str, int, int]] = []
    for task_id, records in history.tasks.items():
        previous = None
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
                _check_gate_record(gate, report, history)
                report_work = _report_target(report.record, history)[1]
                if slot_number(report_work) > slot_number(claim_work):
                    raise ContractError(f"{INVALID_CLAIM}: {task_id}")
            if _established_supersedes_claim(history, claim_work, gate, gates):
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")
            try:
                check_claim_edges(history, attempt.claim, previous, gate, report)
            except ContractError as exc:
                raise ContractError(f"{INVALID_CLAIM}: {task_id}") from exc
            gate_slot = 0 if gate is None else slot_number(gate)
            bindings.append((task_id, slot_number(claim_work), gate_slot))
            previous = attempt
    _check_cross_task_gate_order(bindings)


def _check_cross_task_gate_order(bindings: list[tuple[str, int, int]]) -> None:
    """A claim at a later WorkOrder cannot bind an older gate than an earlier one did.

    The earlier claim proves its gate existed while its WorkOrder was still the head,
    so before the later WorkOrder. Claims at one WorkOrder have no persisted order.
    """
    floor = 0
    for _, group in groupby(sorted(bindings, key=itemgetter(1)), key=itemgetter(1)):
        claims = list(group)
        for task_id, _, gate_slot in claims:
            if gate_slot < floor:
                raise ContractError(f"{INVALID_CLAIM}: {task_id}")
        floor = max(floor, *(gate_slot for _, _, gate_slot in claims))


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


def _supersession_edges(history: History) -> dict[str, list[str]]:
    """Decision id to the ids it supersedes; ``load_history`` validated the graph."""
    return {
        record.decision["decision_id"]: [
            entry["decision_id"] for entry in record.decision.get("supersedes", [])
        ]
        for record in history.decisions.values()
    }


def _lineage(decision_ids: Iterable[str], edges: dict[str, list[str]]) -> set[str]:
    """Every decision the given ones supersede, directly or transitively."""
    found: set[str] = set()
    pending = list(decision_ids)
    while pending:
        for target in edges.get(pending.pop(), ()):
            if target not in found:
                found.add(target)
                pending.append(target)
    return found


def _completion_decisions(gate: Stored, history: History) -> list[str]:
    """Decision ids of an earlier gate's completion, refused if it is not valid."""
    completion = gate.record.get("completion")
    if completion is None:
        return []
    known = {(r.decision["decision_id"], r.digest) for r in history.decisions.values()}
    if not valid_completion_shape(completion) or any(
        (item["decision_id"], item["decision_digest"]) not in known
        for item in completion["decision_set"]
    ):
        raise ContractError(INVALID_GATE)
    return [item["decision_id"] for item in completion["decision_set"]]


def _established_supersedes_claim(
    history: History,
    claim_work: Stored,
    gate: Stored | None,
    gates: list[Stored],
) -> bool:
    """Whether a decision established before the claim supersedes the claim's own."""
    established = {
        revision.record["decision_id"]
        for revision in history.revisions[: slot_number(claim_work)]
    }
    through = 0 if gate is None else slot_number(gate)
    for other in gates:
        if slot_number(other) <= through:
            established.update(_completion_decisions(other, history))
    superseded = _lineage(established, _supersession_edges(history))
    return claim_work.record["decision_id"] in superseded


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


def _eligible_is_admissible(
    entry: dict[str, Any], reported: dict[Any, Any], history: History
) -> bool:
    """An ``eligible`` entry cites the persisted result of a succeeded, clean task."""
    records = history.tasks.get(entry["task_id"])
    tip = records.tip if records else None
    result = tip.result if tip else None
    accepted = (entry.get("accepted_result_ref"), entry.get("accepted_result_digest"))
    return (
        result is not None
        and accepted == (result.ref, result.digest)
        and reported.get(entry["task_id"]) == "succeeded"
        and result.record["status"] == "succeeded"
        and not result.record["scope_violations"]
    )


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
    return accepted == (_TASK_ACCEPTED if entry["eligibility"] == "eligible" else set())


def _gate_structure(
    record: dict[str, Any], report: Stored, history: History
) -> list[Any]:
    tasks = record.get("tasks")
    if (
        not _GATE_REQUIRED <= set(record) <= _GATE_REQUIRED | {"completion"}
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


def _check_gate_record(gate: Stored, report: Stored, history: History) -> None:
    try:
        tasks = _gate_structure(gate.record, report, history)
        reported = {e["task_id"]: e["status"] for e in report.record["tasks"]}
        for entry in tasks:
            if entry["eligibility"] == "eligible" and not _eligible_is_admissible(
                entry, reported, history
            ):
                raise ContractError(INVALID_GATE)
            check_entry(entry, report, history)
        if "completion" in gate.record:
            _check_completion_history(gate.record["completion"], report, history)
    except ContractError as exc:
        raise ContractError(INVALID_GATE) from exc


def _check_completion_history(
    completion: dict[str, Any], report: Stored, history: History
) -> None:
    """Historical completions name real decisions, including dependencies and lineage."""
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
    if not required <= given:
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
    for gate in gates:
        report = _judged_report(gate, reports, history)
        if report is None:
            raise ContractError(INVALID_GATE)
        _check_gate_record(gate, report, history)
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
