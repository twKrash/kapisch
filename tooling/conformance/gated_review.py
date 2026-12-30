"""Restartable gated review (WS-10 slice 1): each phase is one process.

A phase gets only the checkout, the Run ref and the adapter configuration, and
rebuilds everything else from public entry points and the records they bind.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Protocol

from kapisch_core import multi_task
from kapisch_core.repository import RepositoryCaptureError
from kapisch_core.review_report import validate_review_report
from kapisch_core.review_snapshot import snapshot
from kapisch_core.task_contract import ContractError, validate_outcome

from tooling.conformance.gated_review_adapters import (
    BEHAVIOURS,
    PROVENANCE,
    DeterministicAdapter,
    FakeAdapter,
    Handle,
)

LENS = "testing_verification"
GOVERNING_INPUT = "docs/spec.md"
LOST_RESPONSE_EXIT = 3


class Refused(Exception):
    """The phase stopped; the message is the reason a human is told."""


class Adapter(Protocol):
    workspace_id: str

    def capabilities(self) -> dict[str, dict[str, str]]: ...

    def start(self, invocation: dict[str, Any]) -> Handle: ...

    def collect(self, handle: Handle) -> bytes: ...


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("duplicate object key")
    return found


def accept_return(
    raw: bytes, target: dict[str, Any], provenance: dict[str, Any] | None
) -> dict[str, Any]:
    """The reviewer's report, unchanged, only if it answers this invocation."""
    try:
        report = json.loads(raw, object_pairs_hook=_unique_object)
        if isinstance(report, dict) and report.keys() == {"blocker"}:
            raise Refused(f"review blocked: {report['blocker']}")
        validate_review_report(report)
    except (ValueError, RecursionError) as exc:
        raise Refused(f"malformed review return: {exc}") from exc
    if report["target"] != target:
        raise Refused("review return names another target")
    if report["provenance"] != provenance:
        raise Refused("review return provenance contradicts the invocation")
    return report


class Run:
    def __init__(self, root: Path, run_ref: str) -> None:
        self.root, self.run_ref = root, run_ref

    def api(self, name: str, *args: Any, **kwargs: Any) -> Any:
        call = getattr(multi_task, name)
        return call(self.root, self.run_ref, *args, source_root=self.root, **kwargs)

    def status(self) -> dict[str, Any]:
        return self.api("multi_task_status")

    def read(self, ref: str, digest: str) -> dict[str, Any]:
        raw = (self.root / ref).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise Refused(f"record does not match its binding: {ref}")
        return json.loads(raw)


def _binding(stored: Any) -> dict[str, str]:
    return {"ref": stored.ref, "digest": stored.digest}


def approve(root: Path) -> dict[str, str]:
    """A two-task graph: ``b`` depends on ``a``, and ``a`` requires one review."""
    run = Run(root, multi_task.create_multi_task_run(root, source_root=root))
    digest = hashlib.sha256((root / GOVERNING_INPUT).read_bytes()).hexdigest()
    inputs = [{"ref": GOVERNING_INPUT, "digest": digest}]
    run_id = run.run_ref.split("/")[2]
    approval = {
        "decision_id": "d1",
        "run_id": run_id,
        "question_id": "q-d1",
        "question": "Authorize this work",
        "answer": "Approved",
        "subject": "gated review scenario",
        "scope": "docs/",
        "decision_type": "approval",
        "source_kind": "direct_operator",
        "governing_inputs": inputs,
    }
    decision = run.api("publish_multi_task_decision", approval)
    shared = {
        "decision_id": "d1",
        "decision_ref": decision.ref,
        "decision_digest": decision.digest,
        "subject": approval["subject"],
        "scope": approval["scope"],
        "governing_inputs": inputs,
    }
    applicability = run.api(
        "publish_multi_task_applicability",
        {
            **shared,
            "answer_digest": hashlib.sha256(b"Approved").hexdigest(),
            "result": "applicable",
            "reason": "The human authorized this scope.",
        },
    )
    tasks = [
        {
            "task_id": task_id,
            "scope": f"scope of {task_id}",
            "acceptance_criteria": [f"{task_id} is done"],
            "required_capabilities": ["read"],
            "depends_on": depends_on,
            "repository_access": {"mode": "read"},
            "write_targets": [],
            "scope_result": "in_scope",
            "scope_reason": "inside the approved scope",
            **extra,
        }
        for task_id, depends_on, extra in (
            ("a", [], {"review": {"lenses": [LENS], "exceptions": "none"}}),
            ("b", ["a"], {}),
        )
    ]
    run.api(
        "publish_workorder_revision",
        {
            **shared,
            "run_id": run_id,
            "workorder_id": "w1",
            "revision_seq": 1,
            "applicability_ref": applicability.ref,
            "applicability_digest": applicability.digest,
            "tasks": tasks,
        },
    )
    return {"run_ref": run.run_ref}


