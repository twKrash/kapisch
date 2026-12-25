"""AC5/AC11, crash behaviour and unchanged no-review records, end to end."""

from __future__ import annotations

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from typing import Any
from unittest import mock

from kapisch_core import (
    _multi_task_gate,
    _multi_task_review_publication,
    storage,
)
from kapisch_core._task_artifacts import ContractError
from kapisch_core.review_report import validate_review_report
from multi_task_fixtures import RepoTestCase, gate_task, task, write_json
from multi_task_review_fixtures import binding, citation, reviewed_entry
from review_report_fixtures import (
    artifact_target,
    fake_report,
    finding,
    revision_target,
)
from test_multi_task_review_flow import GATE_REQUIRED, LENS, FlowCase

DOWNSTREAM = ("b", "c", "d")


class AcceptanceCase(FlowCase):
    def report_bytes(self) -> dict[str, bytes]:
        return {
            path.name: path.read_bytes()
            for path in (self.run_dir / "reviews").glob("*.json")
        }

    def finish_graph(self, *cited: Any) -> None:
        """Run everything after ``a``, close the Run and check it cold."""
        self.run_task("b")
        self.gate("a", "b", cited=cited)
        self.run_task("c")
        self.run_task("d")
        self.gate(
            "a",
            *DOWNSTREAM,
            cited=cited,
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": self.decision_set(),
            },
        )
        outcome = self.api("publish_multi_task_outcome")
        self.assert_cold_boundary(outcome)


