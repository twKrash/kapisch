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
