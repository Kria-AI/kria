"""Which footage already shows the words, on 254 labelled pairs in three languages (KRI-1822).

A wrong "you already have footage" is untrue and hides the offer; a miss only shows the footage and
the offer together. Both are counted, so one is not bought with the other. ``tuned`` pairs were
written with the code, ``blind`` ones by someone who had not seen it. At the first version of the
rule 16 of 152 were wrong and 84 of 102 missed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.kria import cutaway_chat
from app.services.word_forms import same_word
from app.text_fold import loose_text

PAIRS = json.loads(
    (Path(__file__).parents[1] / "fixtures/cutaway_chat/footage_pairs.json").read_text()
)
# Three of four words are there, which is the share the rule asks for.
ACCEPTED = {"fresh corn on the corner table", "şarkı söylerken sahneden düştüm"}


def _answer(pair: dict) -> bool:
    footage = cutaway_chat.FootageRow(
        "video", "ready", {"description": pair["footage"]}, None, None
    )
    return cutaway_chat.shows(footage, pair["quote"], pair["idea"])


@pytest.mark.parametrize(
    "pair",
    [p for p in PAIRS if not p["shown"] and p["quote"] not in ACCEPTED],
    ids=lambda p: f"{p['lang']}: {p['quote'][:40]}",
)
def test_other_footage_never_hides_the_offer(pair):
    assert not _answer(pair)


@pytest.mark.parametrize(
    ("footage", "quote"),
    [
        ("A portrait of a dog looking at the camera", "a portrait for the camera"),
        # With German endings the "win" is the "wine" and the "plan" is the "plane".
        ("A plane above a glass of wine", "the plan is to win"),
    ],
    ids=["filming words", "endings of another language"],
)
def test_words_that_are_no_proof(footage, quote):
    assert not _answer({"footage": footage, "quote": quote, "idea": ""})


@pytest.mark.parametrize(("which", "most"), [("tuned", 2), ("blind", 26)])
def test_footage_that_shows_the_words_is_mostly_known(which, most):
    shown = [p for p in PAIRS if p["shown"] and p["set"] == which]
    missed = [p["quote"] for p in shown if not _answer(p)]
    assert len(missed) <= most, missed


@pytest.mark.parametrize(
    ("language", "words"),
    [
        ("en", "moved moving, women woman, goals goal, cities city, run running, stopped stop"),
        ("tr", "şehir şehrin, renk rengi, ağaç ağacı, kitap kitabım, goller golü, oynuyor oynadı"),
        ("de", "Haus Häuser, kocht gekocht, öffnet geöffnet, Kind Kinder, liest gelesen"),
    ],
)
def test_forms_of_one_word(language, words):
    for pair in words.split(", "):
        assert same_word(*map(loose_text, pair.split()), [language]), pair


@pytest.mark.parametrize(
    ("language", "words"),
    [
        ("en", "star start, plan plane, car card, past pasta, corn corner, win wine, seed see"),
        ("tr", "kale kalın, masa masal, kar kart, bal balık, at atla"),
        ("de", "Star Start, Karte Kartoffel, Mauer Maurer, Tor Torte, Stern starten"),
    ],
)
def test_words_that_only_begin_alike(language, words):
    for pair in words.split(", "):
        assert not same_word(*map(loose_text, pair.split()), [language]), pair


@pytest.mark.parametrize(
    ("footage", "idea"),
    [
        ("Slow motion close up of a cat", "slow motion close up of a goal"),
        ("Ağır çekimde koşan bir kedi", "ağır çekimde bir gol"),
        ("Zeitlupe einer Katze", "Zeitlupe von einem Tor"),
        ("A portrait of a dog", "black and white portrait"),
    ],
)
def test_camera_words_do_not_even_name_the_footage(footage, idea):
    row = cutaway_chat.FootageRow("video", "ready", {"description": footage}, None, None)
    assert cutaway_chat.matching_footage([row], "12", idea) is None
