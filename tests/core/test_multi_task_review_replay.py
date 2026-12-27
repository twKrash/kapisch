"""Cold replay of gates that cite reviews."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any

from kapisch_core import task_contract
from kapisch_core._multi_task_attempt_view import reported_attempt
from kapisch_core._task_artifacts import ContractError
from multi_task_fixtures import task, write_json
from multi_task_review_fixtures import (
    binding,
    citation,
    requirement,
    reviewed_entry,
)
from review_report_fixtures import finding
from test_multi_task_review_flow import FlowCase
from test_multi_task_review_gate import LENS, GateCase


class ReplayTests(GateCase):
    def setUp(self) -> None:
        super().setUp()
        self.report = self.review(self.result)
        self.other = self.review(self.result, lens="code_quality")
        self.publish_report(1)
        self.entry = reviewed_entry("a", self.result, citation(LENS, self.report))
        self.publish_gate(1, [self.entry])

    def rewrite(self, relative: str, **fields: Any) -> None:
        record = self.stored(relative).record
        record.update(fields)
        write_json(self.run_dir / relative, record)

    def assert_cold_refusal(self, message: str = "invalid gate record") -> None:
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            self.status()
        stderr = self.fresh_failure(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )
        self.assertTrue(stderr.strip().endswith(message), stderr)

    def test_replay_rejects_bad_gate_watermarks(self) -> None:
        for value in (0, 3, True, "2", None, 1.0):
            with self.subTest(value=value):
                self.rewrite("gates/1.json", review_seq=value)
                self.assert_cold_refusal()

    def test_replay_rejects_a_citation_beyond_the_prefix(self) -> None:
        later = self.review(self.result)
        cited = {**self.entry, "reviews": [citation(LENS, later)]}
        self.rewrite("gates/1.json", tasks=[cited])
        self.assert_cold_refusal()

    def test_replay_rejects_a_nonmonotone_watermark(self) -> None:
        self.publish_report(2)
        self.publish_gate(2, [self.entry])
        self.rewrite("gates/2.json", review_seq=1)
        with self.assertRaisesRegex(ContractError, "^invalid gate record$"):
            self.status()

    def test_replay_rejects_changed_review_bytes(self) -> None:
        self.rewrite("reviews/1.json", findings=[])
        path = self.run_dir / "reviews/1.json"
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(ContractError):
            self.status()

    def test_replay_rejects_a_citation_for_another_lens(self) -> None:
        cited = {**citation(LENS, self.report), "report": binding(self.other)}
        self.rewrite("gates/1.json", tasks=[{**self.entry, "reviews": [cited]}])
        with self.assertRaisesRegex(ContractError, "^invalid gate record$"):
            self.status()

    def test_validate_run_checks_review_authority(self) -> None:
        self.rewrite("reviews/1.json", version="review_report/9")
        with self.assertRaisesRegex(ContractError, "review report version"):
            task_contract.validate_run(self.root, self.run_ref, source_root=self.root)


class SupersessionReplayTests(GateCase):
    def test_replay_checks_supersession_known_at_the_gate(self) -> None:
        failed = self.review(self.result, verdict="fail", findings=[finding()])
        passing = self.review(self.result)
        scope: dict[str, Any] = {"failed_report": failed, "reason": "re-reviewed"}
        override = self.direction("r1", "review_override", passing, LENS, **scope)
        self.gate(1, citation(LENS, passing, override=override))
        record = self.direction_record("r2", "review_override", passing, LENS, **scope)
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": override.ref,
                "decision_digest": override.digest,
            }
        ]
        self.api("publish_multi_task_decision", record)
        self.status()
        stored = self.stored("gates/1.json").record
        stored["completion"] = {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }
        write_json(self.run_dir / "gates/1.json", stored)
        with self.assertRaisesRegex(ContractError, "^invalid gate record$"):
            self.status()


class ImpossibleOrderingTests(FlowCase):
    """A decision established at a transition cannot name a report published later."""

    def later_direction(self) -> None:
        """A failure after gate 1, on a lens nothing requires, and its direction."""
        report = self.review(self.results["a"], lens="code_quality", verdict="fail")
        self.direction("r1", "review_remediation", report, "code_quality")

    def completion(self) -> dict[str, Any]:
        return {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }

    def assert_cold_refusal(self, message: str) -> None:
        self.assert_refused(message)
        stderr = self.fresh_failure(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )
        self.assertTrue(stderr.strip().endswith(message), stderr)

    def test_completion_naming_a_later_decision_is_refused(self) -> None:
        self.start([task("a", review=requirement(LENS))])
        self.number, self.results = 0, {}
        cited = (citation(LENS, self.review(self.run_task("a"))),)
        self.gate("a", cited=cited, completion=self.completion())
        self.later_direction()
        # Control: published after gate 1 and absent from its completion.
        self.gate("a", cited=cited, completion=self.completion())
        self.api("publish_multi_task_outcome")
        validate = (
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.fresh(validate)
        self.rewrite("gates/1.json", completion=self.completion())
        self.assert_cold_refusal("invalid gate record")
        stderr = self.fresh_failure(validate)
        self.assertTrue(stderr.strip().endswith("invalid gate record"), stderr)

    def test_claim_bound_to_an_impossible_completion_is_refused(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.claim("b", "ws-b")
        self.later_direction()
        self.status()
        self.rewrite("gates/1.json", completion=self.completion())
        digest = self.stored("gates/1.json").digest
        self.rewrite("tasks/b/claims/1.json", gate_digest=digest)
        self.assert_cold_refusal("invalid gate record")

    def test_claim_direction_superseding_a_later_one_is_refused(self) -> None:
        self.start([task("a", review=requirement(LENS))])
        self.claim("a")
        result = self.finish("a")
        first = self.review(result, verdict="fail")
        later = self.review(result, verdict="fail")
        old = self.direction("r1", "review_remediation", later, LENS)
        record = self.direction_record("r2", "review_remediation", first, LENS)
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": old.ref,
                "decision_digest": old.digest,
            }
        ]
        new = self.api("publish_multi_task_decision", record)
        self.retry_reviewed("a", result, first, new)
        self.status()
        self.rewrite("tasks/a/claims/2.json", review_seq=1)
        self.assert_cold_refusal("invalid claim record: a")


class LaterGateWatermarkTests(FlowCase):
    """A gate that follows a claim cannot carry a shorter review prefix than it."""

    assert_cold_refusal = ImpossibleOrderingTests.assert_cold_refusal

    def pend(self, number: int, *task_ids: str) -> Any:
        entries = [
            reviewed_entry(task_id, None) | {"eligibility": "pending"}
            for task_id in task_ids
        ]
        return self.publish_gate(number, entries)

    def remediate_after_report_two(self) -> tuple[Any, Any, Any]:
        """Aggregation 2 lags ``b``'s retry, whose direction supersedes ``a``'s."""
        review = requirement(LENS)
        self.start([task("a", review=review), task("b", review=review)])
        self.claim("a")
        result = self.finish("a")
        self.claim("b", "ws-b")
        other = self.finish("b", workspace_id="ws-b")
        failed = self.review(result, verdict="fail")
        passing = self.review(result)
        scope: dict[str, Any] = {"failed_report": failed, "reason": "re-reviewed"}
        override = self.direction("r1", "review_override", passing, LENS, **scope)
        other_failed = self.review(other, verdict="fail")
        self.publish_report(1)
        self.pend(1, "a", "b")
        self.publish_report(2)
        self.review(result, lens="code_quality")
        record = self.direction_record("r2", "review_remediation", other_failed, LENS)
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": override.ref,
                "decision_digest": override.digest,
            }
        ]
        new = self.api("publish_multi_task_decision", record)
        self.retry_reviewed("b", other, other_failed, new, workspace_id="ws-b")
        self.pend(2, "a", "b")
        self.status()
        return result, passing, override

    def test_later_gate_below_an_earlier_gate_claim_is_refused(self) -> None:
        self.remediate_after_report_two()
        self.rewrite("gates/2.json", review_seq=3)
        self.assert_cold_refusal("invalid gate record")

    def test_replay_does_not_order_decisions_by_other_claims(self) -> None:
        result, passing, override = self.remediate_after_report_two()
        # Accepted WS-6 replay limit: only b's retry claim orders r2 before gate 2.
        entry = reviewed_entry("a", result, citation(LENS, passing, override=override))
        pending = self.stored("gates/2.json").record["tasks"][1]
        self.rewrite("gates/2.json", tasks=[entry, pending])
        self.status()

    def claim_before_any_gate(self) -> Any:
        """Claim ``d`` is bound to no gate and aggregation 1 lags it."""
        self.start([task("a", review=requirement(LENS)), task("b"), task("d")])
        self.claim("a")
        result = self.finish("a")
        self.publish_report(1)
        self.review(result)
        self.claim("d", "ws-d")
        self.pend(1, "a", "b", "d")
        self.status()
        return result

    def test_gate_below_a_claim_bound_to_no_gate_is_refused(self) -> None:
        self.claim_before_any_gate()
        gate = self.stored("gates/1.json").record
        del gate["review_seq"]
        write_json(self.run_dir / "gates/1.json", gate)
        self.assert_cold_refusal("invalid gate record")

    def test_later_claim_outruns_its_gate_and_slots_may_be_sparse(self) -> None:
        result = self.claim_before_any_gate()
        self.review(result)
        self.publish_report(2)
        self.publish_report(3)
        self.pend(3, "a", "b", "d")
        self.review(result)
        self.claim("b", "ws-b")
        self.assertEqual(self.claim_record("b")["gate_ref"], self.stored("gates/3.json").ref)
        self.status()
        self.fresh("multi_task.multi_task_status(root, run_ref, source_root=root)")


class ResolverTests(unittest.TestCase):
    def test_reported_attempt_is_the_judged_one_not_the_tip(self) -> None:
        first, second = SimpleNamespace(), SimpleNamespace()
        records: Any = SimpleNamespace(attempts=[first, second], tip=second)
        self.assertIs(reported_attempt({"status": "succeeded"}, records), first)
        self.assertIs(
            reported_attempt(
                {"status": "succeeded", "earlier_attempts": [{}]}, records
            ),
            second,
        )
        self.assertIsNone(reported_attempt({"status": "not_started"}, records))


if __name__ == "__main__":
    unittest.main()
