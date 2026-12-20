"""Open a scene set for a thread whose video was just made (KRI-1709), or whose first video is
waiting on its render approval (KRI-1716), and start the scene asks a chat turn made (KRI-1730).

Enqueue-only from the render-ready path and the turn commit: each enqueue re-checks the flag and
never raises, so a scene problem can never fail a render or a turn. Opening is text-only (one
proposer call, no render); settling the first video's planned scenes follows operations that
already exist; a chat change is only recorded here, and the phone's resume poll makes it.

Every task here is safe to run again: its ids derive from the thread or the turn, and what a run
already wrote is found and left alone. So each retries what fails on the database
(``_RETRY``), and the chat asks, which a reply has already named, are republished from the turn's
plan when their enqueue was lost (``redrive_chat_scene_actions``).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import structlog
from sqlalchemy import exists, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import aliased

from app.database import sync_session
from app.models import CreationThread, CreatorAgentTurn
from app.services import scene_set_backend
from app.services.generated_scenes import generated_scenes_available
from app.services.scene_set_open import open_planned_set, open_server_set
from app.worker import celery_app

log = structlog.get_logger()

# The worker opens server sets with the backend of its own process.
scene_set_backend.install()

ENQUEUE_EXPIRES_S = 600

# A retry keeps the message's expiry, so the runs and their backoff must end inside it
# (``tests/tasks/test_scene_task_retry.py``); a message that expires anyway is republished by the
# chat sweep.
_RETRY = {
    "autoretry_for": (DBAPIError, OSError),
    "max_retries": 3,
    "retry_backoff": 5,
    "retry_backoff_max": 30,
    "retry_jitter": False,
}


@celery_app.task(
    name="tasks.open_server_scene_set",
    soft_time_limit=90,
    time_limit=120,
    **_RETRY,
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
            kwargs={"thread_id": str(thread_id)}, queue="agent-control", expires=ENQUEUE_EXPIRES_S
        )
        return True
    except Exception:  # noqa: BLE001 - scenes are an enhancement, never a render failure
        log.warning("scene_set_enqueue_failed", thread_id=str(thread_id), exc_info=True)
        return False


@celery_app.task(
    name="tasks.open_planned_scene_set",
    soft_time_limit=90,
    time_limit=120,
    **_RETRY,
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
            kwargs={"thread_id": str(thread_id)}, queue="agent-control", expires=ENQUEUE_EXPIRES_S
        )
        return True
    except Exception:  # noqa: BLE001 - scenes are an enhancement, never a turn failure
        log.warning("scene_set_planned_enqueue_failed", thread_id=str(thread_id), exc_info=True)
        return False


@celery_app.task(
    name="tasks.run_chat_scene_actions",
    soft_time_limit=90,
    time_limit=120,
    **_RETRY,
)
def run_chat_scene_actions(turn_id: str) -> list[str]:
    return asyncio.run(_run_chat_scene_actions(turn_id))


async def _run_chat_scene_actions(turn_id: str) -> list[str]:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: PLC0415
    from sqlalchemy.pool import NullPool  # noqa: PLC0415

    from app.config import settings  # noqa: PLC0415
    from app.kria import scene_chat  # noqa: PLC0415

    # A loop of its own per run, as the turn task plans on: a pooled engine is bound to the loop
    # that opened it.
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            return await scene_chat.run(db, turn_id=uuid.UUID(turn_id))
    finally:
        await engine.dispose()


def enqueue_chat_scene_actions(turn_id: object, *, creator_id: object) -> bool:
    """Only the turn's id travels: the task reads the asks from the plan the turn committed."""
    try:
        if not generated_scenes_available(creator_id):
            return False
        run_chat_scene_actions.apply_async(
            kwargs={"turn_id": str(turn_id)}, queue="agent-control", expires=ENQUEUE_EXPIRES_S
        )
        return True
    except Exception:  # noqa: BLE001 - scenes are an enhancement, never a turn failure
        log.warning("scene_chat_enqueue_failed", turn_id=str(turn_id), exc_info=True)
        return False


CHAT_REDRIVE_GRACE_S = 180
CHAT_REDRIVE_WINDOW_S = 1800
_CHAT_REDRIVE_SCAN = 200


