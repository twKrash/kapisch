"""Shared fixtures for the expanded multi-task tests.

Test modules import this module and nothing from each other. Fixtures use the
public ``kapisch_core`` API; every record is produced through it.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from kapisch_core import multi_task

CAPABILITIES = {
    name: {"status": "supported", "reason": "fixture adapter"}
    for name in ("read", "write", "local_execution_only")
}


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def init_repo(path: Path) -> Path:
    """A Git root whose ``.gitignore`` hides ``.kapisch/`` and that has one commit."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "test@example.invalid")
    git(path, "config", "user.name", "Test")
    git(path, "config", "hook.code-gates.enabled", "false")  # isolate from global hooks
    (path / ".gitignore").write_text(".kapisch/\n")
    (path / "docs").mkdir()
    (path / "docs/spec.md").write_text("approved requirements\n")
    git(path, "add", ".gitignore", "docs/spec.md")
    git(path, "commit", "-qm", "governing input")
    return path


def add_linked_worktree(primary: Path, path: Path) -> Path:
    git(primary, "worktree", "add", "--detach", str(path), "HEAD")
    return path


def write_json(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")


class DistinctKey(str):
    """A str subclass with distinct identity and hash, serializing as its text."""

    tag: object

    def __new__(cls, value: str, tag: object) -> "DistinctKey":
        key = str.__new__(cls, value)
        key.tag = tag
        return key

    def __hash__(self) -> int:
        return hash(("distinct-key", self.tag))

    def __eq__(self, other: object) -> bool:
        return self is other


class RepoTestCase(unittest.TestCase):
    """A temporary primary checkout with an expanded Run."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name).resolve()
        self.root = init_repo(self.scratch / "primary")
        self.run_ref = multi_task.create_multi_task_run(
            self.root, source_root=self.root
        )
        self.run_id = self.run_ref.split("/")[2]
        self.run_dir = self.root / ".kapisch" / "runs" / self.run_id


def task(task_id: str, **fields: Any) -> dict[str, Any]:
    """A valid read-only in-scope task; keyword fields override."""
    entry: dict[str, Any] = {
        "task_id": task_id,
        "scope": f"scope of {task_id}",
        "acceptance_criteria": [f"{task_id} is done"],
        "required_capabilities": ["read"],
        "depends_on": [],
        "repository_access": {"mode": "read"},
        "write_targets": [],
        "scope_result": "in_scope",
        "scope_reason": "inside the approved scope",
    }
    entry.update(fields)
    return entry


def write_task(task_id: str, targets: list[str], **fields: Any) -> dict[str, Any]:
    return task(
        task_id,
        repository_access={"mode": "write"},
        write_targets=targets,
        required_capabilities=["write"],
        **fields,
    )


class MultiTaskCase(RepoTestCase):
    """An expanded Run plus builders for decisions, applicability and revisions."""

    def setUp(self) -> None:
        super().setUp()
        raw = (self.root / "docs/spec.md").read_bytes()
        self.inputs = [
            {"ref": "docs/spec.md", "digest": hashlib.sha256(raw).hexdigest()}
        ]

    def api(self, name: str, *args: Any, **kwargs: Any) -> Any:
        return getattr(multi_task, name)(
            self.root, self.run_ref, *args, source_root=self.root, **kwargs
        )

    def decision_record(self, decision_id: str = "d1", **fields: Any) -> dict[str, Any]:
        record: dict[str, Any] = {
            "decision_id": decision_id,
            "run_id": self.run_id,
            "question_id": f"q-{decision_id}",
            "question": "Authorize this work",
            "answer": "Approved",
            "subject": "implement the plan",
            "scope": "src/",
            "decision_type": "approval",
            "source_kind": "direct_operator",
            "governing_inputs": self.inputs,
        }
        record.update(fields)
        return record

    def new_decision(self, decision_id: str = "d1", **fields: Any) -> Any:
        return self.api(
            "publish_multi_task_decision", self.decision_record(decision_id, **fields)
        )

    def applicability_record(self, decision: Any, **fields: Any) -> dict[str, Any]:
        record = decision.record
        applicability: dict[str, Any] = {
            "decision_id": record["decision_id"],
            "decision_ref": decision.ref,
            "decision_digest": decision.digest,
            "answer_digest": hashlib.sha256(record["answer"].encode()).hexdigest(),
            "subject": record["subject"],
            "scope": record["scope"],
            "governing_inputs": self.inputs,
            "result": "applicable",
            "reason": "The human authorized this scope.",
        }
        applicability.update(fields)
        return applicability

    def new_applicability(self, decision: Any, **fields: Any) -> Any:
        return self.api(
            "publish_multi_task_applicability",
            self.applicability_record(decision, **fields),
        )

    def revision_record(
        self,
        number: int,
        decision: Any,
        applicability: Any,
        tasks: list[dict[str, Any]],
        **fields: Any,
    ) -> dict[str, Any]:
        record: dict[str, Any] = {
            "run_id": self.run_id,
            "workorder_id": "w1",
            "revision_seq": number,
            "decision_id": decision.record["decision_id"],
            "decision_ref": decision.ref,
            "decision_digest": decision.digest,
            "applicability_ref": applicability.ref,
            "applicability_digest": applicability.digest,
            "subject": decision.record["subject"],
            "scope": decision.record["scope"],
            "governing_inputs": self.inputs,
            "tasks": tasks,
        }
        record.update(fields)
        return record

    def new_revision(self, *args: Any, **fields: Any) -> Any:
        return self.api(
            "publish_workorder_revision", self.revision_record(*args, **fields)
        )

    def approve(self, decision_id: str, **fields: Any) -> tuple[Any, Any]:
        """Publish a decision and a matching applicability record."""
        decision = self.new_decision(decision_id, **fields)
        return decision, self.new_applicability(decision)

    def start(self, tasks: list[dict[str, Any]]) -> tuple[Any, Any, Any]:
        """Decision d1, its applicability and revision 1 with ``tasks``."""
        decision, applicability = self.approve("d1")
        revision = self.new_revision(1, decision, applicability, tasks)
        return decision, applicability, revision

    def claim(self, task_id: str, workspace_id: str = "ws-1", **kwargs: Any) -> Any:
        kwargs.setdefault("capabilities", CAPABILITIES)
        return self.api("claim_task", task_id, workspace_id=workspace_id, **kwargs)

    def claim_binding(self, task_id: str) -> dict[str, str]:
        """The ref and digest of the newest claim on disk, as its claimer holds them.

        Before any claim the binding is a placeholder: the call refuses on the
        missing claim before it reads the binding.
        """
        claims = self.run_dir / "tasks" / task_id / "claims"
        newest = max(claims.glob("*.json"), key=lambda p: int(p.stem), default=None)
        if newest is None:
            return {"claim_ref": "missing", "claim_digest": "0" * 64}
        stored = self.stored(f"tasks/{task_id}/claims/{newest.name}")
        return {"claim_ref": stored.ref, "claim_digest": stored.digest}

    def finish(
        self,
        task_id: str,
        status: str = "succeeded",
        workspace_id: str = "ws-1",
        **report: Any,
    ) -> Any:
        report = {
            "status": status,
            "worker_invoked": True,
            "reason": "fixture",
            **report,
        }
        return self.api(
            "record_attempt_result",
            task_id,
            report,
            workspace_id=workspace_id,
            **self.claim_binding(task_id),
        )

    def status(self) -> dict[str, Any]:
        return multi_task.multi_task_status(
            self.root, self.run_ref, source_root=self.root
        )

    def fresh(self, expression: str) -> Any:
        """JSON of ``expression`` evaluated in a new process (cold restart).

        The expression sees ``root`` and ``run_ref``, plus ``multi_task`` and
        ``task_contract``; it must return something JSON-serializable.
        """
        code = (
            "import json, sys\n"
            "from kapisch_core import multi_task, task_contract\n"
            "root, run_ref = sys.argv[1], sys.argv[2]\n"
            f"print(json.dumps({expression}))\n"
        )
        package_root = str(Path(str(multi_task.__file__)).resolve().parent.parent)
        done = subprocess.run(
            [sys.executable, "-c", code, str(self.root), self.run_ref],
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": package_root},
        )
        return json.loads(done.stdout)

    def fresh_status(self) -> dict[str, Any]:
        return self.fresh(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )

    def fresh_validate_outcome(self) -> dict[str, Any]:
        return self.fresh(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )

    def fresh_failure(self, expression: str) -> str:
        """The stderr of ``expression`` raising in a fresh process."""
        try:
            self.fresh(expression)
        except subprocess.CalledProcessError as exc:
            return exc.stderr
        self.fail(f"fresh expression did not fail: {expression}")

    def assert_cold_boundary(self, outcome: Any = None) -> None:
        """A fresh process agrees with this one: closed with ``outcome``, else open."""
        status = self.status()
        self.assertEqual(self.fresh_status(), status)
        self.assertEqual(status["closed"], outcome is not None)
        if outcome is not None:
            self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        else:
            stderr = self.fresh_failure(
                "task_contract.validate_outcome(root, run_ref, source_root=root,"
                " capabilities={})"
            )
            self.assertEqual(
                stderr.strip().splitlines()[-1],
                "kapisch_core._task_artifacts.ContractError: Run has no Outcome",
            )

    def stored(self, relative: str) -> Any:
        """Ref, digest and record of a file under the Run, read from disk."""
        path = self.run_dir / relative
        raw = path.read_bytes()
        return SimpleNamespace(
            ref=f".kapisch/runs/{self.run_id}/{relative}",
            digest=hashlib.sha256(raw).hexdigest(),
            record=json.loads(raw),
        )

    def current_report_entries(self) -> list[dict[str, Any]]:
        """Exact report entries for persisted state (fixture until Task 5)."""
        works = [
            json.loads(path.read_text())
            for path in sorted(
                (self.run_dir / "workorders").glob("*.json"),
                key=lambda path: int(path.stem),
            )
        ]
        in_head = {item["task_id"] for item in works[-1]["tasks"]}
        entries = []
        for task_id in sorted({i["task_id"] for w in works for i in w["tasks"]}):
            entry: dict[str, Any] = {
                "task_id": task_id,
                "status": "not_started",
                "in_head": task_id in in_head,
                "evidence_refs": [],
                "findings": "fixture",
            }
            slots = sorted(
                int(path.stem)
                for path in (self.run_dir / f"tasks/{task_id}/claims").glob("*.json")
            )
            for slot in slots:
                attempt: dict[str, Any] = {}
                for kind, label in (("claims", "claim"), ("results", "result")):
                    relative = f"tasks/{task_id}/{kind}/{slot}.json"
                    if (self.run_dir / relative).exists():
                        stored = self.stored(relative)
                        attempt[f"{label}_ref"] = stored.ref
                        attempt[f"{label}_digest"] = stored.digest
                        attempt["status"] = (
                            "missing" if label == "claim" else stored.record["status"]
                        )
                if slot < slots[-1]:
                    entry.setdefault("earlier_attempts", []).append(
                        {**attempt, "evidence_refs": []}
                    )
                else:
                    entry.update(attempt)
            entries.append(entry)
        return entries

    def publish_report(
        self, number: int, entries: list[dict[str, Any]] | None = None, **fields: Any
    ) -> Any:
        """Record aggregation ``number``; by default exactly current, keyword fields override."""
        head = max(
            (self.run_dir / "workorders").glob("*.json"), key=lambda p: int(p.stem)
        )
        work = self.stored(f"workorders/{head.name}")
        report = {
            "run_id": self.run_id,
            "sequence": number,
            "workorder_ref": work.ref,
            "workorder_digest": work.digest,
            "trigger": {"text": "fixture"},
            "tasks": self.current_report_entries() if entries is None else entries,
            "contradictions": [],
            "unresolved_questions": [],
            **fields,
        }
        return self.api("record_aggregation", report)

    def publish_gate(
        self,
        number: int,
        tasks: list[dict[str, Any]],
        *,
        issues: list[dict[str, Any]] | None = None,
        completion: dict[str, Any] | None = None,
    ) -> Any:
        """Record the gate judging report ``number``."""
        report = self.stored(f"aggregations/{number}.json")
        gate: dict[str, Any] = {
            "report_ref": report.ref,
            "report_digest": report.digest,
            "tasks": tasks,
            "issues": issues or [],
        }
        if completion is not None:
            gate["completion"] = completion
        return self.api("record_gate", gate)

    def decision_set(self) -> list[dict[str, str]]:
        return [
            {
                "decision_id": path.stem,
                "decision_digest": self.stored(f"decisions/{path.name}").digest,
            }
            for path in sorted((self.run_dir / "decisions").glob("*.json"))
        ]

    def finish_all(self, number: int = 0) -> int:
        """Claim and finish every ready task, gating each round after gate ``number``;
        the last gate number."""
        while ready := self.status()["ready"]:
            for task_id in ready:
                self.claim(task_id, f"ws-{task_id}")
                self.finish(task_id, workspace_id=f"ws-{task_id}")
            number += 1
            self.publish_report(number)
            self.publish_gate(number, self._accepting_gate_tasks())
        return number

    def complete(self, number: int, *, carry_to: Any = None, **gate_fields: Any) -> Any:
        """Report and gate ``number`` declaring completion for the current decisions."""
        self.publish_report(number)
        gate_fields.setdefault(
            "completion",
            {
                "complete": True,
                "reason": "fixture",
                "decision_set": self.decision_set(),
            },
        )
        return self.publish_gate(
            number, self._accepting_gate_tasks(carry_to), **gate_fields
        )

    def close_run(self, number: int = 0) -> Any:
        """Drive every head task to an accepted result, complete and close the Run."""
        self.complete(self.finish_all(number) + 1)
        return self.api("publish_multi_task_outcome")

    def _accepting_gate_tasks(self, carry_to: Any = None) -> list[dict[str, Any]]:
        tasks = []
        for entry in self.current_report_entries():
            result = (
                self.stored(
                    entry["result_ref"].removeprefix(f".kapisch/runs/{self.run_id}/")
                )
                if "result_ref" in entry
                else None
            )
            accepted = result is not None and result.record["status"] == "succeeded"
            gate = gate_task(
                entry["task_id"],
                "eligible" if accepted else "pending",
                result if accepted else None,
            )
            if accepted and carry_to is not None:
                gate["carry_forward"] = reuse_assessment(result, carry_to)
            tasks.append(gate)
        return tasks


def reuse_assessment(result: Any, target: Any) -> dict[str, str]:
    return {
        "purpose": "reuse_result",
        "verdict": "compatible",
        "reason": "Fixture approval carries the result forward.",
        "source_result_ref": result.ref,
        "source_result_digest": result.digest,
        "target_workorder_ref": target.ref,
        "target_workorder_digest": target.digest,
    }


def gate_task(task_id: str, eligibility: str, result: Any = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "task_id": task_id,
        "eligibility": eligibility,
        "reason": "fixture",
    }
    if result is not None:
        entry["accepted_result_ref"] = result.ref
        entry["accepted_result_digest"] = result.digest
    return entry
