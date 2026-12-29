"""The illustrated opening of a Montage, iPhone app only (KRI-1828). The wire contract is in
docs/pipelines/illustrated-intro.md. Its parts are changed through `routes.effect_groups`."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.database import sync_session
from app.kria.reply_language import reply_language_for
from app.routes import cutaways as cutaway_routes
from app.routes.effect_groups import _message
from app.routes.generated_media import _native
from app.schemas.effect_group import Id, Locale, Seconds, Share
from app.services import illustrated_intro as intro
from app.services import intro_ideas as suggested
from app.services.effect_group_edits import ChildRefused
from app.services.effect_group_takes import GroupRefused
from app.services.scene_placement import BUSY, PlacementRefused

router = APIRouter(route_class=cutaway_routes._Route)
_PATH = "/{item_id}/illustrated-intro"
_GONE = {"effect_groups_disabled", "effect_group_missing", "not_found"}

_Phrase = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]
_Words = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ShotBody(_Body):
    media_id: Id
    source_s: Seconds
    zoom: Annotated[float, Field(ge=1, le=10)] = 1.0
    center_x: Share = 0.5
    center_y: Share = 0.5


class LookBody(_Body):
    source_object: _Phrase
    texture: _Phrase
    medium: _Phrase
    destination: _Phrase


class QuoteBody(_Body):
    placement: Literal["insert", "cover"]
    start: ShotBody
    look: LookBody

    def asked(self) -> dict[str, Any]:
        return {
            "placement": self.placement,
            "start": intro.Shot(**self.start.model_dump()),
            "look": intro.Look(**self.look.model_dump()),
        }


class OrderBody(QuoteBody):
    version: Annotated[int, Field(ge=1)]
    attempt: Annotated[int, Field(ge=0)]
    approved_digest: Annotated[str, Field(min_length=1, max_length=200)]


class WordsBody(_Body):
    title: _Words
    subtitle: _Words | None = None


class PlaceBody(_Body):
    take_id: uuid.UUID
    placement: Literal["insert", "cover"]
    locale: Locale | None = None
    words: Annotated[dict[Locale, WordsBody], Field(max_length=8)] | None = None
    sound_effect_id: Id | None = None


class IdeasBody(_Body):
    """``wish`` is the creator's own prompt. Empty leaves it to Kria."""

    wish: str = Field(default="", max_length=1000)
    another: bool = False


class MakeBody(_Body):
    tap: uuid.UUID
    estimate_usd: Annotated[str, Field(min_length=1, max_length=20)]


class LocaleBody(_Body):
    locale: Locale


class QuoteOut(BaseModel):
    version: int
    attempt: int
    seconds: int
    estimate_usd: float
    approved_digest: str
    take_id: uuid.UUID | None


class TakeOut(BaseModel):
    take_id: uuid.UUID
    state: Literal["making", "ready", "failed"]


class IdeaOut(BaseModel):
    id: str
    name: str
    line: str
    # The words over the opening. They can be changed for free afterwards.
    title: str
    subtitle: str
    start: ShotBody
    seconds: int
    estimate_usd: str


class IdeasOut(BaseModel):
    code: str
    message: str
    ideas: list[IdeaOut]


class MadeOut(TakeOut):
    placement: Literal["insert", "cover"]
    locale: str
    words: dict[str, WordsBody]


class IntroOut(BaseModel):
    group_id: str
    placement: Literal["insert", "cover"]
    take_id: str | None
    locale: str | None
    locales: list[str]
    ends_on_opening: bool


class IntroAnswer(BaseModel):
    intro: IntroOut | None
    # False: this app or this server cannot make one, so the phone does not offer it.
    can_make: bool


def _answer(db: Session, user_id: uuid.UUID, item_id: uuid.UUID) -> dict[str, Any]:
    return {"intro": intro.read(db, user_id, item_id), "can_make": intro.can_make(user_id)}


async def _run(
    user: CurrentUser,
    item_id: uuid.UUID,
    native_client: bool,
    client_protocol: int | None,
    act: Callable[[Session], Any],
) -> Any:
    _native(native_client, client_protocol)

    def run() -> Any:
        with sync_session() as db:
            try:
                if (answer := act(db)) == BUSY:
                    raise GroupRefused(BUSY)
                return answer
            except (ChildRefused, GroupRefused, PlacementRefused) as exc:
                code = exc.code
            db.rollback()
            with reply_language_for(cutaway_routes._language(db, user.id, item_id)):
                status = 404 if code in _GONE else 426 if code == "unsupported_client" else 409
                detail = {"code": code, "message": intro.refusal(code) or _message(code)}
                raise HTTPException(status, detail)

    return await run_in_threadpool(run)


@router.get(_PATH)
async def read_intro(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IntroAnswer:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: _answer(db, user.id, item_id),
    )


@router.post(f"{_PATH}/ideas")
async def intro_ideas(
    item_id: uuid.UUID,
    body: IdeasBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IdeasOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: suggested.ideas(db, user.id, item_id, wish=body.wish, another=body.another),
    )


@router.post(f"{_PATH}/ideas/{{idea_id}}/make")
async def make_intro_idea(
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
        lambda db: suggested.make_idea(
            db,
            user.id,
            item_id,
            str(idea_id),
            tap=str(body.tap),
            estimate_usd=body.estimate_usd,
        ),
    )


@router.post(f"{_PATH}/quote")
async def quote_intro(
    item_id: uuid.UUID,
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
        lambda db: vars(intro.quote(db, user.id, item_id, **body.asked())),
    )


@router.post(f"{_PATH}/takes")
async def order_intro(
    item_id: uuid.UUID,
    body: OrderBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TakeOut:
    def act(db: Session) -> dict[str, Any]:
        take_id = intro.order(
            db,
            user.id,
            item_id,
            **body.asked(),
            version=body.version,
            attempt=body.attempt,
            approved_digest=body.approved_digest,
        )
        return {"take_id": take_id, "state": intro.take_state(db, user.id, item_id, take_id)}

    return await _run(user, item_id, native_client, client_protocol, act)


@router.get(f"{_PATH}/takes/{{take_id}}")
async def read_intro_take(
    item_id: uuid.UUID,
    take_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> TakeOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: {
            "take_id": take_id,
            "state": intro.take_state(db, user.id, item_id, take_id),
        },
    )


@router.post(_PATH)
async def place_intro(
    item_id: uuid.UUID,
    body: PlaceBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IntroAnswer:
    def act(db: Session) -> Any:
        placed = intro.place(
            db,
            user.id,
            item_id,
            take_id=body.take_id,
            placement=body.placement,
            words={k: v.model_dump(exclude_none=True) for k, v in (body.words or {}).items()},
            locale=body.locale,
            sound_effect_id=body.sound_effect_id,
        )
        return BUSY if placed == BUSY else _answer(db, user.id, item_id)

    return await _run(user, item_id, native_client, client_protocol, act)


@router.post(f"{_PATH}/locale")
async def switch_intro_locale(
    item_id: uuid.UUID,
    body: LocaleBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IntroAnswer:
    def act(db: Session) -> Any:
        switched = intro.switch_locale(db, user.id, item_id, locale=body.locale)
        return BUSY if switched == BUSY else _answer(db, user.id, item_id)

    return await _run(user, item_id, native_client, client_protocol, act)


@router.delete(_PATH)
async def remove_intro(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> IntroAnswer:
    def act(db: Session) -> Any:
        return intro.remove(db, user.id, item_id) or _answer(db, user.id, item_id)

    return await _run(user, item_id, native_client, client_protocol, act)
