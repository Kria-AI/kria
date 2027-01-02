"""Generated scenes: a checked scene document becomes a ready video in the creator's Visuals.

A scene is asset generation, not a video render: no Job, no provider call, and the creator's
edit is still rendered on the phone. One ``GeneratedMediaOperation`` (capability ``scene``)
carries it. Contract and lifecycle: docs/pipelines/generated-scenes.md.

    pending --claim--> rendering --admit--> ready
    pending | rendering --refused, render, storage, kill switch--> failed
    rendering --its frames fail the look (KRI-1732)--> failed (scene_frames_failed)
    rendering, lease expired (worker died) --claim again, at most twice--> rendering
    pending | rendering, older than STALE_AFTER --reconcile--> failed (scene_render_lost)
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TypeVar

import structlog
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, func, literal, select, text
from sqlalchemy.orm import Session

from app import storage
from app.config import settings
from app.models import GeneratedMediaOperation, PlanItemAsset
from app.pipeline.canvas import PORTRAIT, Canvas
from app.pipeline.scene_doc import SCENE_FPS, SceneDoc, check_scene_doc
from app.services.generated_media_admission import sweep_operations
from app.services.phone_sources import SCENE_ALPHA_SUFFIX
from app.services.visual_pool_capacity import VISUALS_FULL, has_room_sync, require_room_sync

log = structlog.get_logger()

GENERATED_SCENE_SOURCE = "generated_scene"
MAX_SCENE_BYTES = 64 * 1024 * 1024
# A `rendering` claim older than the task's hard time limit belongs to a worker that died.
CLAIM_LEASE = timedelta(seconds=480)
MAX_RENDER_ATTEMPTS = 2
# Past the broker's 1900 s redelivery and one more full attempt, nothing will finish it.
STALE_AFTER = timedelta(minutes=45)
_DURATION_SLACK_S = 0.1
_Row = TypeVar("_Row")


def is_generated_scene(analysis: object) -> bool:
    """A Visuals row Kria rendered from a scene document. It was made for one passage, so it
    shows only where it is placed: every reader that picks Visuals on its own skips it, and it
    never goes to paid re-analysis. Which reader skips it: ``tests/test_scene_pool_readers.py``."""
    return isinstance(analysis, dict) and analysis.get("source") == GENERATED_SCENE_SOURCE


def not_a_scene() -> ColumnElement[bool]:
    """``is_generated_scene`` in SQL, negated: a row with no analysis is not a scene."""
    return PlanItemAsset.analysis["source"].astext.is_distinct_from(GENERATED_SCENE_SOURCE)


def without_scenes(rows: Iterable[_Row]) -> list[_Row]:
    """The Visuals rows (or row dicts) that are not scenes, in their order."""
    return [
        row
        for row in rows
        if not is_generated_scene(
            row.get("analysis") if isinstance(row, dict) else getattr(row, "analysis", None)
        )
    ]


def scene_video_path(
    owner_id: object,
    item_id: object,
    operation_id: object,
    sha256: str,
    *,
    transparent: bool = False,
) -> str:
    """Where a scene's MP4 lives: its operation's folder under the owner's pool prefix. A
    see-through scene carries the alpha suffix the phone keys its mask track on (KRI-1713)."""
    suffix = SCENE_ALPHA_SUFFIX if transparent else ".mp4"
    return f"users/{owner_id}/plan/{item_id}/pool/{operation_id}/{sha256}{suffix}"


_SCENE_PATH = re.compile(
    r"users/[^/]+/plan/[^/]+/pool/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[0-9a-f]{64}"
    rf"(?:{re.escape(SCENE_ALPHA_SUFFIX)}|\.mp4)"
)


def is_scene_video_path(path: object) -> bool:
    """Does an editor card show a scene? Only ``scene_video_path`` writes this shape (an upload
    is ``pool/{id}-{name}``, a generated picture ``.png``), so a card is known without a read."""
    return isinstance(path, str) and _SCENE_PATH.fullmatch(path) is not None


class SceneRefused(ValueError):
    """Why a scene was not started. ``code`` is stable for callers and clients."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


# A remake or fallback of a scene whose frames failed is part of the scene she started: it neither
# counts against nor is refused by GENERATED_SCENES_DAILY_LIMIT (KRI-1732).
FOLLOW_UP_STAGES = ("remake", "fallback")


