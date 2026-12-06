"""KRI-1708: a scene's window covers the whole quote it rests on.

Production, 2026-12-04 (a Turkish Talking take, a scene planned before the first video). The idea
"Championship İstatistikleri" quoted a 5.18 s sentence, "Championship'de 136 orta saha arasından
en çok gol katkısı olan ikinci oyuncu.", but its window was the model's 3.0 s. The designer is
given the words under the window, so it got "Championship'de 136 orta saha arasından en çok" and
headlined 136 (the number of midfielders). The frame check refused the design and its remake as
``off_idea`` (nothing about goals on screen), and the model-free fallback showed the same cut words.

Failure list (written before the code; each test names its rows):

Q1  A quote said over longer than the length the model chose (EN, TR): the window runs to the
    quote's last word, so the designer and the fallback get every quoted word.
Q2  A quote said over more than the longest scene, 8 s (EN, TR): refused (``quote_too_long``),
    never offered with a window that cuts the sentence before its fact.
Q3  A window that would end mid-sentence, before the quote does, because the next card or the
    take's last second comes first: refused (``overlaps_card``, ``in_tail``), not shortened.
Q4  A quote that starts inside the first 2.5 s, where no scene may start: refused (``in_hook``),
    because the window would lose its first words.
Q5  A ``segment`` idea: the make designs it from the window over its quote too, so the same
    rules hold and the pause lasts until the quote's last word.
Q6  The incident, replayed: the take before the video (each word timed by its share of its
    sentence) and the proposer's reply as production got it. The full 5.18 s Championship
    quote and the shorter quote both keep the goal statistic. The adjacent scene still fits.
Q7  A previously offered 3 s window expands to cover the full quote at make time.
Q8  A scene already designed (the first render places planned scenes): placed where the real
    words say its quote, for the length it was designed for, even when the real words take
    longer than 4 s; never refused back onto the estimate's window.
Q9  End to end on the real routes and Postgres (EN): an idea whose length is shorter than its
    quote is picked and made; the designer gets the whole quote and the card covers it.

Rows Q1 to Q5 also run as controls on the ten real transcripts of the replay eval
(``tests/evals/scene_ideas_replay.py``, rows F14 to F16 and the rewritten F4 and F8 rows), whose
independent check now requires every kept scene to hold its whole quote.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app.kria import scene_backend
from app.kria.opening_cut_ask import segment_words
from app.kria.scene_backend import SceneSpec
from app.services.client_protocol import clear_request_context
from app.services.planned_scenes import ReadyScene, scene_cards
from app.services.scene_ideas import MAX_SCENE_S, propose_scene_ideas
from app.services.scene_set_backend import SceneTake, _passage, _window
from app.text_fold import word_key
from tests.evals.scene_ideas_replay import replay_runner
from tests.services.scene_harness import require_test_database

TAKE_S = 40.0
# The take as the clip's understanding holds it before the first video: sentence times only.
# Sentence 7 and its times are the incident's; the others are written for this test.
UNDERSTANDING = [
    (0.4, 2.3, "Bugün Fer Lopez'i konuşalım."),
    (2.8, 7.2, "Bu sezon Championship'de oynuyor ve takımının en önemli oyuncusu."),
    (7.6, 12.4, "Maç başına 3 şut deniyor, bu ligde çok yüksek bir sayı."),
    (13.0, 18.6, "Geçen yaz takıma geldiğinde kimse ondan bu kadar çok şey beklemiyordu."),
    (19.2, 24.8, "Ama hücumda da savunmada da her maç sahanın her yerinde."),
    (25.3, 28.7, "İstatistiklere bakınca durum çok net."),
    (
        29.063,
        34.24,
        "Championship'de 136 orta saha arasından en çok gol katkısı olan ikinci oyuncu.",
    ),
    (34.6, 38.9, "Bu yüzden yaz transfer döneminde adı çok konuşulacak."),
]
INCIDENT_QUOTE = "Championship'de 136 orta saha arasından en çok gol katkısı olan ikinci oyuncu"
INCIDENT_SHOWS = "Fer Lopez'in Championship'deki gol ve asist istatistikleri."
# The words that carry the fact (2nd most goal contributions), said within 4 s.
FACT_QUOTE = "orta saha arasından en çok gol katkısı olan ikinci oyuncu"
FACT = "gol katkısı olan ikinci oyuncu"


def _words(rows=UNDERSTANDING):  # noqa: ANN001, ANN202
    """The words as ``take_before_video`` reads them: each timed by its share of its sentence."""
    return segment_words([{"start_s": a, "end_s": b, "text": t} for a, b, t in rows])


def _idea(sentence, quote, *, title, shows, length_s=3.0, mode="cover"):  # noqa: ANN001, ANN202
    return {
        "sentence": sentence,
        "quote": quote,
        "title": title,
        "shows": shows,
        "mode": mode,
        "length_s": length_s,
        "asked": False,
    }


def _propose(ideas, words=None):  # noqa: ANN001, ANN202
    return propose_scene_ideas(
        words or _words(),
        take_s=TAKE_S,
        language="tr",
        run_agent=replay_runner({"ideas": ideas}, "kri1708-quote-window"),
    )


def _planned_take(words=None) -> SceneTake:  # noqa: ANN001
    return SceneTake(
        thread_id=uuid.uuid4(),
        job_id=None,
        language="tr",
        words=tuple(words or _words()),
        take_s=TAKE_S,
        occupied=(),
    )


def _spec(quote: str, start_s: float, length_s: float, shows: str = INCIDENT_SHOWS) -> SceneSpec:
    return SceneSpec(
        title="Championship İstatistikleri",
        prompt=shows,
        mode="cover",
        quote=quote,
        start_s=start_s,
        length_s=length_s,
        own=False,
        prompt_by_creator=False,
    )


def _keys(text: str) -> list[str]:
    return [k for k in (word_key(part) for part in text.split()) if k]


def _holds_window(idea) -> bool:  # noqa: ANN001
    """The cover opens on the quote's first word and runs at least to its last."""
    return idea.start_s == idea.quote_start_s and (
        round(idea.start_s + idea.length_s, 3) >= idea.quote_end_s
    )


