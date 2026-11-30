"""KRI-1682 (Zero-wait C3): `/delta` carries the state a phone used to read after it.

Real Postgres, real routes. The carried projection, approval and draft head must be the
bytes the separate routes return for the same revision, so they cannot drift; an account
the flag does not admit, or a phone that does not ask, gets today's delta byte for byte.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import event, select

from app.agents._schemas.creator_agent import CreativeStrategy, ProposeStrategy
from app.auth import get_current_user
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.kria.api_schemas import ApprovalDecisionBody, SubmitTurnBody
from app.kria.planner import PlannedKriaTurn, adapt_creator_action
from app.kria.runtime import approval_fingerprint, decide_approval, submit_turn
from app.main import app
from app.models import CreationThread, CreatorAgentApproval, CreatorAgentSession, Job, PlanItem
from app.tasks.content_plan_build import DispatchResult
from app.tasks.kria_runtime import execute_kria_approval, run_kria_turn
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project

# Every key a delta has carried since before KRI-1682, in the order the server writes them.
DELTA_KEYS = [
    "thread_id",
    "runtime_version",
    "status",
    "thread_revision",
    "events",
    "after_sequence",
    "next_after_sequence",
    "before_sequence",
    "previous_before_sequence",
    "has_more",
]
CARRY_ALL = "projection,approval,draft"


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    monkeypatch.setattr(settings, "kria_delta_carries_state_enabled", False)
    monkeypatch.setattr(settings, "kria_delta_carries_state_user_ids", [])
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def _admit(monkeypatch: pytest.MonkeyPatch, user_id: uuid.UUID) -> None:
    monkeypatch.setattr(settings, "kria_delta_carries_state_enabled", True)
    monkeypatch.setattr(settings, "kria_delta_carries_state_user_ids", [str(user_id)])


async def _get(user_id: uuid.UUID, path: str) -> httpx.Response:
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=user_id, email="qa@test.local"
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(path)
    assert response.status_code == 200, response.text
    return response


@contextmanager
def _counted_queries():
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):  # noqa: ANN001, ANN002
        statements.append(statement)

    event.listen(async_engine.sync_engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", record)


async def _pending_approval_thread(monkeypatch: pytest.MonkeyPatch):
    """A runtime-v2 chat whose turn wrote a draft and a pending approval, plus the cursor
    the phone held before that turn's events."""

    user_id, thread_id, session_id = _seed_runtime_project()
    plan = adapt_creator_action(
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
    )

    async def _planned(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        return PlannedKriaTurn(plan=plan, manifest_hash="a" * 64, context_hash="b" * 64)

    monkeypatch.setattr("app.tasks.kria_runtime._plan_with_live_agent", _planned)
    async with AsyncSessionLocal() as db:
        accepted, _ = await submit_turn(
            db,
            thread_id=thread_id,
            creator_id=user_id,
            body=SubmitTurnBody(
                message="Make the matcha update feel quick but personal",
                client_event_id=f"carry-{uuid.uuid4().hex}",
                expected_thread_revision=2,
            ),
        )
    assert await asyncio.to_thread(run_kria_turn.run, accepted.turn_id) == {
        "turn_id": accepted.turn_id,
        "status": "awaiting_approval",
    }
    with sync_session() as db:
        approval = db.execute(
            select(CreatorAgentApproval).where(
                CreatorAgentApproval.turn_id == uuid.UUID(accepted.turn_id)
            )
        ).scalar_one()
        db.expunge(approval)
    # The seed holds events 0 and 1; the phone had read those.
    return user_id, thread_id, session_id, approval, 1


@pytest.mark.asyncio
async def test_unadmitted_or_unasked_delta_is_todays_bytes(monkeypatch) -> None:
    user_id, thread_id, _, _, cursor = await _pending_approval_thread(monkeypatch)
    plain = f"/creation-threads/{thread_id}/delta?after_sequence={cursor}"
    asked = f"{plain}&carry={CARRY_ALL}&known_revision=0"

    today = (await _get(user_id, plain)).content
    assert list(json.loads(today)) == DELTA_KEYS
    assert json.loads(today)["events"], "the turn's events are in this delta"
    # Flag off: asking changes nothing.
    assert (await _get(user_id, asked)).content == today
    # Flag on for someone else: nothing either.
    _admit(monkeypatch, uuid.uuid4())
    assert (await _get(user_id, asked)).content == today
    # Admitted but not asking: nothing either.
    _admit(monkeypatch, user_id)
    assert (await _get(user_id, plain)).content == today
    # The bootstrap read of a runtime-v2 thread is a delta too, and never carries.
    bootstrap = await _get(user_id, f"/creation-threads/{thread_id}")
    assert list(bootstrap.json()) == DELTA_KEYS


@pytest.mark.asyncio
async def test_carried_state_equals_the_separate_reads_for_the_same_revision(monkeypatch) -> None:
    user_id, thread_id, _, approval, cursor = await _pending_approval_thread(monkeypatch)
    _admit(monkeypatch, user_id)

    delta = (
        await _get(
            user_id,
            f"/creation-threads/{thread_id}/delta?after_sequence={cursor}"
            f"&carry={CARRY_ALL}&known_revision=2",
        )
    ).json()
    carried = delta["carried"]
    assert list(delta)[: len(DELTA_KEYS)] == DELTA_KEYS
    requested = [e for e in delta["events"] if e["event_type"] == "approval_requested"]
    assert requested and requested[-1]["payload"]["approval_id"] == str(approval.id)

    projection = (await _get(user_id, f"/creation-threads/{thread_id}?projection=full")).json()
    approval_read = (
        await _get(user_id, f"/creation-threads/{thread_id}/approvals/{approval.id}")
    ).json()
    draft = (await _get(user_id, f"/creation-threads/{thread_id}/draft")).json()

    assert carried["projection"] == projection
    assert carried["projection"]["revision"] == delta["thread_revision"]
    assert carried["approval"] == approval_read
    assert carried["draft"] == draft


@pytest.mark.asyncio
async def test_carried_projection_runs_the_full_reads_repairs(monkeypatch) -> None:
    """After an approval dispatches, the item names a job the thread row has not projected
    yet. The full read repairs that; a carried projection that skipped the repair would show
    no job where the separate read shows one."""

    user_id, thread_id, session_id, approval, _ = await _pending_approval_thread(monkeypatch)
    with sync_session() as db:
        revision = db.get(CreationThread, thread_id).revision
        item_id = db.get(CreatorAgentSession, session_id).plan_item_id
    cursor_before_approval = (
        await _get(user_id, f"/creation-threads/{thread_id}/delta?after_sequence=-1")
    ).json()["next_after_sequence"]
    async with AsyncSessionLocal() as db:
        await decide_approval(
            db,
            thread_id=thread_id,
            approval_id=approval.id,
            creator_id=user_id,
            decision="approve",
            body=ApprovalDecisionBody(
                expected_thread_revision=revision,
                expected_draft_revision=approval.draft_revision,
                expected_approval_fingerprint=approval_fingerprint(approval),
            ),
        )

    def _dispatch(*_args, **_kwargs) -> DispatchResult:  # noqa: ANN002, ANN003
        with sync_session() as db:
            item = db.get(PlanItem, item_id, with_for_update=True)
            job = Job(
                user_id=user_id,
                status="queued",
                mode="generative",
                raw_storage_path="",
                selected_platforms=["tiktok"],
                content_plan_item_id=item.id,
                content_plan_ownership_epoch=0,
                assembly_plan={"variants": []},
            )
            db.add(job)
            db.flush()
            item.current_job_id = job.id
            db.commit()
            return DispatchResult("dispatched", job_id=str(job.id))

    monkeypatch.setattr("app.tasks.content_plan_build.dispatch_item_render_for", _dispatch)
    dispatched = await asyncio.to_thread(execute_kria_approval.run, str(approval.id))
    assert dispatched["status"] == "dispatched"

    with sync_session() as db:
        assert db.get(CreationThread, thread_id).active_job_id is None, "a repair is pending"

    _admit(monkeypatch, user_id)
    delta = (
        await _get(
            user_id,
            f"/creation-threads/{thread_id}/delta?after_sequence={cursor_before_approval}"
            f"&carry=projection&known_revision={revision}",
        )
    ).json()
    assert delta["events"], "the approval and its dispatch wrote events"
    assert set(delta["carried"]) == {"projection"}, "only what the phone asked for"
    carried = delta["carried"]["projection"]
    with sync_session() as db:
        repaired = db.get(CreationThread, thread_id).active_job_id
    assert repaired is not None, "the carried read ran the full read's repair"
    assert carried["active_job_id"] == str(repaired)
    assert carried["job"]["id"] == str(repaired)
    # Each full read observes the render again (attempt, updated_at), so the next read is newer,
    # not different in kind: same keys, same job.
    projection = (await _get(user_id, f"/creation-threads/{thread_id}?projection=full")).json()
    assert list(carried) == list(projection)
    assert carried["job"]["id"] == projection["job"]["id"]


@pytest.mark.asyncio
async def test_admitted_idle_poll_costs_what_it_costs_today(monkeypatch) -> None:
    user_id, thread_id, _, approval, cursor = await _pending_approval_thread(monkeypatch)
    latest = (await _get(user_id, f"/creation-threads/{thread_id}/delta?after_sequence=-1")).json()
    idle = f"/creation-threads/{thread_id}/delta?after_sequence={latest['next_after_sequence']}"

    with _counted_queries() as plain_queries:
        plain = await _get(user_id, idle)
    _admit(monkeypatch, user_id)
    with _counted_queries() as asked_queries:
        asked = await _get(
            user_id,
            f"{idle}&carry={CARRY_ALL}&known_revision={latest['thread_revision']}",
        )
    assert asked.content == plain.content
    assert len(asked_queries) == len(plain_queries)

    # With events, the one request does no more database work than the reads it replaces.
    with _counted_queries() as carried_queries:
        carried = await _get(
            user_id,
            f"/creation-threads/{thread_id}/delta?after_sequence={cursor}"
            f"&carry={CARRY_ALL}&known_revision=2",
        )
    assert set(carried.json()["carried"]) == {"projection", "approval", "draft"}
    separate = 0
    for path in (
        f"/creation-threads/{thread_id}/delta?after_sequence={cursor}",
        f"/creation-threads/{thread_id}?projection=full",
        f"/creation-threads/{thread_id}/approvals/{approval.id}",
        f"/creation-threads/{thread_id}/draft",
    ):
        with _counted_queries() as queries:
            await _get(user_id, path)
        separate += len(queries)
    # The lock-wait bound is a session setting, not database work.
    reads = [q for q in carried_queries if not q.startswith("SET LOCAL lock_timeout")]
    assert len(carried_queries) - len(reads) == 3
    assert len(reads) <= separate


@pytest.mark.asyncio
async def test_a_part_that_cannot_be_read_is_left_out_and_the_delta_still_answers(
    monkeypatch,
) -> None:
    user_id, thread_id, _, _, cursor = await _pending_approval_thread(monkeypatch)
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        thread.active_plan_item_id = None
        db.commit()
    _admit(monkeypatch, user_id)
    delta = (
        await _get(
            user_id,
            f"/creation-threads/{thread_id}/delta?after_sequence={cursor}"
            f"&carry={CARRY_ALL}&known_revision=2",
        )
    ).json()
    assert delta["events"]
    assert "draft" not in delta["carried"], "no editable video: the draft read 409s"
    assert {"projection", "approval"} <= set(delta["carried"])


@pytest.mark.asyncio
async def test_capability_follows_the_flag(monkeypatch) -> None:
    user_id = uuid.uuid4()
    off = (await _get(user_id, "/creation-threads/capabilities")).json()
    assert off["delta_carries_state"] is False
    _admit(monkeypatch, user_id)
    on = (await _get(user_id, "/creation-threads/capabilities")).json()
    assert on["delta_carries_state"] is True


@pytest.mark.asyncio
async def test_an_unexpected_failure_in_a_carried_read_never_fails_the_delta(monkeypatch) -> None:
    user_id, thread_id, _, approval, cursor = await _pending_approval_thread(monkeypatch)
    _admit(monkeypatch, user_id)

    async def _broken(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("lock timeout")

    monkeypatch.setattr("app.routes.creation_threads.read_full_projection", _broken)
    response = await _get(
        user_id,
        f"/creation-threads/{thread_id}/delta?after_sequence={cursor}"
        f"&carry={CARRY_ALL}&known_revision=2",
    )
    delta = response.json()
    assert delta["events"]
    assert "projection" not in delta["carried"]
    assert delta["carried"]["approval"]["approval_id"] == str(approval.id)


@pytest.mark.asyncio
async def test_a_carried_delta_is_never_cached(monkeypatch) -> None:
    """The carried projection holds re-signed variant URLs, like the full read (KRI-91)."""

    user_id, thread_id, _, _, cursor = await _pending_approval_thread(monkeypatch)
    _admit(monkeypatch, user_id)
    response = await _get(
        user_id,
        f"/creation-threads/{thread_id}/delta?after_sequence={cursor}"
        f"&carry={CARRY_ALL}&known_revision=2",
    )
    assert "carried" in response.json()
    assert response.headers.get("cache-control") == "no-store"


@pytest.mark.asyncio
async def test_a_carried_part_never_holds_the_events_behind_a_lock(monkeypatch) -> None:
    """A running turn can hold the thread row. The delta's events must not wait for it: the
    projection that needs that lock is left out, and the phone reads it as before."""

    import time  # noqa: PLC0415

    from sqlalchemy import text  # noqa: PLC0415

    user_id, thread_id, _, _, cursor = await _pending_approval_thread(monkeypatch)
    _admit(monkeypatch, user_id)
    with sync_session() as holder:
        holder.execute(
            text("SELECT id FROM creation_threads WHERE id = :id FOR UPDATE"), {"id": thread_id}
        )
        started = time.monotonic()
        delta = (
            await _get(
                user_id,
                f"/creation-threads/{thread_id}/delta?after_sequence={cursor}"
                f"&carry={CARRY_ALL}&known_revision=2",
            )
        ).json()
        waited = time.monotonic() - started
        holder.rollback()
    assert delta["events"], "the events still land"
    assert "projection" not in (delta.get("carried") or {})
    assert waited < 2.0, f"the delta waited {waited:.2f}s on a lock"
