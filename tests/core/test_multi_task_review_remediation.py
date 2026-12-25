"""Human-directed retries of review-rejected results, and their replay."""

from __future__ import annotations

import unittest
from typing import Any

from kapisch_core._task_artifacts import ContractError
from multi_task_fixtures import git, task, write_json, write_task
from multi_task_review_fixtures import (
    binding,
    citation,
    requirement,
    reviewed_entry,
)
from review_report_fixtures import finding
from test_multi_task_review_flow import LENS, OTHER, FlowCase

DIRECTION_REQUIRED = f"review remediation direction is required: a: {LENS}"
DEPENDENT_CLAIMED = "a dependent of the rejected result is already claimed: a"
NOT_RETRYABLE = "attempt is not retryable: a"


class FixCase(FlowCase):
    def rejected(self, **fields: Any) -> tuple[Any, Any, Any]:
        """``a``'s result, a failing review of it and the direction to fix it."""
        result = self.run_task("a")
        report = self.review(result, verdict="fail", **fields)
        return result, report, self.direction("r1", "review_remediation", report, LENS)

    def fix(self, result: Any, report: Any, decision: Any, **fields: Any) -> Any:
        fields.setdefault("workspace_id", "ws-a")
        return self.retry_reviewed("a", result, report, decision, **fields)

    def claims(self, task_id: str = "a") -> int:
        return len(list((self.run_dir / "tasks" / task_id / "claims").glob("*.json")))

    def refused(self, message: str, call: Any, *args: Any, **fields: Any) -> None:
        before = self.claims()
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            call(*args, **fields)
        self.assertEqual(self.claims(), before)


