"""Uncertain remote effects: reporting, releasing and what an open effect blocks."""

from __future__ import annotations

import json
import threading
import unittest
from typing import Any

from effect_fixtures import DEPLOY, PUSH, EffectCase, binding
from kapisch_core._multi_task_effects import authorization_request
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import gate_task, task, write_json

CONFLICT = "^report conflicts with the recorded result$"
UNRESOLVED = "attempt has an unresolved remote effect"
PREDECESSOR = "predecessor has an unresolved remote effect"
BLOCKED = (False, "uncertain_effect", "resolve_effect")


class ReportTests(EffectCase):
    def test_every_status_may_report_effects(self) -> None:
        statuses = ("succeeded", "failed", "interrupted", "cancelled")
        for task_id, status in zip("ABCE", statuses):
            with self.subTest(status=status):
                result = self.report(task_id, status, [PUSH, DEPLOY])
                self.assertEqual(result.record["uncertain_effects"], [PUSH, DEPLOY])
        self.assert_cold_boundary()

    def test_a_malformed_effect_list_is_refused(self) -> None:
        self.claim("A")
        before = self.files()
        for bad in (
            [],
            None,
            {},
            "push",
            [PUSH, PUSH],
            [{"operation": "x"}],
            [{**PUSH, "extra": "x"}],
            [{**PUSH, "target": " "}],
            [{**PUSH, "operation": 1}],
            ["push"],
        ):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ContractError, "^invalid attempt report$"):
                    self.finish("A", "failed", uncertain_effects=bad)
        self.assertEqual(self.files(), before)

    def test_a_result_without_the_field_keeps_the_ws5_bytes(self) -> None:
        claim = self.claim("A")
        self.finish("A", "failed")
        expected = {
            "run_id": self.run_id,
            "task_id": "A",
            "attempt_seq": 1,
            "attempt_id": claim.record["attempt_id"],
            "claim_ref": claim.ref,
            "claim_digest": claim.digest,
            "status": "failed",
            "worker_invoked": True,
            "reason": "fixture",
            "evidence": [],
            "scope_violations": [],
        }
        self.assertEqual(
            (self.run_dir / "tasks/A/results/1.json").read_bytes(),
            json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
            + b"\n",
        )
        self.assert_cold_boundary()

    def test_restart_refuses_a_stored_malformed_effect_list(self) -> None:
        result = self.report()
        write_json(
            self.run_dir / "tasks/A/results/1.json",
            {**result.record, "uncertain_effects": []},
        )
        with self.assertRaisesRegex(ContractError, "^invalid result record: A$"):
            self.status()

    def test_acknowledging_an_earlier_result_compares_the_effects(self) -> None:
        self.claim("A")
        failed = self.finish("A", "failed")
        self.retry()
        self.assertEqual(self.acknowledge(1).digest, failed.digest)
        before = self.files()
        with self.assertRaisesRegex(ContractError, CONFLICT):
            self.acknowledge(1, uncertain_effects=[PUSH])
        self.assertEqual(self.files(), before)
        self.assert_cold_boundary()


