"""Each shape and binding condition fails on its own, with the canonical message."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from kapisch_core import task_contract
from kapisch_core._multi_task_records import open_run
from kapisch_core._multi_task_snapshot import load_snapshot
from kapisch_core._multi_task_status import NO_COMPLETION, completion_failure
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    CAPABILITIES,
    MultiTaskCase,
    gate_task,
    task,
    write_json,
    write_task,
)

BAD_CLAIM = "invalid claim record: A"


class ValidationCase(MultiTaskCase):
    def refuses(self, message: str, call: Any, *args: Any, **kwargs: Any) -> None:
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            call(*args, **kwargs)

    def rewrite(self, relative: str, **changes: Any) -> None:
        path = self.run_dir / relative
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def with_entry(self, task_id: str, **changes: Any) -> list[dict[str, Any]]:
        return [
            {**entry, **changes} if entry["task_id"] == task_id else entry
            for entry in self.current_report_entries()
        ]


class ReportShapeTests(ValidationCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B", depends_on=["A"])])

    def test_trigger_shapes(self) -> None:
        for trigger in (
            [],
            "t",
            {"text": "t", "extra": 1},
            {"text": "t", "ref": 1, "digest": "x"},
            {"text": "t", "ref": "x", "digest": 1},
        ):
            with self.subTest(trigger=trigger):
                self.refuses(
                    "invalid aggregation trigger",
                    self.publish_report,
                    1,
                    trigger=trigger,
                )

    def test_head_reference_is_checked_without_the_digest(self) -> None:
        self.refuses(
            "aggregation does not name the head WorkOrder",
            self.publish_report,
            1,
            workorder_ref=".kapisch/other",
        )

    def test_each_entry_field_is_typed(self) -> None:
        for field, value in (
            ("in_head", "yes"),
            ("status", 5),
            ("status", "bogus"),
            ("findings", 5),
            ("evidence_refs", "x"),
        ):
            with self.subTest(field=field, value=value):
                self.refuses(
                    "invalid aggregation task entry",
                    self.publish_report,
                    1,
                    self.with_entry("A", **{field: value}),
                )

    def test_a_missing_claim_must_cite_its_claim(self) -> None:
        self.claim("A")
        entries = self.with_entry("A")
        for entry in entries:
            if entry["task_id"] == "A":
                entry.pop("claim_ref")
                entry.pop("claim_digest")
        self.refuses(
            "aggregation reference or digest does not match persisted bytes",
            self.publish_report,
            1,
            entries,
        )

    def test_sequence_zero_is_never_a_slot(self) -> None:
        slot = "aggregation sequence does not match its slot"
        self.refuses(slot, self.publish_report, 0)
        self.publish_report(1)
        self.refuses(slot, self.publish_report, 0)
        self.assertFalse((self.run_dir / "aggregations/0.json").exists())


class GateShapeTests(ValidationCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B")])
        self.publish_report(1)

    def test_task_entry_shapes(self) -> None:
        pending = gate_task("B", "pending")
        for entry in (
            {"task_id": "A", "eligibility": "pending"},
            {**gate_task("A", "pending"), "extra": 1},
            {**gate_task("A", "pending"), "task_id": ["A"]},
        ):
            with self.subTest(entry=entry):
                self.refuses(
                    "invalid gate tasks", self.publish_gate, 1, [entry, pending]
                )

    def test_issues_must_be_a_list(self) -> None:
        tasks = [gate_task("A", "pending"), gate_task("B", "pending")]
        self.refuses("invalid gate tasks", self.publish_gate, 1, tasks, issues="x")


class RevisionTests(ValidationCase):
    def test_revision_zero_is_never_a_slot(self) -> None:
        decision, applicability = self.approve("d1")
        record = self.revision_record(0, decision, applicability, [task("A")])
        with self.assertRaises(ContractError):
            self.api("publish_workorder_revision", record)
        self.assertFalse((self.run_dir / "workorders/0.json").exists())

    def test_an_unchanged_head_needs_no_approval_after_an_earlier_change(self) -> None:
        self.start([task("A"), task("B")])
        d2, app2 = self.approve("d2")
        self.new_revision(2, d2, app2, [task("A")])
        self.new_revision(3, d2, app2, [task("A")])
        record = task_contract.validate_run(
            self.root, self.run_ref, source_root=self.root
        )
        self.assertEqual(record["workorder"]["revision_seq"], 3)

    def test_only_a_revisioned_workorders_ref_routes_to_the_expanded_code(self) -> None:
        for ref in (
            f".kapisch/other/{self.run_id}/workorders/1.json",
            f".kapisch/runs/{self.run_id}/other/1.json",
        ):
            with self.subTest(ref=ref):
                self.rewrite("run.json", workorder_ref=ref)
                with self.assertRaises(ContractError) as caught:
                    task_contract.validate_run(
                        self.root, self.run_ref, source_root=self.root
                    )
                self.assertNotIn(
                    str(caught.exception),
                    {
                        "invalid initial WorkOrder reference",
                        "Run identity and portable reference mismatch",
                        "invalid expanded Run envelope",
                    },
                )
                self.rewrite(
                    "run.json",
                    workorder_ref=f".kapisch/runs/{self.run_id}/workorders/1.json",
                )


class SchemaTests(ValidationCase):
    def refused_task(self, message: str, entry: dict[str, Any]) -> None:
        decision, applicability = self.approve(f"d{id(entry)}")
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.new_revision(1, decision, applicability, [entry])

    def test_write_targets_must_be_a_list_of_strings(self) -> None:
        for targets in ("src/", [1]):
            with self.subTest(targets=targets):
                entry = write_task("W", ["src/"])
                entry["write_targets"] = targets
                self.refused_task("invalid task write targets", entry)

    ITEM = {"input_id": "i", "source_ref": "docs/spec.md", "source_version": "v1"}

    def test_evidence_inputs_need_only_the_required_keys(self) -> None:
        entry = task("A", evidence_inputs=[self.ITEM])
        decision, applicability = self.approve("d1")
        self.assertTrue(self.new_revision(1, decision, applicability, [entry]))

    def test_evidence_input_values_must_be_non_empty_strings(self) -> None:
        for bad in ({**self.ITEM, "source_ref": ""}, {**self.ITEM, "source_ref": 5}):
            with self.subTest(item=bad):
                self.refused_task(
                    "invalid task evidence input", task("A", evidence_inputs=[bad])
                )


class ReconstructionTests(ValidationCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])
        self.claim("A")
        self.result = self.finish("A")

    def test_a_workorder_naming_another_decision_cannot_bypass_supersession(
        self,
    ) -> None:
        first = self.stored("decisions/d1.json")
        edge = {
            "decision_id": "d1",
            "decision_ref": first.ref,
            "decision_digest": first.digest,
        }
        self.new_decision("d2", supersedes=[edge])
        self.rewrite("workorders/1.json", decision_id="d2")
        self.refuses("decision reference mismatch", self.status)

    def test_completion_needs_a_report_and_a_gate_first(self) -> None:
        def failure() -> dict | None:
            run = open_run(self.root, self.run_ref, self.root)
            return completion_failure(load_snapshot(run))

        no_gate = {"condition": 1, "message": NO_COMPLETION}
        self.assertEqual(failure(), no_gate)
        self.publish_report(1)
        self.assertEqual(failure(), no_gate)

    def test_an_older_judged_report_with_a_bad_task_id_is_a_contract_error(
        self,
    ) -> None:
        self.publish_report(1)
        self.publish_gate(1, [gate_task("A", "eligible", self.result)])
        self.publish_report(2)
        self.rewrite("aggregations/1.json", tasks=[{"task_id": ["A"]}])
        self.rewrite(
            "gates/1.json", report_digest=self.stored("aggregations/1.json").digest
        )
        self.refuses("invalid gate record", self.status)

    def test_a_fifo_envelope_is_refused_instead_of_blocking(self) -> None:
        fifo = self.root / "run.fifo"
        os.mkfifo(fifo)
        (self.run_dir / "run.json").unlink()
        (self.run_dir / "run.json").symlink_to(fifo)
        code = (
            "import sys\n"
            "from kapisch_core import multi_task, task_contract\n"
            "from kapisch_core.task_contract import ContractError\n"
            "root, ref = sys.argv[1:3]\n"
            "for call in (\n"
            "    lambda: task_contract.validate_run(root, ref, source_root=root),\n"
            "    lambda: task_contract.validate_outcome(\n"
            "        root, ref, source_root=root, capabilities={}),\n"
            "    lambda: task_contract.validate_run(\n"
            "        root, ref, '0' * 64, source_root=root),\n"
            "    lambda: multi_task.multi_task_status(root, ref, source_root=root),\n"
            "):\n"
            "    try:\n"
            "        call()\n"
            "    except ContractError as error:\n"
            "        print(error)\n"
        )
        package_root = str(Path(str(task_contract.__file__)).resolve().parent.parent)
        done = subprocess.run(
            [sys.executable, "-c", code, str(self.root), self.run_ref],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "PYTHONPATH": package_root},
        )
        self.assertEqual(done.stderr, "")
        self.assertEqual(
            done.stdout.splitlines(), [f"unreadable artifact: {self.run_ref}"] * 4
        )


class ConsumedEvidenceTests(ValidationCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B", depends_on=["A"])])
        self.claim("A")
        self.result = self.finish("A", "failed")
        self.publish_report(1)

    def forge_report_success(self) -> None:
        tasks = json.loads((self.run_dir / "aggregations/1.json").read_text())["tasks"]
        self.rewrite(
            "aggregations/1.json",
            tasks=[{**entry, "status": "succeeded"} for entry in tasks],
        )

    def test_a_forged_report_cannot_make_a_failed_result_eligible(self) -> None:
        self.forge_report_success()
        self.refuses(
            "invalid aggregation report record",
            self.publish_gate,
            1,
            [gate_task("A", "eligible", self.result), gate_task("B", "ineligible")],
        )

    def test_a_persisted_eligible_entry_for_a_failed_result_is_refused(self) -> None:
        self.publish_gate(
            1, [gate_task("A", "ineligible"), gate_task("B", "ineligible")]
        )
        self.forge_report_success()
        self.rewrite(
            "gates/1.json",
            report_digest=self.stored("aggregations/1.json").digest,
            tasks=[
                gate_task("A", "eligible", self.result),
                gate_task("B", "ineligible"),
            ],
        )
        self.refuses("invalid aggregation report record", self.status)
        self.refuses("invalid aggregation report record", self.claim, "B")

    def test_a_persisted_issue_must_name_a_task(self) -> None:
        issue = {"description": "bad", "affected_task_ids": ["A"]}
        self.publish_gate(
            1,
            [gate_task("A", "ineligible"), gate_task("B", "ineligible")],
            issues=[issue],
        )
        self.rewrite("gates/1.json", issues=[{**issue, "affected_task_ids": []}])
        self.refuses("invalid gate record", self.status)


class HistoricalTransitionTests(ValidationCase):
    """A stored revision that removes a task needs the approval publication demands."""

    def setUp(self) -> None:
        super().setUp()
        self.first = self.start([task("A"), task("B")])[:2]

    def write_revision_2(self, approved: Any, tasks: Any = None, **fields: Any) -> None:
        decision, applicability = approved
        write_json(
            self.run_dir / "workorders/2.json",
            self.revision_record(
                2, decision, applicability, tasks or [task("A")], **fields
            ),
        )

    def write_revision_3(self, approved: Any, tasks: Any) -> None:
        decision, applicability = approved
        write_json(
            self.run_dir / "workorders/3.json",
            self.revision_record(3, decision, applicability, tasks),
        )

    def fresh_process_status(self) -> str:
        code = (
            "import sys\n"
            "from kapisch_core import multi_task\n"
            "from kapisch_core.task_contract import ContractError\n"
            "root, ref = sys.argv[1:3]\n"
            "try:\n"
            "    multi_task.multi_task_status(root, ref, source_root=root)\n"
            "    print('ok')\n"
            "except ContractError as error:\n"
            "    print(error)\n"
        )
        package_root = str(Path(str(task_contract.__file__)).resolve().parent.parent)
        done = subprocess.run(
            [sys.executable, "-c", code, str(self.root), self.run_ref],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "PYTHONPATH": package_root},
        )
        self.assertEqual(done.stderr, "")
        return done.stdout.strip()

    def test_a_removal_with_a_new_approval_is_accepted(self) -> None:
        self.write_revision_2(self.approve("d2"))
        self.assertEqual(self.fresh_process_status(), "ok")

    def test_the_same_removal_without_a_new_approval_is_refused(self) -> None:
        self.write_revision_2(self.first)
        self.assertEqual(
            self.fresh_process_status(), "revision requires a new approval decision"
        )

    def test_a_changed_workorder_identity_is_refused(self) -> None:
        self.write_revision_2(self.first, [task("A"), task("B")], workorder_id="w2")
        self.refuses("WorkOrder identity changed between revisions", self.status)

    def test_a_task_id_that_changes_case_is_refused(self) -> None:
        self.write_revision_2(self.approve("d2"), [task("a"), task("B")])
        self.refuses("duplicate task identity", self.status)

    def test_a_claimed_task_changed_under_a_new_approval_is_refused(self) -> None:
        self.claim("A")
        self.write_revision_2(
            self.approve("d2"),
            [task("A", acceptance_criteria=["changed"]), task("B")],
        )
        self.refuses("claimed task is frozen: A", self.status)

    def test_an_unclaimed_task_changed_after_a_claim_is_accepted(self) -> None:
        self.claim("A")
        self.write_revision_2(
            self.approve("d2"),
            [task("A"), task("B", acceptance_criteria=["changed"])],
        )
        self.assertTrue(self.status())

    def test_a_claimed_task_reintroduced_identically_is_accepted(self) -> None:
        self.claim("A")
        self.write_revision_2(self.approve("d2"), [task("B")])
        self.write_revision_3(self.approve("d3"), [task("A"), task("B")])
        self.assertTrue(self.status())

    def test_a_claimed_task_reintroduced_changed_is_refused(self) -> None:
        self.claim("A")
        self.write_revision_2(self.approve("d2"), [task("B")])
        self.write_revision_3(
            self.approve("d3"), [task("A", acceptance_criteria=["changed"]), task("B")]
        )
        self.refuses("claimed task is frozen: A", self.status)

    def test_a_claimed_task_removed_is_accepted(self) -> None:
        self.claim("A")
        self.write_revision_2(self.approve("d2"), [task("B")])
        self.assertTrue(self.status())


class ClaimGateTests(ValidationCase):
    """B's claim binds gate 1; a newer gate must not hide a lost or changed gate 1."""

    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B", depends_on=["A"])])
        self.claim("A")
        result_a = self.finish("A")
        self.publish_report(1)
        self.publish_gate(
            1, [gate_task("A", "eligible", result_a), gate_task("B", "pending")]
        )
        self.claim("B")
        result_b = self.finish("B")
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                gate_task("A", "eligible", result_a),
                gate_task("B", "eligible", result_b),
            ],
        )
        self.bound = self.stored("tasks/B/claims/1.json").record["gate_ref"]
        self.assertTrue(self.bound.endswith("gates/1.json"))
        self.assertTrue(self.status())

    def test_a_missing_bound_gate_is_refused(self) -> None:
        (self.run_dir / "gates/1.json").unlink()
        self.refuses("invalid claim record: B", self.status)

    def test_a_changed_bound_gate_is_refused(self) -> None:
        self.rewrite("gates/1.json", issues=[{"description": "x", "run_wide": True}])
        self.refuses("invalid claim record: B", self.status)

    def test_a_bound_gate_that_lost_its_report_is_refused(self) -> None:
        self.rewrite("aggregations/1.json", trigger={"text": "changed"})
        self.refuses("invalid claim record: B", self.status)


