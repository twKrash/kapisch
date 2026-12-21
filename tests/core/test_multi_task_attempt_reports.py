"""Report, gate, status and Outcome over a task with several persisted attempts.

The chain is written by hand (``ChainCase.attempt``) so each case controls exactly
what the consumers under test see; they are the public API.
"""

from __future__ import annotations

import json
import re
import unittest
from typing import Any

from kapisch_core import multi_task
from kapisch_core.task_contract import ContractError, validate_outcome
from multi_task_fixtures import DistinctKey, gate_task, task, write_json
from test_multi_task_attempts import ChainCase
from test_multi_task_result_attempts import AlwaysEqual

EARLIER = "aggregation earlier attempts do not match persisted attempts"
EVIDENCE = "aggregation evidence does not match the persisted result"
AHEAD = "aggregation status is ahead of persisted state"
INEXACT = "terminal aggregation status must equal the persisted result"
INVALID_ENTRY = "invalid aggregation task entry"
REFERENCE = "aggregation reference or digest does not match persisted bytes"
INVALID_REPORT = "invalid aggregation report record"
NOT_CURRENT = "latest report is not current"
NO_RESULT = "claim has no result: A"


class RetryReportCase(ChainCase):
    """Task A failed once, then succeeded."""

    statuses = ("failed", "succeeded")

    def workorder_tasks(self) -> list[dict[str, Any]]:
        return [task("A")]

    def setUp(self) -> None:
        super().setUp()
        for slot, status in enumerate(self.statuses, start=1):
            self.attempt("A", slot, status)
            if slot == 1:
                claim = self.stored("tasks/A/claims/1.json")
                self.evidence_item = {
                    "ref": claim.record["output_ref"] + "x.txt",
                    "sha256": "b" * 64,
                }
                path = self.run_dir / "tasks/A/results/1.json"
                record = json.loads(path.read_text())
                record["evidence"] = [self.evidence_item]
                write_json(path, record)

    def refuses(self, message: str, call: Any, *args: Any) -> None:  # type: ignore[override]
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            call(*args)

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

    def entry(
        self, slot: int, *earlier: dict[str, Any], **changes: Any
    ) -> dict[str, Any]:
        entry = {
            "task_id": "A",
            "in_head": True,
            "findings": "fixture",
            **self.item(slot),
        }
        if earlier:
            entry["earlier_attempts"] = list(earlier)
        return entry | changes

    def open_entry(self) -> dict[str, Any]:
        """The newest attempt reported as still open (claim only)."""
        tip = len(self.statuses)
        claim = self.stored(f"tasks/A/claims/{tip}.json")
        return {
            "task_id": "A",
            "in_head": True,
            "findings": "fixture",
            "evidence_refs": [],
            "status": "missing",
            "claim_ref": claim.ref,
            "claim_digest": claim.digest,
            "earlier_attempts": [self.item(slot) for slot in range(1, tip)],
        }

    def tip_entry(self, **changes: Any) -> dict[str, Any]:
        tip = len(self.statuses)
        return self.entry(tip, *map(self.item, range(1, tip)), **changes)

    def report(self, entry: dict[str, Any], number: int = 1) -> Any:
        return self.publish_report(number, [entry])