class FrameCheckAsk(BaseModel):
    """What the render task looks at the made scene against (KRI-1732), and which look it is.
    ``design`` is the designer's input, so a remake or the fallback can be made from the
    operation alone; empty for an Edit words render, which has neither."""

    model_config = ConfigDict(extra="forbid")
    stage: Literal["first", "remake", "fallback", "words"]
    idea: str = Field(min_length=1, max_length=600)
    language: str = Field(default="", max_length=8)
    # None for a scene made before the thread's first video (KRI-1716): the item owns the look.
    job_id: uuid.UUID | None = None
    design: dict[str, Any] = Field(default_factory=dict)
    # KRI-1773: "speech" when the scene set kept the scene's window on the video's speech clock.
    # None: before the first video (the clip's own seconds), or a release before KRI-1773 (the
    # take's own seconds), so a scene in flight across the deploy is placed where it meant.
    clock: Literal["speech"] | None = None


class SceneRequest(BaseModel):
    """One scene to make. ``client_event_id`` makes a repeat find the first operation."""

    model_config = ConfigDict(extra="forbid")
    client_event_id: uuid.UUID
    prompt: str = Field(min_length=1, max_length=1500)
    title: str = Field(default="", max_length=200)
    scene: dict[str, Any]
    # KRI-1714: what happened to the pictures the design asked for (`scene_pictures.realize`).
    pictures: dict[str, Any] | None = None
    # KRI-1732: None renders and admits the scene unchecked, as before.
    frame_check: FrameCheckAsk | None = None


def generated_scenes_available(user_id: object) -> bool:
    """May this account make and place scenes now: its switch, and the full-screen video card
    a Talking edit needs for it (a Save refuses a new video card without that gate)."""
    from app.services.phone_rollout import phone_subtitled_video_overlays_supported  # noqa: PLC0415

    return bool(
        settings.generated_scenes_for(user_id)
        and settings.phone_subtitled_fullscreen_overlays_enabled
        and phone_subtitled_video_overlays_supported()
    )


def scene_alpha_client_supported() -> bool:
    from app.services.client_protocol import (  # noqa: PLC0415
        SCENE_ALPHA_FEATURE,
        SCENE_ALPHA_PROTOCOL,
        current_client_features,
        current_client_protocol,
    )

    protocol = current_client_protocol() or 0
    return protocol >= SCENE_ALPHA_PROTOCOL and SCENE_ALPHA_FEATURE in current_client_features()


def require_scene_alpha_client(cards: object) -> None:
    """An older phone would draw the color track alone over the take."""
    from fastapi import HTTPException  # noqa: PLC0415

    from app.services.client_protocol import in_http_request  # noqa: PLC0415

    if not in_http_request() or not isinstance(cards, list):
        return
    if (
        any(
            isinstance(card, dict)
            and isinstance(path := card.get("src_gcs_path"), str)
            and path.endswith(SCENE_ALPHA_SUFFIX)
            for card in cards
        )
        and not scene_alpha_client_supported()
    ):
        raise HTTPException(426, "Update Kria to play transparent scenes")


def require_visual_graphics_client(blocks: object) -> None:
    """The same for the Visuals lane: an app before `visualGraphics` shows the picture there
    without its mask, so it covers her video (KRI-1830, row G2)."""
    from fastapi import HTTPException  # noqa: PLC0415

    from app.services.client_protocol import (  # noqa: PLC0415
        VISUAL_GRAPHICS_FEATURE,
        current_client_features,
        in_http_request,
    )

    if not in_http_request() or not isinstance(blocks, list):
        return
    if VISUAL_GRAPHICS_FEATURE not in current_client_features() and any(
        str(block.get("src_gcs_path")).endswith(SCENE_ALPHA_SUFFIX)
        for block in blocks
        if isinstance(block, dict)
    ):
        raise HTTPException(426, "Update Kria to play animations over your clips")


def scene_segments_client_supported() -> bool:
    """Does the calling build lock and preview a scene that is its own part of the video
    (KRI-1737)? A request names ``sceneSegments``; a chat turn's worker reads the sending
    build's protocol."""
    from app.services.client_protocol import (  # noqa: PLC0415
        SCENE_SEGMENTS_FEATURE,
        current_client_features,
        current_client_protocol,
        in_http_request,
    )

    protocol = current_client_protocol()
    return bool(
        protocol is not None
        and protocol >= settings.scene_segments_min_client_protocol
        and (not in_http_request() or SCENE_SEGMENTS_FEATURE in current_client_features())
    )


