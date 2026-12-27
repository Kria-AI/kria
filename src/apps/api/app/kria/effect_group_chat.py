"""Chat about one part of a generated moment (KRI-1819): when it is open, and what the copilot sees.

The change itself is `app.services.effect_group_edits`, the same one the phone's inspector makes.
docs/pipelines/video-groups.md, "Changing one part".
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.kria.cutaway_chat import sending_build
from app.models import CreationThread
from app.services import effect_group_edits as edits
from app.services import effect_groups
from app.services.client_protocol import CLIP_GRADE_PROTOCOL, EFFECT_GROUPS_FEATURE


@dataclass(frozen=True)
class Moments:
    section: list[dict[str, Any]]
    # The Visuals a hidden picture comes back from, for the compile check.
    pool: dict[str, Any]


async def view(
    db: AsyncSession, *, thread: CreationThread, item_id: uuid.UUID, variant: dict[str, Any]
) -> Moments | None:
    """The moments of ``variant``, the edit this turn works on. None leaves the prompt as it is:
    without the switch, without a moment, and for a message from a build that has none."""
    if not settings.effect_groups_for(thread.creator_id):
        return None
    groups = [g for g in variant.get(effect_groups.KEY) or [] if effect_groups.known(g)]
    protocol, features = await sending_build(db)
    if not groups or EFFECT_GROUPS_FEATURE not in features:
        return None
    pool = {}
    if edits.hidden_pictures(groups):
        pool = await asyncio.to_thread(_pool, thread.creator_id, item_id, groups)
    rows = effect_groups.variant_rows(variant)
    told = [_group(group, rows) for group in groups]
    if (protocol or 0) < CLIP_GRADE_PROTOCOL:
        _close_colors(told)
    return Moments(told, pool)


def _close_colors(told: list[dict[str, Any]]) -> None:
    """The build she wrote from cannot draw a clip's colours, so chat does not offer them."""
    for child in (c for group in told for c in group["children"] if c["role"] == "grade"):
        for key in edits.GRADE:
            shut = {"edit": edits.UNAVAILABLE, "reason": "not_drawn"}
            child["fields"][key] = {**child["fields"][key], **shut}


def _group(group: effect_groups.Group, rows: effect_groups.Rows) -> dict[str, Any]:
    return {
        "group_id": group["id"],
        "kind": group["kind"],
        "start_s": group["placement"].get("start_s"),
        "end_s": group["placement"].get("end_s"),
        "locale": group.get("locale"),
        "children": [
            {
                "child_id": child["id"],
                "role": child["role"],
                "fields": edits.fields(group, child, rows),
            }
            for child in group["children"]
        ],
    }


def _pool(
    owner_id: uuid.UUID, item_id: uuid.UUID, groups: list[effect_groups.Group]
) -> dict[str, Any]:
    from app.database import sync_session  # noqa: PLC0415
    from app.services.effect_group_inspector import hidden_pool  # noqa: PLC0415

    with sync_session() as db:
        return hidden_pool(db, owner_id, item_id, groups)
