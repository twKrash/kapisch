"""The multi-task modules form an acyclic stack with module-level imports only."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "core" / "kapisch_core"
LAYERS = (
    "_multi_task_store",
    "_multi_task_effects",
    "_multi_task_schema",
    "_multi_task_reviews",
    "_multi_task_attempts",
    "_multi_task_records",
    "_multi_task_review_gate",
    "_multi_task_review_flow",
    "_multi_task_observation",
    "_multi_task_authority",
    "_multi_task_attempt_view",
    "_multi_task_report_check",
    "_multi_task_carry_forward",
    "_multi_task_supersession",
    "_multi_task_snapshot",
    "_multi_task_status",
    "_multi_task_recovery",
    "_multi_task_view",
    "_multi_task_outputs",
    "_multi_task_execution",
    "_multi_task_aggregation",
    "_multi_task_review_publication",
    "multi_task",
)


def _modules() -> list[str]:
    names = {path.stem for path in PACKAGE.glob("_multi_task_*.py")}
    return sorted(names | {"multi_task", "task_contract"})


def _imports(module: str) -> tuple[set[str], list[str]]:
    """Return (sibling modules imported at module level, function-level imports)."""
    tree = ast.parse((PACKAGE / f"{module}.py").read_text())
    module_level: set[str] = set()
    nested: list[str] = []

    def visit(node: ast.AST, in_function: bool) -> None:
        inside = in_function or isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        )
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            names = [node.module] if node.module else [a.name for a in node.names]
            for name in names:
                (nested.append(name) if in_function else module_level.add(name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and in_function:
            nested.append(ast.unparse(node))
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(tree, False)
    return module_level, nested


class ImportLayerTests(unittest.TestCase):
    def test_no_function_level_imports(self) -> None:
        for module in _modules():
            with self.subTest(module=module):
                self.assertEqual(_imports(module)[1], [])

    def test_no_import_cycles(self) -> None:
        modules = set(_modules())
        graph = {m: _imports(m)[0] & modules for m in modules}
        visiting: set[str] = set()
        done: set[str] = set()

        def walk(module: str, path: list[str]) -> None:
            if module in done:
                return
            self.assertNotIn(module, visiting, f"import cycle: {path + [module]}")
            visiting.add(module)
            for target in sorted(graph[module]):
                walk(target, path + [module])
            visiting.discard(module)
            done.add(module)

        for module in sorted(modules):
            walk(module, [])

    def test_layers_only_import_downward(self) -> None:
        position = {name: index for index, name in enumerate(LAYERS)}
        for module in _modules():
            if module not in position:
                continue
            for target in _imports(module)[0] & set(position):
                with self.subTest(module=module, imports=target):
                    self.assertLess(position[target], position[module])


if __name__ == "__main__":
    unittest.main()
