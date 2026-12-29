"""KRI-1732: the frame check on the scene set's make path, through the real routes on real Postgres.

The failure list is K1 to K14 in ``app/services/scene_set_backend.py``'s docstring; each test names
its rows. The proposer and designer are the real agents with the provider replayed, the scene
operation, render task, frame check and draft are real. The renderer is the FFmpeg ink stand-in
(``scene_harness.ink_renderer``: each text of the document drawn as bars of its colour in its
box), so the pixel reading runs on real decoded frames; a ``blank`` render leaves the texts out.
The paid look runs through the real bounded transport with the provider replayed (hand-written
replies, not recorded model output) and the ledger replaced by a recorder.
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.agents import _openai_vision as vision
from app.agents._runtime import CostControlUnavailableError
from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import GeneratedMediaOperation, Job, PlanItemAsset
from app.services import ai_cost_control as costs
from app.services import bounded_media_review as bmr
from app.services import generated_scenes
from app.services.client_protocol import clear_request_context
from app.services.generated_scenes import SceneRequest, request_scene, scenes_left_today
from app.services.scene_set_open import open_server_set
from app.tasks.scene_render import run_scene_render
from tests.kria import scene_change_chain as cc
from tests.kria import scene_frames_chain
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import ink_renderer, require_test_database

require_test_database()

PASS = json.dumps({"schema_version": 1, "readable": True, "matches_idea": True, "problems": []})
OFF_IDEA = json.dumps(
    {
        "schema_version": 1,
        "readable": True,
        "matches_idea": False,
        "problems": [{"code": "off_idea", "frame_id": "f2", "text_id": None}],
    }
)


class Vision:
    """The vision provider, replayed: one reply per look, every look kept."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def invoke_images(self, prompt, frames, schema, *, timeout_s, schema_name):  # noqa: ANN001, ANN201
        self.prompts.append(prompt)
        assert len(self.prompts) <= len(self.replies), "an unplanned paid look"
        return vision.VisionResult(
            raw_text=self.replies[len(self.prompts) - 1],
            response_id=f"resp_{len(self.prompts)}",
            status="completed",
            usage=vision.VisionUsage(input_tokens=2400, output_tokens=120),
            model_used=vision.VISION_MODEL,
        )


def _redesigned(answer: dict) -> dict:
    """The designer's answer to a remake: the same words on another background."""
    scene = {**answer["scene"], "background": {"type": "solid", "color": "#101820"}}
    return {**answer, "scene": scene}


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    built.replay.remakes = {prompt: _redesigned(a) for prompt, a in chain.DESIGNS.items()}
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


class Ledger:
    """Stands in for the cost ledger for the frame check's own capability and records what it
    reserved; every other paid call (the designer, the proposer) goes to the real ledger code.
    ``refuse`` makes the next look's reserve raise like a dead ledger."""

    def __init__(self, monkeypatch) -> None:  # noqa: ANN001
        self.reserved: list[costs.PaidCallRequest] = []
        self.refuse: Exception | None = None
        self._ours: set[uuid.UUID] = set()
        real = {
            name: getattr(costs, name)
            for name in (
                "reserve_paid_call",
                "mark_paid_call_started",
                "release_paid_call",
                "mark_paid_call_unknown",
                "settle_paid_call",
            )
        }

        def reserve(request):  # noqa: ANN001, ANN202
            if request.capability != "scene_frame_check":
                return real["reserve_paid_call"](request)
            if self.refuse is not None:
                raise self.refuse
            self.reserved.append(request)
            receipt = costs.ReservationReceipt(
                id=uuid.uuid4(),
                environment="test",
                usage_purpose="customer",
                feature=request.feature,
                requested_model=request.model,
                estimated_cost_usd=request.estimated_cost_usd,
            )
            self._ours.add(receipt.id)
            return receipt

        def ours(name, done=None):  # noqa: ANN001, ANN202
            def call(receipt, *args):  # noqa: ANN001, ANN002, ANN202
                if receipt is not None and receipt.id in self._ours:
                    return done
                return real[name](receipt, *args)

            return call

        monkeypatch.setattr(costs, "reserve_paid_call", reserve)
        for name in ("mark_paid_call_started", "release_paid_call", "mark_paid_call_unknown"):
            monkeypatch.setattr(costs, name, ours(name))
        monkeypatch.setattr(costs, "settle_paid_call", ours("settle_paid_call", 0.02))


