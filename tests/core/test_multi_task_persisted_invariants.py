"""PR #94 persisted-record invariants: R1-R3 and the bounded audit gaps.

Each test tampers with persisted records only, keeps all dependent digests
consistent where the case requires replay, and asserts the stable refusal.
"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from typing import Any

from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    CAPABILITIES,
    MultiTaskCase,
    gate_task,
    git,
    task,
    write_json,
    write_task,
)
from test_multi_task_carry_forward import rebind_digests

OCCUPIED = "workspace is occupied by an open claim"


class InvariantCase(MultiTaskCase):
    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.run_dir)): path.read_bytes()
            for path in self.run_dir.rglob("*")
            if path.is_file()
        }

    def refuses(self, message: str, call: Any, *args: Any, **kwargs: Any) -> None:
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            call(*args, **kwargs)
        self.assertEqual(self.files(), before)

    def retry(self, task_id: str, workspace_id: str = "ws-2") -> Any:
        workorders = self.run_dir / "workorders"
        head_path = max(workorders.glob("*.json"), key=lambda p: int(p.stem))
        head = self.stored(f"workorders/{head_path.name}")
        result = self.stored(f"tasks/{task_id}/results/1.json")
        return self.api(
            "retry_task",
            task_id,
            workspace_id=workspace_id,
            capabilities=CAPABILITIES,
            expected_workorder_ref=head.ref,
            expected_workorder_digest=head.digest,
            expected_result_ref=result.ref,
            expected_result_digest=result.digest,
        )

    def fresh_status_refuses(self, message: str) -> None:
        stderr = self.fresh_failure(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )
        self.assertIn(message, stderr)

    def fresh_outcome_refuses(self, message: str) -> None:
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn(message, stderr)


class HistoricalGateReplayTests(InvariantCase):
    """R1: replay the bound gate's issue and dependency decisions."""

    def setUp(self) -> None:
        super().setUp()
        self.start(
            [
                task("G"),
                task("P", depends_on=["G"]),
                task("D", depends_on=["P"]),
                task("U"),
            ]
        )
        self.claim("G")
        self.g = self.finish("G")
        self.publish_report(1)
        self.publish_gate(
            1,
            [
                gate_task("G", "eligible", self.g),
                gate_task("P", "pending"),
                gate_task("D", "pending"),
                gate_task("U", "pending"),
            ],
        )
        self.claim("P")
        self.p = self.finish("P")
        self.publish_report(2)
        self.publish_gate(2, self.entries())

    def entries(self) -> list[dict[str, Any]]:
        return [
            gate_task("G", "eligible", self.g),
            gate_task("P", "eligible", self.p),
            gate_task("D", "pending"),
            gate_task("U", "pending"),
        ]

    def closed_run_with_issue(self, issue: dict[str, Any]) -> Any:
        self.publish_report(3)
        self.publish_gate(3, self.entries(), issues=[issue])
        issue_gate = self.stored("gates/3.json")
        self.publish_report(4)
        self.publish_gate(4, self.entries())
        self.claim("D")
        self.finish("D")
        self.claim("U")
        self.finish("U")
        self.complete(5)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        return issue_gate

    def rebind_dependent(self, gate: Any) -> None:
        path = self.run_dir / "tasks/D/claims/1.json"
        record = json.loads(path.read_text())
        record |= {"gate_ref": gate.ref, "gate_digest": gate.digest}
        write_json(path, record)
        rebind_digests(self)

    def assert_replay_rejects(self, issue: dict[str, Any]) -> None:
        issue_gate = self.closed_run_with_issue(issue)
        self.rebind_dependent(issue_gate)
        with self.assertRaisesRegex(ContractError, "^invalid claim record: D$"):
            self.status()
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn("invalid claim record: D", stderr)

    def test_live_admission_blocks_issues_independently_of_replay(self) -> None:
        cases = (
            (
                {"description": "run-wide", "run_wide": True},
                "latest gate lists a run-wide issue",
            ),
            (
                {"description": "transitive", "affected_task_ids": ["G"]},
                "latest gate lists an issue affecting: G",
            ),
            (
                {"description": "direct", "affected_task_ids": ["P"]},
                "latest gate lists an issue affecting: P",
            ),
            (
                {"description": "task-local", "affected_task_ids": ["D"]},
                "latest gate lists an issue affecting: D",
            ),
        )
        for offset, (issue, message) in enumerate(cases):
            with self.subTest(issue=issue):
                number = 3 + offset
                self.publish_report(number)
                self.publish_gate(number, self.entries(), issues=[issue])
                self.refuses(message, self.claim, "D")
        self.publish_report(7)
        self.publish_gate(
            7,
            self.entries(),
            issues=[{"description": "unrelated", "affected_task_ids": ["U"]}],
        )
        self.assertEqual(self.claim("D").record["task_id"], "D")

    def test_historical_replay_rejects_run_wide_issue(self) -> None:
        self.assert_replay_rejects({"description": "run-wide", "run_wide": True})

    def test_historical_replay_rejects_direct_dependency_issue(self) -> None:
        self.assert_replay_rejects(
            {"description": "direct", "affected_task_ids": ["P"]}
        )

    def test_historical_replay_rejects_transitive_dependency_issue(self) -> None:
        self.assert_replay_rejects(
            {"description": "transitive", "affected_task_ids": ["G"]}
        )

    def test_historical_replay_rejects_task_local_issue(self) -> None:
        self.assert_replay_rejects({"description": "local", "affected_task_ids": ["D"]})

    def test_historical_replay_allows_unrelated_issue(self) -> None:
        issue_gate = self.closed_run_with_issue(
            {"description": "unrelated", "affected_task_ids": ["U"]}
        )
        self.rebind_dependent(issue_gate)
        self.assertTrue(self.status()["closed"])
        self.assertEqual(
            self.fresh_validate_outcome(), self.stored("outcome.json").record
        )

    def test_historical_replay_rejects_ineligible_dependency(self) -> None:
        self.publish_report(3)
        self.publish_gate(
            3,
            [
                gate_task("G", "eligible", self.g),
                gate_task("P", "ineligible"),
                gate_task("D", "pending"),
                gate_task("U", "pending"),
            ],
        )
        issue_gate = self.stored("gates/3.json")
        self.publish_report(4)
        self.publish_gate(4, self.entries())
        self.claim("D")
        self.finish("D")
        self.claim("U")
        self.finish("U")
        self.complete(5)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        self.rebind_dependent(issue_gate)
        with self.assertRaisesRegex(ContractError, "^invalid claim record: D$"):
            self.status()
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn("invalid claim record: D", stderr)


