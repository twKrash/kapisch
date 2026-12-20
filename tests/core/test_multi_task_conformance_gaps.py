"""Conformance cases the full WS-5 review marked blocking.

Each case ends with a persisted-byte comparison and a fresh-process check where
the design asks for cold reconstruction.
"""

from __future__ import annotations

import json
import unittest

from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    gate_task,
    git,
    task,
    write_json,
)
from test_multi_task_recovery import RecoveryBase
from test_multi_task_retry import RetryBase, RetryCase

SCRATCH = ".1.json.0123456789abcdef01234567.tmp"
NO_RESULT = "claim has no result: A"
REASSESS = "current governing inputs require reassessment"
MISSING_OBJECT = "cannot validate current Git inputs"
STALE_HEAD = "expected WorkOrder does not match the head"
UNASSESSED = "retry needs a current checkpoint assessment"
NOT_ELIGIBLE_P = "predecessor is not eligible: P"
OCCUPIED = "workspace is occupied by an open claim"


class CrashAndLostResponseTests(RetryCase, RecoveryBase):
    """E11: crash residue between records and a lost retry response."""

    def test_residue_after_a_claim_does_not_block_the_rest_of_the_retry(self) -> None:
        for directory in ("claims", "results", "outputs"):
            path = self.run_dir / "tasks" / "A" / directory
            path.mkdir(parents=True, exist_ok=True)
            (path / SCRATCH).write_text("crash residue")
        before = self.files()
        self.assertEqual(self.fresh_status(), self.status())
        self.finish("A", "failed")
        claim = self.retry()
        self.assertEqual(claim.record["attempt_seq"], 2)
        self.finish("A", "succeeded")
        for task_id in ("B", "W"):
            self.claim(task_id, f"ws-{task_id}")
            self.finish(task_id, workspace_id=f"ws-{task_id}")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        self.assertTrue((self.run_dir / "tasks/A/claims/2.json").exists())
        self.assertNotEqual(self.files(), before)

    def test_a_lost_retry_response_is_discovered_not_regenerated(self) -> None:
        claim = self.retry()
        self.assertEqual(self.fresh_status(), self.status())
        discovered = self.stored("tasks/A/claims/2.json")
        self.assertEqual((claim.ref, claim.digest), (discovered.ref, discovered.digest))
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{NO_RESULT}$"):
            self.retry()
        self.assertEqual(self.files(), before)
        self.assertFalse((self.run_dir / "tasks/A/claims/3.json").exists())
        self.finish("A", "succeeded")
        self.assertEqual(self.fresh_status(), self.status())


class CheckpointEdgeTests(RetryCase, RecoveryBase):
    """E5 and E23: stale staged input, missing object, outdated assessment target."""

    def test_a_stale_staged_governing_input_is_refused(self) -> None:
        spec = self.root / "docs/spec.md"
        original = spec.read_bytes()
        spec.write_text("staged change\n")
        git(self.root, "add", "docs/spec.md")
        spec.write_bytes(original)  # worktree matches, the index does not
        self.refuses(REASSESS)
        self.assertEqual(self.fresh_status(), self.status())

    def test_a_missing_governing_object_fails_closed(self) -> None:
        blob = git(self.root, "rev-parse", "HEAD:docs/spec.md")
        object_path = self.root / ".git" / "objects" / blob[:2] / blob[2:]
        self.assertTrue(object_path.exists())
        object_path.unlink()
        self.refuses(MISSING_OBJECT)
        self.assertFalse((self.run_dir / "tasks/A/claims/2.json").exists())

    def test_an_outdated_checkpoint_target_needs_a_new_assessment(self) -> None:
        head1 = self.stored("workorders/1.json")
        self.publish_report(1)
        assessed = gate_task("A", "ineligible")
        assessed["carry_forward"] = {
            "purpose": "retry_checkpoint",
            "verdict": "compatible",
            "reason": "Checkpoint assessed for revision 1.",
            "source_result_ref": self.stored("tasks/A/results/1.json").ref,
            "source_result_digest": self.stored("tasks/A/results/1.json").digest,
            "target_workorder_ref": head1.ref,
            "target_workorder_digest": head1.digest,
        }
        self.publish_gate(
            1,
            [assessed, gate_task("B", "pending"), gate_task("W", "pending")],
        )
        self.revise([task("A"), task("B"), task("W")])
        self.expect("A", False, "assessment", "publish_report_and_gate")
        self.refuses(UNASSESSED)


