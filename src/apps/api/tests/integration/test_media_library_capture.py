"""Saved uploads keep when and where they were filmed in every post that reuses them.

Prod thread 88edb12f (item b94ca09f, 2026-12-18) reused, from Saved uploads, the footage of the
day trip in thread b44103a6 (``fenerbahce-lask-trip``): its 6 videos, 6 of its photos and 3 more
photos whose first post was deleted. The phone sends only library ids for saved media, and the
library asset held no capture, so every reused clip and photo arrived undated, no story parts
formed and the montage fell back to upload order. Read-only admin GETs showed the earlier post
(item 6d1bb206) still held each sibling row's capture, keyed by the same library asset.

This replays that shape on real Postgres through the attach route and the Visuals projection,
with the fixture's scrubbed captures, and scores the reusing post's rows with the story parts
the card and the planner read. The answer key is the scorecard's hand-written ``ANSWER_PARTS``.

Failure modes, written before the fix:
a. A saved asset with no capture anywhere: the attach must still succeed, with no capture.
b. Partial capture (time without place) is kept as it is, never padded.
c. A malformed or naive stored timestamp is "no capture", never an error.
d. Several posts hold the asset: one deterministic answer, the most complete reading.
e. The same asset reused in a second and third post (the incident).
f. A concurrent fill: the first stored capture wins, a later one never overwrites it.
g. A huge library: only the attached asset's own consumers are read, bounded.
h. Proxy and original sources of one video share one capture (it belongs to the asset).
i. The first post is deleted before the reuse: the capture must survive on the asset.
j. The phone sends its own reading with a reuse: that reading is the row's.
k. Privacy: capture never enters thread state or events; queries are scoped to the owner.

Expiry (owner ruling: where it was filmed must not outlive the media), written before the fix:
l. The last cloud copy expires: the place and coarse location go, the capture time stays.
m. A capture with a place and no time empties to ``{}`` and reads as "no capture", not an error.
n. An asset with no capture, or with a time only, is left as it is.
o. A video with a proxy and an original: one expiring while the other is still live (pinned by a
   post) keeps the capture; it clears only when the last one expires.
p. Warn-only manifests, a delete skipped for a fresh warning, and a later sweep that lists an
   already deleted generation never clear anything (the re-run is a no-op).
q. A re-saved clip or photo revives the asset: its new post gets the time only, never a place
   back, and story parts still form by time.
r. Account erasure first: the asset row is gone, the sweep finds nothing to clear.
s. Privacy: nothing about the capture is logged.
"""

import hashlib
import importlib.util
import io
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image
from sqlalchemy import delete, select
from starlette.requests import Request
from structlog.testing import capture_logs

from app import storage
from app.config import settings
from app.database import AsyncSessionLocal, engine, sync_session
from app.models import (
    ContentPlan,
    CreationThread,
    CreationThreadEvent,
    CreationThreadUploadReservation,
    MediaAsset,
    MediaAssetReference,
    MediaAssetSource,
    Persona,
    PlanItem,
    PlanItemAsset,
    StorageRetentionEntry,
    StorageRetentionManifest,
    User,
)
from app.pipeline import clip_cache
from app.routes import creation_threads as threads
from app.services import media_library_analysis as facts
from app.services import media_library_ingest as ingest
from app.services.media_library_capture import capture_of
from app.services.media_library_projections import adopt_uploaded_visual, project_library_visual
from app.services.story_parts import assignment_record, pool_record, story_order
from app.tasks import storage_retention

if not os.environ.get("DATABASE_URL", "").rsplit("/", 1)[-1].endswith("_test"):
    pytest.skip("Library capture requires a disposable database", allow_module_level=True)

REPO = Path(__file__).resolve().parents[5]
FIXTURE = REPO / "src/apps/api/tests/fixtures/kria_replay/fenerbahce-lask-trip/fixture.json"
# The 6 of b44103a6's 10 photos that 88edb12f reused (matched by library asset id between the two
# items' read-only debug GETs). Its 3 other photos had no surviving post: ORPHANS stands for them.
REUSED_PHOTOS = ["5d09e9f9", "cfeb1931", "b56dbc19", "6e35cb57", "ee60dcf5", "93c66898"]
ORPHANS = 3


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_trip.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_trip", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png(color: str) -> bytes:
    png = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(png, format="PNG")
    return png.getvalue()


