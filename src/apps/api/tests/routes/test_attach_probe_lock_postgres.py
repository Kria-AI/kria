"""PostgreSQL: attach must not read storage while it holds the owner's media fence.

``attach_media`` takes the per-owner advisory lock and the thread row lock in
``_load(lock=True)``. Every reserve (``upload_urls``) for any of that owner's
threads takes the same fence, so a storage probe inside it makes each
concurrent reserve wait for the probe. The storage boundary is stubbed with
sleeps, so the waits below are the probe delay and not network noise.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from starlette.requests import Request

from app.auth import get_current_user
from app.config import settings
from app.database import AsyncSessionLocal, sync_engine
from app.database import engine as async_engine
from app.models import ContentPlan, CreationThread, Persona, PlanItem, User
from app.pipeline import probe as probe_module
from app.routes import creation_threads as routes
from app.routes.creation_threads import (
    AttachBody,
    MediaInput,
    UploadBody,
    UploadFile,
    attach_media,
    upload_urls,
)
from app.services.job_storage_paths import project_media_reference_lock_key

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(
        f"refusing to write creation-thread integration fixtures to {_database_name!r}",
        allow_module_level=True,
    )
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT 1"))
except (OperationalError, OSError) as exc:
    pytest.skip(f"test PostgreSQL unavailable: {exc!r}", allow_module_level=True)

METADATA_DELAY_S = 0.05
PROBE_DELAY_S = 0.4
_PROXY_CONTRACT = {
    "purpose": "analysis_proxy",
    "proxy": {
        "original": {
            "sha256": "a" * 64,
            "byte_count": 4000,
            "duration_s": 10,
            "width": 1080,
            "height": 1920,
            "has_audio": True,
        },
        "duration_s": 10,
        "width": 360,
        "height": 640,
        "frame_rate": 30,
    },
}


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [],
            "client": (f"test-{uuid.uuid4()}", 0),
        }
    )


class _Storage:
    """Object generations by path, with the probe and metadata latency of real GCS."""

    def __init__(self, owner_id: uuid.UUID) -> None:
        self.owner_id = owner_id
        self.generations: dict[str, str] = {}
        self.replace_after_probe: dict[str, str] = {}
        self.widths = {"1": 360}
        self.probed: list[str] = []
        self.fence_held_during_probe: list[bool] = []
        self.probe_started = threading.Event()

    def object_metadata(self, path: str):
        time.sleep(METADATA_DELAY_S)
        return SimpleNamespace(
            size=4000, content_type="video/mp4", generation=self.generations[path]
        )

    def signed_get_url_for_generation(self, path: str, *, generation: str) -> str:
        return f"https://storage.test/{path}?generation={generation}"

    def signed_put_url(self, path: str, content_type: str, size: int) -> str:
        return f"https://storage.test/{path}?put"

    def probe_video(self, url: str):
        path, generation = url.removeprefix("https://storage.test/").split("?generation=")
        self.probed.append(generation)
        with sync_engine.connect() as monitor:
            free = monitor.execute(
                text("SELECT pg_try_advisory_xact_lock(:key)"),
                {"key": project_media_reference_lock_key(self.owner_id)},
            ).scalar()
            monitor.rollback()
        self.fence_held_during_probe.append(not free)
        self.probe_started.set()
        time.sleep(PROBE_DELAY_S)
        if path in self.replace_after_probe:
            self.generations[path] = self.replace_after_probe.pop(path)
        return SimpleNamespace(
            duration_s=10.0,
            has_audio=True,
            width=self.widths.get(generation, 360),
            height=640,
            fps=30.0,
            rotation_degrees=0,
        )


@pytest.fixture()
async def project(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    await async_engine.dispose()
    request.addfinalizer(lambda: async_engine.sync_engine.dispose(close=False))
    user_id = uuid.uuid4()
    thread_ids = [uuid.uuid4(), uuid.uuid4()]
    async with AsyncSessionLocal() as db:
        db.add(User(id=user_id, email=f"attach-probe-lock-{user_id}@example.test"))
        await db.flush()
        persona = Persona(
            user_id=user_id, persona_status="ready", persona={"summary": "t"}, questionnaire={}
        )
        db.add(persona)
        await db.flush()
        plan = ContentPlan(user_id=user_id, persona_id=persona.id, plan_status="ready")
        db.add(plan)
        await db.flush()
        for position, thread_id in enumerate(thread_ids, start=1):
            item = PlanItem(
                content_plan_id=plan.id,
                position=position,
                idea="attach probe lock",
                item_status="awaiting_clips",
                edit_format="montage",
                clip_gcs_paths=[],
            )
            db.add(item)
            await db.flush()
            db.add(
                CreationThread(
                    id=thread_id, creator_id=user_id, state={}, active_plan_item_id=item.id
                )
            )
        await db.commit()

    fake = _Storage(user_id)
    monkeypatch.setattr(settings, "phone_rendering_enabled", True)
    monkeypatch.setattr(routes.storage, "object_metadata", fake.object_metadata)
    monkeypatch.setattr(
        routes.storage, "signed_get_url_for_generation", fake.signed_get_url_for_generation
    )
    monkeypatch.setattr(routes.storage, "signed_put_url", fake.signed_put_url)
    monkeypatch.setattr(probe_module, "probe_video", fake.probe_video)
    import app.tasks.kria_clip_understanding as clip_understanding

    monkeypatch.setattr(clip_understanding, "enqueue_clip_understanding", lambda _item_id: None)
    try:
        yield SimpleNamespace(user_id=user_id, thread_ids=thread_ids, storage=fake)
    finally:
        try:
            async with AsyncSessionLocal() as db:
                await db.execute(delete(CreationThread).where(CreationThread.creator_id == user_id))
                await db.execute(delete(ContentPlan).where(ContentPlan.user_id == user_id))
                await db.execute(delete(Persona).where(Persona.user_id == user_id))
                await db.execute(delete(User).where(User.id == user_id))
                await db.commit()
        finally:
            await async_engine.dispose()


async def _user(db, user_id: uuid.UUID):
    return await get_current_user(
        x_user_id=str(user_id),
        authorization=f"Bearer {settings.internal_api_key}",
        db=db,
    )


async def _reserve(user_id: uuid.UUID, thread_id: uuid.UUID, client_upload_id: str) -> float:
    started = time.perf_counter()
    async with AsyncSessionLocal() as db:
        targets = await upload_urls(
            _request(),
            str(thread_id),
            UploadBody(
                files=[
                    UploadFile(
                        upload_contract=_PROXY_CONTRACT,
                        filename="clip.mp4",
                        content_type="video/mp4",
                        file_size_bytes=4000,
                        client_upload_id=client_upload_id,
                    )
                ]
            ),
            await _user(db, user_id),
            db,
            native_client=True,
        )
    assert len(targets) == 1
    return time.perf_counter() - started


async def _attach(project, media_id: str, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Attach one reserved proxy and time how long it holds the owner fence."""
    original_load = routes._load
    span: dict = {}
    attach_task = asyncio.current_task()

    async def timed_load(*args, **kwargs):
        thread = await original_load(*args, **kwargs)
        if kwargs.get("lock") and asyncio.current_task() is attach_task and "locked_at" not in span:
            span["locked_at"] = time.perf_counter()
            span["generations_at_lock"] = dict(project.storage.generations)
        return thread

    monkeypatch.setattr(routes, "_load", timed_load)
    thread_id = project.thread_ids[0]
    span["started_at"] = time.perf_counter()
    async with AsyncSessionLocal() as db:
        await attach_media(
            _request(),
            str(thread_id),
            AttachBody(
                media=[MediaInput(media_id=media_id, kind="video", filename="clip.mp4")],
                client_event_id=f"attach-{media_id}",
                expected_revision=0,
            ),
            await _user(db, project.user_id),
            db,
            native_client=True,
        )
    span["released_at"] = time.perf_counter()
    return span


