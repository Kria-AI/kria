"""The compiled design-glossary skills match glossary.json."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from app.pipeline.glossary import BODY_HARD_MAX, glossary_hash, skill_body

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "glossary" / "compile_skills.py"


def _compiler():
    spec = importlib.util.spec_from_file_location("compile_glossary_skills", _PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_compiled_skills_match_the_glossary():
    compiler = _compiler()
    assert compiler.check() == 0
    digest = glossary_hash()
    for fmt, text in compiler.rendered().items():
        body = skill_body(text)
        assert len(body) <= BODY_HARD_MAX
        assert f"glossary_hash: {digest}\n" in text
        assert text.startswith("---\n")
        path = compiler.skill_path(fmt)
        assert path.read_text(encoding="utf-8") == text
