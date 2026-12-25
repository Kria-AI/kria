"""The suggestion worker's Postgres pool stays bounded across thread-pool callers.

A pool per ``asyncio.to_thread`` thread, left open for the life of the process,
exhausted Postgres (``max_connections`` 100) on the api shards: four xdist
workers each kept every thread's connections, and later tests died with
``sorry, too many clients already``. ``_fresh_async_engine_pool`` only reset
``app.database.engine``, so it did not release them.

What would still fail, and what this test catches:

* one engine per caller thread: 20 threads leave about 20 ``kria-worker-loop``
  connections, above ``MAX_CONNECTIONS``;
* a new engine on every call, without disposing the previous one: repeating the
  burst, or calling ``_fresh_async_engine_pool``, grows the count;
* the per-test fixture disposing the pool but the next burst opening more than
  the cap.

The app pool has the same limit to respect. The per-test fixture abandons its
connections, and only a full garbage collection closes them. What would still
fail there, and what the last two tests catch:

* nothing collects them: a worker that has loaded a whole shard can go minutes
  between full collections, and one connection per test is left open;
* they are collected, but only after more have piled up than four workers can
  afford on one Postgres;
* every collection walks all the worker has loaded, so in a worker that holds
  parsed source trees each one takes seconds, in the setup of whichever test is next.

The caller's context is copied onto the worker loop the way ``asyncio.run``
does, so the reply language set on the caller thread is the one the body sees,
and a sending-build bind inside the body does not leak back to the caller.
"""

from __future__ import annotations

import asyncio
import gc
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

from app.config import settings
from app.database import engine as async_engine
from app.database import sync_engine, sync_session
from app.kria.reply_language import (
    bind_reply_language,
    current_reply_language,
    release_reply_language,
)
from app.services.client_protocol import (
    bind_sending_build,
    current_client_protocol,
    unbind_sending_build,
)
from app.tasks import worker_loop
from tests import conftest
from tests.conftest import MAX_ABANDONED_CONNECTIONS, fresh_async_engine_pool
from tests.postgres_required import postgres_required

_CALLERS = 20

if not (make_url(settings.database_url).database or "").endswith("_test"):
    if postgres_required():
        raise RuntimeError(
            "NOVA_REQUIRE_POSTGRES_TESTS=1 but DATABASE_URL is not a *_test database"
        )
    pytest.skip("requires a *_test database", allow_module_level=True)


def _pool_cap(pool) -> int:
    return pool._pool.maxsize + pool._max_overflow


def _worker_loop_connections() -> int:
    with sync_session() as db:
        return int(
            db.execute(
                text(
                    "select count(*) from pg_stat_activity"
                    " where application_name = :name and datname = current_database()"
                ),
                {"name": worker_loop.APPLICATION_NAME},
            ).scalar_one()
        )


def _ping() -> str | None:
    """One checkout on the shared worker loop, from whatever thread called it."""
    assert current_reply_language() == "tr"

    async def _body() -> str | None:
        assert current_reply_language() == "tr"
        sender = bind_sending_build(21)
        try:
            assert current_client_protocol() == 21
            async with worker_loop.session() as db:
                await db.scalar(text("select 1"))
        finally:
            unbind_sending_build(sender)
        return current_reply_language()

    seen = worker_loop.run(_body())
    # The bind inside the body ran on the copied context, not on this thread.
    assert current_client_protocol() is None
    return seen


async def _burst() -> None:
    token = bind_reply_language("tr")
    try:

        async def _one() -> None:
            assert await asyncio.to_thread(_ping) == "tr"

        await asyncio.gather(*(_one() for _ in range(_CALLERS)))
    finally:
        release_reply_language(token)


def _require_test_postgres() -> None:
    try:
        with sync_session() as db:
            db.execute(text("select 1"))
    except OperationalError:
        if postgres_required():
            pytest.fail("NOVA_REQUIRE_POSTGRES_TESTS=1 but the *_test Postgres is not reachable")
        pytest.skip("nova_test Postgres not reachable")


def _named_like_the_worker_loop(database: str):
    """Plain connections that carry the worker loop's application_name."""
    return create_engine(
        make_url(settings.database_url).set(database=database),
        connect_args={"application_name": worker_loop.APPLICATION_NAME},
        poolclass=NullPool,
    )


def test_a_worker_loop_connection_in_another_database_is_not_counted():
    """Another xdist worker's database on the same server is not this process's pool.

    CI gives every xdist worker its own copy of the database on one Postgres
    server, and ``pg_stat_activity`` lists the sessions of every database. The
    autouse ``_fresh_async_engine_pool`` closes the worker-loop pool only when a
    worker's next test starts, so a worker that has just run a ``kria_runtime``
    test still holds one idle ``kria-worker-loop`` connection. Counted without a
    database filter, it read 1 where the cap check below expects 0.
    """
    _require_test_postgres()
    neighbour = _named_like_the_worker_loop("postgres")
    try:
        with neighbour.connect() as other_worker:
            other_worker.execute(text("select 1"))
            fresh_async_engine_pool()
            assert _worker_loop_connections() == 0
    finally:
        neighbour.dispose()


