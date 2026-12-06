"""KRI-1713 and KRI-1716: customizing scenes on a phone Talking edit once its first video exists.

The 2026-12-05 report (TestFlight 2197, thread a92e8dff, a Turkish take): "I couldn't update the
prompts used. It only generates what is suggested." The idea she picked before the first video was
made and placed in it. Then Edit prompt (twice) and Try again from the card's pencil each failed
``passage_gone`` before anything was designed. The Talking worker keeps the take's words as
``{text, start_s, end_s, confidence}`` records (``overlay_transcript``), and the scene set read
them as ``{word, start_s, end_s}`` records, so after the first video it found no words at all. The
card's window was right: the edit's cleanup cut took 0.455 s off the start, and the card at
16.425 s on the video maps back to 16.88 s on the take, where she says the idea's quote.

Failure list (written before the fix; each test names its rows):

S1  Edit prompt on a scene the first video placed designs once, for her words under its card, and
    the new scene replaces it in the card (the incident).
S2  Try again on that scene designs again, for the same words, and replaces it (the incident).
S3  Edit words on a scene the first video placed calls no model and replaces it.
S4  The take is Turkish: the passage is her Turkish words as the worker heard them, apostrophes
    and dotless i kept.
S5  A planned pick with an edited idea prompt and a prompt of her own: the designer is asked for
    her edited prompt and may show its figures (it counts as hers); her own prompt is designed as
    she wrote it; the first video plays both.
S6  The edit's cleanup cut took the start of the take (the incident's 0.455 s): the card plays
    earlier on the video than its words on the take, and Edit prompt and Try again still design
    for the words under it.
S7  A card spanning a cut (the cleanup took a pause out of the middle of its sentence): Edit
    prompt designs for the words she says under the card on both sides of the cut, the same
    passage its first make was designed for, and the new scene keeps the card's window.
S8  An edit that reorders passages of the take: none can be made, so there is nothing to map.
    The speaker's kept segments come from the cleanup cut, which keeps them sorted
    (``silence_cut.CutPlan``), the opening, end and named cuts only trim them
    (``phone_opening_cut``), and an editor Save reads them back in timeline order; the plan
    refuses an extra speaker's out of order. No test: no state to build.
S9  Her ask answered after the first video: a picked idea is made (it failed ``passage_gone``)
    and so is a prompt of her own (it failed ``no_room``). The set the server opens for a later
    video offers ideas again (it found ``no_speech``): ``tests/routes/test_scene_set_backend.py``
    and every scene chain now keep the take in the worker's own record shape.
S10 The take no longer says any words under the card (the video was made again from other
    words): Edit prompt fails ``passage_gone`` and nothing is designed.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app.kria import scene_backend
from app.services.client_protocol import clear_request_context
from app.services.scene_set_open import open_planned_set, open_server_set
from tests.kria import scene_change_chain as cc
from tests.kria import scene_planned_chain as planned
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import require_test_database

require_test_database()

TAKE = [
    [0.0, 2.4, "Fenerbahçe Fer Lopez ile ilgileniyor."],
    [2.6, 6.0, "Fer Lopez bu sene harika bir performans sergiliyor."],
    [6.2, 9.6, "Kendisi 22 yaşında ve Türkiye'deki artı dört kuralına uygun bir oyuncu."],
    [9.8, 13.2, "Ofansif orta saha bölgesinde görev yapıyor."],
    [13.4, 16.8, "Bence Fenerbahçe için doğru bir transfer."],
    [17.0, 19.0, "Görüşmek üzere."],
]
QUOTE = "Kendisi 22 yaşında ve Türkiye'deki artı dört kuralına uygun bir oyuncu"
SHOWS = "Fer Lopez 22 yaşındadır ve Türkiye'deki artı dört kuralına uygundur."
EDITED = "Bu sezon 9 gol ve 7 asist"
OWN = "Fenerbahçe arması"
NEW_PROMPT = "Fer Lopez 22 yaşında. Arka plan futbol sahası olsun"


def _idea(sentence: int, quote: str, title: str, shows: str) -> dict:
    return {
        "sentence": sentence,
        "quote": quote,
        "title": title,
        "shows": shows,
        "mode": "cover",
        "length_s": 3.0,
        "asked": False,
    }


def _answer(*lines: str, facts: tuple = ()) -> dict:
    return chain.scene_answer(*lines, facts=[chain.cite(*fact) for fact in facts])


@pytest.fixture(autouse=True)
def _clean():
    yield
    scene_backend.register_backend(None)
    clear_request_context()


def _turkish_world(monkeypatch) -> planned.World:  # noqa: ANN001
    world = planned.seed(monkeypatch, understanding=TAKE, request="Bir düzenleme öner.")
    world.replay.ideas = {
        "ideas": [
            _idea(3, QUOTE, "Oyuncu Bilgileri", SHOWS),
            _idea(2, "Fer Lopez bu sene harika bir performans sergiliyor", "Performans", "Formu"),
        ]
    }
    world.replay.designs = {
        SHOWS: _answer("22 yaşında", "artı dört kuralına uygun", facts=(("22", "passage", "22"),)),
        EDITED: _answer("9 gol", "7 asist", facts=(("9", "prompt", "9 gol"), ("7", "prompt", "7"))),
        OWN: _answer("Fenerbahçe"),
    }
    return world


async def _answer_and_make(world: planned.World, picks, own) -> dict[str, str]:  # noqa: ANN001
    """Her one answer to the planned ask, then the phone's makes until no row is left to start;
    each scene renders. The rows' ids by their prompt."""
    set_id = planned.set_ids(world)["ideas"]
    rows = {r["title"]: r["id"] for r in planned.newest(world)[str(set_id)]["scenes"]}
    view = await planned.pick(
        world, set_id, picks=[(uuid.UUID(rows[t]), p) for t, p in picks], own=own
    )
    made = {s.prompt: s.id for s in view.scenes if s.state == "making"}
    for _ in range(3):
        for scene_id in made.values():
            await planned.make(world, set_id, scene_id)
        planned.render_pending(world)
    return made


