"""Ask in chat for a generated clip over speech (KRI-1822), on real Postgres.

The copilot's answers are HAND-WRITTEN. The prompt writer is stubbed. fal is never called.

Failure list:
  H1 EN ask offers a clip over the quoted words; nothing is paid.
  H2 TR ask: Turkish reply, same offer.
  H3 after a pause cut, start_s is on the edited-video clock.
  H4 collision (no_room): refuse, no event, no pay.
  H5 suitable creator footage: name the clip and still offer a new one.
  H5b a generated scene whose words match is not creator footage; the turn still offers.
  H5c one shared word is not a reason to refuse the clip.
  H6 flag off, or a build without protocol 78 and generatedCutaways: no family, no offer.
  H7 stored prompt is used on the later quote; digest stays stable.
  H8 a writer prompt with a logo or a named player is rejected before it is stored.
  H9 Voiceover host can offer; a host that is neither Talking nor Voiceover cannot.
  H10 redelivered task offers once.
  H11 asking again posts a new offer card.
  H12 two clip requests, or a clip beside a scene, both start.
  H13 a lost earlier offer is still redriven after a later ask.
  H14 a video-clock second after a pause cut maps to the recording.
  H15 a suggestion dismissed while the writer runs stays dismissed.
  H16 a quote over 300 characters is explained, not "Try again".
  H17 a question back still starts the clip request.
  H18 a refused clip does not claim changes were prepared.
  H19 an older redelivery after a newer offer does not rewrite the prompt.
  H20 asking again keeps the newest prompt after a Postgres JSONB reload.
  H21 more than 20 offers keeps the 20 newest after a JSONB reload.
  H22 a cut-video second near another recording second still names the later word.
  H23 (KRI-1911) an English chat about a Turkish video: the writer is told the video's language;
      the reply stays in the chat's.

A visual joke after a setup phrase (KRI-1826):
  J1 a joke ask offers a clip after the setup; the pitch is posted for her tone review before
     the card, and nothing is paid.
  J2 the phone's card sends only the words and the second: the joke's window and prompt.
  J3 she rejects the idea and asks for another: a new pitch, the newest prompt is quoted, and
     nothing was paid.
  J4 the writer finds no clean joke: no card, a sentence asking what to show.
  J5 she speaks again too soon after the setup: a plain refusal, no card.
  J6 the tone review shows what fal gets: the prompt itself to an English speaker; a Turkish
     pitch that shows a person is no joke, never the English prompt.
  J7 the turn's own sentence promises no clip before the writer has answered.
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
    assert "Klip oluştur" in (turn["reply"] or "")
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


async def test_h5_suitable_footage_still_offers_a_clip(world, rig):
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
    assert "Make clip" in (turn["reply"] or "")
    assert turn["cutaway_actions"] and turn["enqueued"] == 1
    assert await cc.run_enqueued(rig) == [["offered"]]
    assert cc.events(world)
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
    assert prompt == cutaways.template_prompt(QUOTE)
    assert "nike" not in prompt.lower()
    assert "messi" not in prompt.lower()
    assert "nike logo" not in prompt.lower()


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


async def test_h5c_one_shared_word_still_offers_the_clip(world, rig):
    with sync_session() as db:
        db.add(
            PlanItemAsset(
                user_id=world.edit.user_id,
                plan_item_id=world.edit.item_id,
                kind="video",
                status="ready",
                media_status="ready",
                gcs_path=f"users/{world.edit.user_id}/pasta.mp4",
                source_filename="pasta.mp4",
                user_context="A young woman cooking pasta",
                analysis={"description": "A young woman cooking pasta"},
            )
        )
        db.commit()
    spec = {
        **EN,
        "copilot": {
            **EN["copilot"],
            "ops": [
                {
                    "op": "request_cutaway",
                    "quote": QUOTE,
                    "idea": "When I was young in Istanbul",
                }
            ],
        },
    }
    turn = await cc.chat(world, rig, spec)
    assert "young woman cooking pasta" in (turn["reply"] or "").lower()
    assert "Make clip" in (turn["reply"] or "")
    assert turn["cutaway_actions"] and turn["enqueued"] == 1
    assert await cc.run_enqueued(rig) == [["offered"]]
    assert world.fake.submits == []


async def test_h11_asking_again_posts_a_new_offer_card(world, rig):
    first = await cc.chat(world, rig, EN)
    assert await cc.run_enqueued(rig) == [["offered"]]
    second = await cc.chat(world, rig, EN)
    assert "Make clip" in (second["reply"] or "")
    assert await cc.run_enqueued(rig) == [["offered"]]
    events = cc.events(world)
    assert len(events) == 2
    assert events[0].payload["offer_id"] != events[1].payload["offer_id"]
    assert events[0].payload["cutaway_id"] == events[1].payload["cutaway_id"]
    assert first["turn_id"] != second["turn_id"]
    assert world.fake.submits == []


async def test_h12_two_clip_requests_both_start(world, rig):
    spec = {
        **EN,
        "message": "show a clip when I say I scored 12 goals and when I say We won 3 games",
        "copilot": {
            **EN["copilot"],
            "ops": [
                {"op": "request_cutaway", "quote": QUOTE},
                {"op": "request_cutaway", "quote": "We won 3 games"},
            ],
        },
    }
    turn = await cc.chat(world, rig, spec)
    assert turn["status"] == "completed", turn
    assert turn["cutaway_actions"] and len(turn["cutaway_actions"]) == 2
    assert turn["enqueued"] == 1
    assert await cc.run_enqueued(rig) == [["offered", "offered"]]
    assert len(cc.events(world)) == 2
    assert world.fake.submits == []


async def test_h12_a_clip_beside_a_scene_still_starts(world, rig, monkeypatch):
    from app.tasks import scene_sets as scene_set_tasks

    scene_jobs: list[dict] = []
    monkeypatch.setattr(
        scene_set_tasks.run_chat_scene_actions,
        "apply_async",
        lambda *a, **k: scene_jobs.append(k["kwargs"]),
        raising=False,
    )
    spec = {
        **EN,
        "message": "add a scene about the formation and show a clip when I say I scored 12 goals",
        "copilot": {
            **EN["copilot"],
            "ops": [
                {"op": "request_scenes", "request": "a scene about the formation"},
                {"op": "request_cutaway", "quote": QUOTE},
            ],
        },
    }
    turn = await cc.chat(world, rig, spec)
    assert turn["status"] == "completed", turn
    assert turn["cutaway_actions"] and turn["enqueued"] == 1
    assert "Make clip" in (turn["reply"] or "")
    assert scene_jobs
    assert await cc.run_enqueued(rig) == [["offered"]]
    assert world.fake.submits == []


async def test_h13_a_lost_earlier_offer_is_redriven_after_a_later_ask(world, rig, monkeypatch):
    from app.tasks import scene_sets as scene_set_tasks

    def broker_refuses(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise ConnectionError("broker down")

    real = scene_set_tasks.run_chat_cutaway_actions.apply_async
    monkeypatch.setattr(
        scene_set_tasks.run_chat_cutaway_actions, "apply_async", broker_refuses, raising=False
    )
    lost = await cc.chat(world, rig, EN)
    monkeypatch.setattr(
        scene_set_tasks.run_chat_cutaway_actions, "apply_async", real, raising=False
    )
    later = {
        **EN,
        "message": "show a clip when I say We won 3 games",
        "copilot": {
            **EN["copilot"],
            "ops": [{"op": "request_cutaway", "quote": "We won 3 games"}],
        },
    }
    asked = await cc.chat(world, rig, later)
    assert await cc.run_enqueued(rig) == [["offered"]]
    cc.age_turn(lost["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 10)
    cc.age_turn(asked["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 5)
    assert cc.redrive() == 1
    assert rig.enqueued[0]["turn_id"] == lost["turn_id"]
    assert await cc.run_enqueued(rig) == [["offered"]]
    assert len(cc.events(world)) == 2


async def test_h14_a_video_clock_second_maps_to_the_recording_after_a_pause_cut(world, rig):
    from app.services.scene_set_backend import load_take
    from tests.kria import scene_set_chain as chain

    chain.pin_cut(world.edit, [(0.0, 6.1), (12.1, chain.TAKE_S)])
    world.set_variant(render_status="ready")
    with sync_session() as db:
        take = load_take(db, world.edit.user_id, world.edit.item_id)
        later = next(
            word
            for word in take.words
            if word["text"] == "We" and float(word.get("said_at_s", word["start_s"])) > 10
        )
        video_s = take.clock.to_video(float(later["start_s"]))
        recording_s = float(later.get("said_at_s", later["start_s"]))
    spec = {
        **EN,
        "message": "show a clip the second time I say We",
        "copilot": {
            **EN["copilot"],
            "ops": [{"op": "request_cutaway", "quote": "We", "said_at_s": video_s}],
        },
    }
    turn = await cc.chat(world, rig, spec)
    assert turn["cutaway_actions"], turn
    assert turn["cutaway_actions"][0]["said_at_s"] == pytest.approx(recording_s, abs=0.15)
    assert "SPOKEN WORDS" in "".join(rig.copilot.prompts)
    assert await cc.run_enqueued(rig) == [["offered"]]
    stored = next(rec for rec in cc.offers(world).values() if rec.get("quote") == "We")
    assert stored["said_at_s"] == pytest.approx(recording_s, abs=0.15)


async def test_h15_a_dismiss_during_the_writer_stays_dismissed(world, rig, monkeypatch):
    def dismiss_while_writing(**_k):  # noqa: ANN003
        with sync_session() as db:
            thread = db.get(CreationThread, world.edit.thread_id, with_for_update=True)
            thread.state = {**(thread.state or {}), "suggestion_suppressed": ["card-1"]}
            db.commit()
        return cc.WRITTEN

    monkeypatch.setattr(cutaway_chat, "write_prompt", dismiss_while_writing)
    await cc.chat(world, rig, EN)
    assert await cc.run_enqueued(rig) == [["offered"]]
    with sync_session() as db:
        state = db.get(CreationThread, world.edit.thread_id).state or {}
    assert state.get("suggestion_suppressed") == ["card-1"]
    assert cc.events(world)


async def test_h16_a_quote_over_300_characters_is_explained(world, rig):
    spec = {
        **EN,
        "copilot": {
            **EN["copilot"],
            "ops": [{"op": "request_cutaway", "quote": ("goal " * 80).strip()}],
        },
    }
    turn = await cc.chat(world, rig, spec)
    assert "too long" in (turn["reply"] or "").lower()
    assert "try again" not in (turn["reply"] or "").lower()
    assert not turn["cutaway_actions"]
    assert cc.events(world) == []


async def test_h17_a_question_back_still_starts_the_clip_request(world, rig):
    spec = {
        **EN,
        "copilot": {
            "intent": "clarify",
            "confidence": 0.9,
            "needs_clarification": True,
            "reply": "Which moment should the clip cover?",
            "ops": [{"op": "request_cutaway", "quote": QUOTE}],
        },
    }
    turn = await cc.chat(world, rig, spec)
    assert turn["status"] == "completed", turn
    assert turn["cutaway_actions"] and turn["enqueued"] == 1
    assert await cc.run_enqueued(rig) == [["offered"]]
    assert cc.events(world)


def test_h18_a_refused_clip_does_not_claim_changes_were_prepared():
    from app.kria.contracts import KriaTurnPlan

    refused = cutaway_chat.CutawayTurn(
        (),
        ("Those words sit too close to another clip.",),
    )
    carried = refused.carry(
        KriaTurnPlan(
            mode="respond",
            turn_value="progress",
            response="I've prepared the changes.",
        )
    )
    assert "prepar" not in (carried.response or "").lower()
    assert "too close" in (carried.response or "").lower()
    assert carried.turn_value == "recovery"


async def test_h19_an_older_redelivery_after_a_newer_offer_does_not_rewrite(
    world, rig, monkeypatch
):
    calls: list[dict] = []

    def counting(**kwargs):  # noqa: ANN003
        calls.append(kwargs)
        return cc.WRITTEN

    monkeypatch.setattr(cutaway_chat, "write_prompt", counting)
    first = await cc.chat(world, rig, EN)
    assert await cc.run_enqueued(rig) == [["offered"]]
    await cc.chat(world, rig, EN)
    assert await cc.run_enqueued(rig) == [["offered"]]
    rig.enqueued.append({"turn_id": first["turn_id"]})
    assert await cc.run_enqueued(rig) == [["exists"]]
    assert len(calls) == 2
    assert len(cc.events(world)) == 2


async def test_h2_a_german_ask_names_the_apps_button(world, rig, monkeypatch):
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    spec = {**EN, "language": "de", "message": "zeig einen Clip wenn ich sage I scored 12 goals"}
    turn = await cc.chat(world, rig, spec)
    assert "Clip erstellen" in (turn["reply"] or "")
    assert "Make clip" not in (turn["reply"] or "")


async def test_a_turkish_chat_about_an_english_video_gets_an_english_clip(world, rig, monkeypatch):
    seen: dict = {}

    def capture(**kwargs):  # noqa: ANN003
        seen.update(kwargs)
        return cc.WRITTEN

    monkeypatch.setattr(cutaway_chat, "write_prompt", capture)
    await cc.chat(world, rig, {**EN, "language": "tr"})
    await cc.run_enqueued(rig)
    assert seen.get("language") == "en"
    assert seen.get("creator_id") == str(world.edit.user_id)


def test_cutaway_offer_does_not_close_an_open_question():
    from app.services.suggestion_chips import _open_question

    assert _open_question([("cutaway_offer", {"v": 1}), ("assistant_question", {})])


def _jsonb_key_order(mapping: dict) -> dict:
    """Postgres jsonb sorts object keys by length, then bytewise."""
    return {key: mapping[key] for key in sorted(mapping, key=lambda key: (len(key), key))}


def test_stored_offers_are_trimmed():
    offers = {}
    started = []
    for index in range(24):
        rec = {"offer_id": f"offer-{index:02d}", "cutaway_id": f"clip-{index:02d}"}
        offers[rec["offer_id"]] = rec
        offers[rec["cutaway_id"]] = rec
        started.append(rec["offer_id"])
    newest = {"offer_id": "a", "cutaway_id": "clip-new"}
    offers[newest["offer_id"]] = newest
    offers[newest["cutaway_id"]] = newest
    started.append(newest["offer_id"])
    trimmed = cutaway_chat._trim_offers(_jsonb_key_order(offers), started)
    unique = {rec["offer_id"] for rec in trimmed.values()}
    assert len(unique) == cutaway_chat.MAX_STORED_OFFERS
    assert "offer-00" not in unique
    assert "offer-04" not in unique
    assert "a" in unique
    assert unique == {*(f"offer-{index:02d}" for index in range(5, 24)), "a"}


def test_jsonb_key_order_keeps_the_newest_offer_for_the_same_passage():
    older = {"offer_id": "zzzz", "cutaway_id": "clip-a", "prompt": "first"}
    newer = {"offer_id": "a", "cutaway_id": "clip-a", "prompt": "second"}
    offers = {
        older["offer_id"]: older,
        older["cutaway_id"]: older,
        newer["offer_id"]: newer,
        newer["cutaway_id"]: newer,
    }
    started = [older["offer_id"], newer["offer_id"]]
    reordered = _jsonb_key_order(offers)
    trimmed = cutaway_chat._trim_offers(reordered, started)
    assert trimmed["clip-a"]["prompt"] == "second"
    state = {
        cutaway_chat.STATE_KEY: reordered,
        cutaway_chat.STARTED_KEY: started,
    }
    assert cutaways.newest_offer_for(state, "clip-a")["prompt"] == "second"


def test_legacy_offer_without_an_id_list_entry_stays_older_than_a_listed_offer():
    legacy = {"cutaway_id": "clip-a", "prompt": "legacy"}
    newer = {"offer_id": "offer-new", "cutaway_id": "clip-a", "prompt": "second"}
    state = {
        cutaway_chat.STATE_KEY: {"clip-a": legacy, "offer-new": newer},
        cutaway_chat.STARTED_KEY: ["offer-new"],
    }
    ordered = cutaways.ordered_offer_records(state)
    assert [rec["prompt"] for rec in ordered] == ["legacy", "second"]
    assert cutaways.newest_offer_for(state, "clip-a")["prompt"] == "second"


def test_prepared_claim_keeps_the_other_sentence():
    english = cutaway_chat._without_prepared_claim(
        "I've prepared the changes. I can add a scene about the formation."
    )
    assert english == "I can add a scene about the formation."
    german = cutaway_chat._without_prepared_claim(
        "Ich habe die Änderungen vorbereitet. Ich kann eine Szene zur Formation hinzufügen."
    )
    assert "vorbereitet" not in german.lower()
    assert "Szene" in german


def test_h22_a_cut_video_second_near_another_recording_second_keeps_the_later_word():
    from types import SimpleNamespace

    take = SimpleNamespace(
        words=(
            {"text": "We", "start_s": 5.0, "end_s": 5.2, "said_at_s": 5.0},
            {"text": "We", "start_s": 5.2, "end_s": 5.4, "said_at_s": 12.0},
        ),
        clock=SimpleNamespace(to_video=lambda start: start),
    )
    assert cutaways.align_said_at(take, "We", 5.2) == 12.0
    assert cutaways.align_said_at(take, "We", 12.0) == 12.0
    assert cutaways.align_said_at(take, "We", 5.0) == 5.0


async def test_h8_approve_records_the_template_version_for_a_rejected_prompt(
    world, rig, monkeypatch
):
    monkeypatch.setattr(
        cutaway_chat,
        "write_prompt",
        lambda **_k: "Nike logo of Messi, anonymous boots on wet grass at dusk, one shot.",
    )
    await cc.chat(world, rig, EN)
    await cc.run_enqueued(rig)
    stored = next(iter(cc.offers(world).values()))
    assert stored["prompt_version"] == "cutaway-template.v1"
    token = bind_sending_build(99)
    set_client_features("sceneSets,generatedCutaways")
    try:
        with sync_session() as db:
            offer = cutaways.quote_cutaway(db, world.edit.user_id, world.edit.item_id, quote=QUOTE)
            card = cutaways.approve_take(
                db,
                world.edit.user_id,
                world.edit.item_id,
                digest=offer.digest,
                quote=QUOTE,
            )
    finally:
        clear_request_context()
        del token
    world.work()
    facts = world.operations()[0].request_metadata["cutaway"]
    assert facts["prompt_version"] == cutaways.PROMPT_VERSION
    assert card["cutaway_id"]
    assert "nike" not in offer.payload["prompt"].lower()
    assert "messi" not in offer.payload["prompt"].lower()
    assert "arda" not in cutaways.template_prompt("When I met Arda Güler").lower()
    assert "lebron" not in cutaways.template_prompt("I watched LeBron James dunk").lower()


async def test_h20_asking_again_keeps_the_newest_prompt_after_jsonb_reload(world, rig, monkeypatch):
    prompts = iter(
        [
            "First anonymous boots on wet grass at dusk, one continuous vertical shot, no faces.",
            "Second anonymous boots on wet grass at dusk, one continuous vertical shot, no faces.",
        ]
    )
    monkeypatch.setattr(cutaway_chat, "write_prompt", lambda **_k: next(prompts))
    await cc.chat(world, rig, EN)
    assert await cc.run_enqueued(rig) == [["offered"]]
    await cc.chat(world, rig, EN)
    assert await cc.run_enqueued(rig) == [["offered"]]
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        state = dict(thread.state or {})
        offers = dict(state.get(cutaway_chat.STATE_KEY) or {})
        started = list(state.get(cutaway_chat.STARTED_KEY) or [])
        newest_id = started[-1]
        cutaway_id = offers[newest_id]["cutaway_id"]
        assert offers[cutaway_id]["prompt"].startswith("Second")
        assert cutaways.newest_offer_for(state, cutaway_id)["prompt"].startswith("Second")
        stored = cutaways.stored_prompt(db, world.edit.user_id, world.edit.item_id, cutaway_id)
        assert stored is not None and stored.text.startswith("Second")
    token = bind_sending_build(99)
    set_client_features("sceneSets,generatedCutaways")
    try:
        with sync_session() as db:
            offer = cutaways.quote_cutaway(db, world.edit.user_id, world.edit.item_id, quote=QUOTE)
    finally:
        clear_request_context()
        del token
    assert offer.payload["prompt"].startswith("Second")


def test_h21_jsonb_reload_keeps_the_twenty_newest_offers(world):
    offers = {}
    started = []
    for index in range(24):
        rec = {
            "offer_id": f"offer-{index:02d}",
            "cutaway_id": f"clip-{index:02d}",
            "item_id": str(world.edit.item_id),
            "prompt": f"prompt-{index:02d}",
        }
        offers[rec["offer_id"]] = rec
        offers[rec["cutaway_id"]] = rec
        started.append(rec["offer_id"])
    newest = {
        "offer_id": "a",
        "cutaway_id": "clip-new",
        "item_id": str(world.edit.item_id),
        "prompt": "prompt-new",
    }
    offers[newest["offer_id"]] = newest
    offers[newest["cutaway_id"]] = newest
    started.append(newest["offer_id"])
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        thread.state = {
            **(thread.state or {}),
            cutaway_chat.STATE_KEY: offers,
            cutaway_chat.STARTED_KEY: started,
        }
        db.commit()
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        state = dict(thread.state or {})
        reloaded = dict(state.get(cutaway_chat.STATE_KEY) or {})
        ids = list(state.get(cutaway_chat.STARTED_KEY) or [])
        trimmed = cutaway_chat._trim_offers(reloaded, ids)
        thread.state = {**state, cutaway_chat.STATE_KEY: trimmed}
        db.commit()
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        kept = {
            rec["offer_id"]
            for rec in (thread.state or {}).get(cutaway_chat.STATE_KEY, {}).values()
            if isinstance(rec, dict)
        }
    assert kept == {*(f"offer-{index:02d}" for index in range(5, 24)), "a"}
    assert "offer-00" not in kept
    assert "offer-04" not in kept
    assert "a" in kept


JOKE_SETUP = "beyninin içinde ot olması"
JOKE_TAKE = [
    (0.0, 2.4, "Merhaba arkadaşlar, bugün konumuz futbol."),
    (2.6, 6.0, "Bu ay üst üste 3 maç kazandık."),
    (6.2, 9.6, "Hocam dedi ki sorun beyninin içinde ot olması."),
    (12.0, 15.2, "Ama yine de bu sezon 12 gol attım."),
    (15.4, 16.8, "Pazartesi antrenman var."),
    (17.0, 19.0, "Haftaya görüşürüz."),
]
GRASS = (
    "A clear glass jar shaped like a head sits on a wooden table; green grass bursts out of its "
    "open top and sways. Static close shot, soft light, vertical framing, no people, no text."
)
JOKE_ASK = {
    "message": "beyninin içinde ot olması dediğim yerden sonra bir şaka klibi koy",
    "language": "tr",
    "copilot": {
        "intent": "edit",
        "confidence": 0.9,
        "reply": "Tamam.",
        "ops": [
            {
                "op": "request_cutaway",
                "quote": JOKE_SETUP,
                "mode": "punchline",
                "idea": "beyninden çimen çıksın",
            }
        ],
    },
}


@pytest.fixture
def joke_world(monkeypatch):  # noqa: ANN001, ANN201
    built = cutaway_chain.start(monkeypatch, sentences=JOKE_TAKE)
    yield built
    cutaway_chain.finish(built)


@pytest.fixture
def joke_rig(joke_world, monkeypatch):  # noqa: ANN001, ANN201
    from app.agents.cutaway_prompt import Joke

    rig = cc.install(joke_world, monkeypatch)
    rig.jokes = []

    def write_joke(**kwargs):  # noqa: ANN003, ANN202
        rig.jokes.append(kwargs)
        pitch = f"Kafa şeklinde bir kavanozdan çimen fışkırıyor ({len(rig.jokes)})."
        return Joke(GRASS + f" Take {len(rig.jokes)}.", pitch)

    monkeypatch.setattr(cutaway_chat, "write_joke", write_joke)
    return rig


def _status_lines(world) -> list[str]:  # noqa: ANN001
    from sqlalchemy import select

    from app.models import CreationThreadEvent

    with sync_session() as db:
        return list(
            db.scalars(
                select(CreationThreadEvent.content)
                .where(
                    CreationThreadEvent.thread_id == world.edit.thread_id,
                    CreationThreadEvent.event_type == "status_update",
                )
                .order_by(CreationThreadEvent.sequence)
            )
        )


def _card(sent: dict) -> dict:
    """What the phone's card sends: the offer's words, its second and its own cutaway id."""
    return {k: sent[k] for k in ("quote", "said_at_s", "cutaway_id")}


def _phone_quote(world, event) -> dict:  # noqa: ANN001
    return world.ok("/quote", _card(event.payload))


async def test_j1_a_joke_is_offered_after_the_setup_with_its_pitch(joke_world, joke_rig):
    turn = await cc.chat(joke_world, joke_rig, JOKE_ASK)
    assert turn["status"] == "completed", turn
    assert turn["cutaway_actions"][0]["mode"] == "punchline"
    assert "şaka" in (turn["reply"] or "")
    assert await cc.run_enqueued(joke_rig) == [["offered"]]
    assert joke_rig.jokes[0]["idea"] == "beyninden çimen çıksın"
    (event,) = cc.events(joke_world)
    (line,) = _status_lines(joke_world)
    assert "çimen fışkırıyor (1)" in line and "Klip oluştur" in line
    with sync_session() as db:
        from app.models import CreationThreadEvent

        pitch_at = min(
            row.sequence
            for row in db.query(CreationThreadEvent).filter_by(
                thread_id=joke_world.edit.thread_id, event_type="status_update", content=line
            )
        )
    assert pitch_at < event.sequence
    stored = cutaways.newest_offer_for(
        {"cutaway_offers": cc.offers(joke_world), "cutaway_offer_ids": []},
        event.payload["cutaway_id"],
    )
    assert (stored["mode"], stored["prompt_version"]) == ("punchline", "cutaway-writer.v2")
    assert stored["start_s"] == pytest.approx(8.6)
    assert joke_world.fake.submits == []


async def test_j2_the_phone_card_gets_the_jokes_window_and_prompt(joke_world, joke_rig):
    await cc.chat(joke_world, joke_rig, JOKE_ASK)
    await cc.run_enqueued(joke_rig)
    (event,) = cc.events(joke_world)
    offer = _phone_quote(joke_world, event)
    assert offer["cutaway_id"] == event.payload["cutaway_id"]
    assert (offer["start_s"], offer["length_s"]) == pytest.approx((8.6, 2.0))
    joke_world.ok("", {**_card(offer), "digest": offer["digest"]})
    (request,) = joke_world.fake.submits
    assert request["payload"]["prompt"].startswith(GRASS)


async def test_j3_a_rejected_idea_buys_nothing_and_the_next_one_is_quoted(joke_world, joke_rig):
    await cc.chat(joke_world, joke_rig, JOKE_ASK)
    await cc.run_enqueued(joke_rig)
    first = _phone_quote(joke_world, cc.events(joke_world)[0])
    again = {
        **JOKE_ASK,
        "message": "hayır, bu çok tuhaf; kafadan çiçek açsın",
        "copilot": {
            **JOKE_ASK["copilot"],
            "ops": [{**JOKE_ASK["copilot"]["ops"][0], "idea": "kafadan çiçek açsın"}],
        },
    }
    await cc.chat(joke_world, joke_rig, again)
    assert await cc.run_enqueued(joke_rig) == [["offered"]]
    assert len(_status_lines(joke_world)) == 2 and "(2)" in _status_lines(joke_world)[1]
    second = _phone_quote(joke_world, cc.events(joke_world)[1])
    assert second["cutaway_id"] == first["cutaway_id"] and second["digest"] != first["digest"]
    assert joke_world.refused("", {**_card(first), "digest": first["digest"]}) == "quote_changed"
    assert joke_world.fake.submits == [] and joke_world.operations() == []


async def test_j4_no_clean_joke_offers_no_card(joke_world, joke_rig, monkeypatch):
    monkeypatch.setattr(cutaway_chat, "write_joke", lambda **_k: None)
    await cc.chat(joke_world, joke_rig, JOKE_ASK)
    assert await cc.run_enqueued(joke_rig) == [["no_joke"]]
    assert cc.events(joke_world) == []
    (line,) = _status_lines(joke_world)
    assert "şaka" in line
    assert joke_world.fake.submits == []


async def test_j5_a_short_pause_after_the_setup_is_refused(monkeypatch):
    short = [*JOKE_TAKE[:3], (10.4, 13.6, JOKE_TAKE[3][2]), *JOKE_TAKE[4:]]
    world = cutaway_chain.start(monkeypatch, sentences=short)
    try:
        rig = cc.install(world, monkeypatch)
        turn = await cc.chat(world, rig, JOKE_ASK)
        assert not turn["cutaway_actions"]
        assert "duraklama" in (turn["reply"] or "")
        assert cc.events(world) == [] and world.fake.submits == []
    finally:
        cutaway_chain.finish(world)


def _writer_answers(monkeypatch, prompt: str, pitch: str) -> None:  # noqa: ANN001
    from app.agents.cutaway_prompt import CutawayPromptAgent, CutawayPromptOutput

    monkeypatch.setattr(
        CutawayPromptAgent,
        "run",
        lambda self, input, ctx=None: CutawayPromptOutput(prompt=prompt, pitch=pitch),  # noqa: A002, ARG005
    )


async def test_j6_an_english_speaker_reviews_the_prompt_fal_gets(joke_world, monkeypatch):
    rig = cc.install(joke_world, monkeypatch)
    _writer_answers(monkeypatch, GRASS, "A head jar sprouts grass.")
    ask = {**JOKE_ASK, "message": "put a joke clip after that line", "language": "en"}
    await cc.chat(joke_world, rig, ask)
    assert await cc.run_enqueued(rig) == [["offered"]]
    (line,) = _status_lines(joke_world)
    assert GRASS in line and "A head jar" not in line
    (event,) = cc.events(joke_world)
    offer = _phone_quote(joke_world, event)
    joke_world.ok("", {**_card(offer), "digest": offer["digest"]})
    (request,) = joke_world.fake.submits
    assert request["payload"]["prompt"] == GRASS


async def test_j6_a_turkish_pitch_that_shows_a_person_is_no_joke(joke_world, monkeypatch):
    rig = cc.install(joke_world, monkeypatch)
    _writer_answers(monkeypatch, GRASS, "Bir adamın kafasından çimen çıkıyor.")
    await cc.chat(joke_world, rig, JOKE_ASK)
    assert await cc.run_enqueued(rig) == [["no_joke"]]
    assert cc.events(joke_world) == []
    (line,) = _status_lines(joke_world)
    assert GRASS not in line and "adam" not in line
    assert joke_world.fake.submits == []


async def test_j7_the_turn_promises_no_clip_before_the_writer_answers(
    joke_world, joke_rig, monkeypatch
):
    monkeypatch.setattr(cutaway_chat, "write_joke", lambda **_k: None)
    turn = await cc.chat(joke_world, joke_rig, JOKE_ASK)
    await cc.run_enqueued(joke_rig)
    reply = turn["reply"] or ""
    assert "şaka" in reply and "yapabilirim" not in reply
    (line,) = _status_lines(joke_world)
    assert "bulamadım" in line


async def test_h23_the_writer_gets_the_videos_language_and_the_reply_the_chats(
    world, rig, monkeypatch
):
    cutaway_chain.make_it_a_voiceover(world, monkeypatch, sentences=cutaway_chain.TURKISH)
    _ready_voiceover_chat(world)
    asked: list[str] = []
    monkeypatch.setattr(
        cutaway_chat, "write_prompt", lambda **kw: asked.append(kw["language"]) or cc.WRITTEN
    )
    turn = await cc.chat(world, rig, {**TR, "language": "en", "message": EN["message"]})
    assert "Make clip" in (turn["reply"] or "")
    assert await cc.run_enqueued(rig) == [["offered"]]
    assert asked == ["tr"]