def _request() -> Request:
    return Request({"type": "http", "method": "POST", "path": "/", "headers": []})


def _proxy_contract() -> dict:
    return {
        "purpose": "analysis_proxy",
        "proxy": {
            "original": {
                "sha256": "a" * 64,
                "byte_count": 1000,
                "duration_s": 10,
                "width": 1920,
                "height": 1080,
                "has_audio": True,
            },
            "duration_s": 10,
            "width": 640,
            "height": 360,
            "frame_rate": 30,
        },
    }


@pytest.fixture(autouse=True)
async def dispose_pool():
    await engine.dispose(close=False)
    yield
    await engine.dispose()


@pytest.fixture
async def world(monkeypatch):
    owner, persona, plan = (uuid.uuid4() for _ in range(3))
    items = [uuid.uuid4() for _ in range(5)]
    chats = [uuid.uuid4() for _ in range(5)]
    data = _png("blue")
    objects: dict[str, tuple[str, int, str]] = {}
    blobs: dict[str, bytes] = {}
    monkeypatch.setattr(ingest.settings, "media_library_enabled", True)
    monkeypatch.setattr(clip_cache, "_get_redis", lambda: None)
    monkeypatch.setattr(
        storage,
        "object_metadata",
        lambda path: SimpleNamespace(
            generation=objects[path][0], size=objects[path][1], content_type=objects[path][2]
        ),
    )
    monkeypatch.setattr(
        storage,
        "download_generation_to_file",
        lambda path, local, **kw: Path(local).write_bytes(blobs.get(path, data)),
    )
    monkeypatch.setattr(facts, "_analyze_source", lambda source: {"description": "A photo"})
    monkeypatch.setattr(threads, "_ensure_speech_cleanup_preflight", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "app.tasks.kria_clip_understanding.enqueue_clip_understanding", lambda *a: None
    )
    async with AsyncSessionLocal() as db:
        db.add(User(id=owner, email=f"{owner}@library-capture.test"))
        await db.flush()
        db.add(Persona(id=persona, user_id=owner, persona={}))
        await db.flush()
        db.add(ContentPlan(id=plan, persona_id=persona, user_id=owner))
        await db.flush()
        for index, (item, chat) in enumerate(zip(items, chats, strict=True)):
            db.add(PlanItem(id=item, content_plan_id=plan, position=index, idea="Away day"))
            await db.flush()
            db.add(
                CreationThread(
                    id=chat, creator_id=owner, content_plan_id=plan, active_plan_item_id=item
                )
            )
        await db.commit()
    manifests: list[uuid.UUID] = []
    yield SimpleNamespace(
        owner=owner,
        items=items,
        chats=chats,
        data=data,
        objects=objects,
        blobs=blobs,
        plan=plan,
        manifests=manifests,
    )
    async with AsyncSessionLocal() as db:
        await db.execute(
            delete(StorageRetentionManifest).where(StorageRetentionManifest.id.in_(manifests))
        )
        await db.execute(delete(PlanItemAsset).where(PlanItemAsset.user_id == owner))
        await db.execute(delete(User).where(User.id == owner))
        await db.commit()


async def _saved_video(db, w, index: int, *, first_chat: uuid.UUID):
    path = f"users/{w.owner}/creation-threads/{first_chat}/analysis-proxy-ios-{index}.mp4"
    w.objects[path] = (str(100 + index), 12, "video/mp4")
    return await ingest.register_verified_source(
        db,
        owner_id=w.owner,
        kind="video",
        object_path=path,
        generation=str(100 + index),
        uploaded_sha256=hashlib.sha256(f"proxy-{index}".encode()).hexdigest(),
        byte_count=12,
        content_type="video/mp4",
        role="analysis_proxy",
        original_declared_sha256=hashlib.sha256(f"original-{index}".encode()).hexdigest(),
        original_byte_count=1000,
        metadata={"upload_contract": _proxy_contract(), "duration_s": 10, "has_audio": True},
    )