def scene_segments_available(user_id: object) -> bool:
    """May a made scene pause this account's Talking take (KRI-1715): scenes are available and
    the build locks and previews a scene that is its own part of the video."""
    return generated_scenes_available(user_id) and scene_segments_client_supported()


def scene_clips_available(user_id: object) -> bool:
    """May this account start a scene as a clip of a Montage (KRI-1717): scenes are available, the
    account is in ``scene_clips_user_ids``, and the calling build is at
    ``scene_clips_min_client_protocol`` and names ``sceneClips`` (a chat turn's worker reads the
    sending build's protocol). It gates the offer and a new make only: a scene already placed keeps
    its Undo and its Save whatever this says."""
    from app.services.client_protocol import (  # noqa: PLC0415
        SCENE_CLIPS_FEATURE,
        current_client_features,
        current_client_protocol,
        in_http_request,
    )

    protocol = current_client_protocol()
    return bool(
        generated_scenes_available(user_id)
        and settings.scene_clips_for(user_id)
        and protocol is not None
        and protocol >= settings.scene_clips_min_client_protocol
        and (not in_http_request() or SCENE_CLIPS_FEATURE in current_client_features())
    )


def scenes_started_today(db: Session, owner_id) -> int:  # noqa: ANN001
    """Scenes started in 24 hours, failed ones included, remakes and fallbacks not
    (`FOLLOW_UP_STAGES`). A scene refused because her Visuals filled while it was made is not
    counted either (KRI-1727): she gets nothing for it, and its Retry is counted instead."""
    stage = GeneratedMediaOperation.request_metadata["frame_check"]["stage"].astext
    return db.scalar(
        select(func.count())
        .select_from(GeneratedMediaOperation)
        .where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.capability == "scene",
            GeneratedMediaOperation.created_at > func.now() - timedelta(hours=24),
            func.coalesce(stage, literal("first")).notin_(FOLLOW_UP_STAGES),
            GeneratedMediaOperation.failure_code.is_distinct_from(VISUALS_FULL),
        )
    )


def scenes_left_today(db: Session, owner_id) -> bool:  # noqa: ANN001
    """Under ``GENERATED_SCENES_DAILY_LIMIT`` (`scenes_started_today`). The scene set asks before
    it pays for a design; ``request_scene`` decides under its lock."""
    most = settings.generated_scenes_daily_limit
    return most is None or scenes_started_today(db, owner_id) < most


def _one_line(value: str, limit: int) -> str:
    return " ".join(value.split())[:limit].strip()


def request_scene(db: Session, *, owner_id, item_id, body: SceneRequest):
    """Start one scene, or return the operation this ``client_event_id`` already started.

    Checks the document before anything is stored, so a refused document costs no render.
    Raises ``SceneRefused``; the plan item's ownership errors stay ``ValueError``.
    """
    from app.services.generated_media import owned_item  # noqa: PLC0415

    if not generated_scenes_available(owner_id):
        raise SceneRefused("scenes_unavailable", "Generated scenes are unavailable")
    owned_item(db, owner_id, item_id)
    # A request without pictures or a frame check keeps the digest it had before they existed.
    unset = {name for name in ("pictures", "frame_check") if not getattr(body, name)}
    digest_body = body.model_dump(mode="json", exclude=unset or None)
    digest = hashlib.sha256(json.dumps(digest_body, sort_keys=True).encode()).hexdigest()
    # One lock per creator: the daily count and the new row are one decision.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"generated-scene:{owner_id}"},
    )
    existing = db.scalar(
        select(GeneratedMediaOperation).where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.client_event_id == str(body.client_event_id),
        )
    )
    if existing is not None:
        if existing.request_digest != digest:
            raise SceneRefused(
                "idempotency_conflict", "Idempotency key reused with different input"
            )
        db.commit()
        if existing.state == "pending":
            # The first publish may be lost after the row committed; a claim makes a repeat safe.
            try:
                _enqueue(existing.id)
            except Exception:
                log.warning("generated_scene_republish_failed", operation_id=str(existing.id))
        return existing
    check = check_scene_doc(body.scene)
    if not check.ok:
        raise SceneRefused(
            "scene_check_failed",
            "; ".join(f"{e.code} at {e.path}: {e.message}" for e in check.errors),
        )
    assert check.doc is not None
    from app.services import scene_pictures  # noqa: PLC0415

    refused = scene_pictures.refusal(db, owner_id, item_id, check.doc.asset_ids())
    if refused is not None:
        raise SceneRefused(refused, "A scene draws only her own generated pictures, at most two")
    follow_up = body.frame_check is not None and body.frame_check.stage in FOLLOW_UP_STAGES
    if not follow_up and not scenes_left_today(db, owner_id):
        raise SceneRefused("scene_limit_reached", "That's all the scenes for today")
    if not has_room_sync(db, item_id):
        raise SceneRefused(VISUALS_FULL, "Her Visuals are full, so a scene has no place to go")
    operation = GeneratedMediaOperation(
        user_id=owner_id,
        plan_item_id=item_id,
        client_event_id=str(body.client_event_id),
        request_digest=digest,
        capability="scene",
        state="pending",
        editable_title=body.title or None,
        request_metadata={
            "prompt": body.prompt,
            "repairs": [issue.code for issue in check.repairs],
            "render_attempts": 0,
            **({"pictures": body.pictures} if body.pictures else {}),
            **(
                {"frame_check": body.frame_check.model_dump(mode="json")}
                if body.frame_check
                else {}
            ),
        },
        scene_doc=check.doc.model_dump(mode="json"),
    )
    db.add(operation)
    db.commit()
    try:
        _enqueue(operation.id)
    except Exception:
        log.error("generated_scene_enqueue_failed", operation_id=str(operation.id), exc_info=True)
        operation.state = "failed"
        operation.failure_code = "enqueue_failed"
        db.commit()
    return operation