def _first_video(world: planned.World) -> dict:
    job = planned.render_first_video(world, planned.dispatch(world), whisper=TAKE)
    planned.video_made(world, str(job.assembly_plan["variants"][0]["render_generation_id"]))
    assert open_server_set(world.thread_id) == "planned"
    return job


def _rows(world: planned.World) -> dict[str, dict]:
    set_id = planned.set_ids(world)["ideas"]
    return {r["prompt"]: r for r in planned.newest(world)[str(set_id)]["scenes"]}


def _shows(world: planned.World, card_id: str) -> str | None:
    """The file the card plays in the draft of her Talking edit."""
    from sqlalchemy import select

    from app.database import sync_session
    from app.models import CreatorEditDraft

    with sync_session() as db:
        head = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.item_id,
                CreatorEditDraft.variant_key == "subtitled",
                CreatorEditDraft.is_head.is_(True),
            )
        )
        cards = head.snapshot_json["editor_payload"]["media_overlays"]
    return next((c["src_gcs_path"] for c in cards if c["id"] == card_id), None)


def _under_card(world, before: int) -> bool:  # noqa: ANN001
    """The designer was asked for her words under the card: the quote's words from its start,
    as far as the card plays (the harness binds every scene video at 3 s)."""
    passage = world.replay.designer_payloads[before]["untrusted"]["passage"]["text"]
    return passage.startswith("Kendisi 22 yaşında ve Türkiye'deki") and QUOTE.startswith(passage)


