"""Generated transitions on a cut of a Montage, iPhone app only (KRI-1830). The wire contract is in
docs/pipelines/transitions.md."""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal, TypeVar

from fastapi import APIRouter, HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.config import settings
from app.database import sync_session
from app.routes.cutaways import _language, _Route
from app.routes.generated_media import _native
from app.services import cut_effects, transition_ideas, transitions
from app.services.client_protocol import EFFECT_GROUPS_FEATURE, current_client_features
from app.services.cut_effects import CutEffectRefused
from app.services.generated_media_consent import CONSENT_REQUIRED_CODE
from app.services.transition_words import TransitionRefused, words

router = APIRouter(route_class=_Route)
_T = TypeVar("_T")
_GONE = frozenset({"unavailable", "not_found", "effect_group_missing", "effect_groups_disabled"})


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _printable(part: str) -> str:
    if not part.strip() or any(unicodedata.category(char)[0] == "C" for char in part):
        raise ValueError("Send plain words")
    return part


SlotId = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^\S+$")]
Part = Annotated[str, Field(min_length=1, max_length=160), AfterValidator(_printable)]
Length = Annotated[float, Field(gt=0, le=3, allow_inf_nan=False)]
Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class CutBody(_Body):
    left_slot_id: SlotId
    right_slot_id: SlotId


class AddBody(CutBody):
    duration_s: Length = 2.0
    balance: Share = 0.5


class ChangeBody(_Body):
    """What is left out stays. ``bypassed`` true plays the plain cut and keeps every version."""

    duration_s: Length | None = None
    balance: Share | None = None
    bypassed: bool | None = None


class IdeaBody(_Body):
    detail: Part
    opening: Part
    reveal: Part

    def idea(self) -> transitions.Idea:
        return transitions.Idea(self.detail, self.opening, self.reveal)


class QuoteBody(_Body):
    idea: IdeaBody


class TakeBody(QuoteBody):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class FrameOut(BaseModel):
    media_id: str
    source_s: float


class ConnectionOut(BaseModel):
    score: float
    visual: float
    coverage: float
    perspective: float
    motion: float
    connects: bool


class OptionOut(BaseModel):
    duration_s: float
    balance: float
    start_s: float
    cut_s: float
    end_s: float
    first_frame: FrameOut
    last_frame: FrameOut
    connection: ConnectionOut


class StarterOut(BaseModel):
    id: str
    detail: str
    opening: str
    reveal: str


class OptionsOut(BaseModel):
    recommended: Literal["transition", "plain_cut"]
    code: str
    message: str
    options: list[OptionOut]
    starters: list[StarterOut]
    note: str


class QuoteOut(BaseModel):
    group_id: str
    digest: str
    estimate_usd: str
    seconds: int
    start_s: float
    cut_s: float
    end_s: float
    reuse_take_id: uuid.UUID | None
    note: str


class TakeOut(BaseModel):
    take_id: uuid.UUID
    state: Literal["making", "ready", "alternative", "rejected", "failed", "unknown"]
    code: str | None
    message: str | None
    reason: str | None
    can_choose: bool
    asset_id: uuid.UUID | None
    created_at: datetime


class TransitionOut(BaseModel):
    group_id: str
    state: Literal["playing", "placeholder", "bypassed", "off"]
    code: str | None
    message: str | None
    needs_review: bool
    start_s: float | None
    cut_s: float | None
    end_s: float | None
    left_slot_id: str
    right_slot_id: str
    duration_s: float
    balance: float
    bypassed: bool
    active_take_id: uuid.UUID | None
    pending: bool
    takes: list[TakeOut]
    take_starts_at_s: float
    note: str


class TransitionsOut(BaseModel):
    transitions: list[TransitionOut]


