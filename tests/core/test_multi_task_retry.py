"""``retry_task``: admission, publication, restart and the refusals that publish nothing.

Every refusal runs on an otherwise admissible history and asserts the exact
diagnostic and that no byte of the Run changed.
"""

from __future__ import annotations

import hashlib
import re
import threading
import unittest
import uuid
from typing import Any

from kapisch_core import multi_task
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import (
    CAPABILITIES,
    MultiTaskCase,
    add_linked_worktree,
    gate_task,
    git,
    reuse_assessment,
    task,
    write_task,
)

NOT_IN_HEAD = "task is not in the head WorkOrder"
STALE_HEAD = "expected WorkOrder does not match the head"
STALE_RESULT = "expected result does not match the latest attempt"
UNASSESSED = "retry needs a current checkpoint assessment"
OCCUPIED = "workspace is occupied by an open claim"
DIRTY = "workspace has uncommitted changes"


class RetryBase(MultiTaskCase):
    def files(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.run_dir)): path.read_bytes()
            for path in self.run_dir.rglob("*")
            if path.is_file()
        }

    def newest(self, directory: str, pattern: str) -> Any:
        found = max((self.run_dir / directory).glob(pattern), key=lambda p: int(p.stem))
        return self.stored(f"{directory}/{found.name}")

    def expected(self, task_id: Any = "A") -> dict[str, str]:
        # A task without a result is named by A's: only the refusal order is under test.
        if not list((self.run_dir / f"tasks/{task_id}/results").glob("*.json")):
            task_id = "A"
        result = self.newest(f"tasks/{task_id}/results", "*.json")
        head = self.newest("workorders", "*.json")
        return {
            "expected_result_ref": result.ref,
            "expected_result_digest": result.digest,
            "expected_workorder_ref": head.ref,
            "expected_workorder_digest": head.digest,
        }

    def request(self, task_id: Any = "A", **over: Any) -> dict[str, Any]:
        return {
            "workspace_id": "ws-1",
            "capabilities": CAPABILITIES,
            **self.expected(task_id),
            **over,
        }

    def retry(self, task_id: Any = "A", **over: Any) -> Any:
        return self.api("retry_task", task_id, **self.request(task_id, **over))

    def refuses(self, message: str, task_id: Any = "A", **over: Any) -> None:
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{re.escape(message)}$"):
            self.retry(task_id, **over)
        self.assertEqual(self.files(), before)

    def fail_again(self, task_id: str = "A", status: str = "failed") -> Any:
        self.retry(task_id)
        return self.finish(task_id, status)


class RetryCase(RetryBase):
    """Task A failed once; B and W (a write task) are unclaimed."""

    def setUp(self) -> None:
        super().setUp()
        self.start([task("A"), task("B"), write_task("W", ["out.txt"])])
        self.claim("A")
        self.finish("A", "failed")