class ReleaseTests(EffectCase):
    def test_the_authorization_text_is_exact(self) -> None:
        result = self.report()
        self.assertEqual(
            authorization_request(result, PUSH),
            {
                "subject": f"uncertain effect in {result.ref} sha256:{result.digest}",
                "scope": json.dumps(PUSH, sort_keys=True),
            },
        )
        # The text does not depend on the key order the effect arrives in.
        self.assertEqual(
            authorization_request(result, dict(reversed(PUSH.items()))),
            authorization_request(result, PUSH),
        )

    def test_only_the_exact_reply_and_binding_release(self) -> None:
        result = self.report()
        cases = [
            {"answer": answer}
            for answer in ("No", "Authorize", "authorize ", "Approved")
        ]
        cases += [
            {"decision_type": "approval"},
            {"subject": "implement the plan"},
            {"scope": json.dumps(DEPLOY, sort_keys=True)},
        ]
        for number, over in enumerate(cases):
            with self.subTest(over=over):
                self.authorize(result, decision_id=f"n{number}", **over)
                self.assertIsNone(self.release(result))
        good = self.authorize(result, decision_id="good")
        self.assertEqual(self.release(result), binding(good))
        self.assert_cold_boundary()

    def test_each_part_of_the_binding_must_match(self) -> None:
        result, other = self.report(), self.report("B")
        self.authorize(result, {**PUSH, "operation": DEPLOY["operation"]}, "n1")
        self.authorize(result, {**PUSH, "target": DEPLOY["target"]}, "n2")
        good = self.authorize(other, decision_id="n3")
        self.assertIsNone(self.release(result))
        self.assertEqual(self.release(other), binding(good))
        self.assert_cold_boundary()

    def test_an_observation_releases_for_both_outcomes(self) -> None:
        for task_id, outcome in (("A", "occurred"), ("B", "not_occurred")):
            with self.subTest(outcome=outcome):
                result = self.report(task_id)
                self.assertIsNone(self.release(result))
                seen = self.observe(result, outcome=outcome)
                self.assertEqual(self.release(result), binding(seen))
        self.assert_cold_boundary()

    def test_status_names_the_run_and_observations_a_trigger_can_cite(self) -> None:
        seen = self.observe(self.report())
        state = self.status()
        (attempt,) = state["tasks"]["A"]["attempts"]
        self.assertEqual(attempt["observations"], [binding(seen)])
        self.assertEqual(state["records"]["run"], binding(self.stored("run.json")))

    def test_an_observation_wins_over_an_authorization(self) -> None:
        result = self.report()
        self.authorize(result)
        seen = self.observe(result)
        self.assertEqual(self.retry().record["effect_releases"], [binding(seen)])
        self.assert_cold_boundary()

    def test_the_lowest_decision_id_wins(self) -> None:
        result = self.report()
        # "a" is the lower id, but the file "a-1.json" sorts before "a.json".
        second = self.authorize(result, decision_id="a-1")
        first = self.authorize(result, decision_id="a")
        self.assertEqual(self.release(result), binding(first))
        self.supersede(first, "withdrawn")
        self.assertEqual(self.retry().record["effect_releases"], [binding(second)])
        self.assert_cold_boundary()

    def test_unusual_text_round_trips(self) -> None:
        effect = {"operation": 'say "hi"\nпривіт', "target": "a\\b\t☃"}
        result = self.report(effects=[effect])
        (shown,) = self.status()["tasks"]["A"]["unresolved_effects"]
        self.assertEqual(shown["scope"], json.dumps(effect, sort_keys=True))
        self.assertEqual(json.loads(shown["scope"]), effect)
        good = self.authorize(result, scope=shown["scope"], subject=shown["subject"])
        self.assertEqual(self.retry().record["effect_releases"], [binding(good)])
        self.assert_cold_boundary()