class IdeasBody(_Body):
    """One cut, the loop, or neither for the whole video. ``wish`` is the creator's own prompt."""

    cut: CutBody | None = None
    loop: bool = False
    wish: str = Field(default="", max_length=1000)
    another: bool = False

    @model_validator(mode="after")
    def _one_place(self) -> IdeasBody:
        if self.cut is not None and self.loop:
            raise ValueError("Name a cut or the loop")
        return self

    def where(self) -> transition_ideas.Where:
        if self.cut is not None:
            return self.cut.left_slot_id, self.cut.right_slot_id
        return "loop" if self.loop else None


class IdeaOut(BaseModel):
    id: str
    kind: Literal["cut", "loop"]
    title: str
    line: str
    left_slot_id: str
    right_slot_id: str
    start_s: float
    cut_s: float
    end_s: float
    seconds: int
    estimate_usd: str


class IdeasOut(BaseModel):
    code: str
    message: str
    ideas: list[IdeaOut]


class MakeBody(_Body):
    tap: uuid.UUID
    estimate_usd: str = Field(pattern=r"^[0-9]{1,3}(\.[0-9]{1,4})?$")


class MadeOut(BaseModel):
    kind: Literal["cut", "loop"]
    group_id: str


async def _run(
    user: CurrentUser,
    item_id: uuid.UUID,
    native_client: bool,
    client_protocol: int | None,
    action: Callable[[Session], _T],
    *,
    buys: tuple[str, ...] = (),
) -> _T:
    """``buys``: the tested requests of a route that asks for a price or a version, which the
    effect list gates too."""
    _native(native_client, client_protocol)
    closed = not settings.effect_groups_for(user.id) or (
        bool(buys) and transitions.buying_closed(buys)
    )
    if not closed and EFFECT_GROUPS_FEATURE not in current_client_features():
        raise HTTPException(426, "Update Kria to continue")

    def run() -> _T:
        with sync_session() as db:
            message = None
            try:
                if closed:
                    raise TransitionRefused("unavailable", _language(db, user.id, item_id))
                return action(db)
            except (TransitionRefused, CutEffectRefused) as exc:
                code, message = exc.code, exc.message
            except HTTPException as exc:
                if exc.detail != {"code": CONSENT_REQUIRED_CODE}:
                    raise
                db.rollback()
                told = words("consent_required", _language(db, user.id, item_id))
                raise HTTPException(exc.status_code, {**exc.detail, "message": told}) from None
            except ValueError as exc:  # `owned_item`
                if "not found" not in str(exc).lower():
                    raise
                code, message = "not_found", words("not_found", None)
            db.rollback()
            raise HTTPException(404 if code in _GONE else 409, {"code": code, "message": message})

    return await run_in_threadpool(run)


def _on_a_cut(
    user_id: uuid.UUID, item_id: uuid.UUID, group_id: str, action: Callable[[Session], _T]
) -> Callable[[Session], _T]:
    def act(db: Session) -> _T:
        transitions.refuse_loop(db, user_id, item_id, group_id=group_id, supported=True)
        return action(db)

    return act


def _moved(
    db: Session, user_id: uuid.UUID, item_id: uuid.UUID, group_id: str | None, answer: object
) -> dict:
    if answer == "busy":
        raise TransitionRefused("busy", _language(db, user_id, item_id))
    group_id = group_id or answer["group_id"]
    return transitions.read_transition(db, user_id, item_id, group_id=group_id, supported=True)


@router.get("/{item_id}/transitions")
async def list_transitions(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TransitionsOut:
    listed = await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: transitions.list_transitions(db, user.id, item_id, supported=True),
    )
    return TransitionsOut(transitions=listed)


@router.post("/{item_id}/transitions/options")
async def transition_options(
    item_id: uuid.UUID,
    body: CutBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> OptionsOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: transitions.transition_options(
            db, user.id, item_id, **body.model_dump(), supported=True
        ),
    )


@router.post("/{item_id}/transitions/ideas")
async def read_ideas(
    item_id: uuid.UUID,
    body: IdeasBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IdeasOut:
    """Buys no clip. It may look at the shots, which is slow."""
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: transition_ideas.ideas(
            db,
            user.id,
            item_id,
            where=body.where(),
            wish=body.wish,
            another=body.another,
            supported=True,
        ),
    )


