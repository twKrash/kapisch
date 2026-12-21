"""What one attempt left behind: Git output diff, evidence hashing and violations."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path

from ._multi_task_schema import OUTSIDE_TARGETS as _OUTSIDE_TARGETS
from ._multi_task_schema import within_write_targets
from ._task_artifacts import _REF, ContractError
from ._task_governing_inputs import _git_environment

ANCESTOR_FAILED = "base_commit is not an ancestor of the workspace HEAD"
GIT_ANCESTOR_FAILED = "Git failed while checking the base commit"
GIT_DIFF_FAILED = "Git failed while reading tracked changes"
GIT_UNTRACKED_FAILED = "Git failed while listing untracked files"
INVALID_OUTPUT_PATH = "workspace path is not valid UTF-8"
UNREADABLE_FILE = "cannot read a regular file for hashing"
OUTPUT_SYMLINK = "output is a symlink"
OUTPUT_SPECIAL = "output is a special file"
EVIDENCE_SYMLINK = "evidence is a symlink"
EVIDENCE_SPECIAL = "evidence is a special file"
EVIDENCE_REF = "evidence ref is not portable"

_EXCLUDE_KAPISCH = ":(exclude).kapisch"


def _git_code(root: Path, failure: str, *args: str) -> tuple[int, bytes]:
    """Run Git and return its exit code; ``_git_bytes`` would hide it (V2R-104)."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            env=_git_environment(exact=True),
        )
    except OSError as exc:
        raise ContractError(failure) from exc
    return done.returncode, done.stdout


def require_ancestor(source: Path, base_commit: str) -> None:
    """``base_commit`` must be an ancestor of the workspace HEAD: 0 yes, 1 no."""
    code, _ = _git_code(
        source, GIT_ANCESTOR_FAILED, "merge-base", "--is-ancestor", base_commit, "HEAD"
    )
    if code == 1:
        raise ContractError(ANCESTOR_FAILED)
    if code != 0:
        raise ContractError(GIT_ANCESTOR_FAILED)


