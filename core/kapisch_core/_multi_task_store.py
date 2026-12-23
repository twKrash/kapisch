"""Run paths, slot loaders and the one publish helper for expanded Runs.

Layering: this module sits at the bottom of the ``_multi_task_*`` stack and imports
no sibling. Callers hold the Run lock (``locked``) around every ``publish``.
"""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ContextManager, Iterator

from . import storage
from ._locking import _locked
from ._task_artifacts import (
    ContractError,
    _load_with_digest,
    _object_without_duplicate_keys,
    _required_id,
    _serialize_json,
)

CLOSED = "Run is closed by an Outcome"
DIFFERENT_BYTES = "record already exists with different bytes"
MISSING_RUN = "Run directory is missing"
UNEXPECTED_ENTRY = "unexpected entry in Run directory"
SLOT_GAP = "record slots are not contiguous from 1"
GATE_WITHOUT_REPORT = "gate has no matching aggregation report"
UNREADABLE_TARGET = "record target is unreadable or not a regular file"
PERSIST_FAILED = "could not persist record"
SERIALIZE_FAILED = "could not serialize record"
NOT_AN_OBJECT = "record must be a JSON object"
RESULT_WITHOUT_CLAIM = "result exists without a claim"

_TASK_SUBDIRECTORIES = frozenset({"claims", "results", "observations", "outputs"})
_ROOT_FILES = frozenset({"run.json", "outcome.json"})
_ROOT_DIRECTORIES = frozenset(
    {"workorders", "applicability", "decisions", "tasks", "aggregations", "gates"}
)
_HEX = frozenset("0123456789abcdef")


@dataclass(frozen=True)
class RunPaths:
    """A validated expanded Run: resolved roots plus the Run identity."""

    state: Path
    source: Path
    run_id: str

    @property
    def directory(self) -> str:
        return f".kapisch/runs/{self.run_id}"


@dataclass(frozen=True)
class Stored:
    """One immutable record with its portable ref and SHA-256 over its raw bytes."""

    ref: str
    digest: str
    record: dict[str, Any]


@dataclass(frozen=True)
class Attempt:
    """One published claim, the result that ended it, if any, and what was later
    observed about the uncertain effects of that result."""

    claim: Stored
    result: Stored | None = None
    observations: tuple[Stored, ...] = ()


@dataclass(frozen=True)
class TaskRecords:
    """A task's attempts in slot order; empty before its first claim."""

    attempts: tuple[Attempt, ...] = ()

    @property
    def first_claim(self) -> Stored | None:
        """The claim that froze the task entry."""
        return self.attempts[0].claim if self.attempts else None

    @property
    def tip(self) -> Attempt | None:
        """The newest attempt; open when it has no result."""
        return self.attempts[-1] if self.attempts else None


def require_object(value: Any) -> dict[str, Any]:
    """Public entry points accept only JSON objects."""
    if not isinstance(value, dict):
        raise ContractError(NOT_AN_OBJECT)
    return value


def owned_json(value: Any) -> dict[str, Any]:
    """A plain-JSON copy of a public input: what is validated is what is published.

    Round-tripping the canonical bytes drops subclass behavior (an overridden
    ``__eq__``), later mutation by the caller, and non-JSON values.
    """
    try:
        record = require_object(value)
        return json.loads(
            _serialize_json(record, SERIALIZE_FAILED),
            object_pairs_hook=_object_without_duplicate_keys,
        )
    except ContractError:
        raise
    except Exception as exc:  # caller mapping callbacks; not process control
        raise ContractError(SERIALIZE_FAILED) from exc


def owned_json_outcome(
    value: Any,
) -> tuple[dict[str, Any] | None, ContractError | None]:
    """Convert before taking a lock, so caller callbacks cannot reenter it; the
    failure is raised inside, at its place in the refusal order."""
    try:
        return owned_json(value), None
    except ContractError as exc:
        return None, exc


def locked(run: RunPaths) -> ContextManager[None]:
    return _locked(run.state, run.run_id)


def canonical_digest(record: dict[str, Any]) -> str:
    """SHA-256 over the canonical bytes ``publish`` would write for ``record``."""
    return hashlib.sha256(_serialize_json(record, SERIALIZE_FAILED)).hexdigest()


