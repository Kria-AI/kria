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
``sorry, too many clients already``. One loop per process keeps the pool at a
few connections no matter how many caller threads there are.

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
_guard = threading.Lock()
_pid: int | None = None
_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None
_maker: async_sessionmaker[AsyncSession] | None = None


def _serve(ready: threading.Event) -> None:
    global _loop
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _loop = loop
    ready.set()
    loop.run_forever()


def _ensure() -> asyncio.AbstractEventLoop:
    global _pid, _loop, _thread, _maker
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
    The pool stays small on purpose: a pytest shard's four workers share one
    Postgres limited to 100 connections.
    """
    global _maker
    loop = asyncio.get_running_loop()
    if loop is not _loop:
        raise RuntimeError("worker_loop.session() must run on the worker loop")
    maker = _maker
    if maker is None:
        engine = create_async_engine(
            settings.asyncpg_database_url,
            pool_pre_ping=True,
            pool_recycle=300,
            pool_size=1,
            max_overflow=2,
        )
        maker = async_sessionmaker(engine, expire_on_commit=False)
        _maker = maker
    return maker()
