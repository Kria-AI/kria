"""Open a scene set for a thread whose video was just made (KRI-1709), or whose first video is
waiting on its render approval (KRI-1716), and start the scene asks a chat turn made (KRI-1730).

Enqueue-only from the render-ready path and the turn commit: each enqueue re-checks the flag and
never raises, so a scene problem can never fail a render or a turn. Opening is text-only (one
proposer call, no render); settling the first video's planned scenes follows operations that
already exist; a chat change is only recorded here, and the phone's resume poll makes it.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import structlog

from app.services import scene_set_backend
from app.services.generated_scenes import generated_scenes_available
from app.services.scene_set_open import open_planned_set, open_server_set
from app.worker import celery_app

log = structlog.get_logger()

# The worker opens server sets with the backend of its own process.
scene_set_backend.install()


@celery_app.task(
    name="tasks.open_server_scene_set",
    soft_time_limit=90,
    time_limit=120,
    max_retries=0,
)
def open_server_scene_set(thread_id: str) -> str:
    outcome = open_server_set(thread_id)
    log.info("scene_set_server_open", thread_id=thread_id, outcome=outcome)
    return outcome


def enqueue_server_scene_set(thread_id: object, *, creator_id: object) -> bool:
    try:
        if not generated_scenes_available(creator_id):
            return False
        open_server_scene_set.apply_async(
            kwargs={"thread_id": str(thread_id)}, queue="agent-control", expires=600
        )
        return True
    except Exception:  # noqa: BLE001 - scenes are an enhancement, never a render failure
        log.warning("scene_set_enqueue_failed", thread_id=str(thread_id), exc_info=True)
        return False


@celery_app.task(
    name="tasks.open_planned_scene_set",
    soft_time_limit=90,
    time_limit=120,
    max_retries=0,
)
def open_planned_scene_set(thread_id: str) -> str:
    outcome = open_planned_set(thread_id)
    log.info("scene_set_planned_open", thread_id=thread_id, outcome=outcome)
    return outcome


def enqueue_planned_scene_set(thread_id: object, *, creator_id: object) -> bool:
    try:
        if not generated_scenes_available(creator_id):
            return False
        open_planned_scene_set.apply_async(
            kwargs={"thread_id": str(thread_id)}, queue="agent-control", expires=600
        )
        return True
    except Exception:  # noqa: BLE001 - scenes are an enhancement, never a turn failure
        log.warning("scene_set_planned_enqueue_failed", thread_id=str(thread_id), exc_info=True)
        return False


@celery_app.task(
    name="tasks.run_chat_scene_actions",
    soft_time_limit=90,
    time_limit=120,
    max_retries=0,
)
def run_chat_scene_actions(thread_id: str, owner_id: str, actions: list[dict[str, Any]]) -> list:
    return asyncio.run(_run_chat_scene_actions(thread_id, owner_id, actions))


async def _run_chat_scene_actions(
    thread_id: str, owner_id: str, actions: list[dict[str, Any]]
) -> list[str]:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: PLC0415
    from sqlalchemy.pool import NullPool  # noqa: PLC0415

    from app.kria import scene_chat  # noqa: PLC0415

    # A loop of its own per run, as the turn task plans on: a pooled engine is bound to the loop
    # that opened it.
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            return await scene_chat.run(
                db,
                thread_id=uuid.UUID(thread_id),
                owner_id=uuid.UUID(owner_id),
                payload=actions,
            )
    finally:
        await engine.dispose()


def enqueue_chat_scene_actions(
    thread_id: object, *, creator_id: object, actions: list[dict[str, Any]]
) -> bool:
    try:
        if not settings.generated_scenes_for(creator_id):
            return False
        run_chat_scene_actions.apply_async(
            kwargs={"thread_id": str(thread_id), "owner_id": str(creator_id), "actions": actions},
            queue="agent-control",
            expires=600,
        )
        return True
    except Exception:  # noqa: BLE001 - scenes are an enhancement, never a turn failure
        log.warning("scene_chat_enqueue_failed", thread_id=str(thread_id), exc_info=True)
        return False
