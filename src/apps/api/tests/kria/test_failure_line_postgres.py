"""KRI-470: the generic 'render didn't finish' line is held back ONLY while a runtime-v2
observer can still post the real reason. Real SQL (scratch Postgres), no mocked `execute`.

Failure modes: the observer never posts (v2 flipped off, a stuck turn, the sweep's 50-row
cap) and `reconcile_render_state` has already moved the session to `failed`, so a
suppression with no bound loses the failure line permanently.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.models import (
    CreationThread,
    CreatorAgentEvent,
    CreatorAgentExecution,
    CreatorAgentSession,
    CreatorAgentTurn,
    Job,
    PlanItem,
)
from app.services import creator_sessions
from app.services.creator_sessions import reconcile_render_state
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project

GENERIC = "That video didn't finish. Your confirmed plan is saved."


def _seed_failed(*, dispatched_age: timedelta | None) -> tuple[uuid.UUID, uuid.UUID]:
    """A failed Job on a rendering session; `dispatched_age=None` = no v2 execution."""
    return _seed_job(dispatched_age=dispatched_age)


def _seed_job(
    *,
    dispatched_age: timedelta | None,
    status: str = "processing_failed",
    failure_reason: str | None = "phone_plan_unsupported",
    variants: list[dict] | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A Job the rendering session targets; `dispatched_age=None` = no v2 execution."""
    user_id, thread_id, session_id = _seed_runtime_project()
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id, with_for_update=True)
        session = db.get(CreatorAgentSession, session_id, with_for_update=True)
        item = db.get(PlanItem, thread.active_plan_item_id, with_for_update=True)
        job = Job(
            user_id=user_id,
            status=status,
            mode="generative",
            raw_storage_path="",
            selected_platforms=["tiktok"],
            content_plan_item_id=item.id,
            content_plan_ownership_epoch=0,
            assembly_plan={"variants": variants or []},
            failure_reason=failure_reason,
        )
        db.add(job)
        db.flush()
        if dispatched_age is not None:
            from app.models import CreationThreadEvent

            source = CreationThreadEvent(
                thread_id=thread_id,
                sequence=2,
                revision=3,
                client_event_id=f"f-{uuid.uuid4().hex}",
                role="user",
                event_type="user_message",
                content="Render",
                payload=None,
            )
            db.add(source)
            thread.revision = source.revision
            db.flush()
            turn = CreatorAgentTurn(
                thread_id=thread_id,
                session_id=session_id,
                source_event_id=source.id,
                client_event_id=source.client_event_id,
                request_digest=uuid.uuid4().hex,
                status="observing",
            )
            db.add(turn)
            db.flush()
            then = datetime.now(UTC) - dispatched_age
            db.add(
                CreatorAgentExecution(
                    session_id=session_id,
                    turn_id=turn.id,
                    idempotency_key=f"f-{uuid.uuid4().hex}",
                    request_digest=uuid.uuid4().hex,
                    expected_revision=3,
                    tool_name="render.request",
                    tool_version=1,
                    risk="approval_required",
                    target_thread_id=thread_id,
                    target_job_id=job.id,
                    target_ownership_epoch=0,
                    status="dispatched",
                    started_at=then,
                    dispatched_at=then,
                )
            )
        item.current_job_id = job.id
        session.phase = "rendering"
        session.target_job_id = job.id
        thread.active_job_id = job.id
        db.commit()
    return user_id, session_id


async def _reconcile_and_lines(session_id: uuid.UUID) -> list[str]:
    try:
        async with AsyncSessionLocal() as db:
            session = await db.get(CreatorAgentSession, session_id, with_for_update=True)
            assert await reconcile_render_state(db, session) is True
            assert session.phase == "failed"
            await db.commit()
        with sync_session() as db:
            rows = db.execute(
                select(CreatorAgentEvent.payload).where(
                    CreatorAgentEvent.session_id == session_id,
                    CreatorAgentEvent.event_type == "assistant_render_failed",
                )
            ).scalars()
            return [row["message"] for row in rows]
    finally:
        await async_engine.dispose()


@pytest.fixture(autouse=True)
def _v2_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)


@pytest.mark.asyncio
async def test_a_fresh_dispatched_execution_holds_the_generic_line_back() -> None:
    _, session_id = _seed_failed(dispatched_age=timedelta(seconds=20))
    assert await _reconcile_and_lines(session_id) == []


@pytest.mark.asyncio
async def test_a_stale_dispatched_execution_no_longer_holds_it_back() -> None:
    window = creator_sessions.OBSERVER_FAILURE_WINDOW
    _, session_id = _seed_failed(dispatched_age=window + timedelta(minutes=5))
    assert await _reconcile_and_lines(session_id) == [GENERIC]


