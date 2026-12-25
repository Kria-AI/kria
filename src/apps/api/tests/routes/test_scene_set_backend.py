"""KRI-1723: the scene set's real backend, through the real routes on real Postgres.

The proposer and the designer are the real agents with the provider replayed; the scene operation,
its render task and the draft are real (only the renderer is an FFmpeg stand-in). Driver:
``tests/kria/scene_set_chain.py``.

Failure list (written before the code; each row is a test below):

  W1  nothing is spent before the pick: opening a set calls the proposer once and nothing else;
      the proposer sees the take's words on one clock, the take's length and every card's
      window as taken; every paid call carries the job, the item and the creator, so the ledger
      can attribute it.
  W2  the chain: the server opens a set after the video is made, the creator picks two of four
      with one prompt edited, each is designed once, rendered, and placed full screen over its
      passage as a new draft revision; a repeated poll places nothing new; Undo takes out
      exactly that card (the other stays) and undoing twice changes the draft once.
  W3  a line Kria wrote never grounds its own figure: the same answer that the creator's edited
      line lets through is refused, repaired once, and the scene falls back to her words.
  W4  a scene that could not be made costs no design: the daily limit fails the row before the
      designer is called, and a closed full-screen card closes the scene routes (404, KRI-1731);
      either way the row can be tried again.
  W5  the designer fails (provider error, budget stop, nothing designed): the row fails, can be
      tried again, and no operation is recorded.
  W6  a double make (a relaunch while the paid design runs) waits for the first: one design,
      on the first attempt and on a retry after a failed render.
  W7  a request killed mid-make: after the lease, a repeat designs again only when no operation
      was recorded, and follows the operation when one was.
  W8  a racing request that recorded the attempt's operation first is followed, never failed.
  W9  the video was re-rendered between the ideas and the pick and no longer says the idea's
      words: the row fails before any design.
  W10 a chat turn in flight: a ready scene waits (no new draft), and is placed once the turn ends.
  W11 the render failed: the row fails, and a retry is a new attempt with a new operation.
  W12 the creator's own prompt takes the first free sentence, the set keeps that window, and the
      scene is placed there.
  W13 an edit that is not a phone Talking edit is offered no ideas.
  W14 the backend is registered only while the scene switch is on.
  W15 a card on top of the video is taken too: a Save refuses a full-screen card over any card,
      so no idea is offered over it and no scene is placed over it.
  W16 (KRI-1715) a ``segment`` idea pauses the take at the end of its sentence for a build that
      shows a paused take: the draft moves her captions and cards after it by the scene, the
      Save plays the scene on the main track, silent, and Undo closes the gap. A build that does
      not name ``sceneSegments`` gets the scene as a cover over its quote, as before.

The words on a scene follow the video, not the chat (KRI-1911):

  L1  she speaks Turkish on the video and writes to Kria in English (or the reverse): the
      ideas, the design and the frame check are asked in the chat's language, so an English
      scene lands on a Turkish video.
  L2  her captions are translated: ``caption_language`` names the translation, not her speech.
  L3  the clip's record has no language (an older clip): her own words say it.
  L4  a language the designer cannot take ("uzbek", whisper's name for it) breaks the make.
  L5  her own prompt asks for another language: it reaches the designer as hers, and the
      language line must not overrule it.
  L6  the refusals around a scene stay in the chat's language (a guard: they did before).
"""

from __future__ import annotations

import asyncio
import threading
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.agents import _runtime
from app.agents._runtime import AiBudgetExceededError, TransientError
from app.agents.scene_designer import SceneDesign
from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import CreationThread, CreationThreadEvent, CreatorAgentTurn, Job
from app.services import scene_set_backend
from app.services.client_protocol import clear_request_context
from app.services.generated_scenes import SceneRequest, request_scene
from app.services.scene_set_open import open_server_set
from tests.kria import scene_change_chain as cc
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import require_test_database

require_test_database()

# Each test leaves several connections open; four xdist workers share 100.
pytestmark = pytest.mark.usefixtures("release_abandoned_db_connections")


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


