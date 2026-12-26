"""Seeded real-Postgres runs of the KRI-1809 incident refresh.

Failure catalogue, written before the refresh:
 FM2  a second run, or a retry that moves a failure into the row's retried-failure log, counts
      the same failure again (a turn's log entry carries its failure time; a Job's carries the
      retry time, so the Job's key is its place in line);
 FM3  a later success deletes the incident or is not seen; a success in another project, or one
      before the failure, marks it recovered; a success read before the failure (different runs)
      never reaches it;
 FM4  a failed chat turn and the failed Job its execution targeted count as two attempts;
 FM8  two runs at once both write; a run that finds the lock taken writes anyway;
 FM10 the switch is off and the refresh still reads or writes;
 FM11 erasing an account leaves its incidents behind;
 FM12 one row that cannot be stored stops the run, or poisons the rest of the transaction;
 FM13 a row committed late (its updated_at already behind the cursor) is never read;
 FM17 a creator's words (chat, title, error message, file path) reach a stored column;
 R1   KRI-1692 render refused before a Job existed → terminal failure, stage dispatch, reason kept;
 R2   KRI-1776 editor target miss from two creators → one repeated refusal group editor_target_*;
 R3   KRI-1797 research found no source, the retry then timed out → both failures of that Job,
      each under its own stable code.

Each test seeds its own accounts; assertions read only their incidents, so rows other tests
leave on the shared database never enter one. Runs start their cursor at the test's start.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text, update

from app.config import settings
from app.database import AsyncSessionLocal, engine, sync_session
from app.models import (
    ContentPlan,
    CreationThread,
    CreationThreadEvent,
    CreatorAgentExecution,
    CreatorAgentSession,
    CreatorAgentTurn,
    CreatorIncident,
    CreatorIncidentCursor,
    Job,
    Persona,
    PlanItem,
    User,
)
from app.services import creator_incidents as ci
from app.services.cleared_failures import record_cleared_failure, record_cleared_turn_failure

if not os.environ.get("DATABASE_URL", "").rsplit("/", 1)[-1].endswith("_test"):
    pytest.skip("Requires disposable migrated PostgreSQL", allow_module_level=True)

SECRET = "SECRETCHATWORDXYZ"
NOW = datetime.now(UTC)


# ── seeding ──────────────────────────────────────────────────────────────────


def account() -> uuid.UUID:
    user_id = uuid.uuid4()
    with sync_session() as db:
        db.add(User(id=user_id, email=f"{user_id.hex[:8]}@incidents.test", name=SECRET))
        db.commit()
    return user_id


def project(owner: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    thread_id, item_id = uuid.uuid4(), uuid.uuid4()
    with sync_session() as db:
        persona = db.scalar(select(Persona.id).where(Persona.user_id == owner))
        if persona is None:
            persona = uuid.uuid4()
            db.add(Persona(id=persona, user_id=owner, persona_status="ready", persona={}))
            db.flush()
        plan_id = uuid.uuid4()
        db.add(ContentPlan(id=plan_id, user_id=owner, persona_id=persona))
        db.flush()
        db.add(
            PlanItem(
                id=item_id,
                content_plan_id=plan_id,
                position=1,
                idea=SECRET,
                edit_format="montage",
                item_status="awaiting_clips",
            )
        )
        db.flush()
        db.add(
            CreationThread(
                id=thread_id,
                creator_id=owner,
                runtime_version=2,
                content_plan_id=plan_id,
                active_plan_item_id=item_id,
                title=SECRET,
                state={"media": [{"media_id": "m0", "filename": SECRET}], "media_count": 1},
            )
        )
        db.commit()
    return thread_id, item_id


def turn(thread_id, status, *, at, error=None, plan=None) -> uuid.UUID:
    turn_id = uuid.uuid4()
    with sync_session() as db:
        n = db.scalar(select(func.count()).where(CreationThreadEvent.thread_id == thread_id))
        source = CreationThreadEvent(
            thread_id=thread_id,
            sequence=n,
            revision=n,
            role="user",
            event_type="user_message",
            content=SECRET,
            payload={"text": SECRET},
        )
        db.add(source)
        db.flush()
        db.add(
            CreatorAgentTurn(
                id=turn_id,
                thread_id=thread_id,
                source_event_id=source.id,
                client_event_id=f"t-{turn_id.hex}",
                request_digest=uuid.uuid4().hex,
                status=status,
                error=error,
                plan_json=plan,
                created_at=at - timedelta(minutes=1),
                completed_at=at,
            )
        )
        db.commit()
    return turn_id


def job(owner, status, *, at, item=None, reason=None, finished=None, phone=False) -> uuid.UUID:
    job_id = uuid.uuid4()
    plan = {"note": SECRET}
    if phone:
        plan["_device_render_v1"] = {}
    with sync_session() as db:
        db.add(
            Job(
                id=job_id,
                user_id=owner,
                status=status,
                job_type="default",
                mode="generative",
                raw_storage_path=f"raw/{SECRET}.mp4",
                error_detail=SECRET,
                failure_reason=reason,
                content_plan_item_id=item,
                assembly_plan=plan,
                created_at=at - timedelta(minutes=5),
                started_at=at - timedelta(minutes=5),
                finished_at=finished or (at if status != "rendering" else None),
                worker_heartbeat_at=at,
            )
        )
        db.commit()
    return job_id


def link(owner, item_id, turn_id, job_id) -> None:
    """The turn's execution named this Job as its target."""
    with sync_session() as db:
        session = CreatorAgentSession(creator_id=owner, plan_item_id=item_id)
        db.add(session)
        db.flush()
        db.add(
            CreatorAgentExecution(
                session_id=session.id,
                turn_id=turn_id,
                idempotency_key=uuid.uuid4().hex,
                request_digest=uuid.uuid4().hex,
                expected_revision=0,
                target_job_id=job_id,
                status="failed",
            )
        )
        db.commit()