class ClaimRecordTests(ValidationCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])
        self.claim_record = self.claim("A").record
        self.assertEqual(self.claim_record["attempt_seq"], 1)
        self.original = (self.run_dir / "tasks/A/claims/1.json").read_text()

    def output_ref(self, attempt: Any) -> str:
        return f".kapisch/runs/{self.run_id}/tasks/A/outputs/{attempt}/"

    def test_each_claim_field_is_checked_on_its_own(self) -> None:
        for changes in (
            {"task_id": "B"},
            {"attempt_seq": 2},
            {"attempt_id": 5, "output_ref": self.output_ref(5)},
            {"attempt_id": "nope", "output_ref": self.output_ref("nope")},
            {"output_ref": self.output_ref("other")},
            {"base_commit": 5},
            {"base_commit": "abc"},
            {"base_commit": "g" * 40},
            {"capabilities": {}},
            {
                "capabilities": {
                    name: entry
                    for name, entry in CAPABILITIES.items()
                    if name != "local_execution_only"
                }
            },
            *(
                {"capabilities": {**CAPABILITIES, "local_execution_only": declared}}
                for declared in (
                    "supported",
                    {"status": "unsupported", "reason": "r"},
                    {"status": "supported", "reason": " "},
                    {"status": "supported", "reason": 7},
                    {"status": "supported"},
                )
            ),
        ):
            with self.subTest(changes=changes):
                self.rewrite("tasks/A/claims/1.json", **changes)
                self.refuses(BAD_CLAIM, self.status)
                (self.run_dir / "tasks/A/claims/1.json").write_text(self.original)
        self.assertTrue(self.status())

    def test_claimed_workorder_digest_is_checked_when_recording_a_write(self) -> None:
        decision, applicability = self.approve("d2")
        self.new_revision(
            2, decision, applicability, [task("A"), write_task("W", ["src/"])]
        )
        (self.root / "src").mkdir()
        self.claim("W", "ws-w")
        self.rewrite("tasks/W/claims/1.json", workorder_digest="0" * 64)
        self.refuses(
            "claim binds an unknown WorkOrder", self.finish, "W", workspace_id="ws-w"
        )