class ObservationTests(EffectCase):
    def refuses_observation(self, message: str, record: dict[str, Any]) -> None:
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            self.api("record_effect_observation", record)
        self.assertEqual(self.files(), before)

    def test_observation_refusals_write_nothing(self) -> None:
        result = self.report()
        good = self.observation_record(result)
        query = good["capabilities"]["authoritative_effect_query"]
        unsupported = "adapter does not declare authoritative_effect_query"
        invalid = "invalid effect observation record"
        unknown = "observation does not name a reported uncertain effect"

        def declared(**over: Any) -> dict[str, Any]:
            return {"capabilities": {"authoritative_effect_query": {**query, **over}}}

        cases = [
            (unsupported, {"capabilities": {}}),
            (unsupported, declared(status="unsupported")),
            (unsupported, declared(reason=" ")),
            (invalid, {"capabilities": {**good["capabilities"], "read": query}}),
            (invalid, {"capabilities": None}),
            (invalid, {"extra": "x"}),
            (invalid, {"source": " "}),
            (invalid, {"outcome": "unknown"}),
            (invalid, {"outcome": []}),
            (invalid, {"run_id": "other"}),
            (invalid, {"result_ref": 1}),
            (unknown, {"result_ref": "tasks/A/results/1.json"}),
            (unknown, {"result_digest": "0" * 64}),
            (unknown, DEPLOY),
        ]
        for message, over in cases:
            with self.subTest(over=over):
                self.refuses_observation(message, {**good, **over})
        for field in good:
            with self.subTest(missing=field):
                record = {k: v for k, v in good.items() if k != field}
                self.refuses_observation(invalid, record)

    def test_an_identical_observation_writes_nothing(self) -> None:
        result = self.report(effects=[DEPLOY, PUSH])
        first = self.observe(result)
        self.assertTrue(first.ref.endswith("/tasks/A/observations/1/2.json"))
        path = self.run_dir / "tasks/A/observations/1/2.json"
        before, inode = self.files(), path.stat().st_ino
        self.assertEqual(binding(self.observe(result)), binding(first))
        self.assertEqual(self.files(), before)
        self.assertEqual(path.stat().st_ino, inode)  # an atomic rewrite replaces it
        self.assert_cold_boundary()

    def test_a_different_observation_for_the_effect_is_refused(self) -> None:
        result = self.report()
        self.observe(result)
        self.refuses_observation(
            "record already exists with different bytes",
            self.observation_record(result, outcome="occurred"),
        )

    def test_racing_observations_store_exactly_one(self) -> None:
        result = self.report()
        barrier = threading.Barrier(2)
        stored: list[Any] = []
        refused: list[str] = []

        def observe(outcome: str) -> None:
            barrier.wait()
            try:
                stored.append(self.observe(result, outcome=outcome))
            except ContractError as exc:
                refused.append(str(exc))

        threads = [
            threading.Thread(target=observe, args=(outcome,))
            for outcome in ("occurred", "not_occurred")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(refused, ["record already exists with different bytes"])
        self.assertEqual(self.release(result), binding(stored[0]))
        self.assert_cold_boundary()

    def test_a_closed_run_refuses_an_observation(self) -> None:
        result = self.report()
        write_json(self.run_dir / "outcome.json", {})
        self.refuses_observation(
            "Run is closed by an Outcome", self.observation_record(result)
        )

    def test_restart_refuses_malformed_observations(self) -> None:
        result = self.report(effects=[PUSH, DEPLOY])
        self.claim("B")
        seen = self.observe(result)
        path = self.run_dir / "tasks/A/observations/1/1.json"
        invalid = "invalid effect observation record: A"
        cases = {
            "another effect's slot": ("A/observations/1/2.json", {}, invalid),
            "a slot past the effects": ("A/observations/1/9.json", {}, invalid),
            "a slot before the first attempt": (
                "A/observations/0/1.json",
                {},
                "unexpected entry in Run directory",
            ),
            "an attempt without a result": (
                "B/observations/1/1.json",
                {},
                "unexpected entry in Run directory",
            ),
            "edited target": (
                "A/observations/1/1.json",
                {"target": "elsewhere"},
                invalid,
            ),
            "edited result digest": (
                "A/observations/1/1.json",
                {"result_digest": "0" * 64},
                invalid,
            ),
            "an extra field": ("A/observations/1/1.json", {"extra": 1}, invalid),
        }
        for label, (relative, over, message) in cases.items():
            with self.subTest(label):
                path.unlink()
                moved = self.run_dir / "tasks" / relative
                write_json(moved, {**seen.record, **over})
                with self.assertRaisesRegex(ContractError, f"^{message}"):
                    self.status()
                moved.unlink()
                if moved.parent != path.parent:
                    moved.parent.rmdir()
                write_json(path, seen.record)
                self.status()


class RetryTests(EffectCase):
    def test_an_uncertain_effect_blocks_retry_until_observed(self) -> None:
        result = self.report()
        self.expect("A", *BLOCKED)
        self.refuses(f"{UNRESOLVED}: A")
        self.assertEqual(
            self.status()["tasks"]["A"]["unresolved_effects"],
            [{**PUSH, **authorization_request(result, PUSH)}],
        )
        self.assertEqual(self.status()["tasks"]["B"]["unresolved_effects"], [])
        seen = self.observe(result)
        self.expect("A", True, None, "retry_task")
        self.assertEqual(self.status()["tasks"]["A"]["unresolved_effects"], [])
        claim = self.retry()
        self.assertEqual(claim.record["effect_releases"], [binding(seen)])
        self.assert_cold_boundary()

    def test_a_second_report_of_the_same_effect_needs_its_own_release(self) -> None:
        self.observe(self.report())
        self.retry()
        self.finish("A", "failed", uncertain_effects=[PUSH])
        self.refuses(f"{UNRESOLVED}: A")

    def test_an_authorization_releases_the_retry(self) -> None:
        good = self.authorize(self.report())
        self.assertEqual(self.retry().record["effect_releases"], [binding(good)])
        self.assert_cold_boundary()

    def test_two_effects_need_two_releases(self) -> None:
        result = self.report(effects=[PUSH, DEPLOY])
        seen = self.observe(result, DEPLOY)
        self.refuses(f"{UNRESOLVED}: A")
        good = self.authorize(result, PUSH)
        self.assertEqual(
            self.retry().record["effect_releases"], [binding(good), binding(seen)]
        )
        self.assert_cold_boundary()

    def test_ended_and_removed_tasks_show_the_effect_first(self) -> None:
        results = {
            "A": self.report("A", "cancelled"),
            "B": self.report("B", "succeeded"),
        }
        self.claim("C")
        self.finish("C", "failed")
        self.fail_again("C")
        self.retry("C")
        results["C"] = self.finish("C", "failed", uncertain_effects=[PUSH])
        results["E"] = self.report("E")
        self.revise([entry for entry in self.all_tasks() if entry["task_id"] != "E"])
        rows = {
            "A": (False, "cancelled", "replace_task"),
            "B": (False, "not_retryable", None),
            "C": (False, "exhausted", "remove_task"),
            "E": (False, "removed", None),
        }
        for task_id, row in rows.items():
            with self.subTest(task_id=task_id):
                self.expect(task_id, *BLOCKED)
                self.observe(results[task_id])
                self.expect(task_id, *row)
        self.assert_cold_boundary()

    def test_an_authorization_superseded_before_use_blocks(self) -> None:
        self.supersede(self.authorize(self.report()), "withdrawn")
        self.expect("A", *BLOCKED)
        self.refuses(f"{UNRESOLVED}: A")

    def test_an_authorization_superseded_after_use_keeps_the_claim(self) -> None:
        good = self.authorize(self.report())
        claim = self.retry()
        self.supersede(good, "withdrawn")
        self.assert_cold_boundary()
        self.assertEqual(self.stored("tasks/A/claims/2.json").digest, claim.digest)
        self.finish("A")
        self.assert_cold_boundary(self.close_run())

    def test_later_evidence_does_not_invalidate_a_claim(self) -> None:
        result = self.report()
        self.authorize(result, decision_id="z1")
        self.retry()
        self.authorize(result, decision_id="a1")
        self.assert_cold_boundary()
        before = self.files()
        with self.assertRaisesRegex(
            ContractError, "^observation names an attempt that was already retried$"
        ):
            self.observe(result)
        self.assertEqual(self.files(), before)
        self.finish("A")
        self.assert_cold_boundary(self.close_run())

    def test_status_keeps_every_attempt_in_order_after_a_retry(self) -> None:
        result = self.report()
        seen = self.observe(result)
        first = {
            "claim": binding(self.stored("tasks/A/claims/1.json")),
            "result": binding(result),
            "observations": [binding(seen)],
        }
        second = {"claim": binding(self.retry())}
        self.assertEqual(self.status()["tasks"]["A"]["attempts"], [first, second])
        second["result"] = binding(self.finish("A"))
        self.assertEqual(self.status()["tasks"]["A"]["attempts"], [first, second])

    def test_an_identical_observation_after_the_retry_is_acknowledged(self) -> None:
        result = self.report()
        seen = self.observe(result)
        self.retry()
        before = self.files()
        self.assertEqual(binding(self.observe(result)), binding(seen))
        self.assertEqual(self.files(), before)
        self.assert_cold_boundary()

    def test_a_later_gate_does_not_release(self) -> None:
        self.report()
        for number in (1, 2):
            self.publish_report(number)
            self.publish_gate(number, [gate_task(t, "pending") for t in "ABCDE"])
            self.refuses(f"{UNRESOLVED}: A")

    def test_an_unrelated_retry_is_not_affected(self) -> None:
        self.report()
        self.claim("B")
        self.finish("B", "failed")
        self.assertNotIn("effect_releases", self.retry("B").record)
        self.assert_cold_boundary()

    def test_acknowledging_an_earlier_result_with_its_effect(self) -> None:
        result = self.report()
        self.observe(result)
        self.retry()
        same = self.acknowledge(1, uncertain_effects=[PUSH])
        self.assertEqual(binding(same), binding(result))
        other = {**PUSH, "operation": "git push origin 9f8e7d:refs/heads/main"}
        before = self.files()
        for label, report in (
            ("missing", {}),
            ("different", {"uncertain_effects": [other]}),
        ):
            with self.subTest(label):
                with self.assertRaisesRegex(ContractError, CONFLICT):
                    self.acknowledge(1, **report)
        self.assertEqual(self.files(), before)
        self.assert_cold_boundary()


class AcceptanceTests(EffectCase):
    """What an unsettled success blocks: its gate, its dependents and closure."""

    def accept(self, number: int, **gate_fields: Any) -> Any:
        self.publish_report(number)
        return self.publish_gate(number, self._accepting_gate_tasks(), **gate_fields)

    def refuses_outcome(self, message: str) -> None:
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            self.api("publish_multi_task_outcome")
        self.assertEqual(self.files(), before)

    def bound_releases(self, outcome: Any) -> dict[str, Any]:
        return {
            entry["task_id"]: entry["effect_releases"]
            for entry in outcome.record["tasks"]
            if "effect_releases" in entry
        }

    def test_an_unsettled_success_cannot_be_eligible(self) -> None:
        result = self.report("A", "succeeded")
        self.publish_report(1)
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{UNRESOLVED}: A$"):
            self.publish_gate(1, self._accepting_gate_tasks())
        self.assertEqual(self.files(), before)
        seen = self.observe(result)
        self.publish_gate(1, self._accepting_gate_tasks())
        self.claim("D")
        self.finish("D")
        outcome = self.close_run(1)
        self.assertEqual(self.bound_releases(outcome), {"A": [binding(seen)]})
        self.assert_cold_boundary(outcome)

    def test_superseding_after_the_gate_blocks_the_dependent_and_closure(self) -> None:
        result = self.report("A", "succeeded")
        good = self.authorize(result)
        self.complete(1)
        self.assertIn("D", self.status()["ready"])
        self.supersede(good, "withdrawn")
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{PREDECESSOR}: A$"):
            self.claim("D")
        self.assertEqual(self.files(), before)
        self.refuses_outcome(f"{UNRESOLVED}: A")
        again = self.authorize(result, decision_id="auth2")
        self.claim("D")
        self.finish("D")
        outcome = self.close_run(1)
        self.assertEqual(self.bound_releases(outcome), {"A": [binding(again)]})
        self.assert_cold_boundary(outcome)

    def test_a_dependent_claim_survives_a_later_supersession(self) -> None:
        result = self.report("A", "succeeded")
        good = self.authorize(result)
        self.accept(1)
        self.claim("D")
        self.finish("D", "failed")
        self.supersede(good, "withdrawn")
        self.assert_cold_boundary()
        self.expect("D", False, f"{PREDECESSOR}: A")
        self.refuses(f"{PREDECESSOR}: A", "D")
        self.authorize(result, decision_id="auth2")
        self.expect("D", True, None, "retry_task")
        self.retry("D")
        self.assert_cold_boundary()
        self.finish("D")
        self.assert_cold_boundary(self.close_run(1))

    def test_a_completion_before_the_authorization_stays_valid(self) -> None:
        result = self.report()
        completion = self.complete(1)
        self.authorize(result)
        claim = self.retry()
        self.assertEqual(claim.record["gate_ref"], completion.ref)
        self.assert_cold_boundary()
        self.assertEqual(self.stored("gates/1.json").digest, completion.digest)
        self.finish("A")
        self.assert_cold_boundary(self.close_run(1))

    def test_removal_does_not_let_the_run_close(self) -> None:
        result = self.report()
        self.revise([task("B")])
        self.complete(self.finish_all() + 1)
        self.refuses_outcome(f"{UNRESOLVED}: A")
        self.assertFalse(self.status()["completion_possible"])
        seen = self.observe(result, outcome="occurred")
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.bound_releases(outcome), {"A": [binding(seen)]})
        self.assert_cold_boundary(outcome)

    def test_cancelled_and_exhausted_tasks_block_closure(self) -> None:
        cancelled = self.report("A", "cancelled")
        self.claim("C")
        self.finish("C", "failed")
        self.fail_again("C")
        self.retry("C")
        exhausted = self.finish("C", "failed", uncertain_effects=[PUSH])
        self.revise([task("B")])
        self.complete(self.finish_all() + 1)
        self.refuses_outcome(f"{UNRESOLVED}: A")
        first = self.observe(cancelled)
        self.refuses_outcome(f"{UNRESOLVED}: C")
        third = self.observe(exhausted)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(
            self.bound_releases(outcome),
            {"A": [binding(first)], "C": [binding(third)]},
        )
        self.assert_cold_boundary(outcome)

    def test_an_authorization_must_be_in_the_completion_decision_set(self) -> None:
        result = self.report()
        self.revise([task("B")])
        number = self.finish_all() + 1
        self.complete(number)
        self.authorize(result)
        self.refuses_outcome("gate decision set differs from the current decisions")
        self.complete(number + 1)
        self.assert_cold_boundary(self.api("publish_multi_task_outcome"))

    def test_an_outcome_without_effects_is_unchanged(self) -> None:
        outcome = self.close_run()
        self.assertEqual(self.bound_releases(outcome), {})
        self.assert_cold_boundary(outcome)


if __name__ == "__main__":
    unittest.main()
