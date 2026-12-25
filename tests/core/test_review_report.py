"""The portable ``review_report/1`` contract."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from kapisch_core._multi_task_store import Stored
from kapisch_core._task_artifacts import ContractError
from kapisch_core.review_report import (
    REVIEW_LENSES,
    review_report_bytes,
    validate_review_report,
)
from review_report_fixtures import (
    artifact_target,
    attempt_target,
    fake_report,
    finding,
    revision_target,
)

_RUN = "0f6b7a52-3c1d-4e8a-9b2f-5d6c7e8f9a0b"


def _result(ref: str | None = None) -> Stored:
    return Stored(
        ref or f".kapisch/runs/{_RUN}/tasks/implement/results/1.json",
        "f" * 64,
        {"task_id": "implement"},
    )


class _Cases(unittest.TestCase):
    def refused(self, report: Any, message: str) -> None:
        for entry in (validate_review_report, review_report_bytes):
            with self.assertRaises(ContractError) as caught:
                entry(report)
            self.assertEqual(str(caught.exception), message)


class TargetTests(_Cases):
    def test_git_target_cannot_omit_the_digest(self) -> None:
        target = revision_target() | {"working_tree_digest": None}
        self.refused(fake_report(target), "invalid review target")

    def test_revision_requires_no_run_or_checkout(self) -> None:
        self.assertIsNone(validate_review_report(fake_report(revision_target())))

    def test_document_collection_needs_no_git_state(self) -> None:
        report = fake_report(artifact_target())
        self.assertNotIn("revision", report["target"])
        self.assertIsNone(validate_review_report(report))

    def test_attempt_target_allows_null_revision(self) -> None:
        target = attempt_target(_result(), "a" * 64)
        self.assertIsNone(validate_review_report(fake_report(target)))
        target["revision"] = None
        self.assertIsNone(validate_review_report(fake_report(target)))

    def test_bytes_match_task_first_encoding_and_own_input(self) -> None:
        report = fake_report(artifact_target())
        encoded = json.dumps(
            report, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        actual = review_report_bytes(report)
        report["lenses"][0]["criteria"].append("later mutation")
        self.assertEqual(actual, (encoded + "\n").encode("utf-8"))
        self.assertNotEqual(review_report_bytes(report), actual)

    def test_attempt_target_requires_matching_task_in_result_path(self) -> None:
        base = f".kapisch/runs/{_RUN}/tasks"
        for ref in (
            f"{base}/other/results/1.json",
            f"{base}/implement/results/01.json",
            f"{base}/implement/results/0.json",
            f"{base}/implement/claims/1.json",
            f".kapisch/runs/{_RUN.upper()}/tasks/implement/results/1.json",
            f"{base}/implement/results/1.json\n",
        ):
            with self.subTest(ref=ref):
                target = attempt_target(_result(ref), "a" * 40)
                self.refused(fake_report(target), "invalid review target")

    def test_rejects_invalid_revision_width_digest_and_utf8(self) -> None:
        for key, value in (
            ("base", "a" * 41),
            ("base", "a" * 64),
            ("head", "B" * 40),
            ("head", None),
            ("working_tree_digest", "sha256:" + "c" * 64),
            ("working_tree_digest", "c" * 63),
            ("extra", "x"),
        ):
            with self.subTest(key=key, value=value):
                report = fake_report(revision_target() | {key: value})
                self.refused(report, "invalid review target")
        target = artifact_target()
        target["artifacts"][0]["ref"] = "\ud800"
        self.refused(fake_report(target), "invalid review target")
        self.refused(fake_report({"kind": ["revision"]}), "invalid review target")

    def test_rejects_malformed_and_duplicate_artifact_identities(self) -> None:
        item = artifact_target()["artifacts"][0]
        other = item | {"digest": "0" * 64}
        for artifacts, sources in (
            ([], []),
            ([item, item], []),
            ([item], [item, item]),
            ([item], [other]),
            ([item | {"version": " "}], []),
            ([item | {"url": "x"}], []),
            ("docs/plan.md", []),
        ):
            with self.subTest(artifacts=artifacts, sources=sources):
                target = {
                    "kind": "artifacts",
                    "artifacts": artifacts,
                    "governing_sources": sources,
                }
                self.refused(fake_report(target), "invalid review target")

    def test_rejects_missing_unknown_and_wrong_version_fields(self) -> None:
        report = fake_report(artifact_target())
        for key in report:
            with self.subTest(missing=key):
                partial = {k: v for k, v in report.items() if k != key}
                self.refused(partial, "invalid review report")
        self.refused(report | {"run_id": _RUN}, "invalid review report")
        self.refused(
            report | {"version": "review_report/2"},
            "unsupported review report version",
        )

    def test_rejects_duplicate_nested_keys_and_non_json_values(self) -> None:
        class Twice(dict):
            def items(self):
                return [*super().items(), *super().items()]

        report = fake_report(artifact_target())
        for bad in (
            None,
            [],
            report | {"target": Twice(artifact_target())},
            report | {"limitations": [float("nan")]},
            report | {"limitations": {"a"}},
        ):
            with self.subTest(bad=bad):
                self.refused(bad, "invalid review report")


class StandaloneTests(_Cases):
    def test_advisory_and_standalone_fake_without_execution_authority(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            previous = os.getcwd()
            os.chdir(directory)
            try:
                for target in (revision_target(), artifact_target()):
                    report = fake_report(target)
                    validate_review_report(report)
                    for key in ("approved", "gate", "run_id"):
                        self.assertNotIn(key, report)
                self.assertEqual(list(Path(directory).iterdir()), [])
            finally:
                os.chdir(previous)


class SemanticTests(_Cases):
    def test_exact_eight_lenses_reject_methods_and_duplicates(self) -> None:
        self.assertEqual(
            REVIEW_LENSES,
            {
                "intent_requirements",
                "research_documentation",
                "architecture_contracts",
                "decision_readiness",
                "code_quality",
                "security_privacy",
                "testing_verification",
                "operations_deployment",
            },
        )
        report = fake_report(artifact_target())
        entry = report["lenses"][0]
        for lenses in (
            [],
            [entry, entry],
            [entry | {"lens": "concurrency"}],
            [entry | {"lens": ["code_quality"]}],
            [entry | {"verdict": "approved"}],
            [entry | {"verdict": []}],
            [entry | {"criteria": []}],
            [entry | {"criteria": [" "]}],
            [entry | {"evidence": "seen"}],
            [entry | {"effective_verdict": "pass"}],
            entry,
        ):
            with self.subTest(lenses=lenses):
                self.refused(report | {"lenses": lenses}, "invalid review lens")

    def test_conclusive_verdict_requires_evidence(self) -> None:
        for verdict in ("pass", "fail"):
            report = fake_report(artifact_target(), verdict=verdict)
            report["lenses"][0]["evidence"] = []
            self.refused(report, "invalid review lens")

    def test_inconclusive_names_missing_verification(self) -> None:
        report = fake_report(artifact_target(), verdict="inconclusive")
        report["lenses"][0]["evidence"] = []
        self.refused(report, "invalid review lens")
        for key in ("verification_omitted", "limitations"):
            self.assertIsNone(validate_review_report(report | {key: ["not run"]}))

    def test_finding_id_and_lens_membership_are_exact(self) -> None:
        report = fake_report(artifact_target(), verdict="fail")
        for findings in (
            [finding(), finding()],
            [finding("-1")],
            [finding(lens="code_quality")],
            [finding() | {"lens": ["testing_verification"]}],
            [finding() | {"disposition": "accepted"}],
            finding(),
        ):
            with self.subTest(findings=findings):
                self.refused(report | {"findings": findings}, "invalid review finding")

    def test_every_severity_blocking_combination(self) -> None:
        report = fake_report(artifact_target(), verdict="fail")
        legal = {("P0", True), ("P1", True), ("P2", True), ("P2", False), ("P3", False)}
        for severity in ("P0", "P1", "P2", "P3", "P4"):
            for blocking in (True, False, 1, 0, None):
                report["findings"] = [finding(severity=severity, blocking=blocking)]
                with self.subTest(severity=severity, blocking=blocking):
                    if type(blocking) is bool and (severity, blocking) in legal:
                        self.assertIsNone(validate_review_report(report))
                    else:
                        self.refused(report, "invalid review finding")

    def test_restriction_confidence_and_provenance_are_closed(self) -> None:
        report = fake_report(artifact_target(), verdict="fail")
        for restriction in ("none", "normative", "security"):
            report["findings"] = [finding(restriction=restriction)]
            self.assertIsNone(validate_review_report(report))
        for key, value in (
            ("restriction", "legal"),
            ("confidence", "certain"),
            ("location", " "),
            ("trigger", None),
            ("impact", ""),
            ("required_fix", 1),
            ("required_regression_coverage", ""),
            ("evidence", []),
        ):
            with self.subTest(key=key, value=value):
                report["findings"] = [finding() | {key: value}]
                self.refused(report, "invalid review finding")
        report["findings"] = []
        provenance = report["provenance"]
        for read_only in ("enforced", "instructed", "unavailable"):
            report["provenance"] = provenance | {"read_only": read_only}
            self.assertIsNone(validate_review_report(report))
        for bad in (
            provenance | {"reviewer_role": "owner"},
            provenance | {"independent_context": 1},
            provenance | {"read_only": True},
            provenance | {"session": "s1"},
            None,
        ):
            with self.subTest(provenance=bad):
                report["provenance"] = bad
                self.refused(report, "invalid review provenance")

    def test_non_independent_review_is_valid_evidence(self) -> None:
        report = fake_report(artifact_target(), independent=False)
        self.assertIsNone(validate_review_report(report))
        self.assertIs(report["provenance"]["independent_context"], False)

    def test_blocking_finding_cannot_coexist_with_pass(self) -> None:
        report = fake_report(revision_target())
        report["findings"] = [finding()]
        self.refused(report, "inconsistent review verdict")
        report["findings"] = [finding(blocking=False)]
        self.assertIsNone(validate_review_report(report))

    def test_blocking_finding_is_judged_per_lens(self) -> None:
        report = fake_report(revision_target(), verdict="fail")
        other = fake_report(revision_target(), lens="code_quality")
        report["lenses"] += other["lenses"]
        report["findings"] = [finding()]
        self.assertIsNone(validate_review_report(report))
        report["findings"] = [finding(lens="code_quality")]
        self.refused(report, "inconsistent review verdict")

    def test_failure_without_blockers_is_preserved(self) -> None:
        report = fake_report(revision_target(), verdict="fail")
        self.assertIn(b'"verdict":"fail"', review_report_bytes(report))

    def test_no_effective_verdict_or_human_approval_fields(self) -> None:
        for key in ("approved", "ready", "decision", "effective_verdict", "timestamp"):
            with self.subTest(key=key):
                report = fake_report(artifact_target()) | {key: True}
                self.refused(report, "invalid review report")

    def test_report_texts_are_checked(self) -> None:
        report = fake_report(artifact_target())
        for key in (
            "unresolved_issues",
            "escalation",
            "verification_done",
            "verification_omitted",
            "limitations",
        ):
            for bad in ("none", [" "], [1], ["\ud800"]):
                with self.subTest(key=key, bad=bad):
                    self.refused(report | {key: bad}, "invalid review report")
        self.refused(report | {"recommendation": " "}, "invalid review report")


if __name__ == "__main__":
    unittest.main()
