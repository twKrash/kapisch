"""Reports, gates, the Outcome and its closure validation through the public API."""

from __future__ import annotations

import hashlib
import re
import unittest
from typing import Any

from kapisch_core import multi_task
from kapisch_core.task_contract import ContractError, validate_outcome
from multi_task_fixtures import (
    MultiTaskCase,
    gate_task,
    reuse_assessment,
    task,
    write_json,
)

DECISION_STALE = "gate decision set differs from the current decisions"


class AggregationCase(MultiTaskCase):
    """Tasks A and B (B depends on A) under decision d1."""

    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B", depends_on=["A"])])

    def refuses(self, message: str, call: Any, *args: Any, **kwargs: Any) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            call(*args, **kwargs)

    def report_with(self, **fields: Any) -> Any:
        return self.publish_report(1, **fields)

    def entries(self) -> list[dict[str, Any]]:
        return self.current_report_entries()

    def with_entry(self, task_id: str, **changes: Any) -> list[dict[str, Any]]:
        return [
            {**entry, **changes} if entry["task_id"] == task_id else entry
            for entry in self.entries()
        ]


class ReportTests(AggregationCase):
    def test_a_report_may_be_published_while_results_are_outstanding(self) -> None:
        self.claim("A")
        report = self.publish_report(1)
        self.assertEqual(
            {e["task_id"]: e["status"] for e in report.record["tasks"]},
            {"A": "missing", "B": "not_started"},
        )
        self.assertTrue(report.ref.endswith("/aggregations/1.json"))

    def test_a_lagging_status_is_accepted(self) -> None:
        self.claim("A")
        self.finish("A")
        for status in ("missing", "not_started"):
            with self.subTest(status=status):
                entries = self.with_entry("A", status=status)
                for entry in entries:
                    if entry["task_id"] == "A":
                        entry.pop("result_ref")
                        entry.pop("result_digest")
                        if status == "not_started":
                            entry.pop("claim_ref")
                            entry.pop("claim_digest")
                self.assertTrue(
                    self.publish_report(1 if status == "missing" else 2, entries)
                )

    def test_status_never_runs_ahead_of_persisted_state(self) -> None:
        self.refuses(
            "aggregation status is ahead of persisted state",
            self.report_with,
            entries=self.with_entry("A", status="missing"),
        )
        self.claim("A")
        entries = self.with_entry("A", status="succeeded")
        self.refuses(
            "terminal aggregation status must equal the persisted result",
            self.report_with,
            entries=entries,
        )

    def test_terminal_status_is_exact_and_needs_a_result_ref(self) -> None:
        self.claim("A")
        self.finish("A", "failed")
        entries = self.with_entry("A", status="succeeded")
        self.refuses(
            "terminal aggregation status must equal the persisted result",
            self.report_with,
            entries=entries,
        )
        entries = self.entries()
        for entry in entries:
            if entry["task_id"] == "A":
                entry.pop("result_ref")
                entry.pop("result_digest")
        self.refuses(
            "terminal aggregation status needs result_ref",
            self.report_with,
            entries=entries,
        )

    def test_coverage_is_exact(self) -> None:
        entries = self.entries()
        coverage = "aggregation does not cover every task ever published"
        self.refuses(coverage, self.report_with, entries=entries[:1])
        self.refuses(
            coverage,
            self.report_with,
            entries=[*entries, {**entries[0], "task_id": "ghost"}],
        )
        self.refuses(coverage, self.report_with, entries=[*entries, entries[0]])

    def test_refs_digests_and_in_head_are_exact(self) -> None:
        self.claim("A")
        mismatch = "aggregation reference or digest does not match persisted bytes"
        for field, value in (
            ("claim_digest", "1" * 64),
            ("claim_ref", ".kapisch/other"),
        ):
            with self.subTest(field=field):
                self.refuses(
                    mismatch,
                    self.report_with,
                    entries=self.with_entry("A", **{field: value}),
                )
        self.refuses(
            "aggregation in_head does not match the head WorkOrder",
            self.report_with,
            entries=self.with_entry("B", in_head=False),
        )
        self.refuses(
            mismatch,
            self.report_with,
            entries=self.with_entry("B", claim_ref="x", claim_digest="y"),
        )

    def test_the_report_must_name_the_head(self) -> None:
        old = self.stored("workorders/1.json")
        decision, applicability = self.approve("d2")
        self.new_revision(
            2,
            decision,
            applicability,
            [task("A"), task("B", depends_on=["A"]), task("C")],
        )
        self.refuses(
            "aggregation does not name the head WorkOrder",
            self.report_with,
            workorder_ref=old.ref,
            workorder_digest=old.digest,
        )
        self.refuses(
            "aggregation does not name the head WorkOrder",
            self.report_with,
            workorder_digest="2" * 64,
        )

    def test_every_task_ever_published_is_covered_including_removed_ones(self) -> None:
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("A")])
        report = self.publish_report(1)
        entries = {e["task_id"]: e for e in report.record["tasks"]}
        self.assertEqual(
            (entries["B"]["in_head"], entries["A"]["in_head"]), (False, True)
        )

    def test_header_rules(self) -> None:
        base = {"sequence": 2}
        self.refuses(
            "aggregation sequence does not match its slot", self.report_with, **base
        )
        self.refuses(
            "aggregation sequence does not match its slot",
            self.report_with,
            sequence=True,
        )
        self.refuses(
            "aggregation run mismatch",
            self.report_with,
            run_id="b0000000-0000-4000-8000-000000000002",
        )
        self.refuses("invalid aggregation report fields", self.report_with, surprise=1)
        self.refuses("invalid aggregation lists", self.report_with, contradictions="no")
        self.refuses("invalid aggregation tasks", self.report_with, entries={"A": 1})
        self.refuses(
            "invalid aggregation task entry",
            self.report_with,
            entries=[{"task_id": "A"}],
        )
        self.refuses(
            "invalid aggregation trigger",
            self.report_with,
            trigger={"text": "t", "ref": "x"},
        )
        self.refuses("invalid aggregation trigger", self.report_with, trigger=["t"])
        self.refuses(
            "invalid aggregation trigger text", self.report_with, trigger={"text": " "}
        )
        self.refuses(
            "record must be a JSON object", self.api, "record_aggregation", ["x"]
        )

    def test_trigger_reference_must_match_persisted_bytes(self) -> None:
        decision = self.stored("decisions/d1.json")
        trigger = {
            "text": "decision changed",
            "ref": decision.ref,
            "digest": decision.digest,
        }
        self.assertEqual(self.report_with(trigger=trigger).record["trigger"], trigger)
        self.refuses(
            "aggregation trigger does not match persisted bytes",
            self.publish_report,
            2,
            trigger={**trigger, "digest": "3" * 64},
        )

    def test_trigger_reference_stays_inside_this_run(self) -> None:
        other = multi_task.create_multi_task_run(self.root, source_root=self.root)
        digest = hashlib.sha256((self.root / other).read_bytes()).hexdigest()
        self.refuses(
            "invalid aggregation trigger",
            self.publish_report,
            1,
            trigger={"text": "t", "ref": other, "digest": digest},
        )
        self.assertFalse((self.run_dir / "aggregations/1.json").exists())

    def test_trigger_alias_outside_this_run_is_refused(self) -> None:
        decision = self.stored("decisions/d1.json")
        (self.root / "foreign-trigger.json").symlink_to(self.root / decision.ref)
        self.refuses(
            "invalid aggregation trigger",
            self.publish_report,
            1,
            trigger={
                "text": "t",
                "ref": "foreign-trigger.json",
                "digest": decision.digest,
            },
        )
        self.assertFalse((self.run_dir / "aggregations/1.json").exists())

    def test_trigger_symlink_into_another_run_is_refused(self) -> None:
        other = multi_task.create_multi_task_run(self.root, source_root=self.root)
        out = self.root / self.claim("A").record["output_ref"]
        out.mkdir(parents=True)
        (out / "trigger.json").symlink_to(self.root / other)
        ref = f"{out.relative_to(self.root).as_posix()}/trigger.json"
        digest = hashlib.sha256((self.root / other).read_bytes()).hexdigest()
        self.refuses(
            "invalid aggregation trigger",
            self.publish_report,
            1,
            trigger={"text": "t", "ref": ref, "digest": digest},
        )
        self.assertFalse((self.run_dir / "aggregations/1.json").exists())

    def test_evidence_refs_cite_only_persisted_evidence(self) -> None:
        claim = self.claim("A")
        out = self.root / claim.record["output_ref"]
        out.mkdir(parents=True)
        (out / "note.txt").write_text("evidence\n")
        result = self.finish("A")
        cited = result.record["evidence"]
        entries = self.with_entry("A", evidence_refs=cited)
        self.assertEqual(
            self.report_with(entries=entries).record["tasks"][0]["evidence_refs"], cited
        )
        forged = self.with_entry(
            "A", evidence_refs=[{"ref": cited[0]["ref"], "sha256": "4" * 64}]
        )
        self.refuses(
            "aggregation evidence does not match the persisted result",
            self.publish_report,
            2,
            forged,
        )
        malformed = self.with_entry("A", evidence_refs=[5])
        self.refuses(
            "aggregation evidence does not match the persisted result",
            self.publish_report,
            2,
            malformed,
        )

    def test_publication_is_idempotent_and_slots_are_contiguous(self) -> None:
        first = self.report_with()
        again = self.report_with()
        self.assertEqual((first.ref, first.digest), (again.ref, again.digest))
        self.refuses(
            "record already exists with different bytes",
            self.report_with,
            trigger={"text": "other"},
        )


