"""Decisions, applicability and WorkOrder revisions through the public API."""

from __future__ import annotations

import json
import sys
import unittest

from kapisch_core.task_contract import ContractError
from multi_task_fixtures import MultiTaskCase, task, write_task


class DecisionTests(MultiTaskCase):
    def test_publish_is_idempotent_and_keyed_by_id(self) -> None:
        first = self.new_decision("d1")
        again = self.new_decision("d1")
        self.assertEqual((first.ref, first.digest), (again.ref, again.digest))
        with self.assertRaisesRegex(
            ContractError, "^record already exists with different bytes$"
        ):
            self.new_decision("d1", answer="Approved with changes")

    def test_run_identity_is_enforced(self) -> None:
        for label, run_id in (
            ("malformed", "not-a-run"),
            ("other run", "b0000000-0000-4000-8000-000000000002"),
            ("missing", None),
        ):
            with self.subTest(run_id=label):
                with self.assertRaisesRegex(ContractError, "^decision run mismatch$"):
                    self.api(
                        "publish_multi_task_decision",
                        self.decision_record("d2", run_id=run_id),
                    )

    def test_supersession_target_must_exist(self) -> None:
        edge = {
            "decision_id": "dX",
            "decision_ref": f".kapisch/runs/{self.run_id}/decisions/dX.json",
            "decision_digest": "0" * 64,
        }
        with self.assertRaisesRegex(ContractError, "^supersedes target is missing$"):
            self.new_decision("d2", supersedes=[edge])
        first = self.new_decision("d1")
        edge = {
            "decision_id": "d1",
            "decision_ref": first.ref,
            "decision_digest": first.digest,
        }
        self.assertEqual(
            self.new_decision("d2", supersedes=[edge]).record["supersedes"], [edge]
        )

    def test_non_object_is_a_contract_error(self) -> None:
        with self.assertRaisesRegex(ContractError, "^record must be a JSON object$"):
            self.api("publish_multi_task_decision", ["not", "an", "object"])

    def test_refused_once_an_outcome_exists(self) -> None:
        self.start([task("A")])
        self.close_run()
        with self.assertRaisesRegex(ContractError, "^Run is closed by an Outcome$"):
            self.new_decision("d2")


class ApplicabilityTests(MultiTaskCase):
    def test_slots_are_numbered_and_identical_retries_are_noops(self) -> None:
        decision = self.new_decision("d1")
        first = self.new_applicability(decision)
        self.assertTrue(first.ref.endswith("/applicability/1.json"))
        self.assertEqual(self.new_applicability(decision).ref, first.ref)
        second = self.new_applicability(decision, reason="Reassessed after review.")
        self.assertTrue(second.ref.endswith("/applicability/2.json"))

    def test_each_binding_field_is_checked(self) -> None:
        decision = self.new_decision("d1")
        stale = "decision applicability is missing, stale, or not applicable"
        for field, value in (
            ("decision_digest", "1" * 64),
            ("answer_digest", "2" * 64),
            ("subject", "something else"),
            ("scope", "elsewhere/"),
        ):
            with self.subTest(field=field):
                with self.assertRaisesRegex(ContractError, f"^{stale}$"):
                    self.new_applicability(decision, **{field: value})

    def test_blocking_results_are_not_publishable(self) -> None:
        decision = self.new_decision("d1")
        for result in ("not_applicable", "ambiguous", "reassessment_required", "x"):
            with self.subTest(result=result):
                with self.assertRaisesRegex(ContractError, "applicability result"):
                    self.new_applicability(decision, result=result)

    def test_unknown_decision_is_refused(self) -> None:
        decision = self.new_decision("d1")
        record = self.applicability_record(decision)
        record["decision_ref"] = decision.ref.replace("d1", "d9")
        with self.assertRaisesRegex(ContractError, "^missing referenced decision$"):
            self.api("publish_multi_task_applicability", record)

    def test_historical_snapshot_must_match_the_decision(self) -> None:
        decision = self.new_decision("d1")
        with self.assertRaisesRegex(
            ContractError, "^original governing inputs mismatch$"
        ):
            self.new_applicability(
                decision,
                original_governing_inputs=[
                    {"ref": "docs/other.md", "digest": "3" * 64}
                ],
            )

    def test_every_stored_slot_is_checked_on_replay(self) -> None:
        decision = self.new_decision("d1")
        valid = self.applicability_record(decision)
        path = self.run_dir / "applicability" / "1.json"
        path.parent.mkdir()
        for field, value in (
            ("decision_ref", decision.ref.replace("d1", "d9")),
            ("decision_ref", None),
            ("decision_digest", "1" * 64),
            ("answer_digest", "2" * 64),
            ("subject", "something else"),
            ("result", "ambiguous"),
            ("reason", " "),
            ("governing_inputs", None),
            ("original_governing_inputs", []),
        ):
            with self.subTest(field=field, value=value):
                path.write_text(json.dumps({**valid, field: value}), "utf-8")
                with self.assertRaises(ContractError):
                    self.status()
        # No WorkOrder names it and its decision is superseded: it still loads.
        path.write_text(json.dumps(valid), "utf-8")
        edge = {"decision_ref": decision.ref, "decision_digest": decision.digest}
        self.new_decision("d2", supersedes=[{"decision_id": "d1", **edge}])
        self.assertEqual(len(self.status()["records"]["applicability"]), 1)


