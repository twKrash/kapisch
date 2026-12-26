"""Pure validators behind historical replay: supersession lineage and attempt shapes."""

from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from typing import Any

from kapisch_core._multi_task_attempts import (
    _valid_outputs,
    _valid_result,
    _valid_workspace_id,
)
from kapisch_core._multi_task_precedence import Precedence
from kapisch_core._multi_task_store import Attempt, TaskRecords
from kapisch_core._multi_task_supersession import _lineage
from kapisch_core.task_contract import ContractError

SHA = "a" * 64


def decision(decision_id: str, *supersedes: SimpleNamespace) -> SimpleNamespace:
    record: dict[str, Any] = {
        "decision_id": decision_id,
        "decision_type": "approval",
    }
    if supersedes:
        record["supersedes"] = [
            {"decision_id": target.decision["decision_id"]} for target in supersedes
        ]
    return SimpleNamespace(
        decision=record,
        ref=f"decisions/{decision_id}.json",
        digest=decision_id.ljust(64, "0"),
    )


def revision(slot: int, decision_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        ref=f"workorders/{slot}.json",
        digest=SHA,
        record={
            "decision_id": decision_id,
            "decision_ref": f"decisions/{decision_id}.json",
            "tasks": [{"task_id": "a", "depends_on": []}],
        },
    )


def gate(slot: int, *records: SimpleNamespace, **completion: Any) -> SimpleNamespace:
    named = [
        {"decision_id": r.decision["decision_id"], "decision_digest": r.digest}
        for r in sorted(records, key=lambda r: r.decision["decision_id"])
    ]
    body = {"complete": True, "reason": "fixture", "decision_set": named}
    return SimpleNamespace(
        ref=f"gates/{slot}.json",
        digest=SHA,
        record={"completion": {**body, **completion}},
    )


class LineageTests(unittest.TestCase):
    def test_collects_the_transitive_lineage(self) -> None:
        edges = {"d3": ["d2"], "d2": ["d1"], "d1": []}
        self.assertEqual(_lineage(["d3"], edges), {"d2", "d1"})
        self.assertEqual(_lineage(["d1"], edges), set())
        self.assertEqual(_lineage(["ghost"], edges), set())
        self.assertEqual(_lineage(["d2", "d3"], edges), {"d2", "d1"})

    def test_a_chain_longer_than_the_recursion_limit_is_followed(self) -> None:
        length = sys.getrecursionlimit() + 100
        edges = {f"d{n}": [f"d{n - 1}"] for n in range(1, length)}
        edges["d0"] = []
        self.assertEqual(len(_lineage([f"d{length - 1}"], edges)), length - 1)


