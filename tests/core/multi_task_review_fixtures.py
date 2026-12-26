"""Review-enabled builders over the expanded-Run case."""

from __future__ import annotations

from itertools import count
from typing import Any

from kapisch_core import multi_task
from multi_task_fixtures import CAPABILITIES, MultiTaskCase, gate_task, task
from review_report_fixtures import attempt_target, fake_report


def requirement(*lenses: str, exceptions: str = "none") -> dict[str, Any]:
    return {"lenses": list(lenses), "exceptions": exceptions}


def binding(stored: Any) -> dict[str, str]:
    return {"ref": stored.ref, "digest": stored.digest}


# Each review run leaves its own evidence, so two runs never share bytes.
_RUNS = count(1)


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
        report["verification_done"] = [f"focused suite, run {next(_RUNS)}"]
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

    def head_work(self) -> Any:
        paths = (self.run_dir / "workorders").glob("*.json")
        head = max(paths, key=lambda path: int(path.stem))
        return self.stored(f"workorders/{head.name}")

    def retry(self, task_id: str, result: Any, **fields: Any) -> Any:
        work = self.head_work()
        fields.setdefault("workspace_id", "ws-1")
        fields.setdefault("capabilities", CAPABILITIES)
        return self.api(
            "retry_task",
            task_id,
            expected_result_ref=result.ref,
            expected_result_digest=result.digest,
            expected_workorder_ref=work.ref,
            expected_workorder_digest=work.digest,
            **fields,
        )

    def retry_reviewed(
        self,
        task_id: str,
        result: Any,
        report: Any,
        decision: Any,
        *,
        lens: str = "testing_verification",
        **fields: Any,
    ) -> Any:
        request = {
            "lens": lens,
            "report": binding(report),
            "decision": binding(decision),
        }
        return self.retry(task_id, result, review_remediation=request, **fields)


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