def test_a_leaked_worker_loop_connection_in_this_database_is_still_counted():
    """The database filter must not hide a real leak.

    Connections left open in this database by the worker loop's name are all
    counted, so the cap test's ``== 0`` after the pool reset and its
    ``<= MAX_CONNECTIONS`` after a burst both fail on a leak.
    """
    _require_test_postgres()
    leaked_count = worker_loop.MAX_CONNECTIONS + 1
    here = _named_like_the_worker_loop(make_url(settings.database_url).database)
    leaked = []
    try:
        for _ in range(leaked_count):
            connection = here.connect()
            leaked.append(connection)
            connection.execute(text("select 1"))
        fresh_async_engine_pool()
        counted = _worker_loop_connections()
        assert counted == leaked_count
        assert counted != 0
        assert counted > worker_loop.MAX_CONNECTIONS
    finally:
        for connection in leaked:
            connection.close()
        here.dispose()


def test_to_thread_callers_and_the_per_test_fixture_stay_within_the_pool_cap():
    """20 thread-pool callers, then the per-test pool reset, never pass the cap."""
    try:
        with sync_session() as db:
            db.execute(text("select 1"))
    except OperationalError:
        if postgres_required():
            pytest.fail("NOVA_REQUIRE_POSTGRES_TESTS=1 but the *_test Postgres is not reachable")
        pytest.skip("nova_test Postgres not reachable")

    # The app async pool is SQLAlchemy's default (5 + 10) and the sync pool is
    # 2 + 3. Four xdist workers share max_connections=100. The worker loop's
    # own cap has to leave that sum well under 100.
    app_cap = _pool_cap(async_engine.pool)
    sync_cap = _pool_cap(sync_engine.pool)
    assert app_cap == 15
    assert sync_cap == 5
    assert worker_loop.MAX_CONNECTIONS == worker_loop.POOL_SIZE + worker_loop.MAX_OVERFLOW
    assert worker_loop.MAX_CONNECTIONS <= 2
    per_process = app_cap + sync_cap + worker_loop.MAX_CONNECTIONS
    assert 4 * (app_cap + worker_loop.MAX_CONNECTIONS) <= 72
    assert 4 * per_process < 100

    asyncio.run(_burst())
    held = _worker_loop_connections()
    assert 1 <= held <= worker_loop.MAX_CONNECTIONS

    for _ in range(5):
        fresh_async_engine_pool()
    assert _worker_loop_connections() == 0

    asyncio.run(_burst())
    held_again = _worker_loop_connections()
    assert 1 <= held_again <= worker_loop.MAX_CONNECTIONS

    fresh_async_engine_pool()
    assert _worker_loop_connections() == 0


def _still_open(pids: list[int]) -> int:
    with sync_session() as db:
        return int(
            db.execute(
                text("select count(*) from pg_stat_activity where pid = any(:pids)"),
                {"pids": pids},
            ).scalar_one()
        )


def test_connections_left_on_the_app_pool_are_closed_before_they_pile_up():
    """Tests that each leave one connection stay bounded with the collector held off."""
    _require_test_postgres()
    assert 4 * MAX_ABANDONED_CONNECTIONS <= 40
    pids: list[int] = []

    async def _one_test() -> None:
        async with async_engine.connect() as connection:
            pids.append(int(await connection.scalar(text("select pg_backend_pid()"))))

    fresh_async_engine_pool()
    gc.disable()
    try:
        for _ in range(3 * MAX_ABANDONED_CONNECTIONS):
            asyncio.run(_one_test())
            fresh_async_engine_pool()
        assert len(set(pids)) == len(pids)
        # A closed socket's server process needs a moment to leave pg_stat_activity.
        deadline = time.monotonic() + 5
        while (held := _still_open(pids)) > MAX_ABANDONED_CONNECTIONS:
            assert time.monotonic() < deadline, f"{held} of {len(pids)} connections still open"
            time.sleep(0.05)
    finally:
        gc.enable()


def test_closing_them_does_not_walk_everything_the_worker_has_loaded_again(monkeypatch):
    """After a collection, what the worker holds is left out of the next one."""
    loaded = [[] for _ in range(100_000)]
    monkeypatch.setattr(conftest, "_abandoned_connections", MAX_ABANDONED_CONNECTIONS)
    fresh_async_engine_pool()
    assert conftest._abandoned_connections == 0
    assert len(gc.get_objects()) < len(loaded)
