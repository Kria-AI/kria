"""Seeded real-Postgres runs of scripts/kria/creator-incidents-dry-run.py (KRI-1809 T6).

The tool runs the real refresh on production rows before the switch is turned on, then throws
the work away. A dry run that saves anything is a production write nobody approved; one that
shows the wrong groups sends the rollout decision the wrong way.

Failure catalogue, written before the script:
 D1  a dry run saves something: an incident row or the cursor survives, because the refresh or
     one of its helpers commits on its own session or connection, or the script's last step
     commits instead of rolling back;
 D2  it shows nothing or the wrong thing: the forced switch never reaches the refresh (status
     `disabled`), the groups are read after the rollback (empty), a failed chat turn and its
     failed render count as two attempts, or two creators' failure is not marked repeated;
 D3  it reads only the first batch and reports that as the whole picture (`caught_up` hidden);
 D4  it runs while the real refresh could, or after it already did: the switch is on in its
     environment, the cursor exists, an incident row exists, or the refresh's advisory lock is
     held elsewhere. A refused run writes nothing either;
 D5  a slow statement or a lock wait can hold production: the statement, lock and idle
     timeouts are not in force inside its transaction;
 D6  it runs against production without the explicit flag (the prod proxy is localhost on
     another port), or prints the connection string when the database is unreachable;
 D7  chat text, a thread title, a file name, an error message or an account id reaches the
     output: only kinds, stages, codes, counts, days, runtimes and the weak-pair share may;
 D8  the weak-pair share is missing, or counts exact links as weak.

Added for Tadic's review (2026-12-23, "a rollback-only simulation, not a read-only database
operation"), written before the script changed:
 D9  an exception after the refresh has written rows leaves them behind (rollback only on
     success);
 D10 a real COMMIT reaches the database, the run opens a second connection (its own engine,
     the app's pool, a helper's session), or it talks to anything but the database: Redis, the
     Celery broker, storage or any HTTP service;
 D11 the statement or lock timeout is set but not enforced on the refresh's own statements, so
     a slow query or a lock wait holds production past the bound;
 D12 the forced switch leaks: the process still has the refresh switched on after the run
     returns or fails (an in-process caller would then run the real refresh);
 D13 the output carries an identifier or raw text: a UUID, a support code, an email, a file
     path, a project key or a failure message, or a key outside the aggregate allowlist.

Added for Tadic's review of the draft (2026-12-23, "max_seconds is checked only between
batches"), written before the script changed:
 D14 one batch outlives the time limit: the limit is checked only between batches, or the
     deadline's error is an ordinary exception that refresh()'s per-row catch-all swallows, so
     the batch carries on, stores rows, moves the cursor and still ends in a report;
 D15 a statement already running when the limit arrives keeps running on its own 60 s bound;
 D16 a batch whose rows could not be stored (a statement or lock timeout caught inside the
     row-store path and counted in `errors`) still ends in a successful, caught-up report;
 D17 an invalid limit is accepted (no batch, no time bound, NaN, infinity, or long enough to
     hold production for hours), or a run stopped by the limit leaves its connection or the
     refresh lock behind, or prints a traceback instead of one plain line.

Every test holds the incident-state lock and starts from an empty table and no cursor (the tool
refuses anything else), and runs the script itself, the same path a production run takes.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete, event, func, make_url, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import Pool

from app.config import settings
from app.database import AsyncSessionLocal, engine, sync_session
from app.models import CreationThread, CreatorIncident, CreatorIncidentCursor, Job, User
from app.services import creator_incidents as ci
from tests.integration.test_creator_incidents_refresh import (
    NOW,
    SECRET,
    account,
    job,
    link,
    project,
    turn,
)

if not os.environ.get("DATABASE_URL", "").rsplit("/", 1)[-1].endswith("_test"):
    pytest.skip("Requires disposable migrated PostgreSQL", allow_module_level=True)

SCRIPT = Path(__file__).resolve().parents[5] / "scripts" / "kria" / "creator-incidents-dry-run.py"


def run(*args: str, **env_overrides: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("CREATOR_INCIDENTS_REFRESH_ENABLED", None)
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env
    )


async def counts() -> tuple[int, int]:
    async with AsyncSessionLocal() as db:
        incidents = await db.scalar(select(func.count()).select_from(CreatorIncident))
        cursors = await db.scalar(select(func.count()).select_from(CreatorIncidentCursor))
    return int(incidents), int(cursors)


@pytest.fixture
async def empty_state(exclusive_creator_incidents):
    """No incident and no cursor, as on production before the switch; owners cleaned up."""
    owners: list[uuid.UUID] = []
    async with AsyncSessionLocal() as db:
        await db.execute(delete(CreatorIncident))
        await db.execute(delete(CreatorIncidentCursor))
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
        await db.execute(delete(CreatorIncident))
        await db.execute(delete(CreatorIncidentCursor))
        await db.commit()
    await engine.dispose()


def by_code(groups: list[dict], code: str) -> dict:
    [group] = [g for g in groups if g["code"] == code]
    return group


RAW_REASON = "Could not open /Users/ayse/Movies/IMG_0042.MOV for ayse@example.com"
UUID_SHAPED = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
TOP_KEYS = {
    "dry_run", "saved", "guards", "runs", "caught_up", "stopped", "slowest_run_seconds",
    "soft_limit_seconds", "incidents", "pairs", "unmapped_groups", "groups", "seen_once",
}  # fmt: skip
RUN_KEYS = {
    "status", "caught_up", "lag_seconds", "turns_read", "replies_read", "jobs_read", "inserted",
    "recovered", "retention_deleted", "set_aside", "errors", "seconds",
}  # fmt: skip
GROUP_KEYS = {
    "kind", "stage", "code", "creators", "attempts", "open", "recovered", "repeated",
    "related_ticket", "evidence", "first_seen_day", "last_seen_day",
}  # fmt: skip


def assert_aggregate_only(report: dict, stdout: str, shown: str) -> None:
    """D13: the output is the allowlist and nothing that names a person, a row or raw text.

    `shown` is stdout and stderr; stderr may carry a library's own warning with its install path,
    so the generic markers are checked on the report (stdout) and the specific ones on both.
    """
    assert set(report) == TOP_KEYS
    assert set(report["incidents"]) == {"total", "by_kind", "truncated"}
    assert set(report["pairs"]) == {"total", "weak", "weak_share"}
    for run_summary in report["runs"]:
        assert set(run_summary) <= RUN_KEYS, set(run_summary) - RUN_KEYS
    for group in report["groups"] + report["seen_once"]:
        assert set(group) == GROUP_KEYS
    assert not UUID_SHAPED.search(shown)
    for raw in ("ayse", "IMG_0042", "@example.com", "Traceback"):
        assert raw not in shown, raw
    for raw in ("/Users/", "job:", "thread:", "Could not open"):
        assert raw not in stdout, raw


def load_script():
    """The script as a module, to run `dry_run()` in this process under the guards below."""
    spec = importlib.util.spec_from_file_location("creator_incidents_dry_run", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed_one_failure(owners: list[uuid.UUID]) -> uuid.UUID:
    owner = account()
    owners.append(owner)
    _, item = project(owner)
    return job(
        owner, "processing_failed", at=NOW - timedelta(hours=1), item=item, reason="x_failed"
    )


# ── D1, D2, D3, D5, D7, D8: one full dry run ─────────────────────────────────


@pytest.mark.timeout(180)
async def test_a_dry_run_shows_the_real_groups_and_saves_nothing(empty_state):
    tag = uuid.uuid4().hex[:8]
    spread, paired, linked = f"dry_{tag}_render", f"dry_{tag}_pair", f"dry_{tag}_link"
    at = NOW - timedelta(hours=2)

    # Two creators hit the same render failure: one repeated group.
    threads = []
    first, second = account(), account()
    empty_state.extend([first, second])
    for owner in (first, second):
        thread, item = project(owner)
        threads.append(thread)
        job(owner, "processing_failed", at=at, item=item, reason=spread)

    # A failed chat turn and its failed render, matched only by project and code: one weak pair.
    third = account()
    empty_state.append(third)
    thread, item = project(third)
    threads.append(thread)
    job(third, "processing_failed", at=at, item=item, reason=paired)
    turn(thread, "failed", at=at, error={"code": paired, "error_message": SECRET})

    # The same, but the turn's execution named the Job: an exact pair, never weak.
    fourth = account()
    empty_state.append(fourth)
    thread, item = project(fourth)
    threads.append(thread)
    job_id = job(fourth, "processing_failed", at=at, item=item, reason=linked)
    turn_id = turn(thread, "failed", at=at, error={"code": linked})
    link(fourth, item, turn_id, job_id)

    # A failure whose stored reason is raw text, not a code: shown as `other`, text never shown.
    fifth = account()
    empty_state.append(fifth)
    _, item = project(fifth)
    job(fifth, "processing_failed", at=at, item=item, reason=RAW_REASON)

    done = run()
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)

    # D1: nothing it read, wrote or moved is left behind.
    assert await counts() == (0, 0)
    assert report["saved"] is False

    # D2: the real refresh ran, and the groups were read inside its transaction.
    group = by_code(report["groups"], spread)
    assert (group["kind"], group["stage"], group["creators"], group["attempts"]) == (
        "terminal_failure",
        "render",
        2,
        2,
    )
    assert group["repeated"] is True
    assert by_code(report["groups"] + report["seen_once"], paired)["attempts"] == 1
    assert by_code(report["groups"] + report["seen_once"], linked)["attempts"] == 1

    # D3: every batch until caught up, each one timed against the task's soft limit.
    assert report["runs"] and all(r["status"] == "complete" for r in report["runs"])
    assert report["caught_up"] is True and report["runs"][-1]["caught_up"] is True
    assert all(r["seconds"] >= 0 for r in report["runs"])
    assert report["slowest_run_seconds"] == max(r["seconds"] for r in report["runs"])
    assert report["soft_limit_seconds"] == 240

    # D8: the weak pair is counted as weak, the exact one is not.
    pairs = report["pairs"]
    assert pairs["weak"] >= 1 and pairs["total"] >= pairs["weak"] + 1
    assert pairs["weak_share"] == round(pairs["weak"] / pairs["total"], 3)

    # D5: the timeouts are read back from inside the transaction.
    assert report["guards"] == {
        "statement_timeout": "1min",
        "lock_timeout": "5s",
        "idle_in_transaction_session_timeout": "1min",
    }

    # D7, D13: codes and counts only, and only the keys the allowlist names.
    shown = done.stdout + done.stderr
    assert SECRET not in shown
    assert_aggregate_only(report, done.stdout, shown)
    assert any(g["code"] == "other" for g in report["groups"] + report["seen_once"])
    for owner in empty_state:
        assert str(owner) not in shown and ci.support_code(owner) not in shown
    for thread in threads:
        assert str(thread) not in shown


# ── D4: never next to the real refresh ───────────────────────────────────────


async def test_refuses_when_the_switch_is_on_in_its_environment(empty_state):
    owner = account()
    empty_state.append(owner)
    _, item = project(owner)
    job(owner, "processing_failed", at=NOW - timedelta(hours=1), item=item, reason="x_failed")
    done = run(CREATOR_INCIDENTS_REFRESH_ENABLED="true")
    assert done.returncode == 2
    assert "CREATOR_INCIDENTS_REFRESH_ENABLED" in done.stderr
    assert done.stdout == ""
    assert await counts() == (0, 0)


async def test_refuses_once_the_real_refresh_has_run(empty_state):
    async with AsyncSessionLocal() as db:
        start = await db.scalar(select(func.now()))
        db.add(
            CreatorIncidentCursor(
                id=1, started_at=start, turns_after_updated_at=start, jobs_after_updated_at=start
            )
        )
        await db.commit()
    done = run()
    assert done.returncode == 2
    assert "already" in done.stderr and done.stdout == ""
    assert await counts() == (0, 1)
    async with AsyncSessionLocal() as db:
        cursor = await db.get(CreatorIncidentCursor, 1)
        assert cursor.last_run_at is None and cursor.turns_after_updated_at == start


async def test_refuses_when_the_table_already_has_rows(empty_state):
    owner = account()
    empty_state.append(owner)
    async with AsyncSessionLocal() as db:
        db.add(
            CreatorIncident(
                creator_id=owner,
                project_key=f"job:{uuid.uuid4()}",
                kind="terminal_failure",
                stage="render",
                code="x_failed",
                source_kind="job",
                source_id=uuid.uuid4(),
                occurrence_key="failure#1",
                occurred_at=NOW - timedelta(hours=1),
                evidence="full",
            )
        )
        await db.commit()
    done = run()
    assert done.returncode == 2
    assert "already" in done.stderr and done.stdout == ""
    assert await counts() == (1, 0)


async def test_refuses_while_the_refresh_lock_is_held(empty_state):
    owner = account()
    empty_state.append(owner)
    _, item = project(owner)
    job(owner, "processing_failed", at=NOW - timedelta(hours=1), item=item, reason="x_failed")
    with sync_session() as holder:
        holder.execute(text("SELECT pg_advisory_lock(:key)"), {"key": ci.LOCK_ID})
        try:
            done = run()
        finally:
            holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": ci.LOCK_ID})
    assert done.returncode == 2
    assert "lock" in done.stderr and done.stdout == ""
    assert await counts() == (0, 0)


# ── D6: production only on purpose ───────────────────────────────────────────


def test_refuses_a_non_local_database_without_the_explicit_flag():
    for url in (
        "postgresql://nova@remote-db.invalid:5432/nova",
        # `fly proxy 15432:5432 -a nova-db` makes production look like localhost.
        "postgresql://postgres@localhost:15432/nova",
        "postgresql://nova@/nova?host=remote-db.invalid",
        "postgresql://nova@localhost/nova?port=15432",
    ):
        done = run(DATABASE_URL=url)
        assert done.returncode == 2
        assert "--allow-prod" in done.stderr
        assert "remote-db" not in done.stderr and "15432" not in done.stderr


def test_an_unreachable_database_never_prints_the_connection_string():
    done = run("--allow-prod", DATABASE_URL="postgresql://postgres:postgres@127.0.0.1:1/none")
    assert done.returncode == 1
    shown = done.stdout + done.stderr
    assert "Traceback" not in shown
    assert "postgres:postgres" not in shown and "127.0.0.1" not in shown


# ── D9–D12: a rollback-only simulation (Tadic, 2026-12-23) ───────────────────


@pytest.mark.timeout(120)
async def test_an_exception_after_the_refresh_wrote_rows_still_rolls_everything_back(
    empty_state, monkeypatch
):
    seed_one_failure(empty_state)
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    written: list[int] = []

    def fail_after_reading(rows):
        written.append(len(rows))
        raise RuntimeError("boom after the refresh wrote its rows")

    monkeypatch.setattr(ci, "group_incidents", fail_after_reading)
    with pytest.raises(RuntimeError, match="boom"):
        await script.dry_run(max_runs=100, max_seconds=60)

    assert written and written[0] >= 1  # the refresh had stored incidents inside the run
    assert await counts() == (0, 0)
    assert settings.creator_incidents_refresh_enabled is False  # D12, on the failure path


@pytest.mark.timeout(120)
async def test_one_connection_to_the_database_only_and_no_commit(empty_state, monkeypatch):
    seed_one_failure(empty_state)
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    db_url = make_url(settings.database_url)
    db_port = db_url.port or 5432
    events: dict[str, int] = {"connect": 0, "commit": 0, "rollback": 0}
    targets: list[object] = []
    backends: list[int] = []

    def count(name):
        def listener(*_args, **_kwargs):
            events[name] += 1

        return listener

    listeners = [
        (target, name, count(name))
        for target, name in ((Pool, "connect"), (Engine, "commit"), (Engine, "rollback"))
    ]
    real_connect = socket.socket.connect

    def guarded_connect(sock, address):
        targets.append(address)
        if isinstance(address, tuple) and address[1] != db_port:
            raise AssertionError(f"the dry run tried to reach port {address[1]}")
        return real_connect(sock, address)

    # Opened before the guards so it is not one of the run's connections.
    with sync_session() as observer:
        observer.execute(text("SELECT 1"))
        real_group = ci.group_incidents

        def group_and_look(rows):
            backends.append(
                observer.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE datname = current_database() AND application_name = :name"
                    ),
                    {"name": script.APPLICATION_NAME},
                ).scalar_one()
            )
            return real_group(rows)

        monkeypatch.setattr(ci, "group_incidents", group_and_look)
        monkeypatch.setattr(socket.socket, "connect", guarded_connect)
        for target, name, listener in listeners:
            event.listen(target, name, listener)
        try:
            report = await script.dry_run(max_runs=100, max_seconds=60)
        finally:
            for target, name, listener in listeners:
                event.remove(target, name, listener)
            monkeypatch.setattr(socket.socket, "connect", real_connect)

    assert report["incidents"]["total"] >= 1  # the refresh really ran
    assert events["connect"] == 1, events
    assert events["commit"] == 0, events
    assert events["rollback"] >= 1, events
    assert backends == [1]  # exactly one backend, named, while the run held its transaction
    assert targets and all(isinstance(t, tuple) and t[1] == db_port for t in targets), targets
    assert await counts() == (0, 0)
    assert settings.creator_incidents_refresh_enabled is False  # D12, on the success path


@pytest.mark.timeout(120)
async def test_the_statement_timeout_stops_a_slow_statement_of_the_refresh(
    empty_state, monkeypatch
):
    seed_one_failure(empty_state)
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    monkeypatch.setattr(script, "STATEMENT_TIMEOUT", "300ms")
    real_refresh = ci.refresh

    async def slow_then_refresh(db, **kwargs):
        await db.execute(text("SELECT pg_sleep(5)"))
        return await real_refresh(db, **kwargs)

    monkeypatch.setattr(ci, "refresh", slow_then_refresh)
    started = time.monotonic()
    with pytest.raises(DBAPIError) as caught:
        await script.dry_run(max_runs=100, max_seconds=60)
    assert time.monotonic() - started < 4
    assert getattr(caught.value.orig, "sqlstate", None) == "57014"  # query_canceled
    assert await counts() == (0, 0)


@pytest.mark.timeout(150)
async def test_the_lock_timeout_stops_a_lock_wait_instead_of_queueing_behind_it(
    empty_state, monkeypatch
):
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    monkeypatch.setattr(script, "LOCK_TIMEOUT", "500ms")
    with sync_session() as holder:
        holder.execute(text("LOCK TABLE creator_incident_cursor IN ACCESS EXCLUSIVE MODE"))
        try:
            with pytest.raises(DBAPIError) as caught:
                await script.dry_run(max_runs=100, max_seconds=60)
        finally:
            holder.rollback()
    assert getattr(caught.value.orig, "sqlstate", None) == "55P03"  # lock_not_available
    assert await counts() == (0, 0)


# ── D14–D17: one hard deadline, fail closed (Tadic's review of the draft) ────


def wait_until_gone(observer, name: str) -> int:
    """The run's backends left once it returned (a closing backend can linger a moment)."""
    for _ in range(40):
        left = observer.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = current_database() AND application_name = :name"
            ),
            {"name": name},
        ).scalar_one()
        if not left:
            return 0
        time.sleep(0.05)
    return left


