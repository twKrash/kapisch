"""Carry-forward is checked at gate publication, consumption and restart."""

import hashlib
import json
from typing import Any

from kapisch_core._multi_task_snapshot import Snapshot, load_snapshot
from kapisch_core._multi_task_status import completion_failure
from kapisch_core._multi_task_store import RunPaths, Stored
from kapisch_core._task_artifacts import ContractError
from kapisch_core.task_contract import validate_outcome
from multi_task_fixtures import (
    CAPABILITIES,
    DistinctKey,
    MultiTaskCase,
    gate_task,
    git,
    reuse_assessment,
    task,
    write_json,
)
from test_multi_task_attempts import ChainCase


def _rebind(value: Any, digests: dict[str, str]) -> bool:
    changed = False
    if isinstance(value, dict):
        for key, item in list(value.items()):
            if key.endswith("_ref") and isinstance(item, str):
                digest_key = key[:-4] + "_digest"
                new = digests.get(item)
                if digest_key in value and new and value[digest_key] != new:
                    value[digest_key] = new
                    changed = True
            changed |= _rebind(item, digests)
        if (
            isinstance(value.get("ref"), str)
            and "digest" in value
            and (new := digests.get(value["ref"]))
            and value["digest"] != new
        ):
            value["digest"] = new
            changed = True
    elif isinstance(value, list):
        for item in value:
            changed |= _rebind(item, digests)
    return changed


def rebind_digests(case: MultiTaskCase) -> None:
    """Propagate rewritten record bytes through every persisted ref/digest pair."""
    paths = sorted(case.run_dir.rglob("*.json"))
    for _ in range(30):
        digests = {
            f".kapisch/runs/{case.run_id}/{path.relative_to(case.run_dir).as_posix()}": hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in paths
        }
        changed = False
        for path in paths:
            record = json.loads(path.read_text())
            if _rebind(record, digests):
                write_json(path, record)
                changed = True
        if not changed:
            return
    raise AssertionError("digest propagation did not converge")


