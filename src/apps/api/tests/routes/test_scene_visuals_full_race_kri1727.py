"""The 100th Visual taken while a scene is being made (KRI-1727 review), on real Postgres.

Her Visuals hold 99. She makes a scene from the chat's scene set, and while it is being made an
ordinary upload (the real ``POST /plan-items/{id}/assets/upload-urls``) takes the 100th place.
The make checks for room before its paid design, and the admission checks again under the
item's lock, so no 101st row can be written. These tests drive the real scene-set routes, the
real scene backend and the real render task (only the designer's provider is replayed and the
renderer is the FFmpeg stand-in); nothing is paid for.

Failure list (written before the code):

  C1  the upload lands while the design is paid for (after the make's room check): the scene
      fails ``visuals_full`` and offers Retry; the upload keeps its place; no 101st row; no file
      is stored for the scene; her day's scene allowance is not used.
  C2  the upload lands while the scene is drawn (its operation exists): the same, and the scene
      is never stored (no orphaned file under her pool prefix).
  C3  the upload lands after the scene's file is stored and before its row is written: the
      admission refuses it, and the stored file is deleted, not left behind.
  C4  after any of these, she removes one Visual and taps Retry: the scene is made and placed,
      her Visuals hold 100 again, and the allowance counts it once.
  C5  the scene's admission and the upload run at once: the scene holds the item's lock, the
      upload waits on it and is then refused with the upload limit; never 101 rows.
  C6  negative control: without the room checks the same race writes a 101st row, so the
      tests above fail when the guard is removed.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text

from app import storage
from app.database import AsyncSessionLocal, sync_session
from app.kria import scene_backend, scene_set
from app.models import GeneratedMediaOperation, PlanItemAsset, User
from app.routes import plan_items
from app.services import generated_scenes
from app.services.client_protocol import clear_request_context
from app.services.scene_set_open import open_server_set
from app.services.visual_pool_capacity import MAX_POOL_ASSETS, occupied_sync
from app.tasks import scene_render
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import STORED_GENERATION, ink_renderer, require_test_database

require_test_database()

WAIT_S = 30


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    bucket = storage.upload_local_file_immutable.__self__  # the fake bucket seed installed

    def delete_generation(path, *, generation):  # noqa: ANN001, ANN202
        assert generation == STORED_GENERATION, (path, generation)
        bucket.objects.pop(path, None)
        return True

    monkeypatch.setattr(storage, "delete_object_generation_best_effort", delete_generation)
    monkeypatch.setattr(storage, "signed_put_url", lambda *a, **k: "https://upload.test/put")
    monkeypatch.setattr(storage, "signed_put_url_legacy", lambda *a, **k: "https://upload.test/put")
    built.bucket = bucket  # type: ignore[attr-defined]
    _fill_to(built, MAX_POOL_ASSETS - 1)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


# ── helpers ──────────────────────────────────────────────────────────────────────


def _fill_to(world, places: int) -> None:  # noqa: ANN001
    with sync_session() as db:
        missing = places - occupied_sync(db, world.item_id)
        for _ in range(missing):
            asset_id = uuid.uuid4()
            db.add(
                PlanItemAsset(
                    id=asset_id,
                    user_id=world.user_id,
                    plan_item_id=world.item_id,
                    kind="image",
                    status="ready",
                    media_status="ready",
                    gcs_path=f"users/{world.user_id}/plan/{world.item_id}/pool/{asset_id}-p.jpg",
                    aspect=9 / 16,
                    source_filename="photo.jpg",
                )
            )
        db.commit()
        assert occupied_sync(db, world.item_id) == places


def _taken(world) -> int:  # noqa: ANN001
    with sync_session() as db:
        return occupied_sync(db, world.item_id)


def _scene_rows(world) -> list[PlanItemAsset]:  # noqa: ANN001
    with sync_session() as db:
        rows = db.scalars(
            select(PlanItemAsset).where(
                PlanItemAsset.plan_item_id == world.item_id,
                PlanItemAsset.analysis["source"].astext == generated_scenes.GENERATED_SCENE_SOURCE,
            )
        ).all()
        for row in rows:
            db.expunge(row)
        return list(rows)


def _stored_scenes(world) -> list[str]:  # noqa: ANN001
    prefix = f"users/{world.user_id}/plan/{world.item_id}/pool/"
    return sorted(p for p in world.bucket.objects if p.startswith(prefix) and p.endswith(".mp4"))


def _allowance_used(world) -> int:  # noqa: ANN001
    with sync_session() as db:
        return generated_scenes.scenes_started_today(db, world.user_id)


def _remove_one_photo(world) -> None:  # noqa: ANN001
    with sync_session() as db:
        photo = db.scalar(
            select(PlanItemAsset.id)
            .where(
                PlanItemAsset.plan_item_id == world.item_id,
                PlanItemAsset.source_filename == "photo.jpg",
            )
            .limit(1)
        )
        db.execute(delete(PlanItemAsset).where(PlanItemAsset.id == photo))
        db.commit()


async def _upload(world) -> object:  # noqa: ANN001
    """An ordinary upload of one photo: the real route reserves its place under the item lock."""
    async with AsyncSessionLocal() as db:
        user = await db.get(User, world.user_id)
        body = plan_items.PoolUploadUrlsBody(
            files=[
                plan_items.PoolUploadFile(
                    filename="new.jpg",
                    content_type="image/jpeg",
                    file_size_bytes=2048,
                    client_upload_id=uuid.uuid4().hex,
                )
            ]
        )
        request = SimpleNamespace(state=SimpleNamespace(correlation_id="race", request_id="race"))
        return await plan_items.create_pool_upload_urls(str(world.item_id), body, request, user, db)


def _upload_from_thread(world, loop) -> None:  # noqa: ANN001
    """Run ``_upload`` on the test's loop from the worker thread that is making the scene."""
    asyncio.run_coroutine_threadsafe(_upload(world), loop).result(timeout=WAIT_S)