class ClosedRestartTests(RetryBase):
    """E8: a malformed predecessor is refused when reading a closed Outcome."""

    def test_an_invalid_predecessor_claim_fails_a_closed_restart(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A", "failed")
        self.retry()
        self.finish("A", "succeeded")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        path = self.run_dir / "tasks/A/claims/1.json"
        original = path.read_text()
        base = json.loads(original)
        variants = (
            None,
            {"status": "unsupported", "reason": "adapter"},
            {"status": "supported", "reason": " "},
        )
        for declaration in variants:
            with self.subTest(declaration=declaration):
                record = json.loads(original)
                capabilities = dict(base["capabilities"])
                if declaration is None:
                    capabilities.pop("local_execution_only")
                else:
                    capabilities["local_execution_only"] = declaration
                record["capabilities"] = capabilities
                write_json(path, record)
                with self.assertRaisesRegex(ContractError, "^invalid claim record: A$"):
                    self.status()
                for expression in (
                    "multi_task.multi_task_status(root, run_ref, source_root=root)",
                    "task_contract.validate_outcome(root, run_ref, source_root=root,"
                    " capabilities={})",
                ):
                    self.assertTrue(
                        self.fresh_failure(expression)
                        .strip()
                        .endswith("ContractError: invalid claim record: A")
                    )
                path.write_text(original)


class TransitionTests(RetryBase):
    """E10: a claimed dependent keeps its binding while a new one is refused."""

    def setUp(self) -> None:
        super().setUp()
        self.start(
            [task("P"), task("D1", depends_on=["P"]), task("D2", depends_on=["P"])]
        )
        self.claim("P")
        self.p = self.finish("P")
        self.publish_report(1)
        self.publish_gate(
            1,
            [
                gate_task("P", "eligible", self.p),
                gate_task("D1", "pending"),
                gate_task("D2", "pending"),
            ],
        )
        self.d1 = self.claim("D1")

    def claim_refused(self, message: str, task_id: str) -> None:
        before = self.files()
        with self.assertRaisesRegex(
            ContractError, f"^{__import__('re').escape(message)}$"
        ):
            self.claim(task_id)
        self.assertEqual(self.files(), before)

    def test_supersession_keeps_the_claimed_dependent_and_refuses_a_new_one(
        self,
    ) -> None:
        first = self.stored("decisions/d1.json")
        edge = {
            "decision_id": "d1",
            "decision_ref": first.ref,
            "decision_digest": first.digest,
        }
        self.new_decision("d2", supersedes=[edge])
        self.claim_refused("decision is superseded: d1", "D2")
        self.assertEqual(
            self.stored("tasks/D1/claims/1.json").record["workorder_ref"],
            self.d1.record["workorder_ref"],
        )
        self.assertEqual(self.finish("D1").record["status"], "succeeded")

    def test_gate_withdrawal_keeps_the_claimed_dependent_and_refuses_a_new_one(
        self,
    ) -> None:
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                gate_task("P", "ineligible"),
                gate_task("D1", "pending"),
                gate_task("D2", "pending"),
            ],
        )
        self.claim_refused(NOT_ELIGIBLE_P, "D2")
        self.assertEqual(
            self.stored("tasks/D1/claims/1.json").record["gate_ref"],
            self.d1.record["gate_ref"],
        )
        self.assertEqual(self.finish("D1").record["status"], "succeeded")
        self.assertEqual(self.fresh_status(), self.status())


class AdapterFactTests(RecoveryBase):
    """E20: adapter terminal facts and scope evidence stay attached to the attempt."""

    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])

    def test_interrupted_is_retryable_and_cancelled_without_launch_is_not(self) -> None:
        self.claim("A")
        self.finish("A", "interrupted")
        self.expect("A", True, None, "retry_task")
        self.retry()
        self.finish("A", "cancelled", worker_invoked=False)
        result = self.stored("tasks/A/results/2.json").record
        self.assertFalse(result["worker_invoked"])
        self.expect("A", False, "cancelled", "replace_task")

    def test_a_retry_does_not_publish_another_decision(self) -> None:
        self.claim("A")
        self.finish("A", "failed")
        decisions = sorted(
            path.name for path in (self.run_dir / "decisions").glob("*.json")
        )
        self.retry()
        self.assertEqual(
            sorted(path.name for path in (self.run_dir / "decisions").glob("*.json")),
            decisions,
        )


if __name__ == "__main__":
    unittest.main()
