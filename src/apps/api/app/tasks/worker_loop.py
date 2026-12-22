"""One event loop and one pooled engine per thread for short worker bodies.

Live planning still uses ``asyncio.run`` and a ``NullPool`` engine: a Celery child
plans each turn on a brand-new loop, and an asyncpg connection checked out on
the previous turn's loop fails its pre-ping ("attached to a different loop").
That contract stays in ``kria_runtime._plan_with_live_agent``.

A pinned-tap plan and the suggestion worker are different. Each one is a short
read of a thread, and a single creation does dozens of them. Opening a
``NullPool`` engine on a fresh loop every time pays a new Postgres handshake
for a call that otherwise takes about as long as the handshake. These run on
the loop kept here, so the engine stays on that loop and the next call checks
a connection out of the pool.

The coroutine runs on the caller's thread, so context vars the caller set
(reply language, the sending build) are visible, the same as ``asyncio.run``.
A forked child starts its own loop: the one inherited from the parent belongs
to a process that no longer exists.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Awaitable
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings

_T = TypeVar("_T")
_local = threading.local()


def _loop() -> asyncio.AbstractEventLoop:
    pid = os.getpid()
    loop = getattr(_local, "loop", None)
    if loop is None or loop.is_closed() or getattr(_local, "pid", None) != pid:
        loop = asyncio.new_event_loop()
        _local.loop = loop
        _local.pid = pid
        # Drop a loop or engine inherited across fork. The child's copy of the
        # parent's connections is not usable, and disposing it from here would
        # need the parent's loop.
        _local.engine_loop = None
        _local.maker = None
    asyncio.set_event_loop(loop)
    return loop


def run(coro: Awaitable[_T]) -> _T:
    """Run ``coro`` on this thread's worker loop, to completion."""
    return _loop().run_until_complete(coro)


def session() -> AsyncSession:
    """A session on the running worker loop's pooled engine.

    Call this from inside the coroutine passed to ``run``. The engine is
    created on first use and kept for every later call on the same loop.
    """
    loop = asyncio.get_running_loop()
    maker = getattr(_local, "maker", None)
    if maker is None or getattr(_local, "engine_loop", None) is not loop:
        engine = create_async_engine(
            settings.asyncpg_database_url,
            pool_pre_ping=True,
            pool_recycle=300,
            pool_size=2,
            max_overflow=2,
        )
        maker = async_sessionmaker(engine, expire_on_commit=False)
        _local.maker = maker
        _local.engine_loop = loop
    return maker()
