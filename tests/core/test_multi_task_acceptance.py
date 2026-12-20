"""Spec §10 scenarios that cross modules, end to end through the public API."""

from __future__ import annotations

import re
import unittest
from typing import Any

from kapisch_core import multi_task, task_contract
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    MultiTaskCase,
    RepoTestCase,
    gate_task,
    reuse_assessment,
    task,
)


class DagCase(MultiTaskCase):
    """A and B independent; C depends on A; D depends on B."""

    def setUp(self) -> None:
        super().setUp()
        self.start(
            [
                task("A"),
                task("B"),
                task("C", depends_on=["A"]),
                task("D", depends_on=["B"]),
            ]
        )

    def gate_tasks(self, eligible: set[str]) -> list[dict[str, Any]]:
        tasks = []
        for entry in self.current_report_entries():
            task_id = entry["task_id"]
            if task_id in eligible:
                result = self.stored(f"tasks/{task_id}/results/1.json")
                tasks.append(gate_task(task_id, "eligible", result))
            else:
                tasks.append(gate_task(task_id, "pending"))
        return tasks

    def refuses(self, message: str, call: Any, *args: Any, **kwargs: Any) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            call(*args, **kwargs)


class DagTests(DagCase):
    def test_ac3_a_progress_without_waiting_for_a_failed_task(self) -> None:
        self.claim("A", "ws-a")
        self.finish("A", workspace_id="ws-a")
        self.claim("B", "ws-b")
        self.finish("B", "failed", workspace_id="ws-b")
        report = self.publish_report(1)
        statuses = {e["task_id"]: e["status"] for e in report.record["tasks"]}
        self.assertEqual(statuses["A"], "succeeded")
        self.assertEqual(statuses["B"], "failed")
        self.publish_gate(1, self.gate_tasks({"A"}))
        state = self.status()
        self.assertEqual(state["ready"], ["C"])
        self.assertIn(
            "predecessor is not eligible: B", state["tasks"]["D"]["blocking_reasons"]
        )
        self.assertFalse(state["completion_possible"])

    def test_ac3_c_a_lagging_report_cannot_make_a_task_eligible(self) -> None:
        self.claim("A", "ws-a")
        lagging = self.current_report_entries()  # read before the result lands
        self.finish("A", workspace_id="ws-a")
        self.assertTrue(self.publish_report(1, lagging))
        self.assertTrue(self.status()["awaiting_aggregation"])
        result = self.stored("tasks/A/results/1.json")
        eligible = [gate_task("A", "eligible", result)] + [
            gate_task(t, "pending") for t in ("B", "C", "D")
        ]
        self.refuses(
            "eligible task is not succeeded in the report",
            self.publish_gate,
            1,
            eligible,
        )


class LateResultTests(MultiTaskCase):
    def test_complete_2_a_result_after_the_report_needs_a_second_report(self) -> None:
        self.start([task("A"), task("B")])
        self.claim("A", "ws-a")
        a_result = self.finish("A", workspace_id="ws-a")
        self.claim("B", "ws-b")
        decision, applicability = self.approve("d2")
        revision = self.new_revision(
            2, decision, applicability, [task("A")]
        )  # B removed
        self.publish_report(1)
        self.publish_gate(
            1,
            [
                {
                    **gate_task("A", "eligible", a_result),
                    "carry_forward": reuse_assessment(a_result, revision),
                },
                gate_task("B", "pending"),
            ],
            completion={
                "complete": True,
                "reason": "done",
                "decision_set": self.decision_set(),
            },
        )
        self.assertFalse(self.status()["completion_possible"])
        self.refuses_outcome("claim has no result: B")
        self.finish("B", "cancelled", workspace_id="ws-b")
        self.refuses_outcome("latest report is not current")
        self.complete(2, carry_to=revision)
        outcome = self.api("publish_multi_task_outcome")
        dispositions = {t["task_id"]: t["disposition"] for t in outcome.record["tasks"]}
        self.assertEqual(dispositions, {"A": "accepted", "B": "removed"})
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)

    def refuses_outcome(self, message: str) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.api("publish_multi_task_outcome")


class CompletionTests(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])

    def test_cold_restart_at_every_boundary(self) -> None:
        """AC8: a fresh process answers exactly as the running one does."""
        scratch = self.run_dir / "tasks" / "A" / "claims"
        steps = [
            lambda: self.claim("A"),
            lambda: self.finish("A"),
            lambda: self.publish_report(1),
            lambda: self.complete(1),
        ]
        for step in steps:
            step()
            self.assertEqual(self.fresh_status(), self.status())
            self.assertEqual(
                self.fresh(
                    "task_contract.validate_run(root, run_ref, source_root=root)"
                ),
                task_contract.validate_run(
                    self.root, self.run_ref, source_root=self.root
                ),
            )
        (scratch / ".1.json.0123456789abcdef01234567.tmp").write_text("crash residue")
        (self.run_dir / "tasks" / "A" / "outputs" / "empty").mkdir(parents=True)
        self.assertEqual(self.fresh_status(), self.status())
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        self.assertTrue(self.fresh_status()["closed"])


class IsolationTests(RepoTestCase):
    def test_only_an_explicit_run_reference_selects_a_run(self) -> None:
        """ISO: nothing is scanned; a missing reference never picks an existing Run."""
        unknown = ".kapisch/runs/a0000000-0000-4000-8000-000000000009/run.json"
        for ref in (unknown, "", ".kapisch/runs"):
            with self.subTest(ref=ref), self.assertRaises(ContractError):
                multi_task.multi_task_status(self.root, ref, source_root=self.root)
        self.assertTrue(
            multi_task.multi_task_status(self.root, self.run_ref, source_root=self.root)
        )

    def test_roots_are_isolated(self) -> None:
        other = self.scratch / "other"
        other.mkdir()
        with self.assertRaises(ContractError):
            multi_task.multi_task_status(other, self.run_ref, source_root=other)
        with self.assertRaises(ContractError):
            multi_task.multi_task_status(self.root, self.run_ref, source_root=other)


if __name__ == "__main__":
    unittest.main()
