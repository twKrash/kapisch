"""An uncertain push from first failure to a closed Run, through the public API only.

A fresh process reads the Run after every publication and must agree with this one.
"""

from __future__ import annotations

import unittest
from typing import Any

from effect_fixtures import PUSH, EffectCase, binding
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import CAPABILITIES, task

UNRESOLVED = "^attempt has an unresolved remote effect: A$"


class UncertainPushScenario(EffectCase):
    def all_tasks(self) -> list[dict[str, Any]]:
        return [task("A")]

    def api(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """Every publication is followed by a fresh-process read of the Run."""
        published = super().api(name, *args, **kwargs)
        closed = name == "publish_multi_task_outcome"
        self.assert_cold_boundary(published if closed else None)
        return published

    def fail_uncertainly(self) -> Any:
        result = self.report()
        before = self.files()
        with self.assertRaisesRegex(ContractError, UNRESOLVED):
            self.retry()
        self.assertEqual(self.files(), before)
        return result

    def retry_and_close(self, release: Any) -> None:
        claim = self.retry()
        self.assertEqual(claim.record["effect_releases"], [binding(release)])
        self.finish("A")
        self.complete(1)
        self.api("publish_multi_task_outcome")
        self.assertTrue(self.status()["closed"])

    def observed(self, outcome: str) -> None:
        self.retry_and_close(self.observe(self.fail_uncertainly(), outcome=outcome))

    def test_uncertain_push_observed_as_not_occurred(self) -> None:
        self.observed("not_occurred")

    def test_uncertain_push_observed_as_occurred(self) -> None:
        self.observed("occurred")

    def test_uncertain_push_authorized_retried_and_closed(self) -> None:
        self.fail_uncertainly()
        # The coordinator copies the binding from status and nowhere else.
        (effect,) = self.status()["tasks"]["A"]["unresolved_effects"]
        self.assertEqual({key: effect[key] for key in PUSH}, PUSH)
        request = {
            "decision_type": "external_effect_authorization",
            "subject": effect["subject"],
            "scope": effect["scope"],
            "governing_inputs": [],
        }
        self.new_decision("reply-1", answer="No", **request)
        with self.assertRaisesRegex(ContractError, UNRESOLVED):
            self.retry()
        good = self.new_decision("reply-2", answer="authorize", **request)
        self.retry_and_close(good)


class MissingResultTests(EffectCase):
    def test_a_missing_result_is_not_evidence_of_no_effect(self) -> None:
        self.claim("A")
        head = self.stored("workorders/1.json")
        before = self.files()
        with self.assertRaisesRegex(ContractError, "^claim has no result: A$"):
            self.api(
                "retry_task",
                "A",
                workspace_id="ws-1",
                capabilities=CAPABILITIES,
                expected_workorder_ref=head.ref,
                expected_workorder_digest=head.digest,
                expected_result_ref="tasks/A/results/1.json",
                expected_result_digest="0" * 64,
            )
        self.assertEqual(self.files(), before)
        self.revise([task("B")])
        self.complete(self.finish_all() + 1)
        with self.assertRaisesRegex(ContractError, "^claim has no result: A$"):
            self.api("publish_multi_task_outcome")
        self.assert_cold_boundary()


if __name__ == "__main__":
    unittest.main()