@celery_app.task(
    name="tasks.redrive_chat_scene_actions", soft_time_limit=50, time_limit=60, max_retries=0
)
def redrive_chat_scene_actions() -> int:
    """Republish the chat turns whose scene asks never left a mark: an enqueue that failed, a
    message that expired in a backed-up queue, a worker that died between the commit and the
    publish. Only turns past the first delivery's time limit and inside the window (an ask later
    than that would land on an edit she has left), and never one the creator has since followed
    with another scene ask: her newest ask is the one she wants, and the old one made late would
    make the same scene twice."""
    from app.kria import scene_chat  # noqa: PLC0415
    from app.kria.scene_set import STATE_KEY  # noqa: PLC0415

    age = CreatorAgentTurn.created_at
    later = aliased(CreatorAgentTurn)
    with sync_session() as db:
        turns = db.execute(
            select(
                CreatorAgentTurn.id,
                CreatorAgentTurn.thread_id,
                CreatorAgentTurn.plan_json["scene_actions"],
            )
            .where(
                text("jsonb_typeof(plan_json -> 'scene_actions') = 'array'"),
                ~exists().where(
                    later.thread_id == CreatorAgentTurn.thread_id,
                    later.created_at > age,
                    func.jsonb_typeof(later.plan_json["scene_actions"]) == "array",
                ),
                age > func.now() - timedelta(seconds=CHAT_REDRIVE_WINDOW_S),
                age < func.now() - timedelta(seconds=CHAT_REDRIVE_GRACE_S),
                CreatorAgentTurn.updated_at < func.now() - timedelta(seconds=CHAT_REDRIVE_GRACE_S),
            )
            .order_by(age)
            .limit(_CHAT_REDRIVE_SCAN)
        ).all()
        pending = []
        for turn_id, thread_id, payload in turns:
            thread = db.get(CreationThread, thread_id)
            if thread is not None and scene_chat.unstarted(
                payload, (thread.state or {}).get(STATE_KEY) or {}
            ):
                pending.append((turn_id, thread.creator_id))
    republished = sum(
        enqueue_chat_scene_actions(turn_id, creator_id=creator_id)
        for turn_id, creator_id in pending
    )
    log.info("scene_chat_redriven", scanned=len(turns), republished=republished)
    return republished


@celery_app.task(
    name="tasks.run_chat_cutaway_actions",
    soft_time_limit=90,
    time_limit=120,
    **_RETRY,
)
def run_chat_cutaway_actions(turn_id: str) -> list[str]:
    return asyncio.run(_run_chat_cutaway_actions(turn_id))


async def _run_chat_cutaway_actions(turn_id: str) -> list[str]:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: PLC0415
    from sqlalchemy.pool import NullPool  # noqa: PLC0415

    from app.config import settings  # noqa: PLC0415
    from app.kria import cutaway_chat  # noqa: PLC0415

    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            return await cutaway_chat.run(db, turn_id=uuid.UUID(turn_id))
    finally:
        await engine.dispose()


def enqueue_chat_cutaway_actions(turn_id: object, *, creator_id: object) -> bool:
    """Only the turn's id travels: the task reads the offers from the plan the turn committed."""
    from app.services.cutaways import available  # noqa: PLC0415

    try:
        if not available(creator_id):
            return False
        run_chat_cutaway_actions.apply_async(
            kwargs={"turn_id": str(turn_id)}, queue="agent-control", expires=ENQUEUE_EXPIRES_S
        )
        return True
    except Exception:  # noqa: BLE001 - clips are an enhancement, never a turn failure
        log.warning("cutaway_chat_enqueue_failed", turn_id=str(turn_id), exc_info=True)
        return False


@celery_app.task(
    name="tasks.redrive_chat_cutaway_actions", soft_time_limit=50, time_limit=60, max_retries=0
)
def redrive_chat_cutaway_actions() -> int:
    """Republish chat turns whose clip offers never left a mark."""
    from app.kria import cutaway_chat  # noqa: PLC0415

    age = CreatorAgentTurn.created_at
    later = aliased(CreatorAgentTurn)
    with sync_session() as db:
        turns = db.execute(
            select(
                CreatorAgentTurn.id,
                CreatorAgentTurn.thread_id,
                CreatorAgentTurn.plan_json["cutaway_actions"],
            )
            .where(
                text("jsonb_typeof(plan_json -> 'cutaway_actions') = 'array'"),
                ~exists().where(
                    later.thread_id == CreatorAgentTurn.thread_id,
                    later.created_at > age,
                    func.jsonb_typeof(later.plan_json["cutaway_actions"]) == "array",
                ),
                age > func.now() - timedelta(seconds=CHAT_REDRIVE_WINDOW_S),
                age < func.now() - timedelta(seconds=CHAT_REDRIVE_GRACE_S),
                CreatorAgentTurn.updated_at < func.now() - timedelta(seconds=CHAT_REDRIVE_GRACE_S),
            )
            .order_by(age)
            .limit(_CHAT_REDRIVE_SCAN)
        ).all()
        pending = []
        for turn_id, thread_id, payload in turns:
            thread = db.get(CreationThread, thread_id)
            if thread is not None and cutaway_chat.unstarted(
                payload, (thread.state or {}).get(cutaway_chat.STATE_KEY) or {}
            ):
                pending.append((turn_id, thread.creator_id))
    republished = sum(
        enqueue_chat_cutaway_actions(turn_id, creator_id=creator_id)
        for turn_id, creator_id in pending
    )
    log.info("cutaway_chat_redriven", scanned=len(turns), republished=republished)
    return republished
