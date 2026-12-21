"""E18: retry dependency and issue isolation.

A failed dependent D sits on the G -> P -> D branch; I is an independent failed
branch. Every case asserts the literal recovery view, the actual retry admission
or refusal, and byte-for-byte unchanged persisted records on refusal.
"""

from __future__ import annotations

import unittest

from multi_task_fixtures import gate_task, task
from test_multi_task_retry import RetryBase

ROOT, PREDECESSOR, DEPENDENT, OTHER = "G", "P", "D", "I"
ISSUE_PREFIX = "latest gate lists an issue affecting: "
RUN_WIDE_ISSUE = "latest gate lists a run-wide issue"
PREDECESSOR_NOT_ELIGIBLE = "predecessor is not eligible: P"
RETRYABLE = (True, None, "retry_task")
SUCCESS_NOT_RETRYABLE = (False, "not_retryable", None)


class RetryIsolationBase(RetryBase):
    def setUp(self) -> None:
        super().setUp()
        self.start(
            [
                task(ROOT),
                task(PREDECESSOR, depends_on=[ROOT]),
                task(DEPENDENT, depends_on=[PREDECESSOR]),
                task(OTHER),
            ]
        )
        self.claim(ROOT)
        self.g = self.finish(ROOT)
        self.publish_report(1)
        self.publish_gate(
            1,
            [
                gate_task(ROOT, "eligible", self.g),
                gate_task(PREDECESSOR, "pending"),
                gate_task(DEPENDENT, "pending"),
                gate_task(OTHER, "pending"),
            ],
        )
        self.claim(PREDECESSOR)
        self.p = self.finish(PREDECESSOR)
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                gate_task(ROOT, "eligible", self.g),
                gate_task(PREDECESSOR, "eligible", self.p),
                gate_task(DEPENDENT, "pending"),
                gate_task(OTHER, "pending"),
            ],
        )
        self.claim(DEPENDENT)
        self.finish(DEPENDENT, "failed")
        self.claim(OTHER)
        self.finish(OTHER, "failed")
        self.publish_report(3)
        self.publish_gate(
            3,
            [
                gate_task(ROOT, "eligible", self.g),
                gate_task(PREDECESSOR, "eligible", self.p),
                gate_task(DEPENDENT, "ineligible"),
                gate_task(OTHER, "ineligible"),
            ],
        )

    def view(self, task_id: str) -> tuple[object, object, object]:
        entry = self.status()["tasks"][task_id]
        return (entry["retry_eligible"], entry["retry_blocker"], entry["next_action"])

    def assert_blocked(self, task_id: str, blocker: str) -> None:
        self.assertEqual(self.view(task_id), (False, blocker, None))
        self.refuses(blocker, task_id)

    def assert_admitted(self, task_id: str) -> None:
        self.assertEqual(self.view(task_id), RETRYABLE)
        claim = self.retry(task_id)
        self.assertEqual(claim.record["attempt_seq"], 2)
        stored = self.stored(f"tasks/{task_id}/claims/2.json")
        self.assertEqual(stored.digest, claim.digest)

    def publish_issue_gate(
        self, issues: list[dict[str, object]], *, dependency: str = "eligible"
    ) -> None:
        self.publish_report(4)
        dependency_entry = gate_task(
            PREDECESSOR, dependency, self.p if dependency == "eligible" else None
        )
        self.publish_gate(
            4,
            [
                gate_task(ROOT, "eligible", self.g),
                dependency_entry,
                gate_task(DEPENDENT, "ineligible"),
                gate_task(OTHER, "ineligible"),
            ],
            issues=issues,
        )


class DependencyIssueIsolationTests(RetryIsolationBase):
    def test_direct_dependency_issue_blocks_retry(self) -> None:
        self.publish_issue_gate(
            [{"description": "direct", "affected_task_ids": [PREDECESSOR]}]
        )
        self.assert_blocked(DEPENDENT, f"{ISSUE_PREFIX}{PREDECESSOR}")
        self.assert_cold_boundary()

    def test_transitive_dependency_issue_blocks_retry(self) -> None:
        self.publish_issue_gate(
            [{"description": "transitive", "affected_task_ids": [ROOT]}]
        )
        self.assert_blocked(DEPENDENT, f"{ISSUE_PREFIX}{ROOT}")
        self.assert_cold_boundary()

    def test_task_local_issue_blocks_retry(self) -> None:
        self.publish_issue_gate(
            [{"description": "task-local", "affected_task_ids": [DEPENDENT]}]
        )
        self.assert_blocked(DEPENDENT, f"{ISSUE_PREFIX}{DEPENDENT}")
        self.assert_cold_boundary()

    def test_unrelated_issue_leaves_retry_admissible(self) -> None:
        self.publish_issue_gate(
            [{"description": "unrelated", "affected_task_ids": [OTHER]}]
        )
        self.assertEqual(self.view(DEPENDENT), RETRYABLE)
        self.assert_blocked(OTHER, f"{ISSUE_PREFIX}{OTHER}")
        self.assert_admitted(DEPENDENT)
        self.assert_cold_boundary()

    def test_run_wide_issue_blocks_retry(self) -> None:
        self.publish_issue_gate([{"description": "run-wide", "run_wide": True}])
        self.assert_blocked(DEPENDENT, RUN_WIDE_ISSUE)
        self.assert_blocked(OTHER, RUN_WIDE_ISSUE)
        self.assert_cold_boundary()

    def test_predecessor_eligibility_withdrawal_blocks_retry(self) -> None:
        self.publish_issue_gate([], dependency="ineligible")
        self.assert_blocked(DEPENDENT, PREDECESSOR_NOT_ELIGIBLE)
        self.assertEqual(self.view(OTHER), RETRYABLE)
        self.assert_cold_boundary()

    def test_independent_branch_progresses_while_dependent_is_blocked(self) -> None:
        self.publish_issue_gate(
            [{"description": "direct", "affected_task_ids": [PREDECESSOR]}]
        )
        self.assert_blocked(DEPENDENT, f"{ISSUE_PREFIX}{PREDECESSOR}")
        self.assert_admitted(OTHER)
        self.finish(OTHER, "succeeded")
        self.assertEqual(self.view(OTHER), SUCCESS_NOT_RETRYABLE)
        self.assert_blocked(DEPENDENT, f"{ISSUE_PREFIX}{PREDECESSOR}")
        self.assert_cold_boundary()

    def test_retry_of_successful_predecessor_is_refused(self) -> None:
        self.assertEqual(self.view(PREDECESSOR), SUCCESS_NOT_RETRYABLE)
        self.refuses(f"attempt is not retryable: {PREDECESSOR}", PREDECESSOR)
        self.assert_cold_boundary()


if __name__ == "__main__":
    unittest.main()
