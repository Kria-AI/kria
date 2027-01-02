"""The Visuals pool's cap, for every way a row gets in (KRI-1727).

Uploads (``routes/plan_items``) and generated media (pictures, scenes) count the same rows and
take the same lock, the item's row, so an upload and an admission never both take the last
place. Generated media is refused before anything is paid for or rendered (``has_room_sync``)
and checked again where its row is written (``require_room_sync``), because the pool can fill
while a picture or a scene is being made.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models import PlanItem, PlanItemAsset

# No creator should meet it (Emir, 2027-01-02: "keep fal limit only"): it only keeps one video's
# list to a size the app can open. It was 100 to bound analysis spend (plan 005 finding 9).
MAX_POOL_ASSETS = 1000
POOL_RESERVATION_TTL = timedelta(minutes=15)
POOL_RESERVATION_CLEANUP_GRACE = timedelta(minutes=15)
VISUALS_FULL = "visuals_full"


class VisualsFull(ValueError):
    """The item's Visuals already hold ``MAX_POOL_ASSETS`` rows. ``code`` is stable for clients."""

    code = VISUALS_FULL

    def __init__(self) -> None:
        super().__init__(f"Your Visuals are full ({MAX_POOL_ASSETS}). Remove one to add another.")


def counts_toward_capacity(now: datetime):  # noqa: ANN201
    """Count committed assets and only reservations still inside their grace window."""
    reservation_cutoff = now - POOL_RESERVATION_CLEANUP_GRACE
    legacy_cutoff = now - (POOL_RESERVATION_TTL + POOL_RESERVATION_CLEANUP_GRACE)
    return and_(
        PlanItemAsset.status != "deduped",
        # An AI clip, an animation and a sticker cost no analysis, and she may make as many as she
        # wants (`visual_graphics.py`).
        PlanItemAsset.analysis["cutaway"].astext.is_distinct_from("true"),
        PlanItemAsset.analysis["graphic"].astext.is_distinct_from("true"),
        or_(
            PlanItemAsset.status.notin_({"preparing", "promoting"}),
            and_(
                PlanItemAsset.status.in_({"preparing", "promoting"}),
                or_(
                    PlanItemAsset.upload_expires_at >= reservation_cutoff,
                    and_(
                        PlanItemAsset.upload_expires_at.is_(None),
                        PlanItemAsset.created_at >= legacy_cutoff,
                    ),
                ),
            ),
        ),
    )


def occupied_sync(db: Session, item_id: uuid.UUID) -> int:
    """How many places of the item's Visuals are taken, as the upload routes count them."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(PlanItemAsset)
            .where(
                PlanItemAsset.plan_item_id == item_id,
                counts_toward_capacity(datetime.now(UTC)),
            )
        )
        or 0
    )


def has_room_sync(db: Session, item_id: uuid.UUID) -> bool:
    """Is there a place for one more Visual now? A read, to refuse before paying or rendering."""
    return occupied_sync(db, item_id) < MAX_POOL_ASSETS


def require_room_sync(db: Session, item_id: uuid.UUID) -> None:
    """Admission: lock the item's row as the upload routes do, then count. The lock is held
    until the caller's commit, so the row it writes next is the one that took the place."""
    db.execute(select(PlanItem.id).where(PlanItem.id == item_id).with_for_update())
    if occupied_sync(db, item_id) >= MAX_POOL_ASSETS:
        raise VisualsFull()