class PublicationTests(RetryCase):
    def test_a_retry_publishes_slot_two_and_the_attempt_can_succeed(self) -> None:
        first = self.stored("tasks/A/claims/1.json")
        failed = self.stored("tasks/A/results/1.json")
        claim = self.retry()
        on_disk = self.stored("tasks/A/claims/2.json")
        self.assertEqual((on_disk.ref, on_disk.digest), (claim.ref, claim.digest))
        record = claim.record
        self.assertEqual(record["attempt_seq"], 2)
        self.assertEqual(
            record["retry_of"], {"ref": failed.ref, "digest": failed.digest}
        )
        self.assertEqual(uuid.UUID(record["attempt_id"]).version, 7)
        self.assertNotEqual(record["attempt_id"], first.record["attempt_id"])
        self.assertNotEqual(record["output_ref"], first.record["output_ref"])
        self.assertEqual(record["base_commit"], first.record["base_commit"])
        self.assertEqual(record["workorder_ref"], first.record["workorder_ref"])
        self.assertEqual((record["gate_ref"], record["gate_digest"]), (None, None))
        self.assertEqual(self.finish("A", "succeeded").record["attempt_seq"], 2)
        self.assertEqual(self.fresh_status(), self.status())

    def test_an_interrupted_attempt_can_be_retried_up_to_three_claims(self) -> None:
        self.fail_again("A", "interrupted")
        third = self.retry()
        self.assertEqual(third.record["attempt_seq"], 3)
        self.assertEqual(
            third.record["retry_of"]["ref"],
            self.stored("tasks/A/results/2.json").ref,
        )
        self.finish("A", "succeeded")
        self.assertEqual(self.fresh_status(), self.status())

    def test_a_linked_worktree_retries_without_touching_partial_work(self) -> None:
        partial = self.root / "partial.txt"
        partial.write_text("failed partial work\n")
        clean = add_linked_worktree(self.root, self.scratch / "linked")
        # The primary checkout is dirty; the retry runs from the clean linked one.
        claim = multi_task.retry_task(
            self.root,
            self.run_ref,
            "A",
            source_root=clean,
            workspace_id="ws-2",
            capabilities=CAPABILITIES,
            **self.expected(),
        )
        self.assertEqual(claim.record["workspace_id"], "ws-2")
        self.assertEqual(partial.read_text(), "failed partial work\n")


