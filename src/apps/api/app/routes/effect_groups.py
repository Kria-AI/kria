"""The parts of a generated moment, iPhone app only (KRI-1819). The wire contract is in
docs/pipelines/video-groups.md, "Changing one part"."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.config import settings
from app.database import sync_session
from app.kria.reply_language import reply_language_for
from app.routes import cutaways as cutaway_routes
from app.routes.generated_media import _native
from app.services import effect_group_inspector as inspector
from app.services.client_protocol import EFFECT_GROUPS_FEATURE, current_client_features
from app.services.effect_group_edits import ChildRefused, refusal
from app.services.effect_group_takes import GroupRefused
from app.services.generated_media import owned_item
from app.services.scene_placement import BUSY, PlacementRefused

router = APIRouter(route_class=cutaway_routes._Route)

_GONE = {"effect_groups_disabled", "effect_group_missing", "not_found"}
_NOT_POSSIBLE = {
    "effect_group_field_unavailable",
    "effect_group_not_drawn",
    "effect_group_value_invalid",
}


class Change(BaseModel):
    """Any write: the edit it was made on, as the listing named it."""

    model_config = ConfigDict(extra="forbid")
    draft_revision: Annotated[int, Field(ge=0)] | None
    base_generation: Annotated[str, Field(max_length=200)]

    def seen(self) -> inspector.Seen:
        return inspector.Seen(self.draft_revision, self.base_generation)


class PatchBody(Change):
    patch: Annotated[dict[str, Any], Field(min_length=1, max_length=20)]


class FieldOut(BaseModel):
    edit: Literal["local", "new_take", "unavailable"]
    value: Any = None
    reason: str | None = None


class ChildOut(BaseModel):
    child_id: str
    role: str
    lane: str | None
    row_id: str | None
    hidden: bool
    fields: dict[str, FieldOut]


class TakeOut(BaseModel):
    take_id: str
    asset_id: str
    duration_s: float | None
    state: Literal["active", "earlier", "candidate", "rejected"]
    available: bool


class NewTakeOut(BaseModel):
    cutaway_id: str | None


class GroupOut(BaseModel):
    group_id: str
    kind: str
    placement: dict[str, Any]
    locale: str | None
    active_take_id: str | None
    children: list[ChildOut]
    takes: list[TakeOut]
    new_take: NewTakeOut


class LockOut(BaseModel):
    lane: str
    row_id: str
    refused: list[str]
    may_move: bool
    code: str


class GroupsOut(BaseModel):
    draft_revision: int | None
    base_generation: str
    groups: list[GroupOut]
    locks: list[LockOut]


def _message(code: str) -> str:
    try:
        return refusal(code)
    except KeyError:
        return cutaway_routes._message(code)


async def _run(
    user: CurrentUser,
    item_id: uuid.UUID,
    native_client: bool,
    client_protocol: int | None,
    act: Callable[[Session], Any] | None = None,
) -> dict[str, Any]:
    """The listing, after ``act`` when there is one."""
    _native(native_client, client_protocol)
    if EFFECT_GROUPS_FEATURE not in current_client_features():
        raise HTTPException(426, "Update Kria to continue")

    def run() -> dict[str, Any]:
        with sync_session() as db:
            fields: tuple[str, ...] = ()
            try:
                if not settings.effect_groups_for(user.id):
                    raise GroupRefused("effect_groups_disabled")
                try:
                    owned_item(db, user.id, item_id)
                except ValueError:
                    raise GroupRefused("not_found") from None
                if act is not None and act(db) == BUSY:
                    raise GroupRefused(BUSY)
                return inspector.read(db, user.id, item_id)
            except ChildRefused as exc:
                code, fields = exc.code, exc.fields
            except (GroupRefused, PlacementRefused) as exc:
                code = exc.code
            db.rollback()
            with reply_language_for(cutaway_routes._language(db, user.id, item_id)):
                status = 404 if code in _GONE else 422 if code in _NOT_POSSIBLE else 409
                detail = {"code": code, "message": _message(code), "fields": list(fields)}
                raise HTTPException(status, detail)

    return await run_in_threadpool(run)


@router.get("/{item_id}/effect-groups")
async def list_effect_groups(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> GroupsOut:
    return await _run(user, item_id, native_client, client_protocol)


@router.patch("/{item_id}/effect-groups/{group_id}/children/{child_id}")
async def patch_effect_group_child(
    item_id: uuid.UUID,
    group_id: str,
    child_id: str,
    body: PatchBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> GroupsOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: inspector.patch(
            db,
            user.id,
            item_id,
            group_id=group_id,
            child_id=child_id,
            seen=body.seen(),
            patch=body.patch,
        ),
    )


@router.post("/{item_id}/effect-groups/{group_id}/takes/{take_id}/{decision}")
async def decide_effect_group_take(
    item_id: uuid.UUID,
    group_id: str,
    take_id: uuid.UUID,
    decision: Literal["accept", "reject"],
    body: Change,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> GroupsOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: inspector.decide(
            db,
            user.id,
            item_id,
            group_id=group_id,
            take_id=str(take_id),
            seen=body.seen(),
            accept=decision == "accept",
        ),
    )


@router.post("/{item_id}/effect-groups/{group_id}/undo")
async def undo_effect_group(
    item_id: uuid.UUID,
    group_id: str,
    body: Change,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> GroupsOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: inspector.undo(db, user.id, item_id, group_id=group_id, seen=body.seen()),
    )
