"""Hand-damaged on-disk state fails closed with a stable message (cold restart)."""

from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from typing import Any

from kapisch_core import task_contract
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import MultiTaskCase, gate_task, git, task, write_task


class FailClosedCase(MultiTaskCase):
    def refuses(self, message: str, call: Any, *args: Any, **kwargs: Any) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            call(*args, **kwargs)

    def rewrite(self, relative: str, **changes: Any) -> None:
        path = self.run_dir / relative
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))


class EnvelopeTests(FailClosedCase):
    def validate(self) -> Any:
        return task_contract.validate_run(
            self.root, self.run_ref, source_root=self.root
        )

    def test_each_envelope_defect_is_refused(self) -> None:
        cases = {
            "invalid Run identity": {"run_id": "not-a-run-id"},
            "Run identity and portable reference mismatch": {
                "run_id": "b0000000-0000-4000-8000-000000000002"
            },
            "invalid expanded Run format": {"format": "other"},
            "invalid expanded Run envelope": {"surprise": 1},
            "invalid initial WorkOrder reference": {
                "workorder_ref": f".kapisch/runs/{self.run_id}/workorders/2.json"
            },
        }
        original = (self.run_dir / "run.json").read_text()
        for message, changes in cases.items():
            with self.subTest(message=message):
                self.rewrite("run.json", **changes)
                self.refuses(message, self.validate)
                (self.run_dir / "run.json").write_text(original)
        self.assertTrue(self.validate())


class RecordShapeTests(FailClosedCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])
        self.claim("A")
        self.finish("A")

    def test_a_result_with_an_unknown_status(self) -> None:
        self.rewrite("tasks/A/results/1.json", status="bogus")
        self.refuses("invalid result record: A", self.status)

    def test_a_report_without_a_task_list(self) -> None:
        self.publish_report(1)
        self.rewrite("aggregations/1.json", tasks="nope")
        self.refuses("invalid aggregation report record", self.status)

    def test_a_gate_without_task_and_issue_lists(self) -> None:
        self.publish_report(1)
        self.publish_gate(1, self._accepting_gate_tasks())
        self.rewrite("gates/1.json", issues="nope")
        self.refuses("invalid gate record", self.status)

    def test_a_claim_bound_to_an_unknown_workorder(self) -> None:
        self.rewrite("tasks/A/claims/1.json", workorder_ref="nowhere")
        decision, applicability = self.approve("d2")
        self.refuses(
            "claim binds an unknown WorkOrder",
            self.new_revision,
            2,
            decision,
            applicability,
            [task("A")],
        )


