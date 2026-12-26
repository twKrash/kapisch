"""The four human review decisions and the per-lens disposition."""

from __future__ import annotations

import dataclasses
import json
import unittest
from typing import Any

from kapisch_core import multi_task
from kapisch_core._multi_task_records import open_run
from kapisch_core._multi_task_review_gate import check_lens_disposition
from kapisch_core._multi_task_snapshot import load_snapshot
from kapisch_core._review_decisions import validate_review_decision_shape
from kapisch_core._task_artifacts import ContractError
from multi_task_fixtures import write_json
from multi_task_review_fixtures import ReviewCase, binding, requirement
from review_report_fixtures import finding, revision_target

LENS = "testing_verification"
INVALID = "^invalid review decision$"


class DecisionCase(ReviewCase):
    def setUp(self) -> None:
        super().setUp()
        self.result = self.reviewed_result()

    def failing(self, *findings: dict[str, Any], **fields: Any) -> Any:
        return self.review(
            self.result, verdict="fail", findings=list(findings), **fields
        )

    def check(
        self,
        review: Any,
        *,
        exceptions: str = "none",
        superseded: set[str] | None = None,
        failed: Any = None,
        **cited: Any,
    ) -> None:
        """Evaluate a citation of ``review`` against the persisted decisions."""
        run = open_run(self.root, self.run_ref, self.root)
        check_lens_disposition(
            {"lens": LENS, "report": binding(review), **cited},
            review,
            requirement(LENS, exceptions=exceptions),
            load_snapshot(run).history.decisions,
            superseded or set(),
            failed_report=failed,
        )

    def refuses(self, review: Any, message: str, **kwargs: Any) -> None:
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            self.check(review, **kwargs)