class EstablishedSupersessionTests(unittest.TestCase):
    """A decision established before a claim can supersede the claim's decision."""

    def setUp(self) -> None:
        self.d1 = decision("d1")
        self.d2 = decision("d2", self.d1)
        self.d3 = decision("d3", self.d2)

    def check(
        self,
        revisions: list[SimpleNamespace],
        claim: SimpleNamespace,
        bound: SimpleNamespace | None,
        gates: list[SimpleNamespace],
        records: tuple[SimpleNamespace, ...] = (),
        released: tuple[str, ...] = (),
    ) -> bool:
        attempted = SimpleNamespace(
            ref="claims/1.json",
            digest=SHA,
            record={
                "task_id": "a",
                "workorder_ref": claim.ref,
                "workorder_digest": claim.digest,
                "gate_ref": None if bound is None else bound.ref,
                "effect_releases": [{"ref": f"decisions/{d}.json"} for d in released],
            },
        )
        history = SimpleNamespace(
            decisions={r.ref: r for r in records or (self.d1, self.d2, self.d3)},
            revisions=revisions,
            applicability=[],
            reviews=[],
            tasks={"a": TaskRecords((Attempt(attempted, None, ()),))},
        )
        superseded = Precedence(history, [], gates).superseded(attempted.ref)
        return claim.record["decision_id"] in superseded

    def test_a_completion_through_the_claims_gate_establishes_a_superseder(
        self,
    ) -> None:
        rev = revision(1, "d1")
        done = gate(1, self.d2, self.d1)
        self.assertTrue(self.check([rev], rev, done, [done]))

    def test_a_superseder_bound_by_an_earlier_revision_needs_no_gate(self) -> None:
        early, claimed = revision(1, "d2"), revision(2, "d1")
        revisions = [early, claimed]
        self.assertTrue(self.check(revisions, claimed, None, []))
        self.assertTrue(self.check(revisions, claimed, gate(1), [gate(1)]))

    def test_a_later_revision_does_not_establish_for_an_earlier_claim(self) -> None:
        claimed, later = revision(1, "d1"), revision(2, "d2")
        self.assertFalse(self.check([claimed, later], claimed, None, []))

    def test_without_a_gate_no_completion_establishes(self) -> None:
        rev = revision(1, "d1")
        done = gate(1, self.d2, self.d1)
        self.assertFalse(self.check([rev], rev, None, [done]))

    def test_a_later_gate_does_not_establish_for_an_earlier_one(self) -> None:
        rev = revision(1, "d1")
        early, late = gate(1, self.d1), gate(2, self.d2, self.d1)
        self.assertFalse(self.check([rev], rev, early, [early, late]))
        self.assertTrue(self.check([rev], rev, late, [early, late]))

    def test_only_a_decision_that_supersedes_the_claims_own_counts(self) -> None:
        rev = revision(1, "d3")
        done = gate(1, self.d3, self.d2, self.d1)
        self.assertFalse(self.check([rev], rev, done, [done]))

    def test_an_earlier_gate_with_an_unusable_completion_is_refused(self) -> None:
        rev = revision(1, "d1")
        bound = gate(2, self.d1)
        bad = {
            "decision_set is null": gate(1, decision_set=None),
            "completion is text": SimpleNamespace(
                ref="gates/1.json", digest=SHA, record={"completion": "text"}
            ),
            "unknown decision": gate(
                1, decision_set=[{"decision_id": "ghost", "decision_digest": SHA}]
            ),
            "wrong digest": gate(
                1, decision_set=[{"decision_id": "d1", "decision_digest": SHA}]
            ),
        }
        for label, earlier in bad.items():
            with self.subTest(label):
                with self.assertRaisesRegex(ContractError, "^invalid gate record$"):
                    self.check([rev], rev, bound, [earlier, bound])

    def test_a_decision_an_earlier_claim_released_with_is_established(self) -> None:
        rev = revision(1, "d1")
        self.assertFalse(self.check([rev], rev, None, []))
        self.assertTrue(self.check([rev], rev, None, [], released=("d2",)))
        self.assertTrue(self.check([rev], rev, None, [], released=("d3",)))

    def test_a_gate_without_a_completion_establishes_nothing(self) -> None:
        rev = revision(1, "d1")
        plain = SimpleNamespace(ref="gates/1.json", digest=SHA, record={})
        self.assertFalse(self.check([rev], rev, plain, [plain]))


class AttemptShapeTests(unittest.TestCase):
    def test_outputs_must_be_a_sorted_list_of_distinct_clean_paths(self) -> None:
        file_a = {"path": "a.txt", "kind": "file"}
        file_b = {"path": "b.txt", "kind": "file"}
        self.assertTrue(_valid_outputs([]))
        self.assertTrue(_valid_outputs([file_a, {"path": "b.txt", "kind": "deletion"}]))
        self.assertTrue(_valid_outputs([{**file_a, "sha256": SHA}, file_b]))
        invalid = {
            "not a list": {"a.txt": "file"},
            "item is not an object": ["a.txt"],
            "path is not text": [{"path": 5, "kind": "file"}],
            "duplicate path": [file_a, file_a],
            "unsorted": [file_b, file_a],
            "unencodable path": [{"path": "a\ud800", "kind": "file"}],
            "nul in path": [{"path": "a\x00b", "kind": "file"}],
            "empty segment": [{"path": "a//b", "kind": "file"}],
            "dot segment": [{"path": "a/./b", "kind": "file"}],
            "parent segment": [{"path": "../b", "kind": "file"}],
            "unknown kind": [{"path": "a.txt", "kind": "link"}],
            "deletion with a digest": [{**file_a, "kind": "deletion", "sha256": SHA}],
            "file with an unknown key": [{**file_a, "mode": "x"}],
            "file with a bad digest": [{**file_a, "sha256": "xyz"}],
        }
        for label, value in invalid.items():
            with self.subTest(label):
                self.assertFalse(_valid_outputs(value))

    def test_workspace_identity_must_be_an_exact_valid_string(self) -> None:
        class Text(str):
            pass

        self.assertTrue(_valid_workspace_id("ws-1"))
        for value in ("", " ws", "a/b", Text("ws-1"), 5, None):
            with self.subTest(value=value):
                self.assertFalse(_valid_workspace_id(value))

    def test_a_result_that_is_not_an_object_is_invalid(self) -> None:
        claim = SimpleNamespace(record={}, ref="claims/1.json", digest=SHA)
        result = SimpleNamespace(record=["not", "an", "object"])
        self.assertFalse(_valid_result(claim, result, "A", 1, {}))


if __name__ == "__main__":
    unittest.main()