def test_s1_to_s5_a_planned_scene_in_the_first_video_takes_every_change(monkeypatch):
    world = _turkish_world(monkeypatch)

    async def go() -> None:
        assert open_planned_set(world.thread_id) == "opened"
        await _answer_and_make(
            world, picks=[("Oyuncu Bilgileri", None), ("Performans", EDITED)], own=[OWN]
        )
        assert world.replay.designed_prompts() == [SHOWS, EDITED, OWN]
        job = _first_video(world)
        assets = planned.scene_assets(world)
        played = {p["asset_id"] for p in planned.first_video_scenes(job)}
        assert set(assets.values()) <= played and len(assets) == 3, (assets, played)
        rows = _rows(world)
        assert {p: r["state"] for p, r in rows.items()} == dict.fromkeys(
            (SHOWS, EDITED, OWN), "ready"
        )
        assert "9 gol" in cc.shown(rows[EDITED]["operation_id"]), "her edited prompt is hers"
        assert "Fenerbahçe" in cc.shown(rows[OWN]["operation_id"])

        card, scene = rows[SHOWS]["placement_id"], rows[SHOWS]["operation_id"]
        world.replay.designs[SHOWS] = _answer(
            "22", "yaşında bir oyuncu", facts=(("22", "passage", "22"),)
        )
        before = len(world.replay.designer_payloads)
        view = await cc.changed(world, card, uuid.uuid4(), kind="again", operation_id=scene)
        again = cc.by_card(view, card)
        assert (again.change.kind, again.change.state) == ("again", "ready"), again.change
        assert _under_card(world, before)
        assert cc.shown(again.operation_id) == ["22", "yaşında bir oyuncu"]

        world.replay.designs[NEW_PROMPT] = _answer(
            "Fer Lopez", "22 yaşında", facts=(("22", "passage", "22"),)
        )
        before = len(world.replay.designer_payloads)
        view = await cc.changed(
            world,
            card,
            uuid.uuid4(),
            kind="prompt",
            prompt=NEW_PROMPT,
            operation_id=again.operation_id,
        )
        edited = cc.by_card(view, card)
        assert (edited.change.kind, edited.change.state) == ("prompt", "ready"), edited.change
        assert _under_card(world, before)
        assert world.replay.designer_payloads[before]["untrusted"]["prompt"] == NEW_PROMPT
        assert cc.shown(edited.operation_id) == ["Fer Lopez", "22 yaşında"]
        assert _shows(world, card) == cc.operation(edited.operation_id).output_path

        other = rows[OWN]["placement_id"]
        key = (await cc.words(world, other)).words[0].key
        designed = len(world.replay.designer_payloads)
        view = await cc.changed(
            world,
            other,
            uuid.uuid4(),
            kind="words",
            words=[{"key": key, "text": "Sarı Lacivert"}],
            operation_id=rows[OWN]["operation_id"],
        )
        worded = cc.by_card(view, other)
        assert (worded.change.kind, worded.change.state) == ("words", "ready"), worded.change
        assert cc.shown(worded.operation_id) == ["Sarı Lacivert"]
        assert len(world.replay.designer_payloads) == designed

    asyncio.run(go())


def test_s9_her_ask_answered_after_the_first_video_is_made(monkeypatch):
    world = _turkish_world(monkeypatch)

    async def go() -> None:
        assert open_planned_set(world.thread_id) == "opened"
        job = _first_video(world)
        assert planned.first_video_scenes(job) == []
        made = await _answer_and_make(world, picks=[("Oyuncu Bilgileri", None)], own=[OWN])
        rows = _rows(world)
        assert {p: (rows[p]["state"], rows[p]["error_code"]) for p in made} == {
            SHOWS: ("ready", None),
            OWN: ("ready", None),
        }
        assert all(rows[p]["placement_id"] for p in made)
        assert world.replay.designed_prompts() == [SHOWS, OWN]
        shows = next(p for p in world.replay.designer_payloads if p["untrusted"]["prompt"] == SHOWS)
        assert shows["untrusted"]["passage"]["text"] == f"{QUOTE}."

    asyncio.run(go())


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    return chain.seed(monkeypatch)


def _take(world: chain.World, sentences: list[tuple[float, float, str]]) -> None:
    from app.database import sync_session
    from app.models import Job

    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        variant = {**plan["variants"][0], "overlay_transcript": chain.transcript(sentences)}
        job.assembly_plan = {**plan, "variants": [variant]}
        db.commit()


