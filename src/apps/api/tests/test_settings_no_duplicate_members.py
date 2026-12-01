"""A class body that defines a name twice keeps only the last one and raises nothing.

Two PRs that each added `generated_scenes_enabled` (or its `_for` allowlist helper) merged
with no textual conflict and would have silently shadowed one another in `Settings`.
"""

import ast
from collections import Counter
from pathlib import Path

import app.config as config_module


def _duplicate_members(class_name: str) -> list[str]:
    tree = ast.parse(Path(config_module.__file__).read_text())
    cls = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    names: list[str] = []
    for node in cls.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.append(node.target.id)
        elif isinstance(node, ast.Assign):
            names.extend(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names.append(node.name)
    return sorted(name for name, count in Counter(names).items() if count > 1)


def test_settings_defines_every_field_and_helper_once():
    assert _duplicate_members("Settings") == []