async def incidents(*owners) -> list[CreatorIncident]:
    async with AsyncSessionLocal() as db:
        return list(
            (
                await db.scalars(
                    select(CreatorIncident)
                    .where(CreatorIncident.creator_id.in_(owners))
                    .order_by(CreatorIncident.occurred_at, CreatorIncident.occurrence_key)
                )
            ).all()
        )


async def run() -> dict:
    async with AsyncSessionLocal() as db:
        return await ci.refresh(db)


async def run_until_caught_up() -> dict:
    for _ in range(50):
        summary = await run()
        if summary.get("caught_up"):
            return summary
    raise AssertionError(f"refresh never caught up: {summary}")


@pytest.fixture(autouse=True)
async def fresh_cursor(monkeypatch, exclusive_creator_incidents):
    """Each test reads only rows written after it started (plus the 5-minute overlap)."""
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", True)
    owners: list[uuid.UUID] = []
    async with AsyncSessionLocal() as db:
        start = await db.scalar(select(func.now()))
        await db.execute(delete(CreatorIncidentCursor))
        db.add(
            CreatorIncidentCursor(
                id=1,
                turns_after_updated_at=start - timedelta(seconds=1),
                jobs_after_updated_at=start - timedelta(seconds=1),
                started_at=start,
            )
        )
        await db.commit()
    yield owners
    async with AsyncSessionLocal() as db:
        if owners:
            await db.execute(
                update(CreationThread)
                .where(CreationThread.creator_id.in_(owners))
                .values(active_job_id=None)
            )
            await db.execute(delete(Job).where(Job.user_id.in_(owners)))
            await db.execute(delete(User).where(User.id.in_(owners)))
        await db.execute(delete(CreatorIncidentCursor))
        await db.commit()
    await engine.dispose()


def mine(owners, *new):
    owners.extend(new)
    return new[0] if len(new) == 1 else new


# ── FM2: never twice ─────────────────────────────────────────────────────────