def _enqueue(operation_id: uuid.UUID) -> None:
    from app.tasks.scene_render import SCENE_RENDER_QUEUE, render_generated_scene  # noqa: PLC0415

    render_generated_scene.apply_async(args=[str(operation_id)], queue=SCENE_RENDER_QUEUE)


def enqueue_poster(asset_id: uuid.UUID) -> None:
    """The Visuals grid's poster, made by the same task that backfills any video's. Best effort:
    the maintenance sweep makes a missing one later."""
    from app.tasks.autoplace import generate_pool_asset_preview  # noqa: PLC0415

    try:
        generate_pool_asset_preview.apply_async(
            args=[str(asset_id)], queue=settings.pool_asset_analysis_queue
        )
    except Exception:  # noqa: BLE001
        log.warning("generated_scene_poster_enqueue_failed", asset_id=str(asset_id))


@dataclass(frozen=True)
class Claim:
    operation_id: uuid.UUID
    owner_id: uuid.UUID
    item_id: uuid.UUID
    attempt: int
    doc: dict[str, Any]
    prompt: str
    title: str
    frame_check: dict[str, Any] | None = None
    # The look a redelivered render already paid for (KRI-1732), reused when its frames match.
    frames: dict[str, Any] | None = None


@dataclass(frozen=True)
class Busy:
    """Another delivery holds a live claim; ask again once its lease runs out."""

    retry_in_s: float


def _fail(operation: GeneratedMediaOperation, code: str) -> None:
    operation.state = "failed"
    operation.failure_code = code


def claim_scene(db: Session, operation_id: uuid.UUID) -> Claim | Busy | None:
    """Take the render for this delivery, or say why not (None: nothing left to do)."""
    operation = db.get(
        GeneratedMediaOperation, operation_id, with_for_update=True, populate_existing=True
    )
    if operation is None or operation.capability != "scene":
        return None
    if operation.state not in {"pending", "rendering"}:
        return None
    if not generated_scenes_available(operation.user_id):
        _fail(operation, "scenes_disabled")
        db.commit()
        return None
    attempts = int(operation.request_metadata.get("render_attempts") or 0)
    if operation.state == "rendering":
        held_for = db.scalar(select(func.now())) - operation.updated_at
        if held_for < CLAIM_LEASE:
            db.rollback()
            return Busy((CLAIM_LEASE - held_for).total_seconds() + 5)
        if attempts >= MAX_RENDER_ATTEMPTS:
            _fail(operation, "scene_render_lost")
            db.commit()
            return None
    attempt = attempts + 1
    operation.state = "rendering"
    operation.failure_code = None
    operation.request_metadata = {**operation.request_metadata, "render_attempts": attempt}
    db.commit()
    return Claim(
        operation_id=operation.id,
        owner_id=operation.user_id,
        item_id=operation.plan_item_id,
        attempt=attempt,
        doc=dict(operation.scene_doc or {}),
        prompt=str(operation.request_metadata.get("prompt") or ""),
        title=operation.editable_title or "",
        frame_check=operation.request_metadata.get("frame_check"),
        frames=operation.request_metadata.get("frames"),
    )


