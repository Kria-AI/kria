"""A chat that has already been shown "Which photos go on top of a video?" (KRI-1879).

Production asks that card once, before approval, in a montage with photos and videos while
PHONE_TIMED_CARDS_ENABLED is on (it is, since 2026-10-26; recorded in the prod snapshot by
KRI-1879). A journey about something else starts after it: the card is in the thread and the
creator typed on, so it is never asked again and every photo keeps playing full screen
(`app.kria.photo_placement_ask`). The card itself is tested in test_photo_placement_question.py.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.database import sync_session
from app.kria.photo_placement import PHOTO_OVERLAY_OP
from app.kria.photo_placement_ask import PHOTO_OVERLAY_KEY, photo_overlay_asked
from app.models import CreationThread, CreationThreadEvent, PlanItemAsset
from app.services.clip_selection import build_clip_question

QUESTION = "Which photos go on top of a video?"


def mark_photo_card_asked(thread_id: uuid.UUID) -> None:
    """Append the card as the server writes it (an assistant reply carrying `clip_question`
    with the one `photo_overlay` category over the item's ready photos, nothing picked)."""
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        photos = [
            f"asset-{asset_id}"
            for asset_id in db.scalars(
                select(PlanItemAsset.id)
                .where(
                    PlanItemAsset.plan_item_id == thread.active_plan_item_id,
                    PlanItemAsset.kind == "image",
                    PlanItemAsset.status == "ready",
                )
                .order_by(PlanItemAsset.created_at, PlanItemAsset.id)
            )
        ]
        question = build_clip_question(
            [
                {
                    "key": PHOTO_OVERLAY_KEY,
                    "label": "On top of a video",
                    "op": PHOTO_OVERLAY_OP,
                    "candidate_media_ids": photos,
                    "suggested_media_ids": [],
                }
            ],
            media_kinds=dict.fromkeys(photos, "image"),
        )
        assert question is not None, "no ready photo to offer"
        last = db.scalar(
            select(func.max(CreationThreadEvent.sequence)).where(
                CreationThreadEvent.thread_id == thread_id
            )
        )
        thread.revision = int(thread.revision) + 1
        db.add(
            CreationThreadEvent(
                thread_id=thread_id,
                sequence=(last or 0) + 1,
                revision=thread.revision,
                role="assistant",
                event_type="assistant_response",
                content=QUESTION,
                payload={"clip_question": question},
            )
        )
        db.commit()
    assert photo_overlay_asked([("assistant", {"clip_question": question})])


def is_photo_card(event: CreationThreadEvent) -> bool:
    """The seeded card, for a test that counts the replies of its own turns."""
    return photo_overlay_asked([(event.role, event.payload)])