class GateTests(AggregationCase):
    def setUp(self) -> None:
        super().setUp()
        self.claim("A")
        self.result = self.finish("A")
        self.publish_report(1)

    def tasks(self, **eligibility: Any) -> list[dict[str, Any]]:
        return [
            gate_task("A", "eligible", self.result),
            gate_task("B", "pending"),
        ]

    def gate(self, tasks: Any = None, **fields: Any) -> Any:
        return self.publish_gate(1, self.tasks() if tasks is None else tasks, **fields)

    def test_a_valid_gate_is_numbered_by_its_report(self) -> None:
        stored = self.gate()
        self.assertTrue(stored.ref.endswith("/gates/1.json"))
        self.assertEqual(self.gate().digest, stored.digest)

    def test_the_report_must_exist_and_match(self) -> None:
        missing = "gate judges a missing aggregation report"
        report = self.stored("aggregations/1.json")
        for fields in ({"report_ref": report.ref + "x"}, {"report_digest": "5" * 64}):
            with self.subTest(fields=fields):
                gate = {
                    "report_ref": report.ref,
                    "report_digest": report.digest,
                    "tasks": self.tasks(),
                    "issues": [],
                    **fields,
                }
                self.refuses(missing, self.api, "record_gate", gate)

    def test_sparse_numbering_and_a_newer_report_than_every_gate(self) -> None:
        self.gate()
        self.publish_report(2)
        self.publish_report(3)
        self.publish_gate(3, self.tasks())
        self.refuses(
            "gate must judge a newer report than every existing gate",
            self.publish_gate,
            2,
            self.tasks(),
        )
        self.assertEqual(self.status()["awaiting_gate"], False)

    def test_coverage_is_required(self) -> None:
        coverage = "gate does not cover every task in its report"
        self.refuses(coverage, self.gate, self.tasks()[:1])
        self.refuses(coverage, self.gate, [*self.tasks(), self.tasks()[0]])
        self.refuses(
            "invalid gate tasks",
            self.gate,
            [*self.tasks(), gate_task("ghost", "pending")],
        )

    def test_eligibility_rules(self) -> None:
        self.refuses(
            "eligible task is not succeeded in the report",
            self.gate,
            [
                gate_task("A", "eligible", self.result),
                {**gate_task("B", "eligible", self.result), "task_id": "B"},
            ],
        )
        bad = {
            **gate_task("A", "eligible", self.result),
            "accepted_result_digest": "6" * 64,
        }
        self.refuses(
            "accepted result differs from the persisted result",
            self.gate,
            [bad, gate_task("B", "pending")],
        )
        self.refuses(
            "invalid gate tasks",
            self.gate,
            [{**gate_task("A", "eligible"), "reason": "x"}, gate_task("B", "pending")],
        )
        self.refuses(
            "invalid gate tasks",
            self.gate,
            [gate_task("A", "pending", self.result), gate_task("B", "pending")],
        )
        self.refuses(
            "invalid gate tasks",
            self.gate,
            [{**gate_task("A", "done"), "reason": "x"}, gate_task("B", "pending")],
        )
        self.refuses(
            "invalid gate task reason",
            self.gate,
            [{**gate_task("A", "pending"), "reason": " "}, gate_task("B", "pending")],
        )

    def test_a_result_with_violations_cannot_be_eligible(self) -> None:
        self.publish_gate(1, self.tasks())
        self.claim("B", "ws-b")
        out = self.root / self.stored("tasks/B/claims/1.json").record["output_ref"]
        out.mkdir(parents=True)
        (out / "bad name.txt").write_text("x\n")
        result = self.finish("B", workspace_id="ws-b")
        self.assertTrue(result.record["scope_violations"])
        self.publish_report(2)
        tasks = [
            gate_task("A", "eligible", self.result),
            gate_task("B", "eligible", result),
        ]
        self.refuses("eligible task has scope violations", self.publish_gate, 2, tasks)
        tasks[1] = gate_task("B", "ineligible")
        self.assertTrue(self.publish_gate(2, tasks))

    def test_issues(self) -> None:
        bad = "invalid gate issue"
        for issue in (
            {"description": "d", "affected_task_ids": []},
            {"description": "d", "affected_task_ids": ["ghost"]},
            {"description": "d", "run_wide": False},
            {"description": "d", "run_wide": True, "affected_task_ids": ["A"]},
            {"description": "d"},
            {"affected_task_ids": ["A"]},
            ["A"],
        ):
            with self.subTest(issue=issue):
                with self.assertRaises(ContractError) as caught:
                    self.gate(issues=[issue])
                self.assertIn(
                    caught.exception.args[0], {bad, "invalid gate issue description"}
                )
        issues = [
            {"description": "d", "affected_task_ids": ["B"]},
            {"description": "w", "run_wide": True},
        ]
        self.assertEqual(self.gate(issues=issues).record["issues"], issues)

    def test_completion_must_match_the_current_decisions(self) -> None:
        completion = {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }
        stale = {**completion, "decision_set": []}
        self.refuses(DECISION_STALE, self.gate, completion=stale)
        for broken in (
            {**completion, "complete": False},
            {**completion, "extra": 1},
            {"complete": True},
        ):
            with self.subTest(completion=broken):
                self.refuses("invalid gate completion", self.gate, completion=broken)
        self.refuses(
            "invalid gate completion reason",
            self.gate,
            completion={**completion, "reason": ""},
        )
        self.assertEqual(
            self.gate(completion=completion).record["completion"], completion
        )

    def test_gate_shape(self) -> None:
        self.refuses(
            "invalid gate fields",
            self.api,
            "record_gate",
            {**self.gate_record(), "extra": 1},
        )
        self.refuses("record must be a JSON object", self.api, "record_gate", "gate")
        self.refuses(
            "invalid gate tasks",
            self.api,
            "record_gate",
            {**self.gate_record(), "tasks": "x"},
        )

    def gate_record(self) -> dict[str, Any]:
        report = self.stored("aggregations/1.json")
        return {
            "report_ref": report.ref,
            "report_digest": report.digest,
            "tasks": self.tasks(),
            "issues": [],
        }


