"""Deterministic fake reviewer and plain-JSON review targets."""

from __future__ import annotations

from typing import Any


def revision_target() -> dict[str, Any]:
    return {
        "kind": "revision",
        "base": "a" * 40,
        "head": "b" * 40,
        "working_tree_digest": "c" * 64,
    }


def artifact_target() -> dict[str, Any]:
    return {
        "kind": "artifacts",
        "artifacts": [{"ref": "docs/plan.md", "version": "3", "digest": "d" * 64}],
        "governing_sources": [
            {"ref": "docs/spec.md", "version": "7", "digest": "e" * 64}
        ],
    }


def attempt_target(result: Any, base: str) -> dict[str, Any]:
    """Target a stored result: anything with ``ref``, ``digest`` and ``record``."""
    return {
        "kind": "attempt",
        "task_id": result.record["task_id"],
        "result_ref": result.ref,
        "result_digest": result.digest,
        "revision": {"base": base, "head": base, "working_tree_digest": "c" * 64},
    }


def fake_report(
    target: dict[str, Any],
    *,
    lens: str = "testing_verification",
    verdict: str = "pass",
    independent: bool = True,
) -> dict[str, Any]:
    return {
        "version": "review_report/1",
        "target": target,
        "lenses": [
            {
                "lens": lens,
                "verdict": verdict,
                "criteria": ["The behavior is exercised at the public boundary."],
                "evidence": ["tests/test_example.py:42; focused suite passed."],
            }
        ],
        "findings": [],
        "unresolved_issues": [],
        "recommendation": "Continue.",
        "escalation": [],
        "verification_done": ["focused suite"],
        "verification_omitted": [],
        "limitations": [],
        "provenance": {
            "reviewer_role": "kapisch-reviewer",
            "independent_context": independent,
            "read_only": "instructed",
        },
    }


def finding(
    finding_id: str = "F1",
    *,
    lens: str = "testing_verification",
    severity: str = "P2",
    blocking: bool = True,
    restriction: str = "none",
) -> dict[str, Any]:
    return {
        "finding_id": finding_id,
        "lens": lens,
        "severity": severity,
        "blocking": blocking,
        "confidence": "high",
        "location": "src/example.py:10",
        "trigger": "Empty input.",
        "impact": "The request fails.",
        "evidence": ["src/example.py:10 indexes an empty list."],
        "required_fix": "Return early.",
        "required_regression_coverage": "An empty-input test.",
        "restriction": restriction,
    }