def refresh_lock_is_free(observer) -> bool:
    got = observer.execute(
        text("SELECT pg_try_advisory_lock(:key)"), {"key": ci.LOCK_ID}
    ).scalar_one()
    if got:
        observer.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": ci.LOCK_ID})
    return bool(got)


@pytest.mark.timeout(120)
async def test_a_batch_that_outlives_the_deadline_is_stopped_inside_it_and_rolled_back(
    empty_state, monkeypatch
):
    seeded = {seed_one_failure(empty_state), seed_one_failure(empty_state)}
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    real_detect, real_refresh = ci.detect_job, ci.refresh
    stalled: list[bool] = []
    looked_at: list[uuid.UUID] = []
    finished: list[dict] = []

    def slow_detect(row, now):
        if not stalled:
            stalled.append(True)
            time.sleep(1.5)  # Python work inside the batch, past the 1 s limit
        looked_at.append(row["id"])
        return real_detect(row, now)

    async def watched_refresh(db, **kwargs):
        summary = await real_refresh(db, **kwargs)
        finished.append(summary)
        return summary

    monkeypatch.setattr(ci, "detect_job", slow_detect)
    monkeypatch.setattr(ci, "refresh", watched_refresh)
    started = time.monotonic()
    with pytest.raises(BaseException) as caught:
        await script.dry_run(max_runs=100, max_seconds=1.0)
    elapsed = time.monotonic() - started

    assert type(caught.value).__name__ == "DeadlineExceeded"
    assert stalled and finished == []  # stopped inside the batch: it never returned a summary
    # It stopped at its first statement past the deadline: refresh()'s per-row catch-all did
    # not swallow the stop and walk on through the other failed Jobs.
    assert len(seeded & set(looked_at)) <= 1, looked_at
    assert elapsed < 4
    assert await counts() == (0, 0)
    assert settings.creator_incidents_refresh_enabled is False
    with sync_session() as observer:
        assert wait_until_gone(observer, script.APPLICATION_NAME) == 0
        assert refresh_lock_is_free(observer)