def _proxy_media_id(project, client_upload_id: str) -> str:
    media_id = routes._reserved_media_id(routes.PROXY_MEDIA_PREFIX + client_upload_id, "video/mp4")
    path = routes._media_path(project.user_id, project.thread_ids[0], media_id)
    return media_id, path


async def test_attach_probe_does_not_hold_the_owner_fence(project, monkeypatch) -> None:
    await _reserve(project.user_id, project.thread_ids[0], "clip-a")
    media_id, path = _proxy_media_id(project, "clip-a")
    project.storage.generations[path] = "1"

    loop = asyncio.get_running_loop()
    probe_started = asyncio.Event()

    def watch() -> None:
        project.storage.probe_started.wait(10)
        loop.call_soon_threadsafe(probe_started.set)

    watcher = loop.run_in_executor(None, watch)
    attach = asyncio.create_task(_attach(project, media_id, monkeypatch))
    await probe_started.wait()
    same_thread, other_thread = await asyncio.gather(
        _reserve(project.user_id, project.thread_ids[0], "clip-b"),
        _reserve(project.user_id, project.thread_ids[1], "clip-c"),
    )
    span = await attach
    await watcher
    held = span["released_at"] - span["locked_at"]
    print(
        f"\nattach_probe_lock: fence_held_during_probe={project.storage.fence_held_during_probe}"
        f" lock_held_s={held:.3f} attach_total_s={span['released_at'] - span['started_at']:.3f}"
        f" reserve_same_thread_s={same_thread:.3f}"
        f" reserve_other_thread_s={other_thread:.3f}"
        f" (metadata_delay_s={METADATA_DELAY_S} probe_delay_s={PROBE_DELAY_S})"
    )
    assert project.storage.fence_held_during_probe == [False]
    async with AsyncSessionLocal() as db:
        thread = await db.get(CreationThread, project.thread_ids[0])
        item = await db.get(PlanItem, thread.active_plan_item_id)
    assert [row["storage_generation"] for row in item.clip_assignments] == ["1"]


