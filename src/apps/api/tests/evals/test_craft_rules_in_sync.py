"""The compiled craft-rule blocks match craft_rules.json."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from app.pipeline.craft_rules import (
    BLOCK_HARD_MAX,
    CRAFT_RULES_PATH,
    compiled_block_paths,
    craft_rules_hash,
    render_craft_block,
    validate_craft_rules,
)
from app.pipeline.glossary import GLOSSARY_VERSION

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "glossary" / "compile_craft.py"
_SKILLS = Path(__file__).resolve().parents[2] / "scripts" / "glossary" / "compile_skills.py"


def _compiler():
    spec = importlib.util.spec_from_file_location("compile_craft", _PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_craft_rules_validate_eighteen_unique_skill_rules():
    data = json.loads(CRAFT_RULES_PATH.read_text(encoding="utf-8"))
    validate_craft_rules(data)
    assert data["version"] == "craft-2026-12-24-v1"
    assert data["glossary_compat"] == GLOSSARY_VERSION
    assert len(data["rules"]) == 18
    assert {rule["skill_rule"] for rule in data["rules"]} == set(range(1, 19))


def test_compiled_blocks_match_the_registry_and_stay_under_900():
    compiler = _compiler()
    assert compiler.check() == 0
    digest = craft_rules_hash()
    assert len(digest) == 12
    for (stage, fmt), path in compiled_block_paths().items():
        text = path.read_text(encoding="utf-8")
        assert text == render_craft_block(stage, fmt)
        assert len(text) <= BLOCK_HARD_MAX
        assert "craft-2026-12-24-v1" in text


def test_compile_check_fails_when_a_do_changes_without_recompile(tmp_path, monkeypatch):
    compiler = _compiler()
    original = CRAFT_RULES_PATH.read_text(encoding="utf-8")
    data = json.loads(original)
    data["rules"][0]["do"] = "Changed without recompile."
    CRAFT_RULES_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        from app.pipeline.craft_rules import reset_craft_rules_cache

        reset_craft_rules_cache()
        assert compiler.check() != 0
    finally:
        CRAFT_RULES_PATH.write_text(original, encoding="utf-8")
        from app.pipeline.craft_rules import reset_craft_rules_cache

        reset_craft_rules_cache()


def test_skills_check_also_covers_craft_blocks():
    spec = importlib.util.spec_from_file_location("compile_glossary_skills", _SKILLS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.check() == 0