def _held(db: Session, claim: Claim) -> GeneratedMediaOperation | None:
    """The operation, locked, if this delivery still holds its claim."""
    operation = db.get(
        GeneratedMediaOperation, claim.operation_id, with_for_update=True, populate_existing=True
    )
    if (
        operation is None
        or operation.state != "rendering"
        or operation.request_metadata.get("render_attempts") != claim.attempt
    ):
        return None
    return operation


def record_frames(db: Session, claim: Claim, record: dict[str, Any]) -> bool:
    """Keep the look on the operation before anything is stored; a failed look fails the
    operation (``scene_frames_failed``) so the scene never becomes a Visual. False: this
    delivery no longer holds the claim."""
    from app.services.scene_frame_check import FRAMES_FAILED  # noqa: PLC0415

    operation = _held(db, claim)
    if operation is None:
        db.commit()
        return False
    operation.request_metadata = {**operation.request_metadata, "frames": record}
    if record["status"] == "fail":
        _fail(operation, FRAMES_FAILED)
    db.commit()
    return True


def fail_claim(db: Session, claim: Claim, code: str) -> None:
    operation = _held(db, claim)
    if operation is not None:
        _fail(operation, code)
    db.commit()


@dataclass(frozen=True)
class SceneVideo:
    """What admission measured on the encoded MP4, the same facts a pool video records."""

    sha256: str
    byte_count: int
    duration_s: float
    codec: str
    pix_fmt: str
    canvas: Canvas = PORTRAIT


def inspect_scene_video(path: Path, doc: dict[str, Any]) -> SceneVideo:
    drawn = SceneDoc.model_validate(doc)
    video = inspect_full_screen_video(path, drawn.canvas)
    expected = drawn.duration_frames / SCENE_FPS
    if abs(video.duration_s - expected) > _DURATION_SLACK_S:
        raise ValueError("scene video duration does not match its document")
    return video


def inspect_full_screen_video(
    path: Path, canvas: Canvas = PORTRAIT, *, max_bytes: int = MAX_SCENE_BYTES
) -> SceneVideo:
    """Refuse a file the phone could not compose, so a bad one fails here and never at bind.

    The bind-time checks (`probed_phone_video`) run on these exact bytes, plus what a
    full-screen scene must be: upright 1080x1920, or the ``canvas`` of a landscape clip.
    """
    from app.pipeline.probe import probe_video  # noqa: PLC0415
    from app.services.phone_visuals import probed_phone_video  # noqa: PLC0415

    size = path.stat().st_size
    if not 0 < size <= max_bytes:
        raise ValueError("scene video size is out of bounds")
    facts = probed_phone_video(path)
    if (facts["width"], facts["height"], facts["orientation_degrees"]) != (
        canvas.width,
        canvas.height,
        0,
    ):
        raise ValueError(f"scene video is not an upright {canvas.width}x{canvas.height} frame")
    probe = probe_video(str(path))
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    return SceneVideo(
        sha256=digest,
        byte_count=size,
        duration_s=facts["duration_s"],
        codec=probe.codec,
        pix_fmt=probe.pix_fmt,
        canvas=canvas,
    )


def scene_analysis(
    video: SceneVideo, *, prompt: str, title: str, cutaway: bool = False, graphic: bool = False
) -> dict[str, Any]:
    """The pool row's analysis. A scene never goes through pool analysis: what it shows is
    what its document says, so it is ready the moment it is stored. ``cutaway`` marks a video a
    model made. It has no document, and its prompt is ours: it is named by its ``title`` only."""
    description = _one_line(title, 120) or ("" if cutaway else _one_line(prompt, 120))
    return {
        "source": GENERATED_SCENE_SOURCE,
        **({"cutaway": True} if cutaway else {}),
        **({"graphic": True} if graphic else {}),
        "width": video.canvas.width,
        "height": video.canvas.height,
        "display_width": video.canvas.width,
        "display_height": video.canvas.height,
        "rotation_degrees": 0,
        "duration_s": video.duration_s,
        "has_audio": False,
        "video_codec": video.codec,
        "pix_fmt": video.pix_fmt,
        "subject": description,
        "description": description,
        **({} if cutaway else {"generation_prompt": _one_line(prompt, 500)}),
    }