def claim_task(run: Run, adapter: Adapter, task_id: str) -> dict[str, str]:
    claim = run.api(
        "claim_task",
        task_id,
        workspace_id=adapter.workspace_id,
        capabilities=adapter.capabilities(),
    )
    return _binding(claim)


def finish_task(run: Run, adapter: Adapter, task_id: str) -> dict[str, Any]:
    """Run and record the open claim, found through status."""
    # The kernel checks these only when recording; the worker must not run first.
    status = run.status()
    attempts = status["tasks"].get(task_id, {}).get("attempts", [])
    open_claims = [a["claim"] for a in attempts if "result" not in a]
    if status["closed"] or not open_claims:
        raise Refused("no open claim to finish")
    [binding] = open_claims
    claim = run.read(**binding)
    if claim["workspace_id"] != adapter.workspace_id:
        raise Refused("the open claim belongs to another workspace")
    handle = adapter.start(
        {
            "role": "worker",
            "task_id": task_id,
            "output_dir": str(run.root / claim["output_ref"]),
        }
    )
    result = run.api(
        "record_attempt_result",
        task_id,
        json.loads(adapter.collect(handle)),
        workspace_id=adapter.workspace_id,
        claim_ref=binding["ref"],
        claim_digest=binding["digest"],
    )
    return {"claim": binding, "result": _binding(result)}


def run_task(run: Run, adapter: Adapter, task_id: str) -> dict[str, Any]:
    claim_task(run, adapter, task_id)
    return finish_task(run, adapter, task_id)


def _evidence(result: dict[str, Any]) -> list[dict[str, str]]:
    return result["evidence"]


def _aggregation_entry(run: Run, task_id: str, task: dict[str, Any]) -> dict:
    entry: dict[str, Any] = {
        "task_id": task_id,
        "status": "not_started",
        "in_head": task["in_head"],
        "evidence_refs": [],
        "findings": "none",
    }
    # This scenario never retries, so the only attempt is the last one.
    for attempt in task.get("attempts", []):
        entry["status"] = "missing"
        for kind in ("claim", "result"):
            if kind in attempt:
                entry[f"{kind}_ref"] = attempt[kind]["ref"]
                entry[f"{kind}_digest"] = attempt[kind]["digest"]
        if "result" in attempt:
            result = run.read(**attempt["result"])
            entry["status"] = result["status"]
            entry["evidence_refs"] = _evidence(result)
    return entry


def _gate_entry(task_id: str, task: dict[str, Any], release: bool) -> dict:
    entry: dict[str, Any] = {
        "task_id": task_id,
        "eligibility": "eligible" if release else "pending",
        "reason": "scenario coordinator",
    }
    if not release:
        return entry
    [attempt] = task["attempts"]
    accepted = attempt["result"]
    entry["accepted_result_ref"] = accepted["ref"]
    entry["accepted_result_digest"] = accepted["digest"]
    cited = [
        {"lens": found["lens"], "report": found["report"]}
        for found in task.get("review_evidence") or []
        if "report" in found
    ]
    if cited:
        entry["reviews"] = cited
    return entry


