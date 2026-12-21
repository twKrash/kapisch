"""The recovery view of ``multi_task_status``: per task ``retry_eligible``,
``retry_blocker`` and ``next_action``, first matching row of the design's table.

Every "not eligible" row also checks that ``retry_task`` refuses and writes nothing,
so the view never says no where admission would say yes.
"""

from __future__ import annotations

import hashlib
import unittest
from typing import Any

from kapisch_core._multi_task_carry_forward import reuse_assessment as reuse_state
from kapisch_core._multi_task_records import History
from kapisch_core._multi_task_store import Attempt, Stored, TaskRecords
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import gate_task, git, reuse_assessment, task, write_task
from test_multi_task_retry import DependentBase, RetryBase, RetryCase

OTHERS = [task("B"), write_task("W", ["out.txt"])]
NOT_ELIGIBLE = "predecessor is not eligible: P"
NOT_REUSED = "predecessor result needs a current reuse assessment: P"
RUN_WIDE = "latest gate lists a run-wide issue"


class RecoveryBase(RetryBase):
    def revise(self, tasks: list[dict[str, Any]], number: int = 2) -> Any:
        decision, applicability = self.approve(f"d{number}")
        return self.new_revision(number, decision, applicability, tasks)

    def view(self, task_id: str = "A") -> tuple[Any, ...]:
        entry = self.status()["tasks"][task_id]
        return (entry["retry_eligible"], entry["retry_blocker"], entry["next_action"])

    def expect(
        self, task_id: str, eligible: bool, blocker: Any = None, action: Any = None
    ) -> None:
        self.assertEqual(self.view(task_id), (eligible, blocker, action))
        if not eligible:
            before = self.files()
            with self.assertRaises(ContractError):
                self.retry(task_id)
            self.assertEqual(self.files(), before)


class RecoveryTests(RetryCase, RecoveryBase):
    """A failed once; B and W (a write task) unclaimed."""

    def test_a_failed_attempt_is_eligible_and_the_retry_is_admitted(self) -> None:
        self.expect("A", True, None, "retry_task")
        self.retry()

    def test_an_interrupted_attempt_is_eligible(self) -> None:
        self.claim("B")
        self.finish("B", "interrupted")
        self.expect("B", True, None, "retry_task")
        self.retry("B")

    def test_a_task_without_a_claim_is_not_a_retry(self) -> None:
        self.expect("B", False)
        self.assertIn("B", self.status()["ready"])

    def test_a_removed_task_without_a_claim_is_not_a_retry(self) -> None:
        self.revise([task("A"), write_task("W", ["out.txt"])])
        self.expect("B", False)

    def test_an_open_claim_waits_for_the_adapter_result_even_when_removed(self) -> None:
        self.claim("B")
        self.expect("B", False, "open_claim", "adapter_result")
        self.revise([task("A"), write_task("W", ["out.txt"])])
        self.expect("B", False, "open_claim", "adapter_result")

    def test_a_removed_task_with_a_result_is_removed(self) -> None:
        self.revise(OTHERS)
        self.expect("A", False, "removed")

    def test_a_succeeded_attempt_is_not_retryable(self) -> None:
        self.claim("B")
        self.finish("B")
        self.expect("B", False, "not_retryable")

    def test_a_cancelled_attempt_needs_a_replacement_task(self) -> None:
        self.claim("B")
        self.finish("B", "cancelled")
        self.expect("B", False, "cancelled", "replace_task")

    def test_three_claims_exhaust_the_budget(self) -> None:
        self.fail_again()
        self.expect("A", True, None, "retry_task")
        self.fail_again()
        self.expect("A", False, "exhausted", "remove_task")

    def test_a_cancelled_third_attempt_reports_cancelled_not_exhausted(self) -> None:
        self.fail_again()
        self.fail_again("A", "cancelled")
        self.expect("A", False, "cancelled", "replace_task")

    def test_a_superseded_decision_needs_reassessment_or_a_new_decision(self) -> None:
        # Scope cannot be the cause for a claimed task: its entry is frozen in scope.
        first = self.stored("decisions/d1.json")
        edge = {
            "decision_id": "d1",
            "decision_ref": first.ref,
            "decision_digest": first.digest,
        }
        self.new_decision("d2", supersedes=[edge])
        self.expect("A", False, "authority", "reassess_or_decide")

    def test_a_changed_governing_digest_needs_a_replacement_task(self) -> None:
        raw = b"revised requirements\n"
        (self.root / "docs/spec.md").write_bytes(raw)
        git(self.root, "commit", "-qam", "change requirements")
        self.inputs = [
            {"ref": "docs/spec.md", "digest": hashlib.sha256(raw).hexdigest()}
        ]
        self.revise([task("A"), *OTHERS])
        self.expect("A", False, "inputs_changed", "replace_task")

    def test_a_run_wide_gate_issue_is_the_blocker(self) -> None:
        self.publish_report(1)
        pending = [gate_task(t, "pending") for t in ("A", "B", "W")]
        self.publish_gate(1, pending, issues=[{"description": "x", "run_wide": True}])
        self.expect("A", False, RUN_WIDE)