@pytest.mark.asyncio
async def test_runtime_v2_off_posts_the_generic_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", False)
    _, session_id = _seed_failed(dispatched_age=timedelta(seconds=20))
    assert await _reconcile_and_lines(session_id) == [GENERIC]


@pytest.mark.asyncio
async def test_no_execution_posts_the_generic_line() -> None:
    _, session_id = _seed_failed(dispatched_age=None)
    assert await _reconcile_and_lines(session_id) == [GENERIC]


def test_the_window_is_a_few_minutes_not_unbounded() -> None:
    assert timedelta(minutes=1) <= creator_sessions.OBSERVER_FAILURE_WINDOW <= timedelta(minutes=10)


# --- KRI-765: approving a NEW render never re-announces the previous Job's failure -------------
#
# Approval acceptance moves the session to `executing`, but `target_job_id` keeps pointing at the
# previous (already announced, failed) Job until dispatch mints the new one. A thread poll in
# that window used to post "That render didn't finish" for the OLD Job, in English, before the
# new `render_queued` (prod thread A9100235, 16:36:04).
#
# Failure modes: the poll posts the old failure and flips the session to failed mid-dispatch; a
# dispatch that never happens suppresses the failure forever; a Turkish chat gets English.


def _accept_a_new_approval(session_id: uuid.UUID, *, accepted_age: timedelta) -> None:
    """The state right after approval: execution `accepted`, session `executing`, no new Job."""
    with sync_session() as db:
        execution = db.execute(
            select(CreatorAgentExecution).where(CreatorAgentExecution.session_id == session_id)
        ).scalar_one()
        execution.status = "accepted"
        execution.dispatched_at = None
        execution.accepted_at = datetime.now(UTC) - accepted_age
        db.get(CreatorAgentSession, session_id).phase = "executing"
        db.commit()


async def _poll(session_id: uuid.UUID) -> tuple[bool, str, list[str]]:
    """One thread poll; returns every line the session has said so far, in order."""
    try:
        async with AsyncSessionLocal() as db:
            session = await db.get(CreatorAgentSession, session_id, with_for_update=True)
            changed = await reconcile_render_state(db, session)
            phase = session.phase
            await db.commit()
        with sync_session() as db:
            rows = db.execute(
                select(CreatorAgentEvent.payload)
                .where(
                    CreatorAgentEvent.session_id == session_id,
                    CreatorAgentEvent.event_type.like("assistant_%"),
                )
                .order_by(CreatorAgentEvent.sequence)
            ).scalars()
            return changed, phase, [row["message"] for row in rows]
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_a_pending_approval_does_not_re_announce_the_previous_failed_job() -> None:
    _, session_id = _seed_failed(dispatched_age=timedelta(minutes=14))
    _accept_a_new_approval(session_id, accepted_age=timedelta(seconds=4))
    changed, phase, lines = await _poll(session_id)
    assert (changed, phase, lines) == (False, "executing", [])


@pytest.mark.asyncio
async def test_an_approval_that_never_dispatches_does_not_hide_the_failure_forever() -> None:
    _, session_id = _seed_failed(dispatched_age=timedelta(minutes=14))
    window = creator_sessions.OBSERVER_FAILURE_WINDOW
    _accept_a_new_approval(session_id, accepted_age=window + timedelta(minutes=5))
    changed, phase, lines = await _poll(session_id)
    assert (changed, phase, lines) == (True, "failed", [GENERIC])


@pytest.mark.asyncio
async def test_the_generic_line_reads_turkish_in_a_turkish_chat() -> None:
    user_id, session_id = _seed_failed(dispatched_age=None)
    with sync_session() as db:
        thread = db.execute(
            select(CreationThread).where(CreationThread.creator_id == user_id)
        ).scalar_one()
        thread.state = {**(thread.state or {}), "reply_language": "tr"}
        db.commit()
    assert await _reconcile_and_lines(session_id) == [
        "Bu video tamamlanamadı. Onayladığın plan kayıtlı."
    ]


# --- KRI-1863: approving a NEW render never announces the previous, finished video as ready -------
#
# The mirror of KRI-765 on the ready side. A remake is approved while the creator's last video is
# finished: the session moves to `executing` but still targets that finished Job until dispatch
# mints the new one, so a poll in that ~1 s window used to post "The confirmed edit is ready"
# before the render was even queued (prod thread d4b205f9, event 40 at 15:43:33.778, then
# `render_queued` at 15:43:33.959).
#
# Failure modes: the poll announces the old video and flips the session to `awaiting_feedback`
# mid-dispatch; the guard never releases, so the NEW video's real ready line is lost; a dispatch
# that never happens hides the old video's state forever; a creator's Stop is announced as
# "didn't finish".

