"""Open a scene set for a thread whose video was just made (KRI-1709), or whose first video is
waiting on its render approval (KRI-1716).

Enqueue-only from the render-ready path and the draft-turn commit: each enqueue re-checks the flag
and never raises, so a scene problem can never fail a render or a turn. Opening is text-only (one
proposer call, no render); settling the first video's planned scenes follows operations that
already exist.
"""

from __future__ import annotations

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
