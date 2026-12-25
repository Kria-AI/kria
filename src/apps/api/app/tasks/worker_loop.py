"""One event loop and one pooled engine per process for short worker bodies.

Live planning still uses ``asyncio.run`` and a ``NullPool`` engine: a Celery child
plans each turn on a brand-new loop, and an asyncpg connection checked out on
the previous turn's loop fails its pre-ping ("attached to a different loop").
That contract stays in ``kria_runtime._plan_with_live_agent``.

A pinned-tap plan and the suggestion worker are different. Each one is a short
read of a thread, and a single creation does dozens of them. Opening a
``NullPool`` engine on a fresh loop every time pays a new Postgres handshake
for a call that otherwise takes about as long as the handshake. These run on
one loop kept here, so the engine stays on that loop and the next call checks
a connection out of the pool.

Callers are often a thread-pool thread (``asyncio.to_thread``). A loop and a
pool per caller thread holds one Postgres connection per thread for the life of
the process. Four pytest-xdist workers then exhaust ``max_connections`` (CI's
Postgres is the image default, 100) and later tests die with
``sorry, too many clients already``. One loop per process, with a pool of
``POOL_SIZE + MAX_OVERFLOW`` connections, stays at that cap no matter how many
caller threads there are. ``tests/conftest.py`` closes the pool before each
test, so a shard does not keep the connections after the test that opened them.

The coroutine is scheduled inside a copy of the caller's context, the same way
``asyncio.run`` does, so context vars the caller set (reply language, the turn
recorder) are visible. A forked child starts its own loop thread: threads and
connections do not survive fork.
"""

from __future__ import annotations

import asyncio
import contextvars
import os
import threading
from collections.abc import Awaitable
from concurrent.futures import Future
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings

_T = TypeVar("_T")
# One checked-out session is the steady state (callers await one plan at a time).
# One overflow covers a suggester prepare overlapping a pinned-tap plan.
# 4 xdist workers x (app async pool 5+10, sync pool 2+3, this 1+1) = 88,
# under Postgres's 100, with the app and sync pools unchanged from before.
POOL_SIZE = 1
MAX_OVERFLOW = 1
MAX_CONNECTIONS = POOL_SIZE + MAX_OVERFLOW
APPLICATION_NAME = "kria-worker-loop"

_guard = threading.Lock()
_pid: int | None = None
_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None
_engine = None
_maker: async_sessionmaker[AsyncSession] | None = None


def _serve(ready: threading.Event) -> None:
    global _loop
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _loop = loop
    ready.set()
    loop.run_forever()


def _ensure() -> asyncio.AbstractEventLoop:
    global _engine, _pid, _loop, _thread, _maker
    pid = os.getpid()
    with _guard:
        if (
            _pid == pid
            and _thread is not None
            and _thread.is_alive()
            and _loop is not None
            and not _loop.is_closed()
        ):
            return _loop
        # New process, or the loop thread died. Drop an engine inherited across
        # fork: its connections belong to the parent.
        _engine = None
        _maker = None
        _pid = pid
        _loop = None
        ready = threading.Event()
        _thread = threading.Thread(
            target=_serve, args=(ready,), name="kria-worker-loop", daemon=True
        )
        _thread.start()
        ready.wait()
        assert _loop is not None
        return _loop


def run(coro: Awaitable[_T]) -> _T:
    """Run ``coro`` on this process's worker loop, to completion."""
    loop = _ensure()
    if threading.current_thread() is _thread:
        raise RuntimeError("worker_loop.run cannot be called from the worker loop thread")
    ctx = contextvars.copy_context()

    async def _in_context() -> _T:
        return await coro

    done: Future[_T] = Future()

    def _finish(task: asyncio.Task[_T]) -> None:
        if done.done():
            return
        if task.cancelled():
            done.cancel()
            return
        exc = task.exception()
        if exc is not None:
            done.set_exception(exc)
        else:
            done.set_result(task.result())

    def _schedule() -> None:
        try:
            task = ctx.run(asyncio.ensure_future, _in_context())
        except BaseException as exc:  # noqa: BLE001 - deliver it to the caller
            done.set_exception(exc)
            return
        task.add_done_callback(_finish)

    loop.call_soon_threadsafe(_schedule)
    return done.result()


def session() -> AsyncSession:
    """A session on the worker loop's pooled engine.

    Call this from inside the coroutine passed to ``run``. The engine is
    created on first use and kept for every later call on this process's loop.
    """
    global _engine, _maker
    loop = asyncio.get_running_loop()
    if loop is not _loop:
        raise RuntimeError("worker_loop.session() must run on the worker loop")
    maker = _maker
    if maker is None:
        engine = create_async_engine(
            settings.asyncpg_database_url,
            pool_pre_ping=True,
            pool_recycle=300,
            pool_size=POOL_SIZE,
            max_overflow=MAX_OVERFLOW,
            connect_args={"server_settings": {"application_name": APPLICATION_NAME}},
        )
        maker = async_sessionmaker(engine, expire_on_commit=False)
        _engine = engine
        _maker = maker
    return maker()


def close_pool() -> None:
    """Close this process's worker-loop connections.

    A no-op until :func:`session` has opened the engine, so the per-test fixture
    can call it for every test without starting a loop. The loop thread stays
    up; the next :func:`session` opens a new pool on it.
    """
    global _engine, _maker
    with _guard:
        engine = _engine
        loop = _loop
        thread = _thread
        _engine = None
        _maker = None
    if (
        engine is None
        or loop is None
        or thread is None
        or not thread.is_alive()
        or loop.is_closed()
    ):
        return
    asyncio.run_coroutine_threadsafe(engine.dispose(), loop).result(timeout=30)
