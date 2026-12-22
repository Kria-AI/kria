"""Generated scenes in the chat thread: ideas, the creator's pick, making, undo (KRI-1709), and
changing a made scene (KRI-1713).

The paid steps (making a scene) run in the phone's repeated request, exactly like
``overlay_generation``; the proposer and the maker are the registered scene backend.
"""

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.database import get_db
from app.kria import scene_backend, scene_change, scene_set
from app.kria.scene_backend import ChangeRefused
from app.kria.scene_change import SceneChangeBody, SceneWordsView, SceneWordView
from app.kria.scene_set import ScenePickBody, SceneSetEvent, SceneSetOpen
from app.models import GeneratedMediaOperation
from app.pipeline.scene_doc import SceneIssue
from app.pipeline.scene_words import parse_stored, reword
from app.pipeline.scene_words import scene_words as words_of
from app.services.generated_scenes import scene_alpha_client_supported
from app.services.scene_ideas import SceneIdeas

log = structlog.get_logger()

thread_router = APIRouter()


class ScenePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    client_event_id: uuid.UUID
    prompt: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=scene_set.MAX_PROMPT_CHARS
        ),
    ]


class ScenePreviewResult(BaseModel):
    state: Literal["making", "ready", "failed", "unknown"]
    asset_id: uuid.UUID | None = None
    error_code: str | None = None