class CarryForwardCase(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.tasks = [task("A"), task("B", depends_on=["A"])]
        self.start(self.tasks)
        self.claim("A")
        self.result = self.finish("A")
        self.publish_report(1)
        self.old_gate = self.publish_gate(1, self.entries())
        self.head = self.revise(2)

    def revise(self, number: int) -> Any:
        decision, applicability = self.approve(f"d{number}")
        return self.new_revision(number, decision, applicability, self.tasks)

    def assessment(self, **fields: Any) -> dict[str, Any]:
        return {
            **reuse_assessment(self.result, self.head),
            **fields,
        }

    def entries(self, **fields: Any) -> list[dict[str, Any]]:
        return [
            {**gate_task("A", "eligible", self.result), **fields},
            gate_task("B", "pending"),
        ]

    def test_old_gate_does_not_release_dependent_after_authority_change(self):
        self.assertNotIn("B", self.status()["ready"])
        with self.assertRaisesRegex(ContractError, "current reuse assessment"):
            self.claim("B")

    def test_gate_requires_positive_exact_assessment(self):
        self.publish_report(2)
        unassessed = "^result needs a current reuse assessment$"
        invalid = "^invalid carry-forward assessment$"
        unbound = "^carry-forward assessment does not bind the report$"
        cases = [
            ({}, unassessed),
            ({"carry_forward": None}, invalid),
            ({"carry_forward": self.assessment(extra=True)}, invalid),
            ({"carry_forward": self.assessment(reason=" ")}, invalid),
            ({"carry_forward": self.assessment(verdict="maybe")}, invalid),
            ({"carry_forward": self.assessment(purpose="other")}, invalid),
            (
                {"carry_forward": self.assessment(verdict="incompatible")},
                "^carry-forward assessment cannot support gate eligibility$",
            ),
            (
                {"carry_forward": self.assessment(purpose="retry_checkpoint")},
                "^carry-forward purpose does not match the result status$",
            ),
            (
                {"carry_forward": self.assessment(source_result_digest="0" * 64)},
                unbound,
            ),
            (
                {"carry_forward": self.assessment(target_workorder_digest="0" * 64)},
                unbound,
            ),
        ]
        for fields, message in cases:
            with self.subTest(fields=fields):
                with self.assertRaisesRegex(ContractError, message):
                    self.publish_gate(2, self.entries(**fields))
                self.assertFalse((self.run_dir / "gates/2.json").exists())

    def test_assessment_cannot_be_used_at_a_later_revision(self):
        self.publish_report(2)
        self.publish_gate(2, self.entries(carry_forward=self.assessment()))
        self.assertIn("B", self.status()["ready"])
        self.revise(3)
        self.assertNotIn("B", self.status()["ready"])

    def test_restart_replays_claim_against_its_gate_and_validates_outcome(self):
        self.publish_report(2)
        gate = self.publish_gate(2, self.entries(carry_forward=self.assessment()))
        claim = self.claim("B")
        self.assertEqual(claim.record["gate_digest"], gate.digest)
        second = self.finish("B")
        self.head = self.revise(3)
        self.publish_report(3)
        entries = [
            self.entries(carry_forward=self.assessment())[0],
            {
                **gate_task("B", "eligible", second),
                "carry_forward": self.assessment(
                    source_result_ref=second.ref, source_result_digest=second.digest
                ),
            },
        ]
        self.publish_gate(
            3,
            entries,
            completion={
                "complete": True,
                "reason": "done",
                "decision_set": self.decision_set(),
            },
        )
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_status(), self.status())
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)

    def test_negative_assessment_preserves_ineligibility_at_completion(self):
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                {
                    **gate_task("A", "ineligible"),
                    "carry_forward": self.assessment(verdict="incompatible"),
                },
                gate_task("B", "pending"),
            ],
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": self.decision_set(),
            },
        )
        self.assertNotIn("B", self.status()["ready"])
        self.assertFalse(self.status()["completion_possible"])
        with self.assertRaisesRegex(ContractError, "head task is not eligible: A"):
            self.api("publish_multi_task_outcome")
        self.assertFalse((self.run_dir / "outcome.json").exists())

    def test_claim_bound_to_gate_without_assessment_is_rejected(self):
        self.publish_report(2)
        self.publish_gate(2, self.entries(carry_forward=self.assessment()))
        claim = self.claim("B")
        write_json(
            self.run_dir / "tasks/B/claims/1.json",
            {
                **claim.record,
                "gate_ref": self.old_gate.ref,
                "gate_digest": self.old_gate.digest,
            },
        )
        with self.assertRaisesRegex(ContractError, "invalid claim record: B"):
            self.status()

    def test_closed_outcome_rejects_historical_claim_without_assessment(self):
        self.publish_report(2)
        self.publish_gate(2, self.entries(carry_forward=self.assessment()))
        claim = self.claim("B")
        second = self.finish("B")
        self.head = self.revise(3)
        self.publish_report(3)
        entries = [
            self.entries(carry_forward=self.assessment())[0],
            {
                **gate_task("B", "eligible", second),
                "carry_forward": self.assessment(
                    source_result_ref=second.ref,
                    source_result_digest=second.digest,
                ),
            },
        ]
        self.publish_gate(
            3,
            entries,
            completion={
                "complete": True,
                "reason": "done",
                "decision_set": self.decision_set(),
            },
        )
        self.api("publish_multi_task_outcome")
        write_json(
            self.run_dir / "tasks/B/claims/1.json",
            {
                **claim.record,
                "gate_ref": self.old_gate.ref,
                "gate_digest": self.old_gate.digest,
            },
        )
        rebind_digests(self)
        with self.assertRaisesRegex(ContractError, "invalid claim record: B"):
            self.status()
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root, capabilities={})"
        )
        self.assertIn("invalid claim record: B", stderr)

    def test_latest_gate_assessment_is_revalidated_on_load(self):
        self.publish_report(2)
        gate = self.publish_gate(2, self.entries(carry_forward=self.assessment()))
        del gate.record["tasks"][0]["carry_forward"]
        write_json(self.run_dir / "gates/2.json", gate.record)
        with self.assertRaisesRegex(ContractError, "invalid gate record"):
            self.status()

    def test_gate_rejects_duplicate_serialized_assessment_keys(self):
        self.publish_report(2)
        base = self.assessment()
        verdict = dict(base)
        del verdict["verdict"]
        verdict[DistinctKey("verdict", 1)] = "incompatible"
        verdict[DistinctKey("verdict", 2)] = "compatible"
        source = dict(base)
        del source["source_result_ref"]
        source[DistinctKey("source_result_ref", 1)] = "other"
        source[DistinctKey("source_result_ref", 2)] = self.result.ref
        for assessment in (verdict, source):
            with self.subTest(keys=list(assessment)):
                with self.assertRaises(ContractError):
                    self.publish_gate(2, self.entries(carry_forward=assessment))
                self.assertFalse((self.run_dir / "gates/2.json").exists())
        self.publish_gate(2, self.entries(carry_forward=base))
        self.assertIn("B", self.status()["ready"])

    def test_gate_with_blank_reason_or_unlisted_tasks_is_invalid(self):
        self.publish_report(2)
        report = self.stored("aggregations/2.json")
        good = [
            {
                **gate_task("A", "eligible", self.result),
                "carry_forward": self.assessment(),
            },
            gate_task("B", "pending"),
        ]
        blank = [{**good[0], "reason": " "}, good[1]]
        base = {
            "report_ref": report.ref,
            "report_digest": report.digest,
            "tasks": good,
            "issues": [],
        }
        records = [
            {**base, "tasks": blank},
            {**base, "tasks": {"A": good[0]}},
            {**base, "tasks": "A"},
            {**base, "tasks": None},
            {**base, "unexpected": True},
        ]
        for record in records:
            with self.subTest(record=record):
                write_json(self.run_dir / "gates/2.json", record)
                with self.assertRaisesRegex(ContractError, "invalid gate record"):
                    self.status()

    def test_duplicate_gate_task_decisions_are_rejected_before_admission(self):
        self.publish_report(2)
        report = self.stored("aggregations/2.json")
        good = {
            **gate_task("A", "eligible", self.result),
            "carry_forward": self.assessment(),
        }
        bad = gate_task("A", "ineligible")
        for tasks in (
            [bad, good, gate_task("B", "pending")],
            [good, bad, gate_task("B", "pending")],
        ):
            with self.subTest(tasks=tasks):
                write_json(
                    self.run_dir / "gates/2.json",
                    {
                        "report_ref": report.ref,
                        "report_digest": report.digest,
                        "tasks": tasks,
                        "issues": [],
                    },
                )
                with self.assertRaisesRegex(ContractError, "invalid gate record"):
                    self.status()
                with self.assertRaisesRegex(ContractError, "invalid gate record"):
                    self.claim("B")
                with self.assertRaisesRegex(ContractError, "invalid gate record"):
                    self.api("publish_multi_task_outcome")
                self.assertFalse((self.run_dir / "outcome.json").exists())