class WorkspaceIdentityTests(InvariantCase):
    """R2: persisted workspace IDs obey admission identifier rules."""

    def setUp(self) -> None:
        super().setUp()
        self.start([write_task("W", ["out.txt"]), write_task("X", ["out2.txt"])])
        self.claim("W")
        self.path = self.run_dir / "tasks/W/claims/1.json"
        self.original = self.path.read_bytes()
        self.head = self.stored("workorders/1.json")

    def test_invalid_persisted_workspace_ids_fail_all_readers(self) -> None:
        for bad in ("", "   ", "ws 1", "-ws", "ws/1", "ws.1"):
            with self.subTest(workspace_id=bad):
                record = json.loads(self.original)
                record["workspace_id"] = bad
                write_json(self.path, record)
                result_ref = f".kapisch/runs/{self.run_id}/tasks/W/results/1.json"
                self.refuses("invalid claim record: W", self.status)
                self.refuses(
                    "invalid claim record: W",
                    self.api,
                    "retry_task",
                    "W",
                    workspace_id="ws-1",
                    capabilities=CAPABILITIES,
                    expected_workorder_ref=self.head.ref,
                    expected_workorder_digest=self.head.digest,
                    expected_result_ref=result_ref,
                    expected_result_digest="0" * 64,
                )
                self.refuses("invalid claim record: W", self.finish, "W")
                self.refuses("invalid claim record: W", self.claim, "X")
                self.refuses(
                    "invalid claim record: W",
                    self.api,
                    "publish_multi_task_outcome",
                )
                self.path.write_bytes(self.original)

    def test_closed_outcome_rejects_invalid_workspace_id(self) -> None:
        self.finish("W")
        self.claim("X")
        self.finish("X")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        record = json.loads(self.original)
        record["workspace_id"] = ""
        write_json(self.path, record)
        rebind_digests(self)
        with self.assertRaisesRegex(ContractError, "^invalid claim record: W$"):
            self.status()
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn("invalid claim record: W", stderr)


class ScopeReplayTests(InvariantCase):
    """R4: every persisted claim binds an in-scope task entry."""

    SCOPE_VALUES = ("out_of_scope", "ambiguous")

    def tamper_scope(self, relative: str, task_id: str, value: str) -> None:
        path = self.run_dir / relative
        record = json.loads(path.read_text())
        for entry in record["tasks"]:
            if entry["task_id"] == task_id:
                entry["scope_result"] = value
        write_json(path, record)
        rebind_digests(self)

    def refuse_scope(self, message: str) -> None:
        self.refuses(message, self.status)
        stderr = self.fresh_failure(
            "multi_task.multi_task_status(root, run_ref, source_root=root)"
        )
        self.assertIn(message, stderr)

    def initial_claim_case(self, value: str) -> None:
        self.start([task("A")])
        self.claim("A")
        self.tamper_scope("workorders/1.json", "A", value)
        self.refuse_scope("invalid claim record: A")
        self.refuses("invalid claim record: A", self.finish, "A")

    def test_initial_claim_rejects_out_of_scope(self) -> None:
        self.initial_claim_case("out_of_scope")

    def test_initial_claim_rejects_ambiguous_scope(self) -> None:
        self.initial_claim_case("ambiguous")

    def retry_claim_case(self, value: str) -> None:
        decision, applicability, _ = self.start([task("A"), task("B")])
        self.claim("A")
        self.finish("A", "failed")
        self.new_revision(
            2,
            decision,
            applicability,
            [task("A"), task("B", scope_reason="unrelated free edit")],
        )
        head = self.stored("workorders/2.json")
        result = self.stored("tasks/A/results/1.json")
        claim = self.api(
            "retry_task",
            "A",
            workspace_id="ws-1",
            capabilities=CAPABILITIES,
            expected_workorder_ref=head.ref,
            expected_workorder_digest=head.digest,
            expected_result_ref=result.ref,
            expected_result_digest=result.digest,
        )
        self.assertEqual(claim.record["workorder_ref"], head.ref)
        self.tamper_scope("workorders/2.json", "A", value)
        self.refuse_scope("invalid claim record: A")
        self.refuses("invalid claim record: A", self.finish, "A")

    def test_retry_claim_rejects_out_of_scope(self) -> None:
        self.retry_claim_case("out_of_scope")

    def test_retry_claim_rejects_ambiguous_scope(self) -> None:
        self.retry_claim_case("ambiguous")

    def removed_scope_case(self, value: str) -> None:
        self.start([task("A"), task("B")])
        self.claim("A")
        self.finish("A", "failed")
        head = self.stored("workorders/1.json")
        result = self.stored("tasks/A/results/1.json")
        self.api(
            "retry_task",
            "A",
            workspace_id="ws-1",
            capabilities=CAPABILITIES,
            expected_workorder_ref=head.ref,
            expected_workorder_digest=head.digest,
            expected_result_ref=result.ref,
            expected_result_digest=result.digest,
        )
        self.finish("A", "failed")
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("B")])
        self.claim("B")
        self.finish("B")
        self.complete(1)
        path = self.run_dir / "workorders/1.json"
        original = path.read_bytes()
        self.tamper_scope("workorders/1.json", "A", value)
        self.refuses("invalid claim record: A", self.status)
        self.refuses("invalid claim record: A", self.api, "publish_multi_task_outcome")
        path.write_bytes(original)
        rebind_digests(self)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        self.tamper_scope("workorders/1.json", "A", value)
        self.refuse_scope("invalid claim record: A")
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn("invalid claim record: A", stderr)

    def test_removed_task_rejects_out_of_scope_on_cold_restart(self) -> None:
        self.removed_scope_case("out_of_scope")

    def test_removed_task_rejects_ambiguous_scope_on_cold_restart(self) -> None:
        self.removed_scope_case("ambiguous")


