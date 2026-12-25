"""Gate admission of reviewed results."""

from __future__ import annotations

import unittest
from typing import Any

from kapisch_core._task_artifacts import ContractError
from multi_task_fixtures import gate_task, task
from multi_task_review_fixtures import (
    ReviewCase,
    binding,
    citation,
    reviewed_entry,
)
from review_report_fixtures import finding

LENS = "testing_verification"
OTHER = "code_quality"


class GateCase(ReviewCase):
    exceptions = "none"

    def setUp(self) -> None:
        super().setUp()
        self.result = self.reviewed_result(self.exceptions)

    def gate(self, number: int, *citations: Any, **fields: Any) -> Any:
        self.publish_report(number)
        return self.publish_gate(
            number, [reviewed_entry("a", self.result, *citations)], **fields
        )

    def refused(self, message: str, *citations: Any, number: int = 1) -> None:
        if not (self.run_dir / f"aggregations/{number}.json").exists():
            self.publish_report(number)
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            self.publish_gate(number, [reviewed_entry("a", self.result, *citations)])
        self.assertFalse((self.run_dir / f"gates/{number}.json").exists())

    def failing(self, *findings: dict[str, Any], **fields: Any) -> Any:
        return self.review(
            self.result, verdict="fail", findings=list(findings), **fields
        )


class AdmissionTests(GateCase):
    def test_eligible_requires_exactly_the_declared_lenses_in_order(self) -> None:
        report = self.review(self.result)
        other = self.review(self.result, lens=OTHER)
        good = citation(LENS, report)
        for cited in ((), (good, citation(OTHER, other)), (good, good)):
            with self.subTest(cited=cited):
                self.refused("invalid gate review bindings", *cited)
        for extra in (
            {"override": None},
            {"exception": {}},
            {"disputes": {}},
            {"disputes": [{}]},
            {"note": "x"},
        ):
            with self.subTest(extra=extra):
                self.refused("invalid gate review bindings", {**good, **extra})
        gate = self.publish_gate(1, [reviewed_entry("a", self.result, good)])
        self.assertEqual(gate.record["review_seq"], 2)
        self.assertEqual(
            gate.record["tasks"][0]["reviews"][0]["report"], binding(report)
        )
        self.assert_cold_boundary()

    def test_pending_entries_cannot_carry_reviews(self) -> None:
        report = self.review(self.result)
        self.publish_report(1)
        entry = {**gate_task("a", "pending"), "reviews": [citation(LENS, report)]}
        with self.assertRaisesRegex(ContractError, "^invalid gate tasks$"):
            self.publish_gate(1, [entry])

    def test_latest_is_per_result_and_lens_not_latest_file(self) -> None:
        first = self.review(self.result)
        second = self.review(self.result)
        self.review(self.result, lens=OTHER)
        self.refused(f"review is not current: a: {LENS}", citation(LENS, first))
        self.publish_gate(1, [reviewed_entry("a", self.result, citation(LENS, second))])
        self.assert_cold_boundary()

    def test_gate_rejects_missing_failed_inconclusive_and_non_independent(
        self,
    ) -> None:
        missing = citation(LENS, self.review(self.result, lens=OTHER))
        self.refused(f"required review is missing: a: {LENS}", missing)
        cases: tuple[tuple[str, dict[str, Any]], ...] = (
            ("required review failed", {"verdict": "fail", "findings": [finding()]}),
            ("required review is inconclusive", {"verdict": "inconclusive"}),
            ("review is not independent", {"independent": False}),
        )
        for message, fields in cases:
            with self.subTest(message=message):
                report = self.review(self.result, **fields)
                self.refused(f"{message}: a: {LENS}", citation(LENS, report))

    def test_dispute_is_accepted(self) -> None:
        report = self.failing(finding())
        dispute = self.direction(
            "r1", "review_dispute", report, LENS, finding_ids=["F1"], reason="wrong"
        )
        self.gate(1, citation(LENS, report, disputes=[dispute]))
        self.assert_cold_boundary()

    def test_only_the_kernel_stamps_review_seq(self) -> None:
        report = self.review(self.result)
        self.publish_report(1)
        entries = [reviewed_entry("a", self.result, citation(LENS, report))]
        judged = self.stored("aggregations/1.json")
        gate = {
            "report_ref": judged.ref,
            "report_digest": judged.digest,
            "tasks": entries,
            "issues": [],
        }
        with self.assertRaisesRegex(ContractError, "^invalid gate fields$"):
            self.api("record_gate", {**gate, "review_seq": 1})
        first = self.api("record_gate", gate)
        self.review(self.result)
        again = self.api("record_gate", gate)
        self.assertEqual((again.ref, again.digest), (first.ref, first.digest))
        with self.assertRaisesRegex(ContractError, "^invalid gate fields$"):
            self.api("record_gate", {**gate, "review_seq": 1})
        changed = {**gate, "tasks": [{**entries[0], "reason": "other"}]}
        with self.assertRaisesRegex(ContractError, "different bytes"):
            self.api("record_gate", changed)