@contextmanager
def open_for_write(run: RunPaths) -> Iterator[None]:
    """Take the Run lock, then refuse a closed Run before any validation runs."""
    with locked(run):
        if is_closed(run):
            raise ContractError(CLOSED)
        check_run_root(run)
        yield


@contextmanager
def _below(run: RunPaths, relative: str = "", *, create: bool = False) -> Iterator[int]:
    """Open a directory under the Run without following symlinks.

    A missing ``relative`` directory raises ``FileNotFoundError`` unless ``create``.
    """
    fds: list[int] = []
    try:
        fds.append(os.open(os.fspath(run.state), storage._DIRECTORY_FLAGS))
        for part in (".kapisch", "runs", run.run_id):
            fds.append(storage._open_dir(fds[-1], part))
    except OSError as exc:
        storage._close(fds)
        raise ContractError(MISSING_RUN) from exc
    try:
        for part in filter(None, relative.split("/")):
            fds.append(storage._open_dir(fds[-1], part, create=create))
    except FileNotFoundError:
        storage._close(fds)
        raise
    except OSError as exc:
        storage._close(fds)
        raise ContractError(UNEXPECTED_ENTRY) from exc
    try:
        yield fds[-1]
    finally:
        storage._close(fds)


def _present(directory: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def is_closed(run: RunPaths) -> bool:
    with _below(run) as directory:
        return _present(directory, "outcome.json")


def _read_existing(directory: int, name: str) -> bytes | None:
    try:
        return storage._read_file(directory, name)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ContractError(UNREADABLE_TARGET) from exc


def publish(run: RunPaths, relative: str, record: dict[str, Any]) -> Stored:
    """Write one immutable record; the caller holds the Run lock.

    The closed check runs first, so nothing publishes once ``outcome.json`` exists,
    not even a byte-identical retry. While open, identical bytes are a no-op.
    """
    data = _serialize_json(record, SERIALIZE_FAILED)
    if is_closed(run):
        raise ContractError(CLOSED)
    parent, _, name = relative.rpartition("/")
    with _below(run, parent, create=True) as directory:
        existing = _read_existing(directory, name)
        if existing is None:
            try:
                storage._atomic_write_at(directory, name, data, replace=False)
            except OSError as exc:
                raise ContractError(PERSIST_FAILED) from exc
        elif existing != data:
            raise ContractError(DIFFERENT_BYTES)
    return Stored(
        f"{run.directory}/{relative}", hashlib.sha256(data).hexdigest(), record
    )


def _is_scratch(name: str) -> bool:
    """Helper scratch is ``.<name>.<24 lowercase hex>.tmp``."""
    stem, _, token = name[1:-4].rpartition(".")
    return (
        name.startswith(".")
        and name.endswith(".tmp")
        and bool(stem)
        and len(token) == 24
        and set(token) <= _HEX
    )


def _is_id(value: str) -> bool:
    try:
        _required_id({"id": value}, "id", "identity")
    except ContractError:
        return False
    return True


def _slot_number(name: str) -> int | None:
    stem, dot, suffix = name.partition(".")
    if suffix != "json" or not dot or not (stem.isascii() and stem.isdecimal()):
        return None
    number = int(stem)
    return number if number >= 1 and str(number) == stem else None


def _list(
    run: RunPaths, relative: str, accept: Callable[[str, str], bool]
) -> list[str]:
    """Sorted entry names; scratch is skipped and any other entry must be accepted."""
    names: list[str] = []
    try:
        with _below(run, relative) as directory, os.scandir(directory) as entries:
            for entry in entries:
                kind = _entry_kind(entry)
                if kind == "file" and _is_scratch(entry.name):
                    continue
                if kind is None or not accept(entry.name, kind):
                    raise ContractError(f"{UNEXPECTED_ENTRY}: {relative}/{entry.name}")
                names.append(entry.name)
    except FileNotFoundError:
        return []
    return sorted(names)


def _entry_kind(entry: os.DirEntry[str]) -> str | None:
    if entry.is_symlink():
        return None
    if entry.is_dir(follow_symlinks=False):
        return "dir"
    return "file" if entry.is_file(follow_symlinks=False) else None


def _load(run: RunPaths, relative: str) -> Stored:
    ref = f"{run.directory}/{relative}"
    record, digest = _load_with_digest(run.state, ref, require_digest=False)
    return Stored(ref, digest, record)


def load_numbered(
    run: RunPaths, directory: str, *, sparse: bool = False
) -> list[Stored]:
    """Load ``<directory>/<n>.json`` ascending; non-sparse slots start at 1 with no gap."""
    names = _list(
        run,
        directory,
        lambda name, kind: kind == "file" and _slot_number(name) is not None,
    )
    numbers = sorted(n for name in names if (n := _slot_number(name)) is not None)
    if not sparse and numbers != list(range(1, len(numbers) + 1)):
        raise ContractError(SLOT_GAP)
    return [_load(run, f"{directory}/{number}.json") for number in numbers]


def slot_number(stored: Stored) -> int:
    """The ``<n>`` of a record loaded from a numbered directory."""
    number = _slot_number(stored.ref.rpartition("/")[2])
    if number is None:
        raise ContractError(UNEXPECTED_ENTRY)
    return number


def load_gates(run: RunPaths) -> list[Stored]:
    """Gates are sparse, but each judges an existing ``aggregations/<n>.json``."""
    gates = load_numbered(run, "gates", sparse=True)
    reports = {slot_number(report) for report in load_numbered(run, "aggregations")}
    if any(slot_number(gate) not in reports for gate in gates):
        raise ContractError(GATE_WITHOUT_REPORT)
    return gates


def load_decisions(run: RunPaths) -> list[Stored]:
    """Decisions are keyed by ID: ``decisions/<decision_id>.json``."""
    names = _list(
        run,
        "decisions",
        lambda name, kind: (
            kind == "file" and name.endswith(".json") and _is_id(name[: -len(".json")])
        ),
    )
    return [_load(run, f"decisions/{name}") for name in names]


def check_run_root(run: RunPaths) -> None:
    """The Run directory holds only the envelope, the Outcome and the record directories."""
    _list(
        run,
        "",
        lambda name, kind: (
            (kind == "file" and name in _ROOT_FILES)
            or (kind == "dir" and name in _ROOT_DIRECTORIES)
        ),
    )


def load_outcome(run: RunPaths) -> Stored | None:
    """``outcome.json`` once the Run is closed, else ``None``."""
    return _load(run, "outcome.json") if is_closed(run) else None


def _load_observations(
    run: RunPaths, base: str, results: int
) -> dict[str, tuple[Stored, ...]]:
    """``observations/<n>/<k>.json`` by attempt slot; only an ended attempt has any."""
    slots = {str(number) for number in range(1, results + 1)}
    directory = f"{base}/observations"
    names = _list(run, directory, lambda name, kind: kind == "dir" and name in slots)
    return {
        name: tuple(load_numbered(run, f"{directory}/{name}", sparse=True))
        for name in names
    }


def load_tasks(run: RunPaths) -> dict[str, TaskRecords]:
    """Enumerate ``tasks/<task_id>/`` claims, results and observations.

    Claim and result slots are contiguous from 1 and a result needs its claim. Crash
    leftovers are ignored.
    """
    tasks: dict[str, TaskRecords] = {}
    for task_id in _list(
        run, "tasks", lambda name, kind: kind == "dir" and _is_id(name)
    ):
        base = f"tasks/{task_id}"
        _list(
            run,
            base,
            lambda name, kind: kind == "dir" and name in _TASK_SUBDIRECTORIES,
        )
        claims = load_numbered(run, f"{base}/claims")
        results = load_numbered(run, f"{base}/results")
        if len(results) > len(claims):
            raise ContractError(f"{RESULT_WITHOUT_CLAIM}: {task_id}")
        observed = _load_observations(run, base, len(results))
        tasks[task_id] = TaskRecords(
            tuple(
                Attempt(
                    claim,
                    results[index] if index < len(results) else None,
                    observed.get(str(index + 1), ()),
                )
                for index, claim in enumerate(claims)
            )
        )
    return tasks
