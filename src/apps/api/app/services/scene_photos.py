"""Real photos of a named person or place inside generated scenes.

Resolved BEFORE the designer runs, unlike a generated picture (``scene_pictures``): the designer
is offered a photo that already exists, with its size, so a photo style is only ever picked when
there is a photo to draw and a name that matched nothing never becomes a scene about it.

The subject comes from the creator's own words. The proposer names it on an idea, the server
keeps it only when the name sits inside the idea's quote, and ``photo_options`` (Wikimedia,
Wikidata-matched, KRI-1763) finds the files. A wrong face is the worst outcome, so a name that
matches more than one entity, or none, gives no photo at all.

Failure list, written before the code (rows are tests in ``tests/services/test_scene_photos.py``):

  S1  off (``scene_photos_enabled`` false): an idea never carries a photo, a make never fetches.
  S2  the name is not in the idea's quote (a model invention): the photo is dropped, the idea stays
      only if it is still worth a scene without it.
  S3  nobody matches, or the options span more than one entity: no photo.
  S4  Wikimedia is down or slow: no photo for the idea; at a make the scene fails retryably.
  S5  the file is not a JPEG or PNG, is oversized, or does not decode: no photo.
  S6  EXIF rotation is applied and the stored copy is a PNG (the renderer rejects some JPEGs).
  S7  the Visuals pool is full: no photo.
  S8  a retry, Try again or a second scene on the same photo finds the stored asset: no second
      download.
  S9  only ``upload.wikimedia.org`` over https is ever fetched, with no redirect followed.
  S10 a Turkish name matches its quote with İ/ı folded.
  S11 the photo removed from Visuals before the render fails the render (``scene_picture_missing``),
      never an empty box.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
import structlog
from PIL import Image, ImageOps
from sqlalchemy import select

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import PlanItemAsset
from app.pipeline.image_clip import image_has_alpha
from app.services import photo_options as wikimedia
from app.services.generated_image_grounding import generated_image_analysis
from app.services.visual_pool_capacity import VisualsFull, has_room_sync, require_room_sync
from app.text_fold import loose_words

log = structlog.get_logger()

Kind = Literal["person", "place"]
# The id the designer draws the photo by; ``scene_pictures.realize`` swaps it for the asset id.
PHOTO_ID = "photo"
MAX_NAME_CHARS = 80
MAX_BYTES = 12 * 1024 * 1024
MAX_SIDE = 2048
MIN_WIDTH = 700
DOWNLOAD_TIMEOUT_S = 15.0
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scene-photo")


def enabled() -> bool:
    return bool(settings.scene_photos_enabled)


def name_in_quote(name: str, quote: str) -> bool:
    """Whether ``name`` is spoken in ``quote``, as whole words, Turkish letters folded."""
    wanted = loose_words(name)
    spoken = loose_words(quote)
    if not wanted or not spoken:
        return False
    return any(spoken[i : i + len(wanted)] == wanted for i in range(len(spoken) - len(wanted) + 1))


def names_same_person(said: str, full: str) -> bool:
    """Every word she said is a word of the full name (a surname alone, or the whole name)."""
    full_words = set(loose_words(full))
    spoken = loose_words(said)
    return bool(spoken) and all(word in full_words for word in spoken)


@dataclass(frozen=True)
class ScenePhoto:
    asset_id: uuid.UUID
    name: str
    kind: Kind
    width: int
    height: int


def _run(coro):  # noqa: ANN001, ANN202
    """Run a coroutine from sync code on any thread, also one inside a running loop."""
    return _POOL.submit(asyncio.run, coro).result()


def _one_entity(options: list[wikimedia.PhotoOption]) -> list[wikimedia.PhotoOption]:
    return options if options and len({o.entity for o in options}) == 1 else []


def candidates(name: str, kind: Kind) -> list[wikimedia.PhotoOption]:
    """The photos of exactly one entity, widest enough first; empty when unsure (S3, S4)."""
    try:
        found = _run(wikimedia.photo_options(name, kind))
    except Exception:  # noqa: BLE001 - no photo is the answer, never a failed idea
        log.warning("scene_photo_lookup_failed", kind=kind)
        return []
    usable = [o for o in _one_entity(found) if o.width >= MIN_WIDTH]
    # Portrait first (a person fills a tall frame), then the widest.
    return sorted(usable, key=lambda o: (o.height < o.width, -o.width))


def exists(name: str, kind: Kind) -> bool:
    return bool(candidates(name, kind))


def _download(url: str) -> bytes | None:
    safe = wikimedia._upload_url(url)  # noqa: SLF001 - the one validated Wikimedia URL shape
    if safe is None:
        return None
    try:
        with (
            httpx.Client(
                headers={"User-Agent": wikimedia.USER_AGENT},
                timeout=DOWNLOAD_TIMEOUT_S,
                follow_redirects=False,
            ) as client,
            client.stream("GET", safe) as reply,
        ):
            reply.raise_for_status()
            if reply.headers.get("content-type", "").split(";")[0] not in wikimedia.MIME_TYPES:
                return None
            body = bytearray()
            for chunk in reply.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    return None
            return bytes(body)
    except Exception:  # noqa: BLE001
        log.warning("scene_photo_download_failed")
        return None


def _png(raw: bytes) -> tuple[bytes, int, int] | None:
    """The photo upright, at most ``MAX_SIDE`` on its long side, as a PNG (S5, S6)."""
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in {"JPEG", "PNG"}:
                return None
            upright = ImageOps.exif_transpose(image).convert("RGB")
    except Exception:  # noqa: BLE001 - not an image, or a decompression bomb
        return None
    upright.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    upright.save(out, format="PNG", optimize=False)
    return out.getvalue(), upright.width, upright.height


def _key(url: str) -> str:
    return "scene-photo:" + hashlib.sha256(url.encode()).hexdigest()[:40]


def _stored(db, owner_id, item_id, url) -> PlanItemAsset | None:  # noqa: ANN001
    asset = db.scalar(
        select(PlanItemAsset).where(
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.user_id == owner_id,
            PlanItemAsset.client_upload_id == _key(url),
        )
    )
    ready = asset is not None and asset.status == "ready" and asset.kind == "image"
    return asset if ready else None


def _store(owner_id, item_id, option, name: str) -> PlanItemAsset | None:  # noqa: ANN001
    raw = _download(option.photo_url)
    converted = _png(raw) if raw else None
    if converted is None:
        return None
    content, width, height = converted
    digest = hashlib.sha256(content).hexdigest()
    path = f"users/{owner_id}/plan/{item_id}/pool/scene-photo/{digest}.png"
    with sync_session() as db:
        if not has_room_sync(db, item_id):
            return None  # S7, before the bytes are stored
    with tempfile.TemporaryDirectory(prefix="scene-photo-") as directory:
        local = Path(directory) / "photo.png"
        local.write_bytes(content)
        metadata = storage.upload_local_file_immutable(str(local), path, "image/png")
        if not metadata.generation or metadata.size != len(content):
            return None
        transparent = image_has_alpha(str(local))
    with sync_session() as db:
        try:
            require_room_sync(db, item_id)
        except VisualsFull:
            return None
        asset = PlanItemAsset(
            id=uuid.uuid4(),
            user_id=owner_id,
            plan_item_id=item_id,
            kind="image",
            status="ready",
            media_status="ready",
            gcs_path=path,
            gcs_generation=str(metadata.generation),
            upload_content_type="image/png",
            upload_size_bytes=len(content),
            aspect=width / height,
            source_filename="wikimedia.png",
            client_upload_id=_key(option.photo_url),
            content_hash=digest,
            analysis={
                **generated_image_analysis(
                    width=width, height=height, model="wikimedia", prompt=name, title=name
                ),
                "has_alpha": transparent,
                "dims_upright": True,
                # KRI-1774: credits are skipped for now; keep what is needed to add them later.
                "source": "wikimedia",
                "source_url": option.photo_url,
                "entity": option.entity,
            },
            user_context=name,
        )
        db.add(asset)
        db.commit()
        return asset


def fetch(owner_id: uuid.UUID, item_id: uuid.UUID, name: str, kind: Kind) -> ScenePhoto | None:
    """The stored photo of ``name`` for this item: reuse the one already stored (S8), else
    download, convert and store one. None when there is no safe photo or it cannot be stored."""
    if not enabled():
        return None
    for option in candidates(name, kind)[:2]:
        with sync_session() as db:
            asset = _stored(db, owner_id, item_id, option.photo_url)
        if asset is None:
            try:
                asset = _store(owner_id, item_id, option, name)
            except Exception:  # noqa: BLE001 - a lost photo is the scene's problem, not a crash
                log.warning("scene_photo_store_failed", item_id=str(item_id), exc_info=True)
                asset = None
        if asset is not None:
            width, height = _size(asset)
            return ScenePhoto(asset.id, name, kind, width, height)
    return None


def _size(asset: PlanItemAsset) -> tuple[int, int]:
    analysis = asset.analysis or {}
    width = int(analysis.get("width") or 1080)
    height = int(analysis.get("height") or round(width / (asset.aspect or 1)))
    return width, height


__all__ = [
    "MAX_NAME_CHARS",
    "PHOTO_ID",
    "ScenePhoto",
    "candidates",
    "enabled",
    "exists",
    "fetch",
    "name_in_quote",
    "names_same_person",
]