class LatestRecordTests(ValidationCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])
        self.claim("A")
        self.result = self.finish("A")
        self.assertEqual(self.result.record["attempt_seq"], 1)

    def test_the_latest_report_is_the_one_checked(self) -> None:
        self.publish_report(1)
        self.publish_report(2)
        self.rewrite("aggregations/2.json", tasks=["x"])
        self.refuses("invalid aggregation report record", self.status)

    def test_the_latest_gate_is_the_one_checked(self) -> None:
        self.publish_report(1)
        self.publish_gate(1, [gate_task("A", "eligible", self.result)])
        self.publish_report(2)
        self.publish_gate(2, [gate_task("A", "eligible", self.result)])
        self.rewrite("gates/2.json", issues="x")
        self.refuses("invalid gate record", self.status)

    def test_only_an_eligible_entry_with_a_result_ref_is_eligible(self) -> None:
        self.publish_report(1)
        pending = {
            **gate_task("A", "pending"),
            "accepted_result_ref": self.result.ref,
            "accepted_result_digest": self.result.digest,
        }
        self.publish_gate(1, [gate_task("A", "pending")])
        decision, applicability = self.approve("d2")
        self.new_revision(
            2, decision, applicability, [task("A"), task("B", depends_on=["A"])]
        )
        self.rewrite("gates/1.json", tasks=[pending])
        self.refuses("invalid gate record", self.claim, "B")
        self.refuses("invalid gate record", self.status)

    def test_a_report_without_a_gate_does_not_complete(self) -> None:
        message = "latest gate does not declare completion"
        self.refuses(message, self.api, "publish_multi_task_outcome")
        self.publish_report(1)
        self.refuses(message, self.api, "publish_multi_task_outcome")


