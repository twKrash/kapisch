"""Conformance cases of the WS-5 design that need more than one rule at a time:
E2 (a failed write in a linked checkout), and E16 (revision and retry in both
orders, and a removed task whose retry claim is still unresolved).
"""

from __future__ import annotations

import threading
import unittest
from typing import Any

from kapisch_core import multi_task
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    CAPABILITIES,
    add_linked_worktree,
    git,
    task,
    write_task,
)
from test_multi_task_recovery import RecoveryBase
from test_multi_task_retry import DIRTY, STALE_HEAD, UNASSESSED, RetryCase

NO_RESULT = "claim has no result: A"
OTHERS = [task("B"), write_task("W", ["out.txt"])]


class LinkedWriteTests(RetryCase, RecoveryBase):
    """E2: partial work of a failed write task is never touched by the kernel."""

    def from_linked(self, call: Any, linked: Any, task_id: str, **extra: Any) -> Any:
        return call(
            self.root,
            self.run_ref,
            task_id,
            source_root=linked,
            workspace_id="ws-w",
            capabilities=CAPABILITIES,
            **extra,
        )

    def primary(self) -> tuple[str, bytes]:
        porcelain = git(self.root, "status", "--porcelain=v2", "--untracked-files=all")
        return porcelain, (self.root / "scratch.txt").read_bytes()

    def test_a_dirty_linked_checkout_is_refused_and_a_clean_one_restarts(self) -> None:
        linked = add_linked_worktree(self.root, self.scratch / "linked")
        self.from_linked(multi_task.claim_task, linked, "W")
        partial = linked / "out.txt"
        partial.write_text("half a write\n")
        self.finish("W", "failed", workspace_id="ws-w")
        # The primary checkout carries its own staged, tracked and untracked work.
        (self.root / "scratch.txt").write_text("primary untracked\n")
        (self.root / "docs/spec.md").write_text("primary edit\n")
        git(self.root, "add", "docs/spec.md")
        primary = self.primary()
        expected = self.expected("W")

        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{DIRTY}$"):
            self.from_linked(multi_task.retry_task, linked, "W", **expected)
        self.assertEqual(self.files(), before)
        self.assertEqual(partial.read_text(), "half a write\n")

        partial.unlink()  # the coordinator, never the kernel, discards the partial work
        claim = self.from_linked(multi_task.retry_task, linked, "W", **expected)
        self.assertEqual(claim.record["attempt_seq"], 2)
        self.assertEqual(self.primary(), primary)
        self.assertEqual(self.fresh_status(), self.status())


class UnresolvedRemovedClaimTests(RetryCase, RecoveryBase):
    """E16: removing a task does not release a retry claim without a result."""

    def test_a_removed_task_with_an_open_retry_claim_blocks_the_outcome(self) -> None:
        self.retry()
        self.revise(OTHERS)
        self.expect("A", False, "open_claim", "adapter_result")
        self.complete(1)
        with self.assertRaisesRegex(ContractError, f"^{NO_RESULT}$"):
            self.api("publish_multi_task_outcome")
        self.finish("A", "failed")  # the adapter result still lands after the removal
        self.expect("A", False, "removed")
        self.assertEqual(self.fresh_status(), self.status())


class RevisionAndRetryOrderTests(RetryCase, RecoveryBase):
    """E16: a revision that changes authority and a retry, in both orders."""

    def revised(self) -> Any:
        return self.revise([task("A"), *OTHERS])

    def test_retry_then_revision_keeps_the_claim_bound_to_the_old_head(self) -> None:
        old = self.stored("workorders/1.json")
        claim = self.retry()
        self.revised()
        self.assertEqual(claim.record["workorder_ref"], old.ref)
        self.expect("A", False, "open_claim", "adapter_result")
        self.finish("A", "succeeded")
        self.assertEqual(self.fresh_status(), self.status())

    def test_revision_then_retry_refuses_a_stale_head_and_a_missing_assessment(
        self,
    ) -> None:
        stale = self.expected()
        self.revised()
        self.refuses(STALE_HEAD, **stale)
        self.refuses(UNASSESSED)
        self.assertFalse((self.run_dir / "tasks/A/claims/2.json").exists())

    def test_concurrent_revision_and_retry_leave_one_consistent_history(self) -> None:
        decision, applicability = self.approve("d2")
        expected = self.expected()  # taken at revision 1, as a coordinator would
        start = threading.Barrier(2)
        outcomes: dict[str, Any] = {}

        def revision() -> None:
            start.wait(timeout=30)
            outcomes["revision"] = self.new_revision(
                2, decision, applicability, [task("A"), *OTHERS]
            )

        def retry() -> None:
            start.wait(timeout=30)
            try:
                outcomes["retry"] = self.retry(**expected)
            except ContractError as exc:
                outcomes["retry"] = exc

        threads = [threading.Thread(target=run) for run in (revision, retry)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertEqual(sorted(outcomes), ["retry", "revision"])
        claimed = (self.run_dir / "tasks/A/claims/2.json").exists()
        if claimed:  # the retry ran first, against the head it expected
            self.assertEqual(
                outcomes["retry"].record["workorder_ref"],
                self.stored("workorders/1.json").ref,
            )
        else:  # the revision ran first: the retry saw a stale head
            self.assertEqual(str(outcomes["retry"]), STALE_HEAD)
        self.assertEqual(self.fresh_status(), self.status())


if __name__ == "__main__":
    unittest.main()
