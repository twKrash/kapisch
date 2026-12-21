"""Attempt-addressed result recording over hand-built chains.

The chains are written by hand so a test controls every field (retry_task has its
own suite). Attempt 1 is failed and attempt 2 (or 3) is the open tip unless a test says so.
"""

from __future__ import annotations

import re
import unittest
from typing import Any
from unittest import mock

import test_multi_task_attempts as chains
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import DistinctKey, task, write_json, write_task

REPORT = {"status": "failed", "worker_invoked": True, "reason": "fixture"}


class AlwaysEqual(str):
    """A string that claims to equal everything."""

    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


class BogusStatus(str):
    """Compares and hashes like ``failed`` while serializing as another value."""

    def __eq__(self, other: object) -> bool:
        return other == "failed" or str.__eq__(self, other)

    def __hash__(self) -> int:
        return hash("failed")


class LyingBlank(str):
    """A blank string whose ``strip()`` claims a value."""

    def strip(self, *args: object) -> str:
        return "fixture"


class ResultAttemptCase(chains.ChainCase):
    def setUp(self) -> None:
        super().setUp()
        self.build_chain()

    def build_chain(self) -> None:
        """Attempt 1 failed, attempt 2 open."""
        self.chain("A", "failed", None)

    def claim_of(self, slot: int, task_id: str = "A") -> Any:
        return self.stored(f"tasks/{task_id}/claims/{slot}.json")

    def record(
        self,
        slot: int,
        report: dict[str, Any] | None = None,
        workspace_id: str = "ws-1",
        **binding: Any,
    ) -> Any:
        claim = self.claim_of(slot)
        return self.api(
            "record_attempt_result",
            "A",
            REPORT if report is None else report,
            workspace_id=workspace_id,
            **{"claim_ref": claim.ref, "claim_digest": claim.digest, **binding},
        )

    def tree(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.run_dir)): path.read_bytes()
            for path in self.run_dir.rglob("*")
            if path.is_file()
        }

    def refuses_record(self, message: str, *args: Any, **kwargs: Any) -> None:
        before = self.tree()
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.record(*args, **kwargs)
        self.assertEqual(self.tree(), before)

    def add_output(self, slot: int, name: str = "out.txt") -> str:
        claim = self.claim_of(slot).record
        directory = self.root / claim["output_ref"]
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_text(f"attempt {slot}\n")
        return claim["output_ref"] + name


