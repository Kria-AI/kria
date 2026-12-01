"""Render one generated scene and store it in the creator's Visuals (KRI-1706).

Asset generation, not a video render: there is no Job, so the cloud-render policy
(`services/cloud_render_policy.py`) never applies. Lifecycle: `services/generated_scenes.py`.
"""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

import structlog
from billiard.exceptions import SoftTimeLimitExceeded

from app.database import sync_session
from app.pipeline.scene_render import SceneCheckError, render_scene
from app.services import generated_scenes as scenes
from app.services import scene_pictures
from app.worker import celery_app

log = structlog.get_logger()

# A render-worker queue, so publishing wakes the autostopped worker (worker.py's
# before_task_publish hook) and the render never lands on the 1 GB `light` machine.
SCENE_RENDER_QUEUE = "overlay-jobs"


@celery_app.task(
    name="tasks.render_generated_scene",
    bind=True,
    queue=SCENE_RENDER_QUEUE,
    # The renderer's own subprocess timeout is 300 s. The hard limit is the claim lease
    # (generated_scenes.CLAIM_LEASE) and stays under the broker's 1900 s visibility timeout.
    soft_time_limit=420,
    time_limit=480,
    max_retries=3,
)
def render_generated_scene(self, operation_id: str) -> str:
    return run_scene_render(uuid.UUID(operation_id), retry=self.retry)


def run_scene_render(operation_id: uuid.UUID, *, retry=None, render=render_scene) -> str:
    with sync_session() as db:
        claim = scenes.claim_scene(db, operation_id)
    if claim is None:
        return "skipped"
    if isinstance(claim, scenes.Busy):
        if retry is None:
            return "busy"
        raise retry(countdown=claim.retry_in_s)
    failure = "storage_failed"
    try:
        with tempfile.TemporaryDirectory(prefix="kria_scene_") as directory:
            local = Path(directory) / "scene.mp4"
            try:
                assets = scene_pictures.files(claim.owner_id, claim.item_id, claim.doc, directory)
            except LookupError:
                failure = "scene_picture_missing"
                raise
            failure = "scene_render_failed"
            try:
                render(
                    claim.doc,
                    str(local),
                    assets=assets,
                    render_scale=scene_pictures.render_scale(claim.doc),
                )
            except SceneCheckError:
                failure = "scene_check_failed"
                raise
            video = scenes.inspect_scene_video(local, claim.doc)
            failure = "storage_failed"
            metadata = scenes.store_scene_video(claim, local, video)
        failure = "scene_admission_failed"
        with sync_session() as db:
            operation = scenes.admit_scene(db, claim, video, metadata)
            asset_id = operation.asset_id if operation is not None else None
        if asset_id is None:
            return "superseded"
        scenes.enqueue_poster(asset_id)
        return "ready"
    except SoftTimeLimitExceeded:
        failure = "scene_render_timeout"
    except Exception:
        log.warning(
            "generated_scene_failed",
            operation_id=str(operation_id),
            failure_code=failure,
            exc_info=True,
        )
    with sync_session() as db:
        scenes.fail_claim(db, claim, failure)
    return "failed"
