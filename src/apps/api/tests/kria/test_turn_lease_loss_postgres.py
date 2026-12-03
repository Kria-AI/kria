"""A chat turn whose worker lost its lease is answered at once, once (KRI-1744, real Postgres).

Prod, 2026-12-03: two turns took 147 s and 958 s. Both finished on `lease_epoch` 2: the
first run lost its 15 s lease, its commit found the lease gone and returned "ignored" with
no log line, and nothing ran the turn again until the once-a-minute reconciler, itself
queued on the same starved machine. Each test drives `submit_turn`, `run_kria_turn` and
the reconciler, and asserts what the creator sees: one reply, without waiting a sweep.
Only the planner is stubbed; the broker publish is recorded instead of sent.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid

import pytest
from sqlalchemy import select
from structlog.testing import capture_logs

from app.agents._schemas.creator_agent import CreativeStrategy, ProposeStrategy
from app.config import settings
from app.database import sync_session
from app.kria import (  # noqa: F401 - imported before the lease clock runs
    editor_repair,
    research_preview,
)
from app.kria.planner import PlannedKriaTurn, adapt_creator_action
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentApproval,
    CreatorAgentTurn,
    PlanItem,
)
from app.tasks import kria_runtime as rt
from tests.kria.test_runtime_postgres_integration import (
    _lapse_lease,
    _record_publishes,
    _seed_runtime_project,
)
from tests.kria.test_turn_auto_continue_postgres import _sweep_first
from tests.kria.test_turn_follow_up_postgres import _reply, _send


@pytest.fixture(autouse=True)
def _runtime_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)


def _turn(turn_id: str) -> CreatorAgentTurn:
    with sync_session() as db:
        return db.get(CreatorAgentTurn, uuid.UUID(turn_id))


def _replies(thread_id: uuid.UUID, turn_id: str) -> list[str]:
    with sync_session() as db:
        rows = db.execute(
            select(CreationThreadEvent).where(
                CreationThreadEvent.thread_id == thread_id,
                CreationThreadEvent.role == "assistant",
            )
        ).scalars()
        return [row.event_type for row in rows if (row.payload or {}).get("turn_id") == turn_id]


def _approvals(turn_id: str) -> int:
    with sync_session() as db:
        return len(
            db.execute(
                select(CreatorAgentApproval.id).where(
                    CreatorAgentApproval.turn_id == uuid.UUID(turn_id)
                )
            ).all()
        )


def _strategy() -> PlannedKriaTurn:
    return PlannedKriaTurn(
        plan=adapt_creator_action(
            ProposeStrategy(
                kind="propose_strategy",
                strategy=CreativeStrategy(
                    direction="guided_story",
                    edit_format="day_vlog",
                    audio_strategy="licensed_music",
                    pacing="fast",
                    render_program="guided",
                    selected_media_ids=[],
                    rationale="Open on the whisk and end on the packed order.",
                ),
                summary="Open on the whisk and finish on the packed order.",
            )
        ),
        manifest_hash="a" * 64,
        context_hash="b" * 64,
    )


def _hold_plan_item_through_a_sweep(
    item_id: uuid.UUID, held: threading.Event, swept: list[object]
) -> None:
    """Another writer (an editor Save, a render) holds the plan item the draft commit locks,
    and the Beat sweep fires after the lease's 2 s but before the lock is let go."""
    with sync_session() as db:
        db.execute(select(PlanItem).where(PlanItem.id == item_id).with_for_update())
        held.set()
        time.sleep(3)
        try:
            swept.append(rt._reconcile_kria_turns_body())  # noqa: SLF001 - the advisory lock is shared by xdist
        except Exception as error:  # noqa: BLE001 - reported by the test, not swallowed
            swept.append(error)
        time.sleep(1.5)
        db.rollback()