async def test_rerun_and_retries_never_count_a_failure_twice(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, item_id = project(owner)
    failed_at = NOW - timedelta(minutes=20)
    turn_id = turn(
        thread_id,
        "failed",
        at=failed_at,
        error={"code": "runtime_turn_failed", "error_message": SECRET},
    )
    job_id = job(owner, "processing_failed", at=failed_at, item=item_id, reason="ffmpeg_error")
    await run_until_caught_up()
    await run_until_caught_up()
    first = await incidents(owner)
    assert sorted((i.source_kind, i.occurrence_key) for i in first) == [
        ("job", "failure#1"),
        ("turn", f"failed@{failed_at.isoformat()}"),
    ]

    # The creator retries both: each failure moves into its row's log, the row is reset.
    with sync_session() as db:
        t = db.get(CreatorAgentTurn, turn_id)
        assert record_cleared_turn_failure(t)
        t.status, t.error = "awaiting_approval", None
        j = db.get(Job, job_id)
        assert record_cleared_failure(j)
        j.status, j.failure_reason, j.worker_heartbeat_at = "rendering", None, func.now()
        db.commit()
    await run_until_caught_up()
    assert [(i.id, i.occurrence_key) for i in await incidents(owner)] == [
        (i.id, i.occurrence_key) for i in first
    ]

    # The retry fails again: a second failure, and only one.
    with sync_session() as db:
        j = db.get(Job, job_id)
        j.status, j.failure_reason, j.finished_at = "processing_failed", "upload_failed", func.now()
        db.commit()
    await run_until_caught_up()
    await run_until_caught_up()
    jobs = [i for i in await incidents(owner) if i.source_kind == "job"]
    assert [(i.occurrence_key, i.code) for i in jobs] == [
        ("failure#1", "ffmpeg_error"),
        ("failure#2", "upload_failed"),
    ]


# ── FM3: recovery ────────────────────────────────────────────────────────────


async def test_a_later_success_marks_recovery_in_its_own_project_only(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_a, item_a = project(owner)
    thread_b, item_b = project(owner)
    failed_at = NOW - timedelta(minutes=30)
    job(owner, "processing_failed", at=failed_at, item=item_a, reason="ffmpeg_error")
    job(owner, "processing_failed", at=failed_at, item=item_b, reason="ffmpeg_error")
    # A success BEFORE the failure does not count.
    job(owner, "variants_ready", at=failed_at - timedelta(minutes=5), item=item_b)
    await run_until_caught_up()
    assert all(i.recovered_at is None for i in await incidents(owner))

    done = job(owner, "variants_ready", at=NOW - timedelta(minutes=10), item=item_a)
    await run_until_caught_up()
    rows = {i.project_key: i for i in await incidents(owner)}
    assert rows[str(thread_a)].recovered_at is not None
    assert rows[str(thread_a)].recovered_by == f"job:{done}"
    assert rows[str(thread_b)].recovered_at is None
    assert len(rows) == 2  # recovery keeps the incident


async def test_a_success_read_before_its_failure_still_marks_recovery(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, item_id = project(owner)
    job(owner, "variants_ready", at=NOW - timedelta(minutes=5), item=item_id)
    await run_until_caught_up()
    # A turn that failed before that success arrives in a later run.
    turn(thread_id, "failed", at=NOW - timedelta(minutes=40), error={"code": "runtime_turn_failed"})
    await run_until_caught_up()
    [incident] = await incidents(owner)
    assert incident.recovered_at is not None


# ── FM4: one event, one attempt ──────────────────────────────────────────────


async def test_a_failed_turn_stores_the_job_its_execution_targeted(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, item_id = project(owner)
    at = NOW - timedelta(minutes=15)
    job_id = job(owner, "processing_failed", at=at, item=item_id, reason="x_failed")
    turn_id = turn(thread_id, "failed", at=at, error={"code": "render_failed"})
    link(owner, item_id, turn_id, job_id)
    await run_until_caught_up()
    rows = await incidents(owner)
    [turned] = [i for i in rows if i.source_kind == "turn"]
    assert turned.linked_job_id == job_id
    grouped = ci.group_incidents(
        [{c.name: getattr(i, c.name) for c in CreatorIncident.__table__.columns} for i in rows],
        status="all",
    )
    assert sum(g["attempts"] for g in grouped["groups"]) == 1
    assert grouped["weak_pairs"] == 0


# ── FM8: one writer ──────────────────────────────────────────────────────────


async def test_a_run_that_finds_the_lock_taken_writes_nothing(fresh_cursor):
    owner = mine(fresh_cursor, account())
    _, item_id = project(owner)
    job(owner, "processing_failed", at=NOW - timedelta(minutes=5), item=item_id, reason="x")
    async with AsyncSessionLocal() as holder:
        await holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": ci.LOCK_ID})
        assert (await run())["status"] == "busy"
        assert await incidents(owner) == []
        await holder.rollback()
    assert (await run_until_caught_up())["status"] == "complete"
    assert len(await incidents(owner)) == 1


# ── FM10: switched off ───────────────────────────────────────────────────────


class _NoDatabase:
    def __getattr__(self, name):
        raise AssertionError(f"refresh touched the database while off: {name}")


async def test_switched_off_reads_and_writes_nothing(monkeypatch):
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    assert await ci.refresh(_NoDatabase()) == {"status": "disabled"}


# ── FM11: erasure ────────────────────────────────────────────────────────────


async def test_erasing_an_account_removes_its_incidents(fresh_cursor):
    owner = account()
    thread_id, _ = project(owner)
    turn(thread_id, "failed", at=NOW - timedelta(minutes=5), error={"code": "runtime_turn_failed"})
    await run_until_caught_up()
    assert len(await incidents(owner)) == 1
    async with AsyncSessionLocal() as db:
        await db.execute(delete(User).where(User.id == owner))
        await db.commit()
    assert await incidents(owner) == []


# ── retention: 30 days, like the other purged records (U2, decided by Emir) ──


async def test_an_incident_older_than_30_days_is_deleted_and_a_newer_one_kept(fresh_cursor):
    owner = mine(fresh_cursor, account())
    for _ in range(2):
        thread_id, _ = project(owner)
        turn(
            thread_id,
            "failed",
            at=NOW - timedelta(minutes=5),
            error={"code": "runtime_turn_failed"},
        )
    await run_until_caught_up()
    old, recent = await incidents(owner)
    async with AsyncSessionLocal() as db:
        for row, age in ((old, timedelta(days=30, hours=1)), (recent, timedelta(days=29))):
            await db.execute(
                update(CreatorIncident)
                .where(CreatorIncident.id == row.id)
                .values(occurred_at=func.now() - age)
            )
        await db.commit()
    summary = await run()
    assert summary["retention_deleted"] >= 1
    assert [i.id for i in await incidents(owner)] == [recent.id]


async def test_the_first_run_never_reads_a_failure_older_than_30_days(fresh_cursor, monkeypatch):
    owner = mine(fresh_cursor, account())
    thread_id, _ = project(owner)
    old = turn(
        thread_id, "failed", at=NOW - timedelta(days=60), error={"code": "runtime_turn_failed"}
    )
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(CreatorAgentTurn)
            .where(CreatorAgentTurn.id == old)
            .values(updated_at=func.now() - timedelta(days=60))
        )
        await db.execute(delete(CreatorIncidentCursor))
        await db.commit()
    # One row per run: the first row a fresh cursor reads is the oldest one it will ever read.
    # The floor is taken before the run: with nothing to read, the cursor stays at the run's
    # own `now - 30 days`, which a floor taken after the run would be microseconds past.
    monkeypatch.setattr(ci, "BATCH_SIZE", 1)
    async with AsyncSessionLocal() as db:
        floor = await db.scalar(select(func.now() - timedelta(days=30)))
    await run()
    async with AsyncSessionLocal() as db:
        cursor = await db.get(CreatorIncidentCursor, 1)
    assert cursor.turns_after_updated_at >= floor
    assert await incidents(owner) == []


# ── FM12: one bad row ────────────────────────────────────────────────────────


async def test_one_row_that_cannot_be_stored_is_counted_and_the_rest_are_kept(
    fresh_cursor, monkeypatch
):
    owner = mine(fresh_cursor, account())
    _, item_id = project(owner)
    at = NOW - timedelta(minutes=5)
    poisoned = job(owner, "processing_failed", at=at, item=item_id, reason="x")
    healthy = job(owner, "processing_failed", at=at, item=item_id, reason="y")
    real = ci.detect_job

    def detect(row, now):
        detection = real(row, now)
        if row["id"] != poisoned:
            return detection
        bad = ci.Occurrence("not_a_kind", "render", "x", "failure#1", at)
        return ci.Detection([bad], None)

    monkeypatch.setattr(ci, "detect_job", detect)
    summary = await run_until_caught_up()
    assert summary["errors"] >= 1
    assert [i.source_id for i in await incidents(owner)] == [healthy]


# ── FM13: late commits ───────────────────────────────────────────────────────


async def test_a_row_committed_inside_the_overlap_is_still_read(fresh_cursor):
    owner = mine(fresh_cursor, account())
    _, item_id = project(owner)
    job(owner, "processing_failed", at=NOW, item=item_id, reason="first")
    await run_until_caught_up()
    async with AsyncSessionLocal() as db:
        cursor = await db.get(CreatorIncidentCursor, 1)
        behind = cursor.jobs_after_updated_at + ci.OVERLAP - timedelta(minutes=2)
    late = job(owner, "processing_failed", at=NOW, item=item_id, reason="late")
    with sync_session() as db:
        # As if its transaction began (and stamped updated_at) minutes before it committed.
        db.execute(update(Job).where(Job.id == late).values(updated_at=behind))
        db.commit()
    with sync_session() as db:
        assert db.scalar(select(Job.updated_at).where(Job.id == late)) == behind
    await run_until_caught_up()
    assert {i.code for i in await incidents(owner)} == {"first", "late"}


async def test_a_late_row_behind_a_full_batch_is_read_after_an_empty_run(fresh_cursor, monkeypatch):
    """A catch-up batch that ends exactly at the newest row leaves an exact cursor. When the
    next run finds nothing new, it must still step back by the overlap, or a row whose
    transaction stamped `updated_at` before that row but committed after it is never read."""
    monkeypatch.setattr(ci, "BATCH_SIZE", 1)
    owner = mine(fresh_cursor, account())
    _, item_id = project(owner)
    first = job(owner, "processing_failed", at=NOW, item=item_id, reason="first")
    assert (await run())["caught_up"] is False  # a full batch of one: the cursor is exact
    assert (await run())["caught_up"] is True  # nothing new: the cursor steps back once
    async with AsyncSessionLocal() as db:
        cursor = await db.get(CreatorIncidentCursor, 1)
        assert cursor.jobs_after_id == uuid.UUID(int=0)
    monkeypatch.setattr(ci, "BATCH_SIZE", 500)
    with sync_session() as db:
        stamped = db.scalar(select(Job.updated_at).where(Job.id == first))
    late = job(owner, "processing_failed", at=NOW, item=item_id, reason="late")
    with sync_session() as db:
        db.execute(
            update(Job).where(Job.id == late).values(updated_at=stamped - timedelta(minutes=1))
        )
        db.commit()
    await run_until_caught_up()
    assert {i.code for i in await incidents(owner)} == {"first", "late"}


# ── FM17: no creator text stored ─────────────────────────────────────────────


async def test_no_creator_text_reaches_a_stored_column(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, item_id = project(owner)
    at = NOW - timedelta(minutes=5)
    turn(thread_id, "failed", at=at, error={"code": SECRET + " said", "error_message": SECRET})
    turn(
        thread_id,
        "completed",
        at=at,
        plan={"diagnostics": {"outcome": {"kind": "refused", "code": f"x {SECRET}"}}},
    )
    job(owner, "processing_failed", at=at, item=item_id, reason=f"{SECRET} broke")
    summary = await run_until_caught_up()
    assert SECRET not in str(summary)
    async with AsyncSessionLocal() as db:
        stored = await db.scalar(
            text("SELECT string_agg(row_to_json(i)::text, ' ') FROM creator_incidents i")
        )
        cursor = await db.scalar(text("SELECT row_to_json(c)::text FROM creator_incident_cursor c"))
    assert SECRET not in (stored or "")
    assert SECRET not in (cursor or "")
    assert {i.code for i in await incidents(owner)} == {"other"}


# ── ticket replays ───────────────────────────────────────────────────────────


async def test_r1_kri1692_render_refused_before_a_job_existed(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, _ = project(owner)
    turn(
        thread_id,
        "failed",
        at=NOW - timedelta(minutes=5),
        error={
            "code": "render_dispatch_failed",
            "outcome": "speech_cleanup_unavailable_on_phone",
            "retryable": False,
            "recovery": "ask_user",
        },
    )
    await run_until_caught_up()
    [incident] = await incidents(owner)
    assert (incident.kind, incident.stage, incident.code) == (
        "terminal_failure",
        "dispatch",
        "speech_cleanup_unavailable_on_phone",
    )
    assert incident.project_key == str(thread_id)


async def test_r1_a_refusal_retried_before_the_refresh_keeps_its_reason(fresh_cursor):
    """The creator taps retry before the timer runs: only the turn's retry log holds the failure,
    and it must still group under the phone reason (KRI-1692), not `render_dispatch_failed`."""
    owner = mine(fresh_cursor, account())
    thread_id, _ = project(owner)
    turn_id = turn(
        thread_id,
        "failed",
        at=NOW - timedelta(minutes=5),
        error={
            "code": "render_dispatch_failed",
            "outcome": "speech_cleanup_unavailable_on_phone",
            "error_message": SECRET,
        },
    )
    with sync_session() as db:
        t = db.get(CreatorAgentTurn, turn_id)
        assert record_cleared_turn_failure(t)
        t.status, t.error = "awaiting_approval", None
        db.commit()
    await run_until_caught_up()
    [incident] = await incidents(owner)
    assert (incident.stage, incident.code) == ("dispatch", "speech_cleanup_unavailable_on_phone")


async def test_r2_kri1776_editor_target_miss_from_two_creators_is_a_repeat(fresh_cursor):
    owners = [mine(fresh_cursor, account()) for _ in range(2)]
    for owner, miss in zip(owners, ("no_render", "no_current_job"), strict=True):
        thread_id, _ = project(owner)
        turn(
            thread_id,
            "completed",
            at=NOW - timedelta(minutes=5),
            plan={"diagnostics": {"outcome": {"kind": "refused", "code": f"editor_target_{miss}"}}},
        )
    await run_until_caught_up()
    rows = await incidents(*owners)
    assert {(i.kind, i.code) for i in rows} == {
        ("refusal", "editor_target_no_render"),
        ("refusal", "editor_target_no_current_job"),
    }
    grouped = ci.group_incidents(
        [{c.name: getattr(i, c.name) for c in CreatorIncident.__table__.columns} for i in rows]
    )
    [group] = grouped["groups"]
    assert (group["code"], group["creators"], group["related_ticket"]) == (
        "editor_target_*",
        2,
        "KRI-1776",
    )


async def test_r3_kri1797_research_failure_and_its_retry_each_keep_their_code(fresh_cursor):
    owner = mine(fresh_cursor, account())
    _, item_id = project(owner)
    job_id = job(
        owner, "processing_failed", at=NOW - timedelta(minutes=20), item=item_id,
        reason="creation_text_failed",
    )  # fmt: skip
    await run_until_caught_up()
    with sync_session() as db:
        j = db.get(Job, job_id)
        record_cleared_failure(j)
        j.failure_reason = "plan_ai_timeout"
        j.finished_at = func.now()
        db.commit()
    await run_until_caught_up()
    assert [(i.occurrence_key, i.kind, i.stage, i.code) for i in await incidents(owner)] == [
        ("failure#1", "terminal_failure", "render", "creation_text_failed"),
        ("failure#2", "terminal_failure", "render", "plan_ai_timeout"),
    ]


async def test_phone_render_stale_is_a_stall_and_a_quiet_phone_is_nothing(fresh_cursor):
    owner = mine(fresh_cursor, account())
    _, item_id = project(owner)
    at = NOW - timedelta(hours=2)
    job(owner, "awaiting_device", at=at, item=item_id, reason="device_render_stale", phone=True)
    _, other_item = project(owner)
    job(owner, "awaiting_device", at=at, item=other_item, phone=True)
    summary = await run_until_caught_up()
    # The waiting phone render is read and set aside; only the stale one is an incident.
    [incident] = await incidents(owner)
    assert (incident.kind, incident.stage) == ("stalled", "phone_render")
    assert summary["set_aside"].get("active", 0) >= 1
