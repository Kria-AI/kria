"""Open a scene set from the server after a video is made, only in a quiet thread (KRI-1709),
and before the thread's first video, beside its render approval (KRI-1716).

The same quiet rules as a posted intent review (``intent_review_post``): the video being offered
scenes is still the creator's newest, the creator has not spoken since it, and no turn or approval
is in flight (an event written under a planning turn moves the thread revision and throws the turn
back to plan again). One set per rendered video: the set id is derived from the thread and the
video's generation, so a second trigger finds the first set. The model call runs with no lock held;
the checks run again under the thread lock before anything is written.

Nothing is rendered or spent here: the ideas are text.

**Before the first video** (``open_planned_set``): once a draft turn leaves a Talking render
approval waiting and the take's own understanding holds its words, Kria proposes once and writes
up to two sets (`scene_set.planned_records`): the scenes her request asked for, picked already
and made without asking, and the rest as the one ask. Only for a build that shows scene sets,
named on the message that asked for the video. The approval is never held: she may approve
first, and the first render takes only the scenes that are ready by then
(`planned_scenes.ready_for_job`). When that video is made, ``settle_planned`` binds both sets to
it, so the render-ready open asks nothing more for it, and places or confirms every scene whose
operation exists: a scene the render took is found in the video, one it missed goes into the
draft.
"""

from __future__ import annotations

import copy
import uuid
from typing import Any

import structlog
from sqlalchemy import func, select

from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentApproval,
    CreatorAgentTurn,
    CreatorEditDraft,
    GeneratedMediaOperation,
    PlanItem,
)
from app.services import scene_pictures
from app.services.generated_scenes import generated_scenes_available
from app.services.intent_review_fence import thread_busy

log = structlog.get_logger()


