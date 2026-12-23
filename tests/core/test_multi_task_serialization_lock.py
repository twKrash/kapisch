"""Caller-owned inputs are serialized before the Run lock, so a mapping callback
that reads status cannot reenter the lock and block."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from effect_fixtures import EffectCase
from kapisch_core import multi_task
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import MultiTaskCase, gate_task, task, write_json

SCRIPT = """
import json, sys
from kapisch_core import multi_task

root, run_ref, operation, payload_path = sys.argv[1:5]
with open(payload_path, encoding="utf-8") as handle:
    payload = json.load(handle)


called = []


class Reentrant(dict):
    def items(self):
        multi_task.multi_task_status(root, run_ref, source_root=root)
        called.append("called")
        return super().items()


class Finalizing(dict):
    def __del__(self):
        multi_task.multi_task_status(root, run_ref, source_root=root)
        called.append("finalized")


if operation == "gate":
    multi_task.record_gate(root, run_ref, Reentrant(payload), source_root=root)
elif operation == "report":
    multi_task.record_aggregation(
        root, run_ref, Reentrant(payload), source_root=root
    )
elif operation == "decision":
    multi_task.publish_multi_task_decision(
        root, run_ref, Reentrant(payload), source_root=root
    )
elif operation == "decision-finalizer":
    multi_task.publish_multi_task_decision(
        root, run_ref, Finalizing(payload), source_root=root
    )
elif operation == "applicability-finalizer":
    multi_task.publish_multi_task_applicability(
        root, run_ref, Finalizing(payload), source_root=root
    )
elif operation == "workorder-finalizer":
    multi_task.publish_workorder_revision(
        root, run_ref, Finalizing(payload), source_root=root
    )
elif operation == "applicability":
    multi_task.publish_multi_task_applicability(
        root, run_ref, Reentrant(payload), source_root=root
    )
elif operation == "workorder":
    multi_task.publish_workorder_revision(
        root, run_ref, Reentrant(payload), source_root=root
    )
elif operation == "observation":
    multi_task.record_effect_observation(
        root, run_ref, Reentrant(payload), source_root=root
    )
else:
    multi_task.record_attempt_result(
        root,
        run_ref,
        "A",
        Reentrant(payload["report"]),
        source_root=root,
        workspace_id="ws-1",
        claim_ref=payload["claim_ref"],
        claim_digest=payload["claim_digest"],
    )