class LatestAttemptTests(ResultAttemptCase):
    def test_the_open_tip_is_ended_in_its_own_slot(self) -> None:
        first = self.stored("tasks/A/results/1.json")
        own = self.add_output(2)
        result = self.record(2)
        written = self.stored("tasks/A/results/2.json")
        self.assertEqual((result.ref, result.digest), (written.ref, written.digest))
        claim = self.claim_of(2)
        self.assertEqual(
            {
                key: written.record[key]
                for key in ("attempt_seq", "attempt_id", "claim_ref", "claim_digest")
            },
            {
                "attempt_seq": 2,
                "attempt_id": claim.record["attempt_id"],
                "claim_ref": claim.ref,
                "claim_digest": claim.digest,
            },
        )
        self.assertEqual([e["ref"] for e in written.record["evidence"]], [own])
        self.assertEqual(self.stored("tasks/A/results/1.json").digest, first.digest)
        self.validate()

    def test_the_third_attempt_is_ended_in_slot_three(self) -> None:
        self.chain("A", "failed", "interrupted", None)
        result = self.record(3)
        written = self.stored("tasks/A/results/3.json")
        self.assertEqual((result.ref, result.digest), (written.ref, written.digest))
        self.assertEqual(written.record["attempt_seq"], 3)
        self.validate()

    def test_a_report_subclass_cannot_publish_unvalidated_bytes(self) -> None:
        self.refuses_record(
            "invalid attempt report", 2, {**REPORT, "status": BogusStatus("bogus")}
        )
        self.refuses_record(
            "invalid attempt report", 2, {**REPORT, "reason": LyingBlank(" ")}
        )
        self.refuses_record(
            "duplicate JSON object key: status",
            2,
            {**REPORT, DistinctKey("status", 2): "failed"},
        )
        self.assertFalse((self.run_dir / "tasks/A/results/2.json").exists())
        self.validate()

    def test_the_published_result_keeps_the_report_and_binding_that_were_validated(
        self,
    ) -> None:
        report = dict(REPORT)
        claim = self.claim_of(2)
        first = self.claim_of(1)

        def change_report(*_args: Any) -> tuple[list[Any], list[Any]]:
            # The caller's mapping changes mid-call, aiming at attempt 1.
            report.update(
                status="succeeded",
                attempt_seq=1,
                claim_ref=first.ref,
                claim_digest=first.digest,
            )
            return [], []

        with mock.patch(
            "kapisch_core._multi_task_execution.collect_evidence",
            side_effect=change_report,
        ):
            self.record(2, report)
        written = self.stored("tasks/A/results/2.json").record
        self.assertEqual(
            (
                written["status"],
                written["attempt_seq"],
                written["claim_ref"],
                written["claim_digest"],
            ),
            ("failed", 2, claim.ref, claim.digest),
        )
        self.validate()

    def test_identical_replay_is_a_no_op_and_changed_evidence_conflicts(self) -> None:
        first = self.record(2)
        before = self.tree()
        again = self.record(2)
        self.assertEqual((again.ref, again.digest), (first.ref, first.digest))
        self.assertEqual(self.tree(), before)
        self.add_output(2)
        self.refuses_record("record already exists with different bytes", 2)

    def test_a_result_for_the_open_tip_needs_the_claimed_workspace(self) -> None:
        self.refuses_record(
            "workspace_id does not match the claim", 2, workspace_id="ws-9"
        )


class EarlierAttemptTests(ResultAttemptCase):
    def test_an_equal_report_returns_the_stored_result_untouched(self) -> None:
        stored = self.stored("tasks/A/results/1.json")
        # Later output under attempt 1 must not be recollected into its result.
        self.add_output(1)
        before = self.tree()
        result = self.record(1)
        self.assertEqual((result.ref, result.digest), (stored.ref, stored.digest))
        self.assertEqual(result.record, stored.record)
        self.assertEqual(self.tree(), before)

    def test_a_report_that_differs_in_any_field_is_refused(self) -> None:
        for field, value in (
            ("status", "interrupted"),
            ("worker_invoked", False),
            ("reason", "other"),
        ):
            with self.subTest(field=field):
                self.refuses_record(
                    "report conflicts with the recorded result",
                    1,
                    {**REPORT, field: value},
                )

    def test_a_subclass_cannot_acknowledge_a_conflicting_historical_report(
        self,
    ) -> None:
        self.refuses_record(
            "report conflicts with the recorded result",
            1,
            {**REPORT, "status": BogusStatus("succeeded")},
        )

    def test_an_interior_attempt_of_a_longer_chain_is_acknowledged(self) -> None:
        self.chain("A", "failed", "interrupted", None)
        report = {**REPORT, "status": "interrupted"}
        stored = self.stored("tasks/A/results/2.json")
        self.assertEqual(self.record(2, report).digest, stored.digest)

    def test_the_named_claim_decides_the_workspace(self) -> None:
        self.attempt("A", 2, None, claim={"workspace_id": "ws-2"})
        self.refuses_record(
            "workspace_id does not match the claim", 1, workspace_id="ws-2"
        )
        self.refuses_record(
            "invalid workspace identity", 1, workspace_id=AlwaysEqual("ws-1")
        )
        self.assertEqual(self.record(1).record["attempt_seq"], 1)

    def test_a_malformed_history_is_refused_before_acknowledging(self) -> None:
        self.attempt("A", 2, None, claim={"base_commit": "abc"})
        self.refuses_record("invalid claim record: A", 1)