class TaskSchemaTests(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.decision, self.applicability = self.approve("d1")

    def refused(self, tasks: list, message: str) -> None:
        with self.assertRaisesRegex(ContractError, message):
            self.new_revision(1, self.decision, self.applicability, tasks)

    def test_field_rules(self) -> None:
        cases = (
            ("bad id", {"task_id": "not valid!"}, "^invalid task identity$"),
            ("blank scope", {"scope": " "}, "^invalid task scope$"),
            (
                "no criteria",
                {"acceptance_criteria": []},
                "^invalid task acceptance criteria$",
            ),
            (
                "blank criterion",
                {"acceptance_criteria": [""]},
                "^invalid task acceptance criteria$",
            ),
            (
                "no capabilities",
                {"required_capabilities": []},
                "^invalid task required capabilities$",
            ),
            ("depends not list", {"depends_on": "A"}, "^invalid task dependencies$"),
            ("unknown field", {"surprise": 1}, "^invalid task fields$"),
            ("scope result", {"scope_result": "maybe"}, "^invalid task scope result$"),
            ("scope reason", {"scope_reason": ""}, "^invalid task scope reason$"),
            (
                "mode",
                {"repository_access": {"mode": "rw"}},
                "^invalid task repository access$",
            ),
            (
                "access extra",
                {"repository_access": {"mode": "read", "x": 1}},
                "^invalid task repository access$",
            ),
            (
                "read with targets",
                {"write_targets": ["src/"]},
                "^read task cannot have write targets$",
            ),
            (
                "evidence",
                {"evidence_inputs": [{"input_id": "i"}]},
                "^invalid task evidence input$",
            ),
            (
                "evidence digest",
                {
                    "evidence_inputs": [
                        {
                            "input_id": "i",
                            "source_ref": "r",
                            "source_version": "v",
                            "sha256": "nope",
                        }
                    ]
                },
                "^invalid task evidence input$",
            ),
        )
        for label, fields, message in cases:
            with self.subTest(case=label):
                self.refused([{**task("A"), **fields}], message)

    def test_missing_field_is_refused(self) -> None:
        entry = task("A")
        del entry["scope_reason"]
        self.refused([entry], "^invalid task fields$")

    def test_write_target_rules(self) -> None:
        self.refused(
            [task("A", repository_access={"mode": "write"})],
            "^write task requires write targets$",
        )
        for label, target in (
            ("parent", "../x"),
            ("absolute", "/etc/x"),
            ("empty segment", "a//b"),
            ("double slash end", "src//"),
            ("backslash", "a\\b"),
        ):
            with self.subTest(target=label):
                self.refused([write_task("A", [target])], "^invalid task write target$")
        for target in (".kapisch/x", ".kapisch/", ".kapisch"):
            with self.subTest(target=target):
                self.refused(
                    [write_task("A", [target])], "^write target is under .kapisch$"
                )

    def test_directory_and_file_targets_and_evidence_inputs_are_accepted(self) -> None:
        evidence = [
            {
                "input_id": "i",
                "source_ref": "r",
                "source_version": "v",
                "sha256": "4" * 64,
            }
        ]
        revision = self.new_revision(
            1,
            self.decision,
            self.applicability,
            [write_task("A", ["src/", "docs/a.md"], evidence_inputs=evidence)],
        )
        self.assertEqual(revision.record["tasks"][0]["evidence_inputs"], evidence)

    def test_ids_are_unique_even_case_insensitively(self) -> None:
        self.refused([task("A"), task("A")], "^duplicate task identity$")
        self.refused([task("A"), task("a")], "^duplicate task identity$")

    def test_dependency_rules(self) -> None:
        self.refused([task("A", depends_on=["Z"])], "^undeclared task dependency$")
        self.refused(
            [task("A"), task("B", depends_on=["A", "A"])], "^duplicate task dependency$"
        )
        self.refused([task("A", depends_on=["A"])], "^task depends on itself$")
        self.refused(
            [task("A", depends_on=["B"]), task("B", depends_on=["A"])],
            "^task dependency cycle$",
        )
        self.refused(
            [
                task("A", depends_on=["C"]),
                task("B", depends_on=["A"]),
                task("C", depends_on=["B"]),
            ],
            "^task dependency cycle$",
        )

    def test_a_chain_deeper_than_the_recursion_limit_is_accepted(self) -> None:
        depth = sys.getrecursionlimit() + 50
        chain = [task("t0")] + [
            task(f"t{index}", depends_on=[f"t{index - 1}"]) for index in range(1, depth)
        ]
        revision = self.new_revision(1, self.decision, self.applicability, chain)
        self.assertEqual(len(revision.record["tasks"]), depth)

    def test_workorder_fields_and_run_binding(self) -> None:
        cases = (
            (
                "run",
                {"run_id": "b0000000-0000-4000-8000-000000000002"},
                "^WorkOrder run mismatch$",
            ),
            (
                "slot",
                {"revision_seq": 2},
                "^WorkOrder revision does not match its slot$",
            ),
            (
                "bool slot",
                {"revision_seq": True},
                "^WorkOrder revision does not match its slot$",
            ),
            ("no tasks", {"tasks": []}, "^invalid WorkOrder tasks$"),
            ("extra", {"surprise": 1}, "^invalid WorkOrder fields$"),
        )
        for label, fields, message in cases:
            with self.subTest(case=label):
                record = {
                    **self.revision_record(
                        1, self.decision, self.applicability, [task("A")]
                    ),
                    **fields,
                }
                with self.assertRaisesRegex(ContractError, message):
                    self.api("publish_workorder_revision", record)

    def test_decision_must_be_an_approval_covering_subject_and_scope(self) -> None:
        answer = self.new_decision("d2", decision_type="answer")
        applicability = self.new_applicability(answer)
        with self.assertRaisesRegex(ContractError, "^work order is not authorized$"):
            self.new_revision(1, answer, applicability, [task("A")])
        with self.assertRaisesRegex(ContractError, "^work order is not authorized$"):
            self.new_revision(
                1, self.decision, self.applicability, [task("A")], subject="other"
            )

    def test_stale_governing_inputs_need_reassessment(self) -> None:
        (self.root / "docs/spec.md").write_text("changed\n")
        with self.assertRaisesRegex(
            ContractError, "^current governing inputs require reassessment$"
        ):
            self.new_revision(1, self.decision, self.applicability, [task("A")])


class RevisionRuleTests(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.decision, self.applicability, self.first = self.start(
            [task("A"), task("B"), task("C", depends_on=["A"])]
        )

    def revise(self, tasks: list, decision=None, applicability=None, **fields):
        return self.new_revision(
            2,
            decision or self.decision,
            applicability or self.applicability,
            tasks,
            **fields,
        )

    def base(self) -> list:
        return [task("A"), task("B"), task("C", depends_on=["A"])]

    def second_approval(self):
        return self.approve("d2")

    def test_history_is_linear(self) -> None:
        with self.assertRaisesRegex(
            ContractError, "^WorkOrder revision does not match its slot$"
        ):
            self.new_revision(3, self.decision, self.applicability, self.base())
        with self.assertRaisesRegex(
            ContractError, "^WorkOrder identity changed between revisions$"
        ):
            self.revise(self.base(), workorder_id="w2")
        # an identical retry of a published revision is a no-op
        again = self.new_revision(1, self.decision, self.applicability, self.base())
        self.assertEqual(again.digest, self.first.digest)

    def test_adding_a_new_id_under_the_same_decision_is_accepted(self) -> None:
        revision = self.revise(self.base() + [task("D")])
        self.assertEqual(revision.record["revision_seq"], 2)

    def test_edges_and_scope_reason_are_free_on_an_unclaimed_task(self) -> None:
        tasks = [
            task("A"),
            task("B", depends_on=["A"], scope_reason="reworded"),
            task("C"),
        ]
        self.assertEqual(self.revise(tasks).record["tasks"], tasks)

    def test_same_edit_on_a_claimed_task_is_refused(self) -> None:
        self.claim("B")
        tasks = [task("A"), task("B", depends_on=["A"]), task("C", depends_on=["A"])]
        with self.assertRaisesRegex(ContractError, "^claimed task is frozen: B$"):
            self.revise(tasks)
        tasks = [
            task("A"),
            task("B", scope_reason="reworded"),
            task("C", depends_on=["A"]),
        ]
        with self.assertRaisesRegex(ContractError, "^claimed task is frozen: B$"):
            self.revise(tasks)

    def test_other_changes_need_a_new_approval(self) -> None:
        needs_approval = {
            "removal": [task("A"), task("B")],
            "changed scope": [
                task("A", scope="new scope"),
                task("B"),
                task("C", depends_on=["A"]),
            ],
            "changed access": [
                write_task("A", ["src/"]),
                task("B"),
                task("C", depends_on=["A"]),
            ],
        }
        for label, tasks in needs_approval.items():
            with self.subTest(change=label):
                with self.assertRaisesRegex(
                    ContractError, "^revision requires a new approval decision$"
                ):
                    self.revise(tasks)

    def test_a_changed_subject_needs_a_decision_that_covers_it(self) -> None:
        with self.assertRaisesRegex(ContractError, "^work order is not authorized$"):
            self.revise(self.base(), subject="a different subject")
        decision, applicability = self.approve("d2", subject="a different subject")
        revision = self.revise(
            self.base(), decision, applicability, subject="a different subject"
        )
        self.assertEqual(revision.record["subject"], "a different subject")

    def test_a_new_unused_approval_with_fresh_applicability_is_accepted(self) -> None:
        decision, applicability = self.second_approval()
        revision = self.revise([task("A"), task("B")], decision, applicability)
        self.assertEqual(revision.record["decision_id"], "d2")
        self.assertEqual([t["task_id"] for t in revision.record["tasks"]], ["A", "B"])

    def test_an_earlier_decision_is_refused(self) -> None:
        decision, applicability = self.second_approval()
        self.revise(self.base() + [task("D")], decision, applicability)
        with self.assertRaisesRegex(
            ContractError, "^decision is already bound by an earlier revision$"
        ):
            self.new_revision(
                3,
                self.decision,
                self.applicability,
                self.base() + [task("D"), task("E")],
            )

    def test_a_non_approval_decision_is_refused(self) -> None:
        answer = self.new_decision("d2", decision_type="answer")
        applicability = self.new_applicability(answer)
        with self.assertRaisesRegex(ContractError, "^work order is not authorized$"):
            self.revise([task("A")], answer, applicability)

    def test_a_claimed_task_changed_under_a_new_decision_is_refused(self) -> None:
        self.claim("A")
        decision, applicability = self.second_approval()
        tasks = [task("A", scope="changed"), task("B"), task("C", depends_on=["A"])]
        with self.assertRaisesRegex(ContractError, "^claimed task is frozen: A$"):
            self.revise(tasks, decision, applicability)

    def test_removed_then_reintroduced_claimed_task(self) -> None:
        self.claim("A")
        decision, applicability = self.second_approval()
        second = self.revise([task("B")], decision, applicability)
        self.assertEqual([t["task_id"] for t in second.record["tasks"]], ["B"])
        decision3, applicability3 = self.approve("d3")
        changed = [task("A", scope="changed"), task("B")]
        with self.assertRaisesRegex(ContractError, "^claimed task is frozen: A$"):
            self.new_revision(3, decision3, applicability3, changed)
        unchanged = self.new_revision(
            3, decision3, applicability3, [task("A"), task("B")]
        )
        self.assertEqual(unchanged.record["tasks"][0], task("A"))

    def test_reintroducing_an_unclaimed_task_differently_needs_approval(self) -> None:
        decision, applicability = self.second_approval()
        self.revise([task("B")], decision, applicability)
        with self.assertRaisesRegex(
            ContractError, "^revision requires a new approval decision$"
        ):
            self.new_revision(
                3, decision, applicability, [task("A", scope="changed"), task("B")]
            )
        decision3, applicability3 = self.approve("d3")
        self.assertTrue(
            self.new_revision(
                3, decision3, applicability3, [task("A", scope="changed"), task("B")]
            ).ref[-6:],
            "/3.json",
        )

    def test_task_ids_never_change_case_between_revisions(self) -> None:
        with self.assertRaisesRegex(ContractError, "^duplicate task identity$"):
            self.revise(self.base() + [task("b2"), task("B2")])
        with self.assertRaisesRegex(ContractError, "^duplicate task identity$"):
            self.revise([task("a"), task("B"), task("C")])

    def test_stale_applicability_and_unknown_bindings_are_refused(self) -> None:
        stale = "decision applicability is missing, stale, or not applicable"
        record = self.revision_record(2, self.decision, self.applicability, self.base())
        for field, value, message in (
            ("applicability_digest", "5" * 64, stale),
            (
                "applicability_ref",
                record["applicability_ref"].replace("1.json", "9.json"),
                stale,
            ),
            ("decision_digest", "6" * 64, "missing referenced decision"),
            ("decision_id", "d9", "^decision reference mismatch$"),
        ):
            with self.subTest(field=field):
                changed = {**record, field: value}
                with self.assertRaisesRegex(ContractError, message):
                    self.api("publish_workorder_revision", changed)

    def test_refused_once_an_outcome_exists(self) -> None:
        self.close_run()
        with self.assertRaisesRegex(ContractError, "^Run is closed by an Outcome$"):
            self.new_revision(1, self.decision, self.applicability, self.base())


if __name__ == "__main__":
    unittest.main()
