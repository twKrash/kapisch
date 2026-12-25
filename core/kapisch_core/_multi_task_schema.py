"""Structural schema of expanded-Run records: WorkOrder, task and DAG rules."""

from __future__ import annotations

from typing import Any

from . import storage
from ._protocol_formats import is_sha256_digest
from ._task_artifacts import ContractError, _required_id, _required_text
from ._task_governing_inputs import _validated_governing_inputs
from .review_report import REVIEW_LENSES

SCOPE_RESULTS = ("in_scope", "out_of_scope", "ambiguous")
REPOSITORY_MODES = ("read", "write")
# Required on every expanded-Run claim; the kernel adds it, a WorkOrder never names it.
_LOCAL_EXECUTION_ONLY = "local_execution_only"

INVALID_WORKORDER_FIELDS = "invalid WorkOrder fields"
WORKORDER_RUN_MISMATCH = "WorkOrder run mismatch"
WORKORDER_SLOT_MISMATCH = "WorkOrder revision does not match its slot"
INVALID_TASKS = "invalid WorkOrder tasks"
INVALID_TASK_FIELDS = "invalid task fields"
DUPLICATE_TASK = "duplicate task identity"
DUPLICATE_DEPENDENCY = "duplicate task dependency"
SELF_DEPENDENCY = "task depends on itself"
UNDECLARED_DEPENDENCY = "undeclared task dependency"
DEPENDENCY_CYCLE = "task dependency cycle"
INVALID_ACCESS = "invalid task repository access"
INVALID_TARGETS = "invalid task write targets"
READ_WITH_TARGETS = "read task cannot have write targets"
WRITE_WITHOUT_TARGETS = "write task requires write targets"
UNSAFE_TARGET = "invalid task write target"
KAPISCH_TARGET = "write target is under .kapisch"
INVALID_EVIDENCE_INPUT = "invalid task evidence input"
INVALID_SCOPE_RESULT = "invalid task scope result"
OUTSIDE_TARGETS = "output is outside the write targets"
INVALID_REVIEW_REQUIREMENT = "invalid task review requirement"

_WORKORDER_FIELDS = frozenset(
    {
        "run_id",
        "workorder_id",
        "revision_seq",
        "decision_id",
        "decision_ref",
        "decision_digest",
        "applicability_ref",
        "applicability_digest",
        "subject",
        "scope",
        "governing_inputs",
        "tasks",
    }
)
_TASK_FIELDS = frozenset(
    {
        "task_id",
        "scope",
        "acceptance_criteria",
        "required_capabilities",
        "depends_on",
        "repository_access",
        "write_targets",
        "scope_result",
        "scope_reason",
    }
)
_TASK_OPTIONAL = frozenset({"evidence_inputs", "review"})
_REVIEW_FIELDS = frozenset({"lenses", "exceptions"})
_REVIEW_EXCEPTIONS = ("none", "blocking_p2")
_EVIDENCE_REQUIRED = frozenset({"input_id", "source_ref", "source_version"})


def _string_list(task: dict[str, Any], key: str) -> list[str]:
    value = task.get(key)
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item.strip() for item in value)
    ):
        raise ContractError(f"invalid task {key.replace('_', ' ')}")
    return value


def _validate_targets(task: dict[str, Any]) -> None:
    access = task.get("repository_access")
    if (
        not isinstance(access, dict)
        or set(access) != {"mode"}
        or access["mode"] not in REPOSITORY_MODES
    ):
        raise ContractError(INVALID_ACCESS)
    targets = task.get("write_targets")
    if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
        raise ContractError(INVALID_TARGETS)
    if access["mode"] == "read" and targets:
        raise ContractError(READ_WITH_TARGETS)
    if access["mode"] == "write" and not targets:
        raise ContractError(WRITE_WITHOUT_TARGETS)
    for target in targets:
        path = target[:-1] if target.endswith("/") else target
        if not storage._safe_relative(path):
            raise ContractError(UNSAFE_TARGET)
        if path.split("/")[0] == ".kapisch":
            raise ContractError(KAPISCH_TARGET)


def _validate_evidence_inputs(task: dict[str, Any]) -> None:
    for item in task.get("evidence_inputs", []):
        if (
            not isinstance(item, dict)
            or not _EVIDENCE_REQUIRED <= set(item) <= _EVIDENCE_REQUIRED | {"sha256"}
            or not all(
                isinstance(item[key], str) and item[key] for key in _EVIDENCE_REQUIRED
            )
            or ("sha256" in item and not is_sha256_digest(item["sha256"]))
        ):
            raise ContractError(INVALID_EVIDENCE_INPUT)


def _validate_review_requirement(review: Any) -> None:
    lenses = review.get("lenses") if isinstance(review, dict) else None
    if (
        not isinstance(review, dict)
        or set(review) != _REVIEW_FIELDS
        or not isinstance(lenses, list)
        or not lenses
        or not all(isinstance(x, str) and x in REVIEW_LENSES for x in lenses)
        or len(set(lenses)) != len(lenses)
        or review["exceptions"] not in _REVIEW_EXCEPTIONS
    ):
        raise ContractError(INVALID_REVIEW_REQUIREMENT)