class AdmissionTests(FixCase):
    def setUp(self) -> None:
        super().setUp()
        self.reviewed_graph()

    def test_succeeded_retry_requires_exact_nonpass_and_human_direction(self) -> None:
        result, report, direction = self.rejected()
        original = self.stored("tasks/a/claims/1.json").record
        self.refused(NOT_RETRYABLE, self.retry, "a", result, workspace_id="ws-a")
        fix = self.fix(result, report, direction)
        self.assertEqual(fix.record["retry_of"], binding(result))
        self.assertEqual(
            fix.record["review_remediation"],
            {
                "lens": LENS,
                "report": binding(report),
                "decision": binding(direction),
            },
        )
        self.assertEqual(fix.record["review_seq"], 1)
        self.assertNotEqual(fix.record["attempt_id"], original["attempt_id"])
        self.assertNotEqual(fix.record["output_ref"], original["output_ref"])
        self.assertEqual(fix.record["base_commit"], original["base_commit"])
        self.assert_cold_boundary()

    def test_an_unreviewed_task_cannot_be_remediated(self) -> None:
        _, report, direction = self.rejected()
        other = self.run_task("d")
        self.refused(
            f"review remediation direction is required: d: {LENS}",
            self.retry_reviewed,
            "d",
            other,
            report,
            direction,
            workspace_id="ws-d",
        )

    def test_a_fix_of_an_accepted_result_blocks_the_unclaimed_dependent(
        self,
    ) -> None:
        result = self.run_task("a")
        failed = self.review(result, verdict="fail")
        passed = self.review(result)
        override = self.direction(
            "r1",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="fixed",
        )
        self.gate("a", cited=(citation(LENS, passed, override=override),))
        direction = self.direction("r2", "review_remediation", failed, LENS)
        self.fix(result, failed, direction)
        missing = f"required review is missing: a: {LENS}"
        self.assertIn(missing, self.reasons("b"))

    def test_remediation_cannot_use_another_binding_or_superseded_decision(
        self,
    ) -> None:
        result, report, direction = self.rejected()
        passing = self.review(result)
        record = self.direction_record("r2", "review_remediation", report, LENS)
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": direction.ref,
                "decision_digest": direction.digest,
            }
        ]
        replacement = self.api("publish_multi_task_decision", record)
        for name, args, lens in (
            ("superseded", (report, direction), LENS),
            ("passing report", (passing, replacement), LENS),
            ("unrequired lens", (report, replacement), OTHER),
            ("not a remediation decision", (report, self.decision), LENS),
        ):
            with self.subTest(name):
                self.refused(
                    f"review remediation direction is required: a: {lens}",
                    self.fix,
                    result,
                    *args,
                    lens=lens,
                )
        self.refused(
            "invalid review decision",
            self.retry,
            "a",
            result,
            workspace_id="ws-a",
            review_remediation={"lens": LENS, "report": binding(report)},
        )
        self.fix(result, report, replacement)

    def test_direction_covers_only_its_report_and_the_result_it_reviewed(
        self,
    ) -> None:
        result, report, direction = self.rejected()
        other = self.review(result, verdict="fail")
        self.refused(DIRECTION_REQUIRED, self.fix, result, other, direction)
        unrequired = self.review(result, lens=OTHER, verdict="fail")
        also = self.direction("r2", "review_remediation", unrequired, OTHER)
        self.refused(
            f"review remediation direction is required: a: {OTHER}",
            self.fix,
            result,
            unrequired,
            also,
            lens=OTHER,
        )
        self.fix(result, report, direction)
        fixed = self.finish("a", workspace_id="ws-a")
        self.refused(DIRECTION_REQUIRED, self.fix, fixed, report, direction)

    def test_replay_rejects_a_direction_on_a_retry_of_an_interrupted_attempt(
        self,
    ) -> None:
        result, report, direction = self.rejected()
        self.fix(result, report, direction)
        interrupted = self.finish("a", "interrupted", workspace_id="ws-a")
        rejected = self.review(interrupted, verdict="fail")
        again = self.direction("r2", "review_remediation", rejected, LENS)
        third = self.retry("a", interrupted, workspace_id="ws-a")
        self.rewrite(
            "tasks/a/claims/3.json",
            review_remediation={
                "lens": LENS,
                "report": binding(rejected),
                "decision": binding(again),
            },
        )
        self.assertNotIn("review_remediation", third.record)
        self.assert_refused(NOT_RETRYABLE)

    def test_fix_of_a_nonpass_is_admitted_despite_a_later_pass(self) -> None:
        result, report, direction = self.rejected()
        self.review(result)
        self.assertEqual(self.fix(result, report, direction).record["review_seq"], 2)

    def test_remediation_is_forbidden_after_a_failed_or_cancelled_claim(self) -> None:
        self.claim("a", "ws-a")
        failed = self.finish("a", "failed", workspace_id="ws-a")
        fake = {"lens": LENS, "report": binding(failed), "decision": binding(failed)}
        self.refused(
            "invalid review decision: a",
            self.retry,
            "a",
            failed,
            workspace_id="ws-a",
            review_remediation=fake,
        )
        self.retry("a", failed, workspace_id="ws-a")
        cancelled = self.finish("a", "cancelled", workspace_id="ws-a")
        self.refused(
            NOT_RETRYABLE,
            self.retry,
            "a",
            cancelled,
            workspace_id="ws-a",
            review_remediation=fake,
        )

    def test_claimed_dependent_refuses_the_fix_even_after_its_removal(self) -> None:
        self.accept_a()
        self.run_task("b")
        report = self.fail_a()
        direction = self.direction("r1", "review_remediation", report, LENS)
        result = self.results["a"]
        self.refused(DEPENDENT_CLAIMED, self.fix, result, report, direction)
        state = self.status()["tasks"]["a"]
        self.assertEqual(
            (state["retry_blocker"], state["next_action"]),
            ("review_dependent_claimed", "reassess_or_decide"),
        )
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [self.tasks[0], self.tasks[3]])
        self.refused(DEPENDENT_CLAIMED, self.fix, result, report, direction)

    def test_interrupted_fix_uses_ordinary_retry_within_three_claims(self) -> None:
        result, report, direction = self.rejected()
        self.fix(result, report, direction)
        interrupted = self.finish("a", "interrupted", workspace_id="ws-a")
        self.refused(
            "invalid review decision: a",
            self.fix,
            interrupted,
            report,
            direction,
        )
        third = self.retry("a", interrupted, workspace_id="ws-a")
        self.assertNotIn("review_remediation", third.record)
        last = self.finish("a", workspace_id="ws-a")
        rejected = self.review(last, verdict="fail")
        again = self.direction("r2", "review_remediation", rejected, LENS)
        self.refused("attempt limit exceeded: a", self.fix, last, rejected, again)
        state = self.status()["tasks"]["a"]
        self.assertEqual(
            (state["retry_blocker"], state["next_action"]),
            ("exhausted", "remove_task"),
        )
        self.assert_cold_boundary()

    def test_dirty_checkout_and_moved_head_refuse_the_fix(self) -> None:
        result, report, direction = self.rejected()
        user_file = self.root / "user.txt"
        user_file.write_text("mine\n")
        self.refused(
            "workspace has uncommitted changes", self.fix, result, report, direction
        )
        git(self.root, "add", "user.txt")
        self.refused(
            "workspace has uncommitted changes", self.fix, result, report, direction
        )
        git(self.root, "commit", "-m", "moved")
        self.refused(
            "retry changes the base commit: a", self.fix, result, report, direction
        )
        self.assertEqual(user_file.read_text(), "mine\n")


