"""Finish a phone export whose bytes reached storage but whose phone never said so (KRI-1693).

A phone renders, reserves an upload, PUTs the MP4 and then calls
`POST /device-render/complete`. If Kria leaves the screen in between (lock, app
switch, auto-lock), iOS suspends it after ~30 s: the upload may still finish (the
export PUT runs in a background URLSession) but `complete` never comes, and the
record sits `syncing` until the creator reopens the project or the 24 h reaper
gives up. Prod incident 081bdb9d (Nov 28) was exactly this.

This sweep closes that gap without the phone. It is two tasks, like export
verification:

- `tasks.finalize_uploaded_device_exports` (Beat, `maintenance` queue on the 1 GB
  `light` machine): pages through every `awaiting_device` job that has a `syncing`
  record with an open reserved attempt, newest first, finds attempts whose reserved
  object exists in storage, settled for `UPLOAD_SETTLE_S` (the phone normally
  completes within a second of its PUT), and stamps a bounded claim under the job
  lock. One storage HEAD per candidate; it never downloads media.
- `tasks.finalize_device_export` (`celery` queue, the render worker): runs the
  phone's own `_complete_device_export` for that attempt: identity fence, byte
  checks, verification policy, "video ready" activity. A second completion of the
  same attempt (the phone came back) returns the published record unchanged.

Paused (creator Stop) and superseded records are never finished here, and nothing
here marks anything failed: abandonment stays the reaper's call.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from fastapi import HTTPException
from sqlalchemy import bindparam, func, select, tuple_
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import storage
from app.config import settings
from app.database import sync_session
from app.kria.device_render import DeviceExportCompleteBody
from app.models import Job
from app.services.device_render import (
    DEVICE_RENDER_FIELD,
    device_paused,
    device_record,
    save_device_record,
)
from app.services.pipeline_trace import pipeline_trace_for
from app.tasks.device_render_reaper import _superseded
from app.worker import celery_app

log = structlog.get_logger()

FINALIZE_FIELD = "server_finalize"
# The phone sends `complete` right after its PUT returns; only an object that has
# sat this long without one is the phone's abandoned upload.
UPLOAD_SETTLE_S = 60
# A refused or failed completion is retried a bounded number of times, spaced so a
# broken upload is not downloaded every tick.
RETRY_SPACING_S = 600
MAX_RUNS = 3
_BATCH_LIMIT = 200
_HEAD_TIMEOUT_S = 5.0
# Stop HEADing well inside the 90 s soft limit; the next tick starts from the newest again.
_SCAN_BUDGET_S = 60.0
# A prefilter only (`_due_attempts` stays the authority): a job with a `syncing`
# record holding a reserved attempt that is not yet published or being checked.
# Long-idle and still-rendering projects never match, so they cannot fill a page.
OPEN_UPLOAD_PATH = (
    '$._device_render_v1.* ? (@.status.phase == "syncing" && !exists(@.reaped_at))'
    ".attempts.* ? (exists(@.path) && !exists(@.verification_task)"
    " && !exists(@.publication_proof))"
)


def _attempt_due(attempt: dict, now: datetime) -> bool:
    if "verification_task" in attempt or "publication_proof" in attempt:
        return False
    claim = attempt.get(FINALIZE_FIELD)
    if not isinstance(claim, dict):
        return True
    if int(claim.get("runs") or 0) >= MAX_RUNS:
        return False
    try:
        last = datetime.fromisoformat(str(claim.get("last_at")))
    except ValueError:
        return True
    return now - last >= timedelta(seconds=RETRY_SPACING_S)


def _due_attempts(job: Any, variant_id: str, record: Any, now: datetime) -> list[tuple[str, dict]]:
    if not isinstance(record, dict) or record.get("reaped_at"):
        return []
    status = record.get("status") or {}
    if not isinstance(status, dict) or status.get("phase") != "syncing":
        return []
    if device_paused(record) or _superseded(job, variant_id, record):
        return []
    attempts = record.get("attempts") or {}
    if not isinstance(attempts, dict):
        return []
    return [
        (attempt_id, attempt)
        for attempt_id, attempt in attempts.items()
        if isinstance(attempt, dict) and attempt.get("path") and _attempt_due(attempt, now)
    ]


def _landed(attempt: dict, now: datetime) -> bool:
    """The reserved object is in storage with the reserved size and has settled."""
    try:
        metadata = storage.object_metadata_once(attempt["path"], timeout_s=_HEAD_TIMEOUT_S)
    except Exception:  # noqa: BLE001 — missing object or storage trouble: look again next tick
        return False
    if metadata.size != attempt.get("size") or not metadata.generation:
        return False
    created = metadata.created_at
    return created is None or now - created >= timedelta(seconds=UPLOAD_SETTLE_S)


def _claim(job_id: Any, variant_id: str, attempt_id: str, now: datetime) -> tuple[str, dict] | None:
    """Lock, revalidate and stamp one attempt. Returns (user_id, completion body)."""
    with sync_session() as db:
        job = (
            db.execute(
                select(Job)
                .where(Job.id == job_id, Job.status == "awaiting_device")
                .with_for_update()
            )
        ).scalar_one_or_none()
        if job is None:
            return None
        try:
            record = device_record(job, variant_id)
        except KeyError:
            return None
        if attempt_id not in dict(_due_attempts(job, variant_id, record, now)):
            return None
        attempt = record["attempts"][attempt_id]
        runs = int((attempt.get(FINALIZE_FIELD) or {}).get("runs") or 0)
        attempt[FINALIZE_FIELD] = {"runs": runs + 1, "last_at": now.isoformat()}
        save_device_record(job, variant_id, record)
        identity = record["status"]["request"]["identity"]
        user_id = str(job.user_id)
        db.commit()
    return user_id, {"identity": identity, "attempt_id": attempt_id}


def enqueue(job_id: str, user_id: str, body: dict) -> None:
    try:
        with celery_app.connection_for_write(connect_timeout=2) as connection:
            finalize_device_export.apply_async(
                args=[job_id, user_id, body],
                queue="celery",
                connection=connection,
                retry=False,
            )
    except Exception:  # noqa: BLE001 — the stamped claim is retried after RETRY_SPACING_S
        log.warning("device_export_finalize_publish_deferred", job_id=job_id)


@celery_app.task(
    name="tasks.finalize_uploaded_device_exports",
    soft_time_limit=90,
    time_limit=120,
    max_retries=0,
)
def finalize_uploaded_device_exports() -> dict[str, int]:
    now = datetime.now(UTC)
    started = time.monotonic()
    candidates: list[tuple[Any, str, str, dict]] = []
    scanned = 0
    cursor: tuple[datetime, Any] | None = None
    # Every matching job, a page at a time. Newest first: a phone suspended right after
    # its upload touched its job moments ago, so the freshest are HEADed first if the
    # budget runs out. One page in either order can fill with projects that never
    # upload (review of #2704), so no single page is the whole scan.
    while True:
        query = (
            select(Job.id, Job.updated_at, Job.assembly_plan)
            .where(
                Job.status == "awaiting_device",
                func.jsonb_path_exists(
                    Job.assembly_plan,
                    bindparam("open_upload_path", OPEN_UPLOAD_PATH, type_=JSONPATH),
                ),
            )
            .order_by(Job.updated_at.desc(), Job.id.desc())
            .limit(_BATCH_LIMIT)
        )
        if cursor is not None:
            query = query.where(tuple_(Job.updated_at, Job.id) < cursor)
        with sync_session() as db:
            page = db.execute(query).all()
        scanned += len(page)
        for row in page:
            records = (row.assembly_plan or {}).get(DEVICE_RENDER_FIELD) or {}
            if not isinstance(records, dict):
                continue
            for variant_id, record in records.items():
                for attempt_id, attempt in _due_attempts(row, variant_id, record, now):
                    candidates.append((row.id, variant_id, attempt_id, attempt))
        if len(page) < _BATCH_LIMIT:
            break
        cursor = (page[-1].updated_at, page[-1].id)
    dispatched = 0
    for index, (job_id, variant_id, attempt_id, attempt) in enumerate(candidates):
        if time.monotonic() - started >= _SCAN_BUDGET_S:
            log.warning(
                "device_export_finalize_budget_exhausted",
                checked=index,
                remaining=len(candidates) - index,
            )
            break
        if not _landed(attempt, now):
            continue
        claimed = _claim(job_id, variant_id, attempt_id, now)
        if claimed is None:
            continue
        user_id, body = claimed
        enqueue(str(job_id), user_id, body)
        dispatched += 1
        log.info(
            "device_export_finalize_dispatched",
            job_id=str(job_id),
            variant_id=variant_id,
            attempt_id=attempt_id,
        )
    return {"scanned_jobs": scanned, "candidates": len(candidates), "dispatched": dispatched}


async def _finalize(job_id: str, user_id: str, payload: dict) -> str:
    from app.routes.device_render import _complete_device_export  # noqa: PLC0415

    # Celery deliveries have distinct event loops; never share asyncpg pools.
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    body = DeviceExportCompleteBody.model_validate(payload)
    try:
        async with sessions() as db:
            try:
                result = await _complete_device_export(
                    uuid.UUID(job_id), body, uuid.UUID(user_id), db, server_initiated=True
                )
            except HTTPException as exc:
                log.info(
                    "device_export_finalize_refused",
                    job_id=job_id,
                    attempt_id=str(body.attempt_id),
                    status_code=exc.status_code,
                    detail=str(exc.detail)[:200],
                )
                return f"refused:{exc.status_code}"
    finally:
        await engine.dispose()
    if result.status == "checking":
        from app.tasks.export_verification import enqueue as enqueue_check  # noqa: PLC0415

        enqueue_check(job_id, user_id, body.model_dump(mode="json"))
    log.info(
        "device_export_server_finalized",
        job_id=job_id,
        attempt_id=str(body.attempt_id),
        status=result.status,
    )
    return result.status


@celery_app.task(
    name="tasks.finalize_device_export",
    soft_time_limit=240,
    time_limit=300,
    max_retries=0,
    acks_late=True,
    reject_on_worker_lost=True,
)
def finalize_device_export(job_id: str, user_id: str, payload: dict) -> str:
    with pipeline_trace_for(uuid.UUID(job_id)):
        return asyncio.run(_finalize(job_id, user_id, payload))
