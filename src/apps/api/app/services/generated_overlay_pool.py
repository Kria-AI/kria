"""The generated media a phone Talking edit may place as picture cards (KRI-1253, KRI-1706).

Two kinds, each behind its own switch:

* an image a tapped ``generated_overlay`` card made, once the creator accepted it in the native
  review (``accept_generated_media`` marks the operation accepted;
  ``KRIA_SUGGESTION_GENERATED_OVERLAY_ENABLED``);
* a ready generated scene (``services/generated_scenes``), which the creator asked for, so there
  is no separate review (``GENERATED_SCENES_ENABLED`` and its account list). ``add_overlay``
  places a scene only full screen.

Both are ready rows in the item's Visuals pool, and both are placed in two steps that share
this module's rule:

* the planner lists them as ``overlays.asset_pool`` so the agent can ``add_overlay`` them, and
  the compile handler resolves the card's ``src_gcs_path`` from the same rows;
* a Save that posts a card on one pins it first (`pin_generated_overlays_for_commit`), because
  ``phone_subtitled_editor._overlays_from_sections`` accepts only a visual the job has pinned.

The suggestion pool stays empty when both switches are off. An explicit Visuals save can
also pin an owned, accepted picture version when image generation is enabled for that account.
This does not add the version to chat suggestions.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.models import GeneratedMediaOperation, PlanItemAsset
from app.services.generated_scenes import generated_scenes_available
from app.services.phone_subtitled_editor import is_phone_subtitled_editor_variant, pinned_visual

MAX_POOL_ROWS = 6
NOT_IN_POOL = "generated_overlay_not_in_pool"
UNAVAILABLE = "generated_overlay_unavailable"

PoolKind = Literal["image", "scene"]
# The Visuals row kind each pool kind is pinned as.
_ROW_KIND: dict[PoolKind, str] = {"image": "image", "scene": "video"}


@dataclass(frozen=True)
class PoolAsset:
    gcs_path: str
    kind: PoolKind
    duration_s: float | None = None


def enabled_for(variant: dict[str, Any] | None, user_id: object) -> bool:
    return bool(
        variant is not None
        and is_phone_subtitled_editor_variant(variant)
        and (
            settings.kria_suggestion_generated_overlay_enabled
            or generated_scenes_available(user_id)
        )
    )


def _library_image_save(user_id: object) -> bool:
    from app.services.client_protocol import current_client_features, current_client_protocol
    from app.services.generated_media import generated_images_available

    return "visualLibraryEditing" in current_client_features() and generated_images_available(
        user_id, current_client_protocol()
    )


def pins_for(variant: dict[str, Any] | None, user_id: object) -> bool:
    """May a Save of ``variant`` pin the generated media its cards show: a Talking edit's
    pool as above, and a Voiceover edit's scenes (KRI-1717). Chat's own pool stays Talking."""
    from app.services.scene_host import scene_host  # noqa: PLC0415

    return (
        bool(
            variant and is_phone_subtitled_editor_variant(variant) and _library_image_save(user_id)
        )
        or enabled_for(variant, user_id)
    ) or bool(scene_host(variant) == "voiceover" and generated_scenes_available(user_id))


def _statement(  # noqa: ANN202
    item_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    ids: Collection[uuid.UUID] = (),
    paths: Collection[str] = (),
    library_save: bool = False,
):
    """The newest ``MAX_POOL_ROWS`` rows chat may place; with ``ids`` or ``paths``, exactly those
    rows however old, for a card that already shows one (a Save, a changed scene's Undo)."""
    kinds = []
    if settings.kria_suggestion_generated_overlay_enabled or (
        library_save and paths and _library_image_save(user_id)
    ):
        kinds.append(
            and_(
                GeneratedMediaOperation.capability.in_(("image", "image_edit")),
                GeneratedMediaOperation.request_metadata["accepted"].astext == "true",
                PlanItemAsset.kind == "image",
            )
        )
    if generated_scenes_available(user_id):
        # A cutaway's take belongs to its own words, so only a caller that names it may have it.
        made = ("scene", "video") if ids or paths else ("scene",)
        kinds.append(
            and_(GeneratedMediaOperation.capability.in_(made), PlanItemAsset.kind == "video")
        )
    if not kinds:
        return None
    statement = (
        select(PlanItemAsset)
        .join(GeneratedMediaOperation, GeneratedMediaOperation.asset_id == PlanItemAsset.id)
        .where(
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.user_id == user_id,
            GeneratedMediaOperation.state == "ready",
            or_(*kinds),
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.user_id == user_id,
            PlanItemAsset.status == "ready",
            PlanItemAsset.deduplicated_to_asset_id.is_(None),
        )
        .order_by(PlanItemAsset.created_at.desc(), PlanItemAsset.id.desc())
    )
    if ids:
        return statement.where(PlanItemAsset.id.in_(list(ids)))
    if paths:
        return statement.where(PlanItemAsset.gcs_path.in_(list(paths)))
    return statement.limit(MAX_POOL_ROWS)


def _rows(assets: Any) -> list[dict[str, Any]]:
    rows = []
    for asset in assets:
        subject = " ".join(str(asset.user_context or "").split())[:60]
        scene = asset.kind == "video"
        rows.append(
            {
                "id": str(asset.id),
                "kind": "scene" if scene else "image",
                "gcs_path": asset.gcs_path,
                **({"subject": subject} if subject else {}),
                **({"duration_s": round(float(asset.duration_s), 3)} if scene else {}),
            }
        )
    return rows


async def load_pool(
    db: AsyncSession,
    item_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    paths: Collection[str] = (),
    library_save: bool = False,
) -> list[dict]:
    statement = _statement(item_id, user_id, paths=paths, library_save=library_save)
    if statement is None:
        return []
    async with db.begin_nested():
        assets = (await db.execute(statement)).scalars().all()
    return _rows(assets)


def load_pool_sync(
    db: Session,
    item_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    ids: Collection[uuid.UUID] = (),
    paths: Collection[str] = (),
    library_save: bool = False,
) -> list[dict]:
    statement = _statement(item_id, user_id, ids=ids, paths=paths, library_save=library_save)
    return [] if statement is None else _rows(db.execute(statement).scalars().all())


def pool_by_asset_id(rows: list[dict]) -> dict[str, PoolAsset]:
    return {
        row["id"]: PoolAsset(row["gcs_path"], row["kind"], row.get("duration_s")) for row in rows
    }


def _library_image_variant(job: Any, variant_id: str) -> bool:
    from app.routes.generative_jobs import _find_variant

    variant = _find_variant(job, variant_id)
    return bool(variant and is_phone_subtitled_editor_variant(variant))


def _unpinned_posted_paths(job: Any, variant_id: str, payload: Any) -> set[str]:
    """The card paths a Save posts that the job has not pinned (empty unless the lane is open)."""
    if "media_overlays" not in getattr(payload, "model_fields_set", ()):
        return set()
    posted = getattr(payload, "media_overlays", None)
    if not posted:
        return set()
    from app.routes.generative_jobs import _find_variant  # noqa: PLC0415
    from app.services.phone_sources import PHONE_VISUALS_FIELD  # noqa: PLC0415

    if not pins_for(_find_variant(job, variant_id), job.user_id):
        return set()
    plan = job.assembly_plan or {}
    pinned = {row.get("gcs_path") for row in plan.get(PHONE_VISUALS_FIELD) or []}
    paths = {
        card.get("src_gcs_path") if isinstance(card, dict) else getattr(card, "src_gcs_path", None)
        for card in posted
    }
    return {path for path in paths if path} - pinned


async def pin_generated_overlays_for_commit(
    db: AsyncSession, job: Any, variant_id: str, payload: Any, *, plan_item_id: uuid.UUID
) -> None:
    """Pin the generated media a Save places as cards; a no-op for any other Save."""
    from app.services.phone_speaker_background import (
        pin_pool_visual_for_background,  # noqa: PLC0415
    )

    paths = _unpinned_posted_paths(job, variant_id, payload)
    if not paths:
        return
    for row in await load_pool(
        db,
        plan_item_id,
        job.user_id,
        paths=paths,
        library_save=_library_image_variant(job, variant_id),
    ):
        if row["gcs_path"] in paths and pinned_visual(job.assembly_plan or {}, row["id"]) is None:
            await pin_pool_visual_for_background(
                db,
                job,
                plan_item_id=plan_item_id,
                media_id=row["id"],
                kind=_ROW_KIND[row["kind"]],
                not_in_pool=NOT_IN_POOL,
                unavailable=UNAVAILABLE,
            )


def pin_generated_overlays_for_commit_sync(
    db: Session, job: Any, variant_id: str, payload: Any, *, plan_item_id: uuid.UUID
) -> None:
    from app.services.phone_speaker_background import (  # noqa: PLC0415
        pin_pool_visual_for_background_sync,
    )

    paths = _unpinned_posted_paths(job, variant_id, payload)
    if not paths:
        return
    for row in load_pool_sync(
        db,
        plan_item_id,
        job.user_id,
        paths=paths,
        library_save=_library_image_variant(job, variant_id),
    ):
        if row["gcs_path"] in paths and pinned_visual(job.assembly_plan or {}, row["id"]) is None:
            pin_pool_visual_for_background_sync(
                db,
                job,
                plan_item_id=plan_item_id,
                media_id=row["id"],
                kind=_ROW_KIND[row["kind"]],
                not_in_pool=NOT_IN_POOL,
                unavailable=UNAVAILABLE,
            )