class BlockedWorkspaceTests(FixCase):
    def test_occupied_workspace_and_unreleased_effect_still_block(self) -> None:
        review = requirement(LENS)
        self.start([task("a", review=review), write_task("w", ["out.txt"])])
        self.results = {}
        self.claim("a", "ws-a")
        result = self.finish(
            "a",
            workspace_id="ws-a",
            uncertain_effects=[{"operation": "deploy", "target": "production"}],
        )
        report = self.review(result, verdict="fail")
        direction = self.direction("r1", "review_remediation", report, LENS)
        self.refused(
            "attempt has an unresolved remote effect: a",
            self.fix,
            result,
            report,
            direction,
        )
        self.claim("w", "ws-w")
        self.assertEqual(self.claims("w"), 1)

    def test_occupied_workspace_refuses_the_fix(self) -> None:
        review = requirement(LENS)
        self.start([task("a", review=review), write_task("w", ["out.txt"])])
        self.results = {}
        result, report, direction = self.rejected()
        self.claim("w", "ws-a")
        self.refused(
            "workspace is occupied by an open claim",
            self.fix,
            result,
            report,
            direction,
        )


class CheckpointTests(FixCase):
    def revise(self) -> Any:
        decision, applicability = self.approve("d2")
        return self.new_revision(2, decision, applicability, self.tasks)

    def assessed_gate(self, result: Any, target: Any) -> Any:
        self.publish_report(1)
        entries: list[dict[str, Any]] = [
            {"task_id": t, "eligibility": "pending", "reason": "fixture"}
            for t in "abcd"
        ]
        entries[0]["carry_forward"] = {
            "purpose": "retry_checkpoint",
            "verdict": "compatible",
            "reason": "Checkpoint remains valid.",
            "source_result_ref": result.ref,
            "source_result_digest": result.digest,
            "target_workorder_ref": target.ref,
            "target_workorder_digest": target.digest,
        }
        return self.publish_gate(1, entries)

    def setUp(self) -> None:
        super().setUp()
        self.reviewed_graph()

    def test_changed_authority_requires_an_exact_checkpoint_assessment(self) -> None:
        result, report, direction = self.rejected()
        head = self.revise()
        unassessed = "retry needs a current checkpoint assessment"
        self.refused(unassessed, self.fix, result, report, direction)
        self.assessed_gate(result, head)
        self.fix(result, report, direction)
        self.assert_cold_boundary()

    def test_replay_judges_the_checkpoint_rejection_inside_the_gate_prefix(
        self,
    ) -> None:
        result, _, _ = self.rejected()
        record = dict(self.assessed_gate(result, self.revise()).record)
        self.status()
        del record["review_seq"]
        write_json(self.run_dir / "gates/1.json", record)
        self.assert_refused("invalid gate record")

    def test_checkpoint_on_success_without_required_nonpass_is_refused(self) -> None:
        result = self.run_task("a")
        self.review(result)
        head = self.revise()
        with self.assertRaisesRegex(
            ContractError, "^carry-forward purpose does not match the result status$"
        ):
            self.assessed_gate(result, head)


