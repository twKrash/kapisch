"""Cold replay of release candidates and the decisions a transition consumed."""

from __future__ import annotations

import unittest
from unittest import mock

from effect_fixtures import DEPLOY, PUSH, edge
from kapisch_core._multi_task_precedence import Precedence
from kapisch_core._task_artifacts import ContractError
from multi_task_fixtures import task, write_json
from multi_task_replay_fixtures import EvidenceCase
from multi_task_review_fixtures import citation, requirement
from test_multi_task_review_flow import LENS


class ReleaseCandidateTests(EvidenceCase):
    def test_gate_release_must_fit_the_gates_review_prefix(self) -> None:
        self.start_tasks(task("a"))
        result = self.effect_result()
        self.authorize("auth1", result, self.directed(result))
        self.gate("a")
        self.close("a")
        self.assert_cold_boundary(self.stored("outcome.json"))
        self.unmark("gates/1.json")
        self.assert_cold_refusal(closed=True)

    def test_dependency_release_must_fit_the_claims_review_prefix(self) -> None:
        self.start_tasks(task("a"), task("b", depends_on=["a"]))
        result = self.effect_result()
        original = self.authorize("auth1", result)
        self.gate("a")
        self.claim("b", "ws-b")
        failed = self.finish(
            "b", "failed", workspace_id="ws-b", uncertain_effects=[DEPLOY]
        )
        direction = self.directed(result)
        self.authorize("auth2", failed, original, effect=DEPLOY)
        self.authorize("auth3", result, direction)
        self.retry("b", failed, workspace_id="ws-b")
        self.assert_cold_boundary()
        self.unmark("tasks/b/claims/2.json")
        self.assert_cold_refusal("invalid claim record: b")
        with self.assertRaisesRegex(ContractError, "^invalid claim record: b$"):
            self.finish("b", workspace_id="ws-b")

    def test_a_feasible_candidate_keeps_the_history_valid(self) -> None:
        self.start_tasks(task("a"), task("b", depends_on=["a"]))
        result = self.effect_result()
        self.authorize("auth9", result)
        self.gate("a")
        self.claim("b", "ws-b")
        # Later: a lower-id candidate that could not exist at the gate, and a
        # superseder of the one that did.
        direction = self.directed(result)
        older = self.stored("decisions/auth9.json")
        self.authorize("auth1", result, direction)
        self.authorize("auth2", result, older)
        self.results["b"] = self.finish("b", workspace_id="ws-b")
        self.assert_cold_boundary()
        self.gate("a", "b")
        self.assert_cold_boundary(self.close("a", "b"))

    def test_an_observation_needs_no_authorization(self) -> None:
        self.start_tasks(task("a"))
        result = self.effect_result()
        self.api(
            "record_effect_observation",
            {
                "run_id": self.run_id,
                "result_ref": result.ref,
                "result_digest": result.digest,
                **PUSH,
                "outcome": "not_occurred",
                "source": "fixture journal",
                "capabilities": {
                    "authoritative_effect_query": {
                        "status": "supported",
                        "reason": "fixture",
                    }
                },
            },
        )
        self.authorize("auth1", result, self.directed(result))
        self.gate("a")
        self.unmark("gates/1.json")
        self.status()
        self.fresh_status()

    def test_a_later_completion_can_prove_a_release_did_not_exist(self) -> None:
        self.start_tasks(task("a"))
        self.authorize("auth1", self.effect_result())
        self.gate("a")
        self.gate(completion=self.completion())
        self.assert_cold_boundary()
        later = self.stored("gates/2.json").record
        later["completion"]["decision_set"] = [
            item
            for item in later["completion"]["decision_set"]
            if item["decision_id"] != "auth1"
        ]
        write_json(self.run_dir / "gates/2.json", later)
        self.assert_cold_refusal()

    def test_a_gate_derives_its_releases_at_most_once(self) -> None:
        self.start_tasks(task("a"), task("b"), task("c"))
        for task_id in "ab":
            self.authorize(f"auth-{task_id}", self.effect_result(task_id))
        self.gate()  # nothing eligible
        self.gate("a", "b")
        with mock.patch.object(
            Precedence,
            "unreleasable",
            autospec=True,
            side_effect=Precedence.unreleasable,
        ) as derived:
            self.status()
        self.assertEqual(derived.call_count, 1)


