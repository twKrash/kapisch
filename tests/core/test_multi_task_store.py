"""Store behavior: publish rules, slot rules and root validation."""

from __future__ import annotations

import unittest
from unittest import mock

from kapisch_core import multi_task
from kapisch_core._multi_task_store import (
    RunPaths,
    load_decisions,
    load_gates,
    load_numbered,
    load_tasks,
    locked,
    publish,
    slot_number,
)
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import RepoTestCase, write_json

CLOSED = "^Run is closed by an Outcome$"
SCRATCH = ".1.json.0123456789abcdef01234567.tmp"


class StoreTests(RepoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.paths = RunPaths(self.root, self.root, self.run_id)

    def publish(self, relative: str, record: dict) -> None:
        with locked(self.paths):
            publish(self.paths, relative, record)

    def test_envelope_is_published_and_run_dir_has_no_scratch(self) -> None:
        names = sorted(path.name for path in self.run_dir.iterdir())
        self.assertEqual(names, ["run.json"])

    def test_publish_same_bytes_is_a_noop_and_different_bytes_raise(self) -> None:
        self.publish("decisions/d1.json", {"a": 1})
        self.publish("decisions/d1.json", {"a": 1})
        with self.assertRaisesRegex(
            ContractError, "^record already exists with different bytes$"
        ):
            self.publish("decisions/d1.json", {"a": 2})
        self.assertEqual(
            sorted(path.name for path in (self.run_dir / "decisions").iterdir()),
            ["d1.json"],
        )

    def test_symlinked_target_raises(self) -> None:
        directory = self.run_dir / "decisions"
        directory.mkdir()
        outside = self.scratch / "outside.json"
        write_json(outside, {"a": 1})
        (directory / "d1.json").symlink_to(outside)
        with self.assertRaisesRegex(
            ContractError, "^record target is unreadable or not a regular file$"
        ):
            self.publish("decisions/d1.json", {"a": 1})

    def test_closed_run_refuses_every_publication_even_an_identical_retry(self) -> None:
        self.publish("decisions/d1.json", {"a": 1})
        write_json(self.run_dir / "outcome.json", {"closed": True})
        for relative, record in (
            ("decisions/d1.json", {"a": 1}),
            ("decisions/d2.json", {"a": 1}),
            ("workorders/1.json", {"a": 1}),
        ):
            with self.subTest(relative=relative):
                with self.assertRaisesRegex(ContractError, CLOSED):
                    self.publish(relative, record)

    def test_missing_run_directory_is_refused(self) -> None:
        missing = RunPaths(self.root, self.root, "c0000000-0000-4000-8000-000000000003")
        with self.assertRaisesRegex(ContractError, "^Run directory is missing$"):
            with locked(missing):
                publish(missing, "decisions/d1.json", {})

    def test_numbered_directories_enforce_slot_rules(self) -> None:
        for directory in ("applicability", "workorders", "aggregations"):
            with self.subTest(directory=directory):
                base = self.run_dir / directory
                self.assertEqual(load_numbered(self.paths, directory), [])
                self.publish(f"{directory}/1.json", {"n": 1})
                self.publish(f"{directory}/2.json", {"n": 2})
                (base / SCRATCH).write_text("partial")
                loaded = load_numbered(self.paths, directory)
                self.assertEqual([slot_number(item) for item in loaded], [1, 2])
                self.assertEqual([item.record["n"] for item in loaded], [1, 2])
                (base / "2.json").rename(base / "3.json")
                with self.assertRaisesRegex(
                    ContractError, "^record slots are not contiguous from 1$"
                ):
                    load_numbered(self.paths, directory)
                (base / "3.json").rename(base / "2.json")
                for name in ("01.json", "x.json", "notes.txt"):
                    (base / name).write_text("{}")
                    with self.assertRaisesRegex(
                        ContractError, f"^unexpected entry in Run directory: .*{name}$"
                    ):
                        load_numbered(self.paths, directory)
                    (base / name).unlink()
                (base / "extra").mkdir()
                with self.assertRaisesRegex(ContractError, "unexpected entry"):
                    load_numbered(self.paths, directory)
                (base / "extra").rmdir()
                (base / "4.json").symlink_to(base / "1.json")
                with self.assertRaisesRegex(ContractError, "unexpected entry"):
                    load_numbered(self.paths, directory)

    def test_gates_are_sparse_increasing_and_judge_an_existing_report(self) -> None:
        for number in (1, 2, 3):
            self.publish(f"aggregations/{number}.json", {"n": number})
        self.publish("gates/1.json", {"g": 1})
        self.publish("gates/3.json", {"g": 3})
        gates = load_gates(self.paths)
        self.assertEqual([slot_number(gate) for gate in gates], [1, 3])
        write_json(self.run_dir / "gates/5.json", {"g": 5})
        with self.assertRaisesRegex(
            ContractError, "^gate has no matching aggregation report$"
        ):
            load_gates(self.paths)

    def test_decisions_are_keyed_by_id(self) -> None:
        self.publish("decisions/d1.json", {"a": 1})
        self.assertEqual(
            [item.ref for item in load_decisions(self.paths)],
            [f".kapisch/runs/{self.run_id}/decisions/d1.json"],
        )
        for name in ("notes.txt", ".hidden.json", "bad id.json"):
            with self.subTest(name=name):
                (self.run_dir / "decisions" / name).write_text("{}")
                with self.assertRaisesRegex(ContractError, "unexpected entry"):
                    load_decisions(self.paths)
                (self.run_dir / "decisions" / name).unlink()

    def test_task_directories_ignore_crash_leftovers_and_refuse_strays(self) -> None:
        self.assertEqual(load_tasks(self.paths), {})
        (self.run_dir / "tasks/t1/claims").mkdir(parents=True)
        (self.run_dir / "tasks/t1/outputs/a1").mkdir(parents=True)
        (self.run_dir / "tasks/t1/claims" / SCRATCH).write_text("x")
        tasks = load_tasks(self.paths)
        self.assertEqual(list(tasks), ["t1"])
        self.assertEqual(tasks["t1"].attempts, ())
        self.publish("tasks/t1/claims/1.json", {"c": 1})
        self.assertEqual(load_tasks(self.paths)["t1"].first_claim.record, {"c": 1})
        (self.run_dir / "tasks/t1/notes.txt").write_text("stray")
        with self.assertRaisesRegex(ContractError, "unexpected entry"):
            load_tasks(self.paths)
        (self.run_dir / "tasks/t1/notes.txt").unlink()

    def test_attempts_pair_contiguous_claims_with_their_results(self) -> None:
        self.publish("tasks/t1/claims/1.json", {"c": 1})
        self.publish("tasks/t1/results/1.json", {"r": 1})
        self.publish("tasks/t1/claims/2.json", {"c": 2})
        attempts = load_tasks(self.paths)["t1"].attempts
        self.assertEqual(
            [(a.claim.record, a.result and a.result.record) for a in attempts],
            [({"c": 1}, {"r": 1}), ({"c": 2}, None)],
        )
        tasks = load_tasks(self.paths)["t1"]
        self.assertEqual(tasks.tip, attempts[1])
        self.assertEqual(tasks.first_claim, attempts[0].claim)

    def test_attempt_slots_must_be_contiguous_and_canonical(self) -> None:
        self.publish("tasks/t1/claims/1.json", {"c": 1})
        claims = self.run_dir / "tasks/t1/claims"
        (claims / "3.json").write_text("{}")
        with self.assertRaisesRegex(ContractError, "^record slots are not contiguous"):
            load_tasks(self.paths)
        (claims / "3.json").unlink()
        (claims / "01.json").write_text("{}")
        with self.assertRaisesRegex(ContractError, "unexpected entry"):
            load_tasks(self.paths)

    def test_a_result_beyond_the_claims_is_refused(self) -> None:
        self.publish("tasks/t1/claims/1.json", {"c": 1})
        self.publish("tasks/t1/results/1.json", {"r": 1})
        self.publish("tasks/t1/results/2.json", {"r": 2})
        with self.assertRaisesRegex(
            ContractError, "^result exists without a claim: t1$"
        ):
            load_tasks(self.paths)

    def test_only_id_named_directories_and_known_subdirectories_are_accepted(
        self,
    ) -> None:
        for stray in ("tasks/not an id", "tasks/t1/junk"):
            with self.subTest(stray=stray):
                (self.run_dir / stray).mkdir(parents=True)
                with self.assertRaisesRegex(ContractError, "unexpected entry"):
                    load_tasks(self.paths)
                (self.run_dir / stray).rmdir()
        (self.run_dir / "tasks/t1").rmdir()
        (self.run_dir / "tasks/t2").write_text("a file named like a task")
        with self.assertRaisesRegex(ContractError, "unexpected entry"):
            load_tasks(self.paths)

    def test_a_record_that_appears_after_the_read_is_never_replaced(self) -> None:
        (self.run_dir / "decisions").mkdir()
        target = self.run_dir / "decisions/d1.json"
        write_json(target, {"a": 1})
        before = target.read_bytes()
        with mock.patch(
            "kapisch_core._multi_task_store._read_existing", return_value=None
        ):
            with self.assertRaisesRegex(ContractError, "^could not persist record$"):
                self.publish("decisions/d1.json", {"a": 2})
        self.assertEqual(target.read_bytes(), before)

    def test_result_without_claim_is_refused(self) -> None:
        write_json(self.run_dir / "tasks/t1/results/1.json", {"r": 1})
        with self.assertRaisesRegex(
            ContractError, "^result exists without a claim: t1$"
        ):
            load_tasks(self.paths)


class RootTests(RepoTestCase):
    def test_non_git_and_subdirectory_roots_are_rejected(self) -> None:
        plain = self.scratch / "plain"
        plain.mkdir()
        subdirectory = self.root / "docs"
        for label, state in (("non-git", plain), ("subdirectory", subdirectory)):
            with self.subTest(root=label):
                with self.assertRaisesRegex(
                    ContractError, "^invalid state_root/source_root mapping$"
                ):
                    multi_task.create_multi_task_run(state, source_root=self.root)


if __name__ == "__main__":
    unittest.main()
