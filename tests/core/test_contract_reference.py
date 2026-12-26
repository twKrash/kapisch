"""core/contracts/multi-task-reference.md must match the code it documents."""

from __future__ import annotations

import ast
import importlib
import inspect
import re
import textwrap
import unittest
from pathlib import Path

from kapisch_core import _multi_task_attempt_view as view
from kapisch_core import _multi_task_attempts as attempts
from kapisch_core import _multi_task_carry_forward as carry
from kapisch_core import _multi_task_effects as effects
from kapisch_core import _multi_task_execution as execution
from kapisch_core import _multi_task_gate as gate
from kapisch_core import _multi_task_review_gate as review
from kapisch_core import _multi_task_schema as schema
from kapisch_core import _multi_task_snapshot as snap
from kapisch_core import _review_decisions as reviews
from kapisch_core import _task_authority as authority
from kapisch_core import _task_decisions as decisions
from kapisch_core import _task_supersession as supersession
from kapisch_core import multi_task

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = (ROOT / "core/contracts/multi-task-reference.md").read_text()


def section(title: str) -> str:
    return REFERENCE.split(f"\n## {title}\n")[1].split("\n## ")[0]


def table(title: str, index: int) -> dict[str, list[str]]:
    """Field name to the other cells of its row, for one table of a section."""
    block = re.findall(r"(?:^\|.*\n)+", section(title) + "\n", re.MULTILINE)[index]
    rows = [line.strip("| ").split(" | ") for line in block.splitlines()[2:]]
    return {name: row[1:] for row in rows for name in words(row[0])}


def words(text: str) -> set[str]:
    return set(re.findall(r"`(\w+)`", text))


def keys(text: str) -> set[str]:
    """The keys of the first `{a, b: x}` in a cell."""
    return set(re.findall(r"(\w+)(?::[^,}]*)?[,}]", re.search(r"`(\{.*?\})`", text)[1]))


def decision_enums() -> tuple[set[str], set[str]]:
    """Types and source kinds: set literals in the validator, not constants."""
    source = inspect.getsource(decisions._validate_decision_authorization)
    types, sources = sorted(
        (
            {e.value for e in node.elts if isinstance(e, ast.Constant)}
            for node in ast.walk(ast.parse(textwrap.dedent(source)))
            if isinstance(node, ast.Set)
        ),
        key=lambda values: "approval" not in values,
    )
    return types | reviews.REVIEW_DECISION_TYPES, sources


class ContractReferenceTests(unittest.TestCase):
    def test_signatures(self) -> None:
        blocks = re.findall(r"```python\n(.*?)```", section("Entry points"), re.S)
        code = re.sub(r"\s+#.*", "", "".join(blocks))
        documented = [" ".join(e.split()) for e in re.split(r"(?m)^(?=\w)", code) if e]
        expected = []
        for module_name, names in (
            ("multi_task", multi_task.__all__),
            ("task_contract", ("validate_run", "validate_outcome")),
        ):
            module = importlib.import_module(f"kapisch_core.{module_name}")
            for name in names:
                full = inspect.signature(getattr(module, name))
                bare = full.replace(
                    parameters=[
                        p.replace(annotation=p.empty) for p in full.parameters.values()
                    ],
                    return_annotation=full.empty,
                )
                expected.append(f"{name}{bare} -> {full.return_annotation}")
        self.assertEqual(sorted(documented), sorted(expected))

    def test_table_fields(self) -> None:
        applied = authority._APPLICABILITY_BINDING_FIELDS
        applied += authority._APPLICABILITY_CONTROL_FIELDS
        original = {authority._ORIGINAL_GOVERNING_INPUTS}
        reported = execution._REPORT_FIELDS
        entry, extra = view._REPORT_ENTRY_REQUIRED, view._REPORT_ENTRY_OPTIONAL
        judged = snap._TASK_ACCEPTED | snap._TASK_OPTIONAL
        cited, citable = review._CITATION_REQUIRED, review._CITATION_OPTIONAL
        # (section, table, required fields, others; None without a Required column)
        for title, index, required, optional in (
            ("HumanDecision", 0, reviews._REQUIRED, reviews._OPTIONAL),
            ("Applicability", 0, applied, original),
            ("WorkOrder", 0, schema._WORKORDER_FIELDS, None),
            ("WorkOrder", 1, schema._TASK_FIELDS, schema._TASK_OPTIONAL),
            ("Attempt result report", 0, reported, {effects._UNCERTAIN_EFFECTS}),
            ("Effect observation", 0, effects._OBSERVATION_FIELDS, None),
            ("Aggregation report", 0, view.REPORT_FIELDS, None),
            ("Aggregation report", 1, entry, extra),
            # "completion" has no constant; its row is checked by its shape below.
            ("Gate", 0, gate._GATE_REQUIRED, {"completion"}),
            ("Gate", 1, snap._TASK_REQUIRED, judged),
            ("Gate", 2, cited, citable),
            ("Gate", 3, carry._FIELDS, None),
        ):
            with self.subTest(title, table=index):
                rows = table(title, index)
                if optional is None:
                    self.assertEqual(set(rows), set(required))
                    continue
                needed = {name for name, cells in rows.items() if cells[0] == "yes"}
                self.assertEqual(needed, set(required))
                self.assertEqual(set(rows) - needed, set(optional))

    def test_table_values(self) -> None:
        types, sources = decision_enums()
        results = authority._APPLICABILITY_RESULTS
        earlier, purposes = view._ITEM_FIELDS, {carry._REUSE, carry._RETRY}
        lenses = schema._REVIEW_FIELDS

        def modes(cell: str) -> set[str]:
            return set(re.findall(r'"mode": "(\w+)"', cell))

        def exceptions(cell: str) -> set[str]:
            return words(cell) - lenses

        # (section, table, row, reader of its value cell, expected)
        for title, index, row, read, expected in (
            ("HumanDecision", 0, "decision_type", words, types),
            ("HumanDecision", 0, "source_kind", words, sources),
            ("HumanDecision", 0, "supersedes", keys, supersession._SUPERSEDES_FIELDS),
            ("Applicability", 0, "result", words, results),
            ("WorkOrder", 1, "scope_result", words, schema.SCOPE_RESULTS),
            ("WorkOrder", 1, "repository_access", modes, schema.REPOSITORY_MODES),
            ("WorkOrder", 1, "evidence_inputs", keys, schema._EVIDENCE_REQUIRED),
            ("WorkOrder", 1, "review", keys, lenses),
            ("WorkOrder", 1, "review", exceptions, schema._REVIEW_EXCEPTIONS),
            ("Attempt result report", 0, "status", words, attempts.RESULT_STATUSES),
            (
                "Attempt result report",
                0,
                "uncertain_effects",
                keys,
                effects._EFFECT_FIELDS,
            ),
            ("Effect observation", 0, "outcome", words, effects._OUTCOMES),
            ("Aggregation report", 1, "status", words, view.REPORT_STATUSES),
            ("Aggregation report", 1, "earlier_attempts", keys, earlier),
            ("Gate", 0, "completion", keys, gate._COMPLETION_FIELDS),
            ("Gate", 1, "eligibility", words, snap._ELIGIBILITIES),
            ("Gate", 3, "purpose", words, purposes),
        ):
            with self.subTest(row, section=title):
                self.assertEqual(read(table(title, index)[row][-1]), set(expected))


if __name__ == "__main__":
    unittest.main()