async def test_attach_judges_the_generation_current_under_the_lock(project, monkeypatch) -> None:
    """The object is replaced right after a probe; its new bytes break the proxy geometry.

    Whichever generation was current when attach took the owner fence is the one it must
    probe and judge. Attaching facts read from an earlier generation is the stale-bytes bug.
    """
    await _reserve(project.user_id, project.thread_ids[0], "clip-a")
    media_id, path = _proxy_media_id(project, "clip-a")
    project.storage.generations[path] = "1"
    project.storage.replace_after_probe[path] = "2"
    project.storage.widths["2"] = 720
    span: dict = {}
    original_load = routes._load

    async def timed_load(*args, **kwargs):
        thread = await original_load(*args, **kwargs)
        if kwargs.get("lock") and not span:
            span.update(project.storage.generations)
        return thread

    monkeypatch.setattr(routes, "_load", timed_load)
    refused = None
    async with AsyncSessionLocal() as db:
        try:
            await attach_media(
                _request(),
                str(project.thread_ids[0]),
                AttachBody(
                    media=[MediaInput(media_id=media_id, kind="video", filename="clip.mp4")],
                    client_event_id="attach-replaced",
                    expected_revision=0,
                ),
                await _user(db, project.user_id),
                db,
                native_client=True,
            )
        except HTTPException as exc:
            refused = exc
    async with AsyncSessionLocal() as db:
        thread = (
            await db.execute(
                select(CreationThread).where(CreationThread.id == project.thread_ids[0])
            )
        ).scalar_one()
        item = await db.get(PlanItem, thread.active_plan_item_id)
    attached = [row["storage_generation"] for row in item.clip_assignments or []]
    current = span[path]
    assert project.storage.probed[-1] == current
    if current == "1":
        assert refused is None and attached == ["1"]
    else:
        assert refused is not None and refused.status_code == 422 and attached == []


async def test_attach_judges_the_proxy_descriptor_current_under_the_lock(
    project, monkeypatch
) -> None:
    """The reserved proxy descriptor changes after the unlocked probe; the locked verdict
    must use the stored descriptor, not a copy read before the lock."""
    await _reserve(project.user_id, project.thread_ids[0], "clip-a")
    media_id, path = _proxy_media_id(project, "clip-a")
    project.storage.generations[path] = "1"
    changed = {**_PROXY_CONTRACT, "proxy": {**_PROXY_CONTRACT["proxy"], "frame_rate": 24}}
    probe = project.storage.probe_video

    def probe_then_change_descriptor(url: str):
        result = probe(url)
        if len(project.storage.probed) == 1:
            with sync_engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE creation_thread_upload_reservations"
                        " SET upload_contract = CAST(:contract AS jsonb)"
                        " WHERE thread_id = :thread_id AND media_id = :media_id"
                    ),
                    {
                        "contract": json.dumps(changed),
                        "thread_id": project.thread_ids[0],
                        "media_id": media_id,
                    },
                )
        return result

    monkeypatch.setattr(probe_module, "probe_video", probe_then_change_descriptor)
    with pytest.raises(HTTPException) as refused:
        await _attach(project, media_id, monkeypatch)
    assert refused.value.status_code == 422
