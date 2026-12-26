"""Cold replay of record bindings and aggregation triggers as order evidence."""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any

from effect_fixtures import PUSH, edge
from kapisch_core import _multi_task_precedence
from kapisch_core._task_artifacts import ContractError
from multi_task_fixtures import reuse_assessment, task, write_json
from multi_task_replay_fixtures import _PENDING, EvidenceCase
from multi_task_review_fixtures import binding, citation, requirement, reviewed_entry
from test_multi_task_review_flow import LENS


class PrerequisiteBindingTests(EvidenceCase):
    def reassessed_revision(self) -> None:
        """Revision 2 binds applicability slot 3; slot 2's approval supersedes r1."""
        self.start_tasks(task("a", review=requirement(LENS)))
        result = self.run_task("a")
        direction = self.directed(result)
        self.approve("d2", supersedes=[edge(direction)])
        reassessed = self.new_applicability(self.decision, reason="reassessed")
        self.tasks.append(task("c"))
        self.new_revision(2, self.decision, reassessed, self.tasks)

    def test_earlier_applicability_slots_floor_a_claim(self) -> None:
        self.reassessed_revision()
        self.claim("c", "ws-c")
        self.assert_cold_boundary()
        self.unmark("tasks/c/claims/1.json")
        self.assert_cold_refusal("invalid claim record: c")
        with self.assertRaisesRegex(ContractError, "^invalid claim record: c$"):
            self.finish("c", workspace_id="ws-c")

    def test_earlier_applicability_slots_floor_a_gate(self) -> None:
        self.reassessed_revision()
        self.gate()
        # c binds gate 2, so rewriting gate 1 leaves every claim binding intact.
        self.gate()
        self.assert_cold_boundary()
        self.run_task("c")
        passed = self.review(self.results["a"])
        override = self.direction(
            "r2",
            "review_override",
            passed,
            LENS,
            failed_report=self.stored("reviews/1.json"),
            reason="fixed",
        )
        accepted = reviewed_entry(
            "a", self.results["a"], citation(LENS, passed, override=override)
        )
        accepted["carry_forward"] = reuse_assessment(
            self.results["a"], self.stored("workorders/2.json")
        )
        self.publish_report(3)
        self.publish_gate(
            3,
            [accepted, reviewed_entry("c", self.results["c"])],
            completion=self.completion(),
        )
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        self.unmark("gates/1.json")
        self.assert_cold_refusal(closed=True)

    def triggered_gate(self, named: Any) -> None:
        self.publish_report(1, trigger={"text": "fixture", **binding(named)})
        self.publish_gate(1, [{"task_id": "a", **_PENDING}])
        self.number = 1

    def test_a_trigger_naming_a_record_floors_its_gate(self) -> None:
        kinds = ("decision", "review", "applicability", "workorder", "result")
        for kind in kinds:
            with self.subTest(kind=kind):
                self.setUp()
                self.start_tasks(task("a", review=requirement(LENS)))
                result = self.run_task("a")
                direction = self.directed(result)
                named = direction

                if kind == "review":
                    named = self.stored("reviews/1.json")
                if kind in ("applicability", "workorder"):
                    approval = self.approve("d2", supersedes=[edge(direction)])
                    named = approval[1]
                    if kind == "workorder":
                        named = self.new_revision(2, *approval, self.tasks)
                if kind == "result":
                    # A remediation claim's result proves the claim and its floor.
                    report = self.stored("reviews/1.json")
                    self.retry_reviewed(
                        "a", result, report, direction, workspace_id="ws-a"
                    )
                    named = self.finish("a", workspace_id="ws-a")
                self.triggered_gate(named)
                self.assert_cold_boundary()
                self.unmark("gates/1.json")
                self.assert_cold_refusal()

    def test_triggers_of_earlier_aggregations_count_and_close(self) -> None:
        self.start_tasks(task("a", review=requirement(LENS)))
        result = self.run_task("a")
        direction = self.directed(result)
        self.publish_report(1, trigger={"text": "fixture", **binding(direction)})
        self.publish_report(2)
        self.publish_gate(2, [{"task_id": "a", **_PENDING}])
        self.number = 2
        passed = self.review(result)
        override = self.direction(
            "r2",
            "review_override",
            passed,
            LENS,
            failed_report=self.stored("reviews/1.json"),
            reason="fixed",
        )
        self.close("a", cited=(citation(LENS, passed, override=override),))
        self.unmark("gates/2.json")
        self.assert_cold_refusal(closed=True)

    def test_later_records_and_mutable_triggers_are_not_evidence(self) -> None:
        self.start_tasks(task("a", review=requirement(LENS)))
        self.claim("a", "ws-a")
        claim = self.stored("tasks/a/claims/1.json").record
        note = self.run_dir / f"tasks/a/outputs/{claim['attempt_id']}/note.json"
        note.parent.mkdir(parents=True)
        write_json(note, {"note": "as published"})
        result = self.finish("a", workspace_id="ws-a")
        mutable = self.stored(note.relative_to(self.run_dir).as_posix())
        self.triggered_gate(mutable)
        direction = self.directed(result)
        # All later than gate 1 and bound by nothing before it.
        self.approve("d2", supersedes=[edge(direction)])
        self.new_applicability(self.decision, reason="reassessed")
        self.publish_report(2, trigger={"text": "fixture", **binding(direction)})
        self.assertNotIn("review_seq", self.stored("gates/1.json").record)
        self.assert_cold_boundary()
        write_json(note, {"note": "rewritten"})
        self.assert_cold_boundary()
        note.unlink()
        self.assert_cold_boundary()


