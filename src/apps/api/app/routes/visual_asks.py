"""Picture changes asked for in chat, iPhone app only (docs/pipelines/visual-asks.md)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.agents.transition_ideas import MAX_WISH_CHARS
from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.database import sync_session
from app.kria.reply_language import reply_language_for
from app.routes import cutaways as cutaway_routes
from app.routes.generated_media import _native
from app.services import visual_asks as asks
from app.services import visual_ideas as suggested
from app.services import visual_looks as looks
from app.services import visual_previews as previews
from app.services.client_protocol import (
    CLIP_EDITS_FEATURE,
    VISUAL_LOOKS_FEATURE,
    current_client_features,
)
from app.services.effect_group_takes import GroupRefused
from app.services.generated_media_consent import CONSENT_REQUIRED_CODE
from app.services.scene_placement import PlacementRefused
from app.services.visual_asks import AskRefused

router = APIRouter(route_class=cutaway_routes._Route)
_PATH = "/{item_id}/visual-asks/{ask_id}"
_STATUS = {"ask_not_found": 404, "unsupported_client": 426}


class MakeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 0 for what Kria makes itself: it has no price.
    estimate_usd: Decimal = Field(ge=0, le=10, decimal_places=2)
    # She saw the preview: the clip follows it.
    with_preview: bool = False


class IdeasBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The one thing a creator may type.
    wish: str = Field(default="", max_length=MAX_WISH_CHARS)
    another: bool = False
    # Only for this shot.
    slot_id: str | None = Field(default=None, min_length=1, max_length=120)


class DismissBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dismissed: bool = True


class PlaceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # She picked this version: it may replace a newer one.
    replace: bool = False


class IdeaOut(BaseModel):
    id: uuid.UUID
    kind: Literal["change_clip", "new_clip"]
    title: str
    line: str
    why: str
    slot_id: str
    start_s: float
    covers_s: float
    # It is an ask already: read it under the same id.
    asked: bool
    shot: int
    still_url: str | None
    preview_url: str | None


class SkippedOut(BaseModel):
    slot_id: str
    shot: int


class IdeasOut(BaseModel):
    code: str
    message: str
    ideas: list[IdeaOut]
    # Shots whose file did not open.
    skipped: list[SkippedOut]


class AskOut(BaseModel):
    ask_id: uuid.UUID
    kind: Literal["change_clip", "new_clip", "add_graphic"]
    request: str
    # None once the clip it is about is gone.
    start_s: float | None
    covers_s: float | None
    seconds: int | None
    estimate_usd: Decimal | None
    state: Literal["offered", "making", "ready", "placed", "removed", "failed"]
    code: str | None
    message: str | None
    slot_id: str
    shot: int | None
    line: str
    still_url: str | None
    preview_url: str | None
    clip_url: str | None
    poster_url: str | None
    trim_s: float | None


class LookBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    estimate_usd: Decimal = Field(gt=0, le=50, decimal_places=2)


class LookOut(BaseModel):
    look_id: uuid.UUID
    title: str
    request: str
    state: Literal["offered", "making", "placed", "removed", "failed"]
    # Shots it can change, and all shots of the video.
    shots: int
    of: int
    placed: int
    # Shots another tap would make, and their price.
    missing: int
    estimate_usd: Decimal | None
    # The ones for the card come first.
    asks: list[AskOut]


class PreviewOut(BaseModel):
    state: Literal["drawing", "ready", "none"]
    preview_url: str | None


class VersionsOut(BaseModel):
    asks: list[AskOut]


async def _run(
    user: CurrentUser,
    item_id: uuid.UUID,
    ask_id: uuid.UUID | None,
    native_client: bool,
    client_protocol: int | None,
    act: Callable[[Session], None] | None = None,
    *,
    buys: bool = False,
    reads: Callable[[Session], dict[str, Any]] | None = None,
    feature: str = CLIP_EDITS_FEATURE,
) -> dict[str, Any]:
    """Does ``act`` and answers with the ask as it is then, or with ``reads``. Only
    buying and ideas need the switch: a change already made can always be read and taken out."""
    _native(native_client, client_protocol)

    def run() -> dict[str, Any]:
        with sync_session() as db:
            consent = None
            try:
                if feature not in current_client_features():
                    raise AskRefused("unsupported_client")
                if buys and not asks.available(user.id):
                    raise AskRefused("ask_unavailable")
                if act is not None:
                    act(db)
                if reads is not None:
                    return reads(db)
                answer = asks.read(db, user.id, item_id, ask_id)
                code = answer["code"]
            except AskRefused as exc:
                answer, code = None, exc.code
            except (GroupRefused, PlacementRefused):
                answer, code = None, "ask_unavailable"
            except HTTPException as exc:
                if exc.detail != {"code": CONSENT_REQUIRED_CODE}:
                    raise
                answer, code, consent = None, "consent_required", exc
            db.rollback()
            with reply_language_for(cutaway_routes._language(db, user.id, item_id)):
                if consent is not None:
                    detail = {**consent.detail, "message": cutaway_routes._message(code)}
                    raise HTTPException(consent.status_code, detail)
                told = asks.message(code) if code else None
                if answer is None:
                    raise HTTPException(_STATUS.get(code, 409), {"code": code, "message": told})
                return {**answer, "message": told}

    return await run_in_threadpool(run)


@router.get("/{item_id}/visual-asks")
async def visual_versions(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> VersionsOut:
    """Every version of every shot of this video. Changes nothing."""

    def reads(db: Session) -> dict[str, Any]:
        rows = asks.versions(db, user.id, item_id)
        with reply_language_for(cutaway_routes._language(db, user.id, item_id)):
            told = [asks.message(row["code"]) if row["code"] else None for row in rows]
        return {"asks": [{**row, "message": m} for row, m in zip(rows, told, strict=True)]}

    return await _run(user, item_id, None, native_client, client_protocol, reads=reads)


@router.get(_PATH)
async def read_visual_ask(
    item_id: uuid.UUID,
    ask_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> AskOut:
    return await _run(user, item_id, ask_id, native_client, client_protocol)


@router.post(f"{_PATH}/make")
async def make_visual_ask(
    item_id: uuid.UUID,
    ask_id: uuid.UUID,
    body: MakeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> AskOut:
    return await _run(
        user,
        item_id,
        ask_id,
        native_client,
        client_protocol,
        lambda db: asks.make(db, user.id, item_id, ask_id, **body.model_dump()),
        buys=True,
    )


@router.post(f"{_PATH}/place")
async def place_visual_ask(
    item_id: uuid.UUID,
    ask_id: uuid.UUID,
    user: CurrentUser,
    body: PlaceBody | None = None,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> AskOut:
    return await _run(
        user,
        item_id,
        ask_id,
        native_client,
        client_protocol,
        lambda db: asks.place(
            db, user.id, item_id, ask_id, replace=body is not None and body.replace
        ),
    )


@router.delete(_PATH)
async def remove_visual_ask(
    item_id: uuid.UUID,
    ask_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> AskOut:
    return await _run(
        user,
        item_id,
        ask_id,
        native_client,
        client_protocol,
        lambda db: asks.remove(db, user.id, item_id, ask_id),
    )


@router.post("/{item_id}/visual-previews/{wanted_id}")
async def visual_preview(
    item_id: uuid.UUID,
    wanted_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> PreviewOut:
    """The picture of an idea or an ask. The first call starts it, later ones read it."""
    return await _run(
        user,
        item_id,
        None,
        native_client,
        client_protocol,
        buys=True,
        reads=lambda db: previews.want(db, user.id, item_id, wanted_id),
    )


@router.post("/{item_id}/visual-ideas")
async def visual_ideas(
    item_id: uuid.UUID,
    body: IdeasBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IdeasOut:
    """Kria's own ideas for this video. Makes no clip."""
    return await _run(
        user,
        item_id,
        None,
        native_client,
        client_protocol,
        buys=True,
        reads=lambda db: suggested.ideas(db, user.id, item_id, **body.model_dump()),
    )