class RefusalTests(RetryCase):
    def test_every_expected_value_must_match_exactly(self) -> None:
        wrong = "0" * 64
        for name, bad, message in (
            ("expected_workorder_ref", "workorders/9.json", STALE_HEAD),
            ("expected_workorder_digest", wrong, STALE_HEAD),
            ("expected_workorder_ref", None, STALE_HEAD),
            ("expected_result_ref", "tasks/A/results/9.json", STALE_RESULT),
            ("expected_result_digest", wrong, STALE_RESULT),
            ("expected_result_digest", None, STALE_RESULT),
        ):
            with self.subTest(name=name, bad=bad):
                self.refuses(message, **{name: bad})

    def test_an_equality_overriding_value_is_not_an_exact_match(self) -> None:
        class Anything(str):
            def __eq__(self, other: object) -> bool:
                return True

            __hash__ = str.__hash__

        self.refuses(STALE_RESULT, expected_result_ref=Anything("x"))
        self.refuses(STALE_HEAD, expected_workorder_digest=Anything("x"))

    def test_a_bad_task_identity_follows_the_documented_order(self) -> None:
        stale = {"expected_workorder_digest": "0" * 64}
        self.refuses(STALE_HEAD, ["A"], **stale)
        self.refuses(NOT_IN_HEAD, ["A"])

    def test_the_task_must_be_in_the_head_and_claimed(self) -> None:
        self.refuses(NOT_IN_HEAD, "Z")
        self.refuses(NOT_IN_HEAD, 7)
        self.refuses("task has no claim", "B")

    def test_an_open_claim_is_not_retryable_and_a_repeat_publishes_nothing(
        self,
    ) -> None:
        stale = self.expected()
        self.retry()
        before = self.files()
        for expectation in (stale, self.expected()):
            with self.assertRaisesRegex(ContractError, "^claim has no result: A$"):
                self.retry(**expectation)
        self.assertEqual(self.files(), before)
        self.assertFalse((self.run_dir / "tasks/A/claims/3.json").exists())

    def test_an_earlier_result_is_stale_once_a_later_attempt_ended(self) -> None:
        first = self.expected()
        self.fail_again()
        self.refuses(STALE_RESULT, **first)

    def test_a_succeeded_or_cancelled_attempt_is_not_retryable(self) -> None:
        for task_id, status in (("B", "succeeded"), ("W", "cancelled")):
            with self.subTest(status=status):
                self.claim(task_id)
                self.finish(task_id, status)
                self.refuses(f"attempt is not retryable: {task_id}", task_id)

    def test_three_claims_are_the_limit_and_cancellation_wins_over_it(self) -> None:
        self.fail_again()
        self.fail_again()
        self.refuses("attempt limit exceeded: A")
        self.status()  # the exhausted history is still readable

    def test_a_cancelled_third_attempt_is_not_reported_as_exhaustion(self) -> None:
        self.fail_again()
        self.fail_again(status="cancelled")
        self.refuses("attempt is not retryable: A")

    def test_a_moved_checkpoint_is_refused_even_for_a_descendant(self) -> None:
        git(self.root, "commit", "--allow-empty", "-qm", "descendant")
        self.refuses("retry changes the base commit: A")

    def test_a_dirty_checkout_is_refused_for_every_kind_of_change(self) -> None:
        stray = self.root / "scratch.txt"
        stray.write_text("x\n")
        self.refuses(DIRTY)
        stray.unlink()
        spec = self.root / "docs/spec.md"
        original = spec.read_text()
        spec.write_text("changed\n")
        self.refuses("current governing inputs require reassessment")
        spec.write_text(original)
        git(self.root, "add", "docs/spec.md")
        git(self.root, "reset", "-q")
        ignore = self.root / ".gitignore"
        kept = ignore.read_text()
        ignore.write_text(kept + "extra\n")
        git(self.root, "add", ".gitignore")
        ignore.write_text(kept)  # staged, then restored: only the index differs
        self.refuses(DIRTY)

    def test_the_local_only_declaration_is_required(self) -> None:
        capabilities = {
            k: v for k, v in CAPABILITIES.items() if k != "local_execution_only"
        }
        self.refuses(
            "required capability not supported: local_execution_only",
            capabilities=capabilities,
        )

    def test_an_open_write_claim_blocks_a_retry_in_the_same_workspace(self) -> None:
        self.claim("W", "ws-1")
        self.refuses(OCCUPIED)
        self.retry(workspace_id="ws-2")  # another workspace is free

    def test_a_workspace_id_that_lies_about_equality_cannot_dodge_occupancy(
        self,
    ) -> None:
        class NeverEqual(str):
            def __eq__(self, other: object) -> bool:
                return False

            __hash__ = str.__hash__

        self.claim("W", "ws-1")
        self.refuses("invalid workspace identity", workspace_id=NeverEqual("ws-1"))

    def test_a_declaration_with_a_duplicate_serialized_key_is_not_published(
        self,
    ) -> None:
        class NeverEqual(str):
            def __eq__(self, other: object) -> bool:
                return False

            __hash__ = str.__hash__

        supported = CAPABILITIES["local_execution_only"]
        capabilities = {
            **CAPABILITIES,
            NeverEqual("local_execution_only"): {**supported, "reason": "twin"},
        }
        refusal = "required capability not supported: read"  # none is owned
        self.refuses(refusal, capabilities=capabilities)
        before = self.files()
        with self.assertRaisesRegex(ContractError, f"^{refusal}$"):
            self.claim("B", capabilities=capabilities)
        self.assertEqual(self.files(), before)
        self.retry()
        self.assertEqual(self.fresh_status(), self.status())

    def test_a_declaration_that_lies_about_itself_is_not_published(self) -> None:
        class Supported(str):
            def __eq__(self, other: object) -> bool:
                return other == "supported" or str.__eq__(self, other)

            __hash__ = str.__hash__

        class Blank(str):
            def strip(self, *args: Any) -> str:
                return "reason"

        for label, declaration in (
            ("status", {"status": Supported("unsupported"), "reason": "adapter"}),
            ("reason", {"status": "supported", "reason": Blank("  ")}),
        ):
            capabilities = {**CAPABILITIES, "local_execution_only": declaration}
            with self.subTest(label):
                self.refuses(
                    "required capability not supported: local_execution_only",
                    capabilities=capabilities,
                )
                before = self.files()
                with self.assertRaises(ContractError):
                    self.claim("B", capabilities=capabilities)
                self.assertEqual(self.files(), before)
        self.retry()
        self.assertEqual(self.fresh_status(), self.status())

    def test_a_blocking_gate_issue_refuses_a_retry_of_a_claimed_task(self) -> None:
        self.publish_report(1)
        issue = {"description": "stop", "run_wide": True}
        self.publish_gate(
            1,
            [
                gate_task("A", "ineligible"),
                gate_task("B", "pending"),
                gate_task("W", "pending"),
            ],
            issues=[issue],
        )
        self.refuses("latest gate lists a run-wide issue")