class ShapeTests(DecisionCase):
    def scope(self, review: Any, **extra: Any) -> str:
        """The canonical scope text, built without the production helper."""
        scope = {
            "task_id": "a",
            "result": binding(self.result),
            "lens": LENS,
            **extra,
        }
        return json.dumps(scope, sort_keys=True, separators=(",", ":"))

    def test_four_review_decision_variants_have_exact_scopes(self) -> None:
        failed = self.failing(finding("F1"), finding("F2"))
        passed = self.review(self.result)
        cases: list[tuple[str, Any, dict[str, Any], dict[str, Any]]] = [
            ("review_remediation", failed, {}, {}),
            (
                "review_exception",
                failed,
                {"finding_ids": ["F2", "F1"]},
                {"finding_ids": ["F1", "F2"]},
            ),
            (
                "review_override",
                passed,
                {"failed_report": failed, "reason": "re-run confirmed"},
                {"failed_report": binding(failed), "reason": "re-run confirmed"},
            ),
            (
                "review_dispute",
                failed,
                {"finding_ids": ["F1"], "reason": "reviewer misread"},
                {"finding_ids": ["F1"], "reason": "reviewer misread"},
            ),
        ]
        for number, (kind, report, arguments, expected) in enumerate(cases):
            with self.subTest(kind=kind):
                decision = self.direction(f"r{number}", kind, report, LENS, **arguments)
                self.assertEqual(decision.record["answer"], "authorize")
                self.assertEqual(
                    decision.record["subject"],
                    f"review report {report.ref} sha256:{report.digest}",
                )
                self.assertEqual(
                    decision.record["scope"], self.scope(report, **expected)
                )
        self.assert_cold_boundary()

    def test_review_decision_rejects_unknown_keys_and_noncanonical_scope(
        self,
    ) -> None:
        failed = self.failing(finding("F1"), finding("F2"))
        record = self.direction_record(
            "r1", "review_exception", failed, LENS, finding_ids=["F1", "F2"]
        )
        scope = record["scope"]
        foreign = scope.replace(self.run_id, self.run_id[::-1])
        for name, fields in (
            ("extra field", {"reason": "x"}),
            ("answer", {"answer": "Approved"}),
            ("whitespace", {"scope": scope.replace(",", ", ", 1)}),
            ("trailing LF", {"scope": scope + "\n"}),
            ("duplicate key", {"scope": scope[:-1] + ',"task_id":"a"}'}),
            ("not an object", {"scope": "[]"}),
            ("order", {"scope": scope.replace('"F1","F2"', '"F2","F1"')}),
            ("repeat", {"scope": scope.replace('"F1","F2"', '"F1","F1"')}),
            ("no findings", {"scope": scope.replace('"F1","F2"', "")}),
            ("unknown finding", {"scope": scope.replace("F2", "F3")}),
            ("lens", {"scope": scope.replace(LENS, "code_quality")}),
            ("task", {"scope": scope.replace('"task_id":"a"', '"task_id":"b"')}),
            ("foreign run", {"scope": foreign}),
            ("subject ref", {"subject": record["subject"].replace("/1.", "/9.")}),
            ("subject digest", {"subject": record["subject"][:-64] + "0" * 64}),
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(ContractError, INVALID):
                    self.api(
                        "publish_multi_task_decision",
                        {**record, "decision_id": "r2", **fields},
                    )
        self.api("publish_multi_task_decision", record)

    def test_request_refuses_a_stored_value_that_is_no_attempt_review(
        self,
    ) -> None:
        passed = self.review(self.result)
        revision = dataclasses.replace(
            passed, record={**passed.record, "target": revision_target()}
        )
        for wrong in (self.result, revision):
            with self.subTest(record=wrong.record.get("target")):
                with self.assertRaises(ContractError):
                    multi_task.review_decision_request(
                        "review_remediation", wrong, LENS
                    )
                with self.assertRaises(ContractError):
                    multi_task.review_decision_request(
                        "review_override",
                        passed,
                        LENS,
                        failed_report=wrong,
                        reason="checked",
                    )

    def test_request_refuses_finding_ids_that_are_not_a_list_of_ids(self) -> None:
        failed = self.failing(finding("A"), finding("B"))
        for wrong in ("AB", ("A",), ["A", 1], [["A"]], [""]):
            with self.subTest(finding_ids=wrong):
                with self.assertRaisesRegex(ContractError, INVALID):
                    multi_task.review_decision_request(
                        "review_exception", failed, LENS, finding_ids=wrong
                    )

    def test_decision_requires_the_verdict_its_type_addresses(self) -> None:
        passed = self.review(self.result)
        inconclusive = self.review(self.result, verdict="inconclusive")
        failed = self.failing(finding("F1"))
        later = self.review(self.result)
        again = self.failing(finding("F1"))
        cases: list[tuple[str, Any, dict[str, Any]]] = [
            ("review_remediation", passed, {}),
            ("review_exception", passed, {"finding_ids": ["F1"]}),
            ("review_dispute", inconclusive, {"finding_ids": ["F1"], "reason": "r"}),
            # The failed report must precede the pass and really be a failure.
            ("review_override", passed, {"failed_report": failed, "reason": "r"}),
            ("review_override", later, {"failed_report": passed, "reason": "r"}),
            ("review_override", failed, {"failed_report": failed, "reason": "r"}),
            ("review_override", again, {"failed_report": failed, "reason": "r"}),
        ]
        for kind, report, arguments in cases:
            with self.subTest(kind=kind, report=report.ref):
                with self.assertRaisesRegex(ContractError, INVALID):
                    self.direction("r1", kind, report, LENS, **arguments)
        self.direction("r1", "review_remediation", inconclusive, LENS)

    def test_override_and_dispute_require_a_written_reason(self) -> None:
        failed = self.failing(finding("F1"))
        passed = self.review(self.result)
        for kind, report, arguments in (
            ("review_override", passed, {"failed_report": failed}),
            ("review_override", passed, {"failed_report": failed, "reason": " "}),
            ("review_dispute", failed, {"finding_ids": ["F1"]}),
            ("review_exception", failed, {"finding_ids": ["F1"], "reason": "r"}),
        ):
            with self.subTest(kind=kind, arguments=sorted(arguments)):
                with self.assertRaisesRegex(ContractError, INVALID):
                    self.direction("r1", kind, report, LENS, **arguments)

    def test_scope_bindings_and_lens_are_checked(self) -> None:
        failed = self.failing(finding("F1"))
        record = self.direction_record("r1", "review_remediation", failed, LENS)
        good = binding(self.result)
        for name, scope in (
            ("result not an object", {"result": "x"}),
            ("result extra key", {"result": {**good, "extra": "x"}}),
            ("result empty ref", {"result": {**good, "ref": ""}}),
            ("result bad digest", {"result": {**good, "digest": "x"}}),
            ("unknown lens", {"lens": "nope"}),
        ):
            with self.subTest(name=name):
                changed = {**json.loads(record["scope"]), **scope}
                text = json.dumps(changed, sort_keys=True, separators=(",", ":"))
                with self.assertRaisesRegex(ContractError, INVALID):
                    validate_review_decision_shape({**record, "scope": text})

    def test_all_optional_decision_keys_are_accepted(self) -> None:
        failed = self.failing(finding("F1"))
        record = self.direction_record("r1", "review_remediation", failed, LENS)
        validate_review_decision_shape(
            {
                **record,
                "source_ref": "chat:1",
                "approving_party": "owner",
                "supersedes": [
                    {
                        "decision_id": "r0",
                        "decision_ref": failed.ref,
                        "decision_digest": failed.digest,
                    }
                ],
            }
        )

    def test_override_on_a_damaged_failed_report_is_a_contract_error(self) -> None:
        failed = self.failing(finding("F1"))
        passed = self.review(self.result)
        record = failed.record
        for name, target in (
            ("no result", {"kind": "attempt"}),
            ("not an attempt", revision_target()),
        ):
            with self.subTest(name=name):
                write_json(
                    self.run_dir / "reviews/1.json", {**record, "target": target}
                )
                altered = self.stored("reviews/1.json")
                with self.assertRaisesRegex(ContractError, "^invalid review"):
                    self.direction(
                        "r1",
                        "review_override",
                        passed,
                        LENS,
                        failed_report=altered,
                        reason="ok",
                    )

    def test_source_rules_are_not_bypassed(self) -> None:
        failed = self.failing(finding("F1"))
        record = self.direction_record("r1", "review_remediation", failed, LENS)
        for fields in ({"source_kind": "agent"}, {"source_kind": "external_artifact"}):
            with self.subTest(fields=fields):
                with self.assertRaisesRegex(ContractError, "not authorized"):
                    self.api("publish_multi_task_decision", {**record, **fields})

    def test_old_decision_types_keep_their_free_form_shape(self) -> None:
        for number, kind in enumerate(
            ("answer", "correction", "approval", "risk_acceptance")
        ):
            self.new_decision(f"o{number}", decision_type=kind, note="kept")
        self.status()

    def test_stored_decision_must_still_name_its_report(self) -> None:
        failed = self.failing(finding("F1"))
        self.direction("r1", "review_remediation", failed, LENS)
        (self.run_dir / "reviews" / "1.json").unlink()
        with self.assertRaisesRegex(ContractError, INVALID):
            self.status()


class DispositionTests(DecisionCase):
    def except_(self, report: Any, decision_id: str, *ids: str) -> dict[str, str]:
        return binding(
            self.direction(
                decision_id, "review_exception", report, LENS, finding_ids=list(ids)
            )
        )

    def dispute(self, report: Any, decision_id: str, *ids: str) -> dict[str, str]:
        return binding(
            self.direction(
                decision_id,
                "review_dispute",
                report,
                LENS,
                finding_ids=list(ids),
                reason="the reviewer misread the code",
            )
        )

    def test_exception_covers_exactly_all_unrestricted_blocking_p2(self) -> None:
        failed = self.failing(
            finding("F1"), finding("F2"), finding("N1", blocking=False)
        )
        whole = self.except_(failed, "all", "F1", "F2")
        self.check(failed, exceptions="blocking_p2", exception=whole)
        self.refuses(failed, "required review failed", exceptions="blocking_p2")
        self.refuses(failed, "review exception is prohibited", exception=whole)
        for number, ids in enumerate((("F1",), ("F1", "F2", "N1"))):
            with self.subTest(ids=ids):
                self.refuses(
                    failed,
                    "review exception is prohibited",
                    exceptions="blocking_p2",
                    exception=self.except_(failed, f"e{number}", *ids),
                )

    def test_exception_cannot_cover_p0_p1_or_restricted_findings(self) -> None:
        cases: tuple[dict[str, Any], ...] = (
            {"severity": "P0"},
            {"severity": "P1"},
            {"restriction": "normative"},
            {"restriction": "security"},
        )
        for number, fields in enumerate(cases):
            with self.subTest(fields=fields):
                failed = self.failing(finding("F1", **fields))
                self.refuses(
                    failed,
                    "review exception is prohibited",
                    exceptions="blocking_p2",
                    exception=self.except_(failed, f"e{number}", "F1"),
                )

    def test_dispute_removes_p1_without_exception_permission(self) -> None:
        failed = self.failing(finding("F1", severity="P1"))
        before = (self.run_dir / "reviews" / "1.json").read_bytes()
        self.check(failed, disputes=[self.dispute(failed, "d", "F1")])
        self.assertEqual((self.run_dir / "reviews" / "1.json").read_bytes(), before)

    def test_dispute_never_removes_p0_normative_or_security(self) -> None:
        cases: tuple[dict[str, Any], ...] = (
            {"severity": "P0"},
            {"severity": "P1", "restriction": "normative"},
            {"restriction": "security"},
        )
        for number, fields in enumerate(cases):
            with self.subTest(fields=fields):
                failed = self.failing(finding("F1", **fields))
                self.refuses(
                    failed,
                    "review dispute is prohibited",
                    disputes=[self.dispute(failed, f"x{number}", "F1")],
                )

    def test_dispute_and_exception_cover_disjoint_remaining_sets(self) -> None:
        failed = self.failing(finding("F1", severity="P1"), finding("F2"))
        disputed = self.dispute(failed, "d", "F1")
        self.refuses(failed, "required review failed", disputes=[disputed])
        rest = self.except_(failed, "e", "F2")
        self.check(
            failed, exceptions="blocking_p2", disputes=[disputed], exception=rest
        )
        both = self.except_(failed, "e2", "F1", "F2")
        self.refuses(
            failed,
            "review exception is prohibited",
            exceptions="blocking_p2",
            disputes=[disputed],
            exception=both,
        )

    def test_unused_duplicate_and_wrong_type_decisions_fail_closed(self) -> None:
        failed = self.failing(finding("F1"))
        disputed = self.dispute(failed, "d", "F1")
        excepted = self.except_(failed, "e", "F1")
        for message, cited in (
            ("review dispute is prohibited", {"disputes": []}),
            ("review dispute is prohibited", {"disputes": [disputed, disputed]}),
            (
                "review exception is prohibited",
                {"disputes": [disputed], "exception": excepted},
            ),
            ("invalid review decision", {"exception": disputed}),
            ("invalid review decision", {"disputes": [excepted]}),
            (
                "invalid review decision",
                {"exception": {**excepted, "digest": "0" * 64}},
            ),
            ("invalid gate review bindings", {"override": excepted}),
        ):
            with self.subTest(cited=sorted(cited), message=message):
                self.refuses(failed, message, exceptions="blocking_p2", **cited)
        self.refuses(
            failed,
            "review decision is not current",
            superseded={"d"},
            disputes=[disputed],
        )

    def test_decision_bound_to_another_report_cannot_release(self) -> None:
        first = self.failing(finding("F1"))
        second = self.failing(finding("F1"))
        self.refuses(
            second,
            "invalid review decision",
            disputes=[self.dispute(first, "d", "F1")],
        )

    def test_failure_without_blockers_stays_blocked(self) -> None:
        failed = self.failing()
        self.refuses(failed, "required review failed")

    def test_inconclusive_and_non_independent_never_release(self) -> None:
        inconclusive = self.review(self.result, verdict="inconclusive")
        self.refuses(inconclusive, "required review is inconclusive")
        dependent = self.review(self.result, independent=False)
        self.refuses(dependent, "review is not independent")

    def test_pass_after_a_failure_needs_the_exact_override(self) -> None:
        older = self.failing(finding("F1"))
        latest = self.failing(finding("F1"))
        passed = self.review(self.result)
        override = binding(
            self.direction(
                "o",
                "review_override",
                passed,
                LENS,
                failed_report=latest,
                reason="re-reviewed",
            )
        )
        self.check(passed, failed=latest, override=override)
        self.check(passed)
        self.refuses(passed, "review override is required", failed=latest)
        self.refuses(passed, "invalid review decision", failed=older, override=override)
        self.refuses(passed, "invalid gate review bindings", override=override)
        self.refuses(
            passed,
            "invalid gate review bindings",
            disputes=[override],
        )


if __name__ == "__main__":
    unittest.main()