@pytest.fixture
def ledger(monkeypatch):  # noqa: ANN001, ANN201
    return Ledger(monkeypatch)


def _paid_looks(monkeypatch, *replies: str) -> Vision:  # noqa: ANN001
    provider = Vision(*replies)
    monkeypatch.setattr(settings, "ai_openai_scene_frame_check_budget_usd", 1.0)
    monkeypatch.setattr(bmr, "OpenAIVisionClient", lambda: provider)
    return provider


async def _picked(world, idea=0, prompt=None):  # noqa: ANN001, ANN202
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    view = await chain.pick(world, set_id, picks=[(uuid.UUID(ideas[idea].id), prompt)])
    (row,) = (s for s in view.scenes if s.state == "making")
    return set_id, row.id


async def _settled(world, set_id, row_id, render):  # noqa: ANN001, ANN202
    """The phone polls the make route and the worker renders what is pending, until it settles."""
    for _ in range(8):
        row = cc.row(await chain.make(world, set_id, row_id), row_id)
        if row.state != "making":
            return row
        chain.render_pending(world, render=render)
    raise AssertionError("the make never settled")


def _frames(op):  # noqa: ANN001, ANN202
    return op.request_metadata.get("frames") or {}


def _scene_assets(world) -> list[PlanItemAsset]:  # noqa: ANN001
    with sync_session() as db:
        return list(
            db.scalars(
                select(PlanItemAsset).where(
                    PlanItemAsset.plan_item_id == world.item_id,
                    PlanItemAsset.analysis["source"].astext == "generated_scene",
                )
            ).all()
        )


def _trace(world) -> list[tuple[str, str]]:  # noqa: ANN001
    with sync_session() as db:
        events = db.get(Job, world.job_id).pipeline_trace or []
    return [(e["stage"], e["event"]) for e in events if e["stage"] == "scene_frame_check"]


# ── the replay chain ─────────────────────────────────────────────────────────────


async def test_the_chain(world):
    """The done-when of ``kri1732_scene_frames`` (the same run as ``make kria-replay``)."""
    report = await scene_frames_chain.run_done_when(world)
    failed = [c for c in report["checks"] if not c["ok"]]
    assert report["verdict"] == "VERIFIED", failed
    assert len(report["checks"]) == 8


# ── K1 ─────────────────────────────────────────────────────────────────────────────


async def test_k1_a_render_whose_pixels_fail_is_remade_once_and_never_reaches_visuals(world):
    set_id, row_id = await _picked(world)
    render = ink_renderer("blank")

    row = await _settled(world, set_id, row_id, render)

    assert (row.state, row.frames) == ("ready", "remade")
    assert "text_missing" in row.frames_codes
    first, remake = chain.operations(world)
    assert (first.state, first.failure_code, first.asset_id) == (
        "failed",
        "scene_frames_failed",
        None,
    )
    assert _frames(first)["stage"] == "first" and _frames(remake)["stage"] == "remake"
    assert row.operation_id == str(remake.id), "the row names the scene the card shows"
    assert [a.id for a in _scene_assets(world)] == [remake.asset_id], "only the remake is a Visual"
    (card,) = chain.scene_cards(world)
    assert card["src_gcs_path"] == remake.output_path
    designs = world.replay.designer_payloads
    assert len(designs) == 2 and "repair" not in designs[0]
    repair = designs[1]["repair"]
    assert {i["code"] for i in repair["issues"]} >= {"text_missing"}
    assert repair["previous"]["scene"] == first.scene_doc, "the designer sees what failed"
    assert render.modes == ["blank", "ok"]
    assert ("scene_frame_check", "fail") in _trace(world)
    assert ("scene_frame_check", "remake") in _trace(world), "admin job-debug sees the remake"


# ── K2, K11 ────────────────────────────────────────────────────────────────────────