async def _picked(world):  # noqa: ANN001, ANN202
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    view = await chain.pick(world, set_id, picks=[(uuid.UUID(ideas[0].id), None)])
    (row,) = (s for s in view.scenes if s.state == "making")
    return set_id, row


def _row(view, row_id):  # noqa: ANN001, ANN202
    return next(s for s in view.scenes if s.id == str(row_id))


async def _settled(world, set_id, row_id, render=None):  # noqa: ANN001, ANN202
    """The phone polls the make route; the worker (another thread) renders what is pending."""
    for _ in range(8):
        row = _row(await chain.make(world, set_id, row_id), row_id)
        if row.state != "making":
            return row
        await asyncio.to_thread(chain.render_pending, world, render or ink_renderer())
    raise AssertionError("the make never settled")


def _refused_cleanly(world, row) -> None:  # noqa: ANN001
    assert (row.state, row.error_code, row.retryable) == ("failed", "visuals_full", True)
    assert _taken(world) == MAX_POOL_ASSETS, "the upload keeps the 100th place"
    assert _scene_rows(world) == [], "never a 101st row"
    assert _stored_scenes(world) == [], "no scene file is left in her pool"
    assert _allowance_used(world) == 0, "a scene refused for room does not use her day"


async def _retried(world, set_id, row) -> None:  # noqa: ANN001
    _remove_one_photo(world)
    assert _taken(world) == MAX_POOL_ASSETS - 1
    world.replay.on_design = None
    made = await _settled(world, set_id, row.id)
    assert (made.state, made.error_code) == ("ready", None)
    (scene,) = _scene_rows(world)
    assert _taken(world) == MAX_POOL_ASSETS
    assert _stored_scenes(world) == [scene.gcs_path], "only the placed scene is stored"
    assert _allowance_used(world) == 1, "counted once, for the scene she has"
    assert [c["src_gcs_path"] for c in chain.scene_cards(world)] == [scene.gcs_path]


# ── C1 + C4: the upload lands while the design is paid for ─────────────────────────


async def test_c1_c4_an_upload_during_the_design_takes_the_place_and_retry_makes_it(world):
    set_id, row = await _picked(world)
    loop = asyncio.get_running_loop()
    world.replay.on_design = lambda payload: _upload_from_thread(world, loop)

    failed = await _settled(world, set_id, row.id)

    assert len(world.replay.designer_payloads) == 1, "the design ran; the upload came during it"
    _refused_cleanly(world, failed)
    await _retried(world, set_id, failed)


# ── C2 + C3 + C4: the upload lands while the scene is drawn, or once it is stored ──