class TriggerChainTests(EvidenceCase):
    """A trigger orders any stored record before its aggregation."""

    def chain(self, named: Any = None) -> None:
        """A review after a's claim, gate 1, aggregation 2 naming ``named(result)``
        (gate 1 by default), revision 2 and claim c on gate 1. No claim of revision 1
        saw a review, so only the trigger can floor c."""
        self.start_tasks(task("a"))
        result = self.run_task("a")
        self.review(result)
        self.gate()
        self.named = self.stored("gates/1.json") if named is None else named(result)
        self.publish_report(2, trigger={"text": "fixture", **binding(self.named)})
        self.tasks.append(task("c"))
        self.new_revision(2, self.decision, self.applicability, self.tasks)
        self.claim("c", "ws-c")
        self.assert_cold_boundary()

    def forget_gate(self) -> None:
        record = self.stored("tasks/c/claims/1.json").record
        del record["review_seq"]
        record.update(gate_ref=None, gate_digest=None)
        write_json(self.run_dir / "tasks/c/claims/1.json", record)

    def test_a_trigger_orders_any_record_before_a_later_revision(self) -> None:
        kinds = {
            # A claim bound to no gate precedes gate 1, so the gate is impossible too.
            "gate": (None, "invalid gate record"),
            "review": (
                lambda result: self.stored("reviews/1.json"),
                "invalid claim record: c",
            ),
        }
        for kind, (named, message) in kinds.items():
            with self.subTest(kind=kind):
                self.setUp()
                self.chain(named)
                self.forget_gate()
                self.assert_cold_refusal(message)

    def test_an_observation_trigger_orders_its_claim(self) -> None:
        self.start_tasks(task("a"), task("c"))
        self.review(self.run_task("c"))
        result = self.effect_result()
        observation = self.api(
            "record_effect_observation", observation_record(self.run_id, result)
        )
        self.publish_report(1, trigger={"text": "fixture", **binding(observation)})
        self.publish_gate(1, [{"task_id": t, **_PENDING} for t in "ac"])
        self.assert_cold_boundary()
        self.unmark("gates/1.json")
        self.assert_cold_refusal()

    def test_a_trigger_cannot_name_a_later_record(self) -> None:
        for kind in ("revision", "claim", "result"):
            with self.subTest(kind=kind):
                self.setUp()
                self.start_tasks(task("a"))
                self.publish_report(1)
                self.tasks.append(task("c"))
                later = self.new_revision(
                    2, self.decision, self.applicability, self.tasks
                )
                if kind != "revision":
                    result = self.run_task("c")
                    later = (
                        result
                        if kind == "result"
                        else self.stored("tasks/c/claims/1.json")
                    )
                report = self.stored("aggregations/1.json").record
                report["trigger"] = {"text": "fixture", **binding(later)}
                write_json(self.run_dir / "aggregations/1.json", report)
                # A later claim is on the same cycle, and claims are reported first.
                self.assert_cold_refusal(
                    "invalid aggregation report record"
                    if kind == "revision"
                    else "invalid claim record: c"
                )

    def test_a_mismatched_digest_is_not_evidence(self) -> None:
        self.chain()
        report = self.stored("aggregations/2.json").record
        report["trigger"]["digest"] = "0" * 64
        write_json(self.run_dir / "aggregations/2.json", report)
        self.forget_gate()
        self.status()


class EdgeListTests(unittest.TestCase):
    def test_the_spec_lists_exactly_the_edge_rules(self) -> None:
        spec = Path(__file__).parents[2] / (
            "docs/superpowers/specs/2026-12-23-review-report-and-gate-spec.md"
        )
        section = spec.read_text().split("### 8.3 ")[1].split("\n## ")[0]
        self.assertEqual(
            re.findall(r"^\| `(_\w+)` \|", section, re.MULTILINE),
            [rule.__name__ for rule in _multi_task_precedence._EDGE_RULES],
        )


def observation_record(run_id: str, result: Any) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "result_ref": result.ref,
        "result_digest": result.digest,
        **PUSH,
        "outcome": "not_occurred",
        "source": "fixture journal",
        "capabilities": {
            "authoritative_effect_query": {"status": "supported", "reason": "fixture"}
        },
    }


if __name__ == "__main__":
    unittest.main()