class LayoutTests(ValidationCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])

    def refuses_layout(self) -> None:
        with self.assertRaisesRegex(ContractError, "unexpected entry"):
            self.status()

    def test_stray_directory_at_the_run_root(self) -> None:
        (self.run_dir / "stray").mkdir()
        self.refuses_layout()

    def test_stray_file_where_a_task_directory_belongs(self) -> None:
        (self.run_dir / "tasks").mkdir(exist_ok=True)
        (self.run_dir / "tasks/ghost").write_text("x")
        self.refuses_layout()

    def test_stray_file_named_like_a_task_subdirectory(self) -> None:
        (self.run_dir / "tasks/A").mkdir(parents=True)
        (self.run_dir / "tasks/A/claims").write_text("x")
        self.refuses_layout()

    def test_only_exact_helper_scratch_names_are_ignored(self) -> None:
        scratch = ".1.json.0123456789abcdef01234567.tmp"
        (self.run_dir / "workorders" / scratch).write_text("crash residue")
        self.assertTrue(self.status())
        for name in ("..0123456789abcdef01234567.tmp", ".1.json.abc.tmp"):
            with self.subTest(name=name):
                path = self.run_dir / "workorders" / name
                path.write_text("x")
                self.refuses_layout()
                path.unlink()

    def test_slot_names_are_canonical_decimal_json(self) -> None:
        for name in ("abc.json", "1.txt", "1", "0.json", "01.json", "٣.json"):
            with self.subTest(name=name):
                path = self.run_dir / "aggregations" / name
                path.parent.mkdir(exist_ok=True)
                path.write_text("{}")
                self.refuses_layout()
                path.unlink()

    def test_a_dangling_outcome_symlink_still_closes_the_run(self) -> None:
        (self.run_dir / "outcome.json").symlink_to(self.scratch / "nowhere")
        self.refuses("Run is closed by an Outcome", self.new_decision, "d9")


if __name__ == "__main__":
    unittest.main()