async def _design_change(world: chain.World, card_id: str, operation_id: str, **body) -> tuple:  # noqa: ANN003
    before = len(world.replay.designer_payloads)
    view = await cc.changed(world, card_id, uuid.uuid4(), operation_id=operation_id, **body)
    return cc.by_card(view, card_id), world.replay.designer_payloads[before]


async def test_s6_a_cut_start_moves_the_card_and_each_change_finds_its_words(world):
    chain.pin_cut(world, [(0.455, chain.TAKE_S)])
    # KRI-1773: "We won 3 games" (2.6 s on the take) plays at 2.145 s, inside the video's hook,
    # so it is not offered and "12 goals" is the second idea.
    _set_id, (cover,) = await cc.placed(world, picks=[(1, None)])
    assert cover.title == "12 goals"
    assert cc.card(world, cover.placement_id)["start_s"] == pytest.approx(9.8 - 0.455)
    world.replay.designs["Twelve on a scoreboard"] = chain.scene_answer(
        "12 goals", facts=[chain.cite("12", "passage", "I scored 12 goals")]
    )
    edited, asked = await _design_change(
        world,
        cover.placement_id,
        cover.operation_id,
        kind="prompt",
        prompt="Twelve on a scoreboard",
    )
    assert edited.change.state == "ready", edited.change
    assert asked["untrusted"]["passage"]["text"].startswith("I scored 12 goals")
    again, asked = await _design_change(
        world, cover.placement_id, edited.operation_id, kind="again"
    )
    assert again.change.state == "ready", again.change
    assert asked["untrusted"]["passage"]["text"].startswith("I scored 12 goals")
    assert (
        cc.save_paths(world)[round(9.8 - 0.455, 3)] == cc.operation(again.operation_id).output_path
    )


async def test_s7_a_card_spanning_a_cut_is_designed_for_the_words_on_both_sides(world):
    sentences = list(chain.SENTENCES)
    sentences[3:4] = [(9.8, 11.0, "I scored 12 goals"), (11.6, 13.2, "across the season.")]
    chain.pin_cut(world, [(0.0, 11.1), (11.5, chain.TAKE_S)])
    _take(world, sentences)
    first = len(world.replay.designer_payloads)
    _set_id, (cover,) = await cc.placed(world, picks=[(2, None)])
    made = world.replay.designer_payloads[first]["untrusted"]["passage"]
    window = [cc.card(world, cover.placement_id)[k] for k in ("start_s", "end_s")]
    assert window[0] < 11.1 < window[1], window
    world.replay.designs["Twelve on a scoreboard"] = chain.scene_answer(
        "12 goals", facts=[chain.cite("12", "passage", "I scored 12 goals")]
    )
    edited, asked = await _design_change(
        world,
        cover.placement_id,
        cover.operation_id,
        kind="prompt",
        prompt="Twelve on a scoreboard",
    )
    assert edited.change.state == "ready", edited.change
    assert asked["untrusted"]["passage"] == made
    assert made["text"] == "I scored 12 goals across the season."
    assert [cc.card(world, cover.placement_id)[k] for k in ("start_s", "end_s")] == window


async def test_s10_a_card_with_no_words_under_it_is_refused_before_any_design(world):
    _set_id, (cover,) = await cc.placed(world, picks=[(2, None)])
    _take(world, [s for s in chain.SENTENCES if not 9.8 <= s[0] < 13.2])
    designed = len(world.replay.designer_payloads)
    view = await cc.change(
        world,
        cover.placement_id,
        uuid.uuid4(),
        kind="prompt",
        prompt="Twelve on a scoreboard",
        operation_id=cover.operation_id,
    )
    refused = cc.by_card(view, cover.placement_id).change
    assert (refused.state, refused.error_code) == ("failed", "passage_gone"), refused
    assert len(world.replay.designer_payloads) == designed