class StatusAndReportTests(RetryReportCase):
    def test_status_reads_a_multi_attempt_run_without_writing(self) -> None:
        before = sorted(self.run_dir.rglob("*"))
        self.assertIn("A", self.status()["tasks"])
        self.assertEqual(sorted(self.run_dir.rglob("*")), before)

    def test_the_tip_with_its_earlier_attempts_is_accepted_and_current(self) -> None:
        entry = self.tip_entry()
        stored = self.report(entry)
        status = self.status()
        self.assertFalse(status["awaiting_aggregation"])
        self.assertTrue(status["awaiting_gate"])
        self.assertEqual(
            self.stored(f"aggregations/{stored.ref.rsplit('/', 1)[-1]}").record[
                "tasks"
            ],
            [entry],
        )

    def test_a_report_may_lag_to_an_earlier_attempt(self) -> None:
        self.report(self.entry(1))
        status = self.status()
        self.assertTrue(status["awaiting_aggregation"])
        self.assertTrue(status["awaiting_gate"])

    def test_a_report_may_lag_to_an_open_attempt(self) -> None:
        stored = self.report(self.open_entry())
        status = self.status()
        self.assertTrue(status["awaiting_aggregation"])
        self.assertTrue(status["awaiting_gate"])
        self.assertEqual(stored.record["tasks"][0]["status"], "missing")

    def test_the_tip_without_its_earlier_attempts_is_not_exact(self) -> None:
        self.refuses(INEXACT, self.report, self.entry(2))

    def test_a_report_cannot_run_ahead_of_the_persisted_attempts(self) -> None:
        entry = self.entry(2, self.item(1), self.item(2))
        self.refuses(AHEAD, self.report, entry)

    def test_an_earlier_attempt_must_be_the_persisted_one(self) -> None:
        for field in ("claim_digest", "result_digest", "status"):
            with self.subTest(field=field):
                bad = self.item(1, **{field: "wrong"})
                self.refuses(
                    EARLIER, self.report, self.tip_entry(earlier_attempts=[bad])
                )

    def test_the_earlier_list_is_exact_in_shape(self) -> None:
        extra = {**self.item(1), "findings": "x"}
        shapes = ([], [extra], "none", [None], [{**self.item(1), "evidence_refs": "x"}])
        for shape in shapes:
            with self.subTest(shape=shape):
                entry = self.tip_entry(earlier_attempts=shape)
                self.refuses(INVALID_ENTRY, self.report, entry)

    def test_an_unstarted_entry_has_no_earlier_attempts(self) -> None:
        entry = {"task_id": "A", "in_head": True, "findings": "x", "evidence_refs": []}
        entry |= {"status": "not_started", "earlier_attempts": [self.item(1)]}
        self.refuses(INVALID_ENTRY, self.report, entry)

    def test_an_earlier_attempt_cites_only_its_own_evidence(self) -> None:
        self.report(
            self.tip_entry(
                earlier_attempts=[self.item(1, evidence_refs=[self.evidence_item])]
            )
        )
        other = {
            "ref": self.evidence_item["ref"].rsplit("/", 1)[0] + "/y.txt",
            "sha256": "c" * 64,
        }
        bad = self.item(1, evidence_refs=[other])
        self.refuses(EVIDENCE, self.report, self.tip_entry(earlier_attempts=[bad]), 2)

    def test_the_tip_cannot_cite_an_earlier_attempts_evidence(self) -> None:
        self.refuses(
            EVIDENCE, self.report, self.tip_entry(evidence_refs=[self.evidence_item])
        )

    def test_duplicate_serialized_keys_in_earlier_evidence_are_refused(self):
        evidence = {
            "ref": self.evidence_item["ref"],
            DistinctKey("sha256", 1): "0" * 64,
            DistinctKey("sha256", 2): self.evidence_item["sha256"],
        }
        bad = self.item(1, evidence_refs=[evidence])
        with self.assertRaises(ContractError):
            self.report(self.tip_entry(earlier_attempts=[bad]))
        self.assertFalse((self.run_dir / "aggregations").exists())
        self.report(self.tip_entry())
        self.assertTrue(self.status()["awaiting_gate"])

    def test_gate_publication_rejects_report_with_omitted_history(self):
        self.report(self.tip_entry())
        path = self.run_dir / "aggregations/1.json"
        record = json.loads(path.read_text())
        record["tasks"][0].pop("earlier_attempts")
        write_json(path, record)
        with self.assertRaises(ContractError):
            self.publish_gate(1, [gate_task("A", "ineligible")])
        self.assertFalse((self.run_dir / "gates").exists())

    def test_a_null_binding_is_not_absence(self) -> None:
        lag = {
            **self.item(1),
            "status": "missing",
            "evidence_refs": [self.evidence_item],
        }
        lag = {k: v for k, v in lag.items() if not k.startswith("result_")}
        lag |= {"task_id": "A", "in_head": True, "findings": "x"}
        self.refuses(EVIDENCE, self.report, lag)
        for nulled in (
            ("result_ref",),
            ("result_digest",),
            ("result_ref", "result_digest"),
        ):
            with self.subTest(nulled=nulled):
                self.refuses(REFERENCE, self.report, lag | dict.fromkeys(nulled))
        self.refuses(REFERENCE, self.report, self.open_entry() | {"result_ref": None})

    def test_caller_defined_equality_cannot_forge_an_earlier_binding(self) -> None:
        forged = (
            self.item(1, claim_ref=AlwaysEqual("x")),
            self.item(
                1,
                evidence_refs=[
                    {
                        "ref": self.evidence_item["ref"],
                        "sha256": AlwaysEqual("0"),
                    }
                ],
            ),
        )
        for item in forged:
            with self.subTest(item=item):
                with self.assertRaises(ContractError):
                    self.report(self.tip_entry(earlier_attempts=[item]))
                self.assertFalse((self.run_dir / "aggregations").exists())

    def corrupt_report(self, mutate: Any) -> None:
        self.report(self.tip_entry())
        path = self.run_dir / "aggregations/1.json"
        record = json.loads(path.read_text())
        mutate(record["tasks"][0])
        path.write_text(json.dumps(record))

    def test_a_malformed_persisted_earlier_list_is_refused_by_status(self) -> None:
        wrong = {"ref": "tasks/A/outputs/y.txt", "sha256": "c" * 64}
        mutations = {
            "non-object item": lambda e: e.update(earlier_attempts=[7]),
            "empty list": lambda e: e.update(earlier_attempts=[]),
            "missing citations": lambda e: e["earlier_attempts"][0].pop(
                "evidence_refs"
            ),
            "citations not a list": lambda e: e["earlier_attempts"][0].update(
                evidence_refs="x"
            ),
            "extra field": lambda e: e["earlier_attempts"][0].update(findings="x"),
            "foreign citation": lambda e: e["earlier_attempts"][0].update(
                evidence_refs=[wrong]
            ),
            "wrong digest": lambda e: e["earlier_attempts"][0].update(
                result_digest="0" * 64
            ),
            "an attempt too many": lambda e: e["earlier_attempts"].append(
                e["earlier_attempts"][0]
            ),
        }
        for label, mutate in mutations.items():
            with self.subTest(label):
                self.setUp()
                self.corrupt_report(mutate)
                self.refuses(INVALID_REPORT, self.status)

    def test_a_report_naming_the_tip_must_account_every_attempt(self) -> None:
        self.corrupt_report(lambda e: e.pop("earlier_attempts"))
        self.refuses(INVALID_REPORT, self.status)

    def test_a_gate_cannot_judge_a_report_with_corrupt_earlier_attempts(self) -> None:
        self.report(self.tip_entry())
        self.report(self.tip_entry(), 2)
        path = self.run_dir / "aggregations/1.json"
        record = json.loads(path.read_text())
        record["tasks"][0]["earlier_attempts"][0]["evidence_refs"] = "x"
        path.write_text(json.dumps(record))
        with self.assertRaises(ContractError):
            self.publish_gate(1, [gate_task("A", "ineligible")])

    def test_an_entry_without_a_task_id_is_a_contract_error_at_gate_publication(
        self,
    ) -> None:
        self.report(self.tip_entry())
        self.report(self.tip_entry(), 2)  # the latest report stays valid
        path = self.run_dir / "aggregations/1.json"
        record = json.loads(path.read_text())
        del record["tasks"][0]["task_id"]
        path.write_text(json.dumps(record))
        with self.assertRaises(ContractError):
            self.publish_gate(1, [gate_task("A", "ineligible")])