def _path(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError(INVALID_OUTPUT_PATH) from exc


def workspace_changes(source: Path, base_commit: str) -> list[tuple[str, str]]:
    """Every path that differs from ``base_commit`` as ``(kind, path)``, sorted.

    Tracked paths come from the working tree (index-only state is not tracked,
    V2R-102). Untracked paths honour only ``.gitignore`` files in the workspace, so a
    machine-global or ``.git/info/exclude`` rule cannot hide a write (V2R-103).
    ``.kapisch/`` is always excluded.
    """
    code, tracked = _git_code(
        source,
        GIT_DIFF_FAILED,
        "diff",
        "--no-renames",
        "--no-ext-diff",
        "--name-status",
        "-z",
        base_commit,
        "--",
        ".",
        _EXCLUDE_KAPISCH,
    )
    if code != 0:
        raise ContractError(GIT_DIFF_FAILED)
    code, untracked = _git_code(
        source,
        GIT_UNTRACKED_FAILED,
        "ls-files",
        "-z",
        "--others",
        "--exclude-per-directory=.gitignore",
        "--",
        ".",
        _EXCLUDE_KAPISCH,
    )
    if code != 0:
        raise ContractError(GIT_UNTRACKED_FAILED)
    fields = tracked.split(b"\0")[:-1]
    changes = {
        _path(path): "deletion" if status == b"D" else "file"
        for status, path in zip(fields[::2], fields[1::2], strict=True)
    }
    # Git lists an untracked nested repository as ``dir/``; the persisted path has no slash.
    changes.update(
        {_path(path.removesuffix(b"/")): "file" for path in untracked.split(b"\0")[:-1]}
    )
    return [(kind, path) for path, kind in sorted(changes.items())]


def has_staged_changes(source: Path, base_commit: str) -> bool:
    """Whether the index differs from ``base_commit`` outside ``.kapisch/``."""
    code, _ = _git_code(
        source,
        GIT_DIFF_FAILED,
        "diff",
        "--cached",
        "--quiet",
        "--no-ext-diff",
        base_commit,
        "--",
        ".",
        _EXCLUDE_KAPISCH,
    )
    if code not in (0, 1):
        raise ContractError(GIT_DIFF_FAILED)
    return code == 1


def _inspect(path: str) -> tuple[str, str | None]:
    """Classify ``path`` without following a symlink; hash a regular file."""
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        # A parent that became a file leaves the old child absent, not unreadable.
        return "missing", None
    if stat.S_ISLNK(mode):
        return "symlink", None
    if not stat.S_ISREG(mode):
        return "special", None
    try:
        return "regular", hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as exc:
        raise ContractError(UNREADABLE_FILE) from exc


def workspace_outputs(
    source: Path, base_commit: str, targets: list[str]
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """``(outputs, scope_violations)`` for a write attempt (§4.4)."""
    outputs: list[dict[str, str]] = []
    violations: list[dict[str, str]] = []
    for kind, path in workspace_changes(source, base_commit):
        state, digest = _inspect(str(source / path))
        if kind == "deletion" or state == "missing":
            output = {"path": path, "kind": "deletion"}
        else:
            output = {"path": path, "kind": "file"}
            if digest is not None:
                output["sha256"] = digest
        outputs.append(output)
        if state == "symlink":
            violations.append({"path": path, "reason": OUTPUT_SYMLINK})
        elif state == "special":
            violations.append({"path": path, "reason": OUTPUT_SPECIAL})
        if not within_write_targets(path, targets):
            violations.append({"path": path, "reason": _OUTSIDE_TARGETS})
    return outputs, violations


def _printable(name: str) -> str:
    """A path that survives JSON even when the file name is not valid UTF-8."""
    return os.fsencode(name).decode("utf-8", "backslashreplace")


def _evidence_entry(
    ref: str, full: str
) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """``(evidence, violation)`` for one file under the output directory."""
    state, digest = _inspect(full)
    reason = {"symlink": EVIDENCE_SYMLINK, "special": EVIDENCE_SPECIAL}.get(state)
    if reason is None and not _REF.fullmatch(ref):
        reason = EVIDENCE_REF
    if reason is not None:
        return None, {"path": ref, "reason": reason}
    return ({"ref": ref, "sha256": digest} if digest is not None else None), None


def _symlinked_directories(
    current: str, names: list[str], prefix: str
) -> list[dict[str, str]]:
    """``os.walk`` lists a symlinked directory but never follows it."""
    return [
        {"path": prefix + _printable(name), "reason": EVIDENCE_SYMLINK}
        for name in sorted(names)
        if os.path.islink(os.path.join(current, name))
    ]


def collect_evidence(
    output_dir: Path, output_ref: str
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Hash each regular, portably named file under ``output_dir`` once (§4.4).

    A missing directory is ``[]``. A symlink, a special file or a name that is not a
    portable ref is a violation, never evidence.
    """
    evidence: list[dict[str, str]] = []
    violations: list[dict[str, str]] = []
    if os.path.islink(output_dir):
        return [], [{"path": output_ref.rstrip("/"), "reason": EVIDENCE_SYMLINK}]
    if not os.path.isdir(output_dir):
        return [], []
    for current, directories, files in os.walk(output_dir, onerror=_raise_walk_error):
        relative = os.path.relpath(current, output_dir)
        prefix = (
            output_ref if relative == "." else f"{output_ref}{_printable(relative)}/"
        )
        violations.extend(_symlinked_directories(current, directories, prefix))
        for name in sorted(files):
            found, bad = _evidence_entry(
                prefix + _printable(name), os.path.join(current, name)
            )
            evidence.extend([found] if found else [])
            violations.extend([bad] if bad else [])
    return evidence, violations


def _raise_walk_error(error: OSError) -> None:
    raise ContractError(UNREADABLE_FILE) from error