def store_scene_video(claim: Claim, local: Path, video: SceneVideo) -> storage.ObjectMetadata:
    path = scene_video_path(
        claim.owner_id,
        claim.item_id,
        claim.operation_id,
        video.sha256,
        transparent=claim.doc["background"]["type"] == "transparent",
    )
    return store_verified_video(local, path, sha256=video.sha256)


def store_verified_video(local: Path, path: str, *, sha256: str) -> storage.ObjectMetadata:
    metadata = storage.upload_local_file_immutable(str(local), path, "video/mp4")
    if not metadata.generation or metadata.size != local.stat().st_size:
        raise ValueError("scene storage identity mismatch")
    with tempfile.TemporaryDirectory(prefix="scene-verify-") as directory:
        stored = Path(directory) / "stored.mp4"
        storage.download_generation_to_file(path, str(stored), generation=str(metadata.generation))
        with stored.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != sha256:
                raise ValueError("scene stored digest mismatch")
    return metadata


def admit_scene(
    db: Session, claim: Claim, video: SceneVideo, metadata: storage.ObjectMetadata
) -> GeneratedMediaOperation | None:
    """Write the Visuals row and mark the operation ready, once, for the claim that holds it.

    Raises ``VisualsFull`` when the pool filled while the scene was made (KRI-1727). The item's
    row is locked first, as the upload routes lock it, then the operation."""
    require_room_sync(db, claim.item_id)
    operation = _held(db, claim)
    if operation is None:
        db.commit()
        return None
    graphic = ((claim.frame_check or {}).get("design") or {}).get("graphic") is True
    add_scene_visual(
        db, operation, video, metadata, prompt=claim.prompt, title=claim.title, graphic=graphic
    )
    operation.state = "ready"
    operation.failure_code = None
    db.commit()
    return operation


def add_scene_visual(
    db: Session,
    operation: GeneratedMediaOperation,
    video: SceneVideo,
    metadata: storage.ObjectMetadata,
    *,
    prompt: str,
    title: str,
    cutaway: bool = False,
    graphic: bool = False,
) -> None:
    """Add the stored video's ready Visuals row. The caller moves the operation and commits."""
    asset = PlanItemAsset(
        id=uuid.uuid4(),
        user_id=operation.user_id,
        plan_item_id=operation.plan_item_id,
        kind="video",
        status="ready",
        media_status="ready",
        gcs_path=metadata.path,
        gcs_generation=str(metadata.generation),
        upload_content_type="video/mp4",
        upload_size_bytes=video.byte_count,
        aspect=video.canvas.width / video.canvas.height,
        duration_s=video.duration_s,
        source_filename="scene.mp4",
        content_hash=video.sha256,
        analysis=scene_analysis(
            video, prompt=prompt, title=title, cutaway=cutaway, graphic=graphic
        ),
        user_context=title or None,
    )
    db.add(asset)
    db.flush([asset])
    operation.asset_id = asset.id
    operation.output_path = metadata.path
    operation.output_generation = str(metadata.generation)
    operation.mime_type = "video/mp4"
    operation.content_sha256 = video.sha256
    operation.duration_s = video.duration_s


def reconcile_scenes(db: Session, *, now: datetime | None = None) -> int:
    """Fail scenes nothing will finish. The caller commits."""
    cutoff = (now or datetime.now(UTC)) - STALE_AFTER
    return sweep_operations(
        db,
        GeneratedMediaOperation.capability == "scene",
        GeneratedMediaOperation.state.in_(("pending", "rendering")),
        GeneratedMediaOperation.updated_at < cutoff,
        state="failed",
        failure_code="scene_render_lost",
    )


@dataclass(frozen=True)
class SceneSource:
    """What a made scene was made from, so it can be remade or reworded (KRI-1713)."""

    operation_id: uuid.UUID
    doc: dict[str, Any]
    prompt: str
    title: str


def scene_source(db: Session, *, owner_id, item_id, asset_id: uuid.UUID) -> SceneSource:
    operation = db.scalar(
        select(GeneratedMediaOperation).where(
            GeneratedMediaOperation.asset_id == asset_id,
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.capability == "scene",
        )
    )
    if operation is None or operation.scene_doc is None:
        raise ValueError("Scene not found")
    return SceneSource(
        operation_id=operation.id,
        doc=operation.scene_doc,
        prompt=str(operation.request_metadata.get("prompt") or ""),
        title=operation.editable_title or "",
    )
