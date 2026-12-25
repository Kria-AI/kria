"""POST /me/client-stage-events: what the iPhone saw when a send or a save failed (KRI-1810).

A tapped Send that never left the phone, a reply the chat could not show, a Retry, a failed
save to Photos: the server sees none of these. The phone keeps a small queue of codes for
them and flushes it here. Codes only (`app.schemas.client_stage_events`); the vocabulary and
the four cases it separates are in `docs/runbooks/client-stage-events.md`.

Only the iPhone app writes, only while `CLIENT_STAGE_EVENTS_ENABLED` is on, at most
`RATE_LIMIT` per account. A retried batch never doubles a row (unique owner + event id), and
an event naming a chat or video the caller does not own, or one deleted meanwhile, is
dropped: the answer is 204 either way, so ids stay unguessable and the phone never retries.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, NativeClient
from app.config import settings
from app.database import get_db
from app.db_locks import transient_sqlstate
from app.limiter import get_real_ip, limiter
from app.models import ClientStageEvent, CreationThread, Job, User
from app.schemas.client_stage_events import (
    MAX_BATCH_BODY_BYTES,
    ClientStageEventBatch,
    ClientStageEventIn,
)

router = APIRouter()

# The phone flushes on foreground, after a successful request and on Reconnect, 20 events at
# most each time; a minute of that is a handful of requests.
RATE_LIMIT = "60/minute"
_OWNER_STATE = "client_stage_events_owner"
_ATTEMPTS = 3


def client_stage_events_capabilities(native_client: bool) -> dict[str, bool]:
    """The capability the phone reads before it sends anything (kill switch, plan D9)."""

    return {"client_stage_events": bool(native_client and settings.client_stage_events_enabled)}


def _owner_rate_key(request: Request) -> str:
    """Key the limit by account: creators behind one carrier address share an IP."""

    owner = getattr(request.state, _OWNER_STATE, None)
    return f"user:{owner}" if owner else f"ip:{get_real_ip(request)}"


async def _admit(request: Request, user: CurrentUser, native_client: NativeClient) -> uuid.UUID:
    if not settings.client_stage_events_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if not native_client:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Stage events come from the iPhone app"
        )
    if len(await request.body()) > MAX_BATCH_BODY_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Batch too large"
        )
    setattr(request.state, _OWNER_STATE, str(user.id))
    return user.id


@router.post("/client-stage-events", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(RATE_LIMIT, key_func=_owner_rate_key)
async def record_client_stage_events(
    request: Request,
    body: ClientStageEventBatch,
    owner_id: Annotated[uuid.UUID, Depends(_admit)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            await _store(db, owner_id, body.events)
            await db.commit()
            break
        except DBAPIError as exc:
            await db.rollback()
            if attempt == _ATTEMPTS or not transient_sqlstate(exc):
                raise
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _store(db: AsyncSession, owner_id: uuid.UUID, events: list[ClientStageEventIn]) -> None:
    # FOR KEY SHARE on every referenced row, in the canonical order (User -> Job ->
    # CreationThread, app/db_locks.py): a deletion that committed first is not returned, and
    # one that comes later waits for this commit, so the insert's foreign keys always hold and
    # a deleted chat can never get a row back.
    if not await _locked_ids(db, User.id, User.id == owner_id):
        return
    job_ids = {event.job_id for event in events if event.job_id}
    thread_ids = {event.thread_id for event in events if event.thread_id}
    owned_jobs = (
        await _locked_ids(db, Job.id, Job.id.in_(job_ids), Job.user_id == owner_id)
        if job_ids
        else set()
    )
    owned_threads = (
        await _locked_ids(
            db,
            CreationThread.id,
            CreationThread.id.in_(thread_ids),
            CreationThread.creator_id == owner_id,
        )
        if thread_ids
        else set()
    )

    rows: dict[uuid.UUID, dict[str, Any]] = {}
    for event in events:
        if event.event_id in rows:
            continue
        if (event.job_id and event.job_id not in owned_jobs) or (
            event.thread_id and event.thread_id not in owned_threads
        ):
            continue
        rows[event.event_id] = {"id": uuid.uuid4(), "owner_id": owner_id, **event.model_dump()}
    if rows:
        await db.execute(
            insert(ClientStageEvent)
            .values(list(rows.values()))
            .on_conflict_do_nothing(constraint="uq_client_stage_events_owner_event")
        )


async def _locked_ids(db: AsyncSession, column: Any, *criteria: Any) -> set[uuid.UUID]:
    query = (
        select(column).where(*criteria).order_by(column).with_for_update(read=True, key_share=True)
    )
    return set((await db.scalars(query)).all())
