from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kapisch_core.repository import RepositoryCaptureError
from kapisch_core.review_snapshot import capture_untracked, main, snapshot

ROOT = Path(__file__).resolve().parents[2]


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        # A developer's global ignore of .kapisch/ would hide a failure.
        environment = mock.patch.dict(
            os.environ,
            {"HOME": str(self.tmp), "XDG_CONFIG_HOME": str(self.tmp)},
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / ".gitignore").write_text("ignored\n", encoding="utf-8")
        (self.repo / "tracked").write_text("one\n", encoding="utf-8")
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "base",
        )

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), *arguments],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def test_identical_states_give_one_identity(self) -> None:
        (self.repo / "new").write_text("new\n", encoding="utf-8")
        copy = self.tmp / "copy"
        shutil.copytree(self.repo, copy)
        first = snapshot(self.repo)
        self.assertEqual(first, snapshot(copy))
        self.assertEqual(first["head"], self.git("rev-parse", "HEAD"))
        self.assertRegex(first["working_tree_digest"], "^[0-9a-f]{64}$")

    def test_content_changes_alter_the_digest(self) -> None:
        changes = {
            "tracked edit": lambda: (self.repo / "tracked").write_text("two\n"),
            "staged": lambda: self.git("add", "tracked"),
            "deletion": lambda: (self.repo / "tracked").unlink(),
            "new untracked": lambda: (self.repo / "new").write_text("new\n"),
            "untracked edit": lambda: (self.repo / "new").write_text("newer\n"),
        }
        seen = {snapshot(self.repo)["working_tree_digest"]}
        for name, change in changes.items():
            change()
            digest = snapshot(self.repo)["working_tree_digest"]
            with self.subTest(name=name):
                self.assertNotIn(digest, seen)
            seen.add(digest)

    def test_mtime_ignored_and_run_records_do_not_alter_the_digest(self) -> None:
        first = snapshot(self.repo)
        os.utime(self.repo / "tracked", (1, 1))
        (self.repo / "ignored").write_text("noise\n", encoding="utf-8")
        records = self.repo / ".kapisch" / "runs"
        records.mkdir(parents=True)
        (records / "record.json").write_text("{}\n", encoding="utf-8")
        self.assertEqual(snapshot(self.repo), first)

    def test_a_file_appearing_during_capture_is_refused(self) -> None:
        def list_then_add(repo: Path) -> tuple[bytes, ...]:
            listed = capture_untracked(repo)
            (self.repo / "late").write_text("late\n", encoding="utf-8")
            return listed

        with mock.patch(
            "kapisch_core.review_snapshot.capture_untracked", list_then_add
        ):
            with self.assertRaisesRegex(
                RepositoryCaptureError, "changed during inspection"
            ):
                snapshot(self.repo)

    def call(self, repo: Path) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--repo", str(repo)])
        return code, out.getvalue(), err.getvalue()

    def test_command_prints_the_identity_or_fails_without_output(self) -> None:
        code, out, err = self.call(self.repo)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), snapshot(self.repo))
        plain = self.tmp / "plain"
        plain.mkdir()
        code, out, err = self.call(plain)
        self.assertEqual((code, out), (1, ""))
        self.assertTrue(err.strip())

    def test_module_entry_point_returns_the_command_status(self) -> None:
        plain = self.tmp / "plain"
        plain.mkdir()
        # The documented -P form keeps the reviewed tree off sys.path.
        (self.repo / "argparse.py").write_text("raise SystemExit(3)\n")
        command = [sys.executable, "-P", "-m", "kapisch_core.review_snapshot"]
        for repo, status in ((self.repo, 0), (plain, 1)):
            done = subprocess.run(
                [*command, "--repo", repo],
                cwd=self.repo,
                capture_output=True,
                text=True,
                env=os.environ | {"PYTHONPATH": str(ROOT / "core")},
            )
            with self.subTest(status=status):
                self.assertEqual(done.returncode, status, done.stderr)


if __name__ == "__main__":
    unittest.main()