class OutcomeCase(AggregationCase):
    def ready(self) -> int:
        """A and B accepted; the next gate number is returned."""
        return self.finish_all() + 1

    def refuse_publication(self, message: str) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.api("publish_multi_task_outcome")
        self.assertFalse((self.run_dir / "outcome.json").exists())
        self.assertFalse(self.status()["completion_possible"])


class OutcomeConditionTests(OutcomeCase):
    def test_a_completable_run_closes_and_validates(self) -> None:
        number = self.ready()
        self.complete(number)
        self.assertTrue(self.status()["completion_possible"])
        outcome = self.api("publish_multi_task_outcome")
        self.assertTrue(outcome.ref.endswith("/outcome.json"))
        record = outcome.record
        self.assertEqual(record["run_id"], self.run_id)
        self.assertEqual(record["gate_ref"], self.stored(f"gates/{number}.json").ref)
        self.assertEqual(record["decision_set"], self.decision_set())
        self.assertEqual(
            [(t["task_id"], t["disposition"]) for t in record["tasks"]],
            [("A", "accepted"), ("B", "accepted")],
        )
        self.assertEqual(self.fresh_validate_outcome(), record)
        self.assertEqual(
            validate_outcome(
                self.root, self.run_ref, source_root=self.root, capabilities={}
            ),
            record,
        )

    def test_1_the_latest_gate_must_declare_completion(self) -> None:
        number = self.ready()
        self.publish_report(number)
        self.publish_gate(number, self._accepting_gate_tasks())
        self.refuse_publication("latest gate does not declare completion")

    def test_2_the_gate_must_judge_the_latest_report(self) -> None:
        number = self.ready()
        self.complete(number)
        self.publish_report(number + 1)
        self.refuse_publication("latest gate does not judge the latest report")

    def test_3_the_latest_report_must_be_current(self) -> None:
        number = self.ready()
        self.complete(number)
        decision, applicability = self.approve("d2")
        self.new_revision(
            2,
            decision,
            applicability,
            [task("A"), task("B", depends_on=["A"]), task("C")],
        )
        self.refuse_publication("latest report is not current")

    def test_4_every_claim_needs_a_result_including_removed_tasks(self) -> None:
        self.claim("A")
        a_result = self.finish("A")
        self.publish_report(1)
        self.publish_gate(
            1, [gate_task("A", "eligible", a_result), gate_task("B", "pending")]
        )
        self.claim("B")
        decision, applicability = self.approve("d2")
        revision = self.new_revision(2, decision, applicability, [task("A")])
        self.publish_report(2)
        tasks = [
            {
                **gate_task("A", "eligible", a_result),
                "carry_forward": reuse_assessment(a_result, revision),
            },
            gate_task("B", "pending"),
        ]
        completion = {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }
        self.publish_gate(2, tasks, completion=completion)
        self.refuse_publication("claim has no result: B")
        self.finish("B", "cancelled")
        self.publish_report(3)
        self.publish_gate(3, tasks, completion=completion)
        outcome = self.api("publish_multi_task_outcome")
        dispositions = {t["task_id"]: t["disposition"] for t in outcome.record["tasks"]}
        self.assertEqual(dispositions, {"A": "accepted", "B": "removed"})
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)

    def test_4_a_claim_for_a_task_that_never_appeared_fails_closed(self) -> None:
        number = self.ready()
        self.complete(number)
        write_json(self.run_dir / "tasks/ghost/claims/1.json", {"ghost": True})
        with self.assertRaisesRegex(ContractError, "ghost"):
            self.api("publish_multi_task_outcome")

    def test_5_every_head_task_must_be_eligible(self) -> None:
        number = self.ready()
        self.publish_report(number)
        completion = {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }
        tasks = self._accepting_gate_tasks()
        tasks[1] = gate_task("B", "ineligible")
        self.publish_gate(number, tasks, completion=completion)
        self.refuse_publication("head task is not eligible: B")

    def test_5_an_out_of_scope_head_task_blocks_completion_until_removed(self) -> None:
        decision, applicability = self.approve("d2")
        self.new_revision(
            2,
            decision,
            applicability,
            [
                task("A"),
                task("B", depends_on=["A"]),
                task("O", scope_result="out_of_scope"),
            ],
        )
        number = self.ready()
        self.complete(number)
        self.refuse_publication("head task is not eligible: O")

    def test_6_the_gate_lists_no_issues(self) -> None:
        number = self.ready()
        self.complete(number, issues=[{"description": "open", "run_wide": True}])
        self.refuse_publication("latest gate lists open issues")

    def test_7_a_decision_after_the_gate_makes_it_stale(self) -> None:
        number = self.ready()
        self.complete(number)
        self.new_decision("d2")
        self.refuse_publication(DECISION_STALE)
        # COMPLETE-1: one more report and gate carry the new decision set.
        self.complete(number + 1)
        self.assertTrue(self.api("publish_multi_task_outcome"))

    def test_7_a_superseded_head_decision_blocks_completion(self) -> None:
        first = self.stored("decisions/d1.json")
        edge = {
            "decision_id": "d1",
            "decision_ref": first.ref,
            "decision_digest": first.digest,
        }
        number = self.ready()
        self.new_decision("d2", supersedes=[edge])
        self.complete(number)
        with self.assertRaisesRegex(ContractError, "superseded"):
            self.api("publish_multi_task_outcome")

    def test_8_a_newer_applicability_blocks_until_the_head_binds_it(self) -> None:
        number = self.ready()
        decision, applicability = self.approve("d2")
        self.complete(number)
        self.refuse_publication(
            "an applicability record is newer than the head WorkOrder's"
        )
        revision = self.new_revision(
            2, decision, applicability, [task("A"), task("B", depends_on=["A"])]
        )
        self.complete(number + 1, carry_to=revision)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)

    def test_the_decision_wins_the_race_with_the_outcome_and_vice_versa(self) -> None:
        number = self.ready()
        self.complete(number)
        self.new_decision("d2")
        self.refuse_publication(DECISION_STALE)
        self.complete(number + 1)
        self.api("publish_multi_task_outcome")
        with self.assertRaisesRegex(ContractError, "^Run is closed by an Outcome$"):
            self.new_decision("d3")


