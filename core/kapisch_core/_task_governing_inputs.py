"""Freshness validation for tracked Git inputs to task WorkOrders."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

from ._task_artifacts import _DIGEST, _REF, ContractError, _resolve


def _git_environment(*, exact: bool = False) -> dict[str, str]:
    """Drop inherited GIT_* overrides so Git resolves only the explicit root.

    Exact checkpoint reads also disable replacement objects and lazy promisor
    fetches; legacy single-task validation keeps its original environment.
    """
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    if exact:
        env["GIT_NO_LAZY_FETCH"] = "1"
        env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def _git(root: Path, *args: str, exact: bool = False) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            capture_output=True,
            text=True,
            env=_git_environment(exact=exact),
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ContractError("cannot validate current Git inputs") from exc
    return result.stdout.strip()


def _git_bytes(root: Path, *args: str, exact: bool = False) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            capture_output=True,
            env=_git_environment(exact=exact),
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ContractError("cannot validate current Git inputs") from exc
    return result.stdout


def _validated_input_record(item: Any) -> tuple[str, str]:
    if not isinstance(item, dict) or set(item) != {"ref", "digest"}:
        raise ContractError("malformed governing Git input")
    ref, digest = item["ref"], item["digest"]
    if (
        not isinstance(ref, str)
        or not _REF.fullmatch(ref)
        or ".." in ref.split("/")
        or not isinstance(digest, str)
        or not _DIGEST.fullmatch(digest)
    ):
        raise ContractError("malformed governing Git input")
    return ref, digest


def _validate_current_input(
    root: Path, ref: str, digest: str, commit: str = "HEAD", *, exact: bool = False
) -> None:
    path = _resolve(root / ref, "governing input")
    if not path.is_relative_to(root):
        raise ContractError("governing Git input escapes project root")
    _git(root, "ls-files", "--error-unmatch", "--", ref, exact=exact)
    try:
        current = path.read_bytes()
        committed = _git_bytes(root, "show", f"{commit}:{ref}", exact=exact)
        staged = _git_bytes(root, "show", f":{ref}", exact=exact)
    except OSError as exc:
        raise ContractError("current governing inputs require reassessment") from exc
    if (
        hashlib.sha256(committed).hexdigest() != digest
        or hashlib.sha256(staged).hexdigest() != digest
        or hashlib.sha256(current).hexdigest() != digest
    ):
        raise ContractError("current governing inputs require reassessment")


def _validated_governing_inputs(inputs: Any) -> tuple[tuple[str, str], ...]:
    """Validate snapshot shape without consulting current Git or file bytes."""
    if not isinstance(inputs, list) or not inputs:
        raise ContractError("work order requires governing Git inputs")
    seen_refs = set()
    records = []
    for item in inputs:
        ref, digest = _validated_input_record(item)
        if ref in seen_refs:
            raise ContractError("duplicate governing Git input")
        seen_refs.add(ref)
        records.append((ref, digest))
    return tuple(records)


def merge_governing_inputs(bound: dict[str, str], inputs: Any) -> dict[str, str] | None:
    """Merge inputs into a checkpoint's bindings; None if a path changed digest."""
    merged = dict(bound)
    for ref, digest in _validated_governing_inputs(inputs):
        if ref in merged and merged[ref] != digest:
            return None
        merged[ref] = digest
    return merged


def _validate_governing_inputs(
    source_root: Path, inputs: Any, commit: str = "HEAD", *, exact: bool = False
) -> None:
    for ref, digest in _validated_governing_inputs(inputs):
        _validate_current_input(source_root, ref, digest, commit, exact=exact)
