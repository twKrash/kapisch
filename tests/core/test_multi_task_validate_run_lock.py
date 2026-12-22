"""``task_contract.validate_run`` reads one consistent generation of an expanded Run."""

from __future__ import annotations

import fcntl
import threading
import unittest
from typing import Any, Callable
from unittest.mock import patch

from effect_fixtures import PUSH, EffectCase
from kapisch_core import _multi_task_records, _multi_task_store, task_contract
from kapisch_core._multi_task_records import History, load_history
from kapisch_core._multi_task_store import RunPaths
from multi_task_fixtures import MultiTaskCase, task

WRITER_TIMEOUT = 60


class InterleavedWriterTests(EffectCase):
    """A writer publishes while ``validate_run`` is part-way through its read."""

    def history(self) -> History:
        return load_history(RunPaths(self.root, self.root, self.run_id))

    def run_lock_is_held(self) -> bool:
        path = self.root / ".kapisch/v3/locks" / f"run-{self.run_id}.lock"
        with path.open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def check_read_during(
        self, module: Any, loader: str, write: Callable[[], None]
    ) -> None:
        """Run ``write`` when the reader first reaches ``loader``.

        A reader without the Run lock waits there until the writer has finished. A
        reader holding it goes on, because the writer cannot publish before it ends.
        """
        reader, real_loader = threading.get_ident(), getattr(module, loader)
        failures: list[BaseException] = []
        seen: list[History] = []

        def guarded_write() -> None:
            try:
                write()
            except BaseException as exc:  # reported by the assertion below
                failures.append(exc)

        writer = threading.Thread(target=guarded_write, daemon=True)

        def pausing_loader(*args: Any, **kwargs: Any) -> Any:
            if threading.get_ident() == reader and writer.ident is None:
                held = self.run_lock_is_held()
                writer.start()
                if not held:
                    writer.join(WRITER_TIMEOUT)
                    self.assertFalse(writer.is_alive(), "no interleaving happened")
            return real_loader(*args, **kwargs)

        def recording_load_history(run: RunPaths) -> History:
            history = load_history(run)
            if threading.get_ident() == reader:
                seen.append(history)
            return history

        before = self.history()
        with (
            patch.object(module, loader, pausing_loader),
            patch.object(_multi_task_records, "load_history", recording_load_history),
        ):
            records = task_contract.validate_run(
                self.root, self.run_ref, source_root=self.root
            )
            writer.join(WRITER_TIMEOUT)
        self.assertFalse(writer.is_alive())
        self.assertEqual(failures, [])
        after = self.history()
        self.assertNotEqual(before, after)
        self.assertEqual(len(seen), 1)
        self.assertIn(seen[0], (before, after))
        self.assertEqual(records["workorder"], before.revisions[-1].record)

    def test_an_authorization_and_retry_between_decisions_and_tasks(self) -> None:
        result = self.report()

        def write() -> None:
            self.authorize(result)
            self.retry()

        self.check_read_during(_multi_task_records, "load_tasks", write)

    def test_a_result_and_observation_between_results_and_observations(self) -> None:
        self.claim("A")

        def write() -> None:
            self.observe(self.acknowledge(1, uncertain_effects=[PUSH]))

        self.check_read_during(_multi_task_store, "_load_observations", write)


class SingleReaderTests(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])

    def test_an_unavailable_lock_is_an_os_error_not_an_unlocked_read(self) -> None:
        locks = self.root / ".kapisch/v3/locks"
        locks.rename(locks.with_name("moved"))
        locks.write_text("not a directory")
        with self.assertRaises(OSError):
            task_contract.validate_run(self.root, self.run_ref, source_root=self.root)

    def test_a_closed_run_is_validated_and_left_unchanged(self) -> None:
        self.close_run()
        files = {p: p.read_bytes() for p in self.run_dir.rglob("*") if p.is_file()}
        records = task_contract.validate_run(
            self.root, self.run_ref, source_root=self.root
        )
        self.assertEqual(records["workorder"]["revision_seq"], 1)
        self.assertEqual(
            files,
            {p: p.read_bytes() for p in self.run_dir.rglob("*") if p.is_file()},
        )


if __name__ == "__main__":
    unittest.main()