class HistoryChronologyTests(InvariantCase):
    """AUD-002: report, revision and claim bindings have durable order."""

    def gate_floor_history(self, gates: int = 1) -> list[Any]:
        """B fails ungated; A binds the newest gate at W1; W2 adds C; B retries at W2.

        Returns the published gates, oldest first.
        """
        decision, applicability, _ = self.start([task("A"), task("B")])
        self.claim("B")
        self.finish("B", "failed")
        published = []
        for number in range(1, gates + 1):
            self.publish_report(number)
            published.append(
                self.publish_gate(
                    number, [gate_task("A", "pending"), gate_task("B", "pending")]
                )
            )
        newest = published[-1]
        self.assertEqual(self.claim("A").record["gate_ref"], newest.ref)
        self.new_revision(2, decision, applicability, [task("A"), task("B"), task("C")])
        retry = self.retry("B")
        self.assertEqual(retry.record["gate_ref"], newest.ref)
        return published

    def rebind_retry_gate(self, gate_ref: Any, gate_digest: Any) -> None:
        path = self.run_dir / "tasks/B/claims/2.json"
        record = json.loads(path.read_text())
        record |= {"gate_ref": gate_ref, "gate_digest": gate_digest}
        write_json(path, record)
        rebind_digests(self)

    def test_later_workorder_claim_cannot_omit_a_gate_an_earlier_claim_bound(
        self,
    ) -> None:
        self.gate_floor_history()
        self.rebind_retry_gate(None, None)
        self.refuses("invalid claim record: B", self.status)
        self.fresh_status_refuses("invalid claim record: B")
        self.refuses(
            "invalid claim record: B", self.finish, "B", "failed", workspace_id="ws-2"
        )

    def test_later_workorder_claim_cannot_bind_a_gate_older_than_an_earlier_claim(
        self,
    ) -> None:
        older, newer = self.gate_floor_history(gates=2)
        self.assertNotEqual(older.ref, newer.ref)
        self.rebind_retry_gate(older.ref, older.digest)
        self.refuses("invalid claim record: B", self.status)
        self.fresh_status_refuses("invalid claim record: B")
        self.refuses(
            "invalid claim record: B", self.finish, "B", "failed", workspace_id="ws-2"
        )

    def test_untampered_gate_floor_history_is_valid(self) -> None:
        self.gate_floor_history()
        entries = self.status()["tasks"]
        self.assertEqual(sorted(entries), ["A", "B", "C"])
        self.assertEqual(entries["B"]["next_action"], "adapter_result")
        self.assertEqual(self.fresh_status(), self.status())

    def test_claim_cannot_bind_gate_judging_later_workorder(self) -> None:
        self.start([task("A"), task("B")])
        self.claim("A")
        self.finish("A", "failed")
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("A"), task("B")])
        lagging = [
            {
                "task_id": task_id,
                "status": "not_started",
                "in_head": True,
                "evidence_refs": [],
                "findings": "lagging",
            }
            for task_id in ("A", "B")
        ]
        self.publish_report(1, lagging)
        gate = self.publish_gate(
            1, [gate_task("A", "ineligible"), gate_task("B", "pending")]
        )
        path = self.run_dir / "tasks/A/claims/1.json"
        record = json.loads(path.read_text())
        record |= {"gate_ref": gate.ref, "gate_digest": gate.digest}
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid claim record: A", self.status)
        self.fresh_status_refuses("invalid claim record: A")
        self.refuses("invalid claim record: A", self.api, "publish_multi_task_outcome")

    def test_closed_outcome_rejects_claim_gate_judging_later_workorder(self) -> None:
        self.start([task("A")])
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("A")])
        self.claim("A")
        self.finish("A")
        self.publish_report(
            1,
            [
                {
                    "task_id": "A",
                    "status": "not_started",
                    "in_head": True,
                    "evidence_refs": [],
                    "findings": "lagging",
                }
            ],
        )
        gate = self.publish_gate(1, [gate_task("A", "pending")])
        self.complete(2)
        head1 = self.stored("workorders/1.json")
        head2 = self.stored("workorders/2.json")
        result = self.stored("tasks/A/results/1.json")
        gate2_path = self.run_dir / "gates/2.json"
        gate2 = json.loads(gate2_path.read_text())
        gate2["tasks"][0]["carry_forward"] = {
            "purpose": "reuse_result",
            "verdict": "compatible",
            "reason": "reuse",
            "source_result_ref": result.ref,
            "source_result_digest": result.digest,
            "target_workorder_ref": head2.ref,
            "target_workorder_digest": head2.digest,
        }
        write_json(gate2_path, gate2)
        rebind_digests(self)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        path = self.run_dir / "tasks/A/claims/1.json"
        record = json.loads(path.read_text())
        record |= {
            "workorder_ref": head1.ref,
            "workorder_digest": head1.digest,
            "gate_ref": gate.ref,
            "gate_digest": gate.digest,
        }
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid claim record: A", self.status)
        self.fresh_outcome_refuses("invalid claim record: A")

    def test_report_cannot_describe_attempt_claimed_under_later_workorder(
        self,
    ) -> None:
        self.start([task("A")])
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("A")])
        self.claim("A")
        self.finish("A")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        head1 = self.stored("workorders/1.json")
        path = self.run_dir / "aggregations/1.json"
        record = json.loads(path.read_text())
        record |= {
            "workorder_ref": head1.ref,
            "workorder_digest": head1.digest,
        }
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid aggregation report record", self.status)
        self.fresh_outcome_refuses("invalid aggregation report record")

    def test_report_cannot_cite_attempt_bound_to_later_or_same_gate_slot(
        self,
    ) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A")
        self.publish_report(1)
        lagging = [
            {
                "task_id": "A",
                "status": "not_started",
                "in_head": True,
                "evidence_refs": [],
                "findings": "lag",
            }
        ]
        self.publish_report(2, lagging)
        gate2 = self.publish_gate(2, [gate_task("A", "pending")])
        self.complete(3)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        path = self.run_dir / "tasks/A/claims/1.json"
        record = json.loads(path.read_text())
        record |= {"gate_ref": gate2.ref, "gate_digest": gate2.digest}
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid aggregation report record", self.status)
        self.fresh_outcome_refuses("invalid aggregation report record")

    def test_earlier_attempt_bound_to_later_gate_is_refused(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A", "failed")
        self.retry("A", "ws-1")
        self.finish("A")
        self.publish_report(1)
        lagging = [
            {
                "task_id": "A",
                "status": "not_started",
                "in_head": True,
                "evidence_refs": [],
                "findings": "lag",
            }
        ]
        self.publish_report(2, lagging)
        gate2 = self.publish_gate(2, [gate_task("A", "pending")])
        self.complete(3)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        for slot in (1, 2):
            path = self.run_dir / f"tasks/A/claims/{slot}.json"
            record = json.loads(path.read_text())
            record |= {"gate_ref": gate2.ref, "gate_digest": gate2.digest}
            write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid aggregation report record", self.status)
        self.fresh_outcome_refuses("invalid aggregation report record")

    def test_report_workorder_targets_must_be_nondecreasing(self) -> None:
        # Each report is valid alone; only their order, 2 then 1, is wrong.
        self.start([task("A")])
        self.publish_report(1)
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("A")])
        self.publish_report(2)
        self.assertEqual(self.fresh_status(), self.status())
        for number, target in ((1, 2), (2, 1)):
            work = self.stored(f"workorders/{target}.json")
            path = self.run_dir / f"aggregations/{number}.json"
            record = json.loads(path.read_text())
            record |= {"workorder_ref": work.ref, "workorder_digest": work.digest}
            write_json(path, record)
        self.refuses("invalid aggregation report record", self.status)
        self.fresh_status_refuses("invalid aggregation report record")

    def test_earlier_gate_with_a_malformed_completion_is_refused(self) -> None:
        self.start([task("A")])
        for number in (1, 2):
            self.publish_report(number)
            self.publish_gate(number, [gate_task("A", "pending")])
        self.claim("A")
        self.finish("A")
        self.assertEqual(self.fresh_status(), self.status())
        path = self.run_dir / "gates/1.json"
        original = path.read_bytes()
        record = json.loads(original)
        unknown = [{"decision_id": "ghost", "decision_digest": "0" * 64}]
        for label, completion in {
            "decision_set is null": {"decision_set": None},
            "completion is text": "text",
            "unknown decision": {"decision_set": unknown},
        }.items():
            with self.subTest(label):
                if isinstance(completion, dict):
                    completion = {
                        "complete": True,
                        "reason": "fixture",
                        **completion,
                    }
                write_json(path, {**record, "completion": completion})
                self.refuses("invalid gate record", self.status)
                self.fresh_status_refuses("invalid gate record")
                path.write_bytes(original)

    def test_retry_claim_cannot_bind_gate_judging_later_workorder(self) -> None:
        self.start([task("A"), task("B")])
        self.claim("A")
        self.finish("A", "failed")
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("A"), task("B")])
        head2 = self.stored("workorders/2.json")
        result1 = self.stored("tasks/A/results/1.json")
        self.publish_report(1)
        entry = gate_task("A", "ineligible")
        entry["carry_forward"] = {
            "purpose": "retry_checkpoint",
            "verdict": "compatible",
            "reason": "checkpoint",
            "source_result_ref": result1.ref,
            "source_result_digest": result1.digest,
            "target_workorder_ref": head2.ref,
            "target_workorder_digest": head2.digest,
        }
        self.publish_gate(1, [entry, gate_task("B", "pending")])
        self.retry("A", "ws-1")
        head1 = self.stored("workorders/1.json")
        path = self.run_dir / "tasks/A/claims/2.json"
        record = json.loads(path.read_text())
        record |= {
            "workorder_ref": head1.ref,
            "workorder_digest": head1.digest,
        }
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid claim record: A", self.status)
        self.fresh_status_refuses("invalid claim record: A")
        self.refuses(
            "invalid claim record: A",
            self.api,
            "retry_task",
            "A",
            workspace_id="ws-1",
            capabilities=CAPABILITIES,
            expected_workorder_ref=head2.ref,
            expected_workorder_digest=head2.digest,
            expected_result_ref=result1.ref,
            expected_result_digest=result1.digest,
        )


