"""KRI-1781: a scene lasts as long as the sentence it rests on, up to the longest scene drawn.

Production, 2026-12-04 (KRI-1751): the Turkish sentence "Championship'de 136 orta saha arasından
en çok gol katkısı olan ikinci oyuncu." takes 5.18 s to say. KRI-1708 made a scene cover its whole
quote, but kept the 4 s cap scenes shared with ordinary full-screen cutaways, so that sentence got
no scene at all (``quote_too_long``). Yasin's call (2026-12-06): remove the 4 s cap for scenes and
keep only a real ceiling. The one real ceiling is the scene document the renderer draws: 60 to 240
frames at 30 fps (``pipeline/scene_doc.MAX_SCENE_FRAMES``), so a scene is at most 8 s. Ordinary
cutaways keep their own 4 s cap.

Failure list (written before the code; each test names its rows):

L1  The KRI-1751 sentence quoted whole (TR, 5.18 s) is refused as ``quote_too_long``, so the
    scene the creator needed is never offered. It must be kept, its window open on the quote's
    first word and run to its last, and the words the designer gets hold the fact ("gol katkısı
    olan ikinci oyuncu"), beside the other scene of the same reply.
L2  The cap goes and nothing replaces it: a window longer than the renderer draws (over 240
    frames) is offered, and the make fails late or the card outlasts its video. A quote said
    over more than 8 s is still refused; a model length over 8 s is held to 8 s; every window
    offered fits the scene document.
L3  A ``segment`` (the creator pauses) over a quote longer than 4 s is refused or cut at 4 s.
    It must be kept and last its quote.
L4  The change leaks into ordinary cutaways, so the speaker is off screen longer in every
    Talking edit: the clip cutaway and full-screen sequence caps stay 4 s.
L5  The prompt still tells the model "within 4 seconds", so a live model never quotes a longer
    sentence even though the checks would take it: the prompt names 8 seconds, never 4.
L6  End to end on the real routes and Postgres: the KRI-1751 sentence in a take is proposed,
    picked and made; the designer gets the whole quote, and its card covers the whole quote.

The replay eval's F15 rows (``tests/evals/scene_ideas_replay.py``) run L1 to L3 on the ten real
transcripts: the 4.38 s and 4.02 s Turkish quotes are now kept, the 8.92 s English and 9.14 s and
9.34 s Turkish quotes are still refused.
"""

from __future__ import annotations

import asyncio
import uuid

from app.agents.scene_proposer import SceneProposerAgent
from app.pipeline import phone_talking_cutaways
from app.pipeline.scene_doc import MAX_SCENE_FRAMES, SCENE_FPS
from app.services import phone_overlay_grounding
from app.services.scene_ideas import build_input
from app.services.scene_set_backend import _passage, _window
from tests.routes.test_scene_quote_window import (
    FACT,
    INCIDENT_QUOTE,
    INCIDENT_SHOWS,
    SHOTS,
    TAKE_S,
    UNDERSTANDING,
    _holds,
    _holds_window,
    _idea,
    _planned_take,
    _propose,
    _spec,
    _words,
)

LONGEST_S = MAX_SCENE_FRAMES / SCENE_FPS  # 8.0: the longest scene the renderer draws
INCIDENT = 6  # index of the incident sentence in UNDERSTANDING (sentence 7)


def _championship(**overrides):  # noqa: ANN003, ANN202
    return _idea(
        7, INCIDENT_QUOTE, title="Championship İstatistikleri", shows=INCIDENT_SHOWS, **overrides
    )


def _with_incident_said_over(seconds: float) -> list[dict]:
    """The incident take with sentence 7 said over ``seconds`` (the take stays 40 s long)."""
    rows = list(UNDERSTANDING)
    start, _, text = rows[INCIDENT]
    rows[INCIDENT] = (start, round(start + seconds, 3), text)
    rows[INCIDENT + 1] = (round(start + seconds + 0.3, 3), *rows[INCIDENT + 1][1:])
    return _words(rows)


# ── L1 ─────────────────────────────────────────────────────────────────────────────