class AssessmentRecoveryTests(RetryCase, RecoveryBase):
    """Changed authority: the checkpoint needs a current compatible assessment."""

    def setUp(self) -> None:
        super().setUp()
        self.head = self.revise([task("A"), *OTHERS])

    def gate(self, number: int, verdict: str | None = None) -> None:
        self.publish_report(number)
        entry = gate_task("A", "ineligible")
        if verdict is not None:
            failed = self.stored("tasks/A/results/1.json")
            entry["carry_forward"] = {
                "purpose": "retry_checkpoint",
                "verdict": verdict,
                "reason": "Checkpoint assessed.",
                "source_result_ref": failed.ref,
                "source_result_digest": failed.digest,
                "target_workorder_ref": self.head.ref,
                "target_workorder_digest": self.head.digest,
            }
        self.publish_gate(
            number, [entry, gate_task("B", "pending"), gate_task("W", "pending")]
        )

    def test_the_whole_assessment_sequence(self) -> None:
        self.expect("A", False, "assessment", "publish_report_and_gate")
        self.publish_report(1)
        self.expect("A", False, "assessment", "publish_gate")
        self.publish_gate(1, [gate_task(t, "pending") for t in ("A", "B", "W")])
        self.expect("A", False, "assessment", "publish_report_and_gate")
        self.gate(2, "incompatible")
        self.expect("A", False, "assessment", "replace_task")
        self.gate(3, "compatible")
        self.expect("A", True, None, "retry_task")
        self.retry()


class DependencyRecoveryTests(DependentBase, RecoveryBase):
    """The same distinction applies to a dependency's historical success."""

    def test_an_unassessed_dependency_reuse_is_the_blocker(self) -> None:
        self.expect("D", False, NOT_REUSED, "publish_report_and_gate")
        self.gate(dependency="pending", checkpoint=True)
        self.expect("D", False, NOT_ELIGIBLE, "publish_report_and_gate")

    def test_a_pending_dependency_with_a_compatible_assessment_has_no_action(
        self,
    ) -> None:
        self.publish_report(2)
        entry = gate_task("P", "pending")
        entry["carry_forward"] = reuse_assessment(self.good, self.head)
        self.publish_gate(2, [entry, gate_task("D", "ineligible")])
        self.expect("D", False, NOT_ELIGIBLE)

    def test_a_current_ungated_report_asks_for_a_gate(self) -> None:
        self.publish_report(2)
        self.expect("D", False, NOT_REUSED, "publish_gate")

    def test_the_checkpoint_assessment_is_judged_after_the_dependency(self) -> None:
        self.gate(dependency="eligible", checkpoint=False)
        self.expect("D", False, "assessment", "publish_report_and_gate")
        self.gate(
            dependency="eligible", checkpoint=True, number=3, verdict="incompatible"
        )
        self.expect("D", False, "assessment", "replace_task")
        self.gate(dependency="eligible", checkpoint=True, number=4)
        self.expect("D", True, None, "retry_task")
        self.retry("D")

    def reject_reuse(self, number: int, target: Any) -> None:
        self.publish_report(number)
        rejected = gate_task("P", "ineligible")
        rejected["carry_forward"] = {
            **reuse_assessment(self.good, target),
            "verdict": "incompatible",
        }
        self.publish_gate(number, [rejected, gate_task("D", "ineligible")])

    def test_a_rejected_dependency_reuse_needs_a_replacement_task(self) -> None:
        self.reject_reuse(2, self.head)
        self.expect("D", False, NOT_ELIGIBLE, "replace_task")

    def test_a_rejection_aimed_at_an_older_head_is_stale(self) -> None:
        self.reject_reuse(2, self.head)
        self.revise([task("P"), task("D", depends_on=["P"])], number=3)
        self.expect("D", False, NOT_ELIGIBLE, "publish_report_and_gate")


class ReuseAssessmentTests(unittest.TestCase):
    """A dependency with no claim or no result has no reuse verdict."""

    def state(self, tasks: dict[str, TaskRecords]) -> str | None:
        history = History(revisions=[], applicability=[], decisions={}, tasks=tasks)
        incompatible = {
            "carry_forward": {"purpose": "reuse_result", "verdict": "incompatible"}
        }
        return reuse_state(history, {"P": incompatible}, ["P"], Stored("w", "d", {}))

    def test_a_dependency_without_a_claim_has_no_verdict(self) -> None:
        self.assertIsNone(self.state({}))

    def test_a_dependency_with_an_open_claim_has_no_verdict(self) -> None:
        open_claim = TaskRecords((Attempt(Stored("c", "d", {})),))
        self.assertIsNone(self.state({"P": open_claim}))


class ClosedRunRecoveryTests(RecoveryBase):
    def test_every_task_of_a_closed_run_is_closed(self) -> None:
        self.start([task("A")])
        self.close_run()
        self.expect("A", False, "closed")


if __name__ == "__main__":
    unittest.main()
