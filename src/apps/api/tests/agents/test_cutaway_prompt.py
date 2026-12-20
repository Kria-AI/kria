"""Cutaway prompt writer: sanitizer, fallback, and replay of hand-written answers (KRI-1822).

Failure list:
  W1 a clean passage-specific prompt is kept.
  W2 titles, logos and named players are stripped; a prompt that is only those is refused.
  W3 a writer failure or an empty answer falls back to the fixed template.
  W4 EN and TR hand-written answers replay; the prompt names the quoted words.
"""

from __future__ import annotations

import json

from app.agents.cutaway_prompt import (
    CutawayPromptAgent,
    CutawayPromptInput,
    prompt_for,
    sanitize_prompt,
    write_prompt,
)
from app.services.cutaways import template_prompt
from tests.evals.runners.eval_runner import discover_fixtures, load_fixture, run_eval

QUOTE = "I scored 12 goals"
CLEAN = (
    "Close tracking shot of anonymous football boots striking a ball on wet grass "
    "at dusk. One continuous vertical shot, no faces, no text."
)


def test_w1_a_clean_prompt_is_kept():
    assert sanitize_prompt(CLEAN, QUOTE) == CLEAN
    assert prompt_for(QUOTE, CLEAN) == CLEAN


def test_w2_titles_logos_and_named_players_are_stripped():
    dirty = (
        "Nike logo title card of Messi scoring, anonymous boots on wet grass at dusk, "
        "one continuous vertical shot, no faces."
    )
    cleaned = sanitize_prompt(dirty, QUOTE)
    assert "nike" not in cleaned.lower()
    assert "logo" not in cleaned.lower()
    assert "messi" not in cleaned.lower()
    assert "title" not in cleaned.lower()
    only_bad = sanitize_prompt("Nike logo Messi title", QUOTE)
    assert only_bad == ""
    assert prompt_for(QUOTE, "Nike logo Messi title") == template_prompt(QUOTE)


def test_w3_writer_failure_falls_back_to_the_template(monkeypatch):
    def boom(*_a, **_k):  # noqa: ANN001
        raise RuntimeError("no model")

    monkeypatch.setattr("app.agents.cutaway_prompt.CutawayPromptAgent.run", boom)
    assert write_prompt(quote=QUOTE) == template_prompt(QUOTE)


FIXTURES = [p for p in discover_fixtures("cutaway_prompt")]


def test_w4_hand_written_answers_are_labelled():
    names = {path.stem for path in FIXTURES}
    assert {"cutaway_prompt_en", "cutaway_prompt_tr"} <= names
    for path in FIXTURES:
        meta = load_fixture(path).meta
        assert meta["source"] == "hand_written_not_recorded"


def test_w4_replay_keeps_a_passage_specific_prompt():
    for path in FIXTURES:
        fixture = load_fixture(path)
        result = run_eval(fixture)
        assert result.error is None, result.error
        prompt = result.output["prompt"]
        assert prompt
        assert "logo" not in prompt.lower()
        quote = fixture.input["quote"]
        assert prompt_for(quote, prompt)
        raw = json.loads(fixture.raw_text)
        assert "prompt" in raw


def test_the_writer_prompt_names_the_quote_and_the_language():
    prompt = CutawayPromptAgent(None).render_prompt(
        CutawayPromptInput(quote=QUOTE, idea="a dribble", language="tr")
    )
    assert QUOTE in prompt and "a dribble" in prompt and "tr" in prompt
