"""KRI-1809 repeat-failure refresh: Beat → `maintenance` queue on `light`, every 600 s.

Reads turns and Jobs, stores code-only incidents (`app/services/creator_incidents.py`). No AI
calls, no media reads. Off unless CREATOR_INCIDENTS_REFRESH_ENABLED; bounded so it can never
hold one of light's two slots for long (it shares them with Beat and chat turns, KRI-1650).
"""

import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.services.creator_incidents import refresh
from app.worker import celery_app


async def _refresh():
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            return await refresh(db)
    finally:
        await engine.dispose()


@celery_app.task(name="app.tasks.creator_incidents.refresh", soft_time_limit=240, time_limit=300)
def refresh_creator_incidents():
    if not settings.creator_incidents_refresh_enabled:
        return {"status": "disabled"}
    return asyncio.run(_refresh())
