"""Deterministic and configurable fake adapters for the gated-review scenario."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kapisch_core.review_snapshot import snapshot

BEHAVIOURS = (
    "faithful",
    "fail",
    "not-independent",
    "claims-independence",
    "wrong-digest",
    "malformed-provenance",
    "drift",
    "other-evidence",
)

# What either adapter observes about a faithful, independent reviewer.
PROVENANCE = {
    "reviewer_role": "kapisch-reviewer",
    "independent_context": True,
    "read_only": "instructed",
}


@dataclass(frozen=True)
class Handle:
    """One invocation; ``provenance`` is what the adapter observed about a reviewer."""

    invocation: dict[str, Any]
    provenance: dict[str, Any] | None = None


class DeterministicAdapter:
    workspace_id = "ws-deterministic"
    evidence_name = "evidence.txt"
    prose = "deterministic review"
    behaviour = "faithful"

    def capabilities(self) -> dict[str, dict[str, str]]:
        declared = {"status": "supported", "reason": self.prose}
        return {"read": declared, "local_execution_only": declared}

    def start(self, invocation: dict[str, Any]) -> Handle:
        if invocation["role"] == "worker":
            return Handle(invocation)
        independent = self.behaviour not in ("not-independent", "claims-independence")
        return Handle(invocation, {**PROVENANCE, "independent_context": independent})

    def collect(self, handle: Handle) -> bytes:
        role = handle.invocation["role"]
        produce = self._work if role == "worker" else self._review
        return json.dumps(produce(handle)).encode()

    def _work(self, handle: Handle) -> dict[str, Any]:
        output = Path(handle.invocation["output_dir"])
        output.mkdir(parents=True)
        task_id = handle.invocation["task_id"]
        extra = " differently" if self.behaviour == "other-evidence" else ""
        (output / self.evidence_name).write_text(f"{task_id} is done{extra}\n")
        return {"status": "succeeded", "worker_invoked": True, "reason": self.prose}

    def _review(self, handle: Handle) -> dict[str, Any]:
        requested = handle.invocation["target"]
        repo = Path(handle.invocation["repo"])
        before = snapshot(repo)
        after = snapshot(repo)
        # Drift is simulated: a reviewer never writes to the checkout.
        if self.behaviour == "drift":
            after = {**after, "working_tree_digest": "0" * 64}
        if before != after or before["head"] != requested["revision"]["head"]:
            return {"blocker": "the reviewed state changed"}
        revision = {"base": requested["revision"]["base"], **after}
        if self.behaviour == "wrong-digest":
            revision["working_tree_digest"] = "0" * 64
        provenance = dict(handle.provenance or {})
        if self.behaviour == "claims-independence":
            provenance["independent_context"] = True
        if self.behaviour == "malformed-provenance":
            del provenance["read_only"]
        verdict = "fail" if self.behaviour == "fail" else "pass"
        return {
            "version": "review_report/1",
            "target": {**requested, "revision": revision},
            "lenses": [
                {
                    "lens": lens,
                    "verdict": verdict,
                    "criteria": ["The task's acceptance criteria are met."],
                    "evidence": [self.prose],
                }
                for lens in handle.invocation["lenses"]
            ],
            "findings": [],
            "unresolved_issues": [],
            "recommendation": self.prose,
            "escalation": [],
            "verification_done": [self.prose],
            "verification_omitted": [],
            "limitations": [],
            "provenance": provenance,
        }


class FakeAdapter(DeterministicAdapter):
    """Same protocol, other host-specific names, and one configurable behaviour."""

    workspace_id = "ws-fake"
    evidence_name = "fake-output.log"
    prose = "fake review"

    def __init__(self, behaviour: str = "faithful") -> None:
        if behaviour not in BEHAVIOURS:
            raise ValueError(f"unknown fake behaviour: {behaviour}")
        self.behaviour = behaviour
