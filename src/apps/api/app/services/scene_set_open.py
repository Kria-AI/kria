"""Open a scene set from the server after a video is made, only in a quiet thread (KRI-1709).

The same quiet rules as a posted intent review (``intent_review_post``): the video being offered
scenes is still the creator's newest, the creator has not spoken since it, and no turn or approval
is in flight (an event written under a planning turn moves the thread revision and throws the turn
back to plan again). One set per rendered video: the set id is derived from the thread and the
video's generation, so a second trigger finds the first set. The model call runs with no lock held;
the checks run again under the thread lock before anything is written.

Nothing is rendered or spent here: the ideas are text.
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog
from sqlalchemy import func, select

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import CreationThread, CreationThreadEvent
from app.services import scene_pictures
from app.services.intent_review_fence import thread_busy

log = structlog.get_logger()


def _newest_video(db, thread: CreationThread) -> tuple[str, int] | None:
    """``(generation id, event sequence)`` of the newest finished video the creator was shown.

    A review that names no rendered video (a reply after it) does not hide the video before it."""
    generation = CreationThreadEvent.payload["render_generation_id"].astext
    event = db.execute(
        select(generation, CreationThreadEvent.sequence)
        .where(
            CreationThreadEvent.thread_id == thread.id,
            CreationThreadEvent.event_type == "assistant_review",
            func.coalesce(generation, "") != "",
        )
        .order_by(CreationThreadEvent.sequence.desc())
        .limit(1)
    ).first()
    return (str(event[0]), int(event[1])) if event else None


def _quiet(db, thread: CreationThread | None) -> tuple[str, uuid.UUID, uuid.UUID] | str:
    """``(generation id, set id, item id)`` when a set may be opened now, else the reason not."""
    if thread is None or thread.runtime_version != 2 or thread.status != "active":
        return "thread_changed"
    if thread.active_plan_item_id is None:
        return "no_item"
    if not settings.generated_scenes_for(thread.creator_id) or scene_backend.backend() is None:
        return "off"
    video = _newest_video(db, thread)
    if video is None:
        return "no_video"
    generation, sequence = video
    set_id = scene_set.server_set_id(thread.id, generation)
    if str(set_id) in ((thread.state or {}).get(scene_set.STATE_KEY) or {}):
        return "exists"
    spoke = db.scalar(
        select(func.count())
        .select_from(CreationThreadEvent)
        .where(
            CreationThreadEvent.thread_id == thread.id,
            CreationThreadEvent.role == "user",
            CreationThreadEvent.event_type == "user_message",
            CreationThreadEvent.sequence > sequence,
        )
    )
    if spoke:
        return "creator_moved_on"
    if thread_busy(db, thread.id):
        return "busy"
    return generation, set_id, thread.active_plan_item_id


def open_server_set(thread_id: uuid.UUID | str) -> str:
    """``opened`` or the reason it was not: ``off``, ``exists``, ``creator_moved_on``, ``busy``,
    ``not_offered`` (not a phone Talking edit), ``no_ideas``, ``propose_failed``,
    ``thread_changed``. A ``busy`` thread is retried by the
    trigger (the next settled video, or the caller's own retry); nothing is queued here."""
    from app.tasks.kria_runtime import _append_sync_event  # noqa: PLC0415

    thread_id = uuid.UUID(str(thread_id))
    with sync_session() as db:
        first = _quiet(db, db.get(CreationThread, thread_id))
        if isinstance(first, str):
            return first
        generation, set_id, item_id = first
        owner_id = db.get(CreationThread, thread_id).creator_id
        db.rollback()
    backend = scene_backend.backend()
    try:
        ideas = backend.propose_ideas(owner_id=owner_id, item_id=item_id, request="")
    except scene_backend.ScenesNotOffered:
        return "not_offered"
    except Exception:
        log.warning("scene_set_server_propose_failed", thread_id=str(thread_id), exc_info=True)
        return "propose_failed"
    if not ideas.ideas:
        return "no_ideas"
    with sync_session() as db:
        thread = db.scalar(
            select(CreationThread)
            .where(CreationThread.id == thread_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        again = _quiet(db, thread)
        if isinstance(again, str) or again[0] != generation:
            return again if isinstance(again, str) else "thread_changed"
        sets: dict[str, Any] = dict((thread.state or {}).get(scene_set.STATE_KEY) or {})
        key = str(set_id)
        sets[key] = scene_set.new_record(
            ideas, origin="server", request="", max_pictures=scene_pictures.offer(owner_id)
        )
        sets[key]["n"] = 1
        _append_sync_event(
            db,
            thread,
            role="assistant",
            event_type=scene_set.EVENT_TYPE,
            content=None,
            payload=scene_set.event_payload(key, sets[key]),
            client_event_id=f"{scene_set.EVENT_TYPE}:{key}:1",
        )
        scene_set.trim(sets)
        thread.state = {**(thread.state or {}), scene_set.STATE_KEY: sets}
        db.commit()
    return "opened"