@router.post("/{item_id}/transitions/ideas/{idea_id}/make")
async def make_idea(
    item_id: uuid.UUID,
    idea_id: uuid.UUID,
    body: MakeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> MadeOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: transition_ideas.make_idea(
            db,
            user.id,
            item_id,
            str(idea_id),
            tap=str(body.tap),
            estimate_usd=body.estimate_usd,
            supported=True,
        ),
    )


@router.post("/{item_id}/transitions")
async def add_transition(
    item_id: uuid.UUID,
    body: AddBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TransitionOut:
    def add(db: Session) -> dict:
        transitions.owned_item(db, user.id, item_id)
        added = cut_effects.add_cut_effect(
            db, user.id, item_id, **body.model_dump(), supported=True
        )
        return _moved(db, user.id, item_id, None, added)

    return await _run(user, item_id, native_client, client_protocol, add)


@router.post("/{item_id}/transitions/{group_id}")
async def change_transition(
    item_id: uuid.UUID,
    group_id: str,
    body: ChangeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TransitionOut:
    def change(db: Session) -> dict:
        transitions.owned_item(db, user.id, item_id)
        changed = cut_effects.change_cut_effect(
            db, user.id, item_id, group_id=group_id, **body.model_dump(), supported=True
        )
        return _moved(db, user.id, item_id, group_id, changed)

    return await _run(
        user, item_id, native_client, client_protocol, _on_a_cut(user.id, item_id, group_id, change)
    )


@router.delete("/{item_id}/transitions/{group_id}", status_code=204)
async def remove_transition(
    item_id: uuid.UUID,
    group_id: str,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> None:
    def remove(db: Session) -> None:
        transitions.owned_item(db, user.id, item_id)
        if cut_effects.remove_cut_effect(db, user.id, item_id, group_id=group_id, supported=True):
            raise TransitionRefused("busy", _language(db, user.id, item_id))

    await _run(
        user, item_id, native_client, client_protocol, _on_a_cut(user.id, item_id, group_id, remove)
    )


@router.get("/{item_id}/transitions/{group_id}")
async def read_transition(
    item_id: uuid.UUID,
    group_id: str,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TransitionOut:
    """What the app polls while ``pending`` is true."""
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        _on_a_cut(
            user.id,
            item_id,
            group_id,
            lambda db: transitions.read_transition(
                db, user.id, item_id, group_id=group_id, supported=True
            ),
        ),
    )


@router.post("/{item_id}/transitions/{group_id}/quote")
async def quote_transition(
    item_id: uuid.UUID,
    group_id: str,
    body: QuoteBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> QuoteOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        _on_a_cut(
            user.id,
            item_id,
            group_id,
            lambda db: transitions.quote_transition(
                db, user.id, item_id, group_id=group_id, idea=body.idea.idea(), supported=True
            ).view(),
        ),
        buys=transitions.EFFECT_IDS,
    )


@router.post("/{item_id}/transitions/{group_id}/takes")
async def make_take(
    item_id: uuid.UUID,
    group_id: str,
    body: TakeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TransitionOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        _on_a_cut(
            user.id,
            item_id,
            group_id,
            lambda db: transitions.approve_transition(
                db,
                user.id,
                item_id,
                group_id=group_id,
                idea=body.idea.idea(),
                digest=body.digest,
                supported=True,
            ),
        ),
        buys=transitions.EFFECT_IDS,
    )


@router.post("/{item_id}/transitions/{group_id}/takes/{take_id}/choose")
async def choose_take(
    item_id: uuid.UUID,
    group_id: str,
    take_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TransitionOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        _on_a_cut(
            user.id,
            item_id,
            group_id,
            lambda db: transitions.choose_take(
                db, user.id, item_id, group_id=group_id, take_id=take_id, supported=True
            ),
        ),
    )
