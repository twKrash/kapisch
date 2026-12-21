"""Exact checkpoint reads use the strict Git environment; legacy reads keep theirs."""

from __future__ import annotations

import hashlib
import os
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest import mock

from kapisch_core import (
    _multi_task_outputs,
    _task_governing_inputs,
    _task_roots,
    multi_task,
)
from kapisch_core._task_governing_inputs import (
    _git,
    _git_bytes,
    _git_environment,
    _validate_current_input,
    _validate_governing_inputs,
)
from kapisch_core._task_roots import (
    _checkout_root,
    _git_value,
    _resolved_git_path,
    _validated_roots,
)
from kapisch_core.task_contract import ContractError
from multi_task_fixtures import MultiTaskCase, RepoTestCase, task


@contextmanager
def recorded_modes() -> Iterator[list[bool]]:
    """The ``exact`` flag of every Git environment built while the block runs."""
    modes: list[bool] = []
    real = _task_governing_inputs._git_environment

    def record(*, exact: bool = False) -> dict[str, str]:
        modes.append(exact)
        return real(exact=exact)

    with (
        mock.patch.object(_task_governing_inputs, "_git_environment", record),
        mock.patch.object(_task_roots, "_git_environment", record),
        mock.patch.object(_multi_task_outputs, "_git_environment", record),
    ):
        yield modes


class GitEnvironmentTests(unittest.TestCase):
    def test_inherited_git_overrides_are_dropped_in_both_modes(self) -> None:
        with mock.patch.dict(os.environ, {"GIT_DIR": "/nowhere", "PI_KEEP": "1"}):
            loose, exact = _git_environment(), _git_environment(exact=True)
        for env in (loose, exact):
            self.assertNotIn("GIT_DIR", env)
            self.assertEqual(env["PI_KEEP"], "1")

    def test_only_exact_mode_disables_replacement_objects_and_lazy_fetch(self) -> None:
        loose, exact = _git_environment(), _git_environment(exact=True)
        for name in ("GIT_NO_REPLACE_OBJECTS", "GIT_NO_LAZY_FETCH"):
            self.assertNotIn(name, loose)
            self.assertEqual(exact[name], "1")


class ExactPlumbingTests(RepoTestCase):
    """Each helper hands its ``exact`` flag to every Git read it makes."""

    def calls(self) -> dict[str, Callable[..., Any]]:
        root = self.root
        digest = hashlib.sha256((root / "docs/spec.md").read_bytes()).hexdigest()
        item = {"ref": "docs/spec.md", "digest": digest}
        return {
            "_git": lambda **kw: _git(root, "rev-parse", "HEAD", **kw),
            "_git_bytes": lambda **kw: _git_bytes(root, "rev-parse", "HEAD", **kw),
            "_git_value": lambda **kw: _git_value(root, "HEAD", **kw),
            "_resolved_git_path": lambda **kw: _resolved_git_path(
                root, "--git-dir", **kw
            ),
            "_checkout_root": lambda **kw: _checkout_root(root, **kw),
            "_validated_roots": lambda **kw: _validated_roots(root, root, **kw),
            "_validate_current_input": lambda **kw: _validate_current_input(
                root, item["ref"], item["digest"], **kw
            ),
            "_validate_governing_inputs": lambda **kw: _validate_governing_inputs(
                root, [item], **kw
            ),
        }

    def test_legacy_default_never_uses_the_strict_environment(self) -> None:
        for name, call in self.calls().items():
            with self.subTest(name), recorded_modes() as modes:
                call()
                self.assertTrue(modes)
                self.assertFalse(any(modes))

    def test_exact_reads_use_the_strict_environment_throughout(self) -> None:
        for name, call in self.calls().items():
            with self.subTest(name), recorded_modes() as modes:
                call(exact=True)
                self.assertTrue(modes)
                self.assertTrue(all(modes))


class TopLevelResolutionTests(RepoTestCase):
    """Git's top-level answer must resolve strictly, not merely compare equal."""

    def observed(self, answer: str) -> mock._patch[Any]:
        real = _task_roots._git_value

        def observe(root: Any, *args: str, **kwargs: Any) -> str:
            if args == ("--show-toplevel",):
                return answer
            return real(root, *args, **kwargs)

        return mock.patch.object(_task_roots, "_git_value", observe)

    def test_a_top_level_naming_a_missing_directory_is_refused(self) -> None:
        self.assertEqual(_validated_roots(self.root, self.root), (self.root, self.root))
        # ``absent/..`` collapses to the checkout root only if resolution is not strict.
        with self.observed(f"{self.root}/absent/.."):
            with self.assertRaisesRegex(
                ContractError, "^invalid state_root/source_root mapping$"
            ):
                _validated_roots(self.root, self.root)


class MultiTaskFlowIsExactTests(MultiTaskCase):
    def test_run_creation_validates_both_roots_exactly(self) -> None:
        with recorded_modes() as modes:
            run_ref = multi_task.create_multi_task_run(self.root, source_root=self.root)
        multi_task.multi_task_status(self.root, run_ref, source_root=self.root)
        # Root validation reads Git three times for each of the two roots; the shared
        # legacy ``create_run`` that follows keeps its own environment.
        self.assertEqual(modes[:6], [True] * 6)

    def test_every_git_read_of_a_multi_task_run_is_exact(self) -> None:
        with recorded_modes() as modes:
            self.start([task("A")])
            self.claim("A")
            self.finish("A")
            self.status()
            self.close_run()
        self.assertTrue(modes)
        self.assertTrue(all(modes))


if __name__ == "__main__":
    unittest.main()
