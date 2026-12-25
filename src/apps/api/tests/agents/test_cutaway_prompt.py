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

Metaphor mode, a visual joke after a setup phrase (KRI-1826):
  M1 one nonliteral object and one action, no people and no text, is kept with its pitch.
  M2 a person in the prompt rejects it; "no people" does not.
  M3 text or a logo rejects it.
  M4 a writer failure or a rejected joke is no joke: never the literal template.
  M5 EN and TR hand-written metaphor answers replay with a pitch.
  M6 the metaphor instructions name the setup and forbid people and text.
  M7 a pitch that names a real person or a brand is replaced by the prompt itself.
"""

from __future__ import annotations

import json

import pytest

from app.agents.cutaway_prompt import (
    CutawayPromptAgent,
    CutawayPromptInput,
    CutawayPromptOutput,
    joke_for,
    prompt_for,
    sanitize_prompt,
    write_joke,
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


SETUP = "beyninin içinde ot olması"
GRASS = (
    "A small glass jar shaped like a head sits on a wooden table; bright green grass sprouts "
    "out of its open top and sways. Static close shot, soft window light, vertical framing, "
    "no people, no text."
)


def test_m1_a_clean_metaphor_is_kept_with_its_pitch():
    joke = joke_for(SETUP, GRASS, "Kafa şeklinde bir kavanozdan çimen fışkırıyor.")
    assert joke is not None
    assert (joke.prompt, joke.pitch) == (GRASS, "Kafa şeklinde bir kavanozdan çimen fışkırıyor.")


@pytest.mark.parametrize(
    "who", ["a man", "a woman", "someone", "a young player", "two people", "his hand"]
)
def test_m2_a_person_rejects_the_joke(who):
    prompt = (
        f"Close shot of {who} next to a glass jar shaped like a head as grass sprouts from it, "
        "soft window light, vertical framing, no text."
    )
    assert joke_for(SETUP, prompt, "pitch") is None


def test_m3_text_or_a_logo_rejects_the_joke():
    signed = GRASS.replace("no people, no text.", "no people, a title card reads BRAIN.")
    assert joke_for(SETUP, signed, "pitch") is None
    assert joke_for(SETUP, GRASS + " Nike logo on the jar.", "pitch") is None


def test_m4_a_failed_or_rejected_joke_is_no_joke(monkeypatch):
    def boom(*_a, **_k):  # noqa: ANN001
        raise RuntimeError("no model")

    monkeypatch.setattr("app.agents.cutaway_prompt.CutawayPromptAgent.run", boom)
    assert write_joke(quote=SETUP) is None
    monkeypatch.setattr(
        "app.agents.cutaway_prompt.CutawayPromptAgent.run",
        lambda self, input, ctx=None: CutawayPromptOutput(prompt="A man laughing.", pitch="x"),  # noqa: A002, ARG005
    )
    assert write_joke(quote=SETUP) is None


def test_m4_the_writer_is_asked_for_a_metaphor(monkeypatch):
    seen = {}

    def capture(self, input, ctx=None):  # noqa: ANN001, A002
        seen["mode"] = input.mode
        return CutawayPromptOutput(prompt=GRASS, pitch="Çimen fışkıran bir kavanoz.")

    monkeypatch.setattr("app.agents.cutaway_prompt.CutawayPromptAgent.run", capture)
    joke = write_joke(quote=SETUP, language="tr")
    assert seen == {"mode": "metaphor"}
    assert joke is not None and joke.prompt == GRASS


def test_m5_hand_written_metaphor_answers_replay_with_a_pitch():
    metaphors = [p for p in FIXTURES if load_fixture(p).input.get("mode") == "metaphor"]
    assert {p.stem for p in metaphors} == {"cutaway_metaphor_en", "cutaway_metaphor_tr"}
    for path in metaphors:
        fixture = load_fixture(path)
        result = run_eval(fixture)
        assert result.error is None, result.error
        joke = joke_for(fixture.input["quote"], result.output["prompt"], result.output["pitch"])
        assert joke is not None and joke.pitch


def test_m6_the_metaphor_instructions_forbid_people_and_text():
    prompt = CutawayPromptAgent(None).render_prompt(
        CutawayPromptInput(quote=SETUP, idea="grass in the brain", language="tr", mode="metaphor")
    )
    assert SETUP in prompt and "grass in the brain" in prompt
    assert "no people" in prompt.lower() and "no text" in prompt.lower()
    assert "pitch" in prompt
    cover = CutawayPromptAgent(None).render_prompt(CutawayPromptInput(quote=SETUP))
    assert "pitch" not in cover


def test_m7_a_pitch_that_names_someone_is_replaced_by_the_prompt():
    joke = joke_for(SETUP, GRASS, "Messi'nin kafasından çimen çıkıyor.")
    assert joke is not None and joke.pitch == GRASS
