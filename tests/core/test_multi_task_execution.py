"""Claims, results and derived status through the public API."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import unittest
from typing import Any
from unittest import mock

from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    CAPABILITIES,
    MultiTaskCase,
    add_linked_worktree,
    gate_task,
    git,
    task,
    write_json,
    write_task,
)

OCCUPIED = "workspace is occupied by an open claim"
DIRTY = "workspace has uncommitted changes"
LOCAL = "local_execution_only"
ADAPTER_DECLARATION = {"status": "supported", "reason": "fixture adapter"}
NOT_IN_HEAD = "task is not in the head WorkOrder"
ALREADY_CLAIMED = "task already claimed"
RUN_WIDE = "latest gate lists a run-wide issue"
TARGETS = ["src/", "docs/a.md"]


class ExecutionCase(MultiTaskCase):
    """A Run whose workspace has a few tracked files under ``src/``."""

    def setUp(self) -> None:
        super().setUp()
        (self.root / "src").mkdir()
        for name in ("existing.py", "old.py", "old2.py", "special.dat"):
            (self.root / "src" / name).write_text(f"{name}\n")
        (self.root / "docs/a.md").write_text("a\n")
        git(self.root, "add", "src", "docs/a.md")
        git(self.root, "commit", "-qm", "workspace files")

    def refuses(self, message: str, call: Any, *args: Any, **kwargs: Any) -> None:
        """``call`` raises exactly ``message`` and writes nothing under ``tasks/``."""
        before = self.task_files()
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            call(*args, **kwargs)
        self.assertEqual(self.task_files(), before)

    def task_files(self) -> list[str]:
        return sorted(str(p) for p in (self.run_dir / "tasks").rglob("*"))

    def gate_all(
        self, number: int, eligible: dict[str, Any] | None = None, **fields: Any
    ) -> Any:
        """Report ``number`` of persisted state and a gate: ``eligible`` or pending."""
        self.publish_report(number)
        eligible = eligible or {}
        tasks = [
            gate_task(entry["task_id"], "eligible", eligible[entry["task_id"]])
            if entry["task_id"] in eligible
            else gate_task(entry["task_id"], "pending")
            for entry in self.current_report_entries()
        ]
        return self.publish_gate(number, tasks, **fields)

    def outputs(self, result: Any) -> dict[str, dict[str, str]]:
        return {item["path"]: item for item in result.record["outputs"]}


class ReadinessTests(ExecutionCase):
    def setUp(self) -> None:
        super().setUp()
        self.start(
            [
                task("A"),
                task("B", depends_on=["A"]),
                task("C", depends_on=["B"]),
                write_task("W", TARGETS),
            ]
        )

    def test_a_claim_records_its_binding(self) -> None:
        claim = self.claim("A")
        record = claim.record
        self.assertEqual(
            (
                record["run_id"],
                record["task_id"],
                record["attempt_seq"],
                record["mode"],
            ),
            (self.run_id, "A", 1, "read"),
        )
        self.assertEqual(record["base_commit"], git(self.root, "rev-parse", "HEAD"))
        self.assertEqual(
            record["output_ref"],
            f".kapisch/runs/{self.run_id}/tasks/A/outputs/{record['attempt_id']}/",
        )
        self.assertEqual(record["gate_ref"], None)
        self.assertEqual(record["workorder_ref"], self.stored("workorders/1.json").ref)

    def test_a_claim_binds_the_latest_gate_even_without_dependencies(self) -> None:
        self.gate_all(1)
        latest = self.gate_all(2)
        record = self.claim("A").record
        self.assertEqual(
            (record["gate_ref"], record["gate_digest"]), (latest.ref, latest.digest)
        )

    def test_outcome_exists(self) -> None:
        self.close_run()
        self.assertTrue(self.status()["closed"])
        self.refuses("Run is closed by an Outcome", self.claim, "A")

    def test_task_not_in_head(self) -> None:
        self.refuses(NOT_IN_HEAD, self.claim, "Z")
        self.refuses(NOT_IN_HEAD, self.claim, ["A"])
        decision, applicability = self.approve("d2")
        self.new_revision(
            2,
            decision,
            applicability,
            [task("A"), task("B", depends_on=["A"]), task("C", depends_on=["B"])],
        )
        self.refuses(NOT_IN_HEAD, self.claim, "W")

    def test_task_not_in_scope(self) -> None:
        decision, applicability = self.approve("d2")
        self.new_revision(
            2,
            decision,
            applicability,
            [
                task("A", scope_result="out_of_scope"),
                task("B"),
                task("C"),
                write_task("W", TARGETS),
            ],
        )
        self.refuses("task is not in scope", self.claim, "A")

    def test_decision_superseded(self) -> None:
        first = self.stored("decisions/d1.json")
        edge = {
            "decision_id": "d1",
            "decision_ref": first.ref,
            "decision_digest": first.digest,
        }
        self.new_decision("d2", supersedes=[edge])
        self.refuses("decision is superseded: d1", self.claim, "A")

    def test_task_already_claimed(self) -> None:
        self.claim("A")
        self.refuses(ALREADY_CLAIMED, self.claim, "A")

    def test_predecessor_must_be_eligible_in_the_latest_gate(self) -> None:
        self.refuses("predecessor is not eligible: A", self.claim, "B")
        self.claim("A")
        result = self.finish("A")
        self.gate_all(1)
        self.refuses("predecessor is not eligible: A", self.claim, "B")
        self.gate_all(2, {"A": result})
        self.assertEqual(
            self.claim("B").record["gate_ref"], self.stored("gates/2.json").ref
        )

    def test_a_later_gate_withdraws_eligibility(self) -> None:
        self.claim("A")
        result = self.finish("A")
        self.gate_all(1, {"A": result})
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                gate_task("A", "ineligible"),
                gate_task("B", "pending"),
                gate_task("C", "pending"),
                gate_task("W", "pending"),
            ],
        )
        self.refuses("predecessor is not eligible: A", self.claim, "B")

    def test_run_wide_issue(self) -> None:
        self.gate_all(1, issues=[{"description": "bad", "run_wide": True}])
        self.refuses(RUN_WIDE, self.claim, "A")

    def test_issue_on_the_task_or_a_transitive_dependency(self) -> None:
        self.claim("A")
        a_result = self.finish("A")
        self.gate_all(1, {"A": a_result})
        self.claim("B")
        eligible = {"A": a_result, "B": self.finish("B")}
        issue = {"description": "bad", "affected_task_ids": ["A"]}
        self.gate_all(2, eligible, issues=[issue])
        self.refuses("latest gate lists an issue affecting: A", self.claim, "C")
        issue = {"description": "bad", "affected_task_ids": ["C", "W"]}
        self.gate_all(3, eligible, issues=[issue])
        self.refuses("latest gate lists an issue affecting: C", self.claim, "C")
        self.gate_all(4, eligible)
        self.assertEqual(self.claim("C").record["task_id"], "C")

    def test_stale_governing_input(self) -> None:
        (self.root / "docs/spec.md").write_text("changed\n")
        self.refuses("current governing inputs require reassessment", self.claim, "A")

    def changed_head_commit(self) -> str:
        """A descendant commit that changes the governing input, made elsewhere."""
        linked = add_linked_worktree(self.root, self.scratch / "linked")
        (linked / "docs/spec.md").write_text("changed on a descendant\n")
        git(linked, "commit", "-qam", "change governing input")
        return git(linked, "rev-parse", "HEAD")

    def test_admission_reads_the_resolved_commit_and_rechecks_head(self) -> None:
        from kapisch_core import _multi_task_execution as execution

        changed = self.changed_head_commit()
        original = execution._validate_governing_inputs

        def move_head(*args: Any, **kwargs: Any) -> None:
            # The commit was resolved before this call; HEAD moves to a descendant
            # whose governing input differs while the index and worktree stay clean.
            git(self.root, "update-ref", "HEAD", changed)
            original(*args, **kwargs)

        with mock.patch.object(
            execution, "_validate_governing_inputs", side_effect=move_head
        ):
            self.refuses("workspace changed during admission", self.claim, "A")
        self.assertFalse((self.run_dir / "tasks/A/claims/1.json").exists())

    def test_a_replacement_object_cannot_substitute_a_governing_input(self) -> None:
        changed = self.changed_head_commit()
        head = git(self.root, "rev-parse", "HEAD")
        git(self.root, "replace", head, changed)
        claim = self.claim("A")
        self.assertEqual(claim.record["attempt_seq"], 1)

    def test_admission_rechecks_the_repository_mapping(self) -> None:
        from kapisch_core import _multi_task_execution as execution

        def replace_git(*_args: Any, **_kwargs: Any) -> bool:
            # After the last cleanliness check, the checkout stops being the
            # repository admission validated.
            (self.root / ".git").rename(self.root / ".git-moved")
            return False

        with mock.patch.object(
            execution, "has_staged_changes", side_effect=replace_git
        ):
            self.refuses("invalid state_root/source_root mapping", self.claim, "A")
        self.assertFalse((self.run_dir / "tasks/A/claims/1.json").exists())

    def test_git_checks_disable_replacement_objects_and_lazy_fetch(self) -> None:
        from kapisch_core._task_governing_inputs import _git_environment

        legacy = _git_environment()
        self.assertNotIn("GIT_NO_REPLACE_OBJECTS", legacy)
        self.assertNotIn("GIT_NO_LAZY_FETCH", legacy)
        exact = _git_environment(exact=True)
        self.assertEqual(exact["GIT_NO_REPLACE_OBJECTS"], "1")
        self.assertEqual(exact["GIT_NO_LAZY_FETCH"], "1")

    def test_unsupported_capability(self) -> None:
        self.refuses(
            "required capability not supported: read", self.claim, "A", capabilities={}
        )

    def test_every_claim_needs_a_valid_local_execution_declaration(self) -> None:
        """The kernel adds the requirement; the WorkOrder never has to name it."""
        others = {n: c for n, c in CAPABILITIES.items() if n != LOCAL}
        nested: Any = []
        for _ in range(2000):  # deeper than deepcopy's recursion limit
            nested = [nested]
        for label, capability in (
            ("missing", None),
            ("non-string reason", {"status": "supported", "reason": 7}),
            ("deeply nested reason", {"status": "supported", "reason": nested}),
            ("unsupported", {"status": "unsupported", "reason": "adapter"}),
            ("blank reason", {"status": "supported", "reason": "  "}),
            ("no reason", {"status": "supported"}),
            ("not an object", "supported"),
        ):
            capabilities = (
                others if capability is None else {**others, LOCAL: capability}
            )
            for task_id in ("A", "W"):  # a read claim and a write claim
                with self.subTest(label, task_id=task_id):
                    self.refuses(
                        f"required capability not supported: {LOCAL}",
                        self.claim,
                        task_id,
                        capabilities=capabilities,
                    )
        for task_id in ("A", "W"):
            self.claim(task_id, f"ws-{task_id}")
            record = self.stored(f"tasks/{task_id}/claims/1.json").record
            self.assertEqual(record["capabilities"][LOCAL], ADAPTER_DECLARATION)

    def test_the_published_claim_keeps_the_declaration_that_was_validated(self) -> None:
        capabilities = copy.deepcopy(CAPABILITIES)

        def change_declaration(*_args: Any) -> list[str]:
            capabilities[LOCAL]["reason"] = ""  # the caller's mapping changes mid-call
            return []

        with mock.patch(
            "kapisch_core._multi_task_execution.workspace_changes",
            side_effect=change_declaration,
        ):
            self.claim("A", capabilities=capabilities)
        record = self.stored("tasks/A/claims/1.json").record
        self.assertEqual(record["capabilities"][LOCAL], ADAPTER_DECLARATION)
        self.assertTrue(self.status())

    def test_invalid_workspace_id(self) -> None:
        for workspace in ("../x", "", "/abs", "a b"):
            with self.subTest(workspace=workspace):
                self.refuses(
                    "invalid workspace identity",
                    self.claim,
                    "A",
                    workspace_id=workspace,
                )

    def test_dirty_workspace_but_not_kapisch_changes(self) -> None:
        (self.root / "scratch.txt").write_text("x\n")
        self.refuses(DIRTY, self.claim, "W")
        (self.root / "scratch.txt").unlink()
        (self.root / "src/existing.py").write_text("changed\n")
        self.refuses(DIRTY, self.claim, "W")
        git(self.root, "checkout", "--", "src/existing.py")
        self.assertEqual(self.claim("W").record["mode"], "write")

    def test_a_dirty_checkout_refuses_a_read_claim(self) -> None:
        """Same commit means same bytes only when the checkout is clean (WS-5 j)."""
        existing = self.root / "src/existing.py"
        original = existing.read_text()
        (self.root / "scratch.txt").write_text("x\n")
        self.refuses(DIRTY, self.claim, "A")
        (self.root / "scratch.txt").unlink()
        existing.write_text("changed\n")
        self.refuses(DIRTY, self.claim, "A")
        git(self.root, "add", "src/existing.py")
        existing.write_text(original)
        self.refuses(DIRTY, self.claim, "A")  # staged, then restored
        git(self.root, "reset", "-q")
        self.assertEqual(self.claim("A").record["mode"], "read")

    def test_occupancy(self) -> None:
        self.claim("W", "ws-1")
        self.refuses(OCCUPIED, self.claim, "A", "ws-1")
        self.finish("W", workspace_id="ws-1")
        self.assertEqual(self.claim("A", "ws-1").record["workspace_id"], "ws-1")

    def test_open_read_claim_blocks_a_write_claim_and_reads_share(self) -> None:
        decision, applicability = self.approve("d2")
        self.new_revision(
            2,
            decision,
            applicability,
            [task("A"), task("B"), task("C"), write_task("W", TARGETS)],
        )
        self.claim("A", "ws-1")
        self.assertTrue(self.claim("B", "ws-1").ref.endswith("/B/claims/1.json"))
        self.refuses(OCCUPIED, self.claim, "W", "ws-1")
        self.finish("A", workspace_id="ws-1")
        self.refuses(OCCUPIED, self.claim, "W", "ws-1")
        self.finish("B", workspace_id="ws-1")
        self.assertEqual(self.claim("W", "ws-1").record["mode"], "write")

    def test_a_missing_task_keeps_its_workspace_occupied(self) -> None:
        self.claim("W")
        self.assertEqual(self.status()["tasks"]["W"]["state"], "missing")
        self.refuses(OCCUPIED, self.claim, "A")


class ResultTests(ExecutionCase):
    STATUSES = ("succeeded", "failed", "interrupted", "cancelled")

    def setUp(self) -> None:
        super().setUp()
        self.start(
            [task("A"), task("B"), write_task("W", TARGETS)]
            + [task(status) for status in self.STATUSES]
        )

    def test_each_terminal_status(self) -> None:
        for status in self.STATUSES:
            with self.subTest(status=status):
                claim = self.claim(status)
                result = self.finish(status, status, reason="because")
                self.assertEqual(
                    {
                        k: result.record[k]
                        for k in ("status", "reason", "worker_invoked")
                    },
                    {"status": status, "reason": "because", "worker_invoked": True},
                )
                self.assertEqual(result.record["claim_ref"], claim.ref)
                self.assertEqual(result.record["claim_digest"], claim.digest)
                self.assertNotIn("outputs", result.record)

    def test_stuck_claim_is_released_by_a_cancelled_report(self) -> None:
        self.claim("A")
        self.assertEqual(self.status()["tasks"]["A"]["state"], "missing")
        result = self.finish("A", "cancelled", worker_invoked=False)
        self.assertFalse(result.record["worker_invoked"])
        self.assertEqual(self.status()["tasks"]["A"]["state"], "cancelled")
        self.assertEqual(self.claim("W", "ws-1").record["mode"], "write")

    def test_report_shape(self) -> None:
        self.claim("A")
        good = {"status": "failed", "worker_invoked": True, "reason": "r"}
        bad = (
            ["not", "an", "object"],
            {**good, "status": "done"},
            {**good, "worker_invoked": 1},
            {**good, "reason": " "},
            {**good, "extra": 1},
            {"status": "failed", "worker_invoked": True},
        )
        for report in bad:
            with self.subTest(report=report):
                self.refuses_result(
                    "A",
                    report,
                    "invalid attempt report"
                    if isinstance(report, dict)
                    else "record must be a JSON object",
                )

    def refuses_result(
        self, task_id: str, report: Any, message: str, workspace_id: str = "ws-1"
    ) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.api(
                "record_attempt_result",
                task_id,
                report,
                workspace_id=workspace_id,
                **self.claim_binding(task_id),
            )
        self.assertFalse((self.run_dir / "tasks" / task_id / "results").exists())

    def test_result_needs_a_claim_and_the_claimed_workspace(self) -> None:
        good = {"status": "failed", "worker_invoked": True, "reason": "r"}
        self.refuses_result("A", good, "task has no claim")
        self.refuses_result("nope", good, "task has no claim")
        self.claim("A", "ws-1")
        self.refuses_result("A", good, "workspace_id does not match the claim", "ws-2")

    def test_second_result(self) -> None:
        claim = self.claim("A")
        first = self.finish("A")
        again = self.finish("A")
        self.assertEqual((first.ref, first.digest), (again.ref, again.digest))
        out = self.root / claim.record["output_ref"]
        out.mkdir(parents=True)
        (out / "late.txt").write_text("late\n")
        with self.assertRaisesRegex(
            ContractError, "^record already exists with different bytes$"
        ):
            self.finish("A")

    def test_evidence_is_hashed_and_a_missing_directory_is_empty(self) -> None:
        claim = self.claim("A")
        out = self.root / claim.record["output_ref"]
        (out / "sub").mkdir(parents=True)
        (out / "b.txt").write_text("bee\n")
        (out / "sub" / "a.txt").write_text("ay\n")
        ref = claim.record["output_ref"]
        digest = lambda text: hashlib.sha256(text.encode()).hexdigest()  # noqa: E731
        self.assertEqual(
            self.finish("A").record["evidence"],
            [
                {"ref": f"{ref}b.txt", "sha256": digest("bee\n")},
                {"ref": f"{ref}sub/a.txt", "sha256": digest("ay\n")},
            ],
        )
        self.claim("B")
        self.assertEqual(self.finish("B").record["evidence"], [])
        self.assertEqual(self.finish("B").record["scope_violations"], [])

    def test_unsafe_evidence_is_a_violation_not_evidence(self) -> None:
        claim = self.claim("A")
        ref = claim.record["output_ref"]
        out = self.root / ref
        out.mkdir(parents=True)
        (out / "ok.txt").write_text("ok\n")
        (out / "bad name.txt").write_text("x\n")
        os.symlink("ok.txt", out / "link.txt")
        os.mkfifo(out / "pipe")
        os.symlink(".", out / "dirlink")
        record = self.finish("A").record
        self.assertEqual([e["ref"] for e in record["evidence"]], [f"{ref}ok.txt"])
        self.assertEqual(
            sorted((v["path"], v["reason"]) for v in record["scope_violations"]),
            [
                (f"{ref}bad name.txt", "evidence ref is not portable"),
                (f"{ref}dirlink", "evidence is a symlink"),
                (f"{ref}link.txt", "evidence is a symlink"),
                (f"{ref}pipe", "evidence is a special file"),
            ],
        )

    def test_base_commit_must_be_an_ancestor(self) -> None:
        good = {"status": "succeeded", "worker_invoked": True, "reason": "r"}
        self.claim("W")
        git(self.root, "checkout", "-q", "--orphan", "unrelated")
        git(self.root, "commit", "-qm", "unrelated root")
        self.refuses_result(
            "W", good, "base_commit is not an ancestor of the workspace HEAD"
        )

    def test_a_git_failure_is_not_reported_as_a_non_ancestor(self) -> None:
        good = {"status": "succeeded", "worker_invoked": True, "reason": "r"}
        claim = self.claim("W")
        path = self.run_dir / "tasks/W/claims/1.json"
        write_json(path, {**claim.record, "base_commit": "0" * 40})
        self.refuses_result("W", good, "Git failed while checking the base commit")


class WriteOutputTests(ExecutionCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([write_task("W", TARGETS)])
        self.claim("W")
        self.src = self.root / "src"

    def test_a_claim_mode_that_differs_from_its_workorder_is_refused(self) -> None:
        path = self.run_dir / "tasks/W/claims/1.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "mode": "read"}))
        (self.src / "outside.txt").write_text("outside\n")
        with self.assertRaisesRegex(ContractError, "^invalid claim record: W$"):
            self.finish("W")
        self.assertFalse((self.run_dir / "tasks/W/results/1.json").exists())

    def test_a_result_replay_would_reject_is_not_published(self) -> None:
        with mock.patch(
            "kapisch_core._multi_task_execution.workspace_outputs",
            return_value=([{"path": "src/nested/", "kind": "file"}], []),
        ):
            with self.assertRaisesRegex(ContractError, "^invalid result record: W$"):
                self.finish("W")
        self.assertFalse((self.run_dir / "tasks/W/results/1.json").exists())
        self.assertEqual(self.status()["tasks"]["W"]["next_action"], "adapter_result")
        self.assertTrue(self.finish("W"))

    def test_a_listed_path_that_vanishes_before_inspection_is_a_deletion(self) -> None:
        (self.src / "existing.py").write_text("replaced\n")
        with mock.patch(
            "kapisch_core._multi_task_outputs._inspect", return_value=("missing", None)
        ):
            result = self.finish("W")
        self.assertEqual(
            self.outputs(result),
            {"src/existing.py": {"path": "src/existing.py", "kind": "deletion"}},
        )

    def test_a_path_git_reports_deleted_stays_a_deletion(self) -> None:
        (self.src / "old.py").unlink()
        with mock.patch(
            "kapisch_core._multi_task_outputs._inspect",
            return_value=("regular", "a" * 64),
        ):
            result = self.finish("W")
        self.assertEqual(
            self.outputs(result),
            {"src/old.py": {"path": "src/old.py", "kind": "deletion"}},
        )

    def test_changes_since_the_base_commit(self) -> None:
        (self.src / "existing.py").write_text("replaced\n")
        (self.src / "old.py").unlink()
        (self.src / "new.py").write_text("new\n")
        (self.src / "ünï.py").write_text("unicode\n")
        git(self.root, "mv", "src/old2.py", "src/new2.py")
        (self.src / "committed.py").write_text("committed\n")
        git(self.root, "add", "src/committed.py")
        git(self.root, "commit", "-qm", "worker commit")
        result = self.finish("W")
        digest = lambda text: hashlib.sha256(text.encode()).hexdigest()  # noqa: E731
        self.assertEqual(
            self.outputs(result),
            {
                "src/committed.py": {
                    "path": "src/committed.py",
                    "kind": "file",
                    "sha256": digest("committed\n"),
                },
                "src/existing.py": {
                    "path": "src/existing.py",
                    "kind": "file",
                    "sha256": digest("replaced\n"),
                },
                "src/new.py": {
                    "path": "src/new.py",
                    "kind": "file",
                    "sha256": digest("new\n"),
                },
                "src/new2.py": {
                    "path": "src/new2.py",
                    "kind": "file",
                    "sha256": digest("old2.py\n"),
                },
                "src/old.py": {"path": "src/old.py", "kind": "deletion"},
                "src/old2.py": {"path": "src/old2.py", "kind": "deletion"},
                "src/ünï.py": {
                    "path": "src/ünï.py",
                    "kind": "file",
                    "sha256": digest("unicode\n"),
                },
            },
        )
        self.assertEqual(result.record["scope_violations"], [])

    def test_kapisch_is_excluded_and_index_only_state_is_not_tracked(self) -> None:
        out = self.root / self.stored("tasks/W/claims/1.json").record["output_ref"]
        out.mkdir(parents=True)
        (out / "evidence.txt").write_text("e\n")
        (self.src / "existing.py").write_text("staged\n")
        git(self.root, "add", "src/existing.py")
        (self.src / "existing.py").write_text("existing.py\n")
        result = self.finish("W")
        self.assertEqual(result.record["outputs"], [])
        self.assertEqual(len(result.record["evidence"]), 1)

    def test_only_workspace_gitignore_files_hide_a_write(self) -> None:
        with (self.root / ".git/info/exclude").open("a") as handle:
            handle.write("src/hidden.txt\n")
        (self.src / "hidden.txt").write_text("hidden\n")
        (self.src / ".gitignore").write_text("*.log\n")
        (self.src / "noise.log").write_text("log\n")
        self.assertEqual(
            set(self.outputs(self.finish("W"))), {"src/.gitignore", "src/hidden.txt"}
        )

    def test_violations_are_recorded_never_rejected(self) -> None:
        (self.root / "other").mkdir()
        (self.root / "other/x.txt").write_text("x\n")
        (self.root / "docs/a.md.bak").write_text("bak\n")
        (self.root / "docs/a.md").write_text("allowed\n")
        (self.src / "deep").mkdir()
        (self.src / "deep/x.py").write_text("beneath a directory target\n")
        os.symlink("existing.py", self.src / "link.py")
        (self.src / "special.dat").unlink()
        os.mkfifo(self.src / "special.dat")
        result = self.finish("W")
        self.assertEqual(
            sorted((v["path"], v["reason"]) for v in result.record["scope_violations"]),
            [
                ("docs/a.md.bak", "output is outside the write targets"),
                ("other/x.txt", "output is outside the write targets"),
                ("src/link.py", "output is a symlink"),
                ("src/special.dat", "output is a special file"),
            ],
        )
        self.assertIn("src/deep/x.py", self.outputs(result))
        self.assertNotIn("sha256", self.outputs(result)["src/link.py"])

    def test_a_deletion_outside_the_targets_is_a_violation(self) -> None:
        git(self.root, "rm", "-q", "--cached", "docs/a.md")
        (self.root / "docs/a.md").unlink()
        record = self.finish("W").record
        self.assertEqual(record["outputs"], [{"path": "docs/a.md", "kind": "deletion"}])
        self.assertEqual(record["scope_violations"], [])


class StatusTests(ExecutionCase):
    def setUp(self) -> None:
        super().setUp()
        self.start(
            [
                task("A"),
                task("B", depends_on=["A"]),
                task("C", depends_on=["B"]),
                task("D", scope_result="out_of_scope"),
                task("E"),
            ]
        )

    def test_every_task_state_and_blocking_reason(self) -> None:
        self.claim("A")
        a_result = self.finish("A")
        self.claim("E")
        self.gate_all(
            1,
            {"A": a_result},
            issues=[{"description": "e", "affected_task_ids": ["E"]}],
        )
        tasks = self.status()["tasks"]
        self.assertEqual(
            {
                k: (v["state"], v["eligibility"], v["blocking_reasons"])
                for k, v in tasks.items()
            },
            {
                "A": ("succeeded", "eligible", [ALREADY_CLAIMED]),
                "B": ("ready", "pending", []),
                "C": ("blocked", "pending", ["predecessor is not eligible: B"]),
                "D": ("blocked", "pending", ["task is not in scope"]),
                "E": (
                    "missing",
                    "pending",
                    [ALREADY_CLAIMED, "latest gate lists an issue affecting: E"],
                ),
            },
        )
        self.assertEqual(tasks["D"]["scope_result"], "out_of_scope")
        self.assertEqual(self.status()["ready"], ["B"])

    def test_a_removed_task_is_not_started_and_not_in_head(self) -> None:
        decision, applicability = self.approve("d2")
        self.new_revision(
            2, decision, applicability, [task("A"), task("B", depends_on=["A"])]
        )
        removed = self.status()["tasks"]["E"]
        self.assertEqual(
            (
                removed["in_head"],
                removed["scope_result"],
                removed["state"],
                removed["blocking_reasons"],
            ),
            (False, None, "not_started", [NOT_IN_HEAD]),
        )

    def test_run_level_fields(self) -> None:
        run = self.status()
        self.assertEqual(
            (
                run["awaiting_aggregation"],
                run["awaiting_gate"],
                run["completion_possible"],
                run["closed"],
            ),
            (True, False, False, False),
        )
        self.publish_report(1)
        run = self.status()
        self.assertEqual(
            (run["awaiting_aggregation"], run["awaiting_gate"]), (False, True)
        )
        self.gate_all(1)
        run = self.status()
        self.assertEqual(
            (run["awaiting_aggregation"], run["awaiting_gate"]), (False, False)
        )
        self.claim("A")
        self.assertTrue(self.status()["awaiting_aggregation"])

    def test_completion_possible_before_and_after_the_run_is_completable(self) -> None:
        decision = self.stored("decisions/d1.json")
        completion = {
            "complete": True,
            "reason": "done",
            "decision_set": [{"decision_id": "d1", "decision_digest": decision.digest}],
        }
        results = {}
        for task_id in "AE":
            self.claim(task_id)
            results[task_id] = self.finish(task_id)
        self.gate_all(1, {"A": results["A"]})
        self.claim("B")
        results["B"] = self.finish("B")
        self.gate_all(2, {k: results[k] for k in "AB"})
        self.claim("C")
        results["C"] = self.finish("C")
        # D is out of scope, so it blocks completion until a revision removes it.
        self.gate_all(3, results, completion=completion)
        self.assertFalse(self.status()["completion_possible"])
        approval, applicability = self.approve("d2")
        revision = self.new_revision(
            2,
            approval,
            applicability,
            [
                task("A"),
                task("B", depends_on=["A"]),
                task("C", depends_on=["B"]),
                task("E"),
            ],
        )
        self.assertFalse(self.status()["completion_possible"])
        d2 = self.stored("decisions/d2.json")
        completion["decision_set"].append(
            {"decision_id": "d2", "decision_digest": d2.digest}
        )
        self.complete(4, carry_to=revision, completion=completion)
        self.assertTrue(self.status()["completion_possible"])

    def test_claim_succeeds_exactly_when_status_says_ready(self) -> None:
        self.claim("A")
        a_result = self.finish("A")
        self.gate_all(
            1,
            {"A": a_result},
            issues=[{"description": "e", "affected_task_ids": ["E"]}],
        )
        for task_id in ("A", "B", "C", "D", "E"):
            with self.subTest(task=task_id):
                state = self.status()["tasks"][task_id]
                if state["state"] == "ready":
                    self.assertEqual(self.claim(task_id).record["task_id"], task_id)
                else:
                    with self.assertRaisesRegex(
                        ContractError, f"^{re.escape(state['blocking_reasons'][0])}$"
                    ):
                        self.claim(task_id)

    def test_a_fresh_process_gives_the_same_answer(self) -> None:
        self.claim("A")
        self.finish("A")
        self.publish_report(1)
        self.assertEqual(self.fresh_status(), json.loads(json.dumps(self.status())))


if __name__ == "__main__":
    unittest.main()