@router.post("/{item_id}/visual-ideas/{idea_id}/ask")
async def ask_for_visual_idea(
    item_id: uuid.UUID,
    idea_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> AskOut:
    """The idea as an ask with the same id. Only its ``make`` buys."""
    return await _run(
        user,
        item_id,
        idea_id,
        native_client,
        client_protocol,
        lambda db: suggested.ask(db, user.id, item_id, idea_id),
        buys=True,
    )


@router.post("/{item_id}/visual-ideas/{idea_id}/dismiss")
async def dismiss_visual_idea(
    item_id: uuid.UUID,
    idea_id: uuid.UUID,
    body: DismissBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IdeasOut:
    """ "Not for me", or its Undo. Answers with the ideas that are left and looks at nothing."""

    def reads(db: Session) -> dict[str, Any]:
        suggested.dismiss(db, user.id, item_id, idea_id, dismissed=body.dismissed)
        return suggested.kept(db, user.id, item_id)

    return await _run(user, item_id, None, native_client, client_protocol, reads=reads)


_LOOK = "/{item_id}/visual-looks/{look_id}"


async def _look(
    user: CurrentUser,
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    native_client: bool,
    client_protocol: int | None,
    act: Callable[[Session], None] | None = None,
    *,
    buys: bool = False,
) -> dict[str, Any]:
    """Does ``act`` and answers with the look as it is then."""

    def reads(db: Session) -> dict[str, Any]:
        found = looks.read(db, user.id, item_id, look_id)
        with reply_language_for(cutaway_routes._language(db, user.id, item_id)):
            rows = [
                {**row, "message": asks.message(row["code"]) if row["code"] else None}
                for row in found["asks"]
            ]
        return {**found, "asks": rows}

    named = {"buys": buys, "reads": reads, "feature": VISUAL_LOOKS_FEATURE}
    return await _run(user, item_id, None, native_client, client_protocol, act, **named)


@router.get(_LOOK)
async def read_visual_look(
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LookOut:
    """One look for the whole video. Places its finished clips."""
    return await _look(user, item_id, look_id, native_client, client_protocol)


@router.post(f"{_LOOK}/make")
async def make_visual_look(
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    body: LookBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LookOut:
    """Every shot that is not made yet."""

    def act(db: Session) -> None:
        looks.make(db, user.id, item_id, look_id, estimate_usd=body.estimate_usd)

    return await _look(user, item_id, look_id, native_client, client_protocol, act, buys=True)


@router.post(f"{_LOOK}/place")
async def place_visual_look(
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LookOut:
    def act(db: Session) -> None:
        looks.place(db, user.id, item_id, look_id)

    return await _look(user, item_id, look_id, native_client, client_protocol, act)


@router.delete(_LOOK)
async def remove_visual_look(
    item_id: uuid.UUID,
    look_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LookOut:
    """All of its clips out of the video, in one step."""

    def act(db: Session) -> None:
        looks.remove(db, user.id, item_id, look_id)

    return await _look(user, item_id, look_id, native_client, client_protocol, act)