async def test_k2_k11_a_remake_that_fails_too_falls_back_to_her_words(world, monkeypatch, ledger):
    vision_ = _paid_looks(monkeypatch)
    ideas = [{**idea, "length_s": 1.0} for idea in chain.IDEAS["ideas"]]
    ideas[0]["quote"] = "We won 3"
    world.replay.ideas = {"ideas": ideas}
    # A short quote and a one-second length make the shortest scene, 60 frames; the design
    # cites what it says.
    prompt = chain.IDEAS["ideas"][0]["shows"]
    answer = chain.scene_answer("3 wins", facts=[chain.cite("3", "passage", "We won 3")])
    world.replay.designs[prompt], world.replay.remakes[prompt] = answer, _redesigned(answer)
    set_id, row_id = await _picked(world)

    row = await _settled(world, set_id, row_id, ink_renderer("blank", "blank"))

    assert (row.state, row.frames) == ("ready", "fallback")
    first, remake, fallback = chain.operations(world)
    assert fallback.scene_doc["duration_frames"] == 60, "the shortest scene, 2 s"
    shown = " ".join(n["text"] for n in fallback.scene_doc["nodes"] if n["type"] == "text")
    assert shown.startswith("We won 3 games"), "her own words, as she says them"
    record = _frames(fallback)
    assert (record["status"], record["reason"], record["look"]) == ("pass", "pixels_only", None)
    assert len(world.replay.designer_payloads) == 2, "two designs, never a third"
    assert vision_.prompts == [] and ledger.reserved == [], "blank frames never pay for a look"
    assert [a.id for a in _scene_assets(world)] == [fallback.asset_id]


# ── K3 ─────────────────────────────────────────────────────────────────────────────


async def test_k3_a_fallback_whose_pixels_fail_never_reaches_her(world):
    set_id, row_id = await _picked(world)

    row = await _settled(world, set_id, row_id, ink_renderer("blank", "blank", "blank"))

    assert (row.state, row.error_code, row.retryable) == ("failed", "scene_frames_failed", True)
    assert row.frames is None and "text_missing" in row.frames_codes
    assert [op.failure_code for op in chain.operations(world)] == ["scene_frames_failed"] * 3
    assert _scene_assets(world) == [] and chain.scene_cards(world) == []

    retried = cc.row(await chain.make(world, set_id, row_id), row_id)
    assert retried.state == "making", "a retry is a new attempt"


# ── K4, K14 ────────────────────────────────────────────────────────────────────────


async def test_k4_with_the_budget_at_zero_the_scene_is_placed_unchecked(world, ledger):
    assert settings.ai_openai_scene_frame_check_budget_usd == 0, "the shipped default"
    set_id, row_id = await _picked(world)

    row = await _settled(world, set_id, row_id, ink_renderer())

    assert (row.state, row.frames, row.frames_codes) == ("ready", "unchecked", ["budget_off"])
    (op,) = chain.operations(world)
    assert _frames(op)["status"] == "unchecked" and ledger.reserved == []


async def test_k14_a_scene_requested_without_a_frame_check_is_admitted_as_before(world):
    body = SceneRequest(
        client_event_id=uuid.uuid4(), prompt="A scene", scene=chain.scene_answer("Hi")["scene"]
    )
    with sync_session() as db:
        op = request_scene(db, owner_id=world.user_id, item_id=world.item_id, body=body)
    assert run_scene_render(op.id, render=ink_renderer("blank")) == "ready"
    (made,) = chain.operations(world)
    assert "frames" not in made.request_metadata


# ── K5 ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [("ledger_down", "ledger_unavailable"), ("bad_reply", "invalid_reply")],
)
async def test_k5_a_look_that_cannot_be_judged_keeps_the_scene_unchecked(
    world, monkeypatch, ledger, trouble, reason
):
    _paid_looks(monkeypatch, '{"readable": "maybe"}')
    if trouble == "ledger_down":
        ledger.refuse = CostControlUnavailableError("ledger down")
    set_id, row_id = await _picked(world)

    row = await _settled(world, set_id, row_id, ink_renderer())

    assert (row.state, row.frames, row.frames_codes) == ("ready", "unchecked", [reason])
    assert len(chain.operations(world)) == 1 and len(world.replay.designer_payloads) == 1


# ── K6, K12 ────────────────────────────────────────────────────────────────────────


async def test_k6_k12_the_model_says_off_idea_while_the_pixels_pass(world, monkeypatch, ledger):
    looks = _paid_looks(monkeypatch, OFF_IDEA, PASS)
    chain.take_record(world, "tr")  # KRI-1911: she speaks Turkish on the video; the chat is not
    set_id, row_id = await _picked(world)

    row = await _settled(world, set_id, row_id, ink_renderer())

    assert (row.state, row.frames, row.frames_codes) == ("ready", "remade", ["off_idea"])
    first, remake = chain.operations(world)
    assert (_frames(first)["look"], _frames(remake)["look"]) == (1, 2)
    assert _frames(remake)["status"] == "pass"
    keys = [r.idempotency_key for r in ledger.reserved]
    assert len(keys) == 2 and keys[0].split(":")[1:3] == [str(first.id), "1"]
    assert keys[1].split(":")[1:3] == [str(remake.id), "2"]
    assert all("The creator speaks tr" in prompt for prompt in looks.prompts)
    assert first.request_metadata["frame_check"]["language"] == "tr"


