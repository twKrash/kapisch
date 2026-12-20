"""Conformance cases the full WS-5 review marked blocking.

Each case ends with a persisted-byte comparison and a fresh-process check where
the design asks for cold reconstruction.
"""

from __future__ import annotations

import json
import unittest
from dataclasses import dataclass
from typing import Any

from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    CAPABILITIES,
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


@dataclass(frozen=True)
class AdapterObservation:
    launched: bool
    stop_intent: bool
    terminal_evidence: bool


class PortableAdapterFixture:
    """Deterministic test adapter for E20 stop classification; no production lifecycle."""

    @staticmethod
    def classify(observation: AdapterObservation) -> dict[str, Any] | None:
        if not observation.launched:
            return {
                "status": "cancelled",
                "worker_invoked": False,
                "reason": "cancelled before launch",
            }
        if observation.stop_intent:
            return {
                "status": "cancelled",
                "worker_invoked": True,
                "reason": "operator stop intent",
            }
        if observation.terminal_evidence:
            return {
                "status": "interrupted",
                "worker_invoked": True,
                "reason": "supported interruption",
            }
        return None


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
    """E20: portable adapter stop-classification fixtures.

    These fixtures stand in for the portable adapter's terminal classification;
    the kernel records what the adapter reports and enforces retryability. No
    production worker lifecycle, provisioning or workspace authentication exists.
    """

    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])

    def adapter_result(self, observation: AdapterObservation) -> Any:
        report = PortableAdapterFixture.classify(observation)
        if report is None:
            return None
        return self.finish("A", **report)

    def test_ordinary_interruption_is_recorded_as_interrupted(self) -> None:
        self.claim("A")
        self.adapter_result(
            AdapterObservation(launched=True, stop_intent=False, terminal_evidence=True)
        )
        persisted = self.stored("tasks/A/results/1.json").record
        self.assertEqual(persisted["status"], "interrupted")
        self.assertTrue(persisted["worker_invoked"])
        self.assertEqual(self.view("A"), (True, None, "retry_task"))
        claim = self.retry()
        self.assertEqual(claim.record["attempt_seq"], 2)

    def test_operator_stop_then_disappearance_is_cancelled_never_interrupted(
        self,
    ) -> None:
        self.claim("A")
        self.adapter_result(
            AdapterObservation(launched=True, stop_intent=True, terminal_evidence=False)
        )
        persisted = self.stored("tasks/A/results/1.json").record
        self.assertEqual(persisted["status"], "cancelled")
        self.assertNotEqual(persisted["status"], "interrupted")
        self.assertTrue(persisted["worker_invoked"])
        self.assertEqual(self.view("A"), (False, "cancelled", "replace_task"))
        self.refuses("attempt is not retryable: A")

    def test_cancellation_without_launch_on_retry_is_not_retryable(self) -> None:
        self.claim("A")
        self.finish("A", "interrupted")
        self.retry()
        result = self.adapter_result(
            AdapterObservation(
                launched=False, stop_intent=False, terminal_evidence=False
            )
        )
        self.assertEqual(result.record["attempt_seq"], 2)
        persisted = self.stored("tasks/A/results/2.json")
        self.assertEqual(persisted.record["status"], "cancelled")
        self.assertFalse(persisted.record["worker_invoked"])
        self.assertEqual(self.view("A"), (False, "cancelled", "replace_task"))
        self.refuses("attempt is not retryable: A")

    def test_unresolved_vanished_worker_leaves_claim_open(self) -> None:
        claim = self.claim("A")
        result = self.adapter_result(
            AdapterObservation(
                launched=True, stop_intent=False, terminal_evidence=False
            )
        )
        self.assertIsNone(result)
        self.assertFalse((self.run_dir / "tasks/A/results/1.json").exists())
        self.assertEqual(self.view("A"), (False, "open_claim", "adapter_result"))
        head = self.stored("workorders/1.json")
        before = self.files()
        with self.assertRaisesRegex(ContractError, "^claim has no result: A$"):
            self.api(
                "retry_task",
                "A",
                workspace_id="ws-1",
                capabilities=CAPABILITIES,
                expected_workorder_ref=head.ref,
                expected_workorder_digest=head.digest,
                expected_result_ref="tasks/A/results/1.json",
                expected_result_digest="0" * 64,
            )
        self.assertEqual(self.files(), before)
        self.assertEqual(self.stored("tasks/A/claims/1.json").digest, claim.digest)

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
