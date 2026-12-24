"""Review-enabled builders over the expanded-Run case."""

from __future__ import annotations

from typing import Any

from kapisch_core import multi_task
from multi_task_fixtures import MultiTaskCase, gate_task, task
from review_report_fixtures import attempt_target, fake_report


def requirement(*lenses: str, exceptions: str = "none") -> dict[str, Any]:
    return {"lenses": list(lenses), "exceptions": exceptions}


def binding(stored: Any) -> dict[str, str]:
    return {"ref": stored.ref, "digest": stored.digest}


class ReviewCase(MultiTaskCase):
    def reviewed_result(self, exceptions: str = "none") -> Any:
        """Task ``a`` requiring one lens, claimed and succeeded."""
        review = requirement("testing_verification", exceptions=exceptions)
        self.start([task("a", review=review)])
        self.claim("a")
        return self.finish("a")

    def report_for(
        self,
        result: Any,
        *,
        lens: str = "testing_verification",
        verdict: str = "pass",
        independent: bool = True,
        findings: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """A report on ``result``, based on the baseline its claim stored."""
        task_id = result.record["task_id"]
        slot = result.ref.rpartition("/")[2]
        base = self.stored(f"tasks/{task_id}/claims/{slot}").record["base_commit"]
        report = fake_report(
            attempt_target(result, base),
            lens=lens,
            verdict=verdict,
            independent=independent,
        )
        report["findings"] = list(findings or [])
        return report

    def review(self, result: Any, **fields: Any) -> Any:
        return self.api("record_review_report", self.report_for(result, **fields))

    def direction_record(
        self,
        decision_id: str,
        decision_type: str,
        report: Any,
        lens: str,
        **scope: Any,
    ) -> dict[str, Any]:
        request = multi_task.review_decision_request(
            decision_type, report, lens, **scope
        )
        return self.decision_record(decision_id, decision_type=decision_type, **request)

    def direction(self, *args: Any, **scope: Any) -> Any:
        return self.api(
            "publish_multi_task_decision", self.direction_record(*args, **scope)
        )


def citation(lens: str, report: Any, **decisions: Any) -> dict[str, Any]:
    """A gate citation; keyword values are decisions, ``disputes`` a list of them."""
    cited = {
        name: (
            sorted((binding(d) for d in value), key=lambda item: item["ref"])
            if name == "disputes"
            else binding(value)
        )
        for name, value in decisions.items()
    }
    return {"lens": lens, "report": binding(report), **cited}


def reviewed_entry(task_id: str, result: Any, *citations: Any) -> dict[str, Any]:
    entry = gate_task(task_id, "eligible", result)
    if citations:
        entry["reviews"] = list(citations)
    return entry