@thread_router.post("/{thread_id}/scene-previews")
async def preview_scene(
    thread_id: str,
    body: ScenePreviewRequest,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> ScenePreviewResult:
    """Repeat the same request to recover a render without asking chat to place it."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    if not scene_alpha_client_supported():
        raise HTTPException(426, "Update Kria to continue")
    owner_id = user.id
    thread, _ = await scene_set._locked(db, thread_id, owner_id)
    if thread.active_plan_item_id != body.item_id:
        raise HTTPException(409, "The active video changed")
    key = str(body.client_event_id)
    event_id = uuid.uuid5(thread.id, f"visuals:{body.item_id}:{key}")
    previews = dict((thread.state or {}).get("scene_previews") or {})
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    previous = previews.get(key)
    now = datetime.now(UTC)
    if previous:
        if previous["digest"] != digest:
            raise HTTPException(409, "This request already belongs to a different scene")
        if previous.get("result"):
            return ScenePreviewResult.model_validate(previous["result"])
        if datetime.fromisoformat(previous["until"]) > now:
            return ScenePreviewResult(state="making")
    # Release the thread before the paid design. A second tap or a lost response polls this lease.
    lease = (now + scene_set.MAKE_LEASE).isoformat()
    # Keep recent answers for replay. An older render can still be recovered by event_id.
    if not previous and len(previews) >= scene_set.MAX_SETS:
        expired = [k for k, v in previews.items() if datetime.fromisoformat(v["until"]) <= now]
        if not expired:
            raise HTTPException(429, "Too many scenes in progress")
        del previews[min(expired, key=lambda k: previews[k]["until"])]
    previews[key] = {"digest": digest, "until": lease}
    thread.state = {**(thread.state or {}), "scene_previews": previews}
    await db.commit()
    made = await run_in_threadpool(
        backend.preview_scene,
        owner_id=owner_id,
        item_id=body.item_id,
        prompt=body.prompt,
        event_id=event_id,
    )
    thread, _ = await scene_set._locked(db, thread_id, owner_id)
    previews = dict((thread.state or {}).get("scene_previews") or {})
    if previews.get(key, {}).get("until") != lease:
        return ScenePreviewResult(state="making")
    if made.failure_code == "idempotency_conflict":
        del previews[key]
        thread.state = {**(thread.state or {}), "scene_previews": previews}
        await db.commit()
        raise HTTPException(409, "This request already belongs to a different scene")
    result = ScenePreviewResult(state=made.state, error_code=made.failure_code)
    if made.state == "ready":
        op = await db.get(GeneratedMediaOperation, made.operation_id)
        if (
            op is None
            or op.user_id != owner_id
            or op.plan_item_id != body.item_id
            or not op.asset_id
        ):
            raise HTTPException(409, "The animation is unavailable")
        result.asset_id = op.asset_id
    previews[key] = {
        **previews[key],
        "until": now.isoformat(),
        "result": result.model_dump(mode="json") if made.state != "making" else None,
    }
    thread.state = {**(thread.state or {}), "scene_previews": previews}
    await db.commit()
    return result


@thread_router.post("/{thread_id}/scene-sets", response_model=SceneSetEvent)
async def open_scene_set(
    thread_id: str,
    body: SceneSetOpen,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """Propose ideas (text only, nothing rendered) and write the set. A repeat of the same
    ``set_id`` returns the set and proposes nothing. A proposer that fails still writes the set,
    with no ideas, so she can describe her own (as a chat ask does); an item that cannot take a
    scene is a 502 and nothing is written."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    existing, item_id = await scene_set.begin_open(db, thread_id, owner_id, body.set_id)
    if existing is not None:
        return existing
    try:
        ideas = await run_in_threadpool(
            lambda: backend.propose_ideas(owner_id=owner_id, item_id=item_id, request=body.request)
        )
    except Exception as exc:
        log.warning("scene_set_propose_failed", thread_id=thread_id, exc_info=True)
        if isinstance(exc, scene_backend.ScenesNotOffered):
            raise HTTPException(502, "Could not find scene ideas right now") from None
        ideas = SceneIdeas()
    return await scene_set.record_ideas(
        db, thread_id, owner_id, body.set_id, ideas, origin="creator", request=body.request
    )


@thread_router.post("/{thread_id}/scene-sets/{set_id}/pick", response_model=SceneSetEvent)
async def pick_scenes(
    thread_id: str,
    set_id: uuid.UUID,
    body: ScenePickBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    scene_set.admit(user.id, native_client, client_protocol)
    return await scene_set.answer_pick(db, thread_id, user.id, set_id, body)


@thread_router.post(
    "/{thread_id}/scene-sets/{set_id}/scenes/{scene_id}/make", response_model=SceneSetEvent
)
async def make_scene(
    thread_id: str,
    set_id: uuid.UUID,
    scene_id: uuid.UUID,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """Make one picked scene, repeat a request that was cut off or poll one still in flight, or
    retry a failed one. A relaunch repeats it for every scene still ``making``.

    A scene made before the thread's first video answers ``waits_for_video``, and that answer
    also takes one step of the next planned row (KRI-1716): a build that makes one scene of a
    set at a time keeps asking about the waiting one, and would never start the next."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    view, made = await _make(db, backend, owner_id, thread_id, set_id, scene_id)
    if made is None or not made.waits_for_video:
        return view
    try:
        following = await scene_set.next_planned(db, thread_id, owner_id)
        if following is None:
            return view
        after, _ = await _make(db, backend, owner_id, thread_id, *following)
    except Exception:
        log.warning("scene_set_next_planned_failed", thread_id=thread_id, exc_info=True)
        return view
    return after if after.set_id == view.set_id else view


async def _make(
    db: AsyncSession,
    backend: scene_backend.SceneBackend,
    owner_id: uuid.UUID,
    thread_id: str,
    set_id: uuid.UUID,
    scene_id: uuid.UUID,
) -> tuple[SceneSetEvent, scene_backend.SceneMade | None]:
    """One step of one row's make; no outcome when the row needs none (or waits on a lease)."""
    done, spec, attempt, item_id = await scene_set.begin_make(
        db,
        thread_id,
        owner_id,
        set_id,
        scene_id,
        choose_window=lambda item, taken, requested_s: backend.choose_window(
            owner_id=owner_id, item_id=item, taken=taken, requested_s=requested_s
        ),
    )
    if done is not None:
        return done, None
    made = await run_in_threadpool(
        lambda: backend.make_scene(
            owner_id=owner_id,
            item_id=item_id,
            spec=spec,
            event_id=scene_set.attempt_event_id(str(set_id), str(scene_id), attempt),
        )
    )
    view = await scene_set.finish_make(
        db, thread_id, owner_id, set_id, scene_id, attempt, made=made
    )
    return view, made


@thread_router.post(
    "/{thread_id}/scene-sets/{set_id}/scenes/{scene_id}/undo", response_model=SceneSetEvent
)
async def undo_scene(
    thread_id: str,
    set_id: uuid.UUID,
    scene_id: uuid.UUID,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    done, placement_id, item_id = await scene_set.begin_undo(
        db, thread_id, owner_id, set_id, scene_id
    )
    if done is not None:
        return done
    try:
        if placement_id is not None:
            await run_in_threadpool(
                lambda: backend.undo_scene(
                    owner_id=owner_id, item_id=item_id, placement_id=placement_id
                )
            )
    except Exception:
        log.warning("scene_set_undo_failed", thread_id=thread_id, exc_info=True)
        raise HTTPException(502, "Could not take the scene out right now") from None
    return await scene_set.finish_undo(db, thread_id, owner_id, set_id, scene_id)


# -- change a made scene (KRI-1713): the card is the handle, from the chat or the editor --------


@thread_router.get("/{thread_id}/scene-cards/{card_id}/source", response_model=SceneSetEvent)
async def scene_card_source(
    thread_id: str,
    card_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    scene_set.admit(user.id, native_client, client_protocol)
    return await scene_change.read_card_record(db, thread_id, user.id, card_id)


@thread_router.get("/{thread_id}/scene-cards/{card_id}/words", response_model=SceneWordsView)
async def scene_words(
    thread_id: str,
    card_id: str,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """The words the card's scene shows, each with the key an Edit words change names."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    item_id, operation_id, language = await scene_change.current_scene(
        db, thread_id, owner_id, card_id
    )
    doc = parse_stored(await _stored_doc(backend, owner_id, item_id, operation_id))
    if doc is None:
        raise scene_change.word_refusal(SceneIssue("scene_outdated", "", ""), {}, language)
    return SceneWordsView(
        card_id=card_id,
        operation_id=str(operation_id),
        words=[SceneWordView(**vars(word)) for word in words_of(doc)],
    )


@thread_router.post(
    "/{thread_id}/scene-cards/{card_id}/changes/{change_id}", response_model=SceneSetEvent
)
async def change_scene(
    thread_id: str,
    card_id: str,
    change_id: uuid.UUID,
    body: SceneChangeBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """Edit prompt, Try again or Edit words, and every repeat of it (a poll, or a relaunch that
    sends ``{}``). Words are checked before anything is recorded: a refusal names the word."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    if body.kind == "words" and body.operation_id is not None:
        item_id, _current, language = await scene_change.current_scene(
            db, thread_id, owner_id, card_id
        )
        edits = body.edits()
        reworded = reword(await _stored_doc(backend, owner_id, item_id, body.operation_id), edits)
        if reworded.doc is None:
            raise scene_change.word_refusal(reworded.issues[0], edits, language)
    done, change, item_id = await scene_change.begin_change(
        db, thread_id, owner_id, card_id, change_id, body
    )
    if done is not None:
        return done
    made = await run_in_threadpool(
        lambda: backend.change_scene(
            owner_id=owner_id,
            item_id=item_id,
            change=change,
            event_id=scene_change.change_event_id(card_id, change_id),
        )
    )
    return await scene_change.finish_change(db, thread_id, owner_id, card_id, change_id, made=made)


@thread_router.post(
    "/{thread_id}/scene-cards/{card_id}/changes/{change_id}/undo", response_model=SceneSetEvent
)
async def undo_scene_change(
    thread_id: str,
    card_id: str,
    change_id: uuid.UUID,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """The card shows the scene it showed before this change. Twice undoes once."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    done, change, item_id, language = await scene_change.begin_undo_change(
        db, thread_id, owner_id, card_id, change_id
    )
    if done is not None:
        return done
    try:
        await run_in_threadpool(
            lambda: backend.undo_change(
                owner_id=owner_id,
                item_id=item_id,
                card_id=card_id,
                from_operation_id=uuid.UUID(change["operation_id"]),
                to_operation_id=uuid.UUID(change["from_operation_id"]),
                restore_length_s=change.get("from_length_s"),
                restore_trim_start_s=change.get("from_trim_s"),
            )
        )
    except ChangeRefused as exc:
        raise scene_change.undo_refusal(exc.code, language) from None
    except Exception:
        log.warning("scene_change_undo_failed", thread_id=thread_id, exc_info=True)
        raise HTTPException(502, "Could not bring the earlier scene back right now") from None
    return await scene_change.finish_undo_change(db, thread_id, owner_id, card_id, change_id)


async def _stored_doc(
    backend: scene_backend.SceneBackend,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    operation_id: uuid.UUID,
) -> dict:
    try:
        return await run_in_threadpool(
            lambda: backend.scene_doc(owner_id=owner_id, item_id=item_id, operation_id=operation_id)
        )
    except LookupError:
        raise HTTPException(404, "Scene not found") from None
