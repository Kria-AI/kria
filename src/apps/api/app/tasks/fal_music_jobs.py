"""Poll a paid fal music job and keep its result (KRI-1825). Rules: services/fal_music_jobs.py."""

from __future__ import annotations

import uuid

from app.services import fal_music_jobs as jobs
from app.tasks.scene_render import SCENE_RENDER_QUEUE
from app.worker import celery_app


@celery_app.task(name="tasks.poll_fal_music_job", soft_time_limit=150, time_limit=180)
def poll_fal_music_job(operation_id: str, attempt: int = 0) -> str:
    return jobs.poll_music_job(uuid.UUID(operation_id), attempt=attempt)


@celery_app.task(
    name="tasks.admit_fal_music_job",
    queue=SCENE_RENDER_QUEUE,
    soft_time_limit=240,
    time_limit=270,
)
def admit_fal_music_job(operation_id: str) -> str:
    return jobs.admit_music_job(uuid.UUID(operation_id))
