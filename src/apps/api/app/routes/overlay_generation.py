"""Native review plans (a paid Gemini planning call that never generates images or edits video)
and the free real-photo lookup for the people and places a plan names."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.agents._runtime import RunContext
from app.agents.overlay_generation import LEGACY_PLANNED_OVERLAYS
from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.config import settings
from app.database import get_db, sync_session
from app.kria import overlay_set
from app.kria.overlay_set import OverlayComposeBody, OverlaySetEvent, OverlaySetOpen
from app.routes.generated_media import _native, generated_capabilities
from app.services import generated_media
from app.services.ai_usage_headers import paid_call_headers
from app.services.overlay_generation import (
    OverlayPlanRequest,
    OverlayPlanResponse,
    PhotoKind,
    generate_overlay_plan,
    overlay_plan_capacity,
    photo_overlays_supported,
)
from app.services.photo_options import PhotoOptionsResponse, photo_options

router = APIRouter()
thread_router = APIRouter()


def _plan_sync(
    user_id,
    item_id,
    body,
    locale,
    attribution,
    max_overlays=LEGACY_PLANNED_OVERLAYS,
    photos=False,
):
    try:
        with sync_session() as db:
            return generate_overlay_plan(
                db,
                owner_id=user_id,
                locale=locale,
                item_id=item_id,
                body=body,
                max_overlays=max_overlays,
                photos=photos,
                ctx=RunContext(
                    creator_id=str(user_id),
                    plan_item_id=str(item_id),
                    job_id=str(body.job_id),
                    request_id=str(uuid.uuid4()),
                    **attribution,
                ),
            )
    except ValueError as exc:
        raise HTTPException(404 if "not found" in str(exc).lower() else 409, str(exc)) from None


@router.post("/{item_id}/overlay-plan", response_model=OverlayPlanResponse)
async def overlay_plan(
    item_id: uuid.UUID,
    body: OverlayPlanRequest,
    user: CurrentUser,
    request: Request,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    _native(native_client, client_protocol)
    # Planning is a paid Gemini call. It rides the same account gate as image generation:
    # native protocol, cost control on, live approval, budgets and the images kill switch.
    if not generated_capabilities(user.id, native_client, client_protocol)["generated_images"]:
        raise HTTPException(404, "Generated media is unavailable")

    attribution = paid_call_headers(request).as_kwargs()
    return await run_in_threadpool(
        _plan_sync,
        user.id,
        item_id,
        body,
        request.headers.get("accept-language"),
        attribution,
        overlay_plan_capacity(client_protocol),
        photo_overlays_supported(client_protocol),
    )


class LibraryPlacementRequest(OverlayPlanRequest):
    selected_asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    spoken_anchors: dict[uuid.UUID, Annotated[str, Field(max_length=500)]] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def selected_only(self):
        ids = set(self.selected_asset_ids)
        if len(ids) != len(self.selected_asset_ids) or not self.spoken_anchors.keys() <= ids:
            raise ValueError("Select each visual once")
        return self


class LibraryPlacementResponse(OverlayPlanResponse):
    unplaced: dict[str, str]


@router.post("/{item_id}/visual-placement", response_model=LibraryPlacementResponse)
async def place_library_visuals(
    item_id: uuid.UUID,
    body: LibraryPlacementRequest,
    user: CurrentUser,
    request: Request,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    from app.routes.generated_media import _run
    from app.services.visual_library_placement import library_plan

    _native(native_client, client_protocol)
    paid = generated_capabilities(user.id, native_client, client_protocol)["generated_images"]
    ctx = RunContext(
        creator_id=str(user.id),
        plan_item_id=str(item_id),
        job_id=str(body.job_id),
        request_id=str(uuid.uuid4()),
        **paid_call_headers(request).as_kwargs(),
    )
    return await run_in_threadpool(
        _run, lambda db: library_plan(db, user.id, item_id, body, ctx, allow_semantic=paid)
    )


def _require_owned_item(user_id, item_id):
    try:
        with sync_session() as db:
            generated_media.owned_item(db, user_id, item_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None


@router.get("/{item_id}/photo-options", response_model=PhotoOptionsResponse)
async def item_photo_options(
    item_id: uuid.UUID,
    user: CurrentUser,
    name: Annotated[str, Query(min_length=1, max_length=100)],
    kind: PhotoKind,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """Real photos of one named person or place. Free: it only reads Wikimedia."""
    _native(native_client, client_protocol)
    if not settings.photo_overlays_enabled:
        raise HTTPException(404, "Photos are unavailable")
    await run_in_threadpool(_require_owned_item, user.id, item_id)
    return PhotoOptionsResponse(name=name, options=await photo_options(name, kind))


@thread_router.post("/{thread_id}/overlay-sets", response_model=OverlaySetEvent)
async def open_overlay_set(
    thread_id: str,
    body: OverlaySetOpen,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    overlay_set.admit(user.id, native_client, client_protocol)
    return await overlay_set.open_set(db, thread_id, user.id, body.set_id)


@thread_router.post("/{thread_id}/overlay-sets/{set_id}/compose", response_model=OverlaySetEvent)
async def compose_overlay_set(
    thread_id: str,
    set_id: uuid.UUID,
    body: OverlayComposeBody,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    overlay_set.admit(user.id, native_client, client_protocol)
    return await overlay_set.answer_compose(db, thread_id, user.id, set_id, body)


@thread_router.post("/{thread_id}/overlay-sets/{set_id}/plan", response_model=OverlayPlanResponse)
async def plan_overlay_set(
    thread_id: str,
    set_id: uuid.UUID,
    body: OverlayPlanRequest,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    request: Request,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """Plan the set's overlays once. The creator's compose answer, not ``body.mode``/``prompt``,
    says what to plan; a repeat returns the stored plan and pays nothing."""
    overlay_set.admit(user.id, native_client, client_protocol, paid=True)
    stored, compose, item_id = await overlay_set.claim_plan(db, thread_id, user.id, set_id)
    if stored is not None:
        return OverlayPlanResponse.model_validate(stored)
    planned = body.model_copy(
        update={"mode": compose["mode"], "prompt": "\n".join(compose["prompts"])}
    )
    try:
        plan = await run_in_threadpool(
            _plan_sync,
            user.id,
            item_id,
            planned,
            request.headers.get("accept-language"),
            paid_call_headers(request).as_kwargs(),
        )
    except BaseException:
        await overlay_set.release_plan_claim(db, thread_id, user.id, set_id)
        raise
    await overlay_set.record_plan(db, thread_id, user.id, set_id, plan.model_dump(mode="json"))
    return plan


@thread_router.post(
    "/{thread_id}/overlay-sets/{set_id}/overlays/{overlay_id}/generate",
    response_model=OverlaySetEvent,
)
async def generate_set_overlay(
    thread_id: str,
    set_id: uuid.UUID,
    overlay_id: uuid.UUID,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
):
    """Make one overlay's image, repeat a request that was cut off, or retry a failed one.

    One call serves all three: a relaunch repeats it for every overlay still ``making``."""
    overlay_set.admit(user.id, native_client, client_protocol, paid=True)
    done, prompt, attempt, item_id, anchor = await overlay_set.begin_generation(
        db, thread_id, user.id, set_id, overlay_id
    )
    if done is not None:
        return done
    made = await run_in_threadpool(
        lambda: generated_media.generate_image_for_card(
            owner_id=user.id,
            item_id=item_id,
            prompt=prompt,
            spoken_anchor=anchor,
            event_id=overlay_set.attempt_event_id(str(set_id), str(overlay_id), attempt),
        )
    )
    return await overlay_set.finish_generation(
        db,
        thread_id,
        user.id,
        set_id,
        overlay_id,
        attempt,
        state=made.state,
        operation_id=made.operation_id,
        failure_code=made.failure_code,
    )