class ExceptionTests(GateCase):
    exceptions = "blocking_p2"

    def test_exception_is_accepted_without_mutating_the_report(self) -> None:
        report = self.failing(finding())
        before = (self.run_dir / "reviews/1.json").read_bytes()
        exception = self.direction(
            "r1", "review_exception", report, LENS, finding_ids=["F1"]
        )
        self.gate(1, citation(LENS, report, exception=exception))
        self.assertEqual((self.run_dir / "reviews/1.json").read_bytes(), before)
        self.assert_cold_boundary()


class OverrideTests(GateCase):
    def override(self, decision_id: str, passing: Any, failed: Any) -> Any:
        return self.direction(
            decision_id,
            "review_override",
            passing,
            LENS,
            failed_report=failed,
            reason="re-reviewed",
        )

    def test_pass_after_fail_needs_the_exact_override(self) -> None:
        older = self.failing(finding())
        failed = self.failing(finding())
        self.review(self.result, verdict="inconclusive")
        self.review(self.result)
        passing = self.review(self.result)
        self.refused(f"review override is required: a: {LENS}", citation(LENS, passing))
        wrong = self.override("r1", passing, older)
        self.refused(
            f"invalid review decision: a: {LENS}",
            citation(LENS, passing, override=wrong),
        )
        right = self.override("r2", passing, failed)
        cited = citation(LENS, passing, override=right)
        self.publish_gate(1, [reviewed_entry("a", self.result, cited)])
        self.assert_cold_boundary()

    def test_pass_after_only_inconclusive_needs_no_override(self) -> None:
        self.review(self.result, verdict="inconclusive")
        passing = self.review(self.result)
        self.gate(1, citation(LENS, passing))
        self.assert_cold_boundary()

    def test_superseded_disposition_is_refused_and_earlier_gate_stands(self) -> None:
        failed = self.failing(finding())
        passing = self.review(self.result)
        override = self.override("r1", passing, failed)
        cited = citation(LENS, passing, override=override)
        self.gate(1, cited)
        record = self.direction_record(
            "r2",
            "review_override",
            passing,
            LENS,
            failed_report=failed,
            reason="again",
        )
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": override.ref,
                "decision_digest": override.digest,
            }
        ]
        self.api("publish_multi_task_decision", record)
        self.assert_cold_boundary()
        self.refused(f"review decision is not current: a: {LENS}", cited, number=2)


class CompletionTests(GateCase):
    def test_completion_set_covers_review_dispositions(self) -> None:
        failed = self.failing(finding())
        passing = self.review(self.result)
        override = self.direction(
            "r1",
            "review_override",
            passing,
            LENS,
            failed_report=failed,
            reason="re-reviewed",
        )
        declared = {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }
        self.gate(1, citation(LENS, passing, override=override), completion=declared)
        self.assert_cold_boundary()


class UnreviewedTests(ReviewCase):
    def test_unreviewed_entries_cannot_carry_reviews(self) -> None:
        self.start([task("a")])
        self.claim("a")
        result = self.finish("a")
        self.publish_report(1)
        cited = {"lens": LENS, "report": {"ref": "x", "digest": "y"}}
        with self.assertRaisesRegex(ContractError, "^invalid gate review bindings$"):
            self.publish_gate(1, [reviewed_entry("a", result, cited)])
        gate = self.publish_gate(1, [reviewed_entry("a", result)])
        self.assertNotIn("review_seq", gate.record)


if __name__ == "__main__":
    unittest.main()