class RedirectingTaskId(str):
    """A value B that selects C in a dictionary lookup."""

    def __new__(cls) -> "RedirectingTaskId":
        return str.__new__(cls, "B")

    def __hash__(self) -> int:
        return hash("C")

    def __eq__(self, other: object) -> bool:
        return other == "C" or self is other


class AuthorityIdentityCase(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.tasks = [task("A"), task("B", depends_on=["A"])]
        self.decision, self.applicability, self.revision = self.start(self.tasks)
        self.claim("A")
        self.result = self.finish("A")
        self.publish_report(1)
        self.publish_gate(
            1,
            [gate_task("A", "eligible", self.result), gate_task("B", "pending")],
        )

    def test_task_only_revision_needs_no_assessment(self):
        self.new_revision(
            2, self.decision, self.applicability, [*self.tasks, task("C")]
        )
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                gate_task("A", "eligible", self.result),
                gate_task("B", "pending"),
                gate_task("C", "pending"),
            ],
        )
        self.assertIn("B", self.status()["ready"])
        self.claim("B")

    def test_same_decision_reassessment_requires_assessment(self):
        new_applicability = self.new_applicability(
            self.decision, reason="Reassessed for the same decision."
        )
        revision = self.new_revision(2, self.decision, new_applicability, self.tasks)
        self.assertNotIn("B", self.status()["ready"])
        with self.assertRaisesRegex(ContractError, "current reuse assessment"):
            self.claim("B")
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                {
                    **gate_task("A", "eligible", self.result),
                    "carry_forward": reuse_assessment(self.result, revision),
                },
                gate_task("B", "pending"),
            ],
        )
        self.assertIn("B", self.status()["ready"])
        self.claim("B")


