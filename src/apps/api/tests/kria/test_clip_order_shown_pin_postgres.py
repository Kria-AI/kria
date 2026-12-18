"""The order a draft's clip-order card shows is the order its job reads (KRI-1858, prod thread
88edb12f), over the real planner wrapper, worker, approval and dispatch (Postgres).

The scorecard (`scripts/kria/score_fenerbahce_lask_undated.py`) builds the pin by hand; this
module checks the wiring it cannot: `plan_live_turn` stamps `clip_order_shown` on the snapshot
approval binds, the draft card lists exactly it, dispatch hands it to the job, and none of the
fail-open hooks swallowed an error on the way. Only the model seam (`_plan_live_turn`) and the
choice gate are stubbed. Switch off: no pin."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from app.config import settings
from app.database import AsyncSessionLocal
from app.database import engine as async_engine
from app.kria import planner as planner_module
from app.kria.api_schemas import SubmitTurnBody
from app.kria.planner import PlannedKriaTurn
from app.services import clip_order_card as card_mod
from app.services import clip_order_ledger as ledger
from app.services.client_protocol import CLIP_ORDER_CARD_PROTOCOL, set_client_protocol
from app.tasks import kria_runtime as runtime_module
from app.tasks.kria_runtime import run_kria_turn
from tests.kria import test_clip_order_card_turns_postgres as harness

WATCHED = {
    "kria_shown_order_failed",
    "kria_clip_order_card_failed",
    "kria_clip_order_draft_unread",
    "kria_story_order_failed",
}


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    monkeypatch.setattr(settings, "kria_clip_order_ledger_enabled", True)
    monkeypatch.setattr(settings, "kria_brief_binding_enabled", True)
    monkeypatch.setattr(settings, "story_parts_order_enabled", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [True, False])
async def test_the_job_reads_the_order_the_draft_card_showed(
    monkeypatch: pytest.MonkeyPatch, switch: bool
) -> None:
    monkeypatch.setattr(settings, "story_parts_order_enabled", switch)
    warned: list[str] = []
    for module in (planner_module, runtime_module):
        original = module.log.warning

        def _spy(event: str, *a: Any, _original=original, **kw: Any) -> Any:
            warned.append(event)
            return _original(event, *a, **kw)

        monkeypatch.setattr(module.log, "warning", _spy)

    plan = harness._strategy_plan()

    async def _authored(*_a: Any, **_kw: Any) -> PlannedKriaTurn:
        return PlannedKriaTurn(
            plan=plan,
            manifest_hash="a" * 64,
            context_hash="b" * 64,
            client_protocol=CLIP_ORDER_CARD_PROTOCOL,
        )

    async def _no_gate(_db: Any, planned: PlannedKriaTurn, **_kw: Any) -> PlannedKriaTurn:
        return planned

    monkeypatch.setattr(planner_module, "_plan_live_turn", _authored)
    monkeypatch.setattr(planner_module, "_gate_unresolved_choices", _no_gate)

    user_id, thread_id = harness._seed()
    try:
        set_client_protocol(CLIP_ORDER_CARD_PROTOCOL)
        async with AsyncSessionLocal() as db:
            accepted, _ = await harness._submit(
                db,
                user_id,
                thread_id,
                SubmitTurnBody(
                    message="Make the matcha update feel quick but personal",
                    client_event_id=f"draft-{uuid.uuid4().hex}",
                    expected_thread_revision=harness._revision(thread_id),
                ),
            )
        result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
        assert result["status"] == "awaiting_approval", result
        turn_id = accepted.turn_id

        card = harness._draft_event(thread_id).payload[card_mod.CARD_KEY]
        shown = [c["media_id"] for c in card["cards"]]
        assert shown == harness.IDS

        seen = harness._capture_dispatch(monkeypatch, user_id, thread_id)
        decision, _ = await harness._approve(user_id, thread_id, turn_id)
        assert decision.status == "approved"
        await harness._render(turn_id)
        media = seen[-1]["creator_brief_binding"]["media_snapshot"]
        assert ledger.snapshot_order(media) == []
        if switch:
            assert media.get(ledger.SHOWN_SNAPSHOT_KEY) == shown
            assert ledger.snapshot_shown(media) == shown
        else:
            assert ledger.SHOWN_SNAPSHOT_KEY not in media
            assert ledger.snapshot_shown(media) == []
        assert not (set(warned) & WATCHED), warned
    finally:
        await async_engine.dispose()
