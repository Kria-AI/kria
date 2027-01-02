"""Poll a paid fal video job and keep its result (KRI-1818). Rules: services/fal_video_jobs.py."""

from __future__ import annotations

import uuid

from app.services import fal_video_jobs as jobs
from app.tasks.scene_render import SCENE_RENDER_QUEUE
from app.worker import celery_app


# On `light` (MAINTENANCE_TASK_NAMES): a countdown message does not keep the render worker awake, so
# each poll would wait for that machine to restart.
@celery_app.task(name="tasks.poll_fal_video_job", soft_time_limit=150, time_limit=180)
def poll_fal_video_job(operation_id: str, attempt: int = 0) -> str:
    return jobs.poll_video_job(uuid.UUID(operation_id), attempt=attempt)


# On `light` too: it uploads a stored piece of footage and orders one clip.
@celery_app.task(name="tasks.remake_visual_ask", soft_time_limit=150, time_limit=180)
def remake_visual_ask(operation_id: str) -> str:
    from app.services import visual_asks  # noqa: PLC0415

    return visual_asks.remake(uuid.UUID(operation_id))


# On `light` too: one frame and one paid picture, while the creator waits for it.
@celery_app.task(name="tasks.draw_visual_preview", soft_time_limit=150, time_limit=180)
def draw_visual_preview(owner_id: str, item_id: str, wanted_id: str, attempt: int) -> str:
    from app.services import visual_previews  # noqa: PLC0415

    ids = (uuid.UUID(owner_id), uuid.UUID(item_id), uuid.UUID(wanted_id))
    return visual_previews.draw(*ids, attempt)


# Cuts her footage for fal, like `remake_visual_ask`, and may wait for a picture first.
@celery_app.task(name="tasks.make_visual_look_shot", soft_time_limit=150, time_limit=180)
def make_visual_look_shot(
    owner_id: str,
    item_id: str,
    look_id: str,
    ask_ids: list[str] | str,  # one id in messages sent before row L18
    tap: int,
    waited: int = 0,
) -> list[str]:
    from app.services import visual_looks  # noqa: PLC0415

    shots = [ask_ids] if isinstance(ask_ids, str) else ask_ids
    ids = (uuid.UUID(owner_id), uuid.UUID(item_id), uuid.UUID(look_id))
    return visual_looks.make_shots(*ids, [uuid.UUID(shot) for shot in shots], tap, waited)


# The encode needs the render worker.
@celery_app.task(
    name="tasks.admit_fal_video_job",
    queue=SCENE_RENDER_QUEUE,
    soft_time_limit=240,
    time_limit=270,
)
def admit_fal_video_job(operation_id: str) -> str:
    return jobs.admit_video_job(uuid.UUID(operation_id))


# One part of a clip longer than one request. Cutting it is work for the render worker too.
@celery_app.task(
    name="tasks.make_visual_ask_piece",
    queue=SCENE_RENDER_QUEUE,
    soft_time_limit=240,
    time_limit=270,
)
def make_visual_ask_piece(owner_id: str, item_id: str, ask_id: str, tap: int, number: int) -> str:
    from app.services import visual_asks  # noqa: PLC0415

    ids = (uuid.UUID(owner_id), uuid.UUID(item_id), uuid.UUID(ask_id))
    return visual_asks.make_piece(*ids, tap, number)


# Encodes the whole shot: about as long as it plays, and the longest video has four minutes.
@celery_app.task(
    name="tasks.join_visual_ask",
    queue=SCENE_RENDER_QUEUE,
    soft_time_limit=1500,
    time_limit=1560,
)
def join_visual_ask(owner_id: str, item_id: str, ask_id: str, tap: int) -> str:
    from app.services import visual_asks  # noqa: PLC0415

    return visual_asks.join(uuid.UUID(owner_id), uuid.UUID(item_id), uuid.UUID(ask_id), tap)