class HistoricalAuthorityTests(InvariantCase):
    """AUD-003: historical completions and superseding authority are bounded."""

    def test_historical_completion_names_real_decisions(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A")
        self.new_decision("d2")
        self.complete(1)
        d1 = self.stored("decisions/d1.json")
        d2 = self.stored("decisions/d2.json")
        path = self.run_dir / "gates/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        completion = original["completion"]
        legitimate = completion["decision_set"]
        for decision_set in (
            [{"decision_id": "ghost", "decision_digest": "0" * 64}],
            [*legitimate, {"decision_id": "zz", "decision_digest": "0" * 64}],
            [
                legitimate[0],
                {"decision_id": "d2", "decision_digest": "0" * 64},
            ],
            [{"decision_id": "d1", "decision_digest": "0" * 64}],
            [],
            [{"decision_id": "d2", "decision_digest": d2.digest}],
        ):
            with self.subTest(decision_set=decision_set):
                write_json(
                    path,
                    {
                        **original,
                        "completion": {**completion, "decision_set": decision_set},
                    },
                )
                self.refuses("invalid gate record", self.status)
                self.fresh_status_refuses("invalid gate record")
                path.write_bytes(original_bytes)
        self.assertEqual(d1.record["decision_id"], "d1")

    def test_earlier_gate_completion_establishes_supersession(self) -> None:
        self.start([task("A"), task("B")])
        self.claim("A")
        self.finish("A", "failed")
        lagging = [
            {
                "task_id": task_id,
                "status": "not_started",
                "in_head": True,
                "evidence_refs": [],
                "findings": "lag",
            }
            for task_id in ("A", "B")
        ]
        self.publish_report(1, lagging)
        d1 = self.stored("decisions/d1.json")
        self.new_decision(
            "d2",
            supersedes=[
                {
                    "decision_id": "d1",
                    "decision_ref": d1.ref,
                    "decision_digest": d1.digest,
                }
            ],
        )
        d2 = self.stored("decisions/d2.json")
        self.publish_gate(
            1,
            [gate_task("A", "pending"), gate_task("B", "pending")],
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": [
                    {"decision_id": "d1", "decision_digest": d1.digest},
                    {"decision_id": "d2", "decision_digest": d2.digest},
                ],
            },
        )
        self.publish_report(2, lagging)
        gate2 = self.publish_gate(
            2, [gate_task("A", "ineligible"), gate_task("B", "pending")]
        )
        path = self.run_dir / "tasks/A/claims/1.json"
        record = json.loads(path.read_text())
        record |= {"gate_ref": gate2.ref, "gate_digest": gate2.digest}
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid claim record: A", self.status)
        self.fresh_status_refuses("invalid claim record: A")

    def test_later_completion_cannot_drop_established_decision(self) -> None:
        self.start([task("A")])
        self.claim("A")
        result = self.finish("A")
        d1 = self.stored("decisions/d1.json")
        self.new_decision("d2")
        d2 = self.stored("decisions/d2.json")
        self.publish_report(1)
        self.publish_gate(
            1,
            [gate_task("A", "eligible", result)],
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": [
                    {"decision_id": "d1", "decision_digest": d1.digest},
                    {"decision_id": "d2", "decision_digest": d2.digest},
                ],
            },
        )
        self.publish_report(2)
        self.publish_gate(
            2,
            [gate_task("A", "eligible", result)],
            completion={
                "complete": True,
                "reason": "fixture",
                "decision_set": [
                    {"decision_id": "d1", "decision_digest": d1.digest},
                    {"decision_id": "d2", "decision_digest": d2.digest},
                ],
            },
        )
        path = self.run_dir / "gates/2.json"
        record = json.loads(path.read_text())
        record["completion"]["decision_set"] = [
            {"decision_id": "d1", "decision_digest": d1.digest}
        ]
        write_json(path, record)
        self.refuses("invalid gate record", self.status)
        self.fresh_status_refuses("invalid gate record")

    def test_completion_names_every_decision_through_its_report_target(self) -> None:
        self.start([task("A")])
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [task("A")])
        self.complete(1)
        self.assertEqual(self.fresh_status(), self.status())
        path = self.run_dir / "gates/1.json"
        original = path.read_bytes()
        record = json.loads(original)
        both = record["completion"]["decision_set"]
        self.assertEqual([item["decision_id"] for item in both], ["d1", "d2"])
        for label, kept in {"d1 omitted": both[1:], "d2 omitted": both[:1]}.items():
            with self.subTest(label):
                record["completion"]["decision_set"] = kept
                write_json(path, record)
                self.refuses("invalid gate record", self.status)
                self.fresh_status_refuses("invalid gate record")
                path.write_bytes(original)

    def test_invalid_supersession_graph_is_refused_when_history_loads(self) -> None:
        self.start([task("A")])
        self.new_decision("d2")
        d1, d2 = (self.stored(f"decisions/{n}.json") for n in ("d1", "d2"))
        link = {
            "decision_id": "d2",
            "decision_ref": d2.ref,
            "decision_digest": d2.digest,
        }
        back = {**link, "decision_id": "d1", "decision_ref": d1.ref}
        cases = {
            "null": (None, "invalid decision supersedes"),
            "empty": ([], "invalid decision supersedes"),
            "duplicate target": ([link, link], "duplicate supersedes target"),
            "self": ([back], "decision cannot supersede itself"),
            "unknown target": (
                [{**link, "decision_id": "ghost"}],
                "supersedes target identity mismatch",
            ),
            "malformed identity": (
                [{**link, "decision_id": ["d2"]}],
                "invalid supersedes decision identity",
            ),
        }
        path = self.run_dir / "decisions/d1.json"
        original = path.read_bytes()
        record = json.loads(original)
        for label, (supersedes, message) in cases.items():
            with self.subTest(label):
                write_json(path, {**record, "supersedes": supersedes})
                self.refuses(message, self.status)
                self.fresh_status_refuses(message)
                path.write_bytes(original)

    def test_transitive_supersession_dependency_must_be_in_completion(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A")
        d1 = self.stored("decisions/d1.json")
        self.new_decision(
            "d2",
            supersedes=[
                {
                    "decision_id": "d1",
                    "decision_ref": d1.ref,
                    "decision_digest": d1.digest,
                }
            ],
        )
        d2 = self.stored("decisions/d2.json")
        self.new_decision(
            "d3",
            supersedes=[
                {
                    "decision_id": "d2",
                    "decision_ref": d2.ref,
                    "decision_digest": d2.digest,
                }
            ],
        )
        d3 = self.stored("decisions/d3.json")
        self.complete(1)
        path = self.run_dir / "gates/1.json"
        record = json.loads(path.read_text())
        record["completion"]["decision_set"] = [
            {"decision_id": "d1", "decision_digest": d1.digest},
            {"decision_id": "d3", "decision_digest": d3.digest},
        ]
        write_json(path, record)
        self.refuses("invalid gate record", self.status)
        self.fresh_status_refuses("invalid gate record")

    def test_bound_gate_completion_exposes_prior_supersession(self) -> None:
        self.start([task("A"), task("B")])
        self.claim("A")
        self.finish("A", "failed")
        self.publish_report(1)
        self.publish_gate(1, [gate_task("A", "ineligible"), gate_task("B", "pending")])
        self.retry("A", "ws-1")
        self.finish("A", "failed")
        d1 = self.stored("decisions/d1.json")
        self.new_decision(
            "d2",
            supersedes=[
                {
                    "decision_id": "d1",
                    "decision_ref": d1.ref,
                    "decision_digest": d1.digest,
                }
            ],
        )
        d2 = self.stored("decisions/d2.json")
        path = self.run_dir / "gates/1.json"
        record = json.loads(path.read_text())
        record["completion"] = {
            "complete": True,
            "reason": "fixture",
            "decision_set": [
                {"decision_id": "d1", "decision_digest": d1.digest},
                {"decision_id": "d2", "decision_digest": d2.digest},
            ],
        }
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid claim record: A", self.status)
        self.fresh_status_refuses("invalid claim record: A")
        self.refuses("invalid claim record: A", self.api, "publish_multi_task_outcome")


class OpenOccupancyReplayTests(InvariantCase):
    """AUD-004: persisted open workspace tips obey occupancy exclusivity."""

    def tamper_workspace(self, task_id: str, slot: int, workspace: str) -> None:
        path = self.run_dir / f"tasks/{task_id}/claims/{slot}.json"
        record = json.loads(path.read_text())
        record["workspace_id"] = workspace
        write_json(path, record)

    def assert_conflict(self) -> None:
        self.refuses(OCCUPIED, self.status)
        self.fresh_status_refuses(OCCUPIED)

    def test_conflicting_open_initial_claims_are_refused(self) -> None:
        self.start([write_task("A", ["a.txt"]), task("B")])
        self.claim("A", "ws-1")
        self.claim("B", "ws-2")
        self.tamper_workspace("B", 1, "ws-1")
        self.assert_conflict()

    def test_conflicting_initial_and_retry_claims_are_refused(self) -> None:
        self.start([write_task("A", ["a.txt"]), write_task("B", ["b.txt"])])
        self.claim("A", "ws-1")
        self.claim("B", "ws-2")
        self.finish("B", "failed", workspace_id="ws-2")
        self.retry("B", "ws-2")
        self.tamper_workspace("B", 2, "ws-1")
        self.assert_conflict()

    def test_conflicting_open_retry_claims_are_refused(self) -> None:
        self.start([write_task("A", ["a.txt"]), write_task("B", ["b.txt"])])
        for task_id, workspace in (("A", "ws-2"), ("B", "ws-3")):
            self.claim(task_id, workspace)
            self.finish(task_id, "failed", workspace_id=workspace)
            self.retry(task_id, workspace)
        self.tamper_workspace("B", 2, "ws-2")
        self.assert_conflict()

    def test_conflicting_removed_open_claim_is_refused(self) -> None:
        self.start([write_task("A", ["a.txt"]), write_task("B", ["b.txt"])])
        self.claim("A", "ws-1")
        decision, applicability = self.approve("d2")
        self.new_revision(2, decision, applicability, [write_task("B", ["b.txt"])])
        self.claim("B", "ws-2")
        self.tamper_workspace("B", 1, "ws-1")
        self.assert_conflict()

    def test_read_read_sharing_and_resolved_reuse_are_allowed(self) -> None:
        self.start([task("A"), task("B")])
        self.claim("A", "ws-1")
        self.claim("B", "ws-1")
        status = self.status()
        self.assertEqual(self.fresh_status(), status)


class ResolvedOccupancyTests(InvariantCase):
    def test_resolved_write_claim_releases_workspace(self) -> None:
        self.start([write_task("A", ["a.txt"]), write_task("B", ["b.txt"])])
        self.claim("A", "ws-1")
        self.finish("A", workspace_id="ws-1")
        self.claim("B", "ws-1")
        self.assertEqual(self.fresh_status(), self.status())


class HistoricalBindingTests(InvariantCase):
    """AUD-005: historical decisions obey the static WorkOrder input shape."""

    def historical_inputs_case(self, bad: Any, message: str) -> None:
        self.start([task("A")])
        decision_path = self.run_dir / "decisions/d1.json"
        decision = json.loads(decision_path.read_text())
        decision["governing_inputs"] = bad
        write_json(decision_path, decision)
        applicability_path = self.run_dir / "applicability/1.json"
        applicability = json.loads(applicability_path.read_text())
        applicability["original_governing_inputs"] = bad
        write_json(applicability_path, applicability)
        rebind_digests(self)
        self.refuses(message, self.status)
        self.fresh_status_refuses(message)

    def test_empty_historical_inputs_are_refused(self) -> None:
        self.historical_inputs_case([], "work order requires governing Git inputs")

    def test_duplicate_historical_inputs_are_refused(self) -> None:
        self.historical_inputs_case(
            [self.inputs[0], self.inputs[0]], "duplicate governing Git input"
        )

    def test_malformed_historical_input_ref_is_refused(self) -> None:
        self.historical_inputs_case(
            [{"ref": "../escape", "digest": self.inputs[0]["digest"]}],
            "malformed governing Git input",
        )

    def test_changed_historical_inputs_still_replay(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        (self.root / "docs/spec.md").write_text("changed after closure\n")
        git(self.root, "commit", "-qam", "changed after closure")
        self.assertEqual(self.fresh_status(), self.status())
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)


class RetainedRecordTests(InvariantCase):
    """AUD-007: all retained report and gate generations are validated."""

    def test_corrupt_superseded_ungated_report_is_refused(self) -> None:
        self.start([task("A")])
        self.publish_report(1)
        self.claim("A")
        self.finish("A")
        self.complete(2)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        report_path = self.run_dir / "aggregations/1.json"
        report = json.loads(report_path.read_text())
        write_json(report_path, {**report, "tasks": []})
        self.refuses("invalid aggregation report record", self.status)
        self.fresh_outcome_refuses("invalid aggregation report record")

    def test_corrupt_superseded_gate_is_refused(self) -> None:
        self.start([task("A")])
        self.publish_report(1)
        self.claim("A")
        self.finish("A")
        self.publish_gate(1, [gate_task("A", "pending")])
        self.complete(2)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        gate_path = self.run_dir / "gates/1.json"
        gate = json.loads(gate_path.read_text())
        write_json(gate_path, {**gate, "tasks": []})
        self.refuses("invalid gate record", self.status)
        self.fresh_outcome_refuses("invalid gate record")


class WriteResultShapeTests(InvariantCase):
    """R3 and audit: mode-specific persisted result structure."""

    MISSING = object()

    def variants(self) -> tuple[tuple[str, Any], ...]:
        return (
            ("missing", self.MISSING),
            ("null", None),
            ("string", "nope"),
            ("empty-object", [{}]),
            ("empty-path", [{"path": "", "kind": "file"}]),
            ("missing-kind", [{"path": "out.txt"}]),
            ("unknown-kind", [{"path": "out.txt", "kind": "symlink"}]),
            ("bad-sha", [{"path": "out.txt", "kind": "file", "sha256": "bad"}]),
            (
                "deletion-sha",
                [{"path": "out.txt", "kind": "deletion", "sha256": "0" * 64}],
            ),
            ("extra-key", [{"path": "out.txt", "kind": "file", "extra": 1}]),
            (
                "duplicate-path",
                [
                    {"path": "out.txt", "kind": "file"},
                    {"path": "out.txt", "kind": "deletion"},
                ],
            ),
        )

    def with_outputs(self, record: dict[str, Any], outputs: Any) -> dict[str, Any]:
        changed = dict(record)
        if outputs is self.MISSING:
            changed.pop("outputs", None)
        else:
            changed["outputs"] = outputs
        return changed

    def test_write_outputs_are_required_for_retry(self) -> None:
        self.start([write_task("W", ["out.txt"])])
        self.claim("W")
        self.finish("W", "failed")
        path = self.run_dir / "tasks/W/results/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        head = self.stored("workorders/1.json")
        for label, outputs in self.variants():
            with self.subTest(outputs=label):
                write_json(path, self.with_outputs(original, outputs))
                stored = self.stored("tasks/W/results/1.json")
                with self.assertRaisesRegex(
                    ContractError, "^invalid result record: W$"
                ):
                    self.api(
                        "retry_task",
                        "W",
                        workspace_id="ws-1",
                        capabilities=CAPABILITIES,
                        expected_workorder_ref=head.ref,
                        expected_workorder_digest=head.digest,
                        expected_result_ref=stored.ref,
                        expected_result_digest=stored.digest,
                    )
                self.refuses("invalid result record: W", self.status)
                path.write_bytes(original_bytes)

    def test_file_output_without_sha_is_valid(self) -> None:
        self.start([write_task("W", ["out.txt"])])
        self.claim("W")
        (self.root / "out.txt").write_text("done\n")
        self.finish("W")
        path = self.run_dir / "tasks/W/results/1.json"
        record = json.loads(path.read_text())
        record["outputs"] = [{"path": "out.txt", "kind": "file"}]
        write_json(path, record)
        self.status()
        self.publish_report(1)

    def test_write_outputs_are_required_for_completion(self) -> None:
        self.start([write_task("W", ["out.txt"])])
        self.claim("W")
        (self.root / "out.txt").write_text("done\n")
        result = self.finish("W")
        self.assertEqual(
            result.record["outputs"],
            [
                {
                    "path": "out.txt",
                    "kind": "file",
                    "sha256": hashlib.sha256(b"done\n").hexdigest(),
                }
            ],
        )
        path = self.run_dir / "tasks/W/results/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        for label, outputs in self.variants():
            with self.subTest(outputs=label):
                write_json(path, self.with_outputs(original, outputs))
                self.refuses("invalid result record: W", self.publish_report, 1)
                self.refuses("invalid result record: W", self.status)
                path.write_bytes(original_bytes)
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        write_json(path, self.with_outputs(original, self.MISSING))
        rebind_digests(self)
        with self.assertRaisesRegex(ContractError, "^invalid result record: W$"):
            self.status()
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn("invalid result record: W", stderr)

    def test_write_result_accepts_empty_outputs(self) -> None:
        self.start([write_task("W", ["out.txt"])])
        self.claim("W")
        result = self.finish("W")
        self.assertEqual(result.record["outputs"], [])
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)

    def test_read_result_has_no_outputs_field(self) -> None:
        self.start([task("R")])
        self.claim("R")
        result = self.finish("R")
        self.assertNotIn("outputs", result.record)
        self.assertTrue(self.status())
        path = self.run_dir / "tasks/R/results/1.json"
        original_bytes = path.read_bytes()
        record = json.loads(original_bytes)
        write_json(path, {**record, "outputs": []})
        self.refuses("invalid result record: R", self.status)
        path.write_bytes(original_bytes)
        self.assertTrue(self.status())

    def test_result_extra_fields_and_malformed_lists_are_refused(self) -> None:
        self.start([task("R")])
        self.claim("R")
        result = self.finish("R")
        path = self.run_dir / "tasks/R/results/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        claim = self.stored("tasks/R/claims/1.json")
        output_ref = claim.record["output_ref"]
        duplicate = {"ref": output_ref + "x.txt", "sha256": "0" * 64}
        changes = (
            {"extra": 1},
            {"evidence": [{"ref": output_ref + "x.txt"}]},
            {"evidence": [{"ref": output_ref + "x.txt", "sha256": "bad"}]},
            {"evidence": [duplicate, duplicate]},
            {"evidence": [duplicate, {**duplicate, "sha256": "1" * 64}]},
            {"scope_violations": [{}]},
            {"scope_violations": [{"path": "x", "reason": " "}]},
            *(
                {"evidence": [{"ref": bad, "sha256": "0" * 64}]}
                for bad in (
                    " ",
                    "../other.json",
                    f".kapisch/runs/{self.run_id}/tasks/R/outputs/other/x.txt",
                    output_ref + "../escape",
                    output_ref + "bad name.txt",
                    output_ref.replace("/tasks/R/", "/tasks/A/") + "x.txt",
                    output_ref.replace(
                        claim.record["attempt_id"],
                        "01900000-0000-7000-8000-000000000000",
                    )
                    + "x.txt",
                )
            ),
        )
        self.assertEqual(result.record["evidence"], [])
        for change in changes:
            with self.subTest(change=change):
                write_json(path, {**original, **change})
                self.refuses("invalid result record: R", self.status)
                path.write_bytes(original_bytes)

    def test_whitespace_filename_result_is_persisted_and_readable(self) -> None:
        self.start([write_task("W", ["allowed.txt"])])
        self.claim("W")
        (self.root / "   ").write_text("x\n")
        result = self.finish("W")
        self.assertEqual(
            result.record["outputs"],
            [
                {
                    "path": "   ",
                    "kind": "file",
                    "sha256": hashlib.sha256(b"x\n").hexdigest(),
                }
            ],
        )
        self.assertEqual(
            result.record["scope_violations"],
            [{"path": "   ", "reason": "output is outside the write targets"}],
        )
        status = self.status()
        self.assertEqual(self.fresh_status(), status)
        self.assertEqual(status["tasks"]["W"]["state"], "succeeded")
        self.publish_report(1)
        self.refuses(
            "eligible task has scope violations",
            self.publish_gate,
            1,
            [gate_task("W", "eligible", result)],
        )

    def test_outside_target_output_requires_matching_violation(self) -> None:
        self.start([write_task("W", ["allowed.txt"])])
        self.claim("W")
        (self.root / "outside.txt").write_text("x\n")
        result = self.finish("W")
        self.assertEqual(
            result.record["outputs"],
            [
                {
                    "path": "outside.txt",
                    "kind": "file",
                    "sha256": hashlib.sha256(b"x\n").hexdigest(),
                }
            ],
        )
        self.assertEqual(
            result.record["scope_violations"],
            [{"path": "outside.txt", "reason": "output is outside the write targets"}],
        )
        self.assertEqual(self.fresh_status(), self.status())
        self.publish_report(1)
        self.refuses(
            "eligible task has scope violations",
            self.publish_gate,
            1,
            [gate_task("W", "eligible", result)],
        )
        path = self.run_dir / "tasks/W/results/1.json"
        original = json.loads(path.read_text())
        write_json(path, {**original, "scope_violations": []})
        self.refuses("invalid result record: W", self.status)

    def test_closed_outcome_rejects_unrecorded_outside_target(self) -> None:
        self.start([write_task("W", ["allowed.txt"])])
        self.claim("W")
        (self.root / "allowed.txt").write_text("x\n")
        self.finish("W")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        path = self.run_dir / "tasks/W/results/1.json"
        record = json.loads(path.read_text())
        record["outputs"] = [{**record["outputs"][0], "path": "outside.txt"}]
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid result record: W", self.status)
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn("invalid result record: W", stderr)

    def test_directory_target_rejects_traversal_paths(self) -> None:
        self.start([write_task("W", ["allowed/"])])
        self.claim("W")
        allowed = self.root / "allowed"
        allowed.mkdir()
        (allowed / "nested.txt").write_text("x\n")
        result = self.finish("W")
        self.assertEqual(
            result.record["outputs"],
            [
                {
                    "path": "allowed/nested.txt",
                    "kind": "file",
                    "sha256": hashlib.sha256(b"x\n").hexdigest(),
                }
            ],
        )
        self.assertEqual(result.record["scope_violations"], [])
        path = self.run_dir / "tasks/W/results/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        for bad in ("allowed/../outside.txt", "allowed/./nested.txt"):
            with self.subTest(path=bad):
                write_json(
                    path,
                    {
                        **original,
                        "outputs": [{**original["outputs"][0], "path": bad}],
                    },
                )
                self.refuses("invalid result record: W", self.status)
                path.write_bytes(original_bytes)
        self.publish_report(1)
        for bad in ("allowed/../outside.txt", "allowed/./nested.txt"):
            with self.subTest(gate_path=bad):
                write_json(
                    path,
                    {
                        **original,
                        "outputs": [{**original["outputs"][0], "path": bad}],
                    },
                )
                self.refuses(
                    "invalid result record: W",
                    self.publish_gate,
                    1,
                    [gate_task("W", "eligible", result)],
                )
                path.write_bytes(original_bytes)
        self.publish_gate(1, [gate_task("W", "eligible", result)])
        status = self.status()
        self.assertEqual(self.fresh_status(), status)
        self.assertEqual(status["tasks"]["W"]["state"], "succeeded")

    def test_closed_outcome_rejects_directory_traversal_after_rebind(self) -> None:
        self.start([write_task("W", ["allowed/"])])
        self.claim("W")
        allowed = self.root / "allowed"
        allowed.mkdir()
        (allowed / "nested.txt").write_text("x\n")
        self.finish("W")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        path = self.run_dir / "tasks/W/results/1.json"
        record = json.loads(path.read_text())
        record["outputs"] = [{**record["outputs"][0], "path": "allowed/../outside.txt"}]
        write_json(path, record)
        rebind_digests(self)
        self.refuses("invalid result record: W", self.status)
        stderr = self.fresh_failure(
            "task_contract.validate_outcome(root, run_ref, source_root=root,"
            " capabilities={})"
        )
        self.assertIn("invalid result record: W", stderr)

    def test_output_path_invariants_are_isolated(self) -> None:
        self.start([write_task("W", ["allowed/"])])
        self.claim("W")
        self.finish("W", "failed")
        path = self.run_dir / "tasks/W/results/1.json"
        original = path.read_bytes()
        record = json.loads(original)
        outside = {"path": "/abs.txt", "reason": "output is outside the write targets"}
        cases = (
            ("alias", [{"path": "allowed//a", "kind": "file"}], []),
            ("nul", [{"path": "allowed/a\x00b", "kind": "file"}], []),
            (
                "unsorted",
                [
                    {"path": "allowed/b.txt", "kind": "file"},
                    {"path": "allowed/a.txt", "kind": "file"},
                ],
                [],
            ),
            ("surrogate", [{"path": "allowed/\ud800", "kind": "file"}], []),
            ("absolute", [{"path": "/abs.txt", "kind": "file"}], [outside]),
        )
        for label, outputs, violations in cases:
            with self.subTest(case=label):
                write_json(
                    path,
                    {**record, "outputs": outputs, "scope_violations": violations},
                )
                stored = self.stored("tasks/W/results/1.json")
                self.refuses("invalid result record: W", self.status)
                self.fresh_status_refuses("invalid result record: W")
                head = self.stored("workorders/1.json")
                self.refuses(
                    "invalid result record: W",
                    self.api,
                    "retry_task",
                    "W",
                    workspace_id="ws-1",
                    capabilities=CAPABILITIES,
                    expected_workorder_ref=head.ref,
                    expected_workorder_digest=head.digest,
                    expected_result_ref=stored.ref,
                    expected_result_digest=stored.digest,
                )
                path.write_bytes(original)

    def test_non_ascii_output_path_is_valid(self) -> None:
        self.start([write_task("W", ["allowed/"])])
        self.claim("W")
        allowed = self.root / "allowed"
        allowed.mkdir()
        (allowed / "café.txt").write_text("x\n")
        result = self.finish("W")
        self.assertEqual(
            [item["path"] for item in result.record["outputs"]],
            ["allowed/café.txt"],
        )
        self.assertEqual(self.fresh_status(), self.status())

    def test_closed_outcome_rejects_duplicate_output_paths(self) -> None:
        self.start([write_task("W", ["allowed/"])])
        claim = self.claim("W")
        allowed = self.root / "allowed"
        allowed.mkdir()
        (allowed / "a.txt").write_text("x\n")
        evidence_dir = self.root / claim.record["output_ref"]
        evidence_dir.mkdir(parents=True)
        (evidence_dir / "e.txt").write_text("evidence\n")
        self.finish("W")
        self.complete(1)
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        path = self.run_dir / "tasks/W/results/1.json"
        original = path.read_bytes()
        record = json.loads(original)
        evidence = record["evidence"][0]
        outside = {"path": "/abs.txt", "reason": "output is outside the write targets"}
        cases = (
            {
                "outputs": [
                    record["outputs"][0],
                    {"path": "allowed/a.txt", "kind": "deletion"},
                ]
            },
            {"outputs": [{"path": "allowed//a.txt", "kind": "file"}]},
            {"outputs": [{"path": "allowed/a\x00b", "kind": "file"}]},
            {"outputs": [{"path": "allowed/\ud800", "kind": "file"}]},
            {
                "outputs": [
                    {"path": "allowed/b.txt", "kind": "file"},
                    {"path": "allowed/a.txt", "kind": "file"},
                ]
            },
            {
                "outputs": [{"path": "/abs.txt", "kind": "file"}],
                "scope_violations": [outside],
            },
            {"evidence": [evidence, evidence]},
            {"evidence": [evidence, {**evidence, "sha256": "1" * 64}]},
        )
        for changed in cases:
            with self.subTest(changed=changed):
                write_json(path, {**record, **changed})
                rebind_digests(self)
                self.refuses("invalid result record: W", self.status)
                self.fresh_outcome_refuses("invalid result record: W")
                path.write_bytes(original)
                rebind_digests(self)

    def test_predecessor_duplicate_evidence_is_refused(self) -> None:
        self.start([task("R")])
        claim = self.claim("R")
        out = self.root / claim.record["output_ref"]
        out.mkdir(parents=True)
        (out / "e.txt").write_text("evidence\n")
        self.finish("R", "failed")
        path = self.run_dir / "tasks/R/results/1.json"
        record = json.loads(path.read_text())
        evidence = record["evidence"][0]
        record["evidence"] = [evidence, {**evidence, "sha256": "1" * 64}]
        write_json(path, record)
        stored = self.stored("tasks/R/results/1.json")
        head = self.stored("workorders/1.json")
        self.refuses("invalid result record: R", self.status)
        self.fresh_status_refuses("invalid result record: R")
        self.refuses(
            "invalid result record: R",
            self.api,
            "retry_task",
            "R",
            workspace_id="ws-1",
            capabilities=CAPABILITIES,
            expected_workorder_ref=head.ref,
            expected_workorder_digest=head.digest,
            expected_result_ref=stored.ref,
            expected_result_digest=stored.digest,
        )

    def test_nested_evidence_remains_valid_after_file_disappears(self) -> None:
        self.start([task("R")])
        claim = self.claim("R")
        nested = self.root / claim.record["output_ref"] / "nested"
        nested.mkdir(parents=True)
        evidence_file = nested / "file.txt"
        evidence_file.write_text("evidence\n")
        result = self.finish("R")
        expected = {
            "ref": claim.record["output_ref"] + "nested/file.txt",
            "sha256": hashlib.sha256(b"evidence\n").hexdigest(),
        }
        self.assertEqual(result.record["evidence"], [expected])
        evidence_file.unlink()
        status = self.status()
        self.assertEqual(self.fresh_status(), status)
        self.assertEqual(status["tasks"]["R"]["state"], "succeeded")


