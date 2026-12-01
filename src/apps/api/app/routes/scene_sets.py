"""Generated scenes in the chat thread: ideas, the creator's pick, making, undo (KRI-1709).

The paid steps (making a scene) run in the phone's repeated request, exactly like
``overlay_generation``; the proposer and the maker are the registered scene backend.
"""

import uuid
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.database import get_db
from app.kria import scene_set
from app.kria.scene_set import ScenePickBody, SceneSetEvent, SceneSetOpen

log = structlog.get_logger()

thread_router = APIRouter()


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
    ``set_id`` returns the set and proposes nothing."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    existing, item_id = await scene_set.begin_open(db, thread_id, owner_id, body.set_id)
    if existing is not None:
        return existing
    try:
        ideas = await run_in_threadpool(
            lambda: backend.propose_ideas(owner_id=owner_id, item_id=item_id, request=body.request)
        )
    except Exception:
        log.warning("scene_set_propose_failed", thread_id=thread_id, exc_info=True)
        raise HTTPException(502, "Could not find scene ideas right now") from None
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
    retry a failed one. A relaunch repeats it for every scene still ``making``."""
    backend = scene_set.admit(user.id, native_client, client_protocol)
    owner_id = user.id
    done, spec, attempt, item_id = await scene_set.begin_make(
        db, thread_id, owner_id, set_id, scene_id
    )
    if done is not None:
        return done
    made = await run_in_threadpool(
        lambda: backend.make_scene(
            owner_id=owner_id,
            item_id=item_id,
            spec=spec,
            event_id=scene_set.attempt_event_id(str(set_id), str(scene_id), attempt),
        )
    )
    return await scene_set.finish_make(
        db, thread_id, owner_id, set_id, scene_id, attempt, made=made
    )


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