class TaskIdentityCase(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.tasks = [
            task("A"),
            task("B", depends_on=["A"]),
            task("C"),
        ]
        decision, applicability, _ = self.start(self.tasks)
        self.claim("A")
        self.result = self.finish("A")
        self.publish_report(1)
        self.publish_gate(
            1,
            [
                gate_task("A", "eligible", self.result),
                gate_task("B", "pending"),
                gate_task("C", "pending"),
            ],
        )
        decision2, applicability2 = self.approve("d2")
        self.revision = self.new_revision(2, decision2, applicability2, self.tasks)

    def test_caller_task_identity_cannot_redirect_admission(self):
        redirect = RedirectingTaskId()
        self.assertEqual(redirect, "C")
        with self.assertRaisesRegex(
            ContractError, "^task is not in the head WorkOrder$"
        ):
            self.api(
                "claim_task",
                redirect,
                workspace_id="ws-b",
                capabilities=CAPABILITIES,
            )
        self.assertFalse((self.run_dir / "tasks/B").exists())
        self.assertNotIn("B", self.status()["ready"])
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                {
                    **gate_task("A", "eligible", self.result),
                    "carry_forward": reuse_assessment(self.result, self.revision),
                },
                gate_task("B", "pending"),
                gate_task("C", "pending"),
            ],
        )
        self.assertEqual(self.claim("B").record["task_id"], "B")

    def test_caller_task_identity_cannot_redirect_result_publication(self):
        redirect = RedirectingTaskId()
        self.claim("C", workspace_id="ws-c")
        claim = self.stored("tasks/C/claims/1.json")
        report = {
            "status": "succeeded",
            "worker_invoked": True,
            "reason": "fixture",
        }
        with self.assertRaisesRegex(ContractError, "^task has no claim$"):
            self.api(
                "record_attempt_result",
                redirect,
                report,
                workspace_id="ws-c",
                claim_ref=claim.ref,
                claim_digest=claim.digest,
            )
        self.assertFalse((self.run_dir / "tasks/B/results").exists())
        self.assertFalse((self.run_dir / "tasks/C/results").exists())
        result = self.finish("C", workspace_id="ws-c")
        self.assertEqual(result.record["task_id"], "C")
        self.assertTrue((self.run_dir / "tasks/C/results/1.json").exists())