# ── K7 ─────────────────────────────────────────────────────────────────────────────


class WorkerDied(BaseException):
    """The worker process ended mid-task: no handler in the task sees it."""


async def test_k7_a_redelivered_render_reuses_its_look(world, monkeypatch, ledger):
    looks = _paid_looks(monkeypatch, PASS)
    set_id, row_id = await _picked(world)
    await chain.make(world, set_id, row_id)
    (op,) = chain.operations(world)
    real_store = generated_scenes.store_scene_video

    def die(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        raise WorkerDied

    monkeypatch.setattr(generated_scenes, "store_scene_video", die)
    with pytest.raises(WorkerDied):
        run_scene_render(op.id, render=ink_renderer())
    (op,) = chain.operations(world)
    assert (op.state, _frames(op)["status"]) == ("rendering", "pass"), "the look was kept first"
    with sync_session() as db:
        db.execute(
            update(GeneratedMediaOperation)
            .where(GeneratedMediaOperation.id == op.id)
            .values(updated_at=func.now() - generated_scenes.CLAIM_LEASE - timedelta(seconds=5))
        )
        db.commit()
    monkeypatch.setattr(generated_scenes, "store_scene_video", real_store)

    assert run_scene_render(op.id, render=ink_renderer()) == "ready"
    assert len(looks.prompts) == 1 and len(ledger.reserved) == 1, "one paid look"
    row = cc.row(await chain.make(world, set_id, row_id), row_id)
    assert (row.state, row.frames) == ("ready", "pass")


# ── K8 ─────────────────────────────────────────────────────────────────────────────


async def test_k8_a_poll_while_the_remake_is_designed_waits_for_it(world):
    set_id, row_id = await _picked(world)
    await chain.make(world, set_id, row_id)
    chain.render_pending(world, render=ink_renderer("blank"))
    entered, release = threading.Event(), threading.Event()

    def hold(payload):  # noqa: ANN001, ANN202
        if "repair" in payload:
            entered.set()
            assert release.wait(10), "the test never released the remake"

    world.replay.on_design = hold
    remaking = asyncio.create_task(chain.make(world, set_id, row_id))
    while not entered.is_set():
        await asyncio.sleep(0.01)
    repeat = cc.row(await chain.make(world, set_id, row_id), row_id)
    assert repeat.state == "making"
    release.set()
    await remaking
    assert len(world.replay.designer_payloads) == 2 and len(chain.operations(world)) == 2


# ── K9 ─────────────────────────────────────────────────────────────────────────────


async def test_k9_remakes_and_fallbacks_do_not_count_against_the_daily_limit(world, monkeypatch):
    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 1)
    set_id, row_id = await _picked(world)

    row = await _settled(world, set_id, row_id, ink_renderer("blank", "blank"))

    assert (row.state, row.frames) == ("ready", "fallback")
    assert len(chain.operations(world)) == 3
    with sync_session() as db:
        assert not scenes_left_today(db, world.user_id), "the scene she started counts once"
    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 2)
    with sync_session() as db:
        assert scenes_left_today(db, world.user_id)


# ── K10 ────────────────────────────────────────────────────────────────────────────


async def test_k10_a_change_is_remade_and_the_card_keeps_the_scene_until_then(world):
    _, (first, _) = await cc.placed(world)
    before = cc.card(world, first.placement_id)["src_gcs_path"]
    change_id = uuid.uuid4()
    await cc.change(
        world, first.placement_id, change_id, kind="again", operation_id=first.operation_id
    )
    chain.render_pending(world, render=ink_renderer("blank"))
    view = await cc.change(world, first.placement_id, change_id)
    assert cc.card(world, first.placement_id)["src_gcs_path"] == before, "still the earlier scene"
    assert cc.by_card(view, first.placement_id).change.state == "making"
    chain.render_pending(world, render=ink_renderer())
    view = await cc.change(world, first.placement_id, change_id)

    row = cc.by_card(view, first.placement_id)
    assert (row.change.state, row.frames, row.frames_codes[:1]) == (
        "ready",
        "remade",
        ["empty_frame"],
    )
    remade = cc.operation(row.operation_id)
    assert cc.card(world, first.placement_id)["src_gcs_path"] == remade.output_path
    undone = cc.by_card(
        await cc.undo_change(world, first.placement_id, change_id), first.placement_id
    )
    assert (undone.operation_id, undone.frames) == (first.operation_id, first.frames)


