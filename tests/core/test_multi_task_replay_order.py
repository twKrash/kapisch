"""Cold replay of the order claims and WorkOrder revisions prove."""

from __future__ import annotations

import unittest
from typing import Any

from effect_fixtures import edge
from multi_task_fixtures import task
from multi_task_replay_fixtures import _PENDING, EvidenceCase
from multi_task_review_fixtures import binding, citation, requirement
from test_multi_task_review_flow import LENS


class PrecedingClaimTests(EvidenceCase):
    def lagging_remediation(self) -> None:
        """Gate 1, aggregations 2 and 3, then a remediation claim bound to gate 1."""
        self.start_tasks(task("a", review=requirement(LENS)))
        result = self.run_task("a")
        self.gate()
        self.publish_report(2)
        self.publish_report(3)
        report = self.review(result, verdict="fail")
        direction = self.direction("r1", "review_remediation", report, LENS)
        self.retry_reviewed("a", result, report, direction, workspace_id="ws-a")

    def pending_gate(self, number: int) -> None:
        """The pending gate judging the already recorded aggregation ``number``."""
        self.publish_gate(number, [{"task_id": "a", **_PENDING}])
        self.number = number

    def finish_remediation(self) -> None:
        self.results["a"] = self.finish("a", workspace_id="ws-a")
        passed = self.review(self.results["a"])
        outcome = self.close("a", cited=(citation(LENS, passed),))
        self.assert_cold_boundary(outcome)

    def test_claim_bound_to_an_earlier_gate_floors_a_lagging_gate(self) -> None:
        self.lagging_remediation()
        self.pending_gate(2)
        # Gate 3 goes unused; close() records the next report.
        self.number = 3
        self.assert_cold_boundary()
        self.finish_remediation()
        self.unmark("gates/2.json")
        self.assert_cold_refusal(closed=True)

    def test_floor_holds_across_a_sparse_gate_slot(self) -> None:
        self.lagging_remediation()
        self.pending_gate(3)
        self.assert_cold_boundary()
        self.unmark("gates/3.json")
        self.assert_cold_refusal()

    def test_claim_without_a_gate_floors_the_first_gate(self) -> None:
        self.start_tasks(task("a"), task("b"))
        self.review(self.run_task("a"))
        self.publish_report(1)
        self.claim("b", "ws-b")
        self.publish_gate(1, [{"task_id": t, **_PENDING} for t in "ab"])
        self.assert_cold_boundary()
        self.unmark("gates/1.json")
        self.assert_cold_refusal()

    def test_claim_bound_to_the_gate_sets_no_floor(self) -> None:
        self.start_tasks(task("a"), task("b"))
        result = self.run_task("a")
        self.gate("a")
        self.review(result)
        self.claim("b", "ws-b")
        self.assertNotIn("review_seq", self.stored("gates/1.json").record)
        self.assert_cold_boundary()


class RevisionOrderTests(EvidenceCase):
    def directed_a(self) -> Any:
        self.start_tasks(task("a", review=requirement(LENS)))
        return self.directed(self.run_task("a"))

    def add_task(self, task_id: str, *approval: Any) -> None:
        """The next revision, adding ``task_id`` under ``approval`` or the first."""
        self.tasks.append(task(task_id))
        approval = approval or (self.decision, self.applicability)
        number = len(list((self.run_dir / "workorders").glob("*.json"))) + 1
        self.new_revision(number, *approval, self.tasks)

    def approval_superseding(self, direction: Any) -> Any:
        return self.approve("d2", supersedes=[edge(direction)])

    def test_an_aggregation_precedes_the_next_revision(self) -> None:
        direction = self.directed_a()
        self.publish_report(1, trigger={"text": "fixture", **binding(direction)})
        self.add_task("c")
        self.claim("c", "ws-c")
        self.assert_cold_boundary()
        self.unmark("tasks/c/claims/1.json")
        self.assert_cold_refusal("invalid claim record: c")

    def test_a_review_trigger_of_an_earlier_revision_floors_a_claim(self) -> None:
        self.directed_a()
        review = self.stored("reviews/1.json")
        self.publish_report(1, trigger={"text": "fixture", **binding(review)})
        self.add_task("c")
        self.claim("c", "ws-c")
        self.assert_cold_boundary()
        self.unmark("tasks/c/claims/1.json")
        self.assert_cold_refusal("invalid claim record: c")

    def test_a_claim_precedes_no_aggregation_of_its_own_revision(self) -> None:
        self.start_tasks(task("a", review=requirement(LENS)), task("c"))
        result = self.run_task("a")
        self.claim("c", "ws-c")
        direction = self.directed(result)
        self.publish_report(1, trigger={"text": "fixture", **binding(direction)})
        self.add_task("e")
        self.assertNotIn("review_seq", self.stored("tasks/c/claims/1.json").record)
        self.assert_cold_boundary()

    def test_an_issue_task_proves_its_revision_before_the_gate(self) -> None:
        direction = self.directed_a()
        self.publish_report(1)
        self.add_task("z", *self.approval_superseding(direction))
        self.publish_gate(1, [{"task_id": "a", **_PENDING}], issues=[issue("z")])
        self.assert_cold_boundary()
        self.unmark("gates/1.json")
        self.assert_cold_refusal()

    def test_an_aggregation_before_an_issue_revision_floors_the_gate(self) -> None:
        direction = self.directed_a()
        self.publish_report(1)
        self.publish_report(2, trigger={"text": "fixture", **binding(direction)})
        self.add_task("z")
        self.publish_gate(1, [{"task_id": "a", **_PENDING}], issues=[issue("z")])
        self.assert_cold_boundary()
        self.unmark("gates/1.json")
        self.assert_cold_refusal()

    def test_a_claim_on_an_issue_gate_is_not_older_than_the_issue(self) -> None:
        self.start_tasks(task("a"), task("c"))
        self.run_task("a")
        self.publish_report(1)
        self.add_task("z")
        self.publish_gate(
            1, [{"task_id": t, **_PENDING} for t in "ac"], issues=[issue("z")]
        )
        self.claim("c", "ws-c")
        self.assert_cold_boundary()
        older = self.stored("workorders/1.json")
        self.rewrite(
            "tasks/c/claims/1.json",
            workorder_ref=older.ref,
            workorder_digest=older.digest,
        )
        self.assert_cold_refusal()

    def test_an_old_gate_after_a_revision_stays_valid_and_resubmits(self) -> None:
        direction = self.directed_a()
        self.publish_report(1)
        self.add_task("z", *self.approval_superseding(direction))
        entries = [{"task_id": "a", **_PENDING}]
        gate = self.publish_gate(1, entries, issues=[issue("a")])
        self.assertEqual(
            self.publish_gate(1, entries, issues=[issue("a")]).digest, gate.digest
        )
        self.claim("z", "ws-z")
        self.assert_cold_boundary()


def issue(*task_ids: str) -> dict[str, Any]:
    return {"affected_task_ids": list(task_ids), "description": "fixture"}


if __name__ == "__main__":
    unittest.main()