def _validate_task(task: Any) -> None:
    if not isinstance(task, dict) or not (
        _TASK_FIELDS <= set(task) <= _TASK_FIELDS | _TASK_OPTIONAL
    ):
        raise ContractError(INVALID_TASK_FIELDS)
    if "review" in task:
        _validate_review_requirement(task["review"])
    _required_id(task, "task_id", "task identity")
    _required_text(task, "scope", "task scope")
    _string_list(task, "acceptance_criteria")
    _string_list(task, "required_capabilities")
    depends_on = task["depends_on"]
    if not isinstance(depends_on, list) or not all(
        isinstance(item, str) for item in depends_on
    ):
        raise ContractError("invalid task dependencies")
    _validate_targets(task)
    if "evidence_inputs" in task and not isinstance(task["evidence_inputs"], list):
        raise ContractError(INVALID_EVIDENCE_INPUT)
    _validate_evidence_inputs(task)
    if task["scope_result"] not in SCOPE_RESULTS:
        raise ContractError(INVALID_SCOPE_RESULT)
    _required_text(task, "scope_reason", "task scope reason")


def _validate_dag(tasks: list[dict[str, Any]]) -> None:
    declared = {task["task_id"] for task in tasks}
    for task in tasks:
        depends_on = task["depends_on"]
        if len(set(depends_on)) != len(depends_on):
            raise ContractError(DUPLICATE_DEPENDENCY)
        if task["task_id"] in depends_on:
            raise ContractError(SELF_DEPENDENCY)
        if not set(depends_on) <= declared:
            raise ContractError(UNDECLARED_DEPENDENCY)
    waiting = {task["task_id"]: len(task["depends_on"]) for task in tasks}
    dependents: dict[str, list[str]] = {task_id: [] for task_id in declared}
    for task in tasks:
        for dependency in task["depends_on"]:
            dependents[dependency].append(task["task_id"])
    ready = [task_id for task_id, count in waiting.items() if count == 0]
    visited = 0
    while ready:
        task_id = ready.pop()
        visited += 1
        for dependent in dependents[task_id]:
            waiting[dependent] -= 1
            if waiting[dependent] == 0:
                ready.append(dependent)
    if visited != len(declared):
        raise ContractError(DEPENDENCY_CYCLE)


def _check_unique_ids(tasks: list[dict[str, Any]]) -> None:
    seen: dict[str, str] = {}
    for task in tasks:
        if (
            seen.setdefault(task["task_id"].casefold(), task["task_id"])
            != task["task_id"]
        ):
            raise ContractError(DUPLICATE_TASK)
    if len(seen) != len(tasks):
        raise ContractError(DUPLICATE_TASK)


def validate_workorder_shape(work: Any, run_id: str, number: int) -> None:
    """Structural validation of one revision stored in slot ``number``."""
    if not isinstance(work, dict) or set(work) != _WORKORDER_FIELDS:
        raise ContractError(INVALID_WORKORDER_FIELDS)
    if work["run_id"] != run_id:
        raise ContractError(WORKORDER_RUN_MISMATCH)
    revision = work["revision_seq"]
    if type(revision) is not int or revision != number:
        raise ContractError(WORKORDER_SLOT_MISMATCH)
    for key in ("workorder_id", "decision_id"):
        _required_id(work, key, key.replace("_", " "))
    for key in (
        "decision_ref",
        "decision_digest",
        "applicability_ref",
        "applicability_digest",
        "subject",
        "scope",
    ):
        _required_text(work, key, key.replace("_", " "))
    _validated_governing_inputs(work["governing_inputs"])
    tasks = work["tasks"]
    if not isinstance(tasks, list) or not tasks:
        raise ContractError(INVALID_TASKS)
    for task in tasks:
        _validate_task(task)
    _check_unique_ids(tasks)
    _validate_dag(tasks)


def authority_binding(work: dict[str, Any]) -> tuple[Any, ...]:
    """The validated WorkOrder inputs that govern reuse, independent of task edits."""
    return (
        work["decision_ref"],
        work["decision_digest"],
        work["applicability_ref"],
        work["applicability_digest"],
        frozenset(_validated_governing_inputs(work["governing_inputs"])),
    )


def task_entries(work: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {task["task_id"]: task for task in work["tasks"]}


def within_write_targets(path: str, targets: list[str]) -> bool:
    """The one target-membership rule shared by output collection and replay."""
    return any(
        path == target or (target.endswith("/") and path.startswith(target))
        for target in targets
    )


def task_lineage(tasks: dict[str, dict[str, Any]], task_id: str) -> set[str]:
    """``task_id`` and its transitive dependencies in a WorkOrder DAG."""
    seen: set[str] = set()
    pending = [task_id]
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending.extend(tasks.get(current, {}).get("depends_on", []))
    return seen


def issue_lineage(
    issue: dict[str, Any], tasks: dict[str, dict[str, Any]], task_id: str
) -> tuple[bool, list[str]]:
    """Whether a gate issue is run-wide, else the sorted lineage tasks it names."""
    if issue.get("run_wide") is True:
        return True, []
    hits = task_lineage(tasks, task_id) & set(issue.get("affected_task_ids", []))
    return False, sorted(hits)


def valid_gate_issue(issue: Any, known: set[str]) -> bool:
    """The one gate issue shape shared by publication and persisted reads."""
    if not isinstance(issue, dict):
        return False
    description = issue.get("description")
    if not isinstance(description, str) or not description.strip():
        return False
    scope = set(issue) - {"description"}
    if scope == {"run_wide"}:
        return issue["run_wide"] is True
    if scope != {"affected_task_ids"}:
        return False
    ids = issue["affected_task_ids"]
    return (
        isinstance(ids, list)
        and bool(ids)
        and all(isinstance(item, str) and item in known for item in ids)
    )
