"""WorkOrder review requirements and immutable attempt reviews."""

from __future__ import annotations

import hashlib
import json
import shutil
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from kapisch_core._multi_task_reviews import review_sequence
from kapisch_core._task_artifacts import ContractError
from kapisch_core.review_report import review_report_bytes
from multi_task_fixtures import task
from multi_task_review_fixtures import ReviewCase, requirement

NEW_APPROVAL = "^revision requires a new approval decision$"


class RequirementTests(ReviewCase):
    def test_requirement_survives_reload_without_default_insertion(self) -> None:
        required = requirement("testing_verification")
        _, _, work = self.start([task("a", review=required), task("b")])
        self.assertEqual(work.record["tasks"][0]["review"], required)
        self.assertNotIn("review", work.record["tasks"][1])
        self.assert_cold_boundary()

    def test_requirement_rejects_unknown_lens_empty_duplicates_and_extras(
        self,
    ) -> None:
        decision, applicability = self.approve("d1")
        lens = "testing_verification"
        for invalid in (
            None,
            {},
            requirement(),
            requirement("cold_restart"),
            requirement(lens, lens),
            requirement(lens, exceptions="all"),
            {"lenses": [lens]},
            {"lenses": lens, "exceptions": "none"},
            {"lenses": [[lens]], "exceptions": "none"},
            {**requirement(lens), "note": "x"},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(
                    ContractError, "^invalid task review requirement$"
                ):
                    self.new_revision(
                        1, decision, applicability, [task("a", review=invalid)]
                    )
        self.assertFalse((self.run_dir / "workorders").exists())

    def test_requirement_change_needs_new_approval(self) -> None:
        decision, applicability, _ = self.start([task("a")])
        with self.assertRaisesRegex(ContractError, NEW_APPROVAL):
            self.new_revision(
                2,
                decision,
                applicability,
                [task("a", review=requirement("testing_verification"))],
            )

    def test_claim_freezes_review_even_after_reintroduction(self) -> None:
        required = requirement("testing_verification")
        self.start([task("a", review=required), task("b")])
        self.claim("a")
        second = self.approve("d2")
        with self.assertRaisesRegex(ContractError, "^claimed task is frozen: a$"):
            self.new_revision(2, *second, [task("a"), task("b")])
        self.new_revision(2, *second, [task("b")])
        third = self.approve("d3")
        with self.assertRaisesRegex(ContractError, "^claimed task is frozen: a$"):
            self.new_revision(3, *third, [task("a"), task("b")])

    def test_dropping_a_reviewed_dependency_requires_new_approval(self) -> None:
        reviewed = task("a", review=requirement("testing_verification"))
        middle = task("b", depends_on=["a"])
        for dropped in (
            [reviewed, middle, task("c")],
            [reviewed, task("b"), task("c", depends_on=["b"])],
        ):
            with self.subTest(dropped=[t["depends_on"] for t in dropped]):
                shutil.rmtree(self.run_dir / "workorders", ignore_errors=True)
                for name in ("decisions", "applicability"):
                    shutil.rmtree(self.run_dir / name, ignore_errors=True)
                decision, applicability, _ = self.start(
                    [reviewed, middle, task("c", depends_on=["b"])]
                )
                with self.assertRaisesRegex(ContractError, NEW_APPROVAL):
                    self.new_revision(2, decision, applicability, dropped)
                self.new_revision(2, *self.approve("d2"), dropped)
                self.assert_cold_boundary()

    def test_rerouting_that_keeps_the_reviewed_ancestor_is_free(self) -> None:
        reviewed = task("a", review=requirement("testing_verification"))
        decision, applicability, _ = self.start(
            [reviewed, task("b", depends_on=["a"]), task("c", depends_on=["a"])]
        )
        self.new_revision(
            2,
            decision,
            applicability,
            [reviewed, task("b", depends_on=["a"]), task("c", depends_on=["b"])],
        )

    def test_dropping_an_unreviewed_dependency_stays_free(self) -> None:
        decision, applicability, _ = self.start(
            [task("a"), task("b", depends_on=["a"])]
        )
        self.new_revision(2, decision, applicability, [task("a"), task("b")])


class PublicationTests(ReviewCase):
    def setUp(self) -> None:
        super().setUp()
        self.result = self.reviewed_result()

    def refuses(self, report: Any, message: str) -> None:
        with self.assertRaisesRegex(ContractError, f"^{message}$"):
            self.api("record_review_report", report)
        self.assertFalse((self.run_dir / "reviews").exists())

    def test_review_files_are_contiguous_and_match_exact_stored_bytes(self) -> None:
        original = self.report_for(self.result)
        first = self.api("record_review_report", original)
        second = self.api(
            "record_review_report", self.report_for(self.result, verdict="fail")
        )
        self.assertEqual(first.ref, f".kapisch/runs/{self.run_id}/reviews/1.json")
        self.assertEqual(second.ref, f".kapisch/runs/{self.run_id}/reviews/2.json")
        raw = (self.run_dir / "reviews" / "1.json").read_bytes()
        self.assertEqual(raw, review_report_bytes(original))
        self.assertEqual(first.digest, hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.fresh_status(), self.status())

    def test_resubmitting_a_current_report_writes_nothing(self) -> None:
        passed = self.report_for(self.result)
        first = self.api("record_review_report", passed)
        other = self.review(self.result, lens="code_quality")
        self.assertEqual(self.api("record_review_report", passed), first)
        self.assertEqual(
            sorted(p.name for p in (self.run_dir / "reviews").iterdir()),
            ["1.json", "2.json"],
        )
        # Once another report on the lens replaces it, the same bytes are news.
        self.review(self.result, verdict="fail")
        again = self.api("record_review_report", passed)
        self.assertEqual(again.digest, first.digest)
        self.assertTrue(again.ref.endswith("/reviews/4.json"), again.ref)
        self.assertNotEqual(again.ref, other.ref)

    def test_publication_owns_nested_input(self) -> None:
        original = self.report_for(self.result)
        stored = self.api("record_review_report", original)
        original["lenses"][0]["criteria"].append("added afterwards")
        self.assertEqual(
            stored.record["lenses"][0]["criteria"],
            ["The behavior is exercised at the public boundary."],
        )

    def test_refuses_wrong_run_task_result_digest_or_baseline(self) -> None:
        mismatch = "review does not bind a stored attempt result"
        ref = self.result.ref
        for field, value in (
            ("result_digest", "0" * 64),
            ("result_ref", ref.replace("/results/1.json", "/results/2.json")),
            ("result_ref", ref.replace(self.run_id, self.run_id[::-1])),
            ("task_id", "b"),
        ):
            with self.subTest(field=field, value=value):
                report = self.report_for(self.result)
                report["target"][field] = value
                if field == "task_id" or self.run_id not in value:
                    # The portable shape already ties the ref to Run and task.
                    message = "invalid review target|" + mismatch
                else:
                    message = mismatch
                self.refuses(report, f"({message})")
        report = self.report_for(self.result)
        report["target"]["revision"]["base"] = "0" * 40
        self.refuses(report, "review revision does not match the claimed baseline")

    def test_refuses_nonattempt_and_missing_git_revision(self) -> None:
        report = self.report_for(self.result)
        revision = report["target"].pop("revision")
        self.refuses(report, "invalid review target")
        report["target"]["revision"] = None
        self.refuses(report, "review revision does not match the claimed baseline")
        report["target"] = {"kind": "revision", **revision}
        self.refuses(report, "review does not bind a stored attempt result")

    def test_review_inventory_rejects_gap_symlink_and_unknown_entries(self) -> None:
        self.review(self.result)
        reviews = self.run_dir / "reviews"
        first = reviews / "1.json"
        for name, setup in (
            ("gap", lambda path: path.write_bytes(first.read_bytes())),
            ("link.json", lambda path: path.symlink_to(first)),
            ("notes.md", lambda path: path.write_text("x", encoding="utf-8")),
        ):
            with self.subTest(name=name):
                path = reviews / ("3.json" if name == "gap" else name)
                setup(path)
                with self.assertRaises(ContractError):
                    self.status()
                path.unlink()
        self.status()

    def test_stored_review_is_revalidated_on_load(self) -> None:
        stored = self.review(self.result)
        path = self.run_dir / "reviews" / "1.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["target"]["result_digest"] = "0" * 64
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "stored attempt result"):
            self.status()
        record = dict(stored.record)
        record["target"] = {**record["target"], "revision": None}
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "claimed baseline"):
            self.status()
        self.assertNotEqual(stored.record, record)

    def test_closed_run_refuses_identical_review(self) -> None:
        report = self.report_for(self.result)
        self.api("record_review_report", report)
        (self.run_dir / "outcome.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ContractError, "^Run is closed by an Outcome$"):
            self.api("record_review_report", report)

    def test_concurrent_review_publication_allocates_distinct_slots(self) -> None:
        reports = [self.report_for(self.result) for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            refs = list(
                pool.map(
                    lambda r: self.api("record_review_report", r).ref, reports
                )
            )
        self.assertEqual(
            sorted(ref.rpartition("/")[2] for ref in refs), ["1.json", "2.json"]
        )
        self.assertEqual(self.fresh_status(), self.status())

    def test_review_sequence_rejects_bool_float_zero_and_future_values(self) -> None:
        self.assertEqual(review_sequence({"review_seq": 2}, 2), 2)
        self.assertEqual(review_sequence({}, 0), 0)
        self.assertEqual(review_sequence({}, 0), 0)
        for value in (True, 1.0, 0, -1, 3, "1", None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ContractError, "^invalid review sequence$"):
                    review_sequence({"review_seq": value}, 2)


if __name__ == "__main__":
    unittest.main()