async def _opened(world, *, picks=(), own=()):  # noqa: ANN001, ANN202
    """The server's set for the finished video, answered with ``picks`` (idea index, prompt)."""
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    view = await chain.pick(
        world, set_id, picks=[(uuid.UUID(ideas[i].id), p) for i, p in picks], own=own
    )
    return set_id, view


async def _made(world, set_id, scene_id):  # noqa: ANN001, ANN202
    """Make, let the worker render, then the phone's poll that places it."""
    await chain.make(world, set_id, scene_id)
    chain.render_pending(world)
    return await chain.make(world, set_id, scene_id)


def _row(view, scene_id):  # noqa: ANN001, ANN202
    return next(s for s in view.scenes if s.id == str(scene_id))


def _set_row(world, scene_id, **values):  # noqa: ANN001, ANN003, ANN202
    set_id = str(scene_set.server_set_id(world.thread_id, chain.GENERATION))
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        sets = dict(thread.state[scene_set.STATE_KEY])
        for row in sets[set_id]["scenes"]:
            if row["id"] == str(scene_id):
                row.update(values)
        thread.state = {**thread.state, scene_set.STATE_KEY: sets}
        db.commit()


def _replace_variant(world, **values):  # noqa: ANN001, ANN003, ANN202
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        plan["variants"] = [{**plan["variants"][0], **values}]
        job.assembly_plan = plan
        db.commit()


# ── W1 ─────────────────────────────────────────────────────────────────────────────


async def test_w1_opening_a_set_proposes_from_the_take_and_pays_for_nothing_else(
    world, monkeypatch
):
    contexts = []
    real_run = _runtime.Agent.run

    def spy(self, input, ctx=None):  # noqa: A002, ANN001, ANN202
        contexts.append((self.spec.name, ctx))
        return real_run(self, input, ctx=ctx)

    monkeypatch.setattr(_runtime.Agent, "run", spy)
    _, view = await _opened(world)

    assert view.phase == "done" and [s.state for s in view.scenes] == ["passed"] * 4
    assert len(world.replay.proposer_prompts) == 1 and world.replay.designer_payloads == []
    assert chain.operations(world) == [], "nothing is made before a pick"
    (prompt,) = world.replay.proposer_prompts
    assert "2 | 2.6-6 | yes" in prompt
    assert "6 | 17-19 | no" in prompt, "the full-screen card's window is taken"
    ((name, ctx),) = contexts
    assert name == "nova.plan.scene_proposer"
    assert (ctx.creator_id, ctx.plan_item_id, ctx.job_id) == (
        str(world.user_id),
        str(world.item_id),
        str(world.job_id),
    )


# ── W2 ─────────────────────────────────────────────────────────────────────────────


async def test_w2_two_picked_one_edited_both_placed_and_undo_takes_one_out(world):
    """The done-when chain of ``fixture.json`` (the same run as ``make kria-replay``)."""
    report = await chain.run_done_when(world)
    failed = [c for c in report["checks"] if not c["ok"]]
    assert report["verdict"] == "VERIFIED", failed
    assert len(report["checks"]) == 12
    assert chain.head(world).parent_draft_id is not None, "the draft's own Undo can revert it"


# ── W3 ─────────────────────────────────────────────────────────────────────────────


