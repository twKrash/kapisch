from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class PackageTests(unittest.TestCase):
    def test_installed_console_matches_module_cli(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            wheelhouse = root / "wheelhouse"
            wheelhouse.mkdir()
            source = root / "core"
            shutil.copytree(
                ROOT / "core",
                source,
                ignore=shutil.ignore_patterns("build", "*.egg-info"),
            )
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "wheel",
                    str(source),
                    "--no-deps",
                    "--wheel-dir",
                    str(wheelhouse),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertFalse((ROOT / "core" / "build").exists())
            self.assertEqual(list((ROOT / "core").glob("*.egg-info")), [])
            venv = root / "venv"
            subprocess.run(
                [sys.executable, "-m", "venv", str(venv)],
                check=True,
                capture_output=True,
                text=True,
            )
            python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            subprocess.run(
                [
                    str(python),
                    "-m",
                    "pip",
                    "install",
                    "--no-index",
                    "--no-deps",
                    str(next(wheelhouse.glob("*.whl"))),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            executable = venv / (
                "Scripts/kapisch-validate.exe"
                if os.name == "nt"
                else "bin/kapisch-validate"
            )
            runtime_env = os.environ.copy()
            runtime_env.pop("PYTHONPATH", None)
            runtime_env.pop("PYTHONHOME", None)
            probe = subprocess.run(
                [
                    str(python),
                    "-c",
                    "import kapisch_core.cli; print(kapisch_core.cli.__file__)",
                ],
                check=True,
                capture_output=True,
                text=True,
                cwd=root,
                env=runtime_env,
            )
            self.assertTrue(
                Path(probe.stdout.strip()).resolve().is_relative_to(venv.resolve())
            )
            for command in (
                [str(python), "-m", "kapisch_core.cli", "--help"],
                [str(executable), "--help"],
            ):
                result = subprocess.run(
                    command,
                    check=True,
                    capture_output=True,
                    text=True,
                    cwd=root,
                    env=runtime_env,
                )
                self.assertIn("--repo", result.stdout)

            repo = root / "repo"
            repo.mkdir()
            commands = (
                [
                    str(python),
                    "-m",
                    "kapisch_core.cli",
                    "--repo",
                    str(repo),
                    "--run",
                    "missing",
                ],
                [str(executable), "--repo", str(repo), "--run", "missing"],
            )
            results = [
                subprocess.run(
                    command, capture_output=True, text=True, cwd=root, env=runtime_env
                )
                for command in commands
            ]
            self.assertEqual([result.returncode for result in results], [1, 1])
            self.assertEqual(results[0].stdout, results[1].stdout)

    def test_task_first_decision_guidance(self) -> None:
        import json
        import re

        from kapisch_core._task_artifacts import ContractError
        from kapisch_core._task_authority import (
            _APPLICABILITY_BINDING_FIELDS,
            _APPLICABILITY_CONTROL_FIELDS,
            _APPLICABILITY_DIAGNOSTICS,
            _APPLICABILITY_RESULTS,
            _ORIGINAL_GOVERNING_INPUTS,
        )
        from kapisch_core._task_decisions import (
            _DECISION_OUTSIDE_RUN,
            _DECISION_RUN_MISMATCH,
            _MISSING_DECISION,
        )
        from kapisch_core._task_roots import _INVALID_ROOT_MAPPING
        from kapisch_core._task_supersession import (
            _SUPERSEDES_FIELDS,
            _SUPERSEDES_OUTSIDE_RUN,
            _SUPERSESSION_DIAGNOSTICS,
        )
        from kapisch_core.task_contract import _INVALID_RUN_IDENTITY

        text = (ROOT / "core/contracts/task-first.md").read_text()
        headings = set(re.findall(r"^#{2,3} (.+)$", text, re.MULTILINE))
        self.assertTrue(
            {
                "Run-local decisions, reassessment, and supersession",
                "Retention of Run history",
                "Machine-checkable decision contract",
            }
            <= headings
        )
        blocks = re.findall(
            r"<!-- ws2-decision-contract -->\s*```json\n(.*?)\n```\s*"
            r"<!-- /ws2-decision-contract -->",
            text,
            re.DOTALL,
        )
        self.assertEqual(len(blocks), 1)
        contract = json.loads(blocks[0])
        self.assertEqual(
            contract["run_identity"],
            {
                "format": "canonical lowercase UUIDv4",
                "producer": "coordinator",
                "creation": "exclusive Run directory via create_run",
            },
        )
        self.assertEqual(
            contract["roots"],
            {"state_root": "primary checkout", "source_root": "Git checkout"},
        )
        self.assertEqual(contract["human_decision"]["run_id_required"], True)
        self.assertEqual(
            contract["applicability"],
            {
                "results": sorted(_APPLICABILITY_RESULTS),
                "binding_fields": list(_APPLICABILITY_BINDING_FIELDS),
                "optional_fields": [_ORIGINAL_GOVERNING_INPUTS],
                "required_fields": list(_APPLICABILITY_CONTROL_FIELDS),
            },
        )
        self.assertEqual(
            contract["supersedes"]["entry_fields"], sorted(_SUPERSEDES_FIELDS)
        )
        self.assertEqual(contract["error_classes"], [ContractError.__name__])
        self.assertEqual(
            contract["diagnostics"],
            {
                **_APPLICABILITY_DIAGNOSTICS,
                **_SUPERSESSION_DIAGNOSTICS,
                "missing_decision": _MISSING_DECISION,
                "invalid_run_identity": _INVALID_RUN_IDENTITY,
                "decision_outside_run": _DECISION_OUTSIDE_RUN,
                "supersedes_outside_run": _SUPERSEDES_OUTSIDE_RUN,
                "decision_run_mismatch": _DECISION_RUN_MISMATCH,
                "invalid_root_mapping": _INVALID_ROOT_MAPPING,
            },
        )

    def test_ws4_multi_task_contract_block(self) -> None:
        import json
        import re

        text = (ROOT / "core/contracts/task-first.md").read_text()
        blocks = re.findall(
            r"<!-- ws4-multi-task-contract -->\s*```json\n(.*?)\n```\s*"
            r"<!-- /ws4-multi-task-contract -->",
            text,
            re.DOTALL,
        )
        self.assertEqual(len(blocks), 1)
        contract = json.loads(blocks[0])
        self.assertEqual(set(contract), {"envelope", "records", "enums", "diagnostics"})
        # Each task adds the comparison for the constants it creates (V2R-020).
        from kapisch_core import _multi_task_attempt_view as attempt_view
        from kapisch_core import _multi_task_attempts as attempts
        from kapisch_core import _multi_task_carry_forward as carry_forward
        from kapisch_core import _multi_task_effects as effects
        from kapisch_core import _multi_task_execution as execution
        from kapisch_core import _multi_task_outputs as outputs
        from kapisch_core import _multi_task_records as records
        from kapisch_core import _multi_task_review_flow as review_flow
        from kapisch_core import _multi_task_review_gate as review_gate
        from kapisch_core import _multi_task_reviews as review_slots
        from kapisch_core import _multi_task_schema as schema
        from kapisch_core import _multi_task_snapshot as snapshot
        from kapisch_core import _multi_task_status as status
        from kapisch_core import _multi_task_store as store
        from kapisch_core import _review_decisions as review_decisions
        from kapisch_core import _task_authority as authority
        from kapisch_core import multi_task, review_report

        self.assertEqual(
            contract["envelope"],
            {"fields": sorted(records._ENVELOPE_FIELDS), "format": records.FORMAT},
        )
        self.assertEqual(
            contract["enums"],
            {
                "result_status": sorted(attempts.RESULT_STATUSES),
                "report_status": sorted(attempt_view.REPORT_STATUSES),
                "gate_eligibility": sorted(snapshot._ELIGIBILITIES),
                "scope_result": sorted(schema.SCOPE_RESULTS),
                "repository_mode": sorted(schema.REPOSITORY_MODES),
            },
        )
        modules = {
            "attempts": attempts,
            "carry_forward": carry_forward,
            "effects": effects,
            "records": records,
            "schema": schema,
            "snapshot": snapshot,
            "store": store,
            "status": status,
            "outputs": outputs,
            "execution": execution,
            "authority": authority,
            "review_decisions": review_decisions,
            "review_flow": review_flow,
            "review_gate": review_gate,
            "review_report": review_report,
            "review_slots": review_slots,
        }
        self.assertEqual(
            contract["diagnostics"],
            {
                label: {
                    name.lower(): value
                    for name, value in vars(module).items()
                    if name.isupper()
                    and not name.startswith("_")
                    and isinstance(value, str)
                    and name not in ("FORMAT", "REVIEW_REPORT_VERSION")
                }
                for label, module in sorted(modules.items())
            },
        )
        self.assertEqual(
            contract["records"],
            {
                "run.json": "create_multi_task_run",
                "decisions/<decision_id>.json": "publish_multi_task_decision",
                "applicability/<n>.json": "publish_multi_task_applicability",
                "workorders/<n>.json": "publish_workorder_revision",
                "tasks/<task_id>/claims/1.json": "claim_task",
                "tasks/<task_id>/claims/<n>.json (n > 1)": "retry_task",
                "tasks/<task_id>/results/<n>.json": "record_attempt_result",
                "tasks/<task_id>/observations/<n>/<k>.json": (
                    "record_effect_observation"
                ),
                "aggregations/<n>.json": "record_aggregation",
                "gates/<n>.json": "record_gate",
                "reviews/<n>.json": "record_review_report",
                "outcome.json": "publish_multi_task_outcome",
            },
        )
        for producer in contract["records"].values():
            self.assertIn(producer, multi_task.__all__)
            self.assertTrue(callable(getattr(multi_task, producer)))
        # The documented decision scope is text a publisher accepts as written.
        examples = re.findall(
            r"<!-- review-scope-example -->\s*```json\n(.*?)\n```", text, re.DOTALL
        )
        self.assertEqual(len(examples), 1)
        review_decisions.review_decision_scope(
            {"decision_type": "review_remediation", "scope": examples[0]}
        )


if __name__ == "__main__":
    unittest.main()