@pytest.mark.timeout(120)
async def test_a_statement_running_when_the_deadline_comes_is_cut_at_the_deadline(
    empty_state, monkeypatch
):
    seed_one_failure(empty_state)
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    real_refresh = ci.refresh

    async def sleep_then_refresh(db, **kwargs):
        await db.execute(text("SELECT pg_sleep(10)"))  # well inside the 60 s statement timeout
        return await real_refresh(db, **kwargs)

    monkeypatch.setattr(ci, "refresh", sleep_then_refresh)
    started = time.monotonic()
    with pytest.raises(BaseException) as caught:
        await script.dry_run(max_runs=100, max_seconds=1.5)
    elapsed = time.monotonic() - started

    assert type(caught.value).__name__ == "DeadlineExceeded"
    assert elapsed < 4  # cut at the limit, not after the 10 s sleep
    assert await counts() == (0, 0)
    with sync_session() as observer:
        assert wait_until_gone(observer, script.APPLICATION_NAME) == 0


@pytest.mark.timeout(120)
async def test_a_timeout_caught_in_the_row_store_path_fails_closed_without_a_report(
    empty_state, monkeypatch
):
    owner = account()
    empty_state.append(owner)
    _, item = project(owner)
    at = NOW - timedelta(hours=1)
    job_id = job(owner, "processing_failed", at=at, item=item, reason="x_failed")
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    monkeypatch.setattr(script, "LOCK_TIMEOUT", "500ms")
    real_refresh = ci.refresh
    summaries: list[dict] = []

    async def watched_refresh(db, **kwargs):
        summary = await real_refresh(db, **kwargs)
        summaries.append(summary)
        return summary

    monkeypatch.setattr(ci, "refresh", watched_refresh)
    # Another transaction holds the same occurrence, uncommitted. The refresh's insert waits on
    # it, hits the lock timeout inside its savepoint, and refresh() counts that in `errors`.
    with sync_session() as holder:
        holder.add(
            CreatorIncident(
                creator_id=owner,
                project_key=f"job:{job_id}",
                kind="terminal_failure",
                stage="render",
                code="x_failed",
                source_kind="job",
                source_id=job_id,
                occurrence_key="failure#1",
                occurred_at=at,
                evidence="full",
            )
        )
        holder.flush()
        try:
            with pytest.raises(Exception) as caught:
                await script.dry_run(max_runs=100, max_seconds=60)
        finally:
            holder.rollback()

    assert type(caught.value).__name__ == "BatchFailed"
    assert summaries and summaries[0]["errors"] >= 1  # the timeout was caught inside refresh()
    assert not UUID_SHAPED.search(str(caught.value))
    assert await counts() == (0, 0)