def test_l1_the_kri1751_sentence_quoted_whole_gets_its_scene() -> None:
    result = _propose([_championship(), SHOTS])

    assert result.dropped == ()
    championship, shots = sorted(result.ideas, key=lambda idea: -idea.sentence)
    assert shots.sentence == 3 and _holds_window(shots)
    said = championship.quote_end_s - championship.quote_start_s
    assert said > 5.0, "the incident quote takes 5.18 s to say"
    assert _holds_window(championship), "the window opens on 'Championship'de', ends on 'oyuncu'"

    spec = _spec(championship.quote, championship.start_s, championship.length_s)
    window = _window(spec, _planned_take(), designed=False)
    assert not isinstance(window, str), window
    passage = " ".join(w.text for w in _passage(tuple(_words()), *window))
    assert _holds(passage, INCIDENT_QUOTE) and FACT in passage, passage


# ── L2 ─────────────────────────────────────────────────────────────────────────────


def test_l2_a_quote_said_over_more_than_the_longest_scene_is_still_refused() -> None:
    over = _propose([_championship()], words=_with_incident_said_over(LONGEST_S + 0.2))
    assert [(d.sentence, d.reason) for d in over.dropped] == [(7, "quote_too_long")]

    (within,) = _propose([_championship()], words=_with_incident_said_over(LONGEST_S - 0.1)).ideas
    assert _holds_window(within)
    assert round(within.length_s * SCENE_FPS) <= MAX_SCENE_FRAMES


def test_l2_a_model_length_past_the_longest_scene_is_held_to_it() -> None:
    (idea,) = _propose([{**SHOTS, "length_s": 12.0}]).ideas
    assert idea.length_s == LONGEST_S
    assert round(idea.length_s * SCENE_FPS) <= MAX_SCENE_FRAMES


# ── L3 ─────────────────────────────────────────────────────────────────────────────


def test_l3_a_pause_over_a_quote_longer_than_four_seconds_lasts_its_quote() -> None:
    (idea,) = _propose([_championship(mode="segment", length_s=2.0)]).ideas
    said = idea.quote_end_s - idea.quote_start_s
    assert idea.mode == "segment" and said > 5.0
    assert idea.length_s >= round(said, 3), "the pause lasts until 'oyuncu'"


# ── L4 ─────────────────────────────────────────────────────────────────────────────


def test_l4_ordinary_cutaways_keep_their_four_second_cap() -> None:
    assert phone_talking_cutaways.MAX_WINDOW_S == 4.0
    assert phone_overlay_grounding._FS_MAX_WINDOW_S == 4.0


# ── L5 ─────────────────────────────────────────────────────────────────────────────


def test_l5_the_prompt_names_the_longest_scene_not_four_seconds() -> None:
    scene_input = build_input(_words(), take_s=TAKE_S, language="tr")
    prompt = SceneProposerAgent(None).render_prompt(scene_input)
    assert "within 8 seconds" in prompt
    assert "4 seconds" not in prompt and "4.0 seconds" not in prompt


# ── L6 ─────────────────────────────────────────────────────────────────────────────

# The scene-set harness take (20 s, a picture card at 17-18.5 s) with its fourth and fifth
# sentences replaced by the KRI-1751 sentence, said over 5.2 s.
LONG_TAKE = [
    (0.0, 2.4, "Hey everyone, today it is football."),
    (2.6, 6.0, "We won 3 games in a row this month."),
    (6.2, 9.6, "Our coach moved us to a 4-3-3 formation."),
    (9.8, 15.0, "Championship'de 136 orta saha arasından en çok gol katkısı olan ikinci oyuncu."),
    (15.2, 16.8, "We train on Monday."),
    (17.0, 19.0, "See you next week."),
]


def test_l6_the_kri1751_sentence_is_proposed_made_and_placed_whole(monkeypatch) -> None:  # noqa: ANN001
    from app.kria import scene_backend, scene_set
    from app.services.client_protocol import clear_request_context
    from app.services.scene_set_open import open_server_set
    from tests.kria import scene_set_chain as chain
    from tests.services.scene_harness import require_test_database

    require_test_database()
    world = chain.seed(monkeypatch, sentences=LONG_TAKE)
    try:
        # The model's 3 s length, as in production: the window must still run to the last word.
        world.replay.ideas = {
            "ideas": [_idea(4, INCIDENT_QUOTE, title="İstatistik", shows=INCIDENT_SHOWS)]
        }
        world.replay.designs[INCIDENT_SHOWS] = chain.scene_answer("Gol katkısında ikinci")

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
        assert _holds(passage, INCIDENT_QUOTE) and FACT in passage, passage
        (card,) = chain.scene_cards(world)
        assert (card["start_s"], card["end_s"]) == (9.8, 15.0), "the card runs to 'oyuncu'"
    finally:
        scene_backend.register_backend(None)
        clear_request_context()