def _holds(passage_text: str, quote: str) -> bool:
    keys, quoted = _keys(passage_text), _keys(quote)
    return any(keys[i : i + len(quoted)] == quoted for i in range(len(keys) - len(quoted) + 1))


SHOTS = _idea(
    3,
    "Maç başına 3 şut deniyor",
    title="Şut Denemeleri",
    shows="Maç başına 3 şut denemesi.",
    length_s=2.0,
)


# ── Q6 ─────────────────────────────────────────────────────────────────────────────


def test_q6_the_incident_quote_and_the_scene_beside_it_are_kept() -> None:
    production = _idea(7, INCIDENT_QUOTE, title="Championship İstatistikleri", shows=INCIDENT_SHOWS)
    result = _propose([production, SHOTS])

    assert not result.dropped
    incident, kept = sorted(result.ideas, key=lambda idea: -idea.sentence)
    assert incident.sentence == 7 and _holds_window(incident)
    assert incident.length_s == pytest.approx(5.177, abs=0.001)
    assert kept.sentence == 3 and _holds_window(kept), "a 2 s length over a 2.18 s quote"


def test_q1_q6_the_words_that_carry_the_fact_reach_the_designer() -> None:
    fact = _idea(
        7,
        FACT_QUOTE,
        title="Gol katkısında ikinci",
        shows="136 orta saha arasında gol katkısında ikinci sıra.",
        length_s=3.0,
    )
    (idea,) = _propose([fact]).ideas
    said = idea.quote_end_s - idea.quote_start_s
    assert 3.0 < said <= MAX_SCENE_S, "the quote is longer than the length the model chose"
    assert _holds_window(idea)

    spec = _spec(idea.quote, idea.start_s, idea.length_s, shows=idea.shows)
    window = _window(spec, _planned_take(), designed=False)
    assert not isinstance(window, str), window
    passage = " ".join(w.text for w in _passage(tuple(_words()), *window))
    assert _holds(passage, FACT_QUOTE) and FACT in passage, passage


