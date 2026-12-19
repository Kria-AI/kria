"""Add or change a scene from chat (KRI-1730; the chat path of KRI-1713), on real Postgres.

A real chat turn (``submit_turn`` -> ``run_kria_turn``) on the KRI-1723 chain's phone Talking edit:
the real planner, the real copilot parser and the real draft, with the copilot's answer
hand-written (labelled in ``scene_chat_chain.COPILOT``, never recorded) and the scene proposer and
designer replayed from the KRI-1723 fixture. The post-commit task runs inline; the phone's resume
poll (``{}``) is the real change route. Nothing calls a model or the network.

Failure list (written before the code; each row names the test that runs it):

  S1  "add a scene about the formation" (EN), the proposer marking the 4-3-3 idea ``asked`` (the
      scene she named; Emir, 2026-12-03: made at once, as before the first video, KRI-1716):
      the turn's reply holds whatever the proposer finds, and after its commit the 4-3-3 is a
      set already answered with its row ``making`` (no pick, no tap) and the other idea is ONE
      ask that may take only what is left of four; both carry origin ``chat`` and her words;
      the proposer reads her words; nothing is designed before the phone's make.
  S2  the same in Turkish ("antrenman günlerini gösteren bir sahne"): the reply is Turkish, the
      request is her Turkish words verbatim, and the scene she named is the answered one.
  S3  scenes off (switch off, account not listed, no backend, floor 999, the sending build lacks
      ``sceneSets`` or is below the floor): no ``scene`` family and no ``scenes`` section, so the
      copilot prompt is byte-identical to today's; a scene op the model sends anyway is dropped by
      the parser (family closed) and nothing is written.
  S4  A bare repeat or an unchanged prompt asks what to change and queues no design.
  S5  "make the scene show the 4-4-2 instead": ``prompt`` with her words; her prompt is hers.
  S6  "make the scene's title say X": ``words`` on the listed key. Words that do not fit are
      refused in the reply, in the chat's language, and nothing is recorded.
  S7  an ask about a scene that does not exist (no made scene, a card id not listed): the parser
      never invents one, nothing is recorded.
  S8  a change while another change of that scene is being made: the reply says it is still
      changing, nothing is recorded and the change in flight is untouched.
  S9  a change to a card the editor removed: the scene is not offered (its card is not in the
      draft); removed after the turn, the change fails ``scene_gone`` before anything is designed.
  S10 a chat turn holding the swap: the new scene is ready while a turn is in flight, so the
      change stays ``making``; once the turn is done the next poll swaps it (C9).
  S11 a scene that plays as its own part (``segment``) cannot be changed in place: the reply says
      so and nothing is recorded (``placement_refused`` stays the backend's own refusal).
  S12 the same turn's actions delivered twice (a redelivered task): one proposer call, the same
      sets, one change, and the scene she named designed once.
  S13 the scene changed since the turn read it (a phone change landed in between): the operation
      fence refuses the record, nothing is recorded.
  S14 a turn that ends as another reply (requeued, refused, or a draft that failed) runs no
      action: actions run only after the commit that carries them.
  S15 the phone's make loop (``SceneSetCoordinator.reconcile`` repeats the make route for every
      ``making`` row, in a set it never picked too) designs the named scene once at its first
      poll, and the poll after the render places it over the words that say it: made and placed
      with no pick and no tap. An offered idea is never designed.
  S16 an ask whose ideas carry no ``asked`` mark is as before: one ask, nothing made.
  S17 a named make goes through the make route's own checks: past the daily limit it fails as
      any make does (``failed``, ``scene_limit_reached``, retryable, shown in its set) before any
      design; with the full-screen card gate closed the route refuses it (404, which the phone
      shows as failed) and nothing is designed.
  S18 a proposer that fails: chat still writes one ask with no ideas, so she can describe her
      own (the phone's open route now does the same, ``tests/routes/test_scene_thread_events.py``
      F15); nothing is made.
  S19 a database error after the proposer answered and before anything is recorded: the task
      retries and the sets are recorded once (the proposer is asked again, at most once per
      retry).
  S20 a database error recording a change: retried, one change, the scene designed once.
  S21 the enqueue is lost (the broker refuses the publish, the message expired in a backed-up
      queue, or the worker died after the commit): the turn still completes with its reply, the
      sweep republishes it once the first delivery's time limit has passed, the sets appear once,
      the sweep then finds them and publishes nothing, and a late delivery of the first message
      starts nothing twice.
  S22 the sweep leaves alone a turn still inside the first delivery's time, a turn past its
      window (the edit may have moved on) and a turn that does not carry scene asks.
  S23 a turn that committed its asks cannot be cancelled (``cancel_turn`` takes back only a turn
      that has not committed work), so a cancel racing the delivery or a retry starts nothing
      less and nothing more: the asks still start once.
  S24 she asks again when the scene did not show: the sweep leaves the older turn alone, so the
      scene she named is made once.
  S25 one turn carrying a scene ask and a change, the change failing on the database after the
      ask was recorded: the retry finds the ask (``exists``), starts the change, asks the
      proposer once for the turn.
  S26 an ask that records nothing (a change refused as S13) is republished by the sweep and is a
      no-op again: no proposer call, no change.
  S27 the sibling tasks (the server and planned opens) retry the same errors and find what the
      first run wrote (``tests/kria/test_scene_planned_postgres.py`` P22,
      ``tests/kria/test_scene_set_render_ready_postgres.py`` O5); the retry budget of every scene
      task ends inside the message's life and the broker's visibility timeout
      (``tests/tasks/test_scene_task_retry.py``).
"""

from __future__ import annotations

import copy
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.database import sync_session
from app.kria import scene_backend, scene_change, scene_set
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentTurn,
    CreatorEditDraft,
    Job,
)
from app.services.client_protocol import clear_request_context
from app.tasks import scene_sets as scene_set_tasks
from tests.kria import scene_change_chain as cc
from tests.kria import scene_chat_chain as sc
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import require_test_database

require_test_database()

TURNS = sc.FIXTURE["turns"]


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


@pytest.fixture
def rig(world, monkeypatch):  # noqa: ANN001, ANN201
    return sc.install(world, monkeypatch)


def _scenes(payload: dict) -> list[tuple[str, str]]:
    return [(row["title"], row["state"]) for row in payload["scenes"]]