class OutputTests(FailClosedCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([write_task("W", ["src/"]), task("R")])
        (self.root / "src").mkdir()

    def test_a_symlinked_evidence_directory_is_a_violation(self) -> None:
        claim = self.claim("R")
        out = self.root / claim.record["output_ref"].rstrip("/")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.symlink_to(self.root / "docs")
        result = self.finish("R")
        self.assertEqual(result.record["evidence"], [])
        self.assertEqual(
            [v["reason"] for v in result.record["scope_violations"]],
            ["evidence is a symlink"],
        )

    def test_a_workspace_path_that_is_not_utf8_is_refused(self) -> None:
        self.claim("W")
        os.close(os.open(os.fsencode(self.root / "src") + b"/\xff.py", os.O_CREAT))
        self.refuses("workspace path is not valid UTF-8", self.finish, "W")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_an_unreadable_file_is_refused_not_skipped(self) -> None:
        self.claim("W")
        secret = self.root / "src" / "secret.py"
        secret.write_text("x\n")
        secret.chmod(0)
        self.addCleanup(secret.chmod, 0o600)
        self.refuses("cannot read a regular file for hashing", self.finish, "W")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_an_unreadable_evidence_directory_is_refused(self) -> None:
        claim = self.claim("R")
        out = self.root / claim.record["output_ref"]
        (out / "sub").mkdir(parents=True)
        (out / "sub").chmod(0)
        self.addCleanup(Path.chmod, out / "sub", 0o700)
        self.refuses("cannot read a regular file for hashing", self.finish, "R")


class BindingTests(FailClosedCase):
    """Persisted records that assert a binding are checked against what they bind."""

    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B", depends_on=["A"])])

    def test_a_workorder_naming_a_missing_decision_or_applicability(self) -> None:
        original = (self.run_dir / "workorders/1.json").read_text()
        for field, message in (
            ("decision_digest", "decision reference is missing or stale"),
            (
                "applicability_digest",
                "decision applicability is missing, stale, or not applicable",
            ),
        ):
            with self.subTest(field=field):
                self.rewrite("workorders/1.json", **{field: "0" * 64})
                with self.assertRaises(ContractError):
                    self.status()
                with self.assertRaises(ContractError):
                    self.claim("A")
                (self.run_dir / "workorders/1.json").write_text(original)
        self.assertTrue(self.claim("A"))

    def test_a_result_must_name_its_own_task_attempt_and_claim(self) -> None:
        self.claim("A")
        self.finish("A")
        original = (self.run_dir / "tasks/A/results/1.json").read_text()
        for field in ("task_id", "attempt_id", "claim_digest", "claim_ref", "run_id"):
            with self.subTest(field=field):
                self.rewrite("tasks/A/results/1.json", **{field: "x"})
                self.refuses("invalid result record: A", self.status)
                (self.run_dir / "tasks/A/results/1.json").write_text(original)
        self.assertTrue(self.status())

    def test_a_gate_must_bind_its_report_and_the_persisted_result(self) -> None:
        self.claim("A")
        result = self.finish("A")
        self.publish_report(1)
        self.publish_gate(
            1, [gate_task("A", "eligible", result), gate_task("B", "pending")]
        )
        original = (self.run_dir / "gates/1.json").read_text()
        tasks = [
            {**gate_task("A", "eligible", result), "accepted_result_digest": "0" * 64},
            gate_task("B", "pending"),
        ]
        broken = {
            "report_digest": "0" * 64,
            "report_ref": "nowhere",
            "tasks": tasks,
            "issues": [{"description": "d", "affected_task_ids": [["A"]]}],
        }
        for field, value in broken.items():
            with self.subTest(field=field):
                self.rewrite("gates/1.json", **{field: value})
                self.refuses("invalid gate record", self.status)
                self.refuses("invalid gate record", self.claim, "B")
                (self.run_dir / "gates/1.json").write_text(original)
        self.rewrite("gates/1.json", tasks=[{"eligibility": "pending", "reason": "x"}])
        self.refuses("invalid gate record", self.status)

    def test_an_eligible_gate_entry_without_a_result_fails_closed(self) -> None:
        self.claim("A")
        result = self.finish("A")
        self.publish_report(1)
        self.publish_gate(
            1, [gate_task("A", "eligible", result), gate_task("B", "pending")]
        )
        (self.run_dir / "tasks/A/results/1.json").unlink()
        self.refuses("invalid aggregation report record", self.status)

    def test_a_workorder_the_decision_does_not_authorize(self) -> None:
        self.rewrite("workorders/1.json", subject="something else")
        self.refuses("work order is not authorized", self.status)
        self.refuses("work order is not authorized", self.claim, "A")

    def test_a_gate_cannot_accept_a_failed_task_or_one_with_violations(self) -> None:
        self.claim("A")
        failed = self.finish("A", "failed")
        self.publish_report(1)
        self.publish_gate(1, [gate_task("A", "ineligible"), gate_task("B", "pending")])
        accepted = [gate_task("A", "eligible", failed), gate_task("B", "pending")]
        self.rewrite("gates/1.json", tasks=accepted)
        self.refuses("invalid gate record", self.claim, "B")

    def test_a_gate_cannot_accept_a_result_with_scope_violations(self) -> None:
        claim = self.claim("A")
        out = self.root / claim.record["output_ref"]
        out.mkdir(parents=True)
        (out / "bad name.txt").write_text("x\n")
        result = self.finish("A")
        self.assertTrue(result.record["scope_violations"])
        self.publish_report(1)
        self.publish_gate(1, [gate_task("A", "ineligible"), gate_task("B", "pending")])
        accepted = [gate_task("A", "eligible", result), gate_task("B", "pending")]
        self.rewrite("gates/1.json", tasks=accepted)
        self.refuses("invalid gate record", self.claim, "B")

    def test_a_result_without_evidence_or_violation_lists(self) -> None:
        self.claim("A")
        self.finish("A")
        original = (self.run_dir / "tasks/A/results/1.json").read_text()
        for field in ("evidence", "scope_violations"):
            with self.subTest(field=field):
                self.rewrite("tasks/A/results/1.json", **{field: None})
                self.refuses("invalid result record: A", self.status)
                (self.run_dir / "tasks/A/results/1.json").write_text(original)

    def test_a_report_entry_without_a_task_id(self) -> None:
        self.publish_report(1)
        self.rewrite("aggregations/1.json", tasks=[{"status": "missing"}])
        self.refuses("invalid aggregation report record", self.status)


class StagedAndLayoutTests(FailClosedCase):
    def test_a_staged_then_restored_change_refuses_a_write_claim(self) -> None:
        self.start([write_task("W", ["src/"])])
        target = self.root / "other.txt"
        target.write_text("base\n")
        git(self.root, "add", "other.txt")
        git(self.root, "commit", "-qm", "other")
        original = target.read_text()
        target.write_text(original + "changed\n")
        git(self.root, "add", str(target))
        target.write_text(original)
        self.refuses("workspace has uncommitted changes", self.claim, "W")
        self.assertFalse((self.run_dir / "tasks/W/claims/1.json").exists())

    def test_a_non_string_attempt_status_is_a_contract_error(self) -> None:
        self.start([task("A")])
        self.claim("A")
        for status in ([], {}, 1, None):
            with self.subTest(status=status):
                self.refuses(
                    "invalid attempt report",
                    self.finish,
                    "A",
                    status,
                )
        self.assertFalse((self.run_dir / "tasks/A/results/1.json").exists())

    def test_empty_unknown_task_directories_do_not_block_completion(self) -> None:
        self.start([task("A")])
        (self.run_dir / "tasks/ghost/claims").mkdir(parents=True)
        (self.run_dir / "tasks/ghost/results").mkdir()
        outcome = self.close_run()
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)

    def test_an_unknown_task_with_a_claim_still_fails_closed(self) -> None:
        self.start([task("A")])
        self.finish_all()
        self.complete(2)
        ghost = self.run_dir / "tasks/ghost/claims"
        ghost.mkdir(parents=True)
        (ghost / "1.json").write_text("{}")
        with self.assertRaises(ContractError):
            self.api("publish_multi_task_outcome")

    def test_symlinks_and_strays_in_the_run_directory_are_refused(self) -> None:
        self.start([task("A")])
        link = self.run_dir / "workorders/.1.json.0123456789abcdef01234567.tmp"
        link.symlink_to(self.run_dir / "run.json")
        with self.assertRaises(ContractError):
            self.status()
        link.unlink()
        (self.run_dir / "stray.json").write_text("{}")
        self.refuses("unexpected entry in Run directory: /stray.json", self.status)
        (self.run_dir / "stray.json").unlink()
        self.assertTrue(self.status())

    def test_special_files_named_like_scratch_are_refused(self) -> None:
        self.start([task("A")])
        fifo = self.run_dir / "workorders/.1.json.0123456789abcdef01234567.tmp"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ContractError, "unexpected entry"):
            self.status()

    def test_a_closed_run_reports_closed_before_layout_problems(self) -> None:
        self.start([task("A")])
        self.close_run()
        (self.run_dir / "stray.json").write_text("{}")
        self.refuses("Run is closed by an Outcome", self.new_decision, "d9")
        self.refuses(
            "Run is closed by an Outcome", self.api, "publish_multi_task_outcome"
        )

    def test_a_symlinked_envelope_or_outcome_is_refused(self) -> None:
        self.start([task("A")])
        outcome = self.close_run()
        moved = self.scratch / "outcome.real"
        (self.run_dir / "outcome.json").rename(moved)
        (self.run_dir / "outcome.json").symlink_to(moved)
        with self.assertRaises(ContractError):
            task_contract.validate_outcome(
                self.root, self.run_ref, source_root=self.root, capabilities={}
            )
        (self.run_dir / "outcome.json").unlink()
        moved.rename(self.run_dir / "outcome.json")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        envelope = self.run_dir / "run.json"
        moved = self.scratch / "run.real"
        envelope.rename(moved)
        envelope.symlink_to(moved)
        with self.assertRaises(ContractError):
            task_contract.validate_run(self.root, self.run_ref, source_root=self.root)


if __name__ == "__main__":
    unittest.main()
