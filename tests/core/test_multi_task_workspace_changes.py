"""``workspace_changes`` reports tracked edits, tracked deletions and new files."""

from __future__ import annotations

import unittest

from kapisch_core._multi_task_attempts import _valid_outputs
from kapisch_core._multi_task_outputs import (
    OUTPUT_SPECIAL,
    workspace_changes,
    workspace_outputs,
)
from multi_task_fixtures import RepoTestCase, git


class WorkspaceChangesTests(RepoTestCase):
    def test_clean_checkout_has_no_changes(self) -> None:
        base = git(self.root, "rev-parse", "HEAD")
        self.assertEqual(workspace_changes(self.root, base), [])

    def test_tracked_edit_deletion_and_new_file_are_sorted_by_path(self) -> None:
        (self.root / "docs/other.md").write_text("other\n")
        git(self.root, "add", "docs/other.md")
        git(self.root, "commit", "-qm", "second input")
        base = git(self.root, "rev-parse", "HEAD")
        (self.root / "docs/spec.md").write_text("edited\n")
        (self.root / "docs/other.md").unlink()
        (self.root / "a.txt").write_text("new\n")
        self.assertEqual(
            workspace_changes(self.root, base),
            [
                ("file", "a.txt"),
                ("deletion", "docs/other.md"),
                ("file", "docs/spec.md"),
            ],
        )

    def test_untracked_nested_repository_is_listed_without_a_trailing_slash(
        self,
    ) -> None:
        base = git(self.root, "rev-parse", "HEAD")
        nested = self.root / "scratch/repo"
        nested.mkdir(parents=True)
        git(nested, "init", "-q")
        (nested / "f.txt").write_text("x\n")
        self.assertEqual(workspace_changes(self.root, base), [("file", "scratch/repo")])
        outputs, violations = workspace_outputs(self.root, base, ["scratch/"])
        self.assertEqual(outputs, [{"path": "scratch/repo", "kind": "file"}])
        self.assertEqual(
            violations, [{"path": "scratch/repo", "reason": OUTPUT_SPECIAL}]
        )
        self.assertTrue(_valid_outputs(outputs))

    def test_directory_replaced_by_a_file_reports_its_deleted_children(self) -> None:
        (self.root / "dir").mkdir()
        (self.root / "dir/old.txt").write_text("old\n")
        git(self.root, "add", "dir/old.txt")
        git(self.root, "commit", "-qm", "directory")
        base = git(self.root, "rev-parse", "HEAD")
        (self.root / "dir/old.txt").unlink()
        (self.root / "dir").rmdir()
        (self.root / "dir").write_text("now a file\n")
        outputs, violations = workspace_outputs(self.root, base, ["dir", "dir/"])
        self.assertEqual(
            [(item["path"], item["kind"]) for item in outputs],
            [("dir", "file"), ("dir/old.txt", "deletion")],
        )
        self.assertEqual(violations, [])
        self.assertTrue(_valid_outputs(outputs))

    def test_file_replaced_by_a_directory_reports_the_new_children(self) -> None:
        (self.root / "f").write_text("file\n")
        git(self.root, "add", "f")
        git(self.root, "commit", "-qm", "file")
        base = git(self.root, "rev-parse", "HEAD")
        (self.root / "f").unlink()
        (self.root / "f").mkdir()
        (self.root / "f/new.txt").write_text("new\n")
        outputs, _ = workspace_outputs(self.root, base, ["f/"])
        self.assertEqual(
            [(item["path"], item["kind"]) for item in outputs],
            [("f", "deletion"), ("f/new.txt", "file")],
        )
        self.assertTrue(_valid_outputs(outputs))


if __name__ == "__main__":
    unittest.main()