class CitedDispositionTests(EvidenceCase):
    def test_a_release_cannot_supersede_what_the_gate_cites(self) -> None:
        self.start_tasks(task("a", review=requirement(LENS)))
        result = self.effect_result()
        failed = self.review(result, verdict="fail")
        passed = self.review(result)
        override = self.direction(
            "r1",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="fixed",
        )
        self.authorize("auth1", result)
        self.gate("a", cited=(citation(LENS, passed, override=override),))
        self.authorize("auth2", result, override)
        self.assert_cold_boundary()
        # Leaves only the authorization that would have revoked the cited override.
        (self.run_dir / "decisions/auth1.json").unlink()
        self.assert_cold_refusal()

    def test_a_release_cannot_supersede_what_the_claim_consumes(self) -> None:
        self.start_tasks(task("a"), task("b", depends_on=["a"]))
        result = self.effect_result()
        self.authorize("auth1", result)
        self.gate("a")
        self.claim("b", "ws-b")
        self.authorize("auth2", result, self.decision)
        self.assert_cold_boundary()
        (self.run_dir / "decisions/auth1.json").unlink()
        # auth2 follows the claim that consumed d1, so it also follows gate 1.
        self.assert_cold_refusal()


class ReviewedClaimTests(EvidenceCase):
    """A review in a prefix proves its target claim and what that claim consumed."""

    def two_retries(self, first: str, second: str) -> None:
        """a then b retry at one revision; b's release supersedes a's and b's retry
        result is reviewed."""
        self.start_tasks(task("a"), task("b"))
        a = self.effect_result("a", status="failed")
        b = self.effect_result("b", status="failed", uncertain_effects=[DEPLOY])
        used = self.authorize(first, a)
        self.retry("a", a, workspace_id="ws-a")
        self.authorize(second, b, used, effect=DEPLOY)
        self.retry("b", b, workspace_id="ws-b")
        self.review(self.finish("b", workspace_id="ws-b"))

    def test_a_review_proves_the_retry_that_superseded(self) -> None:
        self.two_retries("auth1", "auth2")
        self.assert_cold_boundary()
        self.rewrite("tasks/a/claims/2.json", review_seq=1)
        self.assert_cold_refusal("invalid claim record: a")


    def test_a_review_proves_the_direction_that_superseded(self) -> None:
        review = requirement(LENS)
        self.start_tasks(task("a", review=review), task("b", review=review))
        results = [self.run_task(t) for t in "ab"]
        failed = [self.review(result, verdict="fail") for result in results]
        first = self.direction("r1", "review_remediation", failed[0], LENS)
        self.retry_reviewed("a", results[0], failed[0], first, workspace_id="ws-a")
        record = self.direction_record("r2", "review_remediation", failed[1], LENS)
        record["supersedes"] = [edge(first)]
        second = self.api("publish_multi_task_decision", record)
        self.retry_reviewed("b", results[1], failed[1], second, workspace_id="ws-b")
        self.review(self.finish("b", workspace_id="ws-b"))
        self.assert_cold_boundary()
        self.rewrite("tasks/a/claims/2.json", review_seq=3)
        self.assert_cold_refusal("invalid claim record: a")


class RetiredAttemptTests(EvidenceCase):
    def accepted_then_remediated(self) -> None:
        self.start_tasks(task("a", review=requirement(LENS)))
        result = self.run_task("a")
        failed = self.review(result, verdict="fail")
        passed = self.review(result)
        override = self.direction(
            "r1",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="fixed",
        )
        direction = self.direction("r2", "review_remediation", failed, LENS)
        self.gate("a", cited=(citation(LENS, passed, override=override),))
        self.retry_reviewed("a", result, failed, direction, workspace_id="ws-a")
        self.assert_cold_boundary()

    def test_a_gate_cannot_accept_an_attempt_a_retry_preceded(self) -> None:
        self.accepted_then_remediated()
        self.rewrite("tasks/a/claims/2.json", gate_ref=None, gate_digest=None)
        self.assert_cold_refusal()


class AncestorDispositionTests(EvidenceCase):
    def ancestor_release(self) -> None:
        """Reviewed a accepted under an override; b retried after b0's failure."""
        self.start_tasks(
            task("a", review=requirement(LENS)), task("b", depends_on=["a"])
        )
        result = self.effect_result()
        failed = self.review(result, verdict="fail")
        passed = self.review(result)
        self.override = self.direction(
            "r1",
            "review_override",
            passed,
            LENS,
            failed_report=failed,
            reason="fixed",
        )
        first = self.authorize("auth1", result)
        self.gate("a", cited=(citation(LENS, passed, override=self.override),))
        self.claim("b", "ws-b")
        broke = self.finish(
            "b", "failed", workspace_id="ws-b", uncertain_effects=[DEPLOY]
        )
        self.authorize("auth3", result)
        self.authorize("auth2", broke, first, effect=DEPLOY)
        self.retry("b", broke, workspace_id="ws-b")
        self.authorize("auth4", result, self.override)

    def test_a_release_keeps_the_ancestor_dispositions(self) -> None:
        self.ancestor_release()
        self.assert_cold_boundary()
        (self.run_dir / "decisions/auth3.json").unlink()
        self.assert_cold_refusal("invalid claim record: b")


if __name__ == "__main__":
    unittest.main()