class HistoryTests(FixCase):
    def setUp(self) -> None:
        super().setUp()
        self.reviewed_graph()

    def test_accepting_gate_stays_valid_and_only_a_new_review_releases(self) -> None:
        self.accept_a()
        report = self.fail_a()
        direction = self.direction("r1", "review_remediation", report, LENS)
        self.fix(self.results["a"], report, direction)
        self.assertNotIn("b", self.status()["ready"])
        self.assert_cold_boundary()
        self.results["a"] = self.finish("a", workspace_id="ws-a")
        state = self.status()
        self.assertNotIn("b", state["ready"])
        self.assertEqual(
            state["tasks"]["a"]["review_blockers"],
            [f"required review is missing: a: {LENS}"],
        )
        self.gate()
        self.assertNotIn("b", self.status()["ready"])
        passed = self.review(self.results["a"])
        self.gate("a", cited=(citation(LENS, passed),))
        self.run_task("b")
        self.gate("a", "b", cited=(citation(LENS, passed),))
        self.run_task("c")
        self.run_task("d")
        completed = self.completion_gate(passed)
        record = dict(completed.record)
        given = record["completion"]["decision_set"]
        record["completion"] = {
            **record["completion"],
            "decision_set": [i for i in given if i["decision_id"] != "r1"],
        }
        path = f"gates/{self.number}.json"
        write_json(self.run_dir / path, record)
        self.assert_refused("invalid gate record")
        write_json(self.run_dir / path, completed.record)
        outcome = self.api("publish_multi_task_outcome")
        self.assert_cold_boundary(outcome)

    def completion_gate(self, passed: Any) -> Any:
        return self.gate(
            "a",
            "b",
            "c",
            "d",
            cited=(citation(LENS, passed),),
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": self.decision_set(),
            },
        )

    def test_replay_rejects_a_forged_remediation_link(self) -> None:
        result, report, direction = self.rejected()
        fix = self.fix(result, report, direction)
        self.status()
        for name, fields in (
            ("digest", {"decision": {**binding(direction), "digest": "0" * 64}}),
            ("decision", {"decision": binding(self.decision)}),
            ("lens", {"lens": OTHER}),
            ("extra field", {"note": "x"}),
        ):
            with self.subTest(name):
                record = dict(fix.record)
                record["review_remediation"] = {
                    **record["review_remediation"],
                    **fields,
                }
                write_json(self.run_dir / "tasks/a/claims/2.json", record)
                with self.assertRaisesRegex(ContractError, "^invalid claim record: a$"):
                    self.status()
        record = dict(fix.record)
        del record["review_seq"]
        write_json(self.run_dir / "tasks/a/claims/2.json", record)
        with self.assertRaisesRegex(ContractError, "^invalid claim record: a$"):
            self.status()
        record = dict(fix.record)
        del record["review_remediation"]
        write_json(self.run_dir / "tasks/a/claims/2.json", record)
        with self.assertRaisesRegex(ContractError, f"^{NOT_RETRYABLE}$"):
            self.status()

    def test_later_supersession_of_the_direction_is_prospective(self) -> None:
        result, report, direction = self.rejected()
        self.fix(result, report, direction)
        record = self.direction_record("r2", "review_remediation", report, LENS)
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": direction.ref,
                "decision_digest": direction.digest,
            }
        ]
        self.api("publish_multi_task_decision", record)
        self.assert_cold_boundary()


class AccountedDirectionTests(FixCase):
    def test_replay_counts_a_direction_an_accounted_claim_consumed(self) -> None:
        review = requirement(LENS)
        self.start([task("a", review=review), task("e", review=review)])
        self.results, self.number = {}, 0
        result = self.run_task("a")
        failed = self.review(result, verdict="fail")
        passed = self.review(result)
        override = self.direction(
            "o1",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="ok",
        )
        other = self.run_task("e")
        rejected = self.review(other, verdict="fail")
        record = self.direction_record("r1", "review_remediation", rejected, LENS)
        record["supersedes"] = [
            {
                "decision_id": "o1",
                "decision_ref": override.ref,
                "decision_digest": override.digest,
            }
        ]
        direction = self.api("publish_multi_task_decision", record)
        self.retry_reviewed("e", other, rejected, direction, workspace_id="ws-e")
        self.finish("e", workspace_id="ws-e")
        stored = dict(self.gate().record)
        cited = citation(LENS, passed, override=override)
        entry = reviewed_entry("a", result, cited)
        stored["tasks"] = [
            entry if item["task_id"] == "a" else item for item in stored["tasks"]
        ]
        write_json(self.run_dir / "gates/1.json", stored)
        self.assert_refused("invalid gate record")