class ProducerReaderAuditTests(InvariantCase):
    """Bounded audit: other producer rules checked for persisted records."""

    def test_persisted_claim_requires_task_capabilities(self) -> None:
        self.start([task("A")])
        claim = self.claim("A")
        path = self.run_dir / "tasks/A/claims/1.json"
        capabilities = {
            name: value
            for name, value in claim.record["capabilities"].items()
            if name != "read"
        }
        write_json(path, {**claim.record, "capabilities": capabilities})
        self.refuses("invalid claim record: A", self.status)

    def test_persisted_gate_rejects_malformed_issues(self) -> None:
        self.start([task("A")])
        self.publish_report(1)
        self.publish_gate(1, [gate_task("A", "pending")])
        path = self.run_dir / "gates/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        for issue in (
            {"run_wide": True},
            {"description": " ", "run_wide": True},
            {"description": "x", "run_wide": False},
            {"description": "x", "run_wide": True, "affected_task_ids": ["A"]},
            {"description": "x", "affected_task_ids": ["ghost"]},
            {"description": "x", "affected_task_ids": []},
            {"description": "x", "affected_task_ids": "A"},
            {"description": "x", "extra": 1},
        ):
            with self.subTest(issue=issue):
                write_json(path, {**original, "issues": [issue]})
                self.refuses("invalid gate record", self.status)
                path.write_bytes(original_bytes)

    def test_persisted_gate_rejects_malformed_completion(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A")
        self.complete(1)
        path = self.run_dir / "gates/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        completion = original["completion"]
        for broken in (
            {**completion, "complete": "yes"},
            {**completion, "reason": " "},
            {**completion, "extra": 1},
            {**completion, "decision_set": [{}]},
            {**completion, "decision_set": "x"},
            {
                **completion,
                "decision_set": [
                    {"decision_id": "a/../b", "decision_digest": "0" * 64}
                ],
            },
            {
                **completion,
                "decision_set": [{"decision_id": "d1", "decision_digest": "bad"}],
            },
            {
                **completion,
                "decision_set": [
                    completion["decision_set"][0],
                    completion["decision_set"][0],
                ],
            },
            {
                **completion,
                "decision_set": [
                    {"decision_id": "z", "decision_digest": "0" * 64},
                    {"decision_id": "a", "decision_digest": "1" * 64},
                ],
            },
        ):
            with self.subTest(completion=broken):
                write_json(path, {**original, "completion": broken})
                self.refuses("invalid gate record", self.status)
                path.write_bytes(original_bytes)

    def test_persisted_report_header_is_validated(self) -> None:
        self.start([task("A")])
        self.publish_report(1)
        path = self.run_dir / "aggregations/1.json"
        original_bytes = path.read_bytes()
        original = json.loads(original_bytes)
        prefix = f".kapisch/runs/{self.run_id}"
        for changes in (
            {"sequence": 2},
            {"run_id": "other"},
            {"trigger": {}},
            {"trigger": {"text": "x", "ref": "outside.json", "digest": "0" * 64}},
            {
                "trigger": {
                    "text": "x",
                    "ref": f"{prefix}/../other.json",
                    "digest": "0" * 64,
                }
            },
            {
                "trigger": {
                    "text": "x",
                    "ref": f"{prefix}/tasks/bad name.txt",
                    "digest": "0" * 64,
                }
            },
            {
                "trigger": {
                    "text": "x",
                    "ref": f"{prefix}/tasks/trigger.txt",
                    "digest": "",
                }
            },
            {
                "trigger": {
                    "text": "x",
                    "ref": f"{prefix}/tasks/trigger.txt",
                    "digest": "bad",
                }
            },
            {"contradictions": "x"},
            {"unresolved_questions": [1]},
            {"extra": 1},
        ):
            with self.subTest(changes=changes):
                write_json(path, {**original, **changes})
                self.refuses("invalid aggregation report record", self.status)
                path.write_bytes(original_bytes)

    def test_historical_trigger_file_is_not_revisited_on_replay(self) -> None:
        self.start([task("A")])
        target = self.run_dir / "tasks" / "A" / "outputs" / "trigger.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"trigger":true}\n')
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self.publish_report(
            1,
            trigger={
                "text": "file",
                "ref": f".kapisch/runs/{self.run_id}/tasks/A/outputs/trigger.txt",
                "digest": digest,
            },
        )
        target.unlink()
        status = self.status()
        self.assertEqual(self.fresh_status(), status)
        self.assertTrue(status["awaiting_gate"])

    def test_historical_gate_keeps_older_decision_set_shape(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A")
        self.complete(1)
        self.approve("d2")
        status = self.status()
        self.assertFalse(status["completion_possible"])
        self.assertEqual(self.fresh_status(), status)


if __name__ == "__main__":
    unittest.main()
