"""Cutaway prompt writer: sanitizer, fallback, and replay of hand-written answers (KRI-1822).

Failure list:
  W1 a clean passage-specific prompt is kept.
  W2 titles, logos and named people reject the prompt; a prompt that is only those is refused.
  W3 a writer failure or an empty answer falls back to the fixed template.
  W4 EN and TR hand-written answers replay; the prompt names the quoted words.
  W5 "no logos, no title" stays intact; stripping words is not the repair.
  W6 Arda Güler and LeBron James never reach the stored prompt or the backup template.
  W8 a capitalised ordinary word in the quote does not reject a prompt that uses it (KRI-1920).
  W9 the backup template keeps places, days, teams and all-caps words as spoken (KRI-1920).
"""

from __future__ import annotations

import json

import pytest

from app.agents.cutaway_prompt import (
    CutawayPromptAgent,
    CutawayPromptInput,
    CutawayPromptOutput,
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
    assert cleaned == ""
    only_bad = sanitize_prompt("Nike logo Messi title", QUOTE)
    assert only_bad == ""
    fallback = prompt_for(QUOTE, "Nike logo Messi title")
    assert fallback == template_prompt(QUOTE)
    assert "nike" not in fallback.lower()
    assert "messi" not in fallback.lower()


def test_w5_a_prohibition_is_not_damaged_by_stripping():
    kept = (
        "Close tracking shot of anonymous football boots striking a ball on wet grass "
        "at dusk. One continuous vertical shot, no faces, no logos, no title."
    )
    assert sanitize_prompt(kept, QUOTE) == kept
    assert "no , no ," not in sanitize_prompt(kept, QUOTE)


def test_w6_real_people_never_reach_the_prompt_or_the_template():
    for quote in ("When I met Arda Güler", "I watched LeBron James dunk"):
        dirty = (
            f"Close shot of {quote.split()[-2]} {quote.split()[-1]} on a court at dusk, "
            "one continuous vertical shot, no faces, no text."
        )
        assert sanitize_prompt(dirty, quote) == ""
        stored = prompt_for(quote, dirty)
        assert stored == template_prompt(quote)
        lowered = stored.lower()
        assert "arda" not in lowered and "güler" not in lowered and "guler" not in lowered
        assert "lebron" not in lowered
        assert "james" not in lowered or "james" not in quote.lower()


@pytest.mark.parametrize(
    "quote",
    [
        "We flew to Istanbul on Monday",
        "We train on Monday",
        "DRİPLİNG, ŞUT, ASİST",
        "Pazartesi Galatasaray maçına gittik",
        "I moved to New York",
    ],
)
def test_w9_the_template_keeps_the_spoken_words(quote):
    assert f"“{quote}”" in template_prompt(quote)


@pytest.mark.parametrize(
    ("quote", "kept"),
    [
        ("I met Lionel Messi in Istanbul on Monday", "I met someone in Istanbul on Monday"),
        ("I watched Luka Modrić at training", "I watched someone at training"),
        ("I watched Vinícius dribble", "I watched someone dribble"),
        ("Dün Messiyi izledim", "Dün someone izledim"),
        ("Messi'nin golünü izledim", "someone'nin golünü izledim"),
    ],
)
def test_w9_a_known_name_is_removed_whole(quote, kept):
    assert f"“{kept}”" in template_prompt(quote)


def test_w8_an_ordinary_word_does_not_reject_the_written_prompt():
    prompt = (
        "Close shot of running shoes on a wet track, the way training looks today, "
        "one continuous vertical shot, no faces, no text."
    )
    assert sanitize_prompt(prompt, "Today I ran twelve miles") == prompt
    assert sanitize_prompt(prompt, "Rac told me to keep going") == prompt
    low_angle = CLEAN.replace("Close tracking", "Low-angle")
    assert sanitize_prompt(low_angle, "Low-carb meals changed my life") == low_angle


@pytest.mark.parametrize(
    ("quote", "named"),
    [
        ("Zidane told me to keep going", "Zidane"),
        ("Zidane told me to keep going", "Zidane's boots"),
        ("Zidane told me to keep going", "Zidane’s boots"),
        ("Zidane told me to keep going", "ZIDANE"),
        ("Zidane bana devam et dedi", "Zidane'nin ayakkabısı"),
        ("Zidane told me to keep going", "Zidane-style boots"),
        ("I kept Zidane's advice", "Zidane"),
        ("ZİDANE BANA DEVAM ET DEDİ", "Zidane"),
        ("Yıldız told me to keep going", "YILDIZ"),
        ("O'Neal told me to keep going", "O'Neal"),
        ("I met O’Connor in Dublin", "O'Connor's boots"),
        ("El-Sayed taught me this", "El-Sayed's boots"),
    ],
)
def test_w8_a_name_from_the_quote_still_rejects_the_written_prompt(quote, named):
    prompt = (
        f"Close shot of {named} crossing a wet pitch at dusk, "
        "one continuous vertical shot, no faces, no text."
    )
    assert sanitize_prompt(prompt, quote) == ""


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


def test_w7_the_writer_receives_the_creator_language_and_id(monkeypatch):
    seen: dict[str, object] = {}

    def capture(self, input, ctx=None):  # noqa: ANN001, A002
        seen["language"] = input.language
        seen["creator_id"] = None if ctx is None else ctx.creator_id
        return CutawayPromptOutput(prompt=CLEAN)

    monkeypatch.setattr("app.agents.cutaway_prompt.CutawayPromptAgent.run", capture)
    written = write_prompt(quote=QUOTE, language="tr", creator_id="creator-1")
    assert written == CLEAN
    assert seen == {"language": "tr", "creator_id": "creator-1"}


def test_the_writer_prompt_names_the_quote_and_the_language():
    prompt = CutawayPromptAgent(None).render_prompt(
        CutawayPromptInput(quote=QUOTE, idea="a dribble", language="tr")
    )
    assert QUOTE in prompt and "a dribble" in prompt and "tr" in prompt