@pytest.mark.parametrize(
    ("max_runs", "max_seconds"),
    [
        (0, 60),
        (-1, 60),
        (1001, 60),
        (True, 60),
        (100, 0),
        (100, -5),
        (100, float("nan")),
        (100, float("inf")),
        (100, 1801),
    ],
)
async def test_an_invalid_limit_is_refused_before_connecting(
    empty_state, monkeypatch, max_runs, max_seconds
):
    script = load_script()
    monkeypatch.setattr(settings, "creator_incidents_refresh_enabled", False)
    connects: list[int] = []

    def listener(*_args):
        connects.append(1)

    event.listen(Pool, "connect", listener)
    try:
        with pytest.raises(Exception) as caught:
            await script.dry_run(max_runs=max_runs, max_seconds=max_seconds)
    finally:
        event.remove(Pool, "connect", listener)
    assert type(caught.value).__name__ == "Refused"
    assert connects == []


@pytest.mark.timeout(120)
async def test_the_command_line_refuses_a_bad_limit_and_stops_plainly_at_the_deadline(
    empty_state,
):
    seed_one_failure(empty_state)
    for args in (("--max-runs", "0"), ("--max-seconds", "nan"), ("--max-seconds", "7200")):
        refused = run(*args)
        assert refused.returncode == 2, (args, refused.stdout, refused.stderr)
        assert "Refusing" in refused.stderr and refused.stdout == ""

    stopped = run("--max-seconds", "0.001")  # ends before the first statement
    assert stopped.returncode == 1, stopped.stdout
    assert "deadline" in stopped.stderr.lower()
    assert "Traceback" not in stopped.stderr and stopped.stdout == ""
    assert await counts() == (0, 0)