class GateAndOutcomeTests(RetryReportCase):
    def gate(self, accepted: int | None = None, **fields: Any) -> Any:
        accepted = accepted or len(self.statuses)
        result = self.stored(f"tasks/A/results/{accepted}.json")
        entry = gate_task("A", "eligible", result)
        return self.publish_gate(1, [entry], completion=self.completion(), **fields)

    def completion(self) -> dict[str, Any]:
        return {
            "complete": True,
            "reason": "fixture",
            "decision_set": self.decision_set(),
        }

    def publish_outcome(self) -> Any:
        return multi_task.publish_multi_task_outcome(
            self.root, self.run_ref, source_root=self.root
        )

    def assert_no_outcome(self, message: str) -> None:
        self.refuses(message, self.publish_outcome)
        self.assertFalse((self.run_dir / "outcome.json").exists())

    def test_the_tip_closes_the_run_and_validates_cold(self) -> None:
        self.report(self.tip_entry())
        self.gate()
        outcome = self.publish_outcome()
        entry = outcome.record["tasks"][0]
        tip = self.stored(f"tasks/A/results/{len(self.statuses)}.json")
        self.assertEqual(
            (entry["result_ref"], entry["result_digest"]), (tip.ref, tip.digest)
        )
        self.assertTrue(self.status()["closed"])
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        # In process too: a fresh process imports the unmutated package under mutation testing.
        self.assertEqual(
            validate_outcome(
                self.root, self.run_ref, source_root=self.root, capabilities={}
            ),
            outcome.record,
        )

    def test_an_earlier_failed_result_is_not_acceptable(self) -> None:
        self.report(self.tip_entry())
        with self.assertRaises(ContractError):
            self.gate(accepted=1)

    def test_caller_defined_equality_cannot_forge_an_accepted_result(self) -> None:
        self.report(self.tip_entry())
        entry = gate_task(
            "A", "eligible", self.stored(f"tasks/A/results/{len(self.statuses)}.json")
        )
        entry["accepted_result_ref"] = AlwaysEqual("x")
        with self.assertRaises(ContractError):
            self.publish_gate(1, [entry], completion=self.completion())
        self.assertFalse((self.run_dir / "gates").exists())
        self.assertTrue(self.status()["awaiting_gate"])

    def test_a_lagging_report_blocks_the_outcome(self) -> None:
        self.report(self.entry(1))
        self.publish_gate(1, [gate_task("A", "pending")], completion=self.completion())
        self.assert_no_outcome(NOT_CURRENT)

    def test_an_open_tip_blocks_the_outcome(self) -> None:
        self.run_dir.joinpath(f"tasks/A/results/{len(self.statuses)}.json").unlink()
        self.report(self.open_entry())
        self.publish_gate(1, [gate_task("A", "pending")], completion=self.completion())
        self.assert_no_outcome(NO_RESULT)


class ThreeAttemptTests(GateAndOutcomeTests):
    """failed, interrupted, succeeded: every attempt is accounted, in order."""

    statuses = ("failed", "interrupted", "succeeded")

    def test_the_earlier_attempts_are_ordered(self) -> None:
        entry = self.tip_entry()
        entry["earlier_attempts"].reverse()
        self.refuses(EARLIER, self.report, entry)

    def test_every_earlier_attempt_is_required(self) -> None:
        entry = self.tip_entry()
        entry["earlier_attempts"].pop(0)
        self.refuses(EARLIER, self.report, entry)

    def test_the_closed_run_refuses_a_further_report(self) -> None:
        self.report(self.tip_entry())
        self.gate()
        self.publish_outcome()
        with self.assertRaises(ContractError):
            self.report(self.tip_entry(), 2)


if __name__ == "__main__":
    unittest.main()