class HistoricalReportReplayCase(ChainCase):
    def workorder_tasks(self) -> list[dict[str, Any]]:
        return [task("A"), task("B", depends_on=["A"])]

    def set_evidence(self, slot: int, name: str, digest: str) -> None:
        claim = self.stored(f"tasks/A/claims/{slot}.json")
        path = self.run_dir / f"tasks/A/results/{slot}.json"
        record = json.loads(path.read_text())
        record["evidence"] = [
            {"ref": claim.record["output_ref"] + name, "sha256": digest}
        ]
        write_json(path, record)

    def setUp(self) -> None:
        super().setUp()
        self.attempt("A", 1, "failed")
        self.set_evidence(1, "x.txt", "1" * 64)
        decision2, applicability2 = self.approve("d2")
        self.rev2 = self.new_revision(
            2, decision2, applicability2, self.workorder_tasks()
        )
        decision3, applicability3 = self.approve("d3")
        self.rev3 = self.new_revision(
            3, decision3, applicability3, self.workorder_tasks()
        )
        self.attempt("A", 2, "succeeded")
        self.set_evidence(2, "y.txt", "2" * 64)
        self.result2 = self.stored("tasks/A/results/2.json")
        self.publish_report(1, self.report_entries(1))
        self.gate1 = self.publish_gate(
            1,
            [
                {
                    **gate_task("A", "eligible", self.result2),
                    "carry_forward": reuse_assessment(self.result2, self.rev3),
                },
                gate_task("B", "pending"),
            ],
        )
        self.attempt(
            "B",
            1,
            None,
            claim={
                "workorder_ref": self.rev3.ref,
                "workorder_digest": self.rev3.digest,
                "gate_ref": self.gate1.ref,
                "gate_digest": self.gate1.digest,
            },
        )
        self.claim_b = self.stored("tasks/B/claims/1.json")
        self.publish_report(2, self.report_entries(2))
        self.gate2 = self.publish_gate(
            2,
            [
                {
                    **gate_task("A", "eligible", self.result2),
                    "carry_forward": reuse_assessment(self.result2, self.rev3),
                },
                gate_task("B", "pending"),
            ],
        )

    def item(self, task_id: str, slot: int) -> dict[str, Any]:
        claim = self.stored(f"tasks/{task_id}/claims/{slot}.json")
        result = self.stored(f"tasks/{task_id}/results/{slot}.json")
        return {
            "claim_ref": claim.ref,
            "claim_digest": claim.digest,
            "result_ref": result.ref,
            "result_digest": result.digest,
            "status": result.record["status"],
            "evidence_refs": [],
        }

    def report_entries(self, number: int) -> list[dict[str, Any]]:
        a_entry = {
            "task_id": "A",
            "in_head": True,
            "findings": "fixture",
            **self.item("A", 2),
            "earlier_attempts": [self.item("A", 1)],
        }
        if number == 1:
            b_entry = {
                "task_id": "B",
                "status": "not_started",
                "in_head": True,
                "evidence_refs": [],
                "findings": "fixture",
            }
        elif number == 2:
            b_entry = {
                "task_id": "B",
                "status": "missing",
                "in_head": True,
                "claim_ref": self.claim_b.ref,
                "claim_digest": self.claim_b.digest,
                "evidence_refs": [],
                "findings": "fixture",
            }
        else:
            claim_b = self.stored("tasks/B/claims/1.json")
            result_b = self.stored("tasks/B/results/1.json")
            b_entry = {
                "task_id": "B",
                "in_head": True,
                "findings": "fixture",
                "claim_ref": claim_b.ref,
                "claim_digest": claim_b.digest,
                "result_ref": result_b.ref,
                "result_digest": result_b.digest,
                "status": result_b.record["status"],
                "evidence_refs": [],
            }
        return [a_entry, b_entry]

    def rewrite_report1(self, mutate: Any) -> None:
        path = self.run_dir / "aggregations/1.json"
        record = json.loads(path.read_text())
        mutate(record["tasks"][0])
        write_json(path, record)
        rebind_digests(self)

    def assert_rejected(self) -> None:
        with self.assertRaises(ContractError):
            self.status()
        stderr = self.fresh_failure(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )
        self.assertIn("ContractError", stderr)

    def test_historical_report_without_earlier_history_is_rejected(self):
        self.rewrite_report1(lambda entry: entry.pop("earlier_attempts"))
        self.assert_rejected()

    def test_historical_report_with_wrong_main_claim_is_rejected(self):
        self.rewrite_report1(
            lambda entry: entry.update(claim_ref=entry["claim_ref"] + ".wrong")
        )
        self.assert_rejected()

    def test_historical_report_with_foreign_main_evidence_is_rejected(self):
        self.rewrite_report1(
            lambda entry: entry.update(
                evidence_refs=[{"ref": "other", "sha256": "3" * 64}]
            )
        )
        self.assert_rejected()

    def test_historical_report_with_removed_consumed_result_is_rejected(self):
        (self.run_dir / "tasks/A/results/2.json").unlink()
        with self.assertRaisesRegex(ContractError, "^invalid claim record: B$"):
            self.status()
        stderr = self.fresh_failure(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )
        self.assertIn("invalid claim record: B", stderr)

    def test_historical_gate_with_duplicate_decisions_is_rejected(self):
        path = self.run_dir / "gates/1.json"
        record = json.loads(path.read_text())
        good = record["tasks"][0]
        record["tasks"] = [
            gate_task("A", "ineligible"),
            good,
            record["tasks"][1],
        ]
        write_json(path, record)
        rebind_digests(self)
        with self.assertRaisesRegex(ContractError, "invalid gate record"):
            self.status()

    def complete_run(self) -> Any:
        result_b = self.finish("B")
        self.publish_report(3, self.report_entries(3))
        self.publish_gate(
            3,
            [
                {
                    **gate_task("A", "eligible", self.result2),
                    "carry_forward": reuse_assessment(self.result2, self.rev3),
                },
                {
                    **gate_task("B", "eligible", result_b),
                    "carry_forward": reuse_assessment(result_b, self.rev3),
                },
            ],
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": self.decision_set(),
            },
        )
        return result_b

    def close_run(self) -> Any:
        self.complete_run()
        return self.api("publish_multi_task_outcome")

    def test_outcome_publication_rejects_report_that_drops_earlier_history(self):
        self.complete_run()
        path = self.run_dir / "aggregations/3.json"
        record = json.loads(path.read_text())
        record["tasks"][0].pop("earlier_attempts")
        write_json(path, record)
        rebind_digests(self)
        with self.assertRaises(ContractError):
            self.api("publish_multi_task_outcome")
        self.assertFalse((self.run_dir / "outcome.json").exists())

    def test_closed_outcome_rejects_malformed_historical_report(self):
        self.close_run()
        self.rewrite_report1(lambda entry: entry.pop("earlier_attempts"))
        with self.assertRaises(ContractError):
            validate_outcome(
                self.root, self.run_ref, source_root=self.root, capabilities={}
            )
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root, capabilities={})"
        )
        self.assertIn("ContractError", stderr)

    def test_outcome_condition_five_checks_current_reuse_assessment(self):
        self.complete_run()
        run = RunPaths(self.root, self.root, self.run_id)
        snap = load_snapshot(run)
        gate = snap.latest_gate
        assert gate is not None
        stale = reuse_assessment(self.result2, self.rev2)
        mutations = {
            "missing": lambda entry: entry.pop("carry_forward"),
            "stale": lambda entry: entry.update(carry_forward=stale),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                tasks = [dict(entry) for entry in gate.record["tasks"]]
                a_entry = next(e for e in tasks if e["task_id"] == "A")
                mutate(a_entry)
                changed = Stored(gate.ref, gate.digest, {**gate.record, "tasks": tasks})
                changed_snap = Snapshot(
                    snap.run,
                    snap.history,
                    snap.reports,
                    [*snap.gates[:-1], changed],
                    snap.closed,
                )
                self.assertEqual(
                    completion_failure(changed_snap),
                    {"condition": 5, "message": "head task is not eligible: A"},
                )

    def test_outcome_refuses_persisted_gate_without_current_reuse_assessment(self):
        result_b = self.finish("B")
        self.publish_report(3, self.report_entries(3))
        report = self.stored("aggregations/3.json")
        bad_entries = {
            "missing": gate_task("A", "eligible", self.result2),
            "stale": {
                **gate_task("A", "eligible", self.result2),
                "carry_forward": reuse_assessment(self.result2, self.rev2),
            },
        }
        for label, a_entry in bad_entries.items():
            with self.subTest(label=label):
                write_json(
                    self.run_dir / "gates/3.json",
                    {
                        "report_ref": report.ref,
                        "report_digest": report.digest,
                        "tasks": [a_entry, gate_task("B", "eligible", result_b)],
                        "issues": [],
                        "completion": {
                            "complete": True,
                            "reason": "fixture",
                            "decision_set": self.decision_set(),
                        },
                    },
                )
                with self.assertRaisesRegex(ContractError, "invalid gate record"):
                    self.api("publish_multi_task_outcome")
                self.assertFalse((self.run_dir / "outcome.json").exists())

    def test_closed_outcome_rejects_report_that_drops_earlier_history(self):
        self.close_run()
        path = self.run_dir / "aggregations/3.json"
        record = json.loads(path.read_text())
        record["tasks"][0].pop("earlier_attempts")
        write_json(path, record)
        rebind_digests(self)
        with self.assertRaises(ContractError):
            validate_outcome(
                self.root, self.run_ref, source_root=self.root, capabilities={}
            )
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root, capabilities={})"
        )
        self.assertIn("ContractError", stderr)

    def test_final_gate_refuses_missing_reuse_assessment(self):
        result_b = self.finish("B")
        self.publish_report(3, self.report_entries(3))
        with self.assertRaisesRegex(ContractError, "current reuse assessment"):
            self.publish_gate(
                3,
                [
                    gate_task("A", "eligible", self.result2),
                    gate_task("B", "eligible", result_b),
                ],
                completion={
                    "complete": True,
                    "reason": "fixture",
                    "decision_set": self.decision_set(),
                },
            )
        self.assertFalse((self.run_dir / "gates/3.json").exists())
        self.assertFalse((self.run_dir / "outcome.json").exists())

    def test_final_gate_refuses_stale_reuse_assessment(self):
        result_b = self.finish("B")
        self.publish_report(3, self.report_entries(3))
        stale = reuse_assessment(self.result2, self.rev2)
        with self.assertRaises(ContractError):
            self.publish_gate(
                3,
                [
                    {
                        **gate_task("A", "eligible", self.result2),
                        "carry_forward": stale,
                    },
                    gate_task("B", "eligible", result_b),
                ],
                completion={
                    "complete": True,
                    "reason": "fixture",
                    "decision_set": self.decision_set(),
                },
            )
        self.assertFalse((self.run_dir / "gates/3.json").exists())


