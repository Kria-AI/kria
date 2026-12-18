"""When and where a saved upload was filmed, for every post that reuses it (KRI-1853).

The phone reads the capture once, when the creator picks the file from Photos (KRI-189, KRI-300),
and sends it with that first attach. Reusing a saved upload sends only library ids, so the
catalogue asset keeps the first reading (``MediaAsset.capture``) and every reuse copies it onto
the new post's clip or Visual. An asset saved before that column existed takes it from a post
that still holds the phone's reading, found through the asset's own usage references.

Capture is never read from the stored bytes: with the phone's "Use when and where clips and
photos were taken" setting off nothing is sent, and the server cannot tell that from this bug.

Where it was filmed lasts only as long as the media: when an asset's last cloud copy expires,
``forget_where_filmed`` strips the place and coarse location and keeps the time.
"""

from __future__ import annotations

from pydantic import ValidationError
from sqlalchemy import Text, cast, func, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.kria.media_sources import ClipCapture
from app.models import (
    CreationThread,
    MediaAsset,
    MediaAssetReference,
    MediaAssetSource,
    PlanItem,
    PlanItemAsset,
)
from app.services.job_storage_paths import project_media_reference_lock_key

# Posts read per asset, per lane, when deriving a missing capture.
_POSTS_READ = 20
# The parts of a capture that say where it was filmed.
_WHERE = ("coarse_location", "place")


def parse_capture(raw: object) -> ClipCapture | None:
    """A stored capture blob, or None when it is absent, empty or malformed. Never raises."""
    if not isinstance(raw, dict) or not raw:
        return None
    try:
        capture = ClipCapture.model_validate(raw)
    except ValidationError:
        return None
    return None if capture.is_empty() else capture


def stored_form(capture: ClipCapture) -> dict:
    return capture.model_dump(mode="json", exclude_none=True)


async def capture_of(
    db: AsyncSession, asset: MediaAsset, *, sent: ClipCapture | None = None
) -> ClipCapture | None:
    """The capture for one use of ``asset``: what the phone ``sent`` with this use, else the
    asset's own. The first capture seen is kept on the asset; a stored one, even one emptied when
    its media expired, is never replaced."""
    if asset.kind not in {"video", "image"}:
        return None
    stored = parse_capture(asset.capture)
    if asset.capture is None and (found := sent or await _from_posts(db, asset)) is not None:
        stored = await _remember(db, asset, found)
    return sent or stored


def forget_where_filmed(db: Session, expired: MediaAssetSource) -> None:
    """Strip where ``expired``'s asset was filmed when no other cloud copy of it is left.

    The capture time stays. A capture with nothing left is ``{}``, not NULL, so a later reuse or
    re-save never puts a place back. A no-op on a re-run and on an asset without a place."""
    owner = expired.user_id
    # Under the owner fence, a source or reference written concurrently has either committed
    # (and the statement below sees it) or waits for this transaction.
    db.execute(select(func.pg_advisory_xact_lock(project_media_reference_lock_key(owner))))
    live = select(MediaAssetSource.id).where(
        MediaAssetSource.user_id == owner,
        MediaAssetSource.asset_id == expired.asset_id,
        MediaAssetSource.id != expired.id,
        MediaAssetSource.status.in_(("available", "deleting")),
    )
    stripped = MediaAsset.capture
    for key in _WHERE:
        stripped = stripped.op("-", return_type=JSONB)(cast(key, Text))
    db.execute(
        update(MediaAsset)
        .where(
            MediaAsset.id == expired.asset_id,
            MediaAsset.user_id == owner,
            or_(*(MediaAsset.capture.has_key(key) for key in _WHERE)),
            ~live.exists(),
        )
        .values(capture=stripped)
        .execution_options(synchronize_session=False)
    )


async def _remember(
    db: AsyncSession, asset: MediaAsset, capture: ClipCapture
) -> ClipCapture | None:
    # One statement, so two concurrent attaches cannot both write: the first stored value wins.
    kept = await db.scalar(
        update(MediaAsset)
        .where(
            MediaAsset.id == asset.id,
            MediaAsset.user_id == asset.user_id,
            MediaAsset.capture.is_(None),
        )
        .values(capture=stored_form(capture))
        .returning(MediaAsset.capture)
        .execution_options(synchronize_session=False)
    )
    if kept is None:
        kept = await db.scalar(
            select(MediaAsset.capture).where(
                MediaAsset.id == asset.id, MediaAsset.user_id == asset.user_id
            )
        )
    set_committed_value(asset, "capture", kept)
    return parse_capture(kept)


async def _from_posts(db: AsyncSession, asset: MediaAsset) -> ClipCapture | None:
    """The fullest reading a post of this owner still holds for ``asset``: its Visuals rows and
    the clip assignments of the threads that attached it."""
    owner = asset.user_id
    used = (MediaAssetReference.user_id == owner, MediaAssetReference.asset_id == asset.id)
    found = list(
        await db.scalars(
            select(PlanItemAsset.capture)
            .join(
                MediaAssetReference, MediaAssetReference.plan_item_id == PlanItemAsset.plan_item_id
            )
            .where(
                *used,
                PlanItemAsset.user_id == owner,
                PlanItemAsset.library_asset_id == asset.id,
                PlanItemAsset.capture.is_not(None),
            )
            .order_by(PlanItemAsset.created_at, PlanItemAsset.id)
            .limit(_POSTS_READ)
        )
    )
    threads = await db.scalars(
        select(PlanItem.clip_assignments)
        .join(CreationThread, CreationThread.active_plan_item_id == PlanItem.id)
        .join(MediaAssetReference, MediaAssetReference.creation_thread_id == CreationThread.id)
        .where(*used, CreationThread.creator_id == owner)
        .order_by(MediaAssetReference.created_at, MediaAssetReference.id)
        .limit(_POSTS_READ)
    )
    key = str(asset.id)
    for assignments in threads:
        found.extend(
            row.get("capture")
            for row in assignments or []
            if isinstance(row, dict) and row.get("library_asset_id") == key
        )
    best: ClipCapture | None = None
    for capture in filter(None, map(parse_capture, found)):
        if best is None or _parts(capture) > _parts(best):
            best = capture
    return best


def _parts(capture: ClipCapture) -> int:
    return sum(
        part is not None for part in (capture.capture_time, capture.place, capture.coarse_location)
    )