@pytest.mark.asyncio
async def test_the_draft_commit_keeps_its_lease_while_it_waits_for_a_row_lock(monkeypatch) -> None:  # noqa: ANN001
    """The commit waits on a plan-item lock for longer than the whole lease, and a sweep runs.

    The draft commit locks the turn row last, so during that wait nothing stops the
    reconciler from taking a lease that is no longer renewed. Before: the sweep reset the
    finished turn to pending, the commit threw the plan away ("ignored"), and the turn ran
    again, a second paid planner call. `now()` alone cannot expire the lease mid-wait (it is
    the transaction's start); the reclaim is what loses it.
    """
    monkeypatch.setattr(settings, "kria_turn_lease_seconds", 2)
    monkeypatch.setattr(rt, "_LEASE_HEARTBEAT_SECONDS", 0.25)
    monkeypatch.setattr(rt, "_settle_dispatched_executions", lambda _ids: 0)
    user_id, thread_id, _ = _seed_runtime_project()
    with sync_session() as db:
        item_id = db.get(CreationThread, thread_id).active_plan_item_id
    accepted = await _send(user_id, thread_id, "Make the matcha update feel quick")
    _sweep_first(uuid.UUID(accepted.turn_id))
    held = threading.Event()
    swept: list[object] = []

    async def _planned(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        threading.Thread(
            target=_hold_plan_item_through_a_sweep, args=(item_id, held, swept), daemon=True
        ).start()
        assert held.wait(5)
        return _strategy()

    monkeypatch.setattr(rt, "_plan_with_live_agent", _planned)
    published = _record_publishes(monkeypatch)

    result = await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id)

    assert len(swept) == 1
    assert isinstance(swept[0], dict), swept[0]
    assert result == {"turn_id": accepted.turn_id, "status": "awaiting_approval"}
    turn = _turn(accepted.turn_id)
    assert (turn.status, turn.lease_epoch, turn.abandoned_claims) == ("awaiting_approval", 1, 0)
    assert [accepted.turn_id] not in published


@pytest.mark.asyncio
async def test_a_draft_commit_never_lands_on_a_lease_the_sweep_took(monkeypatch) -> None:  # noqa: ANN001
    """The heartbeat itself stalled (a starved process), so the sweep does take the lease.

    Before: the commit read the turn before its locks and checked the lease on that cached
    copy, so it committed the draft onto a turn the sweep had already reset and republished.
    After: the commit sees the reset, writes nothing, and the sweep's delivery answers once.
    """
    monkeypatch.setattr(settings, "kria_turn_lease_seconds", 2)
    monkeypatch.setattr(rt, "_LEASE_HEARTBEAT_SECONDS", 60)
    monkeypatch.setattr(rt, "_settle_dispatched_executions", lambda _ids: 0)
    user_id, thread_id, _ = _seed_runtime_project()
    with sync_session() as db:
        item_id = db.get(CreationThread, thread_id).active_plan_item_id
    accepted = await _send(user_id, thread_id, "Make the matcha update feel quick")
    _sweep_first(uuid.UUID(accepted.turn_id))
    held = threading.Event()
    swept: list[object] = []

    async def _planned(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        if not swept:
            threading.Thread(
                target=_hold_plan_item_through_a_sweep, args=(item_id, held, swept), daemon=True
            ).start()
            assert held.wait(5)
        return _strategy()

    monkeypatch.setattr(rt, "_plan_with_live_agent", _planned)
    published = _record_publishes(monkeypatch)

    with capture_logs() as logs:
        first = await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id)
    assert isinstance(swept[0], dict), swept[0]
    assert first == {"turn_id": accepted.turn_id, "status": "ignored"}
    assert _approvals(accepted.turn_id) == 0
    assert published.count([accepted.turn_id]) == 1
    lost = [entry for entry in logs if entry["event"] == "kria_turn_lease_lost"]
    assert [(entry["status"], entry["lapsed"], entry["expired_s"]) for entry in lost] == [
        ("pending", False, None)
    ]

    second = await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id)

    assert second == {"turn_id": accepted.turn_id, "status": "awaiting_approval"}
    turn = _turn(accepted.turn_id)
    assert (turn.status, turn.lease_epoch, turn.abandoned_claims) == ("awaiting_approval", 2, 1)
    assert _approvals(accepted.turn_id) == 1
    assert published.count([accepted.turn_id]) == 1


