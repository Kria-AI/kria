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
  M7 the tone review shows what fal gets in her language: the prompt itself in English, else
     the pitch, which passes the same checks as the prompt; an unusable pitch is no joke, never
     the English prompt shown to a Turkish or German speaker.
  M8 shown text rejects the joke: a sign, a word, letters, a subtitle, a speech bubble.
  M9 a body part, a statue or a cartoon character rejects the joke; a head-shaped object does not.
  M10 a negated list ("no person, face or hands", "without any human figures") is the
      instruction, not a person; "no people, a man waves" still shows a man.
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
    joke = joke_for(SETUP, GRASS, "Kafa şeklinde bir kavanozdan çimen fışkırıyor.", "tr")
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
        out, language = result.output, fixture.input["language"]
        joke = joke_for(fixture.input["quote"], out["prompt"], out["pitch"], language)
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


@pytest.mark.parametrize(
    "pitch",
    [
        "Messi'nin kafasından çimen çıkıyor.",
        "Nike logolu bir kavanozdan çimen çıkıyor.",
        "Bir adamın kafasından çimen çıkıyor.",
        "Kavanozun üstünde BEYİN yazısı parlıyor.",
        "",
    ],
)
def test_m7_an_unusable_pitch_is_no_joke_for_a_turkish_speaker(pitch):
    assert joke_for(SETUP, GRASS, pitch, "tr") is None


@pytest.mark.parametrize(
    "pitch", ["Ein Mann gießt ein Glas voller Gras.", "Auf dem Glas steht das Wort GRAS."]
)
def test_m7_an_unusable_pitch_is_no_joke_for_a_german_speaker(pitch):
    assert joke_for(SETUP, GRASS, pitch, "de") is None


@pytest.mark.parametrize(
    ("language", "pitch"),
    [
        ("tr", "Masadaki kafa şeklinde cam bir kavanozdan yemyeşil çimenler fışkırıyor."),
        ("de", "Aus einem Glas in Kopfform auf dem Tisch sprießt grünes Gras."),
    ],
)
def test_m7_a_clean_pitch_in_her_language_is_what_she_reviews(language, pitch):
    joke = joke_for(SETUP, GRASS, pitch, language)
    assert joke is not None and (joke.prompt, joke.pitch) == (GRASS, pitch)


@pytest.mark.parametrize("language", ["en", "en-US", ""])
def test_m7_an_english_speaker_reviews_the_prompt_fal_gets(language):
    joke = joke_for(SETUP, GRASS, "A jar with Messi's hair.", language)
    assert joke is not None and joke.pitch == GRASS == joke.prompt


@pytest.mark.parametrize(
    "shown",
    [
        "A neon sign spelling BRAIN glows behind it, no people.",
        "The word GRASS is written on the jar, no people.",
        "Big letters on the jar read OT, no people.",
        "A subtitle at the bottom says 'ot', no people.",
        "A speech bubble pops up with words, no people.",
        "A label with text on the jar, no people.",
    ],
)
def test_m8_text_in_the_picture_rejects_the_joke(shown):
    base = GRASS.replace(" no people, no text.", "")
    assert joke_for(SETUP, f"{base} {shown}", "pitch") is None


@pytest.mark.parametrize(
    "prompt",
    [
        "Fingers tap a glass jar full of grass, no text.",
        "An arm reaches in and waters a jar of grass, no text.",
        "A giant eye blinks inside a grass jar, no text.",
        "A marble statue of a thinker with grass sprouting from its head, no text.",
        "A cartoon character with grass for hair, no text.",
        "Close shot of a jar of grass, a man waves behind it, no people, no text.",
        "A jar of grass on a table, no people, a man waves behind it, no text.",
    ],
)
def test_m9_a_body_part_statue_or_character_rejects_the_joke(prompt):
    assert joke_for(SETUP, prompt, "pitch") is None


@pytest.mark.parametrize(
    "ending",
    [
        "no people, no text.",
        "no person, face or hands, no text.",
        "no person, face, body, hand or silhouette, no text.",
        "no people or faces, no text.",
        "without any human figures, no text.",
        "eye-level shot, no people, no text.",
    ],
)
def test_m10_a_negated_list_is_the_instruction_not_a_person(ending):
    base = GRASS.replace("no people, no text.", ending)
    joke = joke_for(SETUP, base, "pitch")
    assert joke is not None and joke.prompt == base


def test_m10_the_golden_metaphors_and_the_prompt_files_own_example_are_kept():
    example = (
        "A head-shaped glass jar with grass sprouting out of it sways on a table. One continuous "
        "vertical shot, simple background, no people, no text."
    )
    assert joke_for(SETUP, example, "pitch") is not None
    for path in FIXTURES:
        fixture = load_fixture(path)
        if fixture.input.get("mode") == "metaphor":
            out = fixture.output
            joke = joke_for(
                fixture.input["quote"], out["prompt"], out["pitch"], fixture.input["language"]
            )
            assert joke is not None, path.stem