async def _saved_photo(db, w, index: int, *, first_item: uuid.UUID):
    path = f"users/{w.owner}/plan/{first_item}/pool/photo-{index}.png"
    w.objects[path] = (str(200 + index), len(w.data), "image/png")
    return await ingest.register_verified_source(
        db,
        owner_id=w.owner,
        kind="image",
        object_path=path,
        generation=str(200 + index),
        uploaded_sha256=hashlib.sha256(f"photo-{index}".encode()).hexdigest(),
        byte_count=len(w.data),
        content_type="image/png",
        role="original",
        metadata={"filename": f"photo-{index}.png"},
    )


async def _attach_saved(db, w, chat: uuid.UUID, picks: list[tuple], **capture) -> None:
    """The phone's Saved-uploads attach: library ids only (``attachSavedMedia``)."""
    thread = await db.get(CreationThread, chat)
    media = [
        threads.MediaInput(
            media_id=f"analysis-proxy-{uuid.uuid4()}",
            kind="video",
            library_asset_id=asset.id,
            library_source_id=source.id,
            filename="IMG.MOV",
            content_type="video/mp4",
            **capture,
        )
        for asset, source in picks
    ]
    await threads.attach_media(
        _request(),
        str(chat),
        threads.AttachBody(
            client_event_id=f"ios-library-{media[0].media_id}",
            expected_revision=thread.revision,
            media=media,
        ),
        SimpleNamespace(id=w.owner),
        db,
        native_client=True,
        client_protocol=2,
    )


async def _rows(db, item_id: uuid.UUID) -> tuple[list[dict], list[PlanItemAsset]]:
    item = await db.get(PlanItem, item_id, populate_existing=True)
    visuals = (
        await db.scalars(
            select(PlanItemAsset)
            .where(PlanItemAsset.plan_item_id == item_id)
            .order_by(PlanItemAsset.created_at)
        )
    ).all()
    return list(item.clip_assignments or []), list(visuals)


