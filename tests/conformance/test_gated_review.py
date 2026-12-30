"""WS-10 slice 1: one reviewed task, one dependent, a new process per phase."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from kapisch_core import multi_task
from kapisch_core.repository import RepositoryCaptureError
from kapisch_core.review_snapshot import snapshot

from tooling.conformance import gated_review
from tooling.conformance import gated_review_adapters as adapters

# Unresolved module path: mutation trees symlink files, and a phase process must
# import the same tree as this one.
ROOT = Path(gated_review.__file__).parents[2]
PYTHONPATH = os.pathsep.join([str(ROOT / "core"), str(ROOT)])
BLOCKED = "predecessor is not eligible: a"
MISSING = "required review is missing: a: testing_verification"
UNCITED = "invalid gate review bindings"
NOT_REQUESTED = "the stored review is not the one that was requested"
NEW_GATE = "a new review gate is required: a: testing_verification"
NO_OPEN_CLAIM = "no open claim to finish"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def isolate_git(case: unittest.TestCase) -> None:
    """Drop inherited ``GIT_*``: it overrides ``git -C`` and reaches another repo."""
    patcher = mock.patch.dict(os.environ)
    patcher.start()
    case.addCleanup(patcher.stop)
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        del os.environ[name]


def digest(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()


class Scenario:
    """A checkout and a Run, driven one phase per process."""

    def __init__(
        self, case: unittest.TestCase, adapter: str, behaviour: str = "faithful"
    ) -> None:
        scratch = tempfile.TemporaryDirectory()
        case.addCleanup(scratch.cleanup)
        isolate_git(case)
        self.case = case
        self.root = Path(scratch.name).resolve()
        git(self.root, "init", "-q")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "config", "user.name", "Test")
        git(self.root, "config", "hook.code-gates.enabled", "false")
        (self.root / ".gitignore").write_text(".kapisch/\n")
        (self.root / "docs").mkdir()
        (self.root / "docs/spec.md").write_text("approved requirements\n")
        git(self.root, "add", ".gitignore", "docs/spec.md")
        git(self.root, "commit", "-qm", "governing input")
        self.options = ["--adapter", adapter, "--behaviour", behaviour]
        self.run_ref = ""
        self.run_ref = self.phase("approve")["run_ref"]

    def process(self, *args: str) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, "-P", "-m", "tooling.conformance.gated_review"]
        command += ["--root", str(self.root), "--run", self.run_ref, *self.options]
        env = {**os.environ, "PYTHONPATH": PYTHONPATH}
        return subprocess.run(
            [*command, *args], capture_output=True, text=True, env=env
        )

    def phase(self, *args: str) -> Any:
        done = self.process(*args)
        self.case.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def refused(self, *args: str) -> str:
        done = self.process(*args)
        self.case.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        return done.stderr.strip()

    def to_pending_gate(self) -> None:
        """Run ``a``; no review yet, so only a pending gate can be published."""
        self.phase("run-task", "a")
        self.case.assertEqual(self.refused("gate", "--release", "a"), UNCITED)
        self.phase("gate")
        status = self.assert_b_blocked()
        self.case.assertEqual(status["tasks"]["a"]["review_blockers"], [MISSING])

    def assert_b_blocked(self) -> dict[str, Any]:
        status = self.phase("status")
        self.case.assertEqual(status["ready"], [])
        self.case.assertEqual(status["tasks"]["b"]["state"], "blocked")
        self.case.assertEqual(self.refused("run-task", "b"), BLOCKED)
        return status


class AcceptedReviewTests(unittest.TestCase):
    def accept(self, adapter: str) -> dict[str, Any]:
        scenario = Scenario(self, adapter)
        scenario.to_pending_gate()
        self.assertEqual(scenario.phase("status")["records"]["reviews"], [])
        lost = scenario.process("review", "a", "--lose-response")
        self.assertEqual((lost.returncode, lost.stdout), (3, ""), lost.stderr)
        reconciled = scenario.phase("reconcile", "a")

        status = scenario.assert_b_blocked()
        self.assertEqual(status["records"]["reviews"], [reconciled["report"]])
        self.assertEqual(status["tasks"]["a"]["review_blockers"], [NEW_GATE])
        scenario.phase("gate", "--release", "a")
        self.assertEqual(scenario.phase("status")["ready"], ["b"])
        scenario.phase("claim", "b")
        self.assertIn("task already claimed", scenario.refused("claim", "b"))
        [open_claim] = scenario.phase("status")["tasks"]["b"]["attempts"]
        self.assertNotIn("result", open_claim)
        scenario.phase("finish", "b")
        status = scenario.phase("status")
        self.assertEqual(len(status["tasks"]["b"]["attempts"]), 1)
        self.assertFalse(status["closed"])
        scenario.phase("gate", "--release", "a", "--release", "b", "--complete")
        scenario.phase("outcome")
        closed = scenario.phase("status")
        self.assertTrue(closed["closed"])
        self.assertEqual(len(closed["records"]["reviews"]), 1)
        return scenario.phase("facts")

    def test_release_once_after_a_lost_response_and_parity(self) -> None:
        deterministic = self.accept("deterministic")

        self.assertEqual(deterministic, self.accept("fake"))
        self.assertEqual(sorted(deterministic["tasks"]), ["a", "b"])
        for task_id, task in deterministic["tasks"].items():
            self.assertEqual(task["disposition"], "accepted")
            # The kernel only type-checks this, so only the suite can catch a lie.
            self.assertIs(task["worker_invoked"], True)
            self.assertEqual(task["evidence"], [digest(f"{task_id} is done\n")])
        self.assertEqual(len(deterministic["tasks"]["a"]["reviews"]), 1)

    def test_reconcile_never_records_again(self) -> None:
        scenario = Scenario(self, "deterministic")
        scenario.to_pending_gate()
        scenario.process("review", "a", "--lose-response")
        run = gated_review.Run(scenario.root, scenario.run_ref)

        with mock.patch.object(
            multi_task, "record_review_report", side_effect=AssertionError
        ):
            found = gated_review.reconcile(run, "a")

        self.assertEqual([found["report"]], run.status()["records"]["reviews"])

    def test_reconcile_refuses_when_nothing_was_published(self) -> None:
        scenario = Scenario(self, "deterministic")
        scenario.to_pending_gate()

        self.assertEqual(
            scenario.refused("reconcile", "a"), "expected one stored review, found 0"
        )

    def test_reconcile_refuses_a_review_of_a_changed_tree(self) -> None:
        scenario = Scenario(self, "deterministic")
        scenario.to_pending_gate()
        scenario.phase("review", "a")
        (scenario.root / "later.txt").write_text("changed after the review\n")

        self.assertEqual(scenario.refused("reconcile", "a"), NOT_REQUESTED)

    def test_uncited_evidence_is_not_bound_to_the_outcome(self) -> None:
        scenario = Scenario(self, "deterministic")
        scenario.phase("run-task", "a")
        scenario.phase("review", "a")
        scenario.phase("gate", "--release", "a")
        scenario.phase("run-task", "b")
        run = gated_review.Run(scenario.root, scenario.run_ref)
        with mock.patch.object(gated_review, "_evidence", return_value=[]):
            gated_review.gate(run, ["a", "b"], complete=True)
        scenario.phase("outcome")

        self.assertEqual(
            scenario.refused("facts"),
            "the Outcome of a is not bound to its evidence",
        )


class BoundaryTests(unittest.TestCase):
    def test_fixture_ignores_an_inherited_git_selection(self) -> None:
        isolate_git(self)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        other = Path(scratch.name)
        git(other, "init", "-q", "--bare", "repo.git")
        config = (other / "repo.git/config").read_bytes()
        inherited = mock.patch.dict(
            os.environ,
            {
                "GIT_DIR": str(other / "repo.git"),
                "GIT_WORK_TREE": str(other),
                "GIT_INDEX_FILE": str(other / "index"),
            },
        )
        inherited.start()
        self.addCleanup(inherited.stop)

        Scenario(self, "deterministic")

        self.assertEqual((other / "repo.git/config").read_bytes(), config)
        self.assertEqual(list((other / "repo.git/refs/heads").iterdir()), [])
        self.assertFalse((other / "index").exists())

    def test_reviews_leave_an_existing_file_alone(self) -> None:
        for behaviour in ("faithful", "drift"):
            with self.subTest(behaviour=behaviour):
                scenario = Scenario(self, "fake", behaviour)
                scenario.to_pending_gate()
                (scenario.root / "drift.txt").write_text("keep me\n")
                reviewed = scenario.process("review", "a")
                self.assertEqual(
                    reviewed.returncode, {"faithful": 0, "drift": 2}[behaviour]
                )

                self.assertEqual((scenario.root / "drift.txt").read_text(), "keep me\n")
                self.assertEqual(
                    sorted(path.name for path in scenario.root.iterdir()),
                    [".git", ".gitignore", ".kapisch", "docs", "drift.txt"],
                )

    def test_finish_runs_only_an_open_claim_of_its_workspace(self) -> None:
        scenario = Scenario(self, "fake")
        self.assertEqual(scenario.refused("finish", "a"), NO_OPEN_CLAIM)
        scenario.phase("claim", "a")
        scenario.options = ["--adapter", "deterministic"]
        self.assertEqual(
            scenario.refused("finish", "a"),
            "the open claim belongs to another workspace",
        )
        self.assertEqual(list(scenario.root.glob(".kapisch/**/evidence.txt")), [])
        scenario.options = ["--adapter", "fake"]
        scenario.phase("finish", "a")
        [evidence] = scenario.root.glob(".kapisch/**/fake-output.log")
        scenario.options += ["--behaviour", "other-evidence"]
        self.assertEqual(scenario.refused("finish", "a"), NO_OPEN_CLAIM)
        self.assertEqual(evidence.read_text(), "a is done\n")

    def test_an_incomplete_invocation_is_refused(self) -> None:
        for argv in (["status"], ["--root", "."]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as stopped:
                    gated_review.main(argv)
                self.assertEqual(stopped.exception.code, 2)

    def test_reconcile_refuses_other_provenance(self) -> None:
        scenario = Scenario(self, "deterministic")
        scenario.to_pending_gate()
        run = gated_review.Run(scenario.root, scenario.run_ref)
        with mock.patch.dict(adapters.PROVENANCE, {"read_only": "enforced"}):
            gated_review.review(run, adapters.DeterministicAdapter(), "a", False)

        self.assertEqual(scenario.refused("reconcile", "a"), NOT_REQUESTED)

    def test_capture_failure_is_a_refusal_that_records_nothing(self) -> None:
        scenario = Scenario(self, "deterministic")
        scenario.to_pending_gate()
        argv = ["--root", str(scenario.root), "--run", scenario.run_ref, "review", "a"]
        failure = RepositoryCaptureError("capture failed")
        for module, captures in (
            (gated_review, [failure]),
            (adapters, [failure]),
            (adapters, [snapshot(scenario.root), failure]),
        ):
            with self.subTest(module=module.__name__, captures=len(captures)):
                errors = io.StringIO()
                with mock.patch.object(module, "snapshot", side_effect=captures):
                    with contextlib.redirect_stderr(errors):
                        self.assertEqual(gated_review.main(argv), 2)
                self.assertEqual(errors.getvalue(), "capture failed\n")

        self.assertEqual(scenario.assert_b_blocked()["records"]["reviews"], [])

    def test_a_duplicated_key_is_refused_in_a_valid_return(self) -> None:
        scenario = Scenario(self, "deterministic")
        scenario.phase("run-task", "a")
        run = gated_review.Run(scenario.root, scenario.run_ref)
        target, lenses = gated_review._target(run, "a", run.status()["tasks"]["a"])
        adapter = adapters.DeterministicAdapter()
        handle = adapter.start(
            {
                "role": "reviewer",
                "lenses": lenses,
                "target": target,
                "repo": str(scenario.root),
            }
        )
        raw = adapter.collect(handle)
        gated_review.accept_return(raw, target, handle.provenance)
        pair = b'"read_only": "instructed"'
        self.assertIn(pair, raw)

        with self.assertRaisesRegex(gated_review.Refused, "duplicate object key"):
            doubled = raw.replace(pair, pair + b", " + pair)
            gated_review.accept_return(doubled, target, handle.provenance)


class BlockedReviewTests(unittest.TestCase):
    def scenario(self, behaviour: str) -> Scenario:
        scenario = Scenario(self, "fake", behaviour)
        scenario.to_pending_gate()
        return scenario

    def test_recorded_non_accepting_reviews_keep_b_blocked(self) -> None:
        for behaviour, diagnostic in (
            ("fail", "required review failed: a: testing_verification"),
            ("not-independent", "review is not independent: a: testing_verification"),
        ):
            with self.subTest(behaviour=behaviour):
                scenario = self.scenario(behaviour)
                scenario.phase("review", "a")

                self.assertEqual(scenario.refused("gate", "--release", "a"), diagnostic)
                self.assertEqual(scenario.refused("reconcile", "a"), NOT_REQUESTED)
                status = scenario.assert_b_blocked()
                self.assertEqual(len(status["records"]["reviews"]), 1)

    def test_refused_returns_record_nothing_and_keep_b_blocked(self) -> None:
        for behaviour, diagnostic in (
            ("claims-independence", "provenance contradicts the invocation"),
            ("wrong-digest", "review return names another target"),
            ("malformed-provenance", "malformed review return"),
            ("drift", "review blocked: the reviewed state changed"),
        ):
            with self.subTest(behaviour=behaviour):
                scenario = self.scenario(behaviour)

                self.assertIn(diagnostic, scenario.refused("review", "a"))
                self.assertEqual(scenario.refused("gate", "--release", "a"), UNCITED)
                status = scenario.assert_b_blocked()
                self.assertEqual(status["records"]["reviews"], [])
                self.assertEqual(status["tasks"]["a"]["review_blockers"], [MISSING])


class ReturnAndParityTests(unittest.TestCase):
    def test_unreadable_returns_are_refused(self) -> None:
        for raw in (b"{", b"\xff", b"[" * 100_000):
            with self.subTest(raw=raw[:30]):
                with self.assertRaisesRegex(
                    gated_review.Refused, "malformed review return"
                ):
                    gated_review.accept_return(raw, {}, {})

    def test_different_evidence_breaks_parity(self) -> None:
        facts = []
        for behaviour in ("faithful", "other-evidence"):
            scenario = Scenario(self, "fake", behaviour)
            scenario.phase("run-task", "a")
            scenario.phase("review", "a")
            scenario.phase("gate", "--release", "a")
            scenario.phase("run-task", "b")
            scenario.phase("gate", "--release", "a", "--release", "b", "--complete")
            scenario.phase("outcome")
            facts.append(scenario.phase("facts"))

        faithful, other = facts
        for task_id, task in other["tasks"].items():
            self.assertEqual(
                task.pop("evidence"), [digest(f"{task_id} is done differently\n")]
            )
            self.assertEqual(
                faithful["tasks"][task_id].pop("evidence"),
                [digest(f"{task_id} is done\n")],
            )
        self.assertEqual(faithful, other)


if __name__ == "__main__":
    unittest.main()