async def test_s1_the_scene_she_names_is_made_at_once_and_the_rest_wait_for_her_pick(world, rig):
    await sc.placed(world)
    operations = len(chain.operations(world))
    turn = await sc.chat(world, rig, TURNS["open_en"])
    assert turn["status"] == "completed", turn
    assert turn["reply"].startswith("Working on scenes for that."), turn
    assert "MADE SCENES" in sc.copilot_saw(rig) and "SCENES FROM CHAT" in sc.copilot_saw(rig)
    assert turn["scene_actions"] and turn["enqueued"] == 1, turn
    assert sc.offers(world) == ([], []), "nothing opens before the turn's commit is followed"
    proposer_calls = len(world.replay.proposer_prompts)
    assert await sc.run_enqueued(rig) == [["opened"]]
    (named,), (ask,) = sc.offers(world)
    assert (named["phase"], _scenes(named)) == ("making", [("Our 4-3-3", "making")])
    assert (ask["phase"], _scenes(ask)) == ("ideas", [("Training days", "idea")])
    assert ask["max_scenes"] == 3, "the named scene takes one of the four"
    for payload in (named, ask):
        assert (payload["origin"], payload["request"]) == ("chat", "a scene about the formation")
    assert len(world.replay.proposer_prompts) == proposer_calls + 1
    assert "a scene about the formation" in world.replay.proposer_prompts[-1]
    assert len(chain.operations(world)) == operations, "nothing designed before the phone's make"


async def test_s2_a_turkish_ask_answers_in_turkish_and_makes_the_scene_she_named(world, rig):
    await sc.placed(world)
    turn = await sc.chat(world, rig, TURNS["open_tr"])
    assert turn["reply"].startswith("Bunun için sahneler hazırlıyorum."), turn
    assert await sc.run_enqueued(rig) == [["opened"]]
    (named,), (ask,) = sc.offers(world)
    assert _scenes(named) == [("Training days", "making")]
    assert _scenes(ask) == [("Our 4-3-3", "idea")]
    assert named["request"] == ask["request"] == "antrenman günlerini gösteren bir sahne"
    assert "antrenman günlerini gösteren bir sahne" in world.replay.proposer_prompts[-1]


@pytest.mark.parametrize("closed", ["switch", "account", "feature", "protocol", "floor"])
async def test_s3_scenes_off_leave_the_copilot_as_it_was(world, rig, monkeypatch, closed):
    from app.config import settings
    from app.services import client_protocol

    await sc.placed(world)
    protocol = chain.PROTOCOL
    if closed == "switch":
        monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    elif closed == "account":
        monkeypatch.setattr(settings, "generated_scenes_user_ids", [])
    elif closed == "feature":
        client_protocol.set_client_features("")
    elif closed == "protocol":
        protocol = chain.PROTOCOL - 1
    else:
        monkeypatch.setattr(settings, "scene_set_min_client_protocol", 999)
    turn = await sc.chat(world, rig, TURNS["open_en"], protocol=protocol)
    prompt = sc.copilot_saw(rig)
    assert "MADE SCENES" not in prompt and "SCENES FROM CHAT" not in prompt
    assert '"scene"' not in prompt.partition("allowed_op_families")[2][:300]
    assert not turn["scene_actions"] and turn["enqueued"] == 0, turn
    assert sc.chat_sets(world) == []


async def test_s4_remaking_a_scene_requires_a_changed_prompt(world, rig):
    _, scene = await sc.placed(world)
    same = copy.deepcopy(TURNS["prompt"])
    same["copilot"]["ops"][0]["prompt"] = "  " + scene.prompt + "  "
    before = len(world.replay.designer_payloads)
    for request in (TURNS["again"], same):
        turn = await sc.chat(world, rig, request, card=scene.placement_id)
        assert "what you'd like changed" in turn["reply"], turn
        assert not turn["scene_actions"] and not turn["enqueued"]
    assert sc.changes(world, scene.placement_id) == []
    assert len(world.replay.designer_payloads) == before


async def test_chat_can_regenerate_only_a_reused_scene(world, rig):
    from app.models import CreationThreadEvent, GeneratedMediaOperation
    from app.services.client_protocol import set_client_features

    _, original = await sc.placed(world)
    set_client_features(["sceneSets", "visualLibraryEditing", "visualSourceCrop"])
    with sync_session() as db:
        asset_id = str(db.get(GeneratedMediaOperation, uuid.UUID(original.operation_id)).asset_id)
    request = await sc.chat(
        world,
        rig,
        {
            "message": "Find my formation animation in Visuals.",
            "copilot": {
                "intent": "edit",
                "confidence": 0.95,
                "reply": "Review your animation.",
                "claimed_ops": [],
                "ops": [{"op": "review_library_visuals", "asset_ids": [asset_id]}],
            },
        },
    )
    with sync_session() as db:
        turn = db.get(CreatorAgentTurn, uuid.UUID(request["turn_id"]))
        event = db.get(CreationThreadEvent, turn.observed_event_id)
        assert event.payload["visual_request"]["asset_ids"] == [asset_id]
    assert asset_id in sc.copilot_saw(rig)

    copy_id = str(uuid.uuid4())
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.item_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        snapshot = copy.deepcopy(draft.snapshot_json)
        cards = snapshot["editor_payload"]["media_overlays"]
        card = next(c for c in cards if c["id"] == original.placement_id)
        # The creator put the same source in a free window, using the editor.
        cards.append({**card, "id": copy_id, "start_s": 6.1, "end_s": 9.1})
        draft.snapshot_json = snapshot
        db.commit()
    world.replay.designs["the 4-4-2 formation instead"] = cc.answer(TURNS["prompt"]["answer"])
    turn = await sc.chat(world, rig, TURNS["prompt"], card=copy_id)
    assert turn["scene_actions"] and copy_id in sc.copilot_saw(rig)
    result = await sc.make_change(world, rig, copy_id)
    assert result["state"] == "ready", result
    current = {c["id"]: c for c in chain.scene_cards(world)}
    assert current[copy_id]["src_gcs_path"] != current[original.placement_id]["src_gcs_path"]
    assert sc.row_of(world, original.placement_id)["operation_id"] == original.operation_id
    assert sc.changes(world, original.placement_id) == []


async def test_s5_a_new_idea_is_her_prompt(world, rig):
    first, _second = await sc.placed(world)
    card = first.placement_id
    spec = TURNS["prompt"]
    world.replay.designs["the 4-4-2 formation instead"] = cc.answer(spec["answer"])
    turn = await sc.chat(world, rig, spec, card=card)
    assert turn["reply"].startswith(f"Making “{first.title}” again with your idea."), turn
    change = await sc.make_change(world, rig, card)
    assert change["state"] == "ready" and change["prompt_by_creator"] is True
    assert change["prompt"] == "the 4-4-2 formation instead"
    done = sc.row_of(world, card)
    assert sc.shown(world, done["operation_id"]) == sc.FIXTURE["expect"]["prompt_shows"]


async def test_s6_words_that_do_not_fit_are_refused_in_her_language(world, rig):
    first, _second = await sc.placed(world)
    card = first.placement_id
    turn = await sc.chat(world, rig, TURNS["words_too_long_tr"], card=card)
    assert "yerine sığmıyor" in turn["reply"], turn
    assert not turn["scene_actions"] and turn["enqueued"] == 0
    assert sc.changes(world, card) == []


