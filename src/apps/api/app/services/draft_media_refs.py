"""The stored files an edit's drafts still need (KRI-1817).

A saved video is named in `Job.assembly_plan`. A draft is named nowhere else: the head may show a
clip the creator has not saved, and Undo copies the revision before it back whole. So every check
that lets a file go also reads the drafts whose body is still kept. `prune_kria_drafts` drops the
body of an old revision nothing can return to, and with it the claim on its files.

Only drafts whose text mentions the file are read. Writers of a draft lock its plan item, as the
Visual delete does. The storage sweep holds no such lock and needs none: a file it is asked to
delete has lost its row, so only a kept draft could bring it back, and the sweep reads those.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from typing import Any, Literal

from sqlalchemy import Text, cast, exists, func, or_, select

from app.config import settings
from app.kria.editor_head import is_head_current
from app.models import ContentPlan, CreatorEditDraft, Job, PlanItem
from app.services.effect_groups import restores_asset
from app.services.pool_asset_refs import names_pool_asset


def json_needles(values: Iterable[str]) -> list[str]:
    """``values`` as they appear inside JSON text."""
    return [json.dumps(value, ensure_ascii=False)[1:-1] for value in values if value]


def mentions(column: Any, needles: list[str]) -> Any:
    """SQL: the JSON ``column``'s text holds one of ``needles``.

    A body is turned into text once, however many needles there are: that is nearly all the cost,
    and the storage sweep asks under the creator's media lock. OFFSET 0 keeps Postgres from
    writing the conversion back into every comparison."""
    body = select(cast(column, Text).label("text")).correlate(column.class_).offset(0).lateral()
    return exists(
        select(1)
        .select_from(body)
        .where(or_(*(func.strpos(body.c.text, needle) > 0 for needle in needles)))
        .correlate(column.class_)
    )


def creator_drafts_mentioning(owner_id: uuid.UUID, needles: list[str]) -> Any:
    """The editor payloads of every kept draft of the creator that mentions one of ``needles``."""
    items = (
        select(PlanItem.id)
        .join(ContentPlan, ContentPlan.id == PlanItem.content_plan_id)
        .where(ContentPlan.user_id == owner_id)
    )
    return select(CreatorEditDraft.snapshot_json["editor_payload"]).where(
        CreatorEditDraft.item_id.in_(items),
        CreatorEditDraft.snapshot_json.is_not(None),
        mentions(CreatorEditDraft.snapshot_json, needles),
    )


def item_drafts_mentioning(
    item_id: uuid.UUID, owner_id: uuid.UUID, *, asset_id: str, gcs_path: str
) -> Any:
    """The kept drafts of one post that may name the Visual; `draft_claim` decides. Only the heads
    when history would not keep it for this creator (`keeps_visual`)."""
    drafts = (
        select(CreatorEditDraft)
        .where(
            CreatorEditDraft.item_id == item_id,
            CreatorEditDraft.snapshot_json.is_not(None),
            mentions(CreatorEditDraft.snapshot_json, json_needles((asset_id, gcs_path))),
        )
        .order_by(CreatorEditDraft.is_head.desc())
    )
    if not settings.effect_groups_for(owner_id):
        drafts = drafts.where(CreatorEditDraft.is_head.is_(True))
    return drafts


DraftClaim = Literal["shown", "history"]


def draft_claim(
    drafts: Iterable[CreatorEditDraft], job: Job | None, *, asset_id: str, gcs_path: str
) -> DraftClaim | None:
    """``shown`` when the draft the editor opens now names the Visual, ``history`` when only a
    revision Undo or an approval can return to does, or a group could bring its take back
    (`effect_groups`), None when none does.

    A head on an older render is history: no reader shows it (`editor_head.is_head_current`). So is
    a row marked ``removed``."""
    visual = {"asset_id": asset_id, "gcs_path": gcs_path}
    saved = job.assembly_plan if job is not None else None
    claim: DraftClaim | None = "history" if restores_asset(saved, asset_id) else None
    for draft in drafts:
        payload = (draft.snapshot_json or {}).get("editor_payload")
        if names_pool_asset(payload, **visual):
            if (
                draft.is_head
                and _is_shown(draft, job)
                and names_pool_asset(payload, **visual, skip_removed=True)
            ):
                return "shown"
            claim = "history"
        elif restores_asset(payload, asset_id):
            claim = "history"
    return claim


def keeps_visual(claim: DraftClaim | None, owner_id: uuid.UUID) -> bool:
    """Whether the creator's own delete of the Visual waits for ``claim``. Holding a file for Undo
    alone is new to them, so it is behind the group switch."""
    return claim == "shown" or (claim == "history" and settings.effect_groups_for(owner_id))


def _is_shown(head: CreatorEditDraft, job: Job | None) -> bool:
    if job is None or job.status == "cancelled":
        return False
    variant = next(
        (
            row
            for row in (job.assembly_plan or {}).get("variants") or []
            if isinstance(row, dict) and str(row.get("variant_id") or "") == head.variant_key
        ),
        None,
    )
    return variant is not None and is_head_current(job, variant, head)