class AuthorityTests(RetryCase):
    def revise(self, tasks: list[dict[str, Any]] | None = None, number: int = 2) -> Any:
        decision, applicability = self.approve(f"d{number}")
        head = self.new_revision(
            number,
            decision,
            applicability,
            tasks or [task("A"), task("B"), write_task("W", ["out.txt"])],
        )
        return head

    def assess(self, head: Any, verdict: str = "compatible", after: int = 1) -> None:
        self.publish_report(1)
        entry = gate_task("A", "ineligible")
        failed = self.stored(f"tasks/A/results/{after}.json")
        entry["carry_forward"] = {
            "purpose": "retry_checkpoint",
            "verdict": verdict,
            "reason": "Checkpoint remains valid.",
            "source_result_ref": failed.ref,
            "source_result_digest": failed.digest,
            "target_workorder_ref": head.ref,
            "target_workorder_digest": head.digest,
        }
        self.publish_gate(
            1, [entry, gate_task("B", "pending"), gate_task("W", "pending")]
        )

    def test_a_stale_head_is_refused_after_a_revision(self) -> None:
        old = self.expected()
        self.revise()
        self.refuses(STALE_HEAD, **old)

    def test_a_task_the_head_removed_cannot_be_retried(self) -> None:
        self.revise([task("B"), write_task("W", ["out.txt"])])
        self.refuses(NOT_IN_HEAD)

    def test_changed_authority_needs_a_compatible_checkpoint_assessment(self) -> None:
        head = self.revise()
        self.refuses(UNASSESSED)
        self.assess(head, "incompatible")
        self.refuses(UNASSESSED)

    def test_a_compatible_assessment_admits_the_retry_and_replays_later(self) -> None:
        head = self.revise()
        self.assess(head)
        claim = self.retry()
        gate = self.stored("gates/1.json")
        self.assertEqual(
            (claim.record["gate_ref"], claim.record["gate_digest"]),
            (gate.ref, gate.digest),
        )
        self.finish("A", "succeeded")
        # A later report and gate that carry no assessment never invalidate the claim.
        self.publish_report(2)
        self.publish_gate(
            2,
            [
                gate_task("A", "ineligible"),
                gate_task("B", "pending"),
                gate_task("W", "pending"),
            ],
        )
        self.assertEqual(self.fresh_status(), self.status())

    def test_removal_and_reintroduction_do_not_reset_the_budget(self) -> None:
        self.fail_again()
        others = [task("B"), write_task("W", ["out.txt"])]
        self.revise(others)
        head = self.revise([task("A"), *others], number=3)
        self.assess(head, after=2)
        self.assertEqual(self.retry().record["attempt_seq"], 3)
        self.finish("A", "failed")
        self.refuses("attempt limit exceeded: A")

    def test_a_governing_path_that_changed_digest_cannot_be_carried(self) -> None:
        raw = b"revised requirements\n"
        (self.root / "docs/spec.md").write_bytes(raw)
        git(self.root, "commit", "-qam", "change requirements")
        self.inputs = [
            {"ref": "docs/spec.md", "digest": hashlib.sha256(raw).hexdigest()}
        ]
        head = self.revise()
        self.assess(head)
        self.refuses("retry changes a governing input: A")