async def test_s6_words_that_fit_are_drawn_with_no_model(world, rig):
    first, _second = await sc.placed(world)
    card = first.placement_id
    designs = len(world.replay.designer_payloads)
    turn = await sc.chat(world, rig, TURNS["words"], card=card)
    assert turn["reply"].startswith(f"Changing the words on “{first.title}”."), turn
    change = await sc.make_change(world, rig, card)
    assert change["state"] == "ready"
    assert len(world.replay.designer_payloads) == designs, "no designer call"
    done = sc.row_of(world, card)
    assert sc.shown(world, done["operation_id"]) == sc.FIXTURE["expect"]["words_shows"]


async def test_s7_a_scene_that_does_not_exist_is_never_invented(world, rig):
    first, _second = await sc.placed(world)
    turn = await sc.chat(world, rig, TURNS["unknown_card"])
    assert not turn["scene_actions"] and turn["enqueued"] == 0, turn
    assert sc.changes(world, first.placement_id) == []


async def test_s7_with_no_made_scene_there_is_nothing_to_change(world, rig):
    turn = await sc.chat(world, rig, TURNS["again"], card="any-card")
    assert "MADE SCENES" in sc.copilot_saw(rig)
    assert not turn["scene_actions"] and turn["enqueued"] == 0, turn


async def test_s8_a_change_in_flight_is_left_alone(world, rig):
    _first, second = await sc.placed(world)
    card = second.placement_id
    world.replay.designs[second.prompt] = cc.answer(TURNS["again"]["answer"])
    in_flight = uuid.uuid4()
    await cc.change(world, card, in_flight, kind="again", operation_id=second.operation_id)
    turn = await sc.chat(world, rig, TURNS["again"], card=card)
    assert turn["reply"] == f"“{second.title}” is still being changed. Ask again once it's done."
    assert "changing" in sc.copilot_saw(rig)
    assert not turn["scene_actions"] and turn["enqueued"] == 0
    (change,) = sc.changes(world, card)
    assert change["id"] == str(in_flight) and change["state"] == "making"


async def test_s9_a_card_the_editor_took_out_is_not_offered(world, rig):
    first, second = await sc.placed(world)
    _edit_card(world, second.placement_id, removed=True)
    turn = await sc.chat(world, rig, TURNS["again"], card=second.placement_id)
    assert f"card_id={second.placement_id!r}" not in sc.copilot_saw(rig)
    assert f"card_id={first.placement_id!r}" in sc.copilot_saw(rig)
    assert not turn["scene_actions"] and turn["enqueued"] == 0


async def test_s9_a_card_taken_out_after_the_turn_fails_before_any_design(world, rig):
    _first, second = await sc.placed(world)
    card = second.placement_id
    await sc.chat(world, rig, TURNS["prompt"], card=card)
    await sc.run_enqueued(rig)
    (change,) = sc.changes(world, card)
    _edit_card(world, card, removed=True)
    designs = len(world.replay.designer_payloads)
    await sc.resume(world, card, change["id"])
    (change,) = sc.changes(world, card)
    assert change["state"] == "failed" and change["error_code"] == "scene_gone"
    assert len(world.replay.designer_payloads) == designs


async def test_s10_a_turn_in_flight_holds_the_swap(world, rig):
    _first, second = await sc.placed(world)
    card = second.placement_id
    world.replay.designs["the 4-4-2 formation instead"] = cc.answer(TURNS["prompt"]["answer"])
    await sc.chat(world, rig, TURNS["prompt"], card=card)
    await sc.run_enqueued(rig)
    (change,) = sc.changes(world, card)
    await sc.resume(world, card, change["id"])
    chain.render_pending(world)
    waiting = await sc.submit(world, "one more thing", protocol=chain.PROTOCOL)
    await sc.resume(world, card, change["id"])
    assert sc.changes(world, card)[-1]["state"] == "making", "the turn in flight holds the swap"
    assert sc.row_of(world, card)["operation_id"] == second.operation_id
    _finish(waiting)
    await sc.resume(world, card, change["id"])
    assert sc.changes(world, card)[-1]["state"] == "ready"


async def test_s11_a_scene_that_plays_as_its_own_part_is_not_changed_in_place(world, rig):
    first, _second = await sc.placed(world)
    card = first.placement_id
    _edit_card(world, card, display_mode="segment")
    turn = await sc.chat(world, rig, TURNS["again"], card=card)
    assert "segment" in sc.copilot_saw(rig)
    assert turn["reply"].startswith(f"“{first.title}” plays as its own part of the video")
    assert not turn["scene_actions"] and turn["enqueued"] == 0
    assert sc.changes(world, card) == []


async def test_s12_a_redelivered_task_starts_nothing_twice(world, rig):
    _first, second = await sc.placed(world)
    card = second.placement_id
    await sc.chat(world, rig, TURNS["open_en"])
    await sc.chat(world, rig, TURNS["prompt"], card=card)
    jobs = list(rig.enqueued)
    await sc.run_enqueued(rig)
    proposer_calls = len(world.replay.proposer_prompts)
    first = sc.offers(world)
    rig.enqueued.extend(jobs)
    assert await sc.run_enqueued(rig) == [["exists"], ["started"]]
    assert len(world.replay.proposer_prompts) == proposer_calls
    assert sc.offers(world) == first and len(sc.chat_sets(world)) == 2
    assert len(sc.changes(world, card)) == 1
    await sc.phone_makes(world)
    await sc.phone_makes(world)
    assert world.replay.designed_prompts().count("The 4-3-3 drawn on a pitch") == 1


async def test_s13_a_scene_changed_since_the_turn_read_it_is_not_changed_again(world, rig):
    _first, second = await sc.placed(world)
    card = second.placement_id
    world.replay.designs[second.prompt] = cc.answer(TURNS["again"]["answer"])
    await sc.chat(world, rig, TURNS["prompt"], card=card)
    jobs, rig.enqueued[:] = list(rig.enqueued), []
    phone = uuid.uuid4()
    await cc.change(world, card, phone, kind="again", operation_id=second.operation_id)
    chain.render_pending(world)
    await sc.resume(world, card, str(phone))
    assert sc.changes(world, card)[-1]["state"] == "ready"
    rig.enqueued.extend(jobs)
    assert await sc.run_enqueued(rig) == [["refused_409"]]
    assert [c["id"] for c in sc.changes(world, card)] == [str(phone)]


