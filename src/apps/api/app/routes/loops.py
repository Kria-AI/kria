"""The loop of a Montage, iPhone app only (KRI-1831). The wire contract is in
docs/pipelines/loops.md."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Literal, TypeVar

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.routes.cutaways import _language, _Route
from app.routes.transitions import (
    Length,
    OptionOut,
    Part,
    QuoteOut,
    TransitionOut,
    _Body,
    _run,
)
from app.services import loops, transitions
from app.services.cut_effects import CutEffectRefused
from app.services.transition_words import TransitionRefused, loop_words

_T = TypeVar("_T")
router = APIRouter(route_class=_Route)


class LoopBody(_Body):
    duration_s: Length = 2.0


class LoopChangeBody(_Body):
    """What is left out stays. ``bypassed`` true plays the original end, picture and sound."""

    duration_s: Length | None = None
    bypassed: bool | None = None
    sound: Literal["as_is", "fade"] | None = None


class LoopIdeaBody(_Body):
    detail: Part
    motif: Part


class LoopQuoteBody(_Body):
    idea: LoopIdeaBody

    def asked(self) -> loops.LoopIdea:
        return loops.LoopIdea(self.idea.detail, self.idea.motif)


class LoopTakeBody(LoopQuoteBody):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class LoopStarterOut(BaseModel):
    id: str
    detail: str
    motif: str


class LoopOptionsOut(BaseModel):
    recommended: Literal["loop", "original_end"]
    code: str
    message: str
    options: list[OptionOut]
    starters: list[LoopStarterOut]
    note: str


class OneLoopOut(TransitionOut):
    sound: Literal["as_is", "fade"]


class PreviewOut(BaseModel):
    passes: int
    pass_s: float
    wraps_at_s: float
    look_from_s: float
    look_to_s: float


class LoopOut(BaseModel):
    loop: OneLoopOut | None
    opening_closes: bool
    has_music: bool
    preview: PreviewOut


def _about_the_end(
    user_id: uuid.UUID, item_id: uuid.UUID, action: Callable[[Session], _T]
) -> Callable[[Session], _T]:
    """A refusal in the words of a loop, not of a cut."""

    def act(db: Session) -> _T:
        try:
            return action(db)
        except (TransitionRefused, CutEffectRefused) as exc:
            db.rollback()
            exc.message = loop_words(exc.code, _language(db, user_id, item_id))
            raise

    return act


def _then_read(
    user_id: uuid.UUID, item_id: uuid.UUID, move: Callable[[Session], object]
) -> Callable[[Session], dict]:
    def act(db: Session) -> dict:
        if move(db) == "busy":
            raise TransitionRefused("busy", _language(db, user_id, item_id))
        return loops.read_loop(db, user_id, item_id, supported=True)

    return _about_the_end(user_id, item_id, act)


@router.get("/{item_id}/loop")
async def read_loop(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LoopOut:
    """What the app polls while ``loop.pending`` is true."""
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: loops.read_loop(db, user.id, item_id, supported=True),
    )


@router.post("/{item_id}/loop/options")
async def loop_options(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LoopOptionsOut:
    def options(db: Session) -> dict:
        return loops.loop_options(db, user.id, item_id, supported=True)

    act = _about_the_end(user.id, item_id, options)
    return await _run(user, item_id, native_client, client_protocol, act)


@router.post("/{item_id}/loop")
async def put_loop(
    item_id: uuid.UUID,
    body: LoopBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LoopOut:
    def put(db: Session) -> object:
        return loops.put_loop(db, user.id, item_id, **body.model_dump(), supported=True)

    act = _then_read(user.id, item_id, put)
    return await _run(user, item_id, native_client, client_protocol, act)


@router.post("/{item_id}/loop/change")
async def change_loop(
    item_id: uuid.UUID,
    body: LoopChangeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LoopOut:
    def change(db: Session) -> object:
        return loops.change_loop(db, user.id, item_id, **body.model_dump(), supported=True)

    act = _then_read(user.id, item_id, change)
    return await _run(user, item_id, native_client, client_protocol, act)


@router.delete("/{item_id}/loop")
async def remove_loop(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LoopOut:
    def remove(db: Session) -> object:
        return loops.remove_loop(db, user.id, item_id, supported=True)

    act = _then_read(user.id, item_id, remove)
    return await _run(user, item_id, native_client, client_protocol, act)


@router.post("/{item_id}/loop/quote")
async def quote_loop(
    item_id: uuid.UUID,
    body: LoopQuoteBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> QuoteOut:
    def quote(db: Session) -> dict:
        group_id = loops.loop_id(db, user.id, item_id, supported=True)
        return transitions.quote_transition(
            db, user.id, item_id, group_id=group_id, idea=body.asked(), supported=True
        ).view()

    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        _about_the_end(user.id, item_id, quote),
        buys=loops.EFFECT_IDS,
    )


@router.post("/{item_id}/loop/takes")
async def make_take(
    item_id: uuid.UUID,
    body: LoopTakeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LoopOut:
    def buy(db: Session) -> object:
        return transitions.approve_transition(
            db,
            user.id,
            item_id,
            group_id=loops.loop_id(db, user.id, item_id, supported=True),
            idea=body.asked(),
            digest=body.digest,
            supported=True,
        )

    act = _then_read(user.id, item_id, buy)
    return await _run(user, item_id, native_client, client_protocol, act, buys=loops.EFFECT_IDS)


@router.post("/{item_id}/loop/takes/{take_id}/choose")
async def choose_take(
    item_id: uuid.UUID,
    take_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> LoopOut:
    def choose(db: Session) -> object:
        group_id = loops.loop_id(db, user.id, item_id, supported=True)
        return transitions.choose_take(
            db, user.id, item_id, group_id=group_id, take_id=take_id, supported=True
        )

    act = _then_read(user.id, item_id, choose)
    return await _run(user, item_id, native_client, client_protocol, act)
