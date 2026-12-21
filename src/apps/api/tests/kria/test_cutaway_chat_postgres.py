"""Ask in chat for a generated clip over speech (KRI-1822), on real Postgres.

The copilot's answers are HAND-WRITTEN. The prompt writer is stubbed. fal is never called.

Failure list:
  H1 EN ask offers a clip over the quoted words; nothing is paid.
  H2 TR ask: Turkish reply, same offer.
  H3 after a pause cut, start_s is on the edited-video clock.
  H4 collision (no_room): refuse, no event, no pay.
  H5 suitable creator footage: name the clip, skip generation.
  H5b a generated scene whose words match is not creator footage; the turn still offers.
  H6 flag off, or a build without protocol 78 and generatedCutaways: no family, no offer.
  H7 stored prompt is used on the later quote; digest stays stable.
  H8 a writer prompt with a logo or a named player is sanitized before it is stored.
  H9 Voiceover host can offer; a host that is neither Talking nor Voiceover cannot.
  H10 redelivered task offers once.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.database import sync_session
from app.kria import cutaway_chat
from app.models import CreationThread, CreatorAgentSession, Job, PlanItemAsset
from app.services import cutaways
from app.services.client_protocol import (
    bind_sending_build,
    clear_request_context,
    set_client_features,
)
from tests.kria import cutaway_chain
from tests.kria import cutaway_chat_chain as cc
from tests.kria.cutaway_chain import QUOTE, TURKISH_QUOTE, WINDOW
from tests.services.scene_harness import require_test_database

require_test_database()

EN = {
    "message": "show a clip when I say I scored 12 goals",
    "language": "en",
    "copilot": {
        "intent": "edit",
        "confidence": 0.9,
        "reply": "On it.",
        "ops": [{"op": "request_cutaway", "quote": QUOTE}],
    },
}
TR = {
    "message": "12 gol attım derken bir klip göster",
    "language": "tr",
    "copilot": {
        "intent": "edit",
        "confidence": 0.9,
        "reply": "Tamam.",
        "ops": [{"op": "request_cutaway", "quote": TURKISH_QUOTE}],
    },
}


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = cutaway_chain.start(monkeypatch)
    yield built
    cutaway_chain.finish(built)


@pytest.fixture
def rig(world, monkeypatch):  # noqa: ANN001, ANN201
    return cc.install(world, monkeypatch)


async def test_h1_h3_an_english_ask_offers_a_clip_on_the_edited_clock(world, rig):
    turn = await cc.chat(world, rig, EN)
    assert turn["status"] == "completed", turn
    assert "Make clip" in (turn["reply"] or "")
    assert turn["cutaway_actions"] and turn["enqueued"] == 1
    assert cc.events(world) == []
    assert await cc.run_enqueued(rig) == [["offered"]]
    (event,) = cc.events(world)
    assert event.payload["quote"] == QUOTE
    assert event.payload["v"] == 1
    stored = next(iter(cc.offers(world).values()))
    assert stored["start_s"] == pytest.approx(WINDOW[0], abs=0.15)
    assert stored["said_at_s"] == pytest.approx(9.8, abs=0.15)
    assert world.fake.submits == []
    assert world.operations() == []


def _ready_voiceover_chat(world) -> None:  # noqa: ANN001
    """The pin leaves a narrated variant in flight; chat needs it ready and targeted."""
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        plan["variants"] = [{**plan["variants"][0], "render_status": "ready"}]
        job.assembly_plan = plan
        thread = db.get(CreationThread, world.edit.thread_id)
        session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
        session.target_variant_id = "narrated"
        db.commit()


async def test_h2_a_turkish_ask_replies_in_turkish(world, rig, monkeypatch):
    cutaway_chain.make_it_a_voiceover(world, monkeypatch, sentences=cutaway_chain.TURKISH)
    _ready_voiceover_chat(world)
    turn = await cc.chat(world, rig, TR)
    assert turn["status"] == "completed", turn
    assert "Klip yap" in (turn["reply"] or "")
    assert await cc.run_enqueued(rig) == [["offered"]]
    assert cc.events(world)[0].payload["quote"] == TURKISH_QUOTE
    assert world.fake.submits == []


async def test_h4_a_collision_is_refused_and_nothing_is_offered(world, rig):
    spec = {
        **EN,
        "message": "show a clip when I say see you next week",
        "copilot": {
            **EN["copilot"],
            "ops": [{"op": "request_cutaway", "quote": "See you next week"}],
        },
    }
    turn = await cc.chat(world, rig, spec)
    assert turn["status"] == "completed", turn
    assert "too close" in (turn["reply"] or "").lower() or "no_room" in (turn["reply"] or "")
    assert not turn["cutaway_actions"]
    assert cc.events(world) == []
    assert world.fake.submits == []


async def test_h5_suitable_footage_skips_generation(world, rig):
    with sync_session() as db:
        db.add(
            PlanItemAsset(
                user_id=world.edit.user_id,
                plan_item_id=world.edit.item_id,
                kind="video",
                status="ready",
                media_status="ready",
                gcs_path=f"users/{world.edit.user_id}/goals.mp4",
                source_filename="season-goals.mp4",
                user_context="I scored 12 goals this season",
                analysis={"subject": "scored goals", "description": "player scores"},
            )
        )
        db.commit()
    turn = await cc.chat(world, rig, EN)
    assert "I scored 12 goals this season" in (turn["reply"] or "")
    assert not turn["cutaway_actions"]
    assert cc.events(world) == []
    assert world.fake.submits == []


async def test_h5_a_generated_scene_is_not_creator_footage(world, rig):
    with sync_session() as db:
        db.add(
            PlanItemAsset(
                user_id=world.edit.user_id,
                plan_item_id=world.edit.item_id,
                kind="video",
                status="ready",
                media_status="ready",
                gcs_path=f"users/{world.edit.user_id}/scene-goals.mp4",
                source_filename="scene-goals.mp4",
                user_context="I scored 12 goals this season",
                analysis={
                    "source": "generated_scene",
                    "subject": "scored goals",
                    "description": "player scores",
                },
            )
        )
        db.commit()
    turn = await cc.chat(world, rig, EN)
    assert turn["status"] == "completed", turn
    assert "Make clip" in (turn["reply"] or "")
    assert turn["cutaway_actions"] and turn["enqueued"] == 1
    assert "already have a clip" not in (turn["reply"] or "").lower()
    assert world.fake.submits == []


async def test_h6_flag_off_starts_nothing(world, rig, monkeypatch):
    monkeypatch.setattr(settings, "generated_cutaways_enabled", False)
    turn = await cc.chat(world, rig, EN)
    assert not turn["cutaway_actions"]
    assert turn["enqueued"] == 0
    assert cc.events(world) == []
    assert "GENERATED CLIPS FROM CHAT" not in "".join(rig.copilot.prompts)


async def test_h7_the_later_quote_uses_the_stored_prompt(world, rig):
    await cc.chat(world, rig, EN)
    await cc.run_enqueued(rig)
    stored = next(iter(cc.offers(world).values()))
    token = bind_sending_build(99)
    set_client_features("sceneSets,generatedCutaways")
    try:
        with sync_session() as db:
            offer = cutaways.quote_cutaway(db, world.edit.user_id, world.edit.item_id, quote=QUOTE)
            again = cutaways.quote_cutaway(db, world.edit.user_id, world.edit.item_id, quote=QUOTE)
    finally:
        clear_request_context()
        del token
    assert offer.payload["prompt"] == stored["prompt"] == cc.WRITTEN
    assert offer.digest == again.digest
    assert world.fake.submits == []


async def test_h8_a_dirty_writer_prompt_is_sanitized(world, rig, monkeypatch):
    monkeypatch.setattr(
        cutaway_chat,
        "write_prompt",
        lambda **_k: "Nike logo of Messi, anonymous boots on wet grass at dusk, one shot.",
    )
    await cc.chat(world, rig, EN)
    await cc.run_enqueued(rig)
    prompt = next(iter(cc.offers(world).values()))["prompt"]
    assert "nike" not in prompt.lower()
    assert "messi" not in prompt.lower()
    assert "logo" not in prompt.lower()


async def test_h9_a_non_speech_host_starts_nothing(world, rig):
    world.set_variant(resolved_archetype="montage", render_destination="device")
    turn = await cc.chat(world, rig, EN)
    assert not turn["cutaway_actions"]
    assert turn["enqueued"] == 0
    assert cc.events(world) == []
    assert "GENERATED CLIPS FROM CHAT" not in "".join(rig.copilot.prompts)


async def test_h10_a_redelivered_task_offers_once(world, rig):
    turn = await cc.chat(world, rig, EN)
    assert await cc.run_enqueued(rig) == [["offered"]]
    rig.enqueued.append({"turn_id": turn["turn_id"]})
    assert await cc.run_enqueued(rig) == [["exists"]]
    assert len(cc.events(world)) == 1
    assert world.fake.submits == []


def test_h6_visible_events_hide_the_offer_when_the_flag_is_off(monkeypatch):
    monkeypatch.setattr(settings, "generated_cutaways_enabled", False)
    row = type("E", (), {"event_type": cutaway_chat.EVENT_TYPE})()
    other = type("E", (), {"event_type": "assistant_message"})()
    assert cutaway_chat.visible_events([row, other]) == [other]


async def test_h6_an_older_build_starts_nothing(world, rig):
    turn = await cc.chat(world, rig, EN, protocol=77)
    assert not turn["cutaway_actions"]
    assert turn["enqueued"] == 0
    assert cc.events(world) == []
    assert "GENERATED CLIPS FROM CHAT" not in "".join(rig.copilot.prompts)


async def test_h6_a_build_without_the_token_starts_nothing(world, rig):
    set_client_features("sceneSets")
    turn = await cc.chat(world, rig, EN, protocol=99)
    assert not turn["cutaway_actions"]
    assert turn["enqueued"] == 0
    assert cc.events(world) == []
    assert "GENERATED CLIPS FROM CHAT" not in "".join(rig.copilot.prompts)


def test_h6_visible_events_hide_the_offer_from_an_older_build(monkeypatch):
    monkeypatch.setattr(settings, "generated_cutaways_enabled", True)
    token = bind_sending_build(77)
    set_client_features("sceneSets,generatedCutaways")
    try:
        row = type("E", (), {"event_type": cutaway_chat.EVENT_TYPE})()
        other = type("E", (), {"event_type": "assistant_message"})()
        assert cutaway_chat.visible_events([row, other]) == [other]
    finally:
        clear_request_context()
        del token


def test_h6_visible_events_hide_the_offer_without_the_token(monkeypatch):
    monkeypatch.setattr(settings, "generated_cutaways_enabled", True)
    token = bind_sending_build(99)
    set_client_features("sceneSets")
    try:
        row = type("E", (), {"event_type": cutaway_chat.EVENT_TYPE})()
        other = type("E", (), {"event_type": "assistant_message"})()
        assert cutaway_chat.visible_events([row, other]) == [other]
    finally:
        clear_request_context()
        del token


def test_h6_visible_events_keep_the_offer_for_a_qualifying_build(monkeypatch):
    monkeypatch.setattr(settings, "generated_cutaways_enabled", True)
    token = bind_sending_build(99)
    set_client_features("sceneSets,generatedCutaways")
    try:
        row = type("E", (), {"event_type": cutaway_chat.EVENT_TYPE})()
        other = type("E", (), {"event_type": "assistant_message"})()
        assert cutaway_chat.visible_events([row, other]) == [row, other]
    finally:
        clear_request_context()
        del token
