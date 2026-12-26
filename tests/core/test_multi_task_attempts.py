"""Attempt chains: slot pairing, chain invariants and multi-attempt histories.

Chains are written by hand so a test can break exactly one fact (retry_task has
its own suite). Each
invalid chain mutates exactly one fact of an otherwise valid one and recomputes the
digests downstream of it, so the named diagnostic is the only thing that can fire.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
import uuid
from types import SimpleNamespace
from typing import Any
from unittest import mock

from kapisch_core import _multi_task_snapshot, task_contract
from kapisch_core._multi_task_attempts import (
    MAX_ATTEMPTS,
    new_attempt_id,
    validate_attempts,
)
from kapisch_core._multi_task_records import decision_records
from kapisch_core._multi_task_snapshot import _check_claim_gates
from kapisch_core._multi_task_store import RunPaths, load_numbered, load_tasks
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import CAPABILITIES, MultiTaskCase, git, task, write_json

SHA = "a" * 64


class ChainCase(MultiTaskCase):
    gate_digest = SHA

    def workorder_tasks(self) -> list[dict[str, Any]]:
        return [task("A"), task("B")]

    def setUp(self) -> None:
        super().setUp()
        self.start(self.workorder_tasks())
        self.paths = RunPaths(self.root, self.root, self.run_id)
        self.revision = self.stored("workorders/1.json")
        self.base = git(self.root, "rev-parse", "HEAD")

    def gate_ref(self, number: int | str) -> str:
        return f".kapisch/runs/{self.run_id}/gates/{number}.json"

    def attempt(
        self,
        task_id: str,
        slot: int,
        status: str | None,
        claim: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        drop: tuple[str, ...] = (),
    ) -> None:
        """Hand-write ``claims/<slot>.json`` and, with a status, its result."""
        attempt_id = (claim or {}).get("attempt_id", new_attempt_id())
        record: dict[str, Any] = {
            "run_id": self.run_id,
            "task_id": task_id,
            "attempt_seq": slot,
            "attempt_id": attempt_id,
            "output_ref": f".kapisch/runs/{self.run_id}/tasks/{task_id}/outputs/{attempt_id}/",
            "mode": "read",
            "workorder_ref": self.revision.ref,
            "workorder_digest": self.revision.digest,
            "gate_ref": None,
            "gate_digest": None,
            "workspace_id": "ws-1",
            "base_commit": self.base,
            "capabilities": CAPABILITIES,
        }
        if slot > 1:
            ended = f"tasks/{task_id}/results/{slot - 1}.json"
            link = self.stored(ended) if (self.run_dir / ended).exists() else None
            record["retry_of"] = {
                "ref": link.ref if link else "missing",
                "digest": link.digest if link else SHA,
            }
        record.update(claim or {})
        for key in drop:
            del record[key]
        write_json(self.run_dir / f"tasks/{task_id}/claims/{slot}.json", record)
        if status is None:
            return
        stored = self.stored(f"tasks/{task_id}/claims/{slot}.json")
        closing: dict[str, Any] = {
            "run_id": self.run_id,
            "task_id": task_id,
            "attempt_seq": slot,
            "attempt_id": record["attempt_id"],
            "claim_ref": stored.ref,
            "claim_digest": stored.digest,
            "status": status,
            "worker_invoked": True,
            "reason": "fixture",
            "evidence": [],
            "scope_violations": [],
        }
        if record["mode"] == "write":
            closing["outputs"] = []
        closing.update(result or {})
        write_json(self.run_dir / f"tasks/{task_id}/results/{slot}.json", closing)

    def binding(self, number: int | None) -> dict[str, Any]:
        ref = None if number is None else self.gate_ref(number)
        return {
            "gate_ref": ref,
            "gate_digest": None if ref is None else self.gate_digest,
        }

    def gated(self, task_id: str, before: int | None, after: int | None) -> None:
        self.attempt(task_id, 1, "failed", claim=self.binding(before))
        self.attempt(task_id, 2, "succeeded", claim=self.binding(after))

    def clear(self, task_id: str) -> None:
        for path in (self.run_dir / f"tasks/{task_id}").glob("*/*.json"):
            path.unlink()

    def chain(self, task_id: str, *statuses: str | None) -> None:
        for slot, status in enumerate(statuses, start=1):
            self.attempt(task_id, slot, status)

    def validate(self) -> None:
        validate_attempts(
            self.paths, load_tasks(self.paths), load_numbered(self.paths, "workorders")
        )

    def refuses(self, message: str) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.validate()


class ValidChainTests(ChainCase):
    def test_each_legal_shape_is_accepted(self) -> None:
        for statuses in (
            (),
            ("succeeded",),
            (None,),
            ("failed", "succeeded"),
            ("interrupted", "failed", "succeeded"),
            ("failed", "failed", "failed"),
            ("failed", None),
        ):
            with self.subTest(statuses=statuses):
                self.chain("A", *statuses)
                self.validate()
                self.clear("A")

    def test_the_digest_is_over_the_raw_bytes_of_the_predecessor(self) -> None:
        self.attempt("A", 1, "failed")
        path = self.run_dir / "tasks/A/results/1.json"
        path.write_text(json.dumps(json.loads(path.read_text()), indent=4))
        self.attempt("A", 2, "succeeded")
        self.validate()
        path.write_text(json.dumps(json.loads(path.read_text())))
        self.refuses("retry does not link the preceding result: A")

    def test_gate_and_revision_slots_compare_as_numbers(self) -> None:
        for before, after in ((None, 2), (2, 2), (2, 10)):
            with self.subTest(before=before, after=after):
                self.gated("A", before, after)
                self.validate()
                self.clear("A")


class ClaimShapeTests(ChainCase):
    def test_each_claim_defect_is_refused_on_its_own(self) -> None:
        v4 = str(uuid.uuid4())
        bad_gate = {"gate_ref": self.gate_ref(1), "gate_digest": None}
        other_run = ".kapisch/runs/other/gates/1.json"
        cases: dict[str, dict[str, Any]] = {
            "boolean sequence": {"attempt_seq": True},
            "float sequence": {"attempt_seq": 1.0},
            "wrong sequence": {"attempt_seq": 2},
            "missing sequence": {"attempt_seq": None},
            "uuid4 identity": {"attempt_id": v4},
            "identity not a string": {"attempt_id": 5},
            "foreign output": {"output_ref": "elsewhere/"},
            "retry link on the first claim": {"retry_of": None},
            "half a gate binding": bad_gate,
            "gate in another Run": {"gate_ref": other_run, "gate_digest": SHA},
            "gate slot zero": {"gate_ref": self.gate_ref(0), "gate_digest": SHA},
            "gate digest": {"gate_ref": self.gate_ref(1), "gate_digest": "xyz"},
            "no capabilities": {"capabilities": {}},
            "bad commit": {"base_commit": "abc"},
        }
        for label, claim in cases.items():
            with self.subTest(label):
                self.attempt("A", 1, "failed", claim=claim)
                self.refuses("invalid claim record: A")
                self.clear("A")

    def test_an_oversized_gate_slot_is_an_invalid_claim(self) -> None:
        previous = sys.get_int_max_str_digits()
        try:
            sys.set_int_max_str_digits(640)
            claim = {"gate_ref": self.gate_ref("1" * 5000), "gate_digest": SHA}
            self.attempt("A", 1, "failed", claim=claim)
            self.refuses("invalid claim record: A")
        finally:
            sys.set_int_max_str_digits(previous)

    def test_a_retry_needs_its_own_declaration_and_link(self) -> None:
        missing = {
            name: entry
            for name, entry in CAPABILITIES.items()
            if name != "local_execution_only"
        }
        for label, claim, drop in (
            ("no local-only declaration", {"capabilities": missing}, ()),
            ("no retry link", {}, ("retry_of",)),
            ("sequence 1 again", {"attempt_seq": 1}, ()),
        ):
            with self.subTest(label):
                self.attempt("A", 1, "failed")
                self.attempt("A", 2, "succeeded", claim=claim, drop=drop)
                self.refuses("invalid claim record: A")
                self.clear("A")

    def test_each_result_defect_is_refused_on_its_own(self) -> None:
        for label, result in (
            ("boolean sequence", {"attempt_seq": True}),
            ("float sequence", {"attempt_seq": 1.0}),
            ("wrong sequence", {"attempt_seq": 2}),
            ("another task", {"task_id": "B"}),
            ("another attempt", {"attempt_id": new_attempt_id()}),
            ("another claim", {"claim_digest": SHA}),
            ("unknown status", {"status": "bogus"}),
            ("numeric worker flag", {"worker_invoked": 1}),
            ("no worker flag", {"worker_invoked": None}),
            ("blank reason", {"reason": " "}),
            ("no reason", {"reason": None}),
        ):
            with self.subTest(label):
                self.attempt("A", 1, "failed", result=result)
                self.refuses("invalid result record: A")
                self.clear("A")

    def test_a_result_that_names_the_other_claim_is_refused(self) -> None:
        self.chain("A", "failed", "failed")
        first = self.stored("tasks/A/claims/1.json")
        path = self.run_dir / "tasks/A/results/2.json"
        record = json.loads(path.read_text())
        record |= {"claim_ref": first.ref, "claim_digest": first.digest}
        write_json(path, record)
        self.refuses("invalid result record: A")


class WorkOrderBindingTests(ChainCase):
    def test_the_bound_workorder_must_exist_and_hold_the_task(self) -> None:
        for label, claim in (
            ("unknown reference", {"workorder_ref": "nowhere"}),
            ("wrong digest", {"workorder_digest": SHA}),
        ):
            with self.subTest(label):
                self.attempt("A", 1, "failed", claim=claim)
                self.refuses("claim binds an unknown WorkOrder")
                self.clear("A")
        self.attempt("C", 1, "failed")
        self.refuses("claim binds an unknown WorkOrder")

    def test_the_claim_mode_must_equal_the_entry_mode(self) -> None:
        self.attempt("A", 1, "failed", claim={"mode": "write"})
        self.refuses("invalid claim record: A")

    def test_a_retry_may_not_bind_an_earlier_workorder(self) -> None:
        decision = self.stored("decisions/d1.json")
        applicability = self.stored("applicability/1.json")
        self.new_revision(2, decision, applicability, [task("A"), task("B"), task("C")])
        second = self.stored("workorders/2.json")
        later = {"workorder_ref": second.ref, "workorder_digest": second.digest}
        self.attempt("A", 1, "failed", claim=later)
        self.attempt("A", 2, "succeeded")
        self.refuses("retry binds an earlier WorkOrder or gate: A")
        self.clear("A")
        self.attempt("A", 1, "failed")
        self.attempt("A", 2, "succeeded", claim=later)
        self.validate()


class ChainOrderTests(ChainCase):
    def test_only_a_failed_or_interrupted_attempt_has_a_successor(self) -> None:
        for statuses in (
            ("succeeded", "failed"),
            ("cancelled", "failed"),
            (None, None),
        ):
            with self.subTest(statuses=statuses):
                self.chain("A", *statuses)
                self.refuses("attempt is not retryable: A")
                self.clear("A")

    def test_the_budget_counts_every_published_claim(self) -> None:
        self.assertEqual(MAX_ATTEMPTS, 3)
        self.chain("A", "failed", "failed", "failed", None)
        self.refuses("attempt limit exceeded: A")

    def test_the_link_names_the_preceding_result_exactly(self) -> None:
        self.chain("B", "failed")
        elsewhere = self.stored("tasks/B/results/1.json")
        self.attempt("A", 1, "failed")
        previous = self.stored("tasks/A/results/1.json")
        for label, link in (
            ("another task", {"ref": elsewhere.ref, "digest": elsewhere.digest}),
            ("wrong reference", {"ref": elsewhere.ref, "digest": previous.digest}),
            ("wrong digest", {"ref": previous.ref, "digest": SHA}),
            ("extra key", {"ref": previous.ref, "digest": previous.digest, "x": 1}),
            ("not an object", previous.ref),
        ):
            with self.subTest(label):
                self.attempt("A", 2, "succeeded", claim={"retry_of": link})
                self.refuses("retry does not link the preceding result: A")

    def test_the_baseline_never_moves(self) -> None:
        (self.root / "docs/next.md").write_text("next\n")
        git(self.root, "add", "docs/next.md")
        git(self.root, "commit", "-qm", "descendant")
        descendant = git(self.root, "rev-parse", "HEAD")
        self.attempt("A", 1, "failed")
        self.attempt("A", 2, "succeeded", claim={"base_commit": descendant})
        self.refuses("retry changes the base commit: A")

    def test_a_retry_may_not_lose_or_lower_its_gate(self) -> None:
        for before, after in ((1, None), (2, None), (10, 2), (3, 2)):
            with self.subTest(before=before, after=after):
                self.gated("A", before, after)
                self.refuses("retry binds an earlier WorkOrder or gate: A")
                self.clear("A")


class SnapshotGateTests(ChainCase):
    """The snapshot resolves every claim's gate, not only the tip's."""

    def setUp(self) -> None:
        super().setUp()
        entries = [
            {
                "task_id": task_id,
                "status": "not_started",
                "in_head": True,
                "evidence_refs": [],
                "findings": "fixture",
            }
            for task_id in ("A", "B")
        ]
        for number in (1, 2):
            write_json(
                self.run_dir / f"aggregations/{number}.json",
                {
                    "run_id": self.run_id,
                    "sequence": number,
                    "workorder_ref": self.revision.ref,
                    "workorder_digest": self.revision.digest,
                    "trigger": {"text": "fixture"},
                    "tasks": entries,
                    "contradictions": [],
                    "unresolved_questions": [],
                },
            )
        report = self.stored("aggregations/2.json")
        write_json(
            self.run_dir / "gates/2.json",
            {
                "report_ref": report.ref,
                "report_digest": report.digest,
                "tasks": [
                    {
                        "task_id": task_id,
                        "eligibility": "pending",
                        "reason": "fixture",
                    }
                    for task_id in ("A", "B")
                ],
                "issues": [],
            },
        )
        self.gate = self.stored("gates/2.json")
        self.gate_digest = self.gate.digest

    def validated(self) -> SimpleNamespace:
        validate_attempts(
            self.paths, load_tasks(self.paths), load_numbered(self.paths, "workorders")
        )
        return SimpleNamespace(
            tasks=load_tasks(self.paths),
            revisions=load_numbered(self.paths, "workorders"),
            applicability=load_numbered(self.paths, "applicability"),
            decisions=decision_records(self.paths),
            reviews=[],
        )

    def check(self, history: SimpleNamespace, *gates: Any) -> None:
        _check_claim_gates(
            history, load_numbered(self.paths, "aggregations"), list(gates)
        )

    def test_a_valid_pair_of_bindings_passes(self) -> None:
        self.gated("A", 2, 2)
        self.check(self.validated(), self.gate)

    def test_a_claim_without_a_gate_is_still_checked_for_supersession(self) -> None:
        self.attempt("A", 1, "succeeded")
        history = self.validated()
        self.check(history)
        with mock.patch.object(
            _multi_task_snapshot.Precedence, "superseded", return_value={"d1"}
        ):
            with self.assertRaisesRegex(ContractError, "^invalid claim record: A$"):
                self.check(history)

    def test_a_corrupt_historical_binding_fails_even_with_a_valid_tip(self) -> None:
        for label, claim in (
            ("missing gate", {"gate_ref": self.gate_ref(1), "gate_digest": SHA}),
            ("wrong digest", {"gate_ref": self.gate_ref(2), "gate_digest": SHA}),
        ):
            with self.subTest(label):
                self.attempt("A", 1, "failed", claim=claim)
                self.attempt("A", 2, "succeeded", claim=self.binding(2))
                history = self.validated()
                with self.assertRaisesRegex(ContractError, "^invalid claim record: A$"):
                    self.check(history, self.gate)
                self.clear("A")

    def test_a_historical_gate_must_judge_its_own_slot_report(self) -> None:
        # Gate slot 1 names the report of slot 2, so it does not judge its own slot.
        write_json(
            self.run_dir / "gates/1.json",
            {
                "report_ref": self.gate.record["report_ref"],
                "report_digest": self.gate.record["report_digest"],
            },
        )
        defective = self.stored("gates/1.json")
        self.attempt(
            "A",
            1,
            "failed",
            claim={"gate_ref": defective.ref, "gate_digest": defective.digest},
        )
        self.attempt("A", 2, "succeeded", claim=self.binding(2))
        history = self.validated()
        with self.assertRaisesRegex(ContractError, "^invalid claim record: A$"):
            self.check(history, defective, self.gate)


class UniquenessTests(ChainCase):
    def test_an_attempt_identity_is_unique_across_the_whole_run(self) -> None:
        shared = new_attempt_id()
        self.attempt("A", 1, "failed", claim={"attempt_id": shared})
        self.attempt("B", 1, "failed", claim={"attempt_id": shared})
        self.refuses("attempt identity is not unique in the Run: B")

    def test_an_identity_may_not_repeat_inside_one_chain(self) -> None:
        shared = new_attempt_id()
        self.attempt("A", 1, "failed", claim={"attempt_id": shared})
        self.attempt("A", 2, "succeeded", claim={"attempt_id": shared})
        self.refuses("attempt identity is not unique in the Run: A")

    def test_a_real_claim_carries_a_time_ordered_identity(self) -> None:
        first = self.claim("A").record["attempt_id"]
        self.assertEqual(uuid.UUID(first).version, 7)
        self.assertNotIn("retry_of", self.stored("tasks/A/claims/1.json").record)


class MultiAttemptHistoryTests(ChainCase):
    """Every reader and producer accepts a valid chain longer than one; only a
    claim on the already-claimed task is refused."""

    def setUp(self) -> None:
        super().setUp()
        self.chain("A", "failed", "succeeded")

    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.run_dir)): path.read_bytes()
            for path in self.run_dir.rglob("*")
            if path.is_file()
        }

    def test_the_chain_itself_is_structurally_valid(self) -> None:
        self.validate()

    def test_a_claim_on_another_task_is_published(self) -> None:
        claim = self.claim("B")
        self.assertEqual(claim.record["task_id"], "B")
        on_disk = self.stored("tasks/B/claims/1.json")
        self.assertEqual((on_disk.ref, on_disk.digest), (claim.ref, claim.digest))
        self.assertFalse((self.run_dir / "tasks/B/claims/2.json").exists())
        self.validate_run()

    def test_a_second_claim_on_the_claimed_task_is_still_refused(self) -> None:
        before = self.files()
        with self.assertRaisesRegex(ContractError, "^task already claimed$"):
            self.claim("A")
        self.assertEqual(self.files(), before)

    def test_a_revision_is_published(self) -> None:
        decision, applicability = self.approve("d2")
        revision = self.new_revision(2, decision, applicability, [task("A"), task("B")])
        self.assertEqual(revision.record["revision_seq"], 2)
        on_disk = self.stored("workorders/2.json")
        self.assertEqual((on_disk.ref, on_disk.digest), (revision.ref, revision.digest))
        self.assertEqual(self.validate_run()["workorder"]["revision_seq"], 2)

    def validate_run(self) -> dict[str, Any]:
        return task_contract.validate_run(
            self.root, self.run_ref, source_root=self.root
        )

    def test_public_validation_accepts_the_chain(self) -> None:
        self.assertEqual(self.validate_run()["run"]["run_id"], self.run_id)

    def test_a_structural_defect_is_refused_without_writes(self) -> None:
        decision, applicability = self.approve("d2")
        self.attempt("A", 2, "succeeded", claim={"base_commit": "abc"})
        before = self.files()
        calls = {
            "status": self.status,
            "claim": lambda: self.claim("B"),
            "revision": lambda: self.new_revision(
                2, decision, applicability, [task("A"), task("B")]
            ),
            "validate_run": self.validate_run,
        }
        for name, call in calls.items():
            with (
                self.subTest(name),
                self.assertRaisesRegex(ContractError, "^invalid claim record: A$"),
            ):
                call()
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