async def test_s14_a_turn_thrown_back_to_plan_again_starts_nothing_until_it_commits(
    world, rig, monkeypatch
):
    from app.tasks import kria_runtime

    await sc.placed(world)
    real = kria_runtime.conversation_revision_matches_sync
    calls = []

    def first_run_loses_the_fence(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls.append(1)
        return False if len(calls) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(
        kria_runtime, "conversation_revision_matches_sync", first_run_loses_the_fence
    )
    rig.copilot.answers.append(sc.answer_for(TURNS["open_en"]))
    turn_id = await sc.submit(world, TURNS["open_en"]["message"], protocol=chain.PROTOCOL)
    assert (await sc.run_turn(turn_id))["status"] == "requeued"
    assert rig.enqueued == []
    rig.copilot.answers.append(sc.answer_for(TURNS["open_en"]))
    assert (await sc.run_turn(turn_id))["status"] == "completed"
    assert len(rig.enqueued) == 1
    assert await sc.run_enqueued(rig) == [["opened"]]


async def test_s15_the_phones_make_loop_makes_and_places_the_named_scene_with_no_tap(world, rig):
    await sc.placed(world)
    await sc.chat(world, rig, TURNS["open_en"])
    await sc.run_enqueued(rig)
    designed = len(world.replay.designed_prompts())
    await sc.phone_makes(world)
    (named,), (ask,) = sc.offers(world)
    title, window = sc.FIXTURE["expect"]["named"]["open_en"]
    (row,) = named["scenes"]
    assert (named["phase"], row["title"], row["state"]) == ("done", title, "ready")
    card = next(c for c in chain.scene_cards(world) if c["id"] == row["placement_id"])
    assert sc.card_window(card) == window, "over the words that say it"
    assert world.replay.designed_prompts()[designed:] == ["The 4-3-3 drawn on a pitch"]
    assert _scenes(ask) == [("Training days", "idea")] and ask["scenes"][0]["operation_id"] is None


async def test_s16_an_ask_that_names_no_scene_only_offers_ideas(world, rig):
    await sc.placed(world)
    operations = len(chain.operations(world))
    await sc.chat(world, rig, TURNS["open_ideas_only"])
    assert await sc.run_enqueued(rig) == [["opened"]]
    answered, (ask,) = sc.offers(world)
    assert answered == []
    assert ask["max_scenes"] == 4
    assert _scenes(ask) == [("Our 4-3-3", "idea"), ("Training days", "idea")]
    await sc.phone_makes(world)
    assert len(chain.operations(world)) == operations, "nothing made before her pick"


async def test_s17_a_named_make_past_the_daily_limit_fails_like_any_make(world, rig, monkeypatch):
    from app.config import settings

    await sc.placed(world)
    await sc.chat(world, rig, TURNS["open_en"])
    await sc.run_enqueued(rig)
    assert len(chain.operations(world)) == 2, "the two placed scenes were started today"
    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 2)
    designs = len(world.replay.designer_payloads)
    await sc.phone_makes(world)
    (named,), _asks = sc.offers(world)
    (row,) = named["scenes"]
    assert named["phase"] == "done"
    assert (row["state"], row["error_code"], row["retryable"]) == (
        "failed",
        "scene_limit_reached",
        True,
    )
    assert len(world.replay.designer_payloads) == designs


async def test_s17_with_the_card_gate_closed_the_named_make_is_refused(world, rig, monkeypatch):
    from fastapi import HTTPException

    from app.config import settings

    await sc.placed(world)
    await sc.chat(world, rig, TURNS["open_en"])
    await sc.run_enqueued(rig)
    (named,), _asks = sc.offers(world)
    monkeypatch.setattr(settings, "phone_subtitled_fullscreen_overlays_enabled", False)
    designs = len(world.replay.designer_payloads)
    with pytest.raises(HTTPException) as refused:
        await chain.make(world, uuid.UUID(named["set_id"]), named["scenes"][0]["id"])
    assert refused.value.status_code == 404
    assert len(world.replay.designer_payloads) == designs
    assert sc.offers(world)[0] == [named], "the scene stays as it was"


def _edit_card(world, card_id, **values):  # noqa: ANN001, ANN003, ANN202
    """The creator's own editor change to the card, as the draft head holds it."""
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft)
            .where(CreatorEditDraft.item_id == world.item_id, CreatorEditDraft.is_head.is_(True))
            .with_for_update()
        )
        snapshot = copy.deepcopy(draft.snapshot_json)
        cards = snapshot["editor_payload"]["media_overlays"]
        if values.get("removed"):
            cards[:] = [c for c in cards if c["id"] != card_id]
        else:
            next(c for c in cards if c["id"] == card_id).update(values)
        draft.snapshot_json = snapshot
        db.commit()


def _finish(turn_id: str) -> None:
    """The turn in flight ends (here: as if cancelled), so the thread is quiet again."""
    with sync_session() as db:
        turn = db.get(CreatorAgentTurn, uuid.UUID(turn_id), with_for_update=True)
        turn.status = "cancelled"
        db.commit()


async def test_the_replay_chain_is_verified(world, rig):
    report = await sc.run_done_when(world, rig)
    failed = [c for c in report["checks"] if not c["ok"]]
    assert not failed, failed


# ── Paths beside the list: a mixed turn, the backend's own refusals, the brief route ────────


class _Extractor(sc.ModelClient):
    """The brief extractor's hand-written answers; any other planner model call fails the test."""

    def __init__(self) -> None:
        self.answers: list[dict] = []

    def invoke(self, *, model: str, prompt: str, **_):  # noqa: ANN003, ANN202
        assert "request_scope" in prompt, "only the brief extractor may run on this turn"
        return sc.ModelInvocation(raw_text=sc.json.dumps(self.answers.pop(0)))


def _brief_on(monkeypatch, description: str) -> _Extractor:  # noqa: ANN001
    from app.config import settings
    from app.kria import planner

    monkeypatch.setattr(settings, "kria_creative_brief_enabled", True)
    monkeypatch.setattr(settings, "kria_brief_binding_enabled", True)
    extractor = _Extractor()
    extractor.answers.append(
        {
            "brief_updates": [
                {"operation": "add", "kind": "style", "scope": "global", "description": description}
            ],
            "delegates_all_choices": False,
            "request_scope": "edit",
        }
    )
    monkeypatch.setattr(planner, "default_client", lambda: extractor)
    return extractor


async def test_brief_on_an_ask_still_opens_its_set_and_keeps_her_requirement(
    world, rig, monkeypatch
):
    from app.kria.brief import load_latest_brief_sync

    await sc.placed(world)
    extractor = _brief_on(monkeypatch, "a scene about the formation")
    turn = await sc.chat(world, rig, TURNS["open_en"])
    assert extractor.answers == [], "the brief extractor read the message first"
    assert turn["status"] == "completed" and turn["enqueued"] == 1, turn
    assert turn["reply"].startswith("Working on scenes for that."), turn
    assert await sc.run_enqueued(rig) == [["opened"]]
    with sync_session() as db:
        brief = load_latest_brief_sync(db, world.thread_id)
    assert [r.description for r in brief.live()] == ["a scene about the formation"]