# ── Q7 ─────────────────────────────────────────────────────────────────────────────


def test_q7_a_row_offered_before_the_change_is_never_designed_on_cut_words() -> None:
    stored = _spec(INCIDENT_QUOTE, 29.063, 3.0)
    window = _window(stored, _planned_take(), designed=False)
    assert window == pytest.approx((29.063, 5.177), abs=0.001)
    assert _holds(" ".join(w.text for w in _passage(tuple(_words()), *window)), INCIDENT_QUOTE)


@pytest.mark.parametrize("mode", ["cover", "segment"])
def test_q2_full_renderer_window_fits_but_longer_quotes_are_never_truncated(mode):
    from app.pipeline.phone_talking_cutaways import MAX_WINDOW_S

    assert MAX_WINDOW_S == 4.0
    idea = _idea(7, INCIDENT_QUOTE, title="Gol", shows=INCIDENT_SHOWS, mode=mode)
    for duration in (6.5, 8.0, 8.1):
        words = _words([*UNDERSTANDING[:6], (29.063, 29.063 + duration, UNDERSTANDING[6][2])])
        result = _propose([idea], words)
        if duration <= 8:
            (kept,) = result.ideas
            assert kept.length_s == pytest.approx(duration, abs=0.001)
        else:
            assert [d.reason for d in result.dropped] == ["quote_too_long"]


# ── Q8 ─────────────────────────────────────────────────────────────────────────────


def test_q8_a_designed_scene_keeps_its_length_where_the_real_words_say_it() -> None:
    whisper = [
        (a + 0.3, b + (0.66 if t.startswith("Championship'de 136") else 0.3), t)
        for a, b, t in UNDERSTANDING
    ]
    real = _words(whisper)
    designed = ReadyScene(
        scene_id="s1",
        operation_id="op1",
        asset_id="a1",
        gcs_path="users/u/plan/i/pool/op1/scene.mp4",
        generation="1",
        quote=FACT_QUOTE,
        own=False,
        start_s=30.39,
        length_s=3.85,
    )
    cards, receipt = scene_cards([designed], words=real, take_s=TAKE_S, taken=[])
    (placed,) = receipt["placed"]
    assert placed["regrounded"], "placed where the real words say the quote"
    starts = [w["start_s"] for w in real if word_key(w["text"]) == word_key("orta")]
    assert placed["start_s"] == round(starts[-1], 3)
    assert round(placed["end_s"] - placed["start_s"], 3) == 3.85


# ── Q9 ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    require_test_database()
    from tests.kria import scene_set_chain as chain

    built = chain.seed(monkeypatch)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


def test_q9_a_picked_idea_shorter_than_its_quote_is_designed_on_the_whole_quote(world) -> None:
    from app.kria import scene_set
    from app.services.scene_set_open import open_server_set
    from tests.kria import scene_set_chain as chain

    quote = "We train on Monday, Wednesday and Friday"
    world.replay.ideas = {
        "ideas": [
            _idea(
                5,
                quote,
                title="Training days",
                shows="The three training days as a list",
                length_s=1.5,
            )
        ]
    }

    async def run():  # noqa: ANN202
        chain.video_made(world)
        assert open_server_set(world.thread_id) == "opened"
        set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
        (idea,) = (await chain.open_set(world, set_id)).scenes
        await chain.pick(world, set_id, picks=[(uuid.UUID(idea.id), None)])
        await chain.make(world, set_id, idea.id)
        chain.render_pending(world)
        return await chain.make(world, set_id, idea.id)

    view = asyncio.run(run())
    (row,) = view.scenes
    assert row.state == "ready", row
    (designed,) = world.replay.designer_payloads
    passage = designed["untrusted"]["passage"]["text"]
    assert _holds(passage, quote), passage
    (card,) = chain.scene_cards(world)
    assert (card["start_s"], card["end_s"]) == (13.4, 16.8), "the card runs to 'Friday'"