class RecoveryTests(FixCase):
    def view(self) -> tuple[bool, Any, Any]:
        state = self.status()["tasks"]["a"]
        return state["retry_eligible"], state["retry_blocker"], state["next_action"]

    def test_rejected_result_needs_direction_then_offers_the_retry(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        report = self.review(result, verdict="fail")
        self.assertEqual(
            self.view(),
            (False, "review_remediation_required", "reassess_or_decide"),
        )
        self.direction("r1", "review_remediation", report, LENS)
        self.assertEqual(self.view(), (True, None, "retry_task"))
        self.assertNotIn("b", self.status()["ready"])
        self.assert_cold_boundary()

    def test_directed_fix_is_offered_while_another_lens_is_unreviewed(self) -> None:
        self.start([task("a", review=requirement(LENS, OTHER))])
        self.results = {}
        result = self.run_task("a")
        report = self.review(result, verdict="fail")
        self.direction("r1", "review_remediation", report, LENS)
        self.assertEqual(self.view(), (True, None, "retry_task"))

    def superseding(self, record: dict[str, Any], old: Any, old_id: str) -> Any:
        record["supersedes"] = [
            {
                "decision_id": old_id,
                "decision_ref": old.ref,
                "decision_digest": old.digest,
            }
        ]
        return self.api("publish_multi_task_decision", record)

    def overridden(self, result: Any, failed: Any, decision_id: str) -> Any:
        """A later pass of ``result`` and the override that lets a gate select it."""
        passed = self.review(result)
        override = self.direction(
            decision_id,
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="ok",
        )
        return passed, override

    def test_overridden_pass_on_the_last_attempt_asks_for_a_gate(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        for decision_id in ("r1", "r2"):
            report = self.review(result, verdict="fail")
            direction = self.direction(decision_id, "review_remediation", report, LENS)
            self.fix(result, report, direction)
            result = self.finish("a", workspace_id="ws-a")
        failed = self.review(result, verdict="fail")
        self.direction("r3", "review_remediation", failed, LENS)
        self.overridden(result, failed, "o1")
        self.assertEqual(
            self.view(),
            (False, "review_gate_required", "publish_report_and_gate"),
        )

    def test_replaced_override_after_a_claimed_dependent_asks_for_a_gate(
        self,
    ) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        failed = self.review(result, verdict="fail")
        self.direction("r1", "review_remediation", failed, LENS)
        passed, override = self.overridden(result, failed, "o1")
        self.gate("a", cited=(citation(LENS, passed, override=override),))
        self.run_task("b")
        record = self.direction_record(
            "o2",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="ok",
        )
        self.superseding(record, override, "o1")
        self.assertEqual(
            self.view(),
            (False, "review_gate_required", "publish_report_and_gate"),
        )

    def test_later_failure_of_an_accepted_result_asks_for_direction(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.fail_a()
        self.assertEqual(
            self.view(),
            (False, "review_remediation_required", "reassess_or_decide"),
        )
        self.run_task("d")
        self.assertEqual(self.view()[1], "review_remediation_required")

    def test_later_failure_after_a_claimed_dependent_offers_no_fix(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.run_task("b")
        self.fail_a()
        self.assertEqual(
            self.view(),
            (False, "review_dependent_claimed", "reassess_or_decide"),
        )

    def test_withdrawn_exception_asks_for_direction(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        failed = self.review(result, verdict="fail", findings=[finding()])
        exception = self.direction(
            "r1", "review_exception", failed, LENS, finding_ids=["F1"]
        )
        self.gate("a", cited=(citation(LENS, failed, exception=exception),))
        self.superseding(self.decision_record("x1"), exception, "r1")
        self.assertEqual(
            self.view(),
            (False, "review_remediation_required", "reassess_or_decide"),
        )

    def assert_override_required(self) -> None:
        self.assertEqual(
            self.view(), (False, "review_override_required", "reassess_or_decide")
        )

    def test_unconfirmed_pass_over_an_accepted_result_asks_for_override(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.fail_a()
        self.review(self.results["a"])
        self.assert_override_required()

    def test_withdrawn_override_asks_for_override(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        failed = self.review(result, verdict="fail")
        passed, override = self.overridden(result, failed, "o1")
        self.gate("a", cited=(citation(LENS, passed, override=override),))
        self.superseding(self.decision_record("x1"), override, "o1")
        self.assert_override_required()

    def test_later_non_independent_failure_asks_for_a_review(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.review(self.results["a"], verdict="fail", independent=False)
        self.assertEqual(self.view(), (False, "review_missing", "record_review_report"))


if __name__ == "__main__":
    unittest.main()