class ClosedRunTests(OutcomeCase):
    def setUp(self) -> None:
        super().setUp()
        self.outcome = self.close_run()

    def test_every_record_type_is_refused_even_as_a_byte_identical_retry(self) -> None:
        closed = "Run is closed by an Outcome"
        decision = self.stored("decisions/d1.json").record
        applicability = self.stored("applicability/1.json").record
        revision = self.stored("workorders/1.json").record
        report = self.stored("aggregations/1.json").record
        gate = self.stored("gates/1.json").record
        result = {"status": "succeeded", "worker_invoked": True, "reason": "fixture"}
        calls = {
            "decision": ("publish_multi_task_decision", (decision,), {}),
            "applicability": ("publish_multi_task_applicability", (applicability,), {}),
            "revision": ("publish_workorder_revision", (revision,), {}),
            "claim": (
                "claim_task",
                ("A",),
                {"workspace_id": "ws-A", "capabilities": {}},
            ),
            "result": (
                "record_attempt_result",
                ("A", result),
                {"workspace_id": "ws-A", **self.claim_binding("A")},
            ),
            "aggregation": ("record_aggregation", (report,), {}),
            "gate": ("record_gate", (gate,), {}),
            "outcome": ("publish_multi_task_outcome", (), {}),
        }
        for label, (name, args, kwargs) in calls.items():
            with self.subTest(record=label):
                self.refuses(closed, self.api, name, *args, **kwargs)

    def test_validate_outcome_matches_in_a_fresh_process(self) -> None:
        self.assertEqual(self.fresh_validate_outcome(), self.outcome.record)

    def test_tampering_with_a_bound_record_fails(self) -> None:
        last = len(list((self.run_dir / "gates").glob("*.json")))
        for relative in (
            "workorders/1.json",
            f"aggregations/{last}.json",
            f"gates/{last}.json",
            "tasks/A/claims/1.json",
            "tasks/B/results/1.json",
        ):
            with self.subTest(record=relative):
                path = self.run_dir / relative
                original = path.read_bytes()
                path.write_bytes(original.rstrip(b"\n") + b" \n")
                try:
                    with self.assertRaises(ContractError):
                        validate_outcome(
                            self.root,
                            self.run_ref,
                            source_root=self.root,
                            capabilities={},
                        )
                finally:
                    path.write_bytes(original)
        self.assertEqual(self.fresh_validate_outcome(), self.outcome.record)

    def test_a_hand_written_later_record_fails(self) -> None:
        later = {
            "decisions/d9.json": self.decision_record("d9"),
            "applicability/2.json": {"x": 1},
            "workorders/2.json": {"x": 1},
            "aggregations/99.json": {"x": 1},
            "gates/99.json": {"x": 1},
        }
        for relative, record in later.items():
            with self.subTest(record=relative):
                path = self.run_dir / relative
                write_json(path, record)
                try:
                    with self.assertRaises(ContractError):
                        validate_outcome(
                            self.root,
                            self.run_ref,
                            source_root=self.root,
                            capabilities={},
                        )
                finally:
                    path.unlink()
        self.assertEqual(self.fresh_validate_outcome(), self.outcome.record)

    def test_governing_input_drift_after_the_outcome_is_not_rejudged(self) -> None:
        (self.root / "docs/spec.md").write_text("changed after the Outcome\n")
        self.assertEqual(self.fresh_validate_outcome(), self.outcome.record)

    def test_a_run_without_an_outcome_does_not_validate(self) -> None:
        moved = self.scratch / "outcome.moved"
        (self.run_dir / "outcome.json").rename(moved)
        try:
            self.refuses(
                "Run has no Outcome",
                validate_outcome,
                self.root,
                self.run_ref,
                source_root=self.root,
                capabilities={},
            )
        finally:
            moved.rename(self.run_dir / "outcome.json")


if __name__ == "__main__":
    unittest.main()