async def test_brief_on_try_again_still_waits_for_a_changed_prompt(world, rig, monkeypatch):
    _first, second = await sc.placed(world)
    _brief_on(monkeypatch, "try the scene again")
    turn = await sc.chat(world, rig, TURNS["again"], card=second.placement_id)
    assert "what you'd like changed" in turn["reply"], turn
    assert not turn["scene_actions"] and not turn["enqueued"]
    assert not sc.changes(world, second.placement_id)


async def test_a_draft_edit_and_a_scene_ask_in_one_message(world, rig):
    await sc.placed(world)
    drafts = chain.drafts(world)
    spec = {
        "message": "make the first caption say Hello team and add a scene about the formation",
        "copilot": {
            "intent": "edit",
            "confidence": 0.9,
            "reply": "Changed the first caption.",
            "claimed_ops": ["edit_caption"],
            "ops": [
                {"op": "edit_caption", "cue_index": 0, "text": "Hello team"},
                {"op": "request_scenes", "request": "a scene about the formation"},
            ],
        },
    }
    turn = await sc.chat(world, rig, spec)
    assert turn["status"] == "completed", turn
    assert chain.drafts(world) == drafts + 1, "the caption edit is one draft revision"
    assert "Working on scenes for that." in turn["reply"], turn
    assert await sc.run_enqueued(rig) == [["opened"]]


SCENE_LINE = {
    "en": "Working on scenes for that. They'll show up here.",
    "tr": "Bunun için sahneler hazırlıyorum. Burada görünecekler.",
}
_FIRST_CAPTION = {
    "message": "make the first caption say Hello team and add a scene about the formation",
    "copilot": {
        "intent": "edit",
        "confidence": 0.9,
        "reply": "Changed the first caption.",
        "claimed_ops": ["edit_caption"],
        "ops": [
            {"op": "edit_caption", "cue_index": 0, "text": "Hello team"},
            {"op": "request_scenes", "request": "a scene about the formation"},
        ],
    },
}


@pytest.mark.parametrize("language", ["en", "tr"])
async def test_m1_a_receipt_reply_still_names_the_scene_ask(world, rig, monkeypatch, language):
    await sc.placed(world)
    _brief_on(monkeypatch, "make the first caption say Hello team")
    turn = await sc.chat(world, rig, {**_FIRST_CAPTION, "language": language})
    assert turn["status"] == "completed" and turn["enqueued"] == 1, turn
    assert SCENE_LINE[language] in turn["reply"], turn["reply"]
    with sync_session() as db:
        event = db.scalars(
            select(CreationThreadEvent).where(
                CreationThreadEvent.thread_id == world.thread_id,
                CreationThreadEvent.event_type == "draft_applied",
            )
        ).one()
    assert SCENE_LINE[language] in event.payload["reply_lead"], event.payload
    assert await sc.run_enqueued(rig) == [["opened"]]


async def test_m2_a_scene_ask_beside_an_unsupported_ask_is_started_and_the_refusal_is_kept(
    world, rig
):
    await sc.placed(world)
    spec = {
        "message": "turn the video into a cartoon and add a scene about the formation",
        "copilot": {
            "intent": "edit",
            "confidence": 0.9,
            "reply": "I can't turn the whole video into a cartoon.",
            "claimed_ops": [],
            "ops": [{"op": "request_scenes", "request": "a scene about the formation"}],
            "unmet_requests": [
                {
                    "request": "turn the video into a cartoon",
                    "reason": "I can't turn the whole video into a cartoon.",
                }
            ],
        },
    }
    turn = await sc.chat(world, rig, spec)
    assert turn["status"] == "completed" and turn["enqueued"] == 1, turn
    assert "I can't turn the whole video into a cartoon." in turn["reply"], turn["reply"]
    assert SCENE_LINE["en"] in turn["reply"], turn["reply"]
    assert await sc.run_enqueued(rig) == [["opened"]]


_OPEN = [{"op": "request_scenes", "request": "a scene about the formation"}]
_CUT = [{"op": "apply_speech_cut_candidate", "candidate_id": "cut_1"}]


def _copilot_says(**fields):  # noqa: ANN003, ANN202
    from app.routes._copilot import CopilotTurnResponse

    return CopilotTurnResponse(
        **{"intent": "edit", "confidence": 0.9, "reply": "Done.", "scene_actions": _OPEN, **fields}
    )