@pytest.mark.asyncio
async def test_a_lease_lost_while_planning_reruns_the_turn_at_once(monkeypatch) -> None:  # noqa: ANN001
    """The lease ran out while the planner worked (a starved machine, a stalled heartbeat).

    Before: the commit returned "ignored", logged nothing and published nothing, so the
    turn sat in "Thinking" until the reconciler's next sweep found the lapsed lease.
    """
    user_id, thread_id, _ = _seed_runtime_project()
    accepted = await _send(user_id, thread_id, "Use this wording")
    runs: list[int] = []

    async def _planned(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        runs.append(1)
        if len(runs) == 1:
            _lapse_lease(uuid.UUID(accepted.turn_id))
        return _reply("Done, the wording is in.")

    monkeypatch.setattr(rt, "_plan_with_live_agent", _planned)
    published = _record_publishes(monkeypatch)

    with capture_logs() as logs:
        first = await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id)
        assert published == [[accepted.turn_id]]
        second = await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id)

    assert (first["status"], second["status"]) == ("requeued", "completed")
    assert published == [[accepted.turn_id]]
    turn = _turn(accepted.turn_id)
    assert (turn.status, turn.lease_epoch, turn.abandoned_claims) == ("completed", 2, 1)
    assert _replies(thread_id, accepted.turn_id) == ["assistant_response"]
    lost = [entry for entry in logs if entry["event"] == "kria_turn_lease_lost"]
    assert len(lost) == 1
    assert lost[0]["turn_id"] == accepted.turn_id
    assert (lost[0]["lease_epoch"], lost[0]["current_epoch"]) == (1, 1)
    assert (lost[0]["status"], lost[0]["lapsed"]) == ("planning", True)
    assert lost[0]["expired_s"] > 0
    abandoned = [entry for entry in logs if entry["event"] == "kria_turn_lease_abandoned"]
    assert [(entry["turn_id"], entry["abandoned_claims"]) for entry in abandoned] == [
        (accepted.turn_id, 1)
    ]


@pytest.mark.asyncio
async def test_a_lease_lost_on_every_run_stops_after_three_runs(monkeypatch) -> None:  # noqa: ANN001
    """Each run can pay for a Main Creator call, so a lease lost every time is not a loop."""
    user_id, thread_id, _ = _seed_runtime_project()
    accepted = await _send(user_id, thread_id, "Top 3 players, pop up each photo")

    async def _always_lapses(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        _lapse_lease(uuid.UUID(accepted.turn_id))
        return _reply("Done.")

    monkeypatch.setattr(rt, "_plan_with_live_agent", _always_lapses)
    published = _record_publishes(monkeypatch)

    statuses = []
    for _ in range(4):
        result = await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id)
        statuses.append(result["status"])

    assert statuses == ["requeued", "requeued", "requeued", "failed"]
    assert published == [[accepted.turn_id]] * 3
    turn = _turn(accepted.turn_id)
    assert (turn.status, turn.abandoned_claims) == ("failed", 3)
    assert turn.error["code"] == "runtime_turn_claims_exhausted"
    assert _replies(thread_id, accepted.turn_id) == ["assistant_error"]


@pytest.mark.asyncio
async def test_the_republish_and_the_reconciler_both_delivered_give_one_reply(monkeypatch) -> None:  # noqa: ANN001
    """The reconciler also finds the lapsed lease and publishes the turn a second time."""
    user_id, thread_id, _ = _seed_runtime_project()
    accepted = await _send(user_id, thread_id, "Place overlays")
    _sweep_first(uuid.UUID(accepted.turn_id))
    runs: list[int] = []

    async def _planned(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        runs.append(1)
        if len(runs) == 1:
            _lapse_lease(uuid.UUID(accepted.turn_id))
        return _reply("Placed them.")

    monkeypatch.setattr(rt, "_plan_with_live_agent", _planned)
    published = _record_publishes(monkeypatch)

    first = await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id)
    monkeypatch.setattr(rt, "_settle_dispatched_executions", lambda _ids: 0)
    rt._reconcile_kria_turns_body()  # noqa: SLF001 - the advisory lock is shared by xdist
    deliveries = [args for args in published if args == [accepted.turn_id]]
    results = [await asyncio.to_thread(rt.run_kria_turn.run, accepted.turn_id) for _ in deliveries]

    assert first["status"] == "requeued"
    assert len(deliveries) == 2
    assert sorted(result["status"] for result in results) == ["completed", "ignored"]
    turn = _turn(accepted.turn_id)
    assert (turn.status, turn.lease_epoch, turn.abandoned_claims) == ("completed", 2, 1)
    assert _replies(thread_id, accepted.turn_id) == ["assistant_response"]
