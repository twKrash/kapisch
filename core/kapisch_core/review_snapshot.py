"""Print the Git identity a review report binds: HEAD and a working-tree digest."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import sys
from pathlib import Path

from ._repository_git import capture_untracked
from .repository import RepositoryCaptureError, capture_repository_state


def snapshot(repo: Path) -> dict[str, str]:
    """Digest the current checkout, leaving Run records under ``.kapisch/`` out."""
    untracked = tuple(
        path for path in capture_untracked(repo) if not path.startswith(b".kapisch/")
    )
    state = capture_repository_state(repo, untracked)
    if any(
        not entry.included and not entry.path.startswith(b".kapisch/")
        for entry in state.untracked
    ):
        raise RepositoryCaptureError("repository changed during inspection")
    # The capture lists every untracked path, so excluded entries must go too.
    state = dataclasses.replace(
        state, untracked=tuple(entry for entry in state.untracked if entry.included)
    )
    return {
        "head": state.head,
        "working_tree_digest": hashlib.sha256(state.canonical_bytes()).hexdigest(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -P -m kapisch_core.review_snapshot")
    parser.add_argument("--repo", type=Path, required=True)
    repo = parser.parse_args(argv).repo
    try:
        identity = snapshot(repo)
    except RepositoryCaptureError as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(identity, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
