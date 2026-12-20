"""``multi_task_status`` reads one consistent generation: it takes the Run lock."""

from __future__ import annotations

import threading
import unittest
from typing import Any

from kapisch_core._multi_task_store import RunPaths, locked
from multi_task_fixtures import MultiTaskCase, task

BLOCKED_FOR = 1.0  # how long a blocked reader is observed; passing never depends on it


class StatusLockTests(MultiTaskCase):
    def setUp(self) -> None:
        super().setUp()
        self.start([task("A")])
        self.paths = RunPaths(self.root, self.root, self.run_id)

    def run_files(self) -> dict[Any, bytes]:
        return {
            path: path.read_bytes()
            for path in self.run_dir.rglob("*")
            if path.is_file()
        }

    def test_a_status_read_waits_for_a_writer_holding_the_run_lock(self) -> None:
        done, outcome = threading.Event(), []

        def read() -> None:
            try:
                outcome.append(self.status())
            except BaseException as exc:  # reported by the assertion below
                outcome.append(exc)
            finally:
                done.set()

        reader = threading.Thread(target=read)
        with locked(self.paths):
            reader.start()
            self.assertFalse(done.wait(timeout=BLOCKED_FOR))
        self.assertTrue(done.wait(timeout=60))
        reader.join(timeout=60)
        self.assertEqual(outcome, [self.fresh_status()])

    def test_a_closed_run_is_still_readable(self) -> None:
        self.close_run()
        status = self.status()
        self.assertTrue(status["closed"])
        self.assertEqual(status, self.fresh_status())

    def test_a_status_read_writes_nothing_to_the_run(self) -> None:
        before = self.run_files()
        self.status()
        self.assertEqual(self.run_files(), before)


if __name__ == "__main__":
    unittest.main()
