"""Prospective blocking, claim watermarks and completion for required reviews."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from kapisch_core._multi_task_reviews import validate_stored_review
from kapisch_core._task_artifacts import ContractError
from multi_task_fixtures import CAPABILITIES, task, write_json
from multi_task_review_fixtures import (
    ReviewCase,
    binding,
    citation,
    requirement,
    reviewed_entry,
)
from review_report_fixtures import finding

LENS = "testing_verification"
OTHER = "architecture_contracts"
GATE_REQUIRED = f"a new review gate is required: a: {LENS}"


class FlowCase(ReviewCase):
    def reviewed_graph(self, exceptions: str = "none") -> None:
        """``a`` (reviewed) -> ``b`` -> ``c``, plus independent ``d``."""
        review = requirement(LENS, exceptions=exceptions)
        self.tasks = [
            task("a", review=review),
            task("b", depends_on=["a"]),
            task("c", depends_on=["b"]),
            task("d"),
        ]
        self.decision, self.applicability, _ = self.start(self.tasks)
        self.number = 0
        self.results: dict[str, Any] = {}

    def run_task(self, task_id: str) -> Any:
        self.claim(task_id, f"ws-{task_id}")
        self.results[task_id] = self.finish(task_id, workspace_id=f"ws-{task_id}")
        return self.results[task_id]

    def gate(self, *accepted: str, cited: tuple[Any, ...] = (), **fields: Any) -> Any:
        """The next report and a gate accepting ``accepted``; the rest pend."""
        self.number += 1
        self.publish_report(self.number)
        entries = []
        for entry in self.current_report_entries():
            task_id = entry["task_id"]
            if task_id not in accepted:
                entries.append(
                    reviewed_entry(task_id, None) | {"eligibility": "pending"}
                )
                continue
            given = cited if task_id == "a" else ()
            entries.append(reviewed_entry(task_id, self.results[task_id], *given))
        return self.publish_gate(self.number, entries, **fields)

    def accept_a(self) -> Any:
        report = self.review(self.run_task("a"))
        self.gate("a", cited=(citation(LENS, report),))
        return report

    def fail_a(self) -> Any:
        return self.review(self.results["a"], verdict="fail")

    def reasons(self, task_id: str) -> list[str]:
        return self.status()["tasks"][task_id]["blocking_reasons"]

    def claim_record(self, task_id: str, slot: int = 1) -> dict[str, Any]:
        return self.stored(f"tasks/{task_id}/claims/{slot}.json").record

    def rewrite(self, relative: str, **fields: Any) -> None:
        record = self.stored(relative).record
        record.update(fields)
        write_json(self.run_dir / relative, record)

    def assert_refused(self, message: str) -> None:
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            self.status()


class BlockingTests(FlowCase):
    def test_later_nonpass_blocks_grandchild_not_independent_branch(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.run_task("b")
        self.gate("a", "b", cited=(citation(LENS, self.stored("reviews/1.json")),))
        self.assertIn("c", self.status()["ready"])
        self.fail_a()

        status = self.status()
        self.assertNotIn("c", status["ready"])
        self.assertIn("d", status["ready"])
        self.assertIn(GATE_REQUIRED, status["tasks"]["c"]["blocking_reasons"])
        self.assertEqual(status["tasks"]["a"]["review_blockers"], [GATE_REQUIRED])
        self.assertNotIn("review_blockers", status["tasks"]["b"])
        self.assertFalse(status["completion_possible"])
        self.assert_cold_boundary()
        with self.assertRaisesRegex(ContractError, f"^{GATE_REQUIRED}$"):
            self.claim("c", "ws-c")
        self.assertFalse((self.run_dir / "tasks/c").exists())
        self.claim("d", "ws-d")
        self.assertEqual(self.claim_record("d")["review_seq"], 2)

        self.review(self.results["a"])
        self.assertIn(GATE_REQUIRED, self.reasons("c"))
        self.assert_cold_boundary()

    def test_existing_claim_survives_late_failure_and_can_finish(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.claim("b", "ws-b")
        self.fail_a()
        self.finish("b", workspace_id="ws-b")
        self.assertEqual(self.status()["tasks"]["b"]["state"], "succeeded")
        self.assert_cold_boundary()

    def test_new_gate_releases_only_after_required_disposition(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        failed = self.fail_a()
        passed = self.review(self.results["a"])
        status = self.status()["tasks"]["a"]
        self.assertEqual(status["review_blockers"], [GATE_REQUIRED])
        override = self.direction(
            "r1",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="fixed",
        )
        self.gate("a", cited=(citation(LENS, passed, override=override),))
        self.assertEqual(self.status()["tasks"]["a"]["review_blockers"], [])
        self.assertIn("b", self.status()["ready"])
        self.claim("b", "ws-b")
        self.assert_cold_boundary()

    def test_unrequired_lens_and_other_result_do_not_revoke_acceptance(self) -> None:
        self.reviewed_graph()
        self.claim("a", "ws-a")
        first = self.finish("a", "failed", workspace_id="ws-a")
        entry = self.current_report_entries()
        self.number += 1
        self.publish_report(self.number)
        self.publish_gate(
            self.number,
            [
                reviewed_entry(e["task_id"], None) | {"eligibility": "pending"}
                for e in entry
            ],
        )
        self.api(
            "retry_task",
            "a",
            workspace_id="ws-a",
            capabilities=CAPABILITIES,
            expected_result_ref=first.ref,
            expected_result_digest=first.digest,
            expected_workorder_ref=self.stored("workorders/1.json").ref,
            expected_workorder_digest=self.stored("workorders/1.json").digest,
        )
        self.results["a"] = self.finish("a", workspace_id="ws-a")
        report = self.review(self.results["a"])
        self.gate("a", cited=(citation(LENS, report),))
        self.review(self.results["a"], lens="code_quality", verdict="fail")
        self.review(first, verdict="fail")
        self.assertEqual(self.status()["tasks"]["a"]["review_blockers"], [])
        self.assertIn("b", self.status()["ready"])
        self.assert_cold_boundary()

    def test_last_task_review_blocks_completion(self) -> None:
        result = self.reviewed_result()
        report = self.review(result)
        entries = [reviewed_entry("a", result, citation(LENS, report))]
        self.publish_report(1)
        completion = {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }
        self.publish_gate(1, entries, completion=completion)
        self.assertTrue(self.status()["completion_possible"])
        self.review(result, verdict="inconclusive")
        self.assertFalse(self.status()["completion_possible"])
        with self.assertRaisesRegex(ContractError, "head task is not eligible: a"):
            self.api("publish_multi_task_outcome")
        self.assert_cold_boundary()

    def test_superseded_exception_requires_new_gate_not_rewritten_history(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        failed = self.review(result, verdict="fail", findings=[finding()])
        scope = {"finding_ids": ["F1"]}
        exception = self.direction("r1", "review_exception", failed, LENS, **scope)
        self.gate("a", cited=(citation(LENS, failed, exception=exception),))
        self.assertIn("b", self.status()["ready"])
        record = self.direction_record("r2", "review_exception", failed, LENS, **scope)
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": exception.ref,
                "decision_digest": exception.digest,
            }
        ]
        self.api("publish_multi_task_decision", record)
        stale = f"review decision is not current: a: {LENS}"
        self.assertIn(stale, self.reasons("b"))
        self.assertEqual(self.status()["tasks"]["a"]["review_blockers"], [stale])
        self.assert_cold_boundary()

    def test_pending_reviewed_ancestor_cannot_be_bypassed(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.run_task("b")
        self.gate("b")
        self.assertIn(GATE_REQUIRED, self.reasons("c"))
        with self.assertRaisesRegex(ContractError, f"^{GATE_REQUIRED}$"):
            self.claim("c", "ws-c")
        self.assert_cold_boundary()


class SupersededOverrideTests(FlowCase):
    def override(self, decision_id: str, supersedes: Any = None) -> Any:
        record = self.direction_record(
            decision_id,
            "review_override",
            self.passed,
            LENS,
            failed_report=self.failed,
            reason="fixed",
        )
        if supersedes is not None:
            record["supersedes"] = [
                {
                    "decision_id": supersedes.record["decision_id"],
                    "decision_ref": supersedes.ref,
                    "decision_digest": supersedes.digest,
                }
            ]
        return self.api("publish_multi_task_decision", record)

    def test_second_gate_still_cites_override_and_superseding_it_blocks_claim(
        self,
    ) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        self.failed = self.review(result, verdict="fail")
        self.passed = self.review(result)
        first = self.override("r1")
        old = citation(LENS, self.passed, override=first)
        self.gate("a", cited=(old,))
        self.run_task("b")
        with self.assertRaisesRegex(ContractError, "review override is required"):
            self.gate("a", "b", cited=(citation(LENS, self.passed),))
        self.gate("a", "b", cited=(old,))
        second = self.override("r2", supersedes=first)
        with self.assertRaisesRegex(ContractError, "review decision is not current"):
            self.claim("c", "ws-c")

        new = citation(LENS, self.passed, override=second)
        self.gate("a", "b", cited=(new,))
        self.claim("c", "ws-c")
        # A later superseder leaves the earlier gates and claim ``b`` readable.
        self.assert_cold_boundary()

        self.gate("a", "b", cited=(new,))
        path = f"gates/{self.number}.json"
        tasks = self.stored(path).record["tasks"]
        tasks[0]["reviews"] = [old]
        self.rewrite(path, tasks=tasks)
        self.assert_refused("invalid gate record")

    def test_superseding_a_cited_override_blocks_completion(self) -> None:
        result = self.reviewed_result()
        self.failed = self.review(result, verdict="fail")
        self.passed = self.review(result)
        first = self.override("r1")
        entries = [
            reviewed_entry("a", result, citation(LENS, self.passed, override=first))
        ]
        self.publish_report(1)
        declared = self.decision_set()
        completion = {"complete": True, "reason": "done", "decision_set": declared}
        self.publish_gate(1, entries, completion=completion)
        completion["decision_set"] = [
            item for item in declared if item["decision_id"] != "r1"
        ]
        stored = self.stored("gates/1.json").record
        self.rewrite("gates/1.json", completion=completion)
        self.assert_refused("invalid gate record")

        self.rewrite("gates/1.json", completion=stored["completion"])
        self.override("r2", supersedes=first)
        self.assertFalse(self.status()["completion_possible"])
        with self.assertRaisesRegex(ContractError, "head task is not eligible: a"):
            self.api("publish_multi_task_outcome")
        self.assert_cold_boundary()


class MalformedReportTests(ReviewCase):
    def test_decision_on_a_damaged_report_is_a_contract_error(self) -> None:
        report = self.review(self.reviewed_result(), verdict="fail")
        record = self.direction_record(
            "r1", "review_dispute", report, LENS, finding_ids=["F1"], reason="no"
        )
        damaged = report.record
        del damaged["target"]["result_ref"]
        write_json(self.run_dir / "reviews/1.json", damaged)
        altered = self.stored("reviews/1.json")
        record["subject"] = f"review report {altered.ref} sha256:{altered.digest}"
        with self.assertRaisesRegex(ContractError, "^invalid review target$"):
            self.api("publish_multi_task_decision", record)


class RecoveryTests(FlowCase):
    def recovery(self) -> tuple[Any, ...]:
        state = self.status()["tasks"]["a"]
        self.assertFalse(state["retry_eligible"])
        return state["retry_blocker"], state["next_action"], state["review_blockers"]

    def test_succeeded_reviewed_task_names_its_next_review_step(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        missing = f"required review is missing: a: {LENS}"
        self.assertEqual(
            self.recovery(), ("review_missing", "record_review_report", [missing])
        )
        failed = self.review(result, verdict="fail")
        report = self.review(result)
        override = f"review override is required: a: {LENS}"
        self.assertEqual(
            self.recovery(),
            ("review_override_required", "reassess_or_decide", [override]),
        )
        decision = self.direction(
            "r1", "review_override", report, LENS, failed_report=failed, reason="ok"
        )
        self.assertEqual(
            self.recovery(),
            ("review_gate_required", "publish_report_and_gate", [GATE_REQUIRED]),
        )
        self.gate("a", cited=(citation(LENS, report, override=decision),))
        self.assertEqual(self.recovery(), ("not_retryable", None, []))
        self.assert_cold_boundary()

    def test_granted_exception_asks_for_a_new_gate(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        failed = self.review(result, verdict="fail", findings=[finding()])
        rejected = f"required review failed: a: {LENS}"
        self.assertEqual(
            self.recovery(),
            ("review_remediation_required", "reassess_or_decide", [rejected]),
        )
        self.direction("r1", "review_exception", failed, LENS, finding_ids=["F1"])
        self.assertEqual(
            self.recovery(),
            ("review_gate_required", "publish_report_and_gate", [GATE_REQUIRED]),
        )

    def test_disputes_ask_for_a_gate_only_once_no_blocker_is_left(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        findings = [finding(), finding(finding_id="F2")]
        failed = self.review(result, verdict="fail", findings=findings)
        scope = {"reason": "reviewer error"}
        self.direction(
            "r1", "review_dispute", failed, LENS, finding_ids=["F1"], **scope
        )
        self.assertEqual(self.recovery()[0], "review_remediation_required")
        self.direction(
            "r2", "review_dispute", failed, LENS, finding_ids=["F2"], **scope
        )
        self.assertEqual(self.recovery()[0], "review_gate_required")

    def test_one_excepted_lens_does_not_ask_for_a_gate_past_a_failed_one(
        self,
    ) -> None:
        both = requirement(LENS, OTHER, exceptions="blocking_p2")
        self.start([task("a", review=both)])
        self.claim("a")
        result = self.finish("a")
        excepted = self.review(result, verdict="fail", findings=[finding()])
        self.direction("r1", "review_exception", excepted, LENS, finding_ids=["F1"])
        for verdict, step in (
            ("fail", ("review_remediation_required", "reassess_or_decide")),
            # An inconclusive report does not settle that failure.
            ("inconclusive", ("review_remediation_required", "reassess_or_decide")),
        ):
            with self.subTest(verdict=verdict):
                self.review(result, lens=OTHER, verdict=verdict)
                self.assertEqual(self.recovery()[:2], step)

    def test_inconclusive_asks_for_a_re_review_unless_a_fix_is_directed(
        self,
    ) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        unsettled = self.review(result, verdict="inconclusive")
        self.assertEqual(
            self.recovery()[:2], ("review_missing", "record_review_report")
        )
        self.direction("r1", "review_remediation", unsettled, LENS)
        state = self.status()["tasks"]["a"]
        self.assertTrue(state["retry_eligible"])
        self.assertEqual(state["next_action"], "retry_task")

    def test_a_restarted_coordinator_can_cite_from_status_alone(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")

        def evidence() -> list[dict[str, Any]]:
            return self.fresh_status()["tasks"]["a"]["review_evidence"]

        self.assertEqual(evidence(), [{"lens": LENS, "decisions": []}])
        failed = self.review(result, verdict="fail")
        report = self.review(result)
        entry = evidence()[0]
        self.assertEqual(
            (entry["report"], entry["failed_report"]),
            (binding(report), binding(failed)),
        )
        loaded = [
            self.api("load_review_report", entry[key])
            for key in ("report", "failed_report")
        ]
        self.assertEqual(loaded, [report, failed])
        override = self.direction(
            "r1",
            "review_override",
            loaded[0],
            LENS,
            failed_report=loaded[1],
            reason="ok",
        )
        listed = evidence()[0]["decisions"][0]
        self.assertEqual(
            (listed["decision_type"], listed["ref"], listed["report"]),
            ("review_override", override.ref, binding(report)),
        )
        self.assertEqual(listed["scope"]["failed_report"], binding(failed))
        with self.assertRaisesRegex(
            ContractError, "^review report is not in this Run$"
        ):
            self.api("load_review_report", {**binding(report), "digest": "0" * 64})

    def test_status_carries_the_record_bindings_a_restart_needs(self) -> None:
        def stored(relative: str) -> dict[str, str]:
            return binding(self.stored(relative))

        def folder(name: str) -> list[dict[str, str]]:
            paths = sorted((self.run_dir / name).glob("*.json"))
            return [stored(f"{name}/{path.name}") for path in paths]

        self.reviewed_graph()
        self.assertEqual(self.fresh_status()["records"]["aggregations"], [])
        self.accept_a()
        self.claim("b", "ws-b")
        # An older report that nothing cites stays nameable.
        self.review(self.results["a"], verdict="inconclusive")
        self.review(self.results["a"])
        state = self.fresh_status()
        records = state["records"]
        for name in (
            "applicability",
            "workorders",
            "aggregations",
            "gates",
            "reviews",
        ):
            with self.subTest(name=name):
                self.assertEqual(records[name], folder(name))
        self.assertEqual(len(records["reviews"]), 3)
        self.assertEqual(
            records["decisions"],
            [
                {"decision_id": Path(found["ref"]).stem, **found}
                for found in folder("decisions")
            ],
        )
        done = {
            "claim": stored("tasks/a/claims/1.json"),
            "result": stored("tasks/a/results/1.json"),
        }
        self.assertEqual(state["tasks"]["a"]["attempts"], [done])
        # An open claim has no result; an unclaimed task has no attempts.
        self.assertEqual(
            state["tasks"]["b"]["attempts"],
            [{"claim": stored("tasks/b/claims/1.json")}],
        )
        self.assertNotIn("attempts", state["tasks"]["c"])

    def test_status_keeps_a_direction_made_on_an_older_report(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        failed = self.review(result, verdict="fail")
        self.direction("r1", "review_remediation", failed, LENS)
        self.review(result, verdict="inconclusive")
        listed = self.fresh_status()["tasks"]["a"]["review_evidence"][0]["decisions"][0]
        self.assertEqual(listed["report"], binding(failed))
        stored = binding(self.stored("decisions/r1.json"))
        self.assertEqual({key: listed[key] for key in stored}, stored)
        self.retry_reviewed(
            "a",
            result,
            self.api("load_review_report", listed["report"]),
            self.stored("decisions/r1.json"),
            workspace_id="ws-a",
        )

    def test_re_review_releases_a_claimed_dependent_without_removal(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.run_task("b")
        failed = self.fail_a()
        passed = self.review(self.results["a"])
        override = self.direction(
            "r1", "review_override", passed, LENS, failed_report=failed, reason="ok"
        )
        self.gate("a", "b", cited=(citation(LENS, passed, override=override),))
        self.assertIn("c", self.status()["ready"])

    def test_inconclusive_after_a_failure_still_asks_a_human(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        self.review(result, verdict="fail")
        self.review(result, verdict="inconclusive")
        rejected = f"required review failed: a: {LENS}"
        self.assertEqual(
            self.recovery(),
            ("review_remediation_required", "reassess_or_decide", [rejected]),
        )

    def test_non_independent_failure_asks_for_a_re_review(self) -> None:
        self.reviewed_graph()
        self.review(self.run_task("a"), verdict="fail", independent=False)
        self.assertEqual(
            self.recovery()[:2], ("review_missing", "record_review_report")
        )

    def test_dispute_overlapping_an_exception_still_asks_for_a_gate(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        findings = [finding(), finding(finding_id="F2")]
        failed = self.review(result, verdict="fail", findings=findings)
        self.direction("r1", "review_exception", failed, LENS, finding_ids=["F1", "F2"])
        self.direction(
            "r2", "review_dispute", failed, LENS, finding_ids=["F1"], reason="no"
        )
        self.assertEqual(self.recovery()[0], "review_gate_required")

    def test_superseded_exception_asks_for_no_gate(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        failed = self.review(result, verdict="fail", findings=[finding()])
        first = self.direction(
            "r1", "review_exception", failed, LENS, finding_ids=["F1"]
        )
        record = self.direction_record("r2", "review_remediation", failed, LENS)
        record["supersedes"] = [
            {
                "decision_id": "r1",
                "decision_ref": first.ref,
                "decision_digest": first.digest,
            }
        ]
        self.api("publish_multi_task_decision", record)
        state = self.status()["tasks"]["a"]
        self.assertEqual(
            (state["retry_eligible"], state["next_action"]), (True, "retry_task")
        )

    def test_exception_without_permission_asks_for_no_gate(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        failed = self.review(result, verdict="fail", findings=[finding()])
        self.direction("r1", "review_exception", failed, LENS, finding_ids=["F1"])
        self.assertEqual(self.recovery()[0], "review_remediation_required")

    def test_dispute_and_exception_together_ask_for_a_gate(self) -> None:
        self.reviewed_graph("blocking_p2")
        result = self.run_task("a")
        findings = [finding(), finding(finding_id="F2")]
        failed = self.review(result, verdict="fail", findings=findings)
        self.direction(
            "r1", "review_dispute", failed, LENS, finding_ids=["F1"], reason="no"
        )
        self.assertEqual(self.recovery()[0], "review_remediation_required")
        self.direction("r2", "review_exception", failed, LENS, finding_ids=["F2"])
        self.assertEqual(self.recovery()[0], "review_gate_required")

    def test_larger_of_two_overlapping_disputes_is_tried_first(self) -> None:
        self.reviewed_graph()
        result = self.run_task("a")
        findings = [finding(), finding(finding_id="F2")]
        failed = self.review(result, verdict="fail", findings=findings)
        for number, ids in (("r1", ["F1"]), ("r2", ["F1", "F2"])):
            self.direction(
                number, "review_dispute", failed, LENS, finding_ids=ids, reason="no"
            )
        self.assertEqual(self.recovery()[0], "review_gate_required")

    def test_out_of_scope_result_is_not_told_to_publish_a_gate(self) -> None:
        self.reviewed_graph()
        claim = self.claim("a", "ws-a")
        out = self.root / claim.record["output_ref"]
        out.mkdir(parents=True)
        (out / "bad name.txt").write_text("x\n")
        result = self.finish("a", workspace_id="ws-a")
        self.assertTrue(result.record["scope_violations"])
        report = self.review(result)
        self.results["a"] = result
        self.assertEqual(self.recovery()[:2], ("not_retryable", None))
        with self.assertRaisesRegex(ContractError, "scope violations"):
            self.gate("a", cited=(citation(LENS, report),))
        self.review(result, verdict="inconclusive")
        self.assertEqual(
            self.recovery()[:2], ("review_remediation_required", "reassess_or_decide")
        )


class WatermarkTests(FlowCase):
    def test_first_claim_before_reviews_has_no_marker(self) -> None:
        self.reviewed_graph()
        self.claim("d", "ws-d")
        self.assertNotIn("review_seq", self.claim_record("d"))
        self.accept_a()
        self.claim("b", "ws-b")
        self.assertEqual(self.claim_record("b")["review_seq"], 1)
        self.assert_cold_boundary()

    def test_invalid_claim_markers_are_refused(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.claim("b", "ws-b")
        for value in (True, 1.0, 0, "1", 9):
            with self.subTest(value=value):
                self.rewrite("tasks/b/claims/1.json", review_seq=value)
                self.assert_refused("invalid claim record: b")

    def test_claim_prefix_is_checked_against_bound_gate(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.claim("b", "ws-b")
        record = self.claim_record("b")
        del record["review_seq"]
        write_json(self.run_dir / "tasks/b/claims/1.json", record)
        self.assert_refused("invalid claim record: b")

    def test_claim_prefix_precedes_its_own_result_review(self) -> None:
        result = self.reviewed_result()
        review = self.review(result)
        claim = self.stored("tasks/a/claims/1.json")
        claim.record["review_seq"] = 1
        attempt = SimpleNamespace(claim=claim, result=result)
        tasks: Any = {"a": SimpleNamespace(attempts=[attempt])}
        with self.assertRaisesRegex(ContractError, "^invalid review sequence$"):
            validate_stored_review(review, tasks)

    def test_replay_rejects_claim_that_crossed_unaccepted_failure(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.claim("b", "ws-b")
        self.fail_a()
        self.assert_cold_boundary()
        self.rewrite("tasks/b/claims/1.json", review_seq=2)
        self.assert_refused("invalid claim record: b")

    def test_retry_cannot_move_its_prefix_backward(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.review(self.results["a"], lens="code_quality")
        self.claim("b", "ws-b")
        first = self.finish("b", "failed", workspace_id="ws-b")
        work = self.stored("workorders/1.json")
        self.api(
            "retry_task",
            "b",
            workspace_id="ws-b",
            capabilities=self.claim_record("b")["capabilities"],
            expected_result_ref=first.ref,
            expected_result_digest=first.digest,
            expected_workorder_ref=work.ref,
            expected_workorder_digest=work.digest,
        )
        self.assertEqual(self.claim_record("b", 2)["review_seq"], 2)
        self.rewrite("tasks/b/claims/2.json", review_seq=1)
        with self.assertRaises(ContractError):
            self.status()

    def test_same_revision_independent_claims_have_no_invented_order(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.claim("b", "ws-b")
        self.review(self.results["a"], lens="code_quality")
        self.claim("d", "ws-d")
        self.rewrite("tasks/b/claims/1.json", review_seq=2)
        self.rewrite("tasks/d/claims/1.json", review_seq=1)
        self.assertEqual(self.status()["tasks"]["d"]["state"], "missing")

    def test_later_revision_claim_cannot_have_an_earlier_prefix(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.review(self.results["a"], lens="code_quality")
        self.claim("b", "ws-b")
        self.new_revision(2, self.decision, self.applicability, self.tasks)
        self.claim("d", "ws-d")
        self.status()
        self.rewrite("tasks/d/claims/1.json", review_seq=1)
        self.assert_refused("invalid claim record: d")

    def test_gate_cannot_precede_a_claim_it_accounts_for(self) -> None:
        self.reviewed_graph()
        self.accept_a()
        self.review(self.results["a"], lens="code_quality")
        self.run_task("b")
        report = self.stored("reviews/1.json")
        self.gate("a", "b", cited=(citation(LENS, report),))
        self.rewrite("gates/2.json", review_seq=1)
        self.assert_refused("invalid gate record")


if __name__ == "__main__":
    unittest.main()