class CheckpointInputsCase(ChainCase):
    def workorder_tasks(self) -> list[dict[str, Any]]:
        return [task("A")]

    def setUp(self) -> None:
        MultiTaskCase.setUp(self)
        (self.root / "docs/a").write_bytes(b"alpha")
        (self.root / "docs/b").write_bytes(b"beta")
        git(self.root, "add", "docs/a", "docs/b")
        git(self.root, "commit", "-qm", "checkpoint inputs")
        self.inputs = [self.input_entry("docs/a", b"alpha")]
        decision, applicability = self.approve("d1")
        self.revision = self.new_revision(
            1, decision, applicability, self.workorder_tasks()
        )
        self.base = git(self.root, "rev-parse", "HEAD")
        self.attempt("A", 1, "failed")

    def input_entry(self, ref: str, content: bytes) -> dict[str, str]:
        return {"ref": ref, "digest": hashlib.sha256(content).hexdigest()}

    def next_revision(self, number: int, inputs: list[dict[str, str]]) -> Any:
        self.inputs = inputs
        decision, applicability = self.approve(f"d{number}")
        return self.new_revision(
            number, decision, applicability, self.workorder_tasks()
        )

    def item(self, slot: int, **changes: Any) -> dict[str, Any]:
        claim = self.stored(f"tasks/A/claims/{slot}.json")
        result = self.stored(f"tasks/A/results/{slot}.json")
        return {
            "claim_ref": claim.ref,
            "claim_digest": claim.digest,
            "result_ref": result.ref,
            "result_digest": result.digest,
            "status": result.record["status"],
            "evidence_refs": [],
            **changes,
        }

    def report_entry(self, slot: int, earlier: int = 0) -> dict[str, Any]:
        entry = {
            "task_id": "A",
            "in_head": True,
            "findings": "fixture",
            **self.item(slot),
        }
        if earlier:
            entry["earlier_attempts"] = [
                self.item(count) for count in range(1, earlier + 1)
            ]
        return entry

    def checkpoint_assessment(self, result: Any, target: Any) -> dict[str, str]:
        return {
            "purpose": "retry_checkpoint",
            "verdict": "compatible",
            "reason": "Checkpoint remains valid.",
            "source_result_ref": result.ref,
            "source_result_digest": result.digest,
            "target_workorder_ref": target.ref,
            "target_workorder_digest": target.digest,
        }

    def build_chain(self, third_content: bytes, *, commit_third: bool) -> Any:
        rev2 = self.next_revision(2, [self.input_entry("docs/b", b"beta")])
        self.publish_report(1, [self.report_entry(1)])
        result1 = self.stored("tasks/A/results/1.json")
        gate1 = self.publish_gate(
            1,
            [
                {
                    **gate_task("A", "ineligible"),
                    "carry_forward": self.checkpoint_assessment(result1, rev2),
                }
            ],
        )
        if commit_third:
            (self.root / "docs/a").write_bytes(third_content)
            git(self.root, "add", "docs/a")
            git(self.root, "commit", "-qm", "update governing input")
        rev3 = self.next_revision(3, [self.input_entry("docs/a", third_content)])
        self.attempt(
            "A",
            2,
            "interrupted",
            claim={
                "workorder_ref": rev2.ref,
                "workorder_digest": rev2.digest,
                "gate_ref": gate1.ref,
                "gate_digest": gate1.digest,
            },
        )
        result2 = self.stored("tasks/A/results/2.json")
        self.publish_report(2, [self.report_entry(2, earlier=1)])
        gate2 = self.publish_gate(
            2,
            [
                {
                    **gate_task("A", "ineligible"),
                    "carry_forward": self.checkpoint_assessment(result2, rev3),
                }
            ],
        )
        return rev3, gate2

    def test_reintroduced_changed_digest_at_same_checkpoint_is_rejected(self):
        rev3, gate2 = self.build_chain(b"gamma", commit_third=True)
        self.attempt(
            "A",
            3,
            "succeeded",
            claim={
                "workorder_ref": rev3.ref,
                "workorder_digest": rev3.digest,
                "gate_ref": gate2.ref,
                "gate_digest": gate2.digest,
            },
        )
        with self.assertRaisesRegex(
            ContractError, "retry changes a governing input: A"
        ):
            self.status()
        stderr = self.fresh_failure(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )
        self.assertIn("retry changes a governing input: A", stderr)

    def closed_same_digest_chain(self) -> Any:
        rev3, gate2 = self.build_chain(b"alpha", commit_third=False)
        self.attempt(
            "A",
            3,
            "succeeded",
            claim={
                "workorder_ref": rev3.ref,
                "workorder_digest": rev3.digest,
                "gate_ref": gate2.ref,
                "gate_digest": gate2.digest,
            },
        )
        result3 = self.stored("tasks/A/results/3.json")
        self.publish_report(3, [self.report_entry(3, earlier=2)])
        self.publish_gate(
            3,
            [gate_task("A", "eligible", result3)],
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": self.decision_set(),
            },
        )
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        return outcome

    def set_baseline(self, claims: tuple[int, ...], commit: str) -> None:
        for number in claims:
            path = self.run_dir / f"tasks/A/claims/{number}.json"
            claim = json.loads(path.read_text())
            claim["base_commit"] = commit
            write_json(path, claim)
        rebind_digests(self)

    def assert_closed_baseline_rejected(self) -> None:
        with self.assertRaisesRegex(ContractError, "retry changes the base commit: A"):
            validate_outcome(
                self.root, self.run_ref, source_root=self.root, capabilities={}
            )
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root, capabilities={})"
        )
        self.assertIn("retry changes the base commit: A", stderr)

    def test_earlier_retry_descendant_baseline_is_rejected_at_closed_outcome(self):
        self.closed_same_digest_chain()
        git(self.root, "commit", "--allow-empty", "-qm", "descendant")
        descendant = git(self.root, "rev-parse", "HEAD")
        self.set_baseline((2, 3), descendant)
        self.assert_closed_baseline_rejected()

    def test_later_retry_moved_baseline_is_rejected_at_closed_outcome(self):
        self.closed_same_digest_chain()
        git(self.root, "commit", "--allow-empty", "-qm", "descendant")
        descendant = git(self.root, "rev-parse", "HEAD")
        self.set_baseline((3,), descendant)
        self.assert_closed_baseline_rejected()


