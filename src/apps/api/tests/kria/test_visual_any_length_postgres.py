"""Shots and videos of any length and type (rows N1 to N9 and T1 to T3 of
docs/pipelines/visual-asks.md, written before the code). The copilot's answers are HAND-WRITTEN and
fal is the fake one, which sends back what it got with its colors turned round."""

# ruff: noqa: F811 - the fixtures come from the suites of the intro and the asks
from __future__ import annotations

import asyncio
import copy
import uuid
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from sqlalchemy import func, select

from app import storage
from app.agents._schemas.visual_block import (
    coerce_visual_blocks,
    is_shot_version,
    validate_visual_blocks,
)
from app.config import settings
from app.database import sync_session
from app.models import GeneratedMediaOperation, Job, PlanItemAsset
from app.pipeline import boundary_pictures
from app.services import kria_editor_ops, shot_pieces, visual_asks
from app.services.generated_media_consent import (
    FOOTAGE_CONSENT_VERSION,
    LONG_FOOTAGE_CONSENT_VERSION,
)
from tests.fixtures import transition_clips as drawn
from tests.kria import cutaway_chat_chain as chain
from tests.kria import effect_group_chain as phone
from tests.kria.test_illustrated_intro_postgres import _world as shaped_world
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    footage,
    hers,
    ok,
    pin,
    refused,
    save,
    slots,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import (  # noqa: F401 - fixtures
    PLANE,
    SNOW,
    asked,
    call,
    chat,
    consent,
    generated,
    tap,
)
from tests.kria.test_visual_asks_postgres import world as asks_world  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(240)
FILM_S = 30


@cache
def film() -> bytes:
    """Thirty seconds in which every frame has its own grey: frame ``n`` is ``30 + n * 0.2``."""
    return drawn.encode(
        [np.full((480, 272, 3), round(30 + n * 0.2), np.uint8) for n in range(FILM_S * 30)], 30
    )


def second(grey: float) -> float:
    """Which second of the film a grey is."""
    return (grey - 30) / 0.2 / 30


@pytest.fixture
def world(asks_world, monkeypatch):  # noqa: ANN001, ANN201
    world = asks_world
    world.features += ",longClipEdits"
    consent(world, LONG_FOOTAGE_CONSENT_VERSION)
    monkeypatch.setattr(settings, "ai_manual_qa_max_cost_usd", 50.0)
    world.fake._media, world.proxy = None, film()
    world.orders, world.deleted = [], []
    monkeypatch.setattr(
        shot_pieces, "enqueue_piece", lambda *order: world.orders.append(("piece", order))
    )
    monkeypatch.setattr(
        shot_pieces, "enqueue_join", lambda *order: world.orders.append(("join", order))
    )

    def delete(prefix: str, **_options: Any) -> Any:
        world.deleted.append(prefix)
        return storage.PrefixDeletionResult("verified_empty")

    monkeypatch.setattr(storage, "delete_prefix_verified", delete)
    return world


def long_shot(world: Any, length_s: float = 8.0) -> None:
    """Two parts: the suite's limit of $1 a request pays for five seconds."""
    pin(
        world,
        durations=(2.0, length_s, 2.0),
        source_starts=(1.0, 2.0, 1.0),
        clip_lengths=(FILM_S,) * 3,
    )


def work(world: Any) -> list[str]:
    """What the workers do until nothing waits."""
    done = []
    while world.orders or world.queue:
        world.work()
        orders, world.orders[:] = list(world.orders), []
        for kind, (owner, item, ask_id, *rest) in orders:
            ids = (uuid.UUID(str(owner)), uuid.UUID(str(item)), uuid.UUID(str(ask_id)))
            done.append(
                (visual_asks.make_piece if kind == "piece" else visual_asks.join)(*ids, *rest)
            )
    phone.posters(world)
    return done


def finish(world: Any, ask_id: str) -> dict[str, Any]:
    work(world)
    return ok(call(world, ask_id))


def greys(world: Any, clip: Any, at: list[float], tmp_path: Path) -> list[float]:
    """The mean grey of the finished clip at these of its seconds, with its colors turned back."""
    with sync_session() as db:
        path = db.scalar(
            select(PlanItemAsset.gcs_path).where(
                PlanItemAsset.plan_item_id == world.edit.item_id,
                PlanItemAsset.analysis["cutaway"].astext == "true",
            )
        )
    local = tmp_path / "joined.mp4"
    storage.download_generation_to_file(
        path, str(local), generation=world.store.metadata(path).generation
    )
    # Measured: a grey turned round and read back is 2.3 lower than it was.
    return [257.3 - float(frame.mean()) for frame in boundary_pictures.read_frames(local, at)]