@pytest.mark.asyncio
async def test_reused_trip_footage_plays_in_story_parts(world):
    """88edb12f: the reusing post's clips and photos carry the first post's capture."""
    w = world
    card = _scorecard()
    trip = json.loads(FIXTURE.read_text())
    first_item, reuse_item = w.items[0], w.items[1]
    first_chat, reuse_chat = w.chats[0], w.chats[1]
    names: dict[str, str] = {}
    videos, photos, orphans = [], [], []
    async with AsyncSessionLocal() as db:
        # The prod state the pre-fix code left: catalogue entries with no capture, and the first
        # post's rows holding the phone's reading, keyed by the library asset.
        assignments = []
        for index, clip in enumerate(trip["clip_assignments"]):
            asset, source = await _saved_video(db, w, index, first_chat=first_chat)
            names[str(asset.id)] = card.name(clip["media_id"])
            videos.append((asset, source))
            assignments.append(
                {
                    "media_id": clip["media_id"],
                    "kind": "video",
                    "gcs_path": source.object_path,
                    "storage_generation": source.object_generation,
                    "duration_s": 10,
                    "has_audio": True,
                    "library_asset_id": str(asset.id),
                    "library_source_id": str(source.id),
                    "capture": clip["capture"],
                    "upload_contract": _proxy_contract(),
                }
            )
            await ingest.reference_library_source(
                db,
                owner_id=w.owner,
                asset_id=asset.id,
                source_id=source.id,
                creation_thread_id=first_chat,
            )
        (await db.get(PlanItem, first_item)).clip_assignments = assignments
        by_name = {card.name(row["media_id"]): row for row in trip["visuals"]}
        for index, photo_name in enumerate(REUSED_PHOTOS):
            asset, source = await _saved_photo(db, w, index, first_item=first_item)
            names[str(asset.id)] = photo_name
            photos.append(asset)
            db.add(
                PlanItemAsset(
                    user_id=w.owner,
                    plan_item_id=first_item,
                    kind="image",
                    library_asset_id=asset.id,
                    library_source_id=source.id,
                    gcs_path=source.object_path,
                    gcs_generation=source.object_generation,
                    status="ready",
                    media_status="ready",
                    capture=by_name[photo_name]["capture"],
                )
            )
            await ingest.reference_library_source(
                db,
                owner_id=w.owner,
                asset_id=asset.id,
                source_id=source.id,
                plan_item_id=first_item,
            )
        for index in range(ORPHANS):
            asset, _source = await _saved_photo(db, w, 50 + index, first_item=uuid.uuid4())
            orphans.append(asset)
        await db.commit()

    async with AsyncSessionLocal() as db:
        await _attach_saved(db, w, reuse_chat, videos)
        await db.commit()
        for asset in [*photos, *orphans]:
            await project_library_visual(
                db, owner_id=w.owner, item_id=reuse_item, asset_id=asset.id
            )
            await db.commit()

    async with AsyncSessionLocal() as db:
        clips, visuals = await _rows(db, reuse_item)
        first = {row["library_asset_id"]: row["capture"] for row in assignments}
        assert {row["library_asset_id"]: row.get("capture") for row in clips} == first
        sibling = {row["media_id"]: row["capture"] for row in trip["visuals"]}
        for row in visuals:
            label = names.get(str(row.library_asset_id))
            expected = sibling[f"asset-{_fixture_id(trip, label)}"] if label else None
            assert row.capture == expected, label
        records = [assignment_record(row, facts_on=True) for row in clips]
        parts = story_order(records, [pool_record(row) for row in visuals])
        by_media = {
            **{row["media_id"]: names[row["library_asset_id"]] for row in clips},
            **{
                f"asset-{row.id}": names[str(row.library_asset_id)]
                for row in visuals
                if str(row.library_asset_id) in names
            },
        }
        reused = set(REUSED_PHOTOS) | {names[str(asset.id)] for asset, _ in videos}
        expected_parts = [
            (label, members & reused) for label, members in card.ANSWER_PARTS if members & reused
        ]
        # The orphans carry no capture, no camera number and no analysis: they end the last part
        # (prod thread b165db1a), never spread over the parts.
        last_label, last_members = expected_parts[-1]
        expected_parts[-1] = (last_label, last_members | {"orphan"})

        def scored(found):
            return found and [
                (part.label, {by_media.get(media_id, "orphan") for media_id in part.media_ids})
                for part in found
            ]

        assert parts is not None, "no story parts formed: the reused footage arrived undated"
        assert scored(parts) == expected_parts

        # Negative controls for the same comparison: the prod rows (no capture) and a resolver that
        # gave each photo its neighbour's reading (count and order kept) are both rejected.
        bare = [{k: v for k, v in row.items() if k != "capture"} for row in clips]
        undated = [SimpleNamespace(**{**_pool_fields(row), "capture": None}) for row in visuals]
        prod = story_order(
            [assignment_record(row, facts_on=True) for row in bare],
            [pool_record(row) for row in undated],
        )
        assert prod is None, "the prod rows form parts: the control no longer matches prod"
        captures = [row.capture for row in visuals]
        shifted = [
            SimpleNamespace(**{**_pool_fields(row), "capture": captures[index - 1]})
            for index, row in enumerate(visuals)
        ]
        wrong = story_order(records, [pool_record(row) for row in shifted])
        assert scored(wrong) != expected_parts

        thread = await db.get(CreationThread, reuse_chat)
        events = (
            await db.scalars(
                select(CreationThreadEvent).where(CreationThreadEvent.thread_id == reuse_chat)
            )
        ).all()
        for blob in [thread.state, *(event.payload for event in events)]:
            assert "capture" not in json.dumps(blob), "capture leaked into thread state/events"
    print(
        f"reused_videos={len(videos)} reused_photos={len(photos)} orphans={len(orphans)} "
        f"parts={[part.label for part in parts]}"
    )


def _pool_fields(row: PlanItemAsset) -> dict:
    return {"id": row.id, "kind": row.kind, "analysis": row.analysis}


def _fixture_id(trip: dict, label: str) -> str:
    return next(
        row["media_id"].removeprefix("asset-")
        for row in trip["visuals"]
        if row["media_id"].removeprefix("asset-").startswith(label)
    )


