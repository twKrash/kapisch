"""Shared cold-replay setup for the test_multi_task_replay_* modules."""

from __future__ import annotations

from typing import Any

from effect_fixtures import PUSH, edge
from kapisch_core._multi_task_effects import authorization_request
from multi_task_fixtures import write_json
from test_multi_task_review_flow import LENS, FlowCase

OUTCOME = (
    "task_contract.validate_outcome(root, run_ref, source_root=root, capabilities={})"
)
_PENDING = {"eligibility": "pending", "reason": "fixture"}


class EvidenceCase(FlowCase):
    def start_tasks(self, *tasks: dict[str, Any]) -> None:
        self.tasks = list(tasks)
        self.decision, self.applicability, _ = self.start(self.tasks)
        self.number, self.results = 0, {}

    def effect_result(self, task_id: str = "a", **report: Any) -> Any:
        self.claim(task_id, f"ws-{task_id}")
        report.setdefault("uncertain_effects", [PUSH])
        self.results[task_id] = self.finish(
            task_id, workspace_id=f"ws-{task_id}", **report
        )
        return self.results[task_id]

    def directed(self, result: Any) -> Any:
        """A failing review of ``result`` and the direction to fix it."""
        report = self.review(result, verdict="fail")
        return self.direction("r1", "review_remediation", report, LENS)

    def authorize(
        self,
        decision_id: str,
        result: Any,
        *supersedes: Any,
        effect: dict[str, str] = PUSH,
    ) -> Any:
        fields: dict[str, Any] = {
            **authorization_request(result, effect),
            "decision_type": "external_effect_authorization",
            "answer": "authorize",
        }
        if supersedes:
            fields["supersedes"] = [edge(target) for target in supersedes]
        return self.new_decision(decision_id, **fields)

    def completion(self) -> dict[str, Any]:
        return {
            "complete": True,
            "reason": "done",
            "decision_set": self.decision_set(),
        }

    def close(self, *accepted: str, cited: tuple[Any, ...] = ()) -> Any:
        self.gate(*accepted, cited=cited, completion=self.completion())
        outcome = self.api("publish_multi_task_outcome")
        self.assertEqual(self.fresh_validate_outcome(), outcome.record)
        return outcome

    def unmark(self, relative: str) -> None:
        """Remove only the review watermark; every other byte keeps its meaning."""
        record = self.stored(relative).record
        del record["review_seq"]
        write_json(self.run_dir / relative, record)

    def assert_cold_refusal(
        self, message: str = "invalid gate record", *, closed: bool = False
    ) -> None:
        self.assert_refused(message)
        expressions = ["multi_task.multi_task_status(root, run_ref, source_root=root)"]
        if closed:
            expressions.append(OUTCOME)
        for expression in expressions:
            stderr = self.fresh_failure(expression)
            self.assertTrue(stderr.strip().endswith(message), stderr)