READY = (
    "The confirmed edit is ready. Watch it and tell me what feels right or what you want changed."
)


def _variant(generation_id: str) -> dict:
    return {
        "variant_id": "guided_story",
        "render_status": "ready",
        "render_generation_id": generation_id,
    }


def _seed_a_finished_video() -> uuid.UUID:
    """The creator's last video is finished and on screen; its execution is long settled."""
    _, session_id = _seed_job(
        dispatched_age=timedelta(minutes=14),
        status="variants_ready",
        failure_reason=None,
        variants=[_variant("gen-old")],
    )
    with sync_session() as db:
        session = db.get(CreatorAgentSession, session_id)
        session.phase = "awaiting_feedback"
        session.target_variant_id = "guided_story"
        session.target_generation_id = "gen-old"
        db.commit()
    return session_id


def _dispatch_the_new_render(session_id: uuid.UUID) -> uuid.UUID:
    """What the dispatch commits (`kria_runtime` dispatch finish): a new Job, session retargeted."""
    with sync_session() as db:
        session = db.get(CreatorAgentSession, session_id)
        execution = db.execute(
            select(CreatorAgentExecution).where(CreatorAgentExecution.session_id == session_id)
        ).scalar_one()
        old = db.get(Job, session.target_job_id)
        new = Job(
            user_id=old.user_id,
            status="queued",
            mode="generative",
            raw_storage_path="",
            selected_platforms=["tiktok"],
            content_plan_item_id=old.content_plan_item_id,
            content_plan_ownership_epoch=0,
            assembly_plan={"variants": []},
        )
        db.add(new)
        db.flush()
        execution.status = "dispatched"
        execution.target_job_id = new.id
        execution.dispatched_at = datetime.now(UTC)
        db.get(CreatorAgentTurn, execution.turn_id).status = "observing"
        db.get(PlanItem, session.plan_item_id).current_job_id = new.id
        session.phase = "rendering"
        session.target_job_id = new.id
        session.target_variant_id = None
        session.target_generation_id = None
        db.commit()
        return new.id


@pytest.fixture
def _review_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # As in prod: the line lands as `assistant_review` (the thread's `agent_assistant_review`).
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_review_enabled", True)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_review_on")
async def test_a_pending_approval_does_not_announce_the_previous_ready_job_as_ready() -> None:
    session_id = _seed_a_finished_video()
    _accept_a_new_approval(session_id, accepted_age=timedelta(seconds=1))
    assert await _poll(session_id) == (False, "executing", [])


@pytest.mark.asyncio
@pytest.mark.usefixtures("_review_on")
async def test_the_new_video_is_announced_once_it_is_ready() -> None:
    session_id = _seed_a_finished_video()
    _accept_a_new_approval(session_id, accepted_age=timedelta(seconds=1))
    assert await _poll(session_id) == (False, "executing", [])

    new_job_id = _dispatch_the_new_render(session_id)
    assert await _poll(session_id) == (False, "rendering", [])

    with sync_session() as db:
        job = db.get(Job, new_job_id)
        job.status = "variants_ready"
        job.assembly_plan = {"variants": [_variant("gen-new")]}
        db.commit()
    assert await _poll(session_id) == (True, "awaiting_feedback", [READY])
    with sync_session() as db:
        session = db.get(CreatorAgentSession, session_id)
        assert (session.last_good["job_id"], session.target_generation_id) == (
            str(new_job_id),
            "gen-new",
        )
    assert await _poll(session_id) == (False, "awaiting_feedback", [READY])


@pytest.mark.asyncio
@pytest.mark.usefixtures("_review_on")
async def test_a_dispatch_that_never_happens_does_not_hide_the_old_video_forever() -> None:
    session_id = _seed_a_finished_video()
    window = creator_sessions.OBSERVER_FAILURE_WINDOW
    _accept_a_new_approval(session_id, accepted_age=window + timedelta(minutes=5))
    assert await _poll(session_id) == (True, "awaiting_feedback", [READY])


@pytest.mark.asyncio
async def test_a_creator_stop_is_not_called_a_failed_video() -> None:
    # A render past the observer window, then Stop: `cancel_render` commits the cancelled Job
    # before it marks the turn, so a poll between the two sees a failed Job with its execution
    # still `dispatched` but too old to hold the line back. `render_cancelled` follows a moment
    # later; "didn't finish" would contradict the creator's own tap (prod 15:43:41).
    window = creator_sessions.OBSERVER_FAILURE_WINDOW
    _, session_id = _seed_job(
        dispatched_age=window + timedelta(minutes=1),
        status="cancelled",
        failure_reason="cancelled_by_user",
    )
    assert await _reconcile_and_lines(session_id) == []