async def test_c21_a_try_again_remade_after_its_frame_check_is_still_told_the_earlier_scene(world):
    """KRI-1713 C21: the remake answers the same Try again, so it must still move away from the
    scene she asked to replace, besides repairing the render that failed."""
    _, (first, _) = await cc.placed(world)
    designs = len(world.replay.designer_payloads)
    change_id = uuid.uuid4()
    await cc.change(
        world, first.placement_id, change_id, kind="again", operation_id=first.operation_id
    )
    chain.render_pending(world, render=ink_renderer("blank"))
    await cc.change(world, first.placement_id, change_id)
    again, remake = world.replay.designer_payloads[designs:]
    assert "repair" not in again and "repair" in remake
    assert again["try_again"]["earlier"] == {"background": "solid", "kinds": ["text"]}
    assert remake["try_again"] == again["try_again"]
    assert remake["untrusted"]["earlier_words"] == cc.shown(first.operation_id)
    chain.render_pending(world, render=ink_renderer())
    row = cc.by_card(await cc.change(world, first.placement_id, change_id), first.placement_id)
    assert (row.change.state, row.frames) == ("ready", "remade")


async def test_k10_an_edit_words_render_that_fails_its_pixels_fails_the_change(world):
    _, (first, _) = await cc.placed(world)
    before = cc.card(world, first.placement_id)["src_gcs_path"]
    designs = len(world.replay.designer_payloads)
    change_id = uuid.uuid4()
    body = {
        "kind": "words",
        "operation_id": first.operation_id,
        "words": [{"key": "nodes.0.text", "text": "3 wins"}],
    }
    await cc.change(world, first.placement_id, change_id, **body)
    chain.render_pending(world, render=ink_renderer("blank"))
    view = await cc.change(world, first.placement_id, change_id)

    row = cc.by_card(view, first.placement_id)
    assert (row.change.state, row.change.error_code) == ("failed", "scene_frames_failed")
    assert row.operation_id == first.operation_id and row.frames == first.frames
    assert cc.card(world, first.placement_id)["src_gcs_path"] == before
    assert len(world.replay.designer_payloads) == designs, "no designer for her own words"


# ── K13 ────────────────────────────────────────────────────────────────────────────


async def test_k13_a_fallback_the_designer_already_drew_is_not_rendered_again(world):
    # Kria's own line invents a figure: the designer is refused twice and falls back (W3).
    set_id, row_id = await _picked(world, idea=2)
    render = ink_renderer("blank", "blank")

    row = await _settled(world, set_id, row_id, render)

    assert (row.state, row.error_code) == ("failed", "scene_frames_failed")
    assert len(render.modes) == 1, "the remake and the fallback are the document that failed"
    assert len(chain.operations(world)) == 1


async def test_k13_a_remake_identical_to_the_failed_render_goes_straight_to_the_fallback(world):
    world.replay.remakes = {}  # the designer answers the remake as it answered the first time
    set_id, row_id = await _picked(world)
    render = ink_renderer("blank")

    row = await _settled(world, set_id, row_id, render)

    assert (row.state, row.frames) == ("ready", "fallback")
    first, fallback = chain.operations(world)
    assert _frames(fallback)["stage"] == "fallback"
    assert render.modes == ["blank", "ok"], "the identical remake is never rendered"
    assert len(world.replay.designer_payloads) == 2
    again = cc.row(await chain.make(world, set_id, row_id), row_id)
    assert (again.state, len(world.replay.designer_payloads)) == ("ready", 2), "a poll pays nothing"


async def test_a_time_limit_during_the_look_is_a_render_timeout_not_unchecked(world, monkeypatch):
    from billiard.exceptions import SoftTimeLimitExceeded

    from app.services import scene_frame_check

    set_id, row_id = await _picked(world)
    await chain.make(world, set_id, row_id)
    (op,) = chain.operations(world)

    def out_of_time(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(scene_frame_check, "frames_from_video", out_of_time)
    assert run_scene_render(op.id, render=ink_renderer()) == "failed"
    (op,) = chain.operations(world)
    assert (op.failure_code, op.asset_id) == ("scene_render_timeout", None)