def test_n1_a_long_shot_is_changed_from_its_first_second_to_its_last(
    world, chat, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "ai_fal_max_request_usd", 3.0)
    long_shot(world, 20.0)
    turn = chat(SNOW)
    assert "first" not in turn["reply"]
    asyncio.run(chain.run_enqueued(chat.rig))
    ask_id = chain.events(world, "visual_offer")[-1].payload["ask_id"]
    shown = ok(call(world, ask_id))
    assert (shown["covers_s"], shown["seconds"], shown["estimate_usd"]) == (20.0, 21, "4.20")
    assert ok(tap(world, ask_id))["state"] == "making"
    assert world.fake.submits == []  # cutting twenty seconds is not work for her tap
    done = work(world)
    assert sorted(done) == ["joined", "made", "made", "waits"]
    with sync_session() as db:  # N6, N8
        visuals = db.scalar(
            select(func.count()).where(
                PlanItemAsset.plan_item_id == world.edit.item_id,
                PlanItemAsset.analysis["cutaway"].astext == "true",
            )
        )
    assert visuals == 1 and len(world.deleted) == 2
    assert ok(call(world, ask_id))["state"] == "placed"
    [clip] = generated(save(world))
    assert (clip.timeline_start, clip.source_start) == (2.0, 0.0)
    assert clip.source_duration == pytest.approx(20.0, abs=1e-3)
    # Her footage starts at second 2. The seam is at 10.6 to 11 s.
    at = [0.5, 5.0, 10.0, 10.8, 11.5, 15.0, 19.5]
    shown = [round(second(grey) - 2, 2) for grey in greys(world, clip, at, tmp_path)]
    assert shown == pytest.approx(at, abs=0.35)


def test_n2_the_long_notice_is_asked_for_again_before_each_part(world, chat, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_max_request_usd", 3.0)
    long_shot(world, 20.0)
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id))
    consent(world, FOOTAGE_CONSENT_VERSION)  # as after a newer acceptance was taken back
    assert set(work(world)) == {"refused", "skipped"}
    assert world.fake.submits == [] and world.fake.seen("upload") == 0
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["seconds"]) == ("failed", 5)


def test_n3_two_taps_and_a_message_that_comes_twice_buy_each_part_once(world, chat):
    long_shot(world)
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id)), ok(tap(world, ask_id, "9.00"))
    assert len(world.orders) == 2
    world.orders *= 2
    done = work(world)
    assert done.count("made") == 2 and done.count("joined") == 1
    assert len(world.fake.submits) == 2
    ok(tap(world, ask_id, "9.00"))
    assert world.orders == []


def test_n4_only_the_part_that_failed_is_bought_again(world, chat):
    long_shot(world)
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id))
    first, second_part = world.orders
    world.orders[:] = [first]
    work(world)
    world.orders[:] = [second_part]
    world.fake.fail_with = "provider_error"
    assert finish(world, ask_id)["state"] == "failed"
    world.fake.fail_with = None
    ok(tap(world, ask_id))
    assert len(world.orders) == 1
    assert finish(world, ask_id)["state"] == "placed"
    assert len(world.fake.submits) == 3


def test_n5_a_lost_message_is_sent_again_then_given_up(world, chat, monkeypatch):
    long_shot(world)
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id))
    world.orders.clear()
    assert ok(call(world, ask_id))["state"] == "making" and world.orders == []

    class Later(datetime):
        by = timedelta()

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return datetime.now(tz) + cls.by

    monkeypatch.setattr(visual_asks, "datetime", Later)
    for _ in range(2):
        Later.by += timedelta(minutes=5)
        assert ok(call(world, ask_id))["state"] == "making"
        assert len(world.orders) == 2
        world.orders.clear()
    Later.by += timedelta(minutes=5)
    ok(call(world, ask_id))
    gone = ok(call(world, ask_id))
    assert gone["state"] == "failed" and gone["message"] and world.orders == []
    ok(tap(world, ask_id))
    assert finish(world, ask_id)["state"] == "placed"


def test_n7_joining_waits_for_the_part_that_is_made_again(world, chat):
    long_shot(world)
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id))
    first, second_part = world.orders
    world.orders[:] = [first]
    world.work()
    visual_asks.make_piece(*(uuid.UUID(str(i)) for i in first[1][:3]), *first[1][3:])
    world.orders.clear()
    world.work()
    with sync_session() as db:  # the look found a fault in it
        [take] = db.scalars(
            select(GeneratedMediaOperation).where(
                GeneratedMediaOperation.plan_item_id == world.edit.item_id
            )
        )
        note = {"verdict": "bad", "faults": ["changed_face"], "remake": "due", "again": None}
        note |= {"at": datetime.now(UTC).isoformat()}
        take.request_metadata = {**take.request_metadata, "look": note}
        db.commit()
        taken = take.id
    world.orders[:] = [second_part]
    done = work(world)
    assert "joined" not in done and ok(call(world, ask_id))["state"] == "making"
    assert visual_asks.remake(taken) == "made"
    assert finish(world, ask_id)["state"] == "placed"
    assert len(world.fake.submits) == 3


