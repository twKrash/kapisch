"""Loading a Run refuses release bindings the kernel could not have published.

Each case edits one record of a history that loads, then restores it.
"""

from __future__ import annotations

import re
import unittest
from typing import Any

from effect_fixtures import DEPLOY, PUSH, EffectCase, binding, edge
from kapisch_core import task_contract
from kapisch_core._multi_task_attempts import new_attempt_id
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import gate_task, reuse_assessment, write_json

INVALID_RELEASE = "retry does not bind the releases of its predecessor's effects"
INVALID_CLAIM = "invalid claim record"
INVALID_GATE = "invalid gate record"


def checkpoint(result: Any, target: Any) -> dict[str, str]:
    return {
        **reuse_assessment(result, target),
        "purpose": "retry_checkpoint",
    }


class ReplayCase(EffectCase):
    def assert_refused(self, message: str) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.status()

    def with_releases(self, relative: str, bound: Any, message: str) -> None:
        """The Run loads as stored, and not with ``bound`` in this claim."""
        path = self.run_dir / relative
        stored = self.stored(relative)
        self.status()
        write_json(path, {**stored.record, "effect_releases": bound})
        self.assert_refused(message)
        write_json(path, stored.record)


class BindingReplayTests(ReplayCase):
    def test_the_bound_releases_must_match_the_effects(self) -> None:
        result = self.report(effects=[PUSH, DEPLOY])
        seen = self.observe(result, PUSH)
        good = self.authorize(result, DEPLOY)
        other = self.authorize(result, PUSH, "auth2")
        self.retry()
        path = self.run_dir / "tasks/A/claims/2.json"
        record = self.stored("tasks/A/claims/2.json").record
        wrong = {**binding(good), "digest": "0" * 64}
        cases = {
            "one entry short": [binding(seen)],
            "one entry too many": [binding(seen), binding(good), binding(good)],
            "reordered": [binding(good), binding(seen)],
            "wrong digest": [binding(seen), wrong],
            "an authorization for another effect": [binding(seen), binding(other)],
            "not the stored observation": [binding(other), binding(good)],
            "null": None,
            "null entry": [binding(seen), None],
        }
        for label, bound in cases.items():
            with self.subTest(label):
                self.with_releases(
                    "tasks/A/claims/2.json", bound, f"{INVALID_RELEASE}: A"
                )
        missing = {k: v for k, v in record.items() if k != "effect_releases"}
        for label, edited in (
            ("missing", missing),
            ("wrong digest", {**record, "effect_releases": [binding(seen), wrong]}),
        ):
            with self.subTest(label, read="validate_run"):
                write_json(path, edited)
                self.assert_refused(f"{INVALID_RELEASE}: A")
                with self.assertRaisesRegex(ContractError, INVALID_RELEASE):
                    task_contract.validate_run(
                        self.root, self.run_ref, source_root=self.root
                    )

    def test_releases_without_a_reported_effect_are_refused(self) -> None:
        self.claim("A")
        self.finish("A", "failed")
        self.retry()
        for bound in ([], [binding(self.stored("decisions/d1.json"))]):
            with self.subTest(bound=bound):
                self.with_releases(
                    "tasks/A/claims/2.json", bound, f"{INVALID_RELEASE}: A"
                )
        self.claim("B")
        self.with_releases("tasks/B/claims/1.json", [], f"{INVALID_CLAIM}: B")

    def test_an_observation_the_retry_does_not_bind_is_refused(self) -> None:
        result = self.report()
        self.authorize(result)
        self.retry()
        self.status()
        write_json(
            self.run_dir / "tasks/A/observations/1/1.json",
            self.observation_record(result),
        )
        self.assert_refused(f"{INVALID_RELEASE}: A")