def newest_video(db, thread_id: uuid.UUID) -> tuple[str, int] | None:  # noqa: ANN001
    """``(generation id, event sequence)`` of the newest finished video the creator was shown.

    A review that names no rendered video (a reply after it) does not hide the video before it."""
    generation = CreationThreadEvent.payload["render_generation_id"].astext
    event = db.execute(
        select(generation, CreationThreadEvent.sequence)
        .where(
            CreationThreadEvent.thread_id == thread_id,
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
    if not generated_scenes_available(thread.creator_id) or scene_backend.backend() is None:
        return "off"
    video = newest_video(db, thread.id)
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
    if settle_planned(thread_id):
        return "planned"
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


# -- before the first video (KRI-1716) -----------------------------------------------------------


def _locked_thread(db, thread_id: uuid.UUID) -> CreationThread | None:  # noqa: ANN001
    return db.scalar(
        select(CreationThread)
        .where(CreationThread.id == thread_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _planned(thread: CreationThread) -> dict[str, dict[str, Any]]:
    sets = (thread.state or {}).get(scene_set.STATE_KEY) or {}
    return {key: rec for key, rec in sets.items() if rec.get("planned")}


def _write(db, thread: CreationThread, sets: dict[str, Any], keys: list[str]) -> None:  # noqa: ANN001
    """One ``scene_set`` event per changed set, then the bookkeeping, under the caller's lock."""
    from app.tasks.kria_runtime import _append_sync_event  # noqa: PLC0415

    for key in keys:
        sets[key]["n"] += 1
        _append_sync_event(
            db,
            thread,
            role="assistant",
            event_type=scene_set.EVENT_TYPE,
            content=None,
            payload=scene_set.event_payload(key, sets[key]),
            client_event_id=f"{scene_set.EVENT_TYPE}:{key}:{sets[key]['n']}",
        )
    scene_set.trim(sets)
    thread.state = {**(thread.state or {}), scene_set.STATE_KEY: sets}
    db.commit()


def _creator_request(db, thread_id: uuid.UUID) -> str:  # noqa: ANN001
    """Everything she typed before the first video: the message that asked for the video may be
    older than the one the draft answered (an answer tap to an intro-look question)."""
    rows = db.scalars(
        select(CreationThreadEvent.content)
        .where(
            CreationThreadEvent.thread_id == thread_id,
            CreationThreadEvent.role == "user",
            CreationThreadEvent.event_type == "user_message",
        )
        .order_by(CreationThreadEvent.sequence)
    ).all()
    return "\n".join(text.strip() for text in rows if text and text.strip())


def _before_first_video(
    db,  # noqa: ANN001
    thread: CreationThread | None,
) -> tuple[uuid.UUID, uuid.UUID, str] | str:
    """``(owner id, item id, her request)`` when the planned sets may open now, else why not."""
    from app.kria.brief_checks import defers_caption_words_to_phone_render  # noqa: PLC0415
    from app.kria.opening_cut_ask import single_take_speech  # noqa: PLC0415
    from app.services.client_protocol import parse_client_features  # noqa: PLC0415
    from app.services.phone_rollout import stamped_client_protocol  # noqa: PLC0415

    if thread is None or thread.runtime_version != 2 or thread.status != "active":
        return "thread_changed"
    if thread.active_plan_item_id is None:
        return "no_item"
    if not generated_scenes_available(thread.creator_id) or scene_backend.backend() is None:
        return "off"
    if newest_video(db, thread.id) is not None:
        return "video_made"
    if _planned(thread):
        return "exists"
    if thread_busy(db, thread.id, own_approval_is_pending=True):
        return "busy"
    approval = db.scalar(
        select(CreatorAgentApproval)
        .where(
            CreatorAgentApproval.thread_id == thread.id,
            CreatorAgentApproval.status == "pending",
        )
        .order_by(CreatorAgentApproval.created_at.desc())
        .limit(1)
    )
    if approval is None:
        return "no_approval"
    turn = db.get(CreatorAgentTurn, approval.turn_id)
    source = (
        db.get(CreationThreadEvent, turn.source_event_id)
        if turn is not None and turn.source_event_id is not None
        else None
    )
    stamp = source.payload if source is not None and isinstance(source.payload, dict) else {}
    if not scene_set.build_ok(
        stamped_client_protocol(stamp.get("client_protocol")),
        parse_client_features(stamp.get("client_features")),
    ):
        return "old_build"
    draft = db.get(CreatorEditDraft, approval.draft_id) if approval.draft_id else None
    document = (draft.snapshot_json or {}) if draft is not None else {}
    strategy = document.get("strategy") if isinstance(document.get("strategy"), dict) else {}
    item = db.get(PlanItem, thread.active_plan_item_id)
    if item is None or not (
        document.get("kind") == "strategy"
        and defers_caption_words_to_phone_render(
            creator_id=thread.creator_id,
            edit_format=document.get("edit_format"),
            audio_strategy=strategy.get("audio_strategy"),
            clip_paths=item.clip_gcs_paths or (),
        )
    ):
        return "not_talking"
    if single_take_speech({"clip_assignments": list(item.clip_assignments or [])}) is None:
        return "no_transcript"
    return thread.creator_id, thread.active_plan_item_id, _creator_request(db, thread.id)


def open_planned_set(thread_id: uuid.UUID | str) -> str:
    """``opened`` or why not: ``off``, ``old_build``, ``video_made``, ``exists``, ``busy``,
    ``no_approval``, ``not_talking``, ``no_transcript``, ``not_offered``, ``no_ideas``,
    ``propose_failed``, ``thread_changed``. Every refusal writes nothing and never holds the
    video."""
    thread_id = uuid.UUID(str(thread_id))
    with sync_session() as db:
        first = _before_first_video(db, db.get(CreationThread, thread_id))
        if isinstance(first, str):
            return first
        owner_id, item_id, request = first
        db.rollback()
    backend = scene_backend.backend()
    try:
        ideas = backend.propose_ideas(owner_id=owner_id, item_id=item_id, request=request)
    except scene_backend.ScenesNotOffered:
        return "not_offered"
    except Exception:
        log.warning("scene_set_planned_propose_failed", thread_id=str(thread_id), exc_info=True)
        return "propose_failed"
    asked_dropped = [d.reason for d in ideas.dropped if d.asked]
    if asked_dropped:
        # A scene her request asked for that cannot be placed by the timing rules; the chat's own
        # "add a scene" path is KRI-1730.
        log.info("scene_set_planned_asked_dropped", thread_id=str(thread_id), reasons=asked_dropped)
    if not ideas.ideas:
        return "no_ideas"
    with sync_session() as db:
        thread = _locked_thread(db, thread_id)
        again = _before_first_video(db, thread)
        if isinstance(again, str):
            return again
        sets: dict[str, Any] = copy.deepcopy((thread.state or {}).get(scene_set.STATE_KEY) or {})
        keys = []
        for planned, rec in scene_set.planned_records(
            ideas, max_pictures=scene_pictures.offer(owner_id)
        ).items():
            key = str(scene_set.planned_set_id(thread.id, planned))
            sets[key] = rec
            keys.append(key)
        _write(db, thread, sets, keys)
    return "opened"


def _walked_away(db, thread_id: uuid.UUID, key: str, rec: dict[str, Any]) -> bool:  # noqa: ANN001
    """An unanswered ask she typed past: a typed reply closes it on the phone, so it can no
    longer be answered there."""
    if rec["answer"] is not None:
        return False
    offered = db.scalar(
        select(CreationThreadEvent.sequence).where(
            CreationThreadEvent.thread_id == thread_id,
            CreationThreadEvent.client_event_id == f"{scene_set.EVENT_TYPE}:{key}:1",
        )
    )
    return offered is not None and bool(
        db.scalar(
            select(func.count())
            .select_from(CreationThreadEvent)
            .where(
                CreationThreadEvent.thread_id == thread_id,
                CreationThreadEvent.role == "user",
                CreationThreadEvent.event_type == "user_message",
                CreationThreadEvent.sequence > offered,
            )
        )
    )


def settle_planned(thread_id: uuid.UUID) -> bool:
    """When the thread's first video is made: bind its planned sets to it and settle every picked
    scene whose render is ready (never one that would need a design: the phone's make owns
    that). True when the newest video is the one the planned sets were for and their ask is still
    hers to answer, so the render-ready open offers it nothing more; an ask she typed past is
    offered again for the video."""
    with sync_session() as db:
        thread = _locked_thread(db, thread_id)
        video = newest_video(db, thread_id) if thread is not None else None
        planned = _planned(thread) if thread is not None else {}
        if video is None or not planned or thread.active_plan_item_id is None:
            return False
        generation = video[0]
        if any(rec.get("video") not in (None, generation) for rec in planned.values()):
            return False
        sets = copy.deepcopy((thread.state or {}).get(scene_set.STATE_KEY) or {})
        # Only a scene whose render is ready: following any other could pay for a remake here
        # (a failed frame look), which the phone's make owns.
        ready = {
            str(op_id)
            for op_id in db.scalars(
                select(GeneratedMediaOperation.id).where(
                    GeneratedMediaOperation.plan_item_id == thread.active_plan_item_id,
                    GeneratedMediaOperation.state == "ready",
                )
            )
        }
        work = []
        for key in planned:
            sets[key]["video"] = generation
            work += [
                (key, row["id"], row["attempt"], scene_set.row_spec(row, sets[key]))
                for row in sets[key]["scenes"]
                if row["state"] == "making" and row["operation_id"] in ready
            ]
        thread.state = {**(thread.state or {}), scene_set.STATE_KEY: sets}
        owner_id, item_id = thread.creator_id, thread.active_plan_item_id
        open_ask = not any(
            _walked_away(db, thread_id, key, rec)
            for key, rec in planned.items()
            if rec["planned"] == "ideas"
        )
        db.commit()
    backend = scene_backend.backend()
    for key, scene_id, attempt, spec in work if backend is not None else ():
        made = backend.make_scene(
            owner_id=owner_id,
            item_id=item_id,
            spec=spec,
            event_id=scene_set.attempt_event_id(key, scene_id, attempt),
        )
        with sync_session() as db:
            thread = _locked_thread(db, thread_id)
            sets = copy.deepcopy((thread.state or {}).get(scene_set.STATE_KEY) or {})
            row = next(
                (r for r in (sets.get(key) or {}).get("scenes", ()) if r["id"] == scene_id), None
            )
            if row is None or row["attempt"] != attempt or not scene_set.settle_row(row, made):
                db.rollback()
                continue
            _write(db, thread, sets, [key])
    return open_ask
