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
    task,
    write_json,
    write_task,
)
from test_multi_task_carry_forward import rebind_digests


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
        changes = (
            {"extra": 1},
            {"evidence": [{"ref": output_ref + "x.txt"}]},
            {"evidence": [{"ref": output_ref + "x.txt", "sha256": "bad"}]},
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