def gate(run: Run, release: list[str], complete: bool) -> dict[str, Any]:
    """Judge the ungated aggregation, or aggregate first if there is none."""
    status = run.status()
    if not status["awaiting_gate"]:
        [work] = status["records"]["workorders"]
        run.api(
            "record_aggregation",
            {
                "run_id": run.run_ref.split("/")[2],
                "sequence": len(status["records"]["aggregations"]) + 1,
                "workorder_ref": work["ref"],
                "workorder_digest": work["digest"],
                "trigger": {"text": "scenario coordinator"},
                "tasks": [
                    _aggregation_entry(run, task_id, task)
                    for task_id, task in status["tasks"].items()
                ],
                "contradictions": [],
                "unresolved_questions": [],
            },
        )
        status = run.status()
    report = status["records"]["aggregations"][-1]
    record: dict[str, Any] = {
        "report_ref": report["ref"],
        "report_digest": report["digest"],
        "tasks": [
            _gate_entry(task_id, task, task_id in release)
            for task_id, task in status["tasks"].items()
        ],
        "issues": [],
    }
    if complete:
        record["completion"] = {
            "complete": True,
            "reason": "scenario coordinator",
            "decision_set": [
                {"decision_id": d["decision_id"], "decision_digest": d["digest"]}
                for d in status["records"]["decisions"]
            ],
        }
    return _binding(run.api("record_gate", record))


def _claimed(run: Run, task: dict[str, Any]) -> tuple[dict, dict, dict]:
    """The accepted result binding, its claim and the claim-bound task."""
    [attempt] = task["attempts"]
    claim = run.read(**attempt["claim"])
    work = run.read(claim["workorder_ref"], claim["workorder_digest"])
    claimed = next(t for t in work["tasks"] if t["task_id"] == claim["task_id"])
    return attempt["result"], claim, claimed


def _target(run: Run, task_id: str, task: dict[str, Any]) -> tuple[dict, list]:
    result, claim, claimed = _claimed(run, task)
    target = {
        "kind": "attempt",
        "task_id": task_id,
        "result_ref": result["ref"],
        "result_digest": result["digest"],
        "revision": {"base": claim["base_commit"], **snapshot(run.root)},
    }
    return target, claimed["review"]["lenses"]


def review(run: Run, adapter: Adapter, task_id: str, lose_response: bool) -> dict:
    status = run.status()
    target, lenses = _target(run, task_id, status["tasks"][task_id])
    handle = adapter.start(
        {
            "role": "reviewer",
            "lenses": lenses,
            "target": target,
            "repo": str(run.root),
        }
    )
    report = accept_return(adapter.collect(handle), target, handle.provenance)
    stored = run.api("record_review_report", report)
    if lose_response:
        os._exit(LOST_RESPONSE_EXIT)
    return _binding(stored)


def reconcile(run: Run, task_id: str) -> dict[str, Any]:
    """Prove a lost publication from stored facts; never review or record again."""
    status = run.status()
    # Fixture precondition, not a general recovery rule: nothing was stored before
    # the publication whose response was lost.
    stored = status["records"]["reviews"]
    if len(stored) != 1:
        raise Refused(f"expected one stored review, found {len(stored)}")
    report = run.api("load_review_report", stored[0]).record
    target, lenses = _target(run, task_id, status["tasks"][task_id])
    verdicts = {entry["lens"]: entry["verdict"] for entry in report["lenses"]}
    if (
        report["target"] != target
        or verdicts != dict.fromkeys(lenses, "pass")
        or report["provenance"] != PROVENANCE
    ):
        raise Refused("the stored review is not the one that was requested")
    return {"report": stored[0]}


