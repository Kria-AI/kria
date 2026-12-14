"""One retained library output for an authenticated support request."""

import hashlib
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app import storage
from app.auth import SYNTHETIC_USER_ID
from app.database import get_db
from app.models import CreationThread, InternalAccountGrant, Job, JobClip, RequestFollowingCase
from app.routes.admin import _require_admin
from app.routes.me import _MAX_PREVIEW_CLIPS, _preview, _preview_media_suppressed
from app.services.job_status import PLAN_ITEM_JOB_READY
from app.services.library_variant_selection import selected_variant_id
from app.services.request_following_collection import scope

router = APIRouter(dependencies=[Depends(_require_admin)])
log = structlog.get_logger(__name__)


@router.post("/{job_id}/support-output/{code}")
async def support_output(
    job_id: UUID,
    code: str,
    response: Response,
    x_support_reviewer: str = Header(pattern="^[a-f0-9]{64}$"),
    db: AsyncSession = Depends(get_db),
):
    # The web server verifies the Google session and supplies the reviewer digest.
    # This is a customer-support read, never a training or feedback export.
    log.info("support.output_requested", reviewer=x_support_reviewer, job=str(job_id))
    unavailable = HTTPException(404, "Output unavailable")
    job = await db.get(Job, job_id)
    if not job or job.status not in PLAN_ITEM_JOB_READY or job.user_id == SYNTHETIC_USER_ID:
        raise unavailable
    if hashlib.sha256(f"Kria support {job.user_id}".encode()).hexdigest()[:6].upper() != code:
        raise unavailable
    if await db.scalar(
        select(InternalAccountGrant.id)
        .where(
            InternalAccountGrant.creator_id == job.user_id,
            InternalAccountGrant.status == "active",
            InternalAccountGrant.revoked_at.is_(None),
            InternalAccountGrant.effective_at <= func.now(),
        )
        .limit(1)
    ):
        raise unavailable
    targets = [CreationThread.active_job_id == job.id]
    if job.content_plan_item_id:
        targets.append(CreationThread.active_plan_item_id == job.content_plan_item_id)
    threads = (
        await db.execute(
            select(CreationThread.id, CreationThread.state)
            .where(CreationThread.creator_id == job.user_id, or_(*targets))
            .order_by(CreationThread.updated_at.desc(), CreationThread.id.desc())
        )
    ).all()
    ids = {row.id for row in threads}
    if ids.intersection(scope()[2]) or await db.scalar(
        select(RequestFollowingCase.id)
        .where(
            RequestFollowingCase.creator_id == job.user_id,
            RequestFollowingCase.split == "holdout",
            or_(
                RequestFollowingCase.thread_id.in_(ids),
                RequestFollowingCase.capture["sections"]["integrity"]["video"]["job_id"].astext
                == str(job.id),
            ),
        )
        .limit(1)
    ):
        raise unavailable
    preferred = selected_variant_id(threads[0].state) if threads else None
    preview = _preview(job, preferred_variant_id=preferred)
    if preview is None and not _preview_media_suppressed(job):
        clips = (
            await db.scalars(
                select(JobClip)
                .where(JobClip.job_id == job_id, JobClip.render_status == "ready")
                .order_by(JobClip.rank, JobClip.created_at, JobClip.id)
                .limit(_MAX_PREVIEW_CLIPS)
            )
        ).all()
        preview = _preview(job, list(clips), preferred_variant_id=preferred)
    if not preview or not preview.video_path or preview.video_path == job.raw_storage_path:
        raise unavailable
    try:
        meta = await run_in_threadpool(
            storage.object_metadata_once, preview.video_path, timeout_s=5
        )
        if (
            not meta.generation
            or meta.size <= 0
            or not (meta.content_type or "").startswith("video/")
        ):
            raise unavailable
        url = await run_in_threadpool(
            storage.signed_get_url_for_generation,
            preview.video_path,
            generation=str(meta.generation),
            expiration_minutes=2,
        )
    except (FileNotFoundError, storage.NotFound):
        raise unavailable from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Playback temporarily unavailable") from None
    log.info(
        "support.output_opened",
        reviewer=x_support_reviewer,
        job=str(job.id),
        generation=str(meta.generation),
    )
    response.headers["Cache-Control"] = "private, no-store"
    return {"url": url}