async def test_w3_a_line_kria_wrote_never_grounds_its_own_figure(world):
    set_id, view = await _opened(world, picks=[(2, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    assert row.prompt == "A big 12 with 40 shots behind it"

    done = _row(await _made(world, set_id, row.id), row.id)
    assert done.state == "ready"
    turns = world.replay.designer_payloads
    assert len(turns) == 2 and "ungrounded_number" in str(turns[1]["repair"]), "one repair"
    (operation,) = chain.operations(world)
    shown = " ".join(node.get("text") or "" for node in operation.scene_doc["nodes"])
    assert "40" not in shown, "the invented figure never reaches the screen"
    assert "12 goals" in shown, "her own words still make the scene"


# ── W4 ─────────────────────────────────────────────────────────────────────────────


async def test_w4_a_scene_that_cannot_be_made_costs_no_design(world, monkeypatch):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")

    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 0)
    refused = _row(await chain.make(world, set_id, row.id), row.id)
    assert (refused.state, refused.error_code, refused.retryable) == (
        "failed",
        "scene_limit_reached",
        True,
    )
    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 20)
    monkeypatch.setattr(settings, "phone_subtitled_fullscreen_overlays_enabled", False)
    with pytest.raises(HTTPException) as closed:
        await chain.make(world, set_id, row.id)
    assert closed.value.status_code == 404
    assert world.replay.designer_payloads == [] and chain.operations(world) == []

    monkeypatch.setattr(settings, "phone_subtitled_fullscreen_overlays_enabled", True)
    assert _row(await _made(world, set_id, row.id), row.id).state == "ready"


# ── W5 ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (TransientError("provider timed out"), "design_failed"),
        (
            AiBudgetExceededError(
                scope="creator_daily", reset_at="tomorrow", cached_behavior_available=False
            ),
            "budget_reached",
        ),
        ("not_designed", "scene_not_designed"),
    ],
)
async def test_w5_a_failed_design_fails_the_row_and_records_nothing(
    world, monkeypatch, failure, code
):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    if failure == "not_designed":
        monkeypatch.setattr(
            "app.agents.scene_designer.design_scene",
            lambda *a, **k: SceneDesign("not_designed", None, "fallback_failed", 2, ((), ())),
        )
    else:
        world.replay.design_error = failure
    failed = _row(await chain.make(world, set_id, row.id), row.id)
    assert (failed.state, failed.error_code, failed.retryable) == ("failed", code, True)
    assert chain.operations(world) == [] and chain.scene_cards(world) == []


# ── W6 ─────────────────────────────────────────────────────────────────────────────


async def test_w6_a_repeat_while_the_design_runs_waits_for_it(world):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    entered, release = threading.Event(), threading.Event()

    def hold(_payload):  # noqa: ANN001, ANN202
        entered.set()
        assert release.wait(10), "the test never released the design"

    world.replay.on_design = hold
    first = asyncio.create_task(chain.make(world, set_id, row.id))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    repeat = _row(await chain.make(world, set_id, row.id), row.id)
    assert (repeat.state, repeat.operation_id) == ("making", None)
    release.set()
    made = _row(await first, row.id)
    assert made.operation_id is not None
    assert len(world.replay.designer_payloads) == 1 and len(chain.operations(world)) == 1


async def test_w6_a_repeat_while_a_retry_designs_waits_too(world):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    await chain.make(world, set_id, row.id)

    def broken(doc, out_path, **_):  # noqa: ANN001, ANN003, ANN202
        raise RuntimeError("renderer crashed")

    chain.render_pending(world, render=broken)
    assert _row(await chain.make(world, set_id, row.id), row.id).state == "failed"
    entered, release = threading.Event(), threading.Event()

    def hold(_payload):  # noqa: ANN001, ANN202
        entered.set()
        assert release.wait(10), "the test never released the design"

    world.replay.on_design = hold
    retry = asyncio.create_task(chain.make(world, set_id, row.id))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    repeat = _row(await chain.make(world, set_id, row.id), row.id)
    assert (repeat.state, repeat.operation_id) == ("making", None), "no second design"
    release.set()
    await retry
    assert len(world.replay.designer_payloads) == 2 and len(chain.operations(world)) == 2


# ── W7 ─────────────────────────────────────────────────────────────────────────────


