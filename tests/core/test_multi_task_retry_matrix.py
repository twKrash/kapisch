"""Conformance cases of the WS-5 design that need more than one rule at a time:
E2 (a failed write in a dirty checkout, retried from a clean linked one), E7
(reintroduction keeps exhaustion), E16 and E23 (revision and retry in both
orders, a removed task whose retry claim is unresolved).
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
OCCUPIED = "workspace is occupied by an open claim"
OTHERS = [task("B"), write_task("W", ["out.txt"])]


class LinkedWriteTests(RetryCase, RecoveryBase):
    """E2: partial work of a failed write task is never touched by the kernel."""

    FILES = ("out.txt", "scratch.txt", ".gitignore")

    def primary(self) -> tuple[str, dict[str, bytes]]:
        porcelain = git(self.root, "status", "--porcelain=v2", "--untracked-files=all")
        return porcelain, {name: (self.root / name).read_bytes() for name in self.FILES}

    def test_a_failed_write_is_retried_from_a_clean_linked_checkout(self) -> None:
        self.claim("W")
        (self.root / "out.txt").write_text("half a write\n")  # untracked partial
        (self.root / "scratch.txt").write_text("other untracked\n")
        ignore = self.root / ".gitignore"
        ignore.write_text(ignore.read_text() + "extra\n")
        git(self.root, "add", ".gitignore")  # tracked and staged
        self.finish("W", "failed")
        primary = self.primary()

        self.refuses(DIRTY, "W", workspace_id="ws-2")  # the original is dirty
        self.assertEqual(self.primary(), primary)

        linked = add_linked_worktree(self.root, self.scratch / "linked")
        claim = multi_task.retry_task(
            self.root,
            self.run_ref,
            "W",
            source_root=linked,
            workspace_id="ws-2",
            capabilities=CAPABILITIES,
            **self.expected("W"),
        )
        self.assertEqual(claim.record["attempt_seq"], 2)
        self.assertEqual(self.stored("tasks/W/claims/2.json").digest, claim.digest)
        self.assertEqual(self.primary(), primary)  # failed partial work intact
        self.assertEqual(self.fresh_status(), self.status())


class ExhaustionTests(RetryCase, RecoveryBase):
    """E7: removal unblocks the Run but reintroducing the ID keeps exhaustion."""

    def test_reintroduction_does_not_unblock_an_exhausted_task(self) -> None:
        self.fail_again()
        self.fail_again()
        self.expect("A", False, "exhausted", "remove_task")
        self.revise(OTHERS)
        self.expect("A", False, "removed")
        self.revise([task("A"), *OTHERS], number=3)
        self.expect("A", False, "exhausted", "remove_task")
        self.refuses("attempt limit exceeded: A")


class UnresolvedRemovedClaimTests(RetryCase, RecoveryBase):
    """E16 and E23: removal does not release a retry claim without a result."""

    def test_a_removed_task_with_an_open_retry_claim_blocks_until_resolved(
        self,
    ) -> None:
        self.retry()  # ws-1 is now occupied by A's second claim
        self.revise(OTHERS)
        self.expect("A", False, "open_claim", "adapter_result")
        with self.assertRaisesRegex(ContractError, f"^{OCCUPIED}$"):
            self.claim("W", "ws-1")  # occupancy outlives the removal
        self.complete(1)
        with self.assertRaisesRegex(ContractError, f"^{NO_RESULT}$"):
            self.api("publish_multi_task_outcome")

        self.finish("A", "failed")  # the adapter result still lands after removal
        self.expect("A", False, "removed")
        for task_id in ("B", "W"):
            self.claim(task_id, f"ws-{task_id}")
            self.finish(task_id, workspace_id=f"ws-{task_id}")
        self.complete(2)
        outcome = self.api("publish_multi_task_outcome")
        dispositions = {t["task_id"]: t["disposition"] for t in outcome.record["tasks"]}
        self.assertEqual(dispositions["A"], "removed")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)


class RevisionAndRetryOrderTests(RetryCase, RecoveryBase):
    """E16: a revision that changes authority and a retry, in both orders."""

    def revised(self) -> Any:
        revision = self.revise([task("A"), *OTHERS])
        persisted = self.stored("workorders/2.json")
        self.assertEqual(
            (revision.ref, revision.digest), (persisted.ref, persisted.digest)
        )
        self.assertEqual(persisted.record["decision_id"], "d2")
        return revision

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
        persisted = self.stored("workorders/2.json")  # both orders publish it
        self.assertEqual(
            (outcomes["revision"].ref, outcomes["revision"].digest),
            (persisted.ref, persisted.digest),
        )
        if (self.run_dir / "tasks/A/claims/2.json").exists():  # retry ran first
            claim = self.stored("tasks/A/claims/2.json")
            self.assertEqual(
                (outcomes["retry"].ref, outcomes["retry"].digest),
                (claim.ref, claim.digest),
            )
            self.assertEqual(
                claim.record["workorder_ref"], self.stored("workorders/1.json").ref
            )
        else:  # the revision ran first: the retry saw a stale head
            self.assertEqual(str(outcomes["retry"]), STALE_HEAD)
        self.assertEqual(self.fresh_status(), self.status())


if __name__ == "__main__":
    unittest.main()