class ContentionTests(RetryCase):
    def test_competing_identical_requests_publish_exactly_one_claim(self) -> None:
        contenders = 4
        start = threading.Barrier(contenders)
        outcomes: list[Any] = []

        def attempt() -> None:
            start.wait(timeout=30)
            try:
                outcomes.append(self.retry())
            except BaseException as exc:  # every contender must be accounted for
                outcomes.append(exc)

        threads = [threading.Thread(target=attempt) for _ in range(contenders)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertEqual(len(outcomes), contenders)
        refused = [o for o in outcomes if isinstance(o, BaseException)]
        won = [o for o in outcomes if not isinstance(o, BaseException)]
        self.assertEqual([str(o) for o in refused], ["claim has no result: A"] * 3)
        self.assertEqual(len(won), 1)
        self.assertEqual(won[0].ref, self.stored("tasks/A/claims/2.json").ref)
        self.assertFalse((self.run_dir / "tasks/A/claims/3.json").exists())
        self.assertEqual(self.fresh_status(), self.status())


class ClosedRunTests(RetryBase):
    def test_a_bad_task_identity_does_not_outrank_a_closed_run(self) -> None:
        self.start([task("A")])
        self.claim("A")
        self.finish("A")
        self.close_run()
        self.refuses("Run is closed by an Outcome", ["A"])


class DependentBase(RetryBase):
    """A failed dependent is retried after authority changed: one gate carries both
    the dependency's reuse assessment and the retry's checkpoint assessment."""

    def setUp(self) -> None:
        super().setUp()
        dependent = task("D", depends_on=["P"])
        self.start([task("P"), dependent])
        self.claim("P")
        self.good = self.finish("P")
        self.publish_report(1)
        self.publish_gate(
            1, [gate_task("P", "eligible", self.good), gate_task("D", "pending")]
        )
        self.claim("D")
        self.failed = self.finish("D", "failed")
        decision, applicability = self.approve("d2")
        self.head = self.new_revision(
            2, decision, applicability, [task("P"), dependent]
        )

    def gate(
        self,
        *,
        dependency: str,
        checkpoint: bool,
        number: int = 2,
        verdict: str = "compatible",
    ) -> Any:
        self.publish_report(number)
        entry = gate_task(
            "P", dependency, self.good if dependency == "eligible" else None
        )
        if dependency == "eligible":
            entry["carry_forward"] = reuse_assessment(self.good, self.head)
        retried = gate_task("D", "ineligible")
        if checkpoint:
            retried["carry_forward"] = {
                **reuse_assessment(self.failed, self.head),
                "purpose": "retry_checkpoint",
                "verdict": verdict,
            }
        return self.publish_gate(number, [entry, retried])


class DependentRetryTests(DependentBase):
    def test_each_authorization_is_needed_and_both_from_one_gate_admit(self) -> None:
        # The revision changed authority; gate 1 predates it and assesses nothing.
        self.refuses("predecessor result needs a current reuse assessment: P", "D")
        self.gate(dependency="pending", checkpoint=True)
        self.refuses("predecessor is not eligible: P", "D")
        self.gate(dependency="eligible", checkpoint=False, number=3)
        self.refuses(UNASSESSED, "D")
        self.gate(dependency="eligible", checkpoint=True, number=4)
        claim = self.retry("D")
        common = self.stored("gates/4.json")
        self.assertEqual(
            (claim.record["gate_ref"], claim.record["gate_digest"]),
            (common.ref, common.digest),
        )
        self.finish("D", "succeeded")
        # A later gate that carries neither assessment never invalidates the claim.
        self.publish_report(5)
        self.publish_gate(5, [gate_task("P", "pending"), gate_task("D", "ineligible")])
        self.assertEqual(self.fresh_status(), self.status())


class ReadinessModeTests(RetryCase):
    def test_retry_mode_omits_only_the_already_claimed_reason(self) -> None:
        from kapisch_core import _multi_task_status as status
        from kapisch_core._multi_task_records import open_run
        from kapisch_core._multi_task_snapshot import load_snapshot

        snap = load_snapshot(open_run(self.root, self.run_ref, self.root))
        self.assertEqual(status.readiness_reasons(snap, "A"), [status.ALREADY_CLAIMED])
        self.assertEqual(status.readiness_reasons(snap, "A", retry=True), [])
        self.assertEqual(
            status.readiness_reasons(snap, "Z", retry=True), [status.NOT_IN_HEAD]
        )


if __name__ == "__main__":
    unittest.main()