class RetryCarryForwardCase(ChainCase):
    def checkpoint(self, *, changed_input: bool = False) -> dict[str, str]:
        self.claim("A")
        self.failed = self.finish("A", "failed")
        if changed_input:
            raw = b"revised requirements\n"
            (self.root / "docs/spec.md").write_bytes(raw)
            git(self.root, "commit", "-qam", "change requirements")
            self.inputs = [
                {"ref": "docs/spec.md", "digest": hashlib.sha256(raw).hexdigest()}
            ]
        decision, applicability = self.approve("d2")
        self.target = self.new_revision(
            2, decision, applicability, self.workorder_tasks()
        )
        self.publish_report(1)
        self.entry = gate_task("A", "ineligible")
        return {
            "workorder_ref": self.target.ref,
            "workorder_digest": self.target.digest,
        }

    def checkpoint_gate(self, *, assessed: bool) -> dict[str, str]:
        if assessed:
            self.entry["carry_forward"] = {
                "purpose": "retry_checkpoint",
                "verdict": "compatible",
                "reason": "Checkpoint remains valid.",
                "source_result_ref": self.failed.ref,
                "source_result_digest": self.failed.digest,
                "target_workorder_ref": self.target.ref,
                "target_workorder_digest": self.target.digest,
            }
        gate = self.publish_gate(1, [self.entry, gate_task("B", "pending")])
        return {"gate_ref": gate.ref, "gate_digest": gate.digest}

    def test_retry_replay_requires_assessment(self):
        head = self.checkpoint()
        gate = self.checkpoint_gate(assessed=False)
        self.attempt("A", 2, None, claim={**head, **gate})
        with self.assertRaisesRegex(ContractError, "invalid claim record: A"):
            self.status()

    def test_retry_replays_compatible_checkpoint_after_later_gate(self):
        head = self.checkpoint()
        gate = self.checkpoint_gate(assessed=True)
        self.attempt("A", 2, None, claim={**head, **gate})
        self.publish_report(2)
        self.publish_gate(2, [gate_task("A", "ineligible"), gate_task("B", "pending")])
        self.assertEqual(self.fresh_status(), self.status())

    def test_same_path_changed_digest_cannot_be_carried_at_same_checkpoint(self):
        head = self.checkpoint(changed_input=True)
        gate = self.checkpoint_gate(assessed=True)
        self.attempt("A", 2, None, claim={**head, **gate})
        self.refuses("retry changes a governing input: A")


class MissingDependencyTipCase(ChainCase):
    def workorder_tasks(self) -> list[dict[str, Any]]:
        return [task("A"), task("C"), task("B", depends_on=["A", "C"])]

    def test_replay_skips_absent_dependency_and_rejects_unassessed_one(self):
        # A persisted claim need not have gone through admission: A has no attempt.
        self.attempt("C", 1, "succeeded")
        decision, applicability = self.approve("d2")
        head = self.new_revision(2, decision, applicability, self.workorder_tasks())
        self.attempt(
            "B",
            1,
            None,
            claim={"workorder_ref": head.ref, "workorder_digest": head.digest},
        )
        with self.assertRaisesRegex(ContractError, "^invalid claim record: B$"):
            self.status()