@pytest.mark.parametrize("moment", ["drawn", "stored"])
async def test_c2_c3_c4_an_upload_after_the_operation_starts_leaves_nothing_behind(
    world,  # noqa: ANN001
    monkeypatch,  # noqa: ANN001
    moment: str,
):
    set_id, row = await _picked(world)
    making = _row(await chain.make(world, set_id, row.id), row.id)
    assert making.state == "making" and making.operation_id
    loop = asyncio.get_running_loop()
    fired: list[str] = []

    def once() -> None:
        if not fired:
            fired.append(moment)
            _upload_from_thread(world, loop)

    inked = ink_renderer()
    if moment == "drawn":

        def render(doc, out_path, **options):  # noqa: ANN001, ANN003, ANN202
            once()
            return inked(doc, out_path, **options)

    else:
        render = inked
        stored = storage.upload_local_file_immutable

        def store_then_upload(local, path, mime):  # noqa: ANN001, ANN202
            metadata = stored(local, path, mime)
            once()
            return metadata

        monkeypatch.setattr(storage, "upload_local_file_immutable", store_then_upload)

    failed = await _settled(world, set_id, row.id, render)

    assert fired == [moment]
    _refused_cleanly(world, failed)
    with sync_session() as db:
        (operation,) = db.scalars(
            select(GeneratedMediaOperation).where(
                GeneratedMediaOperation.plan_item_id == world.item_id
            )
        ).all()
        assert (operation.state, operation.failure_code, operation.asset_id) == (
            "failed",
            "visuals_full",
            None,
        )
    monkeypatch.setattr(storage, "upload_local_file_immutable", world.bucket.upload)
    await _retried(world, set_id, failed)


# ── C5: the admission and the upload at once ───────────────────────────────────────


async def _wait_for_a_lock_wait() -> None:
    seen = []
    for _ in range(300):
        async with AsyncSessionLocal() as observer:
            seen = (
                await observer.execute(
                    text(
                        "SELECT state, wait_event_type, left(query, 90) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                    )
                )
            ).all()
        if any(wait == "Lock" for _state, wait, _query in seen):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"the upload never waited on the scene's lock: {seen}")


async def test_c5_the_scene_holds_the_last_place_and_the_concurrent_upload_is_refused(
    world,  # noqa: ANN001
    monkeypatch,  # noqa: ANN001
):
    set_id, row = await _picked(world)
    _row(await chain.make(world, set_id, row.id), row.id)
    holding, release = threading.Event(), threading.Event()
    real = generated_scenes.require_room_sync

    def hold_the_place(db, item_id):  # noqa: ANN001, ANN202
        real(db, item_id)  # the item's row is locked until admit_scene commits
        holding.set()
        assert release.wait(WAIT_S), "the test never released the admission"

    monkeypatch.setattr(generated_scenes, "require_room_sync", hold_the_place)
    worker = asyncio.create_task(asyncio.to_thread(chain.render_pending, world))
    assert await asyncio.to_thread(holding.wait, WAIT_S)
    upload = asyncio.create_task(_upload(world))
    await _wait_for_a_lock_wait()
    assert not upload.done(), "the upload waits for the scene's admission"
    release.set()

    assert await worker == ["ready"]
    with pytest.raises(HTTPException) as refused:
        await upload
    assert refused.value.status_code == 400
    assert refused.value.detail["code"] == "visual_upload_limit_exceeded"
    assert _taken(world) == MAX_POOL_ASSETS
    assert len(_scene_rows(world)) == 1
    placed = _row(await chain.make(world, set_id, row.id), row.id)
    assert (placed.state, placed.error_code) == ("ready", None)


# ── C6: negative control ─────────────────────────────────────────────────────────


async def test_c6_without_the_room_checks_the_race_writes_a_101st_visual(world, monkeypatch):  # noqa: ANN001
    """The guard is what stops C1-C3: with its checks removed, the same race overfills."""
    monkeypatch.setattr(generated_scenes, "has_room_sync", lambda db, item_id: True)
    monkeypatch.setattr(generated_scenes, "require_room_sync", lambda db, item_id: None)
    monkeypatch.setattr(scene_render, "has_room_sync", lambda db, item_id: True)
    set_id, row = await _picked(world)
    loop = asyncio.get_running_loop()
    world.replay.on_design = lambda payload: _upload_from_thread(world, loop)

    made = await _settled(world, set_id, row.id)

    assert made.state == "ready"
    assert _taken(world) == MAX_POOL_ASSETS + 1, "unguarded, the scene is the 101st Visual"
    with sync_session() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(PlanItemAsset)
                .where(PlanItemAsset.plan_item_id == world.item_id)
            )
            == MAX_POOL_ASSETS + 1
        )