async def _planned(world, monkeypatch, response, *, language, failed_render=False):  # noqa: ANN001, ANN202
    """What the planner makes of one copilot answer that carries a scene ask beside it."""
    from dataclasses import replace

    from app.kria import planner
    from app.kria.reply_language import reply_language_for
    from app.models import PlanItem
    from app.services.kria_editor_ops import EditorDraftBasis
    from app.services.turn_checkpoint import turn_run_id

    async def copilot(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        return response

    monkeypatch.setattr(planner, "run_copilot_turn", copilot)
    if failed_render:
        load = planner._load_editor_target

        async def failed(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            target = await load(*args, **kwargs)
            return replace(target, recovery_basis=EditorDraftBasis("draft", "hash"))

        monkeypatch.setattr(planner, "_load_editor_target", failed)
    await sc.placed(world)
    token = turn_run_id.set(str(uuid.uuid4()))
    try:
        with reply_language_for(language):
            async with sc.AsyncSessionLocal() as db:
                return await planner._plan_editor_revision(
                    db,
                    thread_id=world.thread_id,
                    item=await db.get(PlanItem, world.item_id),
                    user_message="cut my silences and add a scene about the formation",
                    requirements=[],
                )
    finally:
        turn_run_id.reset(token)


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize(
    "case",
    ["speech_cut", "failed_render_correction", "too_many_ops", "unsupported"],
)
async def test_m3_every_plan_a_mixed_turn_ends_as_starts_and_names_its_scene_ask(
    world, rig, monkeypatch, case, language
):
    fields = {
        "speech_cut": {"ops": _CUT, "outcome": "proposed"},
        "failed_render_correction": {"ops": _CUT, "outcome": "proposed"},
        "too_many_ops": {
            "ops": [{"op": "edit_caption", "cue_index": i, "text": f"t{i}"} for i in range(80)],
            "outcome": "proposed",
        },
        "unsupported": {
            "outcome": "unsupported",
            "reply": "That kind of edit isn't available for this draft yet.",
            "rejection_reasons": [{"reason": "unsupported_style", "detail": "Not a cartoon."}],
        },
    }[case]
    plan = await _planned(
        world,
        monkeypatch,
        _copilot_says(**fields),
        language=language,
        failed_render=case == "failed_render_correction",
    )
    assert plan is not None
    assert [a["kind"] for a in plan.scene_actions] == ["open"], plan
    assert plan.scene_reply == SCENE_LINE[language]
    if plan.mode == "respond":
        assert plan.response.endswith(SCENE_LINE[language]), plan.response
    else:
        assert [i.tool_name for i in plan.intents][0] == "draft.apply_editor_ops"


async def test_m4_a_scene_ask_alone_is_exactly_its_line(world, rig, monkeypatch):
    plan = await _planned(world, monkeypatch, _copilot_says(outcome="no_effect"), language="en")
    assert plan.response == SCENE_LINE["en"] and plan.scene_reply is None
    assert [a["kind"] for a in plan.scene_actions] == ["open"]


async def test_a_chat_change_the_backend_cannot_place_fails_before_any_design(world, rig):
    first, _second = await sc.placed(world)
    card = first.placement_id
    await sc.chat(world, rig, TURNS["prompt"], card=card)
    await sc.run_enqueued(rig)
    (change,) = sc.changes(world, card)
    _edit_card(world, card, display_mode="segment")
    designs = len(world.replay.designer_payloads)
    await sc.resume(world, card, change["id"])
    (change,) = sc.changes(world, card)
    assert change["state"] == "failed" and change["error_code"] == "placement_refused"
    assert sc.row_of(world, card)["operation_id"] == first.operation_id, "the scene stays"
    assert len(world.replay.designer_payloads) == designs


async def test_s18_a_proposer_that_fails_still_opens_her_set_with_no_ideas(world, rig):
    await sc.placed(world)
    await sc.chat(world, rig, TURNS["open_en"])
    world.replay.ideas = {"not": "an answer"}
    assert await sc.run_enqueued(rig) == [["opened"]]
    (opened,) = sc.chat_sets(world)
    assert opened["scenes"] == [] and opened["request"] == "a scene about the formation"


def _database_hiccup() -> OperationalError:
    return OperationalError("update creation_threads", {}, Exception("connection lost"))


async def test_s19_a_database_error_before_the_sets_are_recorded_is_retried(
    world, rig, monkeypatch
):
    await sc.placed(world)
    await sc.chat(world, rig, TURNS["open_en"])
    real = scene_set.record_sets
    calls = []

    async def lost_once(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls.append(1)
        if len(calls) == 1:
            raise _database_hiccup()
        return await real(*args, **kwargs)

    monkeypatch.setattr(scene_set, "record_sets", lost_once)
    assert await sc.deliver_with_retries(rig) == [["opened"]]
    assert len(calls) == 2
    assert len(sc.chat_sets(world)) == 2
    (named,), (ask,) = sc.offers(world)
    assert (_scenes(named), _scenes(ask)) == (
        [("Our 4-3-3", "making")],
        [("Training days", "idea")],
    )
    assert len(world.replay.proposer_prompts) <= 3, "one proposal per run, the first was lost"


async def test_s20_a_database_error_recording_a_change_is_retried(world, rig, monkeypatch):
    _first, second = await sc.placed(world)
    card = second.placement_id
    spec = TURNS["prompt"]
    world.replay.designs[spec["copilot"]["ops"][0]["prompt"]] = cc.answer(spec["answer"])
    await sc.chat(world, rig, spec, card=card)
    designed = len(world.replay.designed_prompts())
    real = scene_change.record_change
    calls = []

    async def lost_once(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls.append(1)
        if len(calls) == 1:
            raise _database_hiccup()
        return await real(*args, **kwargs)

    monkeypatch.setattr(scene_change, "record_change", lost_once)
    assert await sc.deliver_with_retries(rig) == [["started"]]
    assert len(calls) == 2 and len(sc.changes(world, card)) == 1
    (change,) = sc.changes(world, card)
    await sc.resume(world, card, change["id"])
    chain.render_pending(world)
    await sc.resume(world, card, change["id"])
    assert [c["state"] for c in sc.changes(world, card)] == ["ready"]
    assert len(world.replay.designed_prompts()) == designed + 1


async def test_s21_a_lost_enqueue_is_republished_once_and_starts_nothing_twice(
    world, rig, monkeypatch
):
    await sc.placed(world)

    def broker_refuses(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise ConnectionError("broker down")

    monkeypatch.setattr(
        scene_set_tasks.run_chat_scene_actions, "apply_async", broker_refuses, raising=False
    )
    turn = await sc.chat(world, rig, TURNS["open_en"])
    assert turn["status"] == "completed" and turn["reply"].startswith("Working on scenes"), turn
    assert turn["scene_actions"] and rig.enqueued == []
    monkeypatch.setattr(
        scene_set_tasks.run_chat_scene_actions,
        "apply_async",
        lambda *a, **k: rig.enqueued.append(k["kwargs"]),
        raising=False,
    )
    assert sc.redrive() == 0, "the first delivery's time is not over"
    sc.age_turn(turn["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 5)
    assert sc.redrive() == 1
    first_message = list(rig.enqueued)
    assert await sc.run_enqueued(rig) == [["opened"]]
    assert sc.redrive() == 0, "it left its mark, so nothing more is published"
    rig.enqueued.extend(first_message)
    assert await sc.run_enqueued(rig) == [["exists"]]
    assert len(sc.chat_sets(world)) == 2 and len(sc.offers(world)[0]) == 1


async def test_s22_the_sweep_leaves_alone_what_is_not_stalled(world, rig, monkeypatch):
    await sc.placed(world)
    window = scene_set_tasks.CHAT_REDRIVE_WINDOW_S
    grace = scene_set_tasks.CHAT_REDRIVE_GRACE_S
    first = await sc.chat(world, rig, TURNS["open_en"])
    rig.enqueued.clear()
    assert sc.redrive() == 0, "inside the first delivery's time"
    sc.age_turn(first["turn_id"], seconds=window + 60)
    assert sc.redrive() == 0, "past the window"
    sc.age_turn(first["turn_id"], seconds=grace + 5)
    plain = await sc.chat(world, rig, TURNS["unknown_card"])
    assert not plain["scene_actions"]
    sc.age_turn(plain["turn_id"], seconds=grace + 5)
    assert sc.redrive() == 1 and len(rig.enqueued) == 1
    assert rig.enqueued[0]["turn_id"] == first["turn_id"]


async def test_s23_a_turn_that_committed_its_asks_cannot_be_cancelled(world, rig):
    from app.database import AsyncSessionLocal
    from app.kria.runtime import RuntimeFailure, cancel_turn

    await sc.placed(world)
    turn = await sc.chat(world, rig, TURNS["open_en"])
    with sync_session() as db:
        revision = int(db.get(CreationThread, world.thread_id).revision)
    async with AsyncSessionLocal() as db:
        with pytest.raises(RuntimeFailure) as refused:
            await cancel_turn(
                db,
                thread_id=world.thread_id,
                turn_id=uuid.UUID(turn["turn_id"]),
                creator_id=world.user_id,
                expected_thread_revision=revision,
            )
    assert refused.value.code == "turn_not_cancellable"
    assert await sc.deliver_with_retries(rig) == [["opened"]]


async def test_s24_asking_again_leaves_the_older_lost_ask_alone(world, rig, monkeypatch):
    await sc.placed(world)

    def broker_refuses(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise ConnectionError("broker down")

    real = scene_set_tasks.run_chat_scene_actions.apply_async
    monkeypatch.setattr(
        scene_set_tasks.run_chat_scene_actions, "apply_async", broker_refuses, raising=False
    )
    lost = await sc.chat(world, rig, TURNS["open_en"])
    monkeypatch.setattr(scene_set_tasks.run_chat_scene_actions, "apply_async", real, raising=False)
    sc.age_turn(lost["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 10)
    again = await sc.chat(world, rig, TURNS["open_en"])
    assert await sc.run_enqueued(rig) == [["opened"]]
    sc.age_turn(again["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 5)
    assert sc.redrive() == 0
    assert len(sc.offers(world)[0]) == 1


async def test_s25_a_retry_after_the_ask_was_recorded_starts_the_change_once(
    world, rig, monkeypatch
):
    _first, second = await sc.placed(world)
    card = second.placement_id
    prompt = TURNS["prompt"]
    world.replay.designs[prompt["copilot"]["ops"][0]["prompt"]] = cc.answer(prompt["answer"])
    both = {
        "message": "add a scene about the formation and make the scene show the 4-4-2 instead",
        "asked": TURNS["open_en"]["asked"],
        "copilot": {
            **prompt["copilot"],
            "ops": [*TURNS["open_en"]["copilot"]["ops"], *prompt["copilot"]["ops"]],
        },
    }
    await sc.chat(world, rig, both, card=card)
    real = scene_change.record_change
    calls = []

    async def lost_once(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls.append(1)
        if len(calls) == 1:
            raise _database_hiccup()
        return await real(*args, **kwargs)

    monkeypatch.setattr(scene_change, "record_change", lost_once)
    proposer_calls = len(world.replay.proposer_prompts)
    assert await sc.deliver_with_retries(rig) == [["exists", "started"]]
    assert len(world.replay.proposer_prompts) == proposer_calls + 1
    assert len(sc.chat_sets(world)) == 2 and len(sc.changes(world, card)) == 1


async def test_s26_a_refused_ask_is_a_no_op_when_the_sweep_republishes_it(world, rig):
    _first, second = await sc.placed(world)
    card = second.placement_id
    turn = await sc.chat(world, rig, TURNS["prompt"], card=card)
    jobs = list(rig.enqueued)
    rig.enqueued.clear()
    phone = uuid.uuid4()
    await cc.change(world, card, phone, kind="again", operation_id=second.operation_id)
    chain.render_pending(world)
    await sc.resume(world, card, str(phone))
    changes = sc.changes(world, card)
    proposer_calls = len(world.replay.proposer_prompts)
    rig.enqueued.extend(jobs)
    assert await sc.run_enqueued(rig) == [["refused_409"]]
    sc.age_turn(turn["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 5)
    assert sc.redrive() == 1
    assert await sc.run_enqueued(rig) == [["refused_409"]]
    assert sc.changes(world, card) == changes
    assert len(world.replay.proposer_prompts) == proposer_calls


async def test_a_card_gate_closed_after_the_turn_starts_nothing(world, rig, monkeypatch):
    from app.config import settings

    await sc.placed(world)
    await sc.chat(world, rig, TURNS["open_en"])
    proposer_calls = len(world.replay.proposer_prompts)
    monkeypatch.setattr(settings, "phone_subtitled_fullscreen_overlays_enabled", False)
    assert await sc.run_enqueued(rig) == [["off"]], "the one scene gate (KRI-1731)"
    assert sc.chat_sets(world) == []
    assert len(world.replay.proposer_prompts) == proposer_calls


async def test_an_item_that_no_longer_takes_scenes_writes_no_set(world, rig):
    await sc.placed(world)
    await sc.chat(world, rig, TURNS["open_en"])
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        plan["variants"][0]["render_destination"] = "cloud"
        job.assembly_plan = plan
        db.commit()
    assert await sc.run_enqueued(rig) == [["not_offered"]]
    assert sc.chat_sets(world) == []


async def test_a_reply_that_starts_nothing_is_a_coded_refusal(world, rig):
    first, _second = await sc.placed(world)
    turn = await sc.chat(world, rig, TURNS["words_too_long_tr"], card=first.placement_id)
    with sync_session() as db:
        plan = db.get(CreatorAgentTurn, uuid.UUID(turn["turn_id"])).plan_json
    assert plan["diagnostics"]["outcome"] == {"kind": "refused", "code": "scene_chat_not_started"}


async def test_chat_can_review_one_of_two_uses_without_spending_or_replacing_the_source(
    world, rig, monkeypatch
):
    from app.models import CreationThreadEvent, PlanItemAsset
    from app.services.client_protocol import set_client_features

    set_client_features(["sceneSets", "visualLibraryEditing", "visualSourceCrop"])
    # Keep the unrelated scene suggestion worker offline after the draft is staged.
    monkeypatch.setattr(
        "app.tasks.scene_sets.enqueue_planned_scene_set", lambda *args, **kwargs: None
    )
    monkeypatch.setattr("app.services.generated_media.generated_images_available", lambda *_: True)
    source = uuid.uuid4()
    path = f"users/{world.user_id}/plan/{world.item_id}/pool/photo.jpg"
    with sync_session() as db:
        job = db.get(Job, world.job_id)
        plan = copy.deepcopy(job.assembly_plan)
        variant = plan["variants"][0]
        variant["media_overlays"] = [
            {
                "id": key,
                "kind": "image",
                "src_gcs_path": path,
                "display_mode": "pip",
                "start_s": start,
                "end_s": start + 1,
                "scale": 0.35,
                "x_frac": 0.5,
                "y_frac": 0.5,
            }
            for key, start in [("first-use", 1), ("second-use", 4)]
        ]
        job.assembly_plan = plan
        db.add(
            PlanItemAsset(
                id=source,
                user_id=world.user_id,
                plan_item_id=world.item_id,
                kind="image",
                status="ready",
                gcs_path=path,
                user_context="Harbor",
            )
        )
        db.commit()
    count = len(chain.operations(world))
    creation = await sc.chat(
        world,
        rig,
        {
            "message": "Make a picture of a harbor at sunrise.",
            "copilot": {
                "intent": "edit",
                "confidence": 0.95,
                "reply": "Review this prompt.",
                "claimed_ops": [],
                "ops": [{"op": "request_new_picture", "prompt": "A harbor at sunrise"}],
            },
        },
    )
    with sync_session() as db:
        turn = db.get(CreatorAgentTurn, uuid.UUID(creation["turn_id"]))
        event = db.get(CreationThreadEvent, turn.observed_event_id)
        assert event.payload["visual_request"] == {
            "item_id": str(world.item_id),
            "job_id": str(world.job_id),
            "variant_id": variant["variant_id"],
            "new_picture": True,
            "prompt": "A harbor at sunrise",
        }, (event.content, event.payload)
    assert len(chain.operations(world)) == count
    response = await sc.chat(
        world,
        rig,
        {
            "message": "Use warm light for the second harbor picture.",
            "copilot": {
                "intent": "edit",
                "confidence": 0.95,
                "reply": "Review this picture.",
                "claimed_ops": [],
                "ops": [
                    {
                        "op": "request_visual_variation",
                        "target_ids": ["second-use"],
                        "prompt": "Warm light",
                    }
                ],
            },
        },
    )
    assert response["status"] == "completed", response
    with sync_session() as db:
        turn = db.get(CreatorAgentTurn, uuid.UUID(response["turn_id"]))
        event = db.get(CreationThreadEvent, turn.observed_event_id)
        assert event.payload["visual_request"] == {
            "item_id": str(world.item_id),
            "job_id": str(world.job_id),
            "variant_id": variant["variant_id"],
            "placement_id": "second-use",
            "asset_id": str(source),
            "prompt": "Warm light",
        }, (event.content, event.payload)
        assert (
            db.get(Job, world.job_id).assembly_plan["variants"][0]["media_overlays"]
            == variant["media_overlays"]
        )
    assert len(chain.operations(world)) == count

    # The same sending build can stage a new use and a batch animation via actual chat turns.
    from app.config import settings

    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "cardStyle", "sourceCrop"],
    )

    async def ask(message, operation):
        result = await sc.chat(
            world,
            rig,
            {
                "message": message,
                "copilot": {
                    "intent": "edit",
                    "confidence": 0.95,
                    "reply": "Updated the draft.",
                    "claimed_ops": [operation["op"]],
                    "ops": [operation],
                },
            },
        )
        assert result["status"] == "completed", result
        with sync_session() as db:
            draft = db.scalar(
                select(CreatorEditDraft)
                .where(CreatorEditDraft.thread_id == world.thread_id)
                .order_by(CreatorEditDraft.draft_revision.desc())
                .limit(1)
            )
            assert draft is not None, result
            return draft.snapshot_json["editor_payload"]["media_overlays"]

    uses = await ask(
        "Use the first harbor photo again at six seconds.",
        {"op": "reuse_visual", "target_ids": ["first-use"], "at_s": 6},
    )
    assert len(uses) == 3 and {c["src_gcs_path"] for c in uses} == {path}
    one = await ask(
        "Fade in only the new use.",
        {
            "op": "animate_visuals",
            "phase": "entrance",
            "preset_id": "fade",
            "target_ids": [uses[-1]["id"]],
        },
    )
    assert one[-1]["editor_style"]["animation"]["entrance"] == "fade"
    assert not any(c.get("editor_style") for c in one[:-1])
    all_ = await ask(
        "Give all three harbor photos a float loop.",
        {
            "op": "animate_visuals",
            "phase": "loop",
            "preset_id": "float",
            "target_ids": ["all"],
        },
    )
    assert all(c["editor_style"]["animation"]["loop"] == "float" for c in all_)
    assert all_[-1]["editor_style"]["animation"]["entrance"] == "fade"
    crop = {"x": 0.5, "y": 0, "width": 0.5, "height": 1}
    cropped = await ask(
        "Crop just the second harbor photo to its right half.",
        {"op": "crop_visual", "target_ids": ["second-use"], "source_crop": crop},
    )
    assert next(c for c in cropped if c["id"] == "second-use")["source_crop"] == crop
    assert not any(c.get("source_crop") for c in cropped if c["id"] != "second-use")

    assert len(chain.operations(world)) == count


async def test_chat_trims_only_the_requested_video_use(world, rig, monkeypatch):
    from app.services.client_protocol import set_client_features

    set_client_features(["sceneSets", "visualLibraryEditing", "visualSourceCrop"])
    monkeypatch.setattr(
        "app.tasks.scene_sets.enqueue_planned_scene_set", lambda *args, **kwargs: None
    )
    with sync_session() as db:
        job = db.get(Job, world.job_id)
        plan = copy.deepcopy(job.assembly_plan)
        variant = plan["variants"][0]
        variant["media_overlays"] = [
            {
                "id": key,
                "kind": "video",
                "src_gcs_path": "users/owner/harbor.mp4",
                "display_mode": "pip",
                "start_s": start,
                "end_s": start + 1,
                "scale": 0.35,
                "clip_duration_s": 5,
                "clip_trim_start_s": 0,
            }
            for key, start in [("harbor-first", 1), ("harbor-second", 4)]
        ]
        job.assembly_plan = plan
        db.commit()
    result = await sc.chat(
        world,
        rig,
        {
            "message": "Start the second harbor video two seconds into its source.",
            "copilot": {
                "intent": "edit",
                "confidence": 0.95,
                "reply": "Updated the second video.",
                "claimed_ops": ["trim_visual"],
                "ops": [
                    {"op": "trim_visual", "target_ids": ["harbor-second"], "source_start_s": 2}
                ],
            },
        },
    )
    assert result["status"] == "completed"
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft)
            .where(CreatorEditDraft.thread_id == world.thread_id)
            .order_by(CreatorEditDraft.draft_revision.desc())
            .limit(1)
        )
        assert draft is not None, result
        first, second = draft.snapshot_json["editor_payload"]["media_overlays"]
        assert first["clip_trim_start_s"] == 0
        assert (second["start_s"], second["end_s"]) == (4, 5)
        assert (second["clip_trim_start_s"], second["clip_trim_end_s"]) == (2, 3)


async def test_chat_preserves_creator_seconds_missing_from_the_copilot_summary(world, rig):
    chain.video_made(world)
    ask = {**TURNS["open_en"], "message": "Add a 10-second scene about the formation"}
    turn = await sc.chat(world, rig, ask)
    assert turn["status"] == "completed"
    assert await sc.run_enqueued(rig) == [["opened"]]
    await sc.phone_makes(world)
    (named,), _ = sc.offers(world)
    (scene,) = named["scenes"]
    assert scene["state"] == "ready" and scene["length_s"] == 10
    assert world.replay.designer_payloads[-1]["scene"]["duration_frames"] == 300
    (card,) = chain.scene_cards(world)
    assert sc.card_window(card) == [6.2, 16.2]