class ScenarioTests(AcceptanceCase):
    def test_ac5_failed_lens_human_fix_and_fresh_passing_result(self) -> None:
        self.reviewed_graph()
        original = self.run_task("a")
        failed = self.review(original, verdict="fail")
        reports = self.report_bytes()
        direction = self.direction("r1", "review_remediation", failed, LENS)
        claim = self.retry_reviewed(
            "a", original, failed, direction, workspace_id="ws-a"
        )
        self.assertEqual(claim.record["retry_of"], binding(original))
        self.results["a"] = self.finish("a", workspace_id="ws-a")
        passed = self.review(self.results["a"])
        cited = citation(LENS, passed)
        gate = self.gate("a", cited=(cited,))
        self.assertEqual(gate.record["review_seq"], 2)
        self.assertEqual(gate.record["tasks"][0]["reviews"], [cited])
        self.finish_graph(cited)
        self.assertEqual(self.report_bytes()["1.json"], reports["1.json"])

    def test_ac5_exception_preserves_original_report_and_verdict(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        failed = self.review(result, verdict="fail", findings=[finding()])
        reports = self.report_bytes()
        waiver = self.direction(
            "r1", "review_exception", failed, LENS, finding_ids=["F1"]
        )
        cited = citation(LENS, failed, exception=waiver)
        self.gate("a", cited=(cited,))
        self.finish_graph(cited)
        self.assertEqual(self.report_bytes(), reports)
        self.assertEqual(failed.record["lenses"][0]["verdict"], "fail")

    def test_ac5_human_override_preserves_both_reviews(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        failed = self.review(result, verdict="fail")
        passed = self.review(result)
        reports = self.report_bytes()
        override = self.direction(
            "r1",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="fixed",
        )
        cited = citation(LENS, passed, override=override)
        self.gate("a", cited=(cited,))
        self.finish_graph(cited)
        self.assertEqual(self.report_bytes(), reports)

    def test_ac5_dispute_does_not_waive_restricted_findings(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        findings = [
            finding(),
            finding(finding_id="F2", restriction="security"),
            finding(finding_id="F3", restriction="normative"),
        ]
        failed = self.review(result, verdict="fail", findings=findings)
        for kind, scope, message in (
            (
                "review_dispute",
                {"finding_ids": ["F2"], "reason": "reviewer error"},
                "review dispute is prohibited",
            ),
            (
                "review_exception",
                {"finding_ids": ["F1", "F2", "F3"]},
                "review exception is prohibited",
            ),
        ):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ContractError, message):
                    decision = self.direction(f"x-{kind}", kind, failed, LENS, **scope)
                    cited = (
                        citation(LENS, failed, disputes=[decision])
                        if kind == "review_dispute"
                        else citation(LENS, failed, exception=decision)
                    )
                    self.gate("a", cited=(cited,))
        self.assertNotIn("b", self.status()["ready"])

    def test_ac5_newer_failure_blocks_current_completion_not_existing_claim(
        self,
    ) -> None:
        self.reviewed_graph()
        passed = self.accept_a()
        self.claim("b", "ws-b")
        self.fail_a()
        self.results["b"] = self.finish("b", workspace_id="ws-b")
        self.assertIn(GATE_REQUIRED, self.reasons("c"))
        with self.assertRaises(ContractError):
            self.gate("a", "b", cited=(citation(LENS, passed),))
        self.assert_cold_boundary()


class GraphFreeTests(RepoTestCase):
    def test_ac11_standalone_and_advisory_remain_graph_free(self) -> None:
        before = sorted(self.root.rglob("*"))
        for target in (revision_target(), artifact_target()):
            validate_review_report(fake_report(target))
        self.assertEqual(sorted(self.root.rglob("*")), before)


class UnreviewedShapeTests(FlowCase):
    def test_no_review_run_preserves_exact_record_shapes_and_bytes(self) -> None:
        self.tasks = [task("a")]
        self.decision, self.applicability, work = self.start(self.tasks)
        claim = self.claim("a")
        result = self.finish("a")
        report = self.publish_report(1)
        entries = [gate_task("a", "eligible", result)]
        completion = {
            "complete": True,
            "reason": "fixture",
            "decision_set": self.decision_set(),
        }
        gate = self.publish_gate(1, entries, completion=completion)
        outcome = self.api("publish_multi_task_outcome")

        self.assertNotIn("review", work.record["tasks"][0])
        # Written from the pre-review formats: any injected field fails here.
        self.assertEqual(
            set(claim.record),
            {
                "run_id",
                "task_id",
                "attempt_seq",
                "attempt_id",
                "output_ref",
                "mode",
                "workorder_ref",
                "workorder_digest",
                "gate_ref",
                "gate_digest",
                "workspace_id",
                "base_commit",
                "capabilities",
            },
        )
        stored_gate = self.stored("gates/1.json")
        self.assertEqual(
            stored_gate.record,
            {
                "report_ref": report.ref,
                "report_digest": report.digest,
                "tasks": entries,
                "issues": [],
                "completion": completion,
            },
        )
        for stored in (work, claim, result, report, gate, outcome):
            with self.subTest(ref=stored.ref):
                self.assertNotIn(b"review", (self.root / stored.ref).read_bytes())
        self.assertNotIn("review_blockers", self.status()["tasks"]["a"])
        self.assertFalse((self.run_dir / "reviews").exists())
        self.assert_cold_boundary(outcome)

    def test_old_decision_with_extra_fields_is_still_accepted(self) -> None:
        self.start([task("a")])
        self.new_decision("d2", note="retained extra field")
        self.assert_cold_boundary()


class CrashAndOrderTests(AcceptanceCase):
    def setUp(self) -> None:
        super().setUp()
        self.reviewed_graph()
        self.result = self.run_task("a")

    def review_names(self) -> list[str]:
        return sorted(p.name for p in (self.run_dir / "reviews").glob("*"))

    def test_lost_gate_response_keeps_original_prefix(self) -> None:
        cited = citation(LENS, self.review(self.result))
        first = self.gate("a", cited=(cited,))
        self.review(self.result, verdict="fail")
        again = self.publish_gate(self.number, first.record["tasks"])
        self.assertEqual(again.digest, first.digest)
        self.assertEqual(again.record["review_seq"], 1)
        self.assert_cold_boundary()

    def test_crash_before_review_publish_leaves_no_consumable_evidence(self) -> None:
        before = self.status()
        with mock.patch.object(storage.os, "link", side_effect=OSError("crash")):
            with self.assertRaises(ContractError):
                self.review(self.result)
        self.assertEqual(self.status(), before)
        self.assert_cold_boundary()
        self.assertTrue(self.review(self.result).ref.endswith("/reviews/1.json"))

    def test_crash_after_review_publish_reloads_before_next_slot(self) -> None:
        real = _multi_task_review_publication.publish

        def lost(*args: Any) -> Any:
            real(*args)
            raise RuntimeError("response lost")

        report = self.report_for(self.result)
        with mock.patch.object(_multi_task_review_publication, "publish", lost):
            with self.assertRaises(RuntimeError):
                self.api("record_review_report", report)
        self.assert_cold_boundary()
        resubmitted = self.api("record_review_report", report)
        self.assertTrue(resubmitted.ref.endswith("/reviews/1.json"))
        self.assertTrue(self.review(self.result).ref.endswith("/reviews/2.json"))

    def test_review_scratch_is_not_a_published_slot(self) -> None:
        (self.run_dir / "reviews").mkdir()
        scratch = f".1.json.{'a' * 24}.tmp"
        (self.run_dir / "reviews" / scratch).write_bytes(b"{")
        self.assert_cold_boundary()
        self.assertTrue(self.review(self.result).ref.endswith("/reviews/1.json"))
        self.assertEqual(self.review_names(), [scratch, "1.json"])

    def corrupt_review(self, report: Any) -> None:
        write_json(self.run_dir / "reviews/1.json", {**report.record, "extra": 1})

    def assert_corrupt_review(self, *calls: str) -> None:
        for call in calls:
            with self.subTest(call=call):
                self.assertEqual(
                    self.fresh_failure(call).strip().splitlines()[-1],
                    "kapisch_core._task_artifacts.ContractError: invalid review report",
                )

    def test_no_open_run_path_trusts_corrupt_review_authority(self) -> None:
        report = self.review(self.result)
        self.gate("a", cited=(citation(LENS, report),))
        self.corrupt_review(report)
        self.assert_corrupt_review(
            "multi_task.multi_task_status(root, run_ref, source_root=root)",
            "multi_task.claim_task(root, run_ref, 'b', source_root=root,"
            " workspace_id='ws-b', capabilities={})",
            "multi_task.record_gate(root, run_ref, {}, source_root=root)",
            "task_contract.validate_run(root, run_ref, source_root=root)",
        )

    def test_closed_run_validation_rejects_corrupt_review_authority(self) -> None:
        report = self.review(self.result)
        cited = citation(LENS, report)
        self.gate("a", cited=(cited,))
        self.finish_graph(cited)
        self.corrupt_review(report)
        self.assert_corrupt_review(
            "multi_task.multi_task_status(root, run_ref, source_root=root)",
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})",
        )

    def gate_then_review(self, patched: Any, first: Any, second: Any) -> list[Any]:
        """Pause ``first`` just before it publishes and start ``second`` meanwhile."""
        real = patched.publish
        paused, release = threading.Event(), threading.Event()

        def held(*args: Any) -> Any:
            paused.set()
            release.wait(30)
            return real(*args)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with mock.patch.object(patched, "publish", held):
                leader = pool.submit(first)
                self.assertTrue(paused.wait(30))
            follower = pool.submit(second)
            # The follower cannot finish while the leader holds the Run lock.
            done, _ = wait_for([follower], timeout=0.5)
            release.set()
            self.assertFalse(done)
            return [leader, follower]

    def test_review_and_gate_are_serialized_as_one_generation(self) -> None:
        cited = citation(LENS, self.review(self.result))
        self.number += 1
        self.publish_report(self.number)
        entries = [reviewed_entry("a", self.result, cited)]
        gate = {**self.gate_fields(entries)}

        leader, follower = self.gate_then_review(
            _multi_task_gate,
            lambda: self.api("record_gate", gate),
            lambda: self.review(self.result, verdict="fail"),
        )
        self.assertEqual(leader.result().record["review_seq"], 1)
        self.assertTrue(follower.result().ref.endswith("/reviews/2.json"))
        self.assertIn(GATE_REQUIRED, self.reasons("b"))

        self.number += 1
        self.publish_report(self.number)
        stale = self.gate_fields(entries)
        leader, follower = self.gate_then_review(
            _multi_task_review_publication,
            lambda: self.review(self.result),
            lambda: self.api("record_gate", stale),
        )
        self.assertTrue(leader.result().ref.endswith("/reviews/3.json"))
        with self.assertRaisesRegex(ContractError, "^review is not current"):
            follower.result()
        self.assert_cold_boundary()

    def gate_fields(self, entries: list[dict[str, Any]]) -> dict[str, Any]:
        report = self.stored(f"aggregations/{self.number}.json")
        return {
            "report_ref": report.ref,
            "report_digest": report.digest,
            "tasks": [
                *entries,
                *(reviewed_entry(t, None) | {"eligibility": "pending"} for t in "bcd"),
            ],
            "issues": [],
        }


if __name__ == "__main__":
    unittest.main()
