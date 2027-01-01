"""Read-only preview sources for visuals in the current editor draft."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.kria.editor_head import is_head_current
from app.models import CreatorEditDraft, Job, PlanItemAsset


async def staged_visual_native_assets(
    db: AsyncSession, job: Job, variant: dict, sign_url: Callable[[str, int], str]
) -> list[dict]:
    """Return only owned, ready media named by this generation's current draft."""
    if job.content_plan_item_id is None or not variant.get("variant_id"):
        return []
    head = (
        await db.execute(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == job.content_plan_item_id,
                CreatorEditDraft.creator_id == job.user_id,
                CreatorEditDraft.variant_key == variant["variant_id"],
                CreatorEditDraft.base_job_id == job.id,
                CreatorEditDraft.is_head.is_(True),
            )
        )
    ).scalar_one_or_none()
    if head is None or not is_head_current(job, variant, head):
        return []
    snapshot = head.snapshot_json
    if not isinstance(snapshot, dict) or snapshot.get("kind") != "editor":
        return []
    payload = snapshot.get("editor_payload")
    if not isinstance(payload, dict):
        return []
    from app.services.generated_scenes import (  # noqa: PLC0415
        require_scene_alpha_client,
        require_visual_graphics_client,
    )
    from app.services.phone_sources import SCENE_ALPHA_SUFFIX  # noqa: PLC0415

    require_scene_alpha_client(payload.get("media_overlays"))
    sections = payload.get("sections")
    blocks = payload.get("visual_blocks")
    if blocks is None and isinstance(sections, dict):
        blocks = sections.get("visual_blocks")
    if not isinstance(blocks, list):
        return []
    require_visual_graphics_client(blocks)

    candidates = []
    for block in blocks:
        if not isinstance(block, dict) or block.get("kind") != "media":
            continue
        block_id, path = block.get("id"), block.get("src_gcs_path")
        if not isinstance(block_id, str) or not block_id or not isinstance(path, str):
            continue
        try:
            asset_id = uuid.UUID(str(block.get("asset_id")))
        except (ValueError, TypeError, AttributeError):
            continue
        candidates.append((block, block_id, path, asset_id))
    if not candidates:
        return []
    assets = (
        await db.execute(
            select(PlanItemAsset).where(
                PlanItemAsset.id.in_({row[3] for row in candidates}),
                PlanItemAsset.plan_item_id == job.content_plan_item_id,
                PlanItemAsset.user_id == job.user_id,
                or_(PlanItemAsset.status == "ready", PlanItemAsset.media_status == "ready"),
            )
        )
    ).scalars()
    owned = {asset.id: asset for asset in assets}
    result = []
    for block, block_id, path, asset_id in candidates:
        asset = owned.get(asset_id)
        if asset is None or asset.gcs_path != path or asset.kind != block.get("media_kind"):
            continue
        try:
            url = sign_url(asset.gcs_path, 60)
        except Exception:  # noqa: BLE001 - an unavailable asset must not break the timeline read
            continue
        result.append(
            {
                "id": f"{block_id}:{block_id}",
                "kind": "visual_block",
                "media_id": "visual-" + hashlib.sha256(asset.gcs_path.encode()).hexdigest(),
                "source_url": url,
                **({"preserve_alpha": True} if path.endswith(SCENE_ALPHA_SUFFIX) else {}),
            }
        )
    return result