print(json.dumps(called))
"""


class SerializationLockTests(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])
        self.claim("A")
        self.result = self.finish("A")
        self.report = self.publish_report(1)

    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.run_dir)): path.read_bytes()
            for path in self.run_dir.rglob("*")
            if path.is_file()
        }

    def run_operation(self, operation: str, payload: dict[str, Any]) -> list[str]:
        path = self.scratch / f"{operation}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        package_root = str(Path(str(multi_task.__file__)).resolve().parent.parent)
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                SCRIPT,
                str(self.root),
                self.run_ref,
                operation,
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **os.environ,
                "PYTHONPATH": package_root,
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def runs_without_blocking(self, operation: str, payload: dict[str, Any]) -> None:
        self.assertEqual(self.run_operation(operation, payload), ["called"])

    def test_gate_serialization_can_read_status(self) -> None:
        gate = {
            "report_ref": self.report.ref,
            "report_digest": self.report.digest,
            "tasks": [gate_task("A", "eligible", self.result)],
            "issues": [],
        }
        self.runs_without_blocking("gate", gate)
        written = self.stored("gates/1.json")
        self.assertEqual(written.record["report_ref"], self.report.ref)

    def test_aggregation_serialization_can_read_status(self) -> None:
        self.runs_without_blocking("report", {**self.report.record, "sequence": 2})
        self.assertEqual(self.stored("aggregations/2.json").record["sequence"], 2)

    def test_authority_serialization_can_read_status(self) -> None:
        for operation, relative in (
            ("decision", "decisions/d1.json"),
            ("applicability", "applicability/1.json"),
            ("workorder", "workorders/1.json"),
        ):
            with self.subTest(operation=operation):
                self.runs_without_blocking(operation, self.stored(relative).record)

    def test_authority_finalizers_run_after_lock_release(self) -> None:
        for operation, relative in (
            ("decision-finalizer", "decisions/d1.json"),
            ("applicability-finalizer", "applicability/1.json"),
            ("workorder-finalizer", "workorders/1.json"),
        ):
            with self.subTest(operation=operation):
                self.assertEqual(
                    self.run_operation(operation, self.stored(relative).record),
                    ["finalized"],
                )

    def test_authority_mutation_after_conversion_is_not_published(self) -> None:
        class Mutating(dict):
            def items(self) -> Any:
                items = list(super().items())

                def iterator():
                    yield from items
                    self["injected"] = 1

                return iterator()

        self.api(
            "publish_multi_task_decision",
            Mutating(self.decision_record("d2")),
        )
        decision = self.stored("decisions/d2.json")
        self.assertNotIn("injected", decision.record)
        self.api(
            "publish_multi_task_applicability",
            Mutating(self.applicability_record(decision)),
        )
        applicability = self.stored("applicability/2.json")
        self.assertNotIn("injected", applicability.record)
        self.api(
            "publish_workorder_revision",
            Mutating(self.revision_record(2, decision, applicability, [task("A")])),
        )
        self.assertNotIn("injected", self.stored("workorders/2.json").record)

    def test_raising_callbacks_keep_refusal_order(self) -> None:
        class Raising(dict):
            def items(self):
                raise RuntimeError("caller callback failed")

        gate = {
            "report_ref": self.report.ref,
            "report_digest": self.report.digest,
            "tasks": [gate_task("A", "eligible", self.result)],
            "issues": [],
        }
        result = {"status": "failed", "worker_invoked": True, "reason": "fixture"}
        payloads = {
            "record_aggregation": self.report.record,
            "record_gate": gate,
            "record_attempt_result": result,
            "publish_multi_task_decision": self.stored("decisions/d1.json").record,
            "publish_multi_task_applicability": self.stored(
                "applicability/1.json"
            ).record,
            "publish_workorder_revision": self.stored("workorders/1.json").record,
        }
        calls = (
            (
                "record_aggregation",
                lambda r: self.api("record_aggregation", Raising(r)),
            ),
            ("record_gate", lambda r: self.api("record_gate", Raising(r))),
            (
                "record_attempt_result",
                lambda r: self.api(
                    "record_attempt_result",
                    "A",
                    Raising(r),
                    workspace_id="ws-1",
                    claim_ref="x",
                    claim_digest="y",
                ),
            ),
            (
                "publish_multi_task_decision",
                lambda r: self.api("publish_multi_task_decision", Raising(r)),
            ),
            (
                "publish_multi_task_applicability",
                lambda r: self.api("publish_multi_task_applicability", Raising(r)),
            ),
            (
                "publish_workorder_revision",
                lambda r: self.api("publish_workorder_revision", Raising(r)),
            ),
        )
        for name, call in calls:
            with self.subTest(name=name, state="open"):
                before = self.files()
                with self.assertRaisesRegex(
                    ContractError, "^could not serialize record$"
                ):
                    call(dict(payloads[name]))
                self.assertEqual(self.files(), before)
        write_json(self.run_dir / "outcome.json", {})
        for name, call in calls:
            with self.subTest(name=name, state="closed"):
                before = self.files()
                with self.assertRaisesRegex(
                    ContractError, "^Run is closed by an Outcome$"
                ):
                    call(dict(payloads[name]))
                self.assertEqual(self.files(), before)

    def test_conversion_failures_keep_refusal_order(self) -> None:
        class RaisingObject:
            @property
            def __class__(self) -> type:
                raise RuntimeError("caller type inspection failed")

            @__class__.setter
            def __class__(self, value: type) -> None:
                raise RuntimeError("caller type inspection failed")

        class DomainFailure(dict):
            def items(self):
                raise ContractError("specific callback error")

        gate = {
            "report_ref": self.report.ref,
            "report_digest": self.report.digest,
            "tasks": [gate_task("A", "eligible", self.result)],
            "issues": [],
        }
        result = {"status": "failed", "worker_invoked": True, "reason": "fixture"}
        payloads = {
            "record_aggregation": self.report.record,
            "record_gate": gate,
            "record_attempt_result": result,
            "publish_multi_task_decision": self.stored("decisions/d1.json").record,
            "publish_multi_task_applicability": self.stored(
                "applicability/1.json"
            ).record,
            "publish_workorder_revision": self.stored("workorders/1.json").record,
        }

        def calls(make: Any) -> tuple[tuple[str, Any], ...]:
            return (
                (
                    "record_aggregation",
                    lambda: self.api("record_aggregation", make(self.report.record)),
                ),
                ("record_gate", lambda: self.api("record_gate", make(gate))),
                (
                    "record_attempt_result",
                    lambda: self.api(
                        "record_attempt_result",
                        "A",
                        make(result),
                        workspace_id="ws-1",
                        claim_ref="x",
                        claim_digest="y",
                    ),
                ),
                (
                    "publish_multi_task_decision",
                    lambda: self.api(
                        "publish_multi_task_decision",
                        make(payloads["publish_multi_task_decision"]),
                    ),
                ),
                (
                    "publish_multi_task_applicability",
                    lambda: self.api(
                        "publish_multi_task_applicability",
                        make(payloads["publish_multi_task_applicability"]),
                    ),
                ),
                (
                    "publish_workorder_revision",
                    lambda: self.api(
                        "publish_workorder_revision",
                        make(payloads["publish_workorder_revision"]),
                    ),
                ),
            )

        cases = (
            (
                "type-inspection",
                lambda payload: RaisingObject(),
                "could not serialize record",
            ),
            (
                "domain-error",
                DomainFailure,
                "specific callback error",
            ),
        )
        for label, make, message in cases:
            for name, call in calls(make):
                with self.subTest(case=label, name=name, state="open"):
                    before = self.files()
                    with self.assertRaisesRegex(ContractError, f"^{message}$"):
                        call()
                    self.assertEqual(self.files(), before)
        write_json(self.run_dir / "outcome.json", {})
        for label, make, message in cases:
            for name, call in calls(make):
                with self.subTest(case=label, name=name, state="closed"):
                    before = self.files()
                    with self.assertRaisesRegex(
                        ContractError, "^Run is closed by an Outcome$"
                    ):
                        call()
                    self.assertEqual(self.files(), before)


class ObservationSerializationLockTests(EffectCase):
    """The observation producer owns its input like every other producer."""

    def setUp(self) -> None:
        super().setUp()
        self.record = self.observation_record(self.report())

    def test_serialization_can_read_status(self) -> None:
        self.assertEqual(
            SerializationLockTests.run_operation(self, "observation", self.record),
            ["called"],
        )
        written = self.stored("tasks/A/observations/1/1.json")
        self.assertEqual(written.record, self.record)

    def test_mutation_and_overridden_equality_are_not_published(self) -> None:
        class AnyText(str):
            def __eq__(self, other: object) -> bool:
                return True

            __hash__ = str.__hash__

        before = self.files()
        with self.assertRaisesRegex(ContractError, "^observation does not name"):
            self.api(
                "record_effect_observation",
                {**self.record, "result_digest": AnyText("0" * 64)},
            )
        self.assertEqual(self.files(), before)

        class Mutating(dict):
            def items(self) -> Any:
                items = list(super().items())
                self["injected"] = 1
                return items

        self.api("record_effect_observation", Mutating(self.record))
        written = self.stored("tasks/A/observations/1/1.json")
        self.assertEqual(written.record, self.record)

    def test_a_failed_conversion_keeps_the_refusal_order(self) -> None:
        class Raising(dict):
            def items(self) -> Any:
                raise RuntimeError("caller callback failed")

        for state, message in (
            ("open", "^could not serialize record$"),
            ("closed", "^Run is closed by an Outcome$"),
        ):
            with self.subTest(state=state):
                if state == "closed":
                    write_json(self.run_dir / "outcome.json", {})
                before = self.files()
                with self.assertRaisesRegex(ContractError, message):
                    self.api("record_effect_observation", Raising(self.record))
                self.assertEqual(self.files(), before)


class ResultSerializationLockTests(MultiTaskCase):
    def test_result_report_serialization_can_read_status(self) -> None:
        self.start([task("A")])
        claim = self.claim("A")
        payload = {
            "report": {"status": "failed", "worker_invoked": True, "reason": "fixture"},
            "claim_ref": claim.ref,
            "claim_digest": claim.digest,
        }
        path = self.scratch / "result.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        package_root = str(Path(str(multi_task.__file__)).resolve().parent.parent)
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                SCRIPT,
                str(self.root),
                self.run_ref,
                "result",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **os.environ,
                "PYTHONPATH": package_root,
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            self.stored("tasks/A/results/1.json").record["status"], "failed"
        )


if __name__ == "__main__":
    unittest.main()
