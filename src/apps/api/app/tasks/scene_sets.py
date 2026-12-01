"""Open a scene set for a thread whose video was just made (KRI-1709).

Enqueue-only from the render-ready path: `enqueue_server_scene_set` re-checks the flag and never
raises, so a scene problem can never fail a render. The task is text-only (no render, no spend).
"""

from __future__ import annotations

import structlog

from app.config import settings
from app.services import scene_set_backend
from app.services.scene_set_open import open_server_set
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
        if not settings.generated_scenes_for(creator_id):
            return False
        open_server_scene_set.apply_async(
            kwargs={"thread_id": str(thread_id)}, queue="agent-control", expires=600
        )
        return True
    except Exception:  # noqa: BLE001 - scenes are an enhancement, never a render failure
        log.warning("scene_set_enqueue_failed", thread_id=str(thread_id), exc_info=True)
        return False
