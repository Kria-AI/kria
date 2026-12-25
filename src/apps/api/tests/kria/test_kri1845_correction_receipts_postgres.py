"""KRI-1845 item 3 through the real worker: a correction is judged on what it asked.

Prod thread 2ca58f36 (2026-12-16 19:49:40Z, draft revision 8): the creator corrected an earlier
edit with "Sadece altyazıları büyüt"; the brief writer amended the ask that already held "move
the captions up" (asked and done two turns earlier), and the reply read "Kısmen yapıldı" though
everything the correction asked was done. `tests/kria/test_kri1845_receipt_labels.py` replays
that turn's stored diff through the binding; this test drives `run_kria_turn` on Postgres, so it
also proves the worker hands the brief as it stood before the turn to the binding.

Ways it can fail:
 1. the worker never passes the earlier brief, so the amended ask still reads "Partly";
 2. the correction's own new part (bigger) is not checked at all;
 3. the earlier part (move to the top) is credited although this turn broke it.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.kria.brief import BriefRequirement, BriefUpdate
from app.kria.planner import PlannedKriaTurn, adapt_editor_action
from app.models import (
    CreationThreadEvent,
    CreativeBriefVersion,
    CreatorAgentSession,
    Job,
    PlanItem,
)
from app.tasks.kria_runtime import run_kria_turn
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project, _submit

EARLIER_TURN = "787eb0a8-6a80-4596-aeef-2bdfbb522754"


@pytest.fixture(autouse=True)
def _runtime_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)


def _seed_hook_at_the_top() -> tuple[uuid.UUID, uuid.UUID]:
    """A ready edit whose one text sits at the top, and the brief that asked for that."""
    user_id, thread_id, session_id = _seed_runtime_project()
    job_id = uuid.uuid4()
    with sync_session() as db:
        session = db.get(CreatorAgentSession, session_id, with_for_update=True)
        item = db.get(PlanItem, session.plan_item_id, with_for_update=True)
        db.add(
            Job(
                id=job_id,
                user_id=user_id,
                status="variants_ready",
                mode="generative",
                raw_storage_path="",
                selected_platforms=["tiktok"],
                content_plan_item_id=item.id,
                content_plan_ownership_epoch=0,
                all_candidates={"clip_paths": ["users/test/matcha.mp4"]},
                assembly_plan={
                    "variants": [
                        {
                            "variant_id": "original_text",
                            "resolved_archetype": "montage",
                            "render_status": "ready",
                            "render_generation_id": "generation-1",
                            "render_finished_at": "2026-12-16T19:30:00Z",
                            "video_path": "generative-jobs/test/output.mp4",
                            "base_video_path": "generative-jobs/test/base.mp4",
                            "text_elements": [
                                {
                                    "id": "hook",
                                    "text": "Matcha time",
                                    "start_s": 0.0,
                                    "end_s": 2.0,
                                    "role": "generative_intro",
                                    "font_family": "Playfair Display",
                                    "size_px": 72,
                                    "color": "#FFFFFF",
                                    "effect": "static",
                                    "alignment": "center",
                                    "position": "top",
                                }
                            ],
                        }
                    ]
                },
            )
        )
        db.flush()
        item.current_job_id = job_id
        session.target_job_id = job_id
        session.target_variant_id = "original_text"
        session.target_generation_id = "generation-1"
        session.manifest_hash = "a" * 64
        earlier = BriefRequirement(
            id="r1",
            kind="style",
            scope="title",
            description="Move the title to the top",
            facts={},
            source_turn_id=EARLIER_TURN,
        )
        db.add(
            CreativeBriefVersion(
                thread_id=thread_id,
                version=1,
                requirements=[earlier.model_dump(mode="json")],
                source_turn_id=None,
            )
        )
        db.commit()
    return user_id, thread_id


async def _correct(monkeypatch, ops) -> dict:
    user_id, thread_id = _seed_hook_at_the_top()
    plan = adapt_editor_action(reply="Made the title bigger.", request_render=False, ops=ops)

    async def _planned(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        return PlannedKriaTurn(
            plan=plan,
            manifest_hash="a" * 64,
            context_hash="b" * 64,
            brief_updates=(
                BriefUpdate(
                    operation="change",
                    target_requirement_id="r1",
                    expected_version=1,
                    description="Move the title to the top, and make it bigger",
                ),
            ),
            brief_route="editor_ops",
        )

    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    monkeypatch.setattr(settings, "kria_creative_brief_enabled", True)
    monkeypatch.setattr("app.tasks.kria_runtime._plan_with_live_agent", _planned)
    try:
        accepted = await _submit(user_id, thread_id, "No, just make the title bigger", 2)
        result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
        assert result["status"] == "completed"
        with sync_session() as db:
            event = db.execute(
                select(CreationThreadEvent).where(
                    CreationThreadEvent.thread_id == thread_id,
                    CreationThreadEvent.event_type == "draft_applied",
                )
            ).scalar_one()
            return {"content": event.content, **event.payload}
    finally:
        await async_engine.dispose()


def _patch(patch: dict) -> list[dict]:
    return [
        {
            "op": "patch_text",
            "selector": {"ids": ["hook"]},
            "target_ids": ["hook"],
            "expected_count": 1,
            "patch": patch,
        }
    ]


@pytest.mark.asyncio
async def test_a_correction_that_did_what_it_asked_reads_done(monkeypatch):
    payload = await _correct(monkeypatch, _patch({"size_scale": 1.2}))
    [receipt] = payload["requirement_receipts"]
    assert (receipt["requirement_id"], receipt["status"]) == ("r1", "met")
    assert payload["content"].startswith("Done: ")
    assert payload.get("reply_lead") in (None, "Done.")


@pytest.mark.asyncio
async def test_wrong_content_a_correction_that_missed_its_own_ask_is_not_done(monkeypatch):
    payload = await _correct(monkeypatch, _patch({"color": "#FFD60A"}))
    [receipt] = payload["requirement_receipts"]
    assert receipt["status"] != "met"


@pytest.mark.asyncio
async def test_an_earlier_part_this_turn_broke_is_not_done(monkeypatch):
    payload = await _correct(monkeypatch, _patch({"size_scale": 1.2, "position": "bottom"}))
    [receipt] = payload["requirement_receipts"]
    assert receipt["status"] == "partial"