class BindingTests(ResultAttemptCase):
    def test_each_wrong_binding_is_refused_without_a_write(self) -> None:
        first, second = self.claim_of(1), self.claim_of(2)
        self.chain("B", "failed")
        other = self.claim_of(1, "B")
        wrong = {
            "unknown ref": {"claim_ref": f"{first.ref}.x"},
            "wrong digest": {"claim_digest": "f" * 64},
            "another task's claim": {
                "claim_ref": other.ref,
                "claim_digest": other.digest,
            },
            "ref of one claim, digest of the other": {"claim_digest": second.digest},
            "no ref": {"claim_ref": None},
            "no digest": {"claim_digest": None},
            "non-text ref": {"claim_ref": ["x"]},
            "non-text digest": {"claim_digest": {}},
            "ref that matches anything": {"claim_ref": mock.ANY},
            "digest that matches anything": {"claim_digest": mock.ANY},
            "ref subclass that equals anything": {"claim_ref": AlwaysEqual("x")},
            "digest subclass that equals anything": {"claim_digest": AlwaysEqual("x")},
        }
        for label, binding in wrong.items():
            with self.subTest(label):
                self.refuses_record(
                    "claim binding does not name an attempt of the task", 1, **binding
                )

    def test_a_task_without_a_claim_is_refused_first(self) -> None:
        with self.assertRaisesRegex(ContractError, "^task has no claim$"):
            self.api(
                "record_attempt_result",
                "B",
                REPORT,
                workspace_id="ws-1",
                claim_ref="x",
                claim_digest="y",
            )

    def test_the_report_is_validated_before_the_binding(self) -> None:
        self.refuses_record(
            "invalid attempt report", 1, {"status": "failed"}, claim_ref="nope"
        )


class NoCollectionTests(ResultAttemptCase):
    """Evidence and outputs are collected only for the latest, correctly bound attempt."""

    def setUp(self) -> None:
        super().setUp()
        self.collectors = [
            mock.patch(f"kapisch_core._multi_task_execution.{name}")
            for name in ("collect_evidence", "workspace_outputs")
        ]
        self.mocks = [patcher.start() for patcher in self.collectors]
        for patcher in self.collectors:
            self.addCleanup(patcher.stop)

    def assert_nothing_collected(self) -> None:
        for collector in self.mocks:
            collector.assert_not_called()

    def test_a_wrong_binding_or_workspace_collects_nothing(self) -> None:
        self.refuses_record(
            "claim binding does not name an attempt of the task",
            2,
            claim_digest="f" * 64,
        )
        self.refuses_record(
            "workspace_id does not match the claim", 2, workspace_id="x"
        )
        self.refuses_record(
            "invalid workspace identity", 2, workspace_id=AlwaysEqual("ws-2")
        )
        self.assert_nothing_collected()

    def test_acknowledging_an_earlier_attempt_collects_nothing(self) -> None:
        self.record(1)
        self.refuses_record(
            "report conflicts with the recorded result", 1, {**REPORT, "reason": "x"}
        )
        self.assert_nothing_collected()


class WriteModeNoCollectionTests(NoCollectionTests):
    """The same guarantees for write claims, whose output collection is separate."""

    def workorder_tasks(self) -> list[dict[str, Any]]:
        return [write_task("A", ["src/"]), task("B")]

    def build_chain(self) -> None:
        write = {"mode": "write"}
        self.attempt("A", 1, "failed", claim=write)
        self.attempt("A", 2, None, claim=write)


class ClosedRunTests(ResultAttemptCase):
    def test_nothing_is_accepted_after_an_outcome_not_even_an_acknowledgement(
        self,
    ) -> None:
        write_json(self.run_dir / "outcome.json", {})
        for slot in (1, 2):
            with self.subTest(slot=slot):
                self.refuses_record("Run is closed by an Outcome", slot)


if __name__ == "__main__":
    unittest.main()