async def test_w7_a_request_killed_mid_make(world):
    set_id, view = await _opened(world, picks=[(0, None), (1, None)])
    lost_design, lost_finish = (s for s in view.scenes if s.state == "making")
    expired = "2000-01-01T00:00:00+00:00"

    _set_row(world, lost_design.id, lease_until=expired)
    redone = _row(await chain.make(world, set_id, lost_design.id), lost_design.id)
    assert redone.operation_id is not None and len(world.replay.designer_payloads) == 1

    attempt = scene_set.attempt_event_id(str(set_id), lost_finish.id, 0)
    with sync_session() as db:
        recorded = request_scene(
            db,
            owner_id=world.user_id,
            item_id=world.item_id,
            body=SceneRequest(
                client_event_id=attempt,
                prompt=lost_finish.prompt,
                scene=chain.scene_answer("4-3-3")["scene"],
            ),
        ).id
    _set_row(world, lost_finish.id, lease_until=expired)
    followed = _row(await chain.make(world, set_id, lost_finish.id), lost_finish.id)
    assert followed.operation_id == str(recorded), "the recorded operation is followed"
    assert len(world.replay.designer_payloads) == 1 and len(chain.operations(world)) == 2


# ── W8 ─────────────────────────────────────────────────────────────────────────────


async def test_w8_a_racing_request_that_recorded_first_is_followed(world):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    attempt = scene_set.attempt_event_id(str(set_id), row.id, 0)
    raced = []

    def race(_payload):  # noqa: ANN001, ANN202
        with sync_session() as db:
            raced.append(
                request_scene(
                    db,
                    owner_id=world.user_id,
                    item_id=world.item_id,
                    body=SceneRequest(
                        client_event_id=attempt,
                        prompt=row.prompt,
                        scene=chain.scene_answer("3")["scene"],
                    ),
                ).id
            )

    world.replay.on_design = race
    made = _row(await chain.make(world, set_id, row.id), row.id)
    assert (made.state, made.operation_id) == ("making", str(raced[0]))
    assert len(chain.operations(world)) == 1


# ── W9 ─────────────────────────────────────────────────────────────────────────────


async def test_w9_a_video_re_rendered_since_the_ideas_fails_before_any_design(world):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    changed = list(chain.SENTENCES)
    changed[1] = (2.6, 6.0, "We lost a close game this month.")
    _replace_variant(world, overlay_transcript=chain.transcript(changed))
    failed = _row(await chain.make(world, set_id, row.id), row.id)
    assert (failed.state, failed.error_code) == ("failed", "passage_gone")
    assert world.replay.designer_payloads == [] and chain.operations(world) == []


# ── W10 ────────────────────────────────────────────────────────────────────────────


async def test_w10_a_turn_in_flight_holds_the_placement_until_it_ends(world):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    await chain.make(world, set_id, row.id)
    chain.render_pending(world)
    with sync_session() as db:
        source = db.scalar(
            select(CreationThreadEvent.id).where(
                CreationThreadEvent.thread_id == world.thread_id,
                CreationThreadEvent.event_type == "user_message",
            )
        )
        turn = CreatorAgentTurn(
            thread_id=world.thread_id,
            source_event_id=source,
            client_event_id="turn-in-flight",
            request_digest="d",
            status="planning",
        )
        db.add(turn)
        db.commit()
        turn_id = turn.id
    revisions = chain.drafts(world)
    held = _row(await chain.make(world, set_id, row.id), row.id)
    assert held.state == "making" and chain.drafts(world) == revisions
    with sync_session() as db:
        db.get(CreatorAgentTurn, turn_id).status = "completed"
        db.commit()
    assert _row(await chain.make(world, set_id, row.id), row.id).state == "ready"


# ── W11 ────────────────────────────────────────────────────────────────────────────


