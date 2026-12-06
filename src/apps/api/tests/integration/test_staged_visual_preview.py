"""The editor must resolve a current AI draft's visual without exposing other assets.

Failure modes: a draft-only visual is absent; an old or foreign draft leaks into a
new edit; a forged asset ID/path exposes another file; or preview reads mutate the draft.
"""

from __future__ import annotations

import uuid

import pytest

from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.models import CreatorEditDraft, Job, PlanItemAsset, User
from tests.kria.test_editor_head_postgres import VARIANT, _seed


@pytest.mark.asyncio
async def test_current_draft_visual_is_available_to_the_native_preview(monkeypatch):
    from app.routes import generative_jobs as gj
    from app.services.staged_visual_preview import staged_visual_native_assets

    user_id, thread_id, item_id, job_id = _seed()
    other_user_id, _, _, _ = _seed()
    asset_id, draft_id = uuid.uuid4(), uuid.uuid4()
    path = f"users/{user_id}/plan/{item_id}/pool/visual.mp4"
    block = {
        "id": "draft-visual",
        "kind": "media",
        "asset_id": str(asset_id),
        "media_kind": "video",
        "src_gcs_path": path,
    }
    with sync_session() as db:
        db.add(
            PlanItemAsset(
                id=asset_id,
                plan_item_id=item_id,
                user_id=user_id,
                kind="video",
                status="ready",
                media_status="ready",
                gcs_path=path,
            )
        )
        db.add(
            CreatorEditDraft(
                id=draft_id,
                creator_id=user_id,
                thread_id=thread_id,
                item_id=item_id,
                variant_key=VARIANT,
                base_job_id=job_id,
                base_generation_id="generation-1",
                draft_revision=1,
                is_head=True,
                snapshot_hash="a" * 64,
                snapshot_json={
                    "kind": "editor",
                    "editor_payload": {"base_generation": "generation-1", "visual_blocks": [block]},
                },
            )
        )
        db.commit()
    try:
        async with AsyncSessionLocal() as db:
            job = await db.get(Job, job_id)
            variant = job.assembly_plan["variants"][0]
            assets = await staged_visual_native_assets(
                db, job, variant, lambda p, ttl: "https://example.test/visual"
            )
            assert [(x["id"], x["kind"]) for x in assets] == [
                ("draft-visual:draft-visual", "visual_block")
            ]
            assert assets[0]["source_url"] == "https://example.test/visual"
            assert not job.assembly_plan["variants"][0].get("visual_blocks")
            monkeypatch.setattr(
                gj, "_timeline_url_signer", lambda: lambda path, ttl: "https://example.test/visual"
            )
            timeline = await gj.get_variant_timeline(
                str(job_id), VARIANT, await db.get(User, user_id), db
            )
            assert any(asset.id == "draft-visual:draft-visual" for asset in timeline.native_assets)

            head = await db.get(CreatorEditDraft, draft_id)
            head.base_generation_id = "stale-generation"
            assert (
                await staged_visual_native_assets(
                    db, job, variant, lambda p, ttl: "https://example.test/visual"
                )
                == []
            )
            head.base_generation_id = "generation-1"
            head.creator_id = other_user_id
            assert (
                await staged_visual_native_assets(
                    db, job, variant, lambda p, ttl: "https://example.test/visual"
                )
                == []
            )
            head.creator_id = user_id
            head.snapshot_json = {
                "kind": "editor",
                "editor_payload": {
                    "base_generation": "generation-1",
                    "visual_blocks": [{**block, "src_gcs_path": "users/other/private.mp4"}],
                },
            }
            assert (
                await staged_visual_native_assets(
                    db, job, variant, lambda p, ttl: "https://example.test/visual"
                )
                == []
            )
            await db.rollback()
    finally:
        await async_engine.dispose()
