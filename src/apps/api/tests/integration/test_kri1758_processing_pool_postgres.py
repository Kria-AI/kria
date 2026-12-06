"""KRI-1758 against a real database: which pool rows a phone Talking render may still wait for.

`phone_overlay_grounding._load_processing_pool_assets` is the one read the wait depends on
(`generative_build._hold_for_processing_background`). Failure modes it must not have
(`docs/reviews/kri-1758-background-still-processing-failure-modes.md` rows 7, 10, 17): a ready,
failed or removed row counts as still on its way; a row whose analysis deadline has passed (it can
only become `failed`) is waited for; another item's row is returned.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.database import sync_session
from app.models import Job, PlanItem, PlanItemAsset
from app.services.phone_overlay_grounding import _load_processing_pool_assets
from tests.kria.test_render_retry_postgres import seed_failed


def _row(item_id, user_id, *, status, kind="image", deadline_in_s: float | None = None):
    asset_id = uuid.uuid4()
    now = datetime.now(UTC)
    with sync_session() as db:
        db.add(
            PlanItemAsset(
                id=asset_id,
                user_id=user_id,
                plan_item_id=item_id,
                kind=kind,
                gcs_path=f"users/{user_id}/plan/{item_id}/pool/{asset_id}.jpg",
                gcs_generation="42",
                status=status,
                analysis_last_dispatched_at=now - timedelta(seconds=30)
                if deadline_in_s is not None
                else None,
                analysis_deadline_at=now + timedelta(seconds=deadline_in_s)
                if deadline_in_s is not None
                else None,
            )
        )
        db.commit()
    return str(asset_id)


def _other_item(item_id) -> uuid.UUID:
    with sync_session() as db:
        source = db.get(PlanItem, item_id)
        clone = PlanItem(
            **{
                column.name: getattr(source, column.name)
                for column in PlanItem.__table__.columns
                if column.name not in {"id", "created_at", "updated_at"}
            }
        )
        clone.id = uuid.uuid4()
        db.add(clone)
        db.commit()
        return clone.id


def test_only_this_items_rows_that_can_still_become_ready_are_returned():
    seeded = seed_failed()
    with sync_session() as db:
        item_id = db.get(Job, seeded.job_id).content_plan_item_id
    user_id = seeded.user_id
    waiting = {
        _row(item_id, user_id, status="preparing"),
        _row(item_id, user_id, status="promoting"),
        _row(item_id, user_id, status="uploaded"),
        _row(item_id, user_id, status="queued", deadline_in_s=600),
        _row(item_id, user_id, status="analyzing", kind="video", deadline_in_s=300),
    }
    _row(item_id, user_id, status="ready")
    _row(item_id, user_id, status="failed")
    _row(item_id, user_id, status="cleanup_pending")
    _row(item_id, user_id, status="analyzing", deadline_in_s=-5)  # past its deadline
    _row(_other_item(item_id), user_id, status="analyzing", deadline_in_s=300)

    rows = _load_processing_pool_assets(sync_session, job_id=str(seeded.job_id))

    assert {row["id"] for row in rows} == waiting
    assert {row["status"] for row in rows} == {
        "preparing",
        "promoting",
        "uploaded",
        "queued",
        "analyzing",
    }
    assert next(row for row in rows if row["status"] == "analyzing")["kind"] == "video"


def test_a_job_without_a_plan_item_waits_for_nothing():
    assert _load_processing_pool_assets(sync_session, job_id=str(uuid.uuid4())) == []