async def test_w11_a_failed_render_retries_as_a_new_attempt(world):
    set_id, view = await _opened(world, picks=[(0, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    await chain.make(world, set_id, row.id)

    def broken(doc, out_path, **_):  # noqa: ANN001, ANN003, ANN202
        raise RuntimeError("renderer crashed")

    chain.render_pending(world, render=broken)
    failed = _row(await chain.make(world, set_id, row.id), row.id)
    assert (failed.state, failed.error_code, failed.retryable) == (
        "failed",
        "scene_render_failed",
        True,
    )
    retried = _row(await _made(world, set_id, row.id), row.id)
    assert retried.state == "ready" and retried.operation_id != failed.operation_id
    assert len(chain.operations(world)) == 2 and len(world.replay.designer_payloads) == 2


# ── W12 ────────────────────────────────────────────────────────────────────────────


async def test_w12_an_own_prompt_takes_the_first_free_sentence(world):
    set_id, view = await _opened(world, picks=[(0, None)], own=[chain.OWN_PROMPT])
    idea = next(s for s in view.scenes if s.state == "making" and not s.own)
    own = next(s for s in view.scenes if s.own)
    assert _row(await _made(world, set_id, idea.id), idea.id).state == "ready"

    first = _row(await chain.make(world, set_id, own.id), own.id)
    assert (first.start_s, first.length_s) == (6.2, 3.0), "the first sentence no card covers"
    payloads = world.replay.designer_payloads
    (designed,) = [p for p in payloads if p["untrusted"]["prompt"] == chain.OWN_PROMPT]
    assert designed["untrusted"]["passage"]["text"].startswith("Our coach moved us")
    chain.render_pending(world)
    placed = _row(await chain.make(world, set_id, own.id), own.id)
    card = next(c for c in chain.scene_cards(world) if c["id"] == placed.placement_id)
    assert (card["start_s"], card["end_s"]) == (6.2, 9.2)


# ── W13 ────────────────────────────────────────────────────────────────────────────


async def test_w13_an_edit_that_is_not_a_talking_edit_is_offered_nothing(world):
    _replace_variant(world, resolved_archetype="montage")
    with pytest.raises(HTTPException) as refused:
        await chain.open_set(world, uuid.uuid4())
    assert refused.value.status_code == 502
    assert world.replay.proposer_prompts == []


# ── W14 ────────────────────────────────────────────────────────────────────────────


def test_w14_the_backend_is_registered_only_while_the_switch_is_on(monkeypatch):
    scene_backend.register_backend(None)
    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    scene_set_backend.install()
    assert scene_backend.backend() is None
    monkeypatch.setattr(settings, "generated_scenes_enabled", True)
    scene_set_backend.install()
    assert isinstance(scene_backend.backend(), scene_set_backend.SceneSetBackend)
    scene_backend.register_backend(None)


# ── W15 ────────────────────────────────────────────────────────────────────────────


async def test_w15_a_card_on_top_of_the_video_is_taken_too(world):
    from app.services.kria_editor_ops import derived_phone_overlays

    with sync_session() as db:
        job = db.get(Job, world.job_id)
        cards = derived_phone_overlays(job, job.assembly_plan["variants"][0])
    pip = next(c for c in cards if c.get("display_mode") != "fullscreen")
    over_idea = {**pip, "id": "card-over-idea", "start_s": 3.0, "end_s": 5.0}
    _replace_variant(world, media_overlays=[*cards, over_idea])
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    (prompt,) = world.replay.proposer_prompts
    assert "2 | 2.6-6 | no" in prompt, "no idea is offered over a card on top of the video"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    assert "Three in a row" not in [i.title for i in ideas]


# ── W16 ────────────────────────────────────────────────────────────────────────────


def _segment_ideas(world) -> None:  # noqa: ANN001
    ideas = [dict(idea) for idea in chain.IDEAS["ideas"]]
    ideas[1]["mode"] = "segment"  # "Our coach moved us to a 4-3-3 formation." 6.2-9.6
    world.replay.ideas = {"ideas": ideas}


def _segment_build(monkeypatch, *, names_it: bool) -> None:  # noqa: ANN001
    from app.services.client_protocol import (  # noqa: PLC0415
        SCENE_SEGMENTS_FEATURE,
        SCENE_SETS_FEATURE,
        set_client_features,
        set_client_protocol,
    )

    set_client_protocol(settings.scene_segments_min_client_protocol)
    set_client_features([SCENE_SETS_FEATURE, *([SCENE_SEGMENTS_FEATURE] if names_it else [])])


def _head_payload(world) -> dict:  # noqa: ANN001
    return (chain.head(world).snapshot_json or {}).get("editor_payload") or {}


async def test_w16_a_segment_idea_pauses_the_take_and_undo_closes_the_gap(world, monkeypatch):
    from app.services.device_render import device_status  # noqa: PLC0415
    from tests.e2e_suggestions.test_r9_place_generated_image import (  # noqa: PLC0415
        commit,
        load_job,
    )

    _segment_ideas(world)
    _segment_build(monkeypatch, names_it=True)
    # This edit has no cleanup cut, so its captions are on the take's own seconds.
    _replace_variant(world, caption_cues=chain.cues())
    set_id, view = await _opened(world, picks=[(1, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    assert row.mode == "segment"
    placed = _row(await _made(world, set_id, row.id), row.id)
    assert placed.state == "ready"
    (operation,) = chain.operations(world)
    length = operation.scene_doc["duration_frames"] / 30

    payload = _head_payload(world)
    (segment,) = [c for c in payload["media_overlays"] if c.get("display_mode") == "segment"]
    # The end of her sentence (9.6), held half the 0.2 s silence after it.
    assert segment["start_s"] == 9.7
    assert segment["end_s"] == pytest.approx(9.7 + length)
    assert segment["id"] == placed.placement_id
    full = next(c for c in payload["media_overlays"] if c["id"] == "card-fullscreen")
    assert (full["start_s"], full["end_s"]) == pytest.approx((17.0 + length, 18.5 + length))
    cue_starts = [c["start_s"] for c in payload["caption_cues"]]
    assert cue_starts[:3] == [0.0, 2.6, 6.2], "captions before the pause stay"
    assert cue_starts[3:] == pytest.approx([9.8 + length, 13.4 + length, 17.0 + length])

    job = load_job(world)
    commit(
        job,
        world,
        media_overlays=payload["media_overlays"],
        caption_cues=payload["caption_cues"],
    )
    main = next(
        t for t in device_status(job, "subtitled").request.recipe.tracks if t.id == "subtitled"
    )
    scene = next(c for c in main.clips if c.id.startswith("insert-"))
    assert (round(scene.timeline_start, 3), scene.volume) == (9.7, 0)
    assert scene.source_duration == pytest.approx(length)
    assert device_status(job, "subtitled").request.recipe.duration == pytest.approx(
        chain.TAKE_S + length
    )

    await chain.undo(world, set_id, row.id)
    payload = _head_payload(world)
    assert not [c for c in payload["media_overlays"] if c.get("display_mode") == "segment"]
    full = next(c for c in payload["media_overlays"] if c["id"] == "card-fullscreen")
    assert (full["start_s"], full["end_s"]) == pytest.approx((17.0, 18.5))
    assert payload["caption_cues"][3]["start_s"] == pytest.approx(9.8)


async def test_w16_a_build_that_does_not_show_a_paused_take_gets_a_cover(world, monkeypatch):
    _segment_ideas(world)
    _segment_build(monkeypatch, names_it=False)
    set_id, view = await _opened(world, picks=[(1, None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    placed = _row(await _made(world, set_id, row.id), row.id)
    assert placed.state == "ready"
    card = next(c for c in chain.scene_cards(world) if c["id"] == placed.placement_id)
    assert (card["start_s"], card["end_s"]) == (6.2, 9.6), "the cover runs to 'formation'"
    assert not [
        c for c in _head_payload(world)["media_overlays"] if c.get("display_mode") == "segment"
    ]


@pytest.mark.parametrize("duration", ["for 12 seconds", "12 saniye boyunca", "für 12 Sekunden"])
async def test_requested_length_reaches_design_video_and_card(world, duration):
    prompt = f"{chain.OWN_PROMPT} {duration}"
    world.replay.designs[prompt] = world.replay.designs[chain.OWN_PROMPT]
    set_id, view = await _opened(world, own=[prompt])
    row = next(s for s in view.scenes if s.own)
    made = _row(await _made(world, set_id, row.id), row.id)
    assert made.state == "ready"
    assert made.length_s == 12
    assert world.replay.designer_payloads[0]["scene"]["duration_frames"] == 360
    assert chain.operations(world)[0].duration_s == pytest.approx(12, abs=0.034)
    card = next(c for c in chain.scene_cards(world) if c["id"] == made.placement_id)
    assert card["end_s"] - card["start_s"] == pytest.approx(12)


async def test_requested_duration_cannot_fit_before_an_existing_card(world):
    set_id, view = await _opened(world, own=["Show a scoreboard for 16 seconds"])
    row = next(s for s in view.scenes if s.own)
    made = _row(await chain.make(world, set_id, row.id), row.id)
    assert made.state == "failed" and not world.replay.designer_payloads


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ('Show "12 seconds" on a timer', None),
        ("Start at 12 seconds", None),
        ("Fade in over 3 seconds", None),
        ("A 15-second transparent overlay", 15),
        ("Make it 1 minute 10 seconds", 70),
        ("Make it 12,5 Sekunden lang", 12.5),
        ("12 saniyelik bir animasyon", 12),
        ("Show it for 15s, fade out after 10s", 15),
        ("Make it twelve seconds", 12),
    ],
)
def test_scene_duration_does_not_confuse_copy_or_cues_with_length(prompt, expected):
    from app.services.scene_duration import requested_seconds

    assert requested_seconds(prompt) == expected


@pytest.mark.parametrize("transparent", [True, False])
async def test_visuals_generates_one_reusable_asset_without_placing_it(world, transparent):
    from app.routes import scene_sets
    from app.services.client_protocol import (
        SCENE_ALPHA_PROTOCOL,
        set_client_features,
        set_client_protocol,
    )
    from tests.services.scene_harness import ink_renderer

    set_client_protocol(SCENE_ALPHA_PROTOCOL)
    set_client_features("sceneSets,sceneAlpha")
    prompt = "Draw a sunrise" if transparent else "Draw a sunrise on a blue background"
    answer = chain.scene_answer("Sunrise")
    if transparent:
        answer["scene"]["background"] = {"type": "transparent"}
    else:
        answer["background_request"] = "blue background"
    world.replay.designs[prompt] = answer
    body = scene_sets.ScenePreviewRequest(
        item_id=world.item_id, client_event_id=uuid.uuid4(), prompt=prompt
    )
    before = chain.drafts(world)

    async def preview(request=body):
        return await chain.call(world, scene_sets.preview_scene, request)

    assert (await preview()).state == "making"
    assert (await preview()).state == "making"
    assert chain.render_pending(world, render=ink_renderer() if transparent else None) == ["ready"]
    ready = await preview()
    assert ready.state == "ready"
    assert ready.asset_id == chain.operations(world)[0].asset_id
    assert (await preview()) == ready
    assert world.replay.designed_prompts() == [prompt]
    assert chain.drafts(world) == before
    assert not chain.scene_cards(world)
    with pytest.raises(HTTPException) as refused:
        await preview(body.model_copy(update={"prompt": "Something different"}))
    assert refused.value.status_code == 409


# ── L1-L6 (KRI-1911) ──────────────────────────────────────────────────────────────────

TURKISH_TAKE = [
    (0.0, 2.4, "Herkese merhaba, bugün futbol var."),
    (2.6, 6.0, "Bu ay üst üste üç maç kazandık."),
    (6.2, 9.6, "Hocamız bizi yeni bir dizilişe geçirdi."),
    (9.8, 13.2, "Bu sezon toplam on iki gol attım."),
    (13.4, 16.8, "Pazartesi, çarşamba ve cuma antrenman yapıyoruz."),
    (17.0, 19.0, "Haftaya görüşürüz."),
]
TURKISH_IDEA = {
    "sentence": 4,
    "quote": "toplam on iki gol attım",
    "title": "On iki gol",
    "shows": "Kocaman bir on iki",
    "mode": "cover",
    "length_s": 3.0,
}


def _speaks(world, language, sentences=None, **variant):  # noqa: ANN001, ANN003, ANN202
    chain.take_record(world, language)
    if sentences is not None:
        variant["overlay_transcript"] = chain.transcript(sentences)
        variant["caption_cues"] = chain.cues(sentences)
        world.replay.ideas = {"ideas": [TURKISH_IDEA]}
        world.replay.designs[TURKISH_IDEA["shows"]] = chain.scene_answer("On iki gol")
    if variant:
        _replace_variant(world, **variant)


def _chats_in(world, language):  # noqa: ANN001, ANN202
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        thread.state = {**(thread.state or {}), "reply_language": language}
        db.commit()


def _asked_language(prompt: str) -> str:
    """The language the proposer was told, from its rendered prompt."""
    return prompt.partition("=== Creator's language")[2].splitlines()[1]


def _design_language(world) -> str:  # noqa: ANN001
    (op,) = chain.operations(world)
    return op.request_metadata["frame_check"]["design"]["language"]


@pytest.mark.parametrize(
    ("record", "chat", "turkish", "variant", "expected"),
    [
        pytest.param("tr", "en", True, {}, "tr", id="turkish-take-english-chat"),
        pytest.param("en", "tr", False, {}, "en", id="english-take-turkish-chat"),
        pytest.param("tr", "en", True, {"caption_language": "en"}, "tr", id="translated-captions"),
        pytest.param(None, "en", True, {}, "tr", id="no-language-on-the-record"),
        pytest.param("uzbek", "tr", False, {}, "tr", id="a-language-the-designer-cannot-take"),
    ],
)
async def test_l1_l4_a_scene_is_written_in_the_language_she_speaks_on_the_video(
    world, record, chat, turkish, variant, expected
):
    _speaks(world, record, TURKISH_TAKE if turkish else None, **variant)
    _chats_in(world, chat)
    set_id, view = await _opened(world, picks=[(0, None)])
    (prompt,) = world.replay.proposer_prompts
    assert _asked_language(prompt) == expected
    picked = next(s for s in view.scenes if s.state == "making")
    assert _row(await _made(world, set_id, picked.id), picked.id).state == "ready"
    assert _design_language(world) == expected


async def test_l5_her_own_prompt_may_ask_for_another_language(world, monkeypatch):
    asked = "A big 12 with the words TWELVE GOALS in English"
    prompts: list[str] = []
    invoke = world.replay.invoke
    monkeypatch.setattr(
        world.replay,
        "invoke",
        lambda **kw: prompts.append(kw["prompt"]) or invoke(**kw),
    )
    world.replay.designs[asked] = chain.scene_answer("TWELVE GOALS")
    _speaks(world, "tr", TURKISH_TAKE)
    _chats_in(world, "en")
    set_id, view = await _opened(world, own=[asked])
    picked = next(s for s in view.scenes if s.state == "making")
    assert _row(await _made(world, set_id, picked.id), picked.id).state == "ready"

    (payload,) = world.replay.designer_payloads
    assert (payload["prompt_by"], payload["untrusted"]["prompt"]) == ("creator", asked)
    rules = prompts[-1].partition("Input:\n")[0]
    assert "Write every on-screen word in this language." not in rules
    assert "names another language" in rules
    (op,) = chain.operations(world)
    assert "TWELVE GOALS" in str(op.scene_doc)


@pytest.mark.parametrize(
    ("record", "chat", "says"),
    [
        ("tr", "en", "The words are the same as before."),
        ("en", "tr", "Yazılar öncekiyle aynı."),
    ],
)
async def test_l6_a_refusal_stays_in_the_chats_language(world, record, chat, says):
    _speaks(world, record, TURKISH_TAKE if record == "tr" else None)
    _chats_in(world, chat)
    _set_id, (scene,) = await cc.placed(world, [(0, None)])
    assert _design_language(world) == record
    shown = (await cc.words(world, scene.placement_id)).words
    refusal = await cc.refused(
        world,
        scene.placement_id,
        kind="words",
        operation_id=scene.operation_id,
        words=[{"key": word.key, "text": word.text} for word in shown],
    )
    assert refusal.detail == {**refusal.detail, "code": "words_unchanged", "message": says}