def test_n9_ai_versions_do_not_use_up_her_visuals():
    def block(row_id: str, start: float) -> dict[str, Any]:
        return {
            **{"id": row_id, "kind": "media", "start_s": start, "end_s": start + 1},
            **{"asset_id": "a", "src_gcs_path": "a.mp4", "media_kind": "video"},
            "source_duration_s": 1.0,
        }

    versions = [block(f"visual-{uuid.uuid4()}", n) for n in range(60)]
    own = [block(f"hers-{n}", n) for n in range(20)]
    assert len(validate_visual_blocks([*versions, *own], duration_s=100)) == 80
    assert len(coerce_visual_blocks([*versions, *own])) == 80
    with pytest.raises(ValueError, match="Maximum 20"):
        validate_visual_blocks([*versions, *own, block("one-more", 30)], duration_s=100)
    kept = coerce_visual_blocks([*own, block("one-more", 30), *versions])
    assert len(kept) == 80 and sum(is_shot_version(row) for row in kept) == 60


def played(monkeypatch: Any, **change: Any) -> None:
    read = kria_editor_ops._variant_slots
    monkeypatch.setattr(
        kria_editor_ops, "_variant_slots", lambda *a: [{**row, **change} for row in read(*a)]
    )


def sent(world: Any, at: list[float], tmp_path: Path) -> list[float]:
    """The grey of the piece of footage the model got, at these of its seconds."""
    piece = tmp_path / "piece.mp4"
    [upload] = [r.content for r in world.fake.requests if r.method == "PUT"]
    piece.write_bytes(upload)
    return [float(frame.mean()) for frame in boundary_pictures.read_frames(piece, at)]


def test_t1_a_faster_clip_is_sent_as_the_video_plays_it(world, chat, tmp_path, monkeypatch):
    played(monkeypatch, playback_rate=2.0)
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id))
    assert finish(world, ask_id)["state"] == "placed"
    early, late = (second(grey) for grey in sent(world, [0.5, 3.5], tmp_path))
    assert (early, late) == (pytest.approx(2.0, abs=0.3), pytest.approx(8.0, abs=0.3))
    played(monkeypatch, playback_rate=1.0)
    assert ok(call(world, ask_id))["code"] in (None, "ask_clip_gone")
    with sync_session() as db:
        state = db.get(chain.CreationThread, world.edit.thread_id).state
    assert state[visual_asks.STATE_KEY][ask_id]["footage"][-1] == 2.0


def test_t2_a_frozen_clip_stands_still_where_the_video_freezes(world, chat, tmp_path):
    pin(world, freeze_holds={1: 2.0}, clip_lengths=(FILM_S,) * 3)
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id))
    assert finish(world, ask_id)["state"] == "placed"
    moving, last, held = (second(grey) for grey in sent(world, [1.0, 2.2, 3.8], tmp_path))
    assert moving == pytest.approx(2.0, abs=0.3)
    assert last == pytest.approx(3.0, abs=0.3) and held == pytest.approx(last, abs=0.1)


def test_a_clip_kria_made_can_be_changed_too(world, chat):
    [first] = asked(world, chat, SNOW)
    ok(tap(world, first))
    finish(world, first)
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        variant = copy.deepcopy(job.assembly_plan["variants"][0])
    from app.services import scene_clips

    assert scene_clips.scene_sources(variant)  # its AI version is one of the edit's own sources
    [again] = asked(world, chat, {**SNOW, "request": "Now rain", "prompt": "Rain."})
    assert ok(call(world, again))["estimate_usd"] == "0.80"


@pytest.fixture
def wide(monkeypatch, footage):  # noqa: ANN001, ANN201
    yield from shaped_world(monkeypatch, footage, "landscape")


def test_t3_a_new_clip_fills_a_horizontal_video(wide, monkeypatch):
    from tests.kria import test_visual_asks_postgres as suite

    for name, value in (("visual_asks_enabled", True), ("visual_asks_user_ids", ["*"])):
        monkeypatch.setattr(settings, name, value)
    wide.features += ",clipEdits,longClipEdits"
    consent(wide, LONG_FOOTAGE_CONSENT_VERSION)
    talk = suite.chat.__wrapped__(wide, monkeypatch)
    [ask_id] = asked(wide, talk, PLANE)
    ok(tap(wide, ask_id))
    wide.work()
    [order] = wide.fake.submits
    assert order["payload"]["aspect_ratio"] == "16:9"