@pytest.mark.asyncio
async def test_capture_outlives_the_first_post_and_is_never_overwritten(world, monkeypatch):
    """A newly saved clip and photo keep the phone's first reading after their post is deleted."""
    w = world
    first_item, first_chat = w.items[2], w.chats[2]
    later_item, later_chat = w.items[3], w.chats[3]
    retry_item, retry_chat = w.items[4], w.chats[4]
    filmed = {
        "capture_time": "2026-12-09T19:30:11Z",
        "place": {"sub_locality": "Froschberg", "locality": "Linz", "country": "Austria"},
    }
    elsewhere = {"capture_time": "2026-12-11T08:00:00Z", "place": {"locality": "Vienna"}}
    media_id = "analysis-proxy-ios-new.mp4"
    proxy_path = threads._media_path(w.owner, first_chat, media_id)
    w.objects[proxy_path] = ("301", 12, "video/mp4")
    real_verify = ingest.verified_source_metadata

    def verify(path, generation, kind, payload, **kwargs):
        if kind != "video":
            return real_verify(path, generation, kind, payload, **kwargs)
        return {
            "uploaded_sha256": hashlib.sha256(b"new-proxy").hexdigest(),
            "byte_count": 12,
            "content_type": "video/mp4",
            "generation": generation,
            "role": "analysis_proxy",
            "metadata": {"duration_s": 10.0, "has_audio": True, "width": 640, "height": 360},
        }

    monkeypatch.setattr(ingest, "verified_source_metadata", verify)
    monkeypatch.setattr(threads, "_probe_registered_media", AsyncMock(return_value=(10.0, True)))
    async with AsyncSessionLocal() as db:
        db.add(
            CreationThreadUploadReservation(
                thread_id=first_chat,
                creator_id=w.owner,
                media_id=media_id,
                object_path=proxy_path,
                upload_contract=_proxy_contract(),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        # The picker's first attach: the phone read the capture from Photos and sent it.
        thread = await db.get(CreationThread, first_chat)
        await threads.attach_media(
            _request(),
            str(first_chat),
            threads.AttachBody(
                client_event_id="ios-pick",
                expected_revision=thread.revision,
                media=[
                    threads.MediaInput(
                        media_id=media_id,
                        kind="video",
                        filename="IMG_7352.MOV",
                        content_type="video/mp4",
                        **filmed,
                    )
                ],
            ),
            SimpleNamespace(id=w.owner),
            db,
            native_client=True,
            client_protocol=2,
        )
        await db.commit()
        uploaded = []
        for capture, color in ((filmed, "blue"), (None, "red")):
            photo_path = f"users/{w.owner}/plan/{first_item}/pool/IMG-{color}.png"
            w.blobs[photo_path] = _png(color)
            w.objects[photo_path] = ("302", len(w.blobs[photo_path]), "image/png")
            row = PlanItemAsset(
                user_id=w.owner,
                plan_item_id=first_item,
                kind="image",
                gcs_path=photo_path,
                gcs_generation="302",
                upload_content_type="image/png",
                upload_size_bytes=len(w.blobs[photo_path]),
                source_filename=f"IMG-{color}.HEIC",
                status="uploaded",
                capture=capture,
            )
            db.add(row)
            await db.flush()
            await adopt_uploaded_visual(db, row)
            uploaded.append(row)
            await db.commit()
        item = await db.get(PlanItem, first_item)
        saved_video = uuid.UUID(item.clip_assignments[0]["library_asset_id"])
        saved_photo, undated_photo = (row.library_asset_id for row in uploaded)

    async with AsyncSessionLocal() as db:
        await db.execute(delete(CreationThread).where(CreationThread.id == first_chat))
        await db.execute(delete(PlanItemAsset).where(PlanItemAsset.plan_item_id == first_item))
        await db.execute(delete(PlanItem).where(PlanItem.id == first_item))
        await db.commit()
        assert not (
            await db.scalars(
                select(MediaAssetReference).where(MediaAssetReference.user_id == w.owner)
            )
        ).all()

    async with AsyncSessionLocal() as db:
        video = await db.get(MediaAsset, saved_video)
        source = await db.scalar(
            select(ingest.MediaAssetSource).where(ingest.MediaAssetSource.asset_id == video.id)
        )
        await _attach_saved(db, w, later_chat, [(video, source)])
        await db.commit()
        for asset_id in (saved_photo, undated_photo):
            await project_library_visual(
                db, owner_id=w.owner, item_id=later_item, asset_id=asset_id
            )
            await db.commit()
        clips, visuals = await _rows(db, later_item)
        assert clips[0].get("capture") == filmed
        by_asset = {row.library_asset_id: row.capture for row in visuals}
        assert by_asset == {saved_photo: filmed, undated_photo: None}

    async with AsyncSessionLocal() as db:
        # A later, different reading of the same saved clip is that post's own; the catalogue
        # keeps the first one.
        video = await db.get(MediaAsset, saved_video)
        await _attach_saved(db, w, retry_chat, [(video, source)], **elsewhere)
        await db.commit()
        clips, _visuals = await _rows(db, retry_item)
        assert clips[0].get("capture") == elsewhere
        assert (await db.get(MediaAsset, saved_video, populate_existing=True)).capture == filmed
        assert (await db.get(MediaAsset, undated_photo)).capture is None


def _expire(w, sources, *, action: str = "delete", warned: timedelta = timedelta(days=8)) -> dict:
    """Run the approved retention executor over ``sources`` once they have been unused for 100
    days, with a warning ``warned`` ago. ``action="warn"`` approves the warnings only."""
    now = datetime.now(UTC)
    with sync_session() as db:
        # A reference write restarts a source's use clock (trigger 0117): age the sources last.
        for source in sources:
            row = db.get(MediaAssetSource, source.id)
            row.created_at = row.last_used_at = now - timedelta(days=100)
        listed = [("warn", "inactive_library_source_warning", now - warned)]
        if action == "delete":
            listed.append(("delete", "inactive_library_source", now - timedelta(days=1)))
        for kind, reason, at in listed:
            manifest = StorageRetentionManifest(
                status="approved" if kind == action else "completed",
                generated_at=now - timedelta(days=8),
                report_only_until=now - timedelta(days=1),
                approved_at=now - timedelta(hours=1),
                approved_by="pytest",
                summary_json={},
            )
            db.add(manifest)
            db.flush()
            w.manifests.append(manifest.id)
            for source in sources:
                db.add(
                    StorageRetentionEntry(
                        manifest_id=manifest.id,
                        creator_id=w.owner,
                        object_path=source.object_path,
                        object_generation=source.object_generation,
                        action=kind,
                        reason=reason,
                        eligible_at=at,
                        size_bytes=source.byte_count,
                        created_at=at,
                    )
                )
        db.commit()
    return storage_retention.execute_retention_manifest(str(manifest.id))


async def _captures(assets) -> list:
    async with AsyncSessionLocal() as db:
        return [
            (await db.get(MediaAsset, asset.id, populate_existing=True)).capture for asset in assets
        ]


@pytest.mark.asyncio
async def test_expiry_forgets_where_media_was_filmed_but_keeps_when(world, monkeypatch):
    """When an asset's last cloud copy expires, the place goes and the time stays."""
    w = world
    filmed = {
        "capture_time": "2026-12-09T19:30:11Z",
        "coarse_location": {"lat": 48.3, "lon": 14.27},
        "place": {"sub_locality": "Froschberg", "locality": "Linz", "country": "Austria"},
    }
    when = {"capture_time": filmed["capture_time"]}
    where = {key: filmed[key] for key in ("coarse_location", "place")}
    earlier = {"capture_time": "2026-12-09T12:00:00Z"}
    monkeypatch.setattr(settings, "storage_retention_delete_enabled", True)
    monkeypatch.setattr(
        storage_retention.storage,
        "object_metadata_once",
        lambda path, **kwargs: SimpleNamespace(generation=w.objects[path][0]),
    )
    monkeypatch.setattr(storage_retention.storage, "delete_object_generation", MagicMock())

    async with AsyncSessionLocal() as db:
        photos = [
            await _saved_photo(db, w, 60 + index, first_item=uuid.uuid4()) for index in range(5)
        ]
        video, proxy = await _saved_video(db, w, 60, first_chat=w.chats[2])
        original_path = f"users/{w.owner}/library/{video.id}/original.mov"
        w.objects[original_path] = ("900", 1000, "video/quicktime")
        original = MediaAssetSource(
            id=uuid.uuid4(),
            user_id=w.owner,
            asset_id=video.id,
            role="original",
            object_path=original_path,
            object_generation="900",
            byte_count=1000,
            content_type="video/quicktime",
        )
        db.add(original)
        await db.flush()
        # The proxy is in a post: that reference pins it.
        await ingest.reference_library_source(
            db,
            owner_id=w.owner,
            asset_id=video.id,
            source_id=proxy.id,
            creation_thread_id=w.chats[2],
        )
        for (asset, _source), capture in zip(
            photos, (filmed, where, None, earlier, filmed), strict=True
        ):
            (await db.get(MediaAsset, asset.id)).capture = capture
        (await db.get(MediaAsset, video.id)).capture = filmed
        await db.commit()
    (
        (full, full_src),
        (placed, placed_src),
        (undated, undated_src),
        (dated, dated_src),
        (
            control,
            control_src,
        ),
    ) = photos

    # Nothing is cleared before the bytes are gone: delete switched off, a warning without a
    # week's notice, a warn-only manifest, and a video whose other copy is still in a post.
    monkeypatch.setattr(settings, "storage_retention_delete_enabled", False)
    assert _expire(w, [full_src]) == {"deleted": 0, "skipped": 0, "failed": 0}
    monkeypatch.setattr(settings, "storage_retention_delete_enabled", True)
    assert _expire(w, [control_src], warned=timedelta(0)) == {
        "deleted": 0,
        "skipped": 1,
        "failed": 0,
    }
    assert _expire(w, [control_src], action="warn") == {"deleted": 0, "skipped": 0, "failed": 0}
    assert _expire(w, [original, proxy]) == {"deleted": 1, "skipped": 1, "failed": 0}
    assert await _captures([full, control, video]) == [filmed, filmed, filmed]

    with capture_logs() as logs:
        assert _expire(w, [full_src, placed_src, undated_src, dated_src]) == {
            "deleted": 4,
            "skipped": 0,
            "failed": 0,
        }
    assert await _captures([full, placed, undated, dated, control]) == [
        when,
        {},
        None,
        earlier,
        filmed,
    ]
    logged = json.dumps(logs, default=str)
    assert "storage_retention.manifest_executed" in logged
    assert not [word for word in ("Linz", "Froschberg", "48.3", "14.27") if word in logged]

    # The post lets go of the video's proxy, and it expires too: now the video loses its place.
    async with AsyncSessionLocal() as db:
        await db.execute(
            delete(MediaAssetReference).where(MediaAssetReference.asset_id == video.id)
        )
        await db.commit()
    assert _expire(w, [proxy]) == {"deleted": 1, "skipped": 0, "failed": 0}
    assert await _captures([video]) == [when]

    # A later sweep that lists the expired generations again changes nothing.
    assert _expire(w, [full_src, placed_src]) == {"deleted": 0, "skipped": 2, "failed": 0}
    assert await _captures([full, placed]) == [when, {}]

    # Re-saving the same photos revives their assets: the new post gets the time, never a place.
    async with AsyncSessionLocal() as db:
        revived = [
            await _saved_photo(db, w, 60 + index, first_item=uuid.uuid4()) for index in (0, 1, 3)
        ]
        await db.commit()
        assert [asset.id for asset, _ in revived] == [full.id, placed.id, dated.id]
        for asset, _source in revived:
            await project_library_visual(
                db, owner_id=w.owner, item_id=w.items[1], asset_id=asset.id
            )
            await db.commit()
        assert await capture_of(db, await db.get(MediaAsset, placed.id)) is None
        _clips, visuals = await _rows(db, w.items[1])
    assert {row.library_asset_id: row.capture for row in visuals} == {
        full.id: when,
        placed.id: None,
        dated.id: earlier,
    }
    assert await _captures([full, placed]) == [when, {}]
    parts = story_order([], [pool_record(row) for row in visuals])
    assert parts and all(part.place is None for part in parts), parts
