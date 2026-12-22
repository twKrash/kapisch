"""Fixtures for uncertain remote effects: deterministic adapters only."""

from __future__ import annotations

from typing import Any

from kapisch_core._multi_task_effects import authorization_request, releases
from kapisch_core._multi_task_records import load_history, open_run
from kapisch_core._task_supersession import _validate_supersession_graph
from multi_task_fixtures import task
from test_multi_task_recovery import RecoveryBase

PUSH = {
    "operation": "git push origin 1a2b3c:refs/heads/main",
    "target": "origin refs/heads/main",
}
DEPLOY = {"operation": "deploy release 42", "target": "production"}


class EffectCase(RecoveryBase):
    """Independent tasks A, B, C and E, and D (depends on A); none is claimed."""

    def setUp(self) -> None:
        super().setUp()
        self.start(self.all_tasks())

    def all_tasks(self) -> list[dict[str, Any]]:
        return [*(task(t) for t in "ABCE"), task("D", depends_on=["A"])]

    def report(
        self,
        task_id: str = "A",
        status: str = "failed",
        effects: Any = (PUSH,),
    ) -> Any:
        """Claim the task and end the attempt with these uncertain effects."""
        self.claim(task_id)
        return self.finish(task_id, status, uncertain_effects=list(effects))

    def acknowledge(self, slot: int, task_id: str = "A", **report: Any) -> Any:
        """Report the attempt in ``slot`` again, by its own claim binding."""
        claim = self.stored(f"tasks/{task_id}/claims/{slot}.json")
        return self.api(
            "record_attempt_result",
            task_id,
            {
                "status": "failed",
                "worker_invoked": True,
                "reason": "fixture",
                **report,
            },
            workspace_id="ws-1",
            claim_ref=claim.ref,
            claim_digest=claim.digest,
        )

    def observation_record(
        self,
        result: Any,
        effect: dict[str, str] = PUSH,
        outcome: str = "not_occurred",
        **over: Any,
    ) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "result_ref": result.ref,
            "result_digest": result.digest,
            **effect,
            "outcome": outcome,
            "source": f"fixture journal of the target: {effect['operation']}",
            "capabilities": {
                "authoritative_effect_query": {
                    "status": "supported",
                    "reason": "fixture adapter",
                }
            },
            **over,
        }

    def observe(self, *args: Any, **over: Any) -> Any:
        return self.api(
            "record_effect_observation", self.observation_record(*args, **over)
        )

    def authorize(
        self,
        result: Any,
        effect: dict[str, str] = PUSH,
        decision_id: str = "auth1",
        **over: Any,
    ) -> Any:
        fields = {
            **authorization_request(result, effect),
            "decision_type": "external_effect_authorization",
            "answer": "authorize",
            "governing_inputs": [],
            **over,
        }
        return self.new_decision(decision_id, **fields)

    def supersede(self, target: Any, decision_id: str, **over: Any) -> Any:
        """Publish an unrelated decision that supersedes ``target``."""
        return self.new_decision(decision_id, supersedes=[edge(target)], **over)

    def release(self, result: Any, effect: dict[str, str] = PUSH) -> Any:
        """What a retry published now would bind for this effect, from disk."""
        run = open_run(self.root, self.run_ref, self.root)
        history = load_history(run)
        attempt = next(
            attempt
            for records in history.tasks.values()
            for attempt in records.attempts
            if attempt.result is not None and attempt.result.ref == result.ref
        )
        superseded = _validate_supersession_graph(
            run.state, run.directory, history.decisions
        )
        position = result.record["uncertain_effects"].index(effect)
        return releases(attempt, history.decisions, superseded)[position]


def edge(target: Any) -> dict[str, str]:
    """A ``supersedes`` entry naming ``target``."""
    return {
        "decision_id": target.record["decision_id"],
        "decision_ref": target.ref,
        "decision_digest": target.digest,
    }


def binding(stored: Any) -> dict[str, str]:
    return {"ref": stored.ref, "digest": stored.digest}