def _task_facts(run: Run, task: dict, row: dict, aggregation: dict, gate: dict) -> dict:
    """Check result -> aggregation -> accepting gate, then keep the logical facts."""
    task_id = row["task_id"]
    result = run.read(row["result_ref"], row["result_digest"])
    reported = next(t for t in aggregation["tasks"] if t["task_id"] == task_id)
    judged = next(t for t in gate["tasks"] if t["task_id"] == task_id)
    _, _, claimed = _claimed(run, task)
    required = claimed.get("review", {}).get("lenses", [])
    cited = judged.get("reviews", [])
    reports = [run.api("load_review_report", c["report"]).record for c in cited]
    if not (
        result["evidence"]
        and reported["result_ref"] == row["result_ref"]
        and reported["evidence_refs"] == result["evidence"]
        and judged["accepted_result_ref"] == row["result_ref"]
        and [c["lens"] for c in cited] == required
        and all(r["target"]["result_ref"] == row["result_ref"] for r in reports)
    ):
        raise Refused(f"the Outcome of {task_id} is not bound to its evidence")
    return {
        "depends_on": claimed["depends_on"],
        "review_requirement": claimed.get("review"),
        "disposition": row["disposition"],
        "worker_invoked": result["worker_invoked"],
        "evidence": sorted(item["sha256"] for item in result["evidence"]),
        "reviews": [
            {"lenses": [(e["lens"], e["verdict"]) for e in r["lenses"]]}
            | {"provenance": r["provenance"]}
            for r in reports
        ],
        **{
            key: task.get(key)
            for key in ("state", "eligibility", "blocking_reasons", "review_blockers")
        },
    }


def facts(run: Run) -> dict[str, Any]:
    """Logical facts of a closed Run, without IDs, refs, commits or timestamps."""
    outcome = validate_outcome(
        run.root, run.run_ref, source_root=run.root, capabilities={}
    )
    status = run.status()
    work = run.read(outcome["workorder_ref"], outcome["workorder_digest"])
    aggregation = run.read(outcome["report_ref"], outcome["report_digest"])
    accepting = run.read(outcome["gate_ref"], outcome["gate_digest"])
    return {
        "approval_scope": work["scope"],
        "ready": status["ready"],
        "tasks": {
            row["task_id"]: _task_facts(
                run, status["tasks"][row["task_id"]], row, aggregation, accepting
            )
            for row in outcome["tasks"]
        },
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gated_review")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--run", default="")
    parser.add_argument(
        "--adapter", choices=("deterministic", "fake"), default="deterministic"
    )
    parser.add_argument("--behaviour", choices=BEHAVIOURS, default="faithful")
    phases = parser.add_subparsers(dest="phase", required=True)
    for name in ("approve", "status", "outcome", "facts"):
        phases.add_parser(name)
    for name in ("run-task", "claim", "finish", "review", "reconcile"):
        phases.add_parser(name).add_argument("task_id")
    phases.choices["review"].add_argument("--lose-response", action="store_true")
    judged = phases.add_parser("gate")
    judged.add_argument("--release", action="append", default=[])
    judged.add_argument("--complete", action="store_true")
    return parser


def _phase(args: argparse.Namespace) -> Any:
    root = args.root.resolve()
    if args.phase == "approve":
        return approve(root)
    run = Run(root, args.run)
    adapter = (
        DeterministicAdapter()
        if args.adapter == "deterministic"
        else FakeAdapter(args.behaviour)
    )
    phases = {
        "status": run.status,
        "outcome": lambda: _binding(run.api("publish_multi_task_outcome")),
        "facts": lambda: facts(run),
        "run-task": lambda: run_task(run, adapter, args.task_id),
        "claim": lambda: claim_task(run, adapter, args.task_id),
        "finish": lambda: finish_task(run, adapter, args.task_id),
        "review": lambda: review(run, adapter, args.task_id, args.lose_response),
        "reconcile": lambda: reconcile(run, args.task_id),
        "gate": lambda: gate(run, args.release, args.complete),
    }
    return phases[args.phase]()


def main(argv: list[str] | None = None) -> int:
    try:
        result = _phase(_parser().parse_args(argv))
    except (ContractError, Refused, RepositoryCaptureError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