class SupersededBeforeClaimTests(ReplayCase):
    """A decision known to precede a claim withdraws what the claim could bind."""

    CLAIM = "tasks/A/claims/2.json"

    def test_by_a_completion_through_the_bound_gate(self) -> None:
        result = self.report()
        withdrawn = self.authorize(result, decision_id="auth1")
        self.supersede(withdrawn, "s1")
        good = self.authorize(result, decision_id="auth2")
        self.complete(1)
        self.assertEqual(self.retry().record["effect_releases"], [binding(good)])
        self.with_releases(self.CLAIM, [binding(withdrawn)], f"{INVALID_CLAIM}: A")

    def test_by_the_approval_of_an_earlier_revision(self) -> None:
        result = self.report()
        withdrawn = self.authorize(result, decision_id="auth1")
        good = self.authorize(result, decision_id="auth2")
        decision, applicability = self.approve("d2", supersedes=[edge(withdrawn)])
        head = self.new_revision(2, decision, applicability, self.all_tasks())
        self.publish_report(1)
        self.publish_gate(
            1,
            [
                {
                    **gate_task("A", "ineligible"),
                    "carry_forward": checkpoint(result, head),
                },
                *(gate_task(t, "pending") for t in "BCDE"),
            ],
        )
        self.assertEqual(self.retry().record["effect_releases"], [binding(good)])
        self.with_releases(self.CLAIM, [binding(withdrawn)], f"{INVALID_CLAIM}: A")

    def test_by_the_other_release_of_the_same_claim(self) -> None:
        result = self.report(effects=[PUSH, DEPLOY])
        withdrawn = self.authorize(result, PUSH, "auth1")
        deploy = self.authorize(result, DEPLOY, "auth2", supersedes=[edge(withdrawn)])
        push = self.authorize(result, PUSH, "auth3")
        claim = self.retry()
        self.assertEqual(
            claim.record["effect_releases"], [binding(push), binding(deploy)]
        )
        self.with_releases(
            self.CLAIM, [binding(withdrawn), binding(deploy)], f"{INVALID_CLAIM}: A"
        )

    def test_a_release_that_supersedes_the_claims_own_approval(self) -> None:
        result = self.report()
        self.authorize(result, decision_id="auth1")
        self.retry()
        approval = self.stored("decisions/d1.json")
        late = self.authorize(result, decision_id="auth2", supersedes=[edge(approval)])
        self.with_releases(self.CLAIM, [binding(late)], f"{INVALID_CLAIM}: A")

    def test_a_release_bound_by_an_earlier_claim_of_the_task(self) -> None:
        """Claim 2 bound a decision that supersedes d2; claim 3 cannot then use d2."""
        first = self.report()
        approval, applicability = self.approve("d2")
        self.authorize(first, supersedes=[edge(approval)])
        self.retry()
        second = self.finish("A", "failed")
        head = self.revision_record(2, approval, applicability, self.all_tasks())
        write_json(self.run_dir / "workorders/2.json", head)
        self.publish_report(1)
        target = self.stored("workorders/2.json")
        self.publish_gate(
            1,
            [
                {
                    **gate_task("A", "ineligible"),
                    "carry_forward": checkpoint(second, target),
                },
                *(gate_task(t, "pending") for t in "BCDE"),
            ],
        )
        self.status()
        gate, claim = self.stored("gates/1.json"), self.stored(self.CLAIM).record
        attempt_id = new_attempt_id()
        del claim["effect_releases"]  # attempt 2 reported no effect
        write_json(
            self.run_dir / "tasks/A/claims/3.json",
            {
                **claim,
                "attempt_seq": 3,
                "attempt_id": attempt_id,
                "output_ref": claim["output_ref"].replace(
                    claim["attempt_id"], attempt_id
                ),
                "workorder_ref": target.ref,
                "workorder_digest": target.digest,
                "gate_ref": gate.ref,
                "gate_digest": gate.digest,
                "retry_of": binding(second),
            },
        )
        # History alone accepts the claim, so only the earlier release refuses it.
        task_contract.validate_run(self.root, self.run_ref, source_root=self.root)
        self.assert_refused(f"{INVALID_CLAIM}: A")

    def test_a_dependency_release_withdrawn_by_a_bound_release(self) -> None:
        source = self.authorize(self.report("A", "succeeded"), decision_id="auth1")
        self.publish_report(1)
        self.publish_gate(1, self._accepting_gate_tasks())
        result = self.report("D", effects=[DEPLOY])
        self.authorize(result, DEPLOY, "auth2")
        self.retry("D")
        late = self.authorize(result, DEPLOY, "auth3", supersedes=[edge(source)])
        self.with_releases(
            "tasks/D/claims/2.json", [binding(late)], f"{INVALID_CLAIM}: D"
        )


class AcceptanceReplayTests(ReplayCase):
    def with_decisions(self, records: list[Any], message: str | None) -> None:
        """Gate 1 with exactly these decisions in its completion, then restored."""
        path = self.run_dir / "gates/1.json"
        gate = self.stored("gates/1.json").record
        named = [
            {"decision_id": r.record["decision_id"], "decision_digest": r.digest}
            for r in sorted(records, key=lambda r: r.record["decision_id"])
        ]
        completion = {**gate["completion"], "decision_set": named}
        write_json(path, {**gate, "completion": completion})
        if message is None:
            self.status()
        else:
            self.assert_refused(message)
        write_json(path, gate)

    def test_an_eligible_entry_without_evidence_is_refused(self) -> None:
        self.observe(self.report("A", "succeeded"))
        self.publish_report(1)
        self.publish_gate(1, self._accepting_gate_tasks())
        self.assert_cold_boundary()
        (self.run_dir / "tasks/A/observations/1/1.json").unlink()
        self.assert_refused(INVALID_GATE)

    def test_a_completion_gate_counts_only_its_own_decisions(self) -> None:
        good = self.authorize(self.report("A", "succeeded"))
        self.complete(1)
        approval = self.stored("decisions/d1.json")
        superseder = self.supersede(good, "withdrawn")
        self.assert_cold_boundary()
        self.with_decisions([approval, good], None)
        self.with_decisions([approval], INVALID_GATE)
        self.with_decisions([approval, good, superseder], INVALID_GATE)

    def test_a_completion_lists_authorizations_bound_by_reported_claims(self) -> None:
        good = self.authorize(self.report())
        self.retry()
        self.finish("A")
        self.complete(1)
        self.assert_cold_boundary()
        approval = self.stored("decisions/d1.json")
        self.with_decisions([approval, good], None)
        self.with_decisions([approval], INVALID_GATE)

    def test_a_tampered_observation_after_closure_is_refused(self) -> None:
        seen = self.observe(self.report("A", "succeeded"))
        self.assert_cold_boundary(self.close_run())
        write_json(
            self.run_dir / "tasks/A/observations/1/1.json",
            {**seen.record, "source": "edited"},
        )
        with self.assertRaisesRegex(
            ContractError, "^persisted Outcome does not match validated artifacts$"
        ):
            task_contract.validate_outcome(
                self.root, self.run_ref, source_root=self.root, capabilities={}
            )


if __name__ == "__main__":
    unittest.main()
