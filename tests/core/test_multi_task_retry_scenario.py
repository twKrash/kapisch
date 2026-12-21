"""The one end-to-end retry scenario (owner decision, 2026-12-19).

Public producers only, no hand-written records, no worker: attempt 1 fails, the
coordinator retries, attempt 2 succeeds, then report, gate, close, and a fresh
process reproduces status and the Outcome at every boundary from the
first claim on. The rule-level
cases live in the focused retry, recovery, attempt and carry-forward suites.
"""

from __future__ import annotations

import unittest
from typing import Any

from kapisch_core import task_contract
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import gate_task, task
from test_multi_task_retry import RetryBase

NO_OUTCOME = "Run has no Outcome"


class RetryScenarioTests(RetryBase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B", depends_on=["A"])])

    def authority(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.run_dir)): path.read_bytes()
            for directory in ("decisions", "applicability", "workorders")
            for path in (self.run_dir / directory).glob("*.json")
        }

    def boundary(self) -> dict[str, Any]:
        """A fresh process answers as this one does, and no Outcome exists yet."""
        status = self.status()
        self.assertEqual(self.fresh_status(), status)
        if not status["closed"]:
            stderr = self.fresh_failure(
                "task_contract.validate_outcome(root, run_ref, source_root=root,"
                " capabilities={})"
            )
            self.assertEqual(
                stderr.strip().splitlines()[-1],
                f"kapisch_core._task_artifacts.ContractError: {NO_OUTCOME}",
            )
        return status

    def test_fail_retry_succeed_close_and_restart(self) -> None:
        authority = self.authority()
        self.boundary()
        self.claim("A")
        self.boundary()
        self.finish("A", "failed")
        first_claim = self.stored("tasks/A/claims/1.json")
        first_result = self.stored("tasks/A/results/1.json")
        status = self.boundary()
        self.assertEqual(status["tasks"]["A"]["state"], "failed")
        self.assertEqual(
            (
                status["tasks"]["A"]["retry_eligible"],
                status["tasks"]["A"]["next_action"],
            ),
            (True, "retry_task"),
        )
        self.assertFalse(status["tasks"]["B"]["retry_eligible"])

        retry = self.retry()
        status = self.boundary()
        self.assertEqual(status["tasks"]["A"]["retry_blocker"], "open_claim")
        self.assertEqual(
            retry.record["retry_of"],
            {"ref": first_result.ref, "digest": first_result.digest},
        )

        self.finish("A", "succeeded")
        status = self.boundary()
        self.assertEqual(status["tasks"]["B"]["state"], "blocked")  # not before a gate
        report = self.publish_report(1)
        status = self.boundary()
        self.assertEqual(
            status["tasks"]["B"]["state"], "blocked"
        )  # a report is no gate
        self.assertEqual(status["ready"], [])
        entry = next(e for e in report.record["tasks"] if e["task_id"] == "A")
        self.assertEqual(
            [item["result_ref"] for item in entry["earlier_attempts"]],
            [first_result.ref],
        )
        self.publish_gate(1, self.accepting_gate())
        status = self.boundary()
        self.assertEqual(status["tasks"]["A"]["retry_blocker"], "not_retryable")
        self.assertEqual(status["ready"], ["B"])  # the dependent is released

        self.claim("B")
        self.boundary()
        self.finish("B")
        self.boundary()
        self.publish_report(2)
        self.boundary()
        self.publish_gate(
            2, self.accepting_gate(both=True), completion=self.completion()
        )
        self.boundary()
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        status = self.status()
        self.assertEqual(self.fresh_status(), status)
        self.assertTrue(status["closed"])
        self.assertEqual(
            {t: v["retry_blocker"] for t, v in status["tasks"].items()},
            {"A": "closed", "B": "closed"},
        )
        # The failed attempt stayed accountable evidence; no new authority was needed.
        self.assertEqual(
            self.stored("tasks/A/claims/1.json").digest, first_claim.digest
        )
        self.assertEqual(
            self.stored("tasks/A/results/1.json").digest, first_result.digest
        )
        self.assertEqual(self.authority(), authority)
        with self.assertRaises(ContractError):
            self.retry()

    def completion(self) -> dict[str, Any]:
        return {
            "complete": True,
            "reason": "fixture",
            "decision_set": self.decision_set(),
        }

    def accepting_gate(self, both: bool = False) -> list[dict[str, Any]]:
        a = gate_task("A", "eligible", self.stored("tasks/A/results/2.json"))
        if not both:
            return [a, gate_task("B", "pending")]
        return [a, gate_task("B", "eligible", self.stored("tasks/B/results/1.json"))]


class OneNodeRetryTests(RetryBase):
    """E14: single-task retry via a one-node expanded Run."""

    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])

    def test_one_node_retry_completes_through_the_public_expanded_api(self) -> None:
        self.claim("A")
        self.finish("A", "failed")
        retry = self.retry()
        self.assertEqual(retry.record["attempt_seq"], 2)
        self.finish("A", "succeeded")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assert_cold_boundary(outcome)
        self.assertEqual([item["task_id"] for item in outcome.record["tasks"]], ["A"])
        self.assertEqual(outcome.record["tasks"][0]["disposition"], "accepted")

    def test_legacy_dispatch_still_rejects_a_one_node_expanded_run(self) -> None:
        with self.assertRaisesRegex(
            ContractError, "^expanded Runs require the multi-task API$"
        ):
            task_contract.validate_dispatch(
                self.root,
                self.run_ref,
                source_root=self.root,
                capabilities={},
                canonical_implementer_available=False,
            )
        self.assert_cold_boundary()


if __name__ == "__main__":
    unittest.main()
