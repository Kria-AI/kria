"""Render one generated scene and store it in the creator's Visuals (KRI-1706).

Asset generation, not a video render: there is no Job, so the cloud-render policy
(`services/cloud_render_policy.py`) never applies. Lifecycle: `services/generated_scenes.py`.

A scene the scene set made carries a frame check (KRI-1732): after the render and before it is
stored, `_look` reads three of its frames (`services/scene_frame_check.py`). The look is kept on
the operation first, so a redelivery reuses it and never pays twice; a fail fails the operation
and the scene never becomes a Visual.
"""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

import structlog
from billiard.exceptions import SoftTimeLimitExceeded

from app import storage
from app.database import sync_session
from app.pipeline.scene_render import SceneCheckError, render_scene
from app.services import generated_scenes as scenes
from app.services import scene_pictures
from app.services.visual_pool_capacity import VISUALS_FULL, VisualsFull, has_room_sync
from app.worker import celery_app

log = structlog.get_logger()

# A render-worker queue, so publishing wakes the autostopped worker (worker.py's
# before_task_publish hook) and the render never lands on the `light` machine.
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


# The design of an animation over a Montage. It waits for a model, and its render comes here next.
# Its limit is how long `visual_graphics` waits before it takes a message for lost.
@celery_app.task(
    name="tasks.make_visual_graphic",
    queue=SCENE_RENDER_QUEUE,
    soft_time_limit=330,
    time_limit=360,
)
def make_visual_graphic(owner_id: str, item_id: str, ask_id: str, number: int) -> str:
    from app.services import visual_graphics  # noqa: PLC0415

    ids = (uuid.UUID(owner_id), uuid.UUID(item_id), uuid.UUID(ask_id))
    return visual_graphics.make(*ids, number)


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
    metadata = None
    try:
        with sync_session() as db:
            if not has_room_sync(db, claim.item_id):
                raise VisualsFull()  # full already: neither render nor store (KRI-1727)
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
            if claim.frame_check is not None:
                failure = "scene_admission_failed"
                record = _look(claim, local)
                with sync_session() as db:
                    held = scenes.record_frames(db, claim, record)
                _trace_look(claim, record)
                if not held:
                    return "superseded"
                if record["status"] == "fail":
                    return "failed"
            failure = "storage_failed"
            with sync_session() as db:
                if not has_room_sync(db, claim.item_id):
                    raise VisualsFull()  # filled while it was drawn: never stored (KRI-1727)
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
    except VisualsFull:
        # Her Visuals filled while it was made (KRI-1727): no 101st row, and no file of it left
        # in her pool. It fails retryable and is not counted against her day's scenes.
        failure = VISUALS_FULL
        if metadata is not None:
            _drop_stored(operation_id, metadata)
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


def _drop_stored(operation_id: uuid.UUID, metadata: storage.ObjectMetadata) -> None:
    """Delete the scene file the admission refused: exactly the generation this attempt stored,
    which no Visuals row points at. A failed delete is logged, never raised."""
    if not storage.delete_object_generation_best_effort(
        metadata.path, generation=str(metadata.generation)
    ):
        log.warning(
            "generated_scene_refused_file_kept",
            operation_id=str(operation_id),
            gcs_path=metadata.path,
        )


def _look(claim: scenes.Claim, local: Path) -> dict:
    """The look at this render, as the operation keeps it. Never raises: a look that cannot be
    taken leaves the scene ``unchecked``, never failed, so it never blocks the creator."""
    from app.agents._runtime import RunContext  # noqa: PLC0415
    from app.pipeline.scene_doc import SceneDoc  # noqa: PLC0415
    from app.services import scene_frame_check as sfc  # noqa: PLC0415

    ask = claim.frame_check or {}
    if claim.frames:
        # A redelivery renders the same document again: its look, maybe paid, stands.
        return claim.frames
    try:
        doc = SceneDoc.model_validate(claim.doc)
        frames = sfc.frames_from_video(str(local), doc)
        verdict = sfc.look_at_render(
            doc,
            frames,
            stage=ask["stage"],
            idea=ask["idea"],
            edited=bool((ask.get("design") or {}).get("edit")),
            language=ask.get("language") or "",
            run_context=RunContext(
                creator_id=str(claim.owner_id),
                plan_item_id=str(claim.item_id),
                job_id=str(ask["job_id"]) if ask.get("job_id") else None,
                request_id=f"scene-frames:{claim.operation_id}",
            ),
            operation_id=str(claim.operation_id),
        )
        return sfc.verdict_record(verdict, stage=ask["stage"], frames=frames)
    except sfc.OpaqueSceneBackground as exc:
        return {
            "status": "fail",
            "codes": ["opaque_background"],
            "findings": [["opaque_background", None, exc.args[0]]],
            "stage": ask["stage"],
            "look": None,
            "digest": None,
        }
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001 - see the docstring
        log.warning("scene_frame_look_failed", operation_id=str(claim.operation_id), exc_info=True)
        return {
            "status": "unchecked",
            "codes": [],
            "findings": [],
            "reason": "look_error",
            "stage": ask.get("stage"),
            "look": None,
            "digest": None,
        }


def _trace_look(claim: scenes.Claim, record: dict) -> None:
    """Codes only into the job's admin debug trace; her words never enter it. A scene made before
    the thread's first video has no job, so the look is also logged: codes and node ids, never
    the text the scene draws."""
    from app.services.pipeline_trace import (  # noqa: PLC0415
        pipeline_trace_for,
        record_pipeline_event,
    )

    log.info(
        "scene_frame_look",
        operation_id=str(claim.operation_id),
        **{
            k: record.get(k)
            for k in ("stage", "look", "status", "codes", "findings", "ignored", "reason", "frames")
        },
    )
    with pipeline_trace_for((claim.frame_check or {}).get("job_id")):
        record_pipeline_event(
            "scene_frame_check",
            record["status"],
            {
                "operation_id": str(claim.operation_id),
                **{k: record.get(k) for k in ("stage", "look", "codes", "reason", "digest")},
            },
        )
