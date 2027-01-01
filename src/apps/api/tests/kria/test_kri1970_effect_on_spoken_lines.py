"""KRI-1970: "zoom in on each line that starts with “X”" read as "start the take at “X”".

The creator's prompt, 2026-12-30: "From 12 to 16 seconds, do a small quick zoom-in on each line
that starts with "Bu nasıl"." The start-line reader (`opening_cut_ask.opening_quote`) took the
word "starts" beside the quote for a cue about the video, so the draft promised a trim, was held
back, and an approved video would have been cut at a line said 12 s into a 20.4 s take.

The words are the ticket's; the saved brief was not available, so every kind of row the reader
looks at is tried. The draft half runs the real readiness check, the finished half the real review.

Failure modes written before the fix (each has a test below):
 1. an effect on lines "that start with" a quote is read as the start of the video (EN, TR);
 2. the worker cuts the take there, against "don't cut anything" in the same prompt;
 3. the ask is dropped in silence, or claimed ("made from the one video you attached");
 4. saying "I can't" holds the whole draft back;
 5. a real start ask stops working: "start at the line that starts with", "cut everything before
    the line that starts with", "a video that starts with", and the Turkish twins;
 6. a typed start line (the model's own reading) is overruled by the words;
 7. a sentence asking for both a start and an effect loses the start;
 8. the switch off changes today's answers.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.kria.approval_readiness import APPROVABLE
from app.kria.brief import BriefRequirement
from app.kria.opening_cut_ask import names_spoken_lines, opening_quote, take_window_ask
from tests.kria.test_kri1969_every_clip_talking import CLIPS, _draft, _finished, _prod

pytestmark = pytest.mark.journey("kri-551-consented-retakes")

ZOOM = 'From 12 to 16 seconds, do a small quick zoom-in on each line that starts with "Bu nasıl".'
CANT = {
    "en": "A Talking video can't do this, so it stays as filmed",
    "tr": "Bu düzenlemede bunu yapamıyorum, o kısım çekildiği gibi kalıyor",
}
EFFECTS = [
    ZOOM,
    "“Bu nasıl” ile başlayan her cümlede hafif zoom yap",
    "“Bu nasıl” ile başlayan cümlede zoom başlat",
    "Zoom in on every sentence starting with “Bu nasıl”",
    "Start zooming on lines starting with “Bu nasıl”",
    "Make the line that starts with “Bu nasıl” bigger",
    "Shake the screen before the line that starts with “Bu nasıl”",
]
STARTS = [
    "Start the video with “Bu nasıl oldu”",
    "Start with the line that starts with “Bu nasıl oldu”",
    "Start the video at the sentence starting with “Bu nasıl oldu”",
    "Cut everything before the line that starts with “Bu nasıl oldu”",
    "I want a video that starts with “Bu nasıl oldu”",
    "Make sure it starts with “Bu nasıl oldu”",
    "Video “Bu nasıl oldu” ile başlasın",
    "“Bu nasıl oldu” ile başlayan cümleden başlat",
    "“Bu nasıl oldu” ile başlayan cümlenin öncesini kes",
    "“Bu nasıl oldu” ile başlayan bir video yap",
]


def _row(description=ZOOM, kind="style", **facts):
    return BriefRequirement(
        id="r1", kind=kind, scope="global", description=description, facts=facts
    )


@pytest.mark.parametrize("text", EFFECTS)
def test_an_effect_on_named_lines_is_not_a_start(text):
    assert opening_quote(text) is None
    assert names_spoken_lines(text)


@pytest.mark.parametrize("text", STARTS)
def test_a_real_start_is_still_read(text):
    assert opening_quote(text) == "Bu nasıl oldu"
    assert not names_spoken_lines(text)


def test_a_start_and_an_effect_in_one_sentence_keep_the_start():
    text = "Start at “Hello from Peru” and zoom in on each line that starts with “Bu nasıl”"
    assert opening_quote(text) == "Hello from Peru"


def test_the_whole_prompt_cuts_nothing():
    rows = [
        _row(
            "Keep my voice and the full length, don't cut anything.", "audio", keep_whole_take=True
        ),
        *(
            _row(kind=kind).model_copy(update={"id": kind})
            for kind in ("style", "timing", "select")
        ),
    ]
    assert take_window_ask(rows) is None


@pytest.mark.parametrize("kind", ["style", "timing", "select"])
@pytest.mark.parametrize("language", ["en", "tr"])
def test_it_is_said_plainly_and_the_draft_goes_ahead(monkeypatch, kind, language):
    _prod(monkeypatch)
    row = _draft(_row(kind=kind), CLIPS[:1], language=language)
    assert row["reason"] == CANT[language]
    assert row["disposition"] in APPROVABLE
    _text, receipt = _finished(_row(kind=kind), CLIPS[:1], language=language)
    assert (receipt["status"], receipt["reason"]) == ("not_possible", CANT[language])


def test_a_typed_start_line_still_wins(monkeypatch):
    _prod(monkeypatch)
    row = _row(kind="timing", start_line="Bu nasıl")
    assert take_window_ask([row]).start_quote == "Bu nasıl"
    assert _draft(row, CLIPS[:1])["reason"].startswith("I'll keep your take from")


def test_the_switch_off_is_todays_reading(monkeypatch):
    _prod(monkeypatch)
    monkeypatch.setattr(settings, "spoken_line_effects_enabled", False)
    assert all(opening_quote(text) for text in (ZOOM, *STARTS))
    assert not names_spoken_lines(ZOOM)
    assert _draft(_row(), CLIPS[:1])["disposition"] == "needs_choice"
