"""Generated clips over the creator's words, iPhone app only (KRI-1817). The wire contract is in
docs/pipelines/generated-scenes.md, "Generated cutaways"."""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.database import sync_session
from app.kria.reply_language import reply_language_for, say, thread_reply_language
from app.models import CreationThread
from app.routes.generated_media import _native
from app.services import cutaways
from app.services.cutaways import CutawayRefused
from app.services.generated_media_consent import CONSENT_REQUIRED_CODE


class _Route(APIRoute):
    """A 422 that does not repeat what was sent: an answer cannot hold NaN or half a surrogate."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def without_input(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as exc:
                told = [{k: v for k, v in e.items() if k != "input"} for e in exc.errors()]
                raise RequestValidationError(told) from None

        return without_input


router = APIRouter(route_class=_Route)
_T = TypeVar("_T")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _printable(quote: str) -> str:
    if any(unicodedata.category(c) == "Cc" and not c.isspace() for c in quote):
        raise ValueError("The words hold a control character")
    return quote


Quote = Annotated[str, Field(min_length=1, max_length=300), AfterValidator(_printable)]
SaidAt = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class QuoteBody(_Body):
    """The words and their second, or a cutaway she has. With the words, ``cutaway_id`` is the
    card's own id (KRI-1826): the card buys only the clip it names."""

    quote: Quote | None = None
    said_at_s: SaidAt | None = None
    cutaway_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one(self) -> QuoteBody:
        if self.quote is None and self.cutaway_id is None:
            raise ValueError("Send the words or the cutaway")
        if self.said_at_s is not None and self.quote is None:
            raise ValueError("A cutaway has its place already")
        return self


class TakeBody(_Body):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class MakeBody(TakeBody):
    quote: Quote
    said_at_s: SaidAt | None = None
    cutaway_id: uuid.UUID | None = None  # the card's own id, as in `QuoteBody`


class MoveBody(_Body):
    """Where the phone shows the version this move takes off the card (KRI-1888): kept for when she
    comes back to it. An older app sends nothing, and the draft's own trim is kept."""

    left_take_id: uuid.UUID | None = None
    left_trim_s: SaidAt | None = None

    @model_validator(mode="after")
    def _both(self) -> MoveBody:
        if (self.left_take_id is None) != (self.left_trim_s is None):
            raise ValueError("Send the version and where it starts, or neither")
        return self


def _left(body: MoveBody | None) -> cutaways.Left | None:
    if body is None or body.left_take_id is None or body.left_trim_s is None:
        return None
    return cutaways.Left(body.left_take_id, body.left_trim_s)


class QuoteOut(BaseModel):
    cutaway_id: uuid.UUID
    quote: str
    said_at_s: float
    digest: str
    start_s: float
    length_s: float


class TakeOut(BaseModel):
    take_id: uuid.UUID
    state: Literal["making", "ready", "failed", "unknown"]
    can_choose: bool
    asset_id: uuid.UUID | None
    code: str | None
    reason: str | None = None  # KRI-1834: which limit, for a `budget_unavailable` take
    message: str | None
    created_at: datetime


class CutawayOut(BaseModel):
    cutaway: Literal[True]
    cutaway_id: uuid.UUID
    quote: str
    pending: bool
    needs_review: bool
    active_take_id: uuid.UUID | None
    card_id: str | None
    start_s: float | None
    end_s: float | None
    undo_change_id: uuid.UUID | None
    takes: list[TakeOut]


class CutawaysOut(BaseModel):
    cutaways: list[CutawayOut]


_REASONED = {
    ("unavailable", "not_invited"): lambda: say(
        en="Clips are not open for your account yet.",
        tr="Klipler hesabın için henüz açık değil.",
    ),
    ("unavailable", "needs_scenes"): lambda: say(
        en="Clips are not open for your account yet.",
        tr="Klipler hesabın için henüz açık değil.",
    ),
    ("unavailable", "effect_off"): lambda: say(
        en="Kria cannot make this kind of clip right now.",
        tr="Kria şu anda bu tür bir klip hazırlayamıyor.",
    ),
    ("budget_unavailable", "daily_limit"): lambda: say(
        en="You made all the clips you can today. Try again tomorrow.",
        tr="Bugün yapabileceğin tüm klipleri yaptın. Yarın yeniden dene.",
    ),
}


def _message(code: str, reason: str | None = None) -> str:
    """The sentence for ``code``, or for its ``reason`` when that says more (KRI-1834)."""
    if told := _REASONED.get((code, reason)):
        return told()
    return {
        "unavailable": lambda: say(
            en="Kria cannot make clips right now. Try again later.",
            tr="Kria şu anda klip hazırlayamıyor. Daha sonra yeniden dene.",
        ),
        "not_found": lambda: say(
            en="This clip is gone. Pick the words again.",
            tr="Bu klip artık yok. Sözleri yeniden seç.",
        ),
        "project_archived": lambda: say(
            en="This project is archived, so you cannot add or change clips. "
            "Create a new project to make clips.",
            tr="Bu proje arşivlendi, bu yüzden klip ekleyemez ya da değiştiremezsin. "
            "Klip yapmak için yeni bir proje oluştur.",
        ),
        "no_video": lambda: say(
            en="The video is not ready yet. Finish making it, then try again.",
            tr="Video henüz hazır değil. Önce videoyu tamamla, sonra yeniden dene.",
        ),
        "not_editable": lambda: say(
            en="Clips do not work on this video. Make a new Talk to camera video to use them.",
            tr="Klipler bu videoda çalışmıyor. Onları kullanmak için yeni bir Konuşmalı video yap.",
        ),
        "words_unavailable": lambda: say(
            en="Kria does not have the words of this video. "
            "Make a new Voiceover video to add clips.",
            tr="Kria'da bu videonun sözleri yok. "
            "Klip eklemek için yeni bir Seslendirme videosu yap.",
        ),
        "talking_words_unavailable": lambda: say(
            en="Kria does not have the words of this video, so clips do not work on it.",
            tr="Kria'da bu videonun sözleri yok, bu yüzden klipler bu videoda çalışmıyor.",
        ),
        "quote_not_found": lambda: say(
            en="The video does not say these words. Pick words it says.",
            tr="Videoda bu sözler geçmiyor. Videoda geçen sözleri seç.",
        ),
        "no_room": lambda: say(
            en="Another card, scene or clip is too close. "
            "Move it, take it out, or pick other words.",
            tr="Başka bir kart, sahne ya da klip çok yakın. "
            "Onu taşı, çıkar ya da başka sözler seç.",
        ),
        "punchline_too_short": lambda: say(
            en="You speak again too soon after these words for a joke clip. "
            "Pick words with a pause after them.",
            tr="Bu sözlerden hemen sonra yeniden konuşuyorsun, şaka klibine yer yok. "
            "Ardından bir duraklama olan sözleri seç.",
        ),
        "joke_not_written": lambda: say(
            en="Kria has no idea for this joke yet. Ask for it in chat again.",
            tr="Kria'nın bu şaka için henüz bir fikri yok. Sohbette yeniden iste.",
        ),
        "joke_out_of_place": lambda: say(
            en="The joke no longer starts right after its words. "
            "Move it there, or ask for it in chat again.",
            tr="Şaka artık sözlerinin hemen ardından başlamıyor. "
            "Onu oraya taşı ya da sohbette yeniden iste.",
        ),
        "video_ends": lambda: say(
            en="These words are too close to the end. Pick earlier words.",
            tr="Bu sözler sona çok yakın. Daha önce geçen sözleri seç.",
        ),
        "card_too_short": lambda: say(
            en="This clip is too short on the video. Make it longer, then try again.",
            tr="Bu klip videoda çok kısa kalıyor. Onu uzatıp yeniden dene.",
        ),
        "quote_changed": lambda: say(
            en="The edit has changed. Check the words and try again.",
            tr="Video değişti. Sözleri kontrol edip yeniden dene.",
        ),
        "take_in_progress": lambda: say(
            en="A clip is already being made here. Try again when it is ready.",
            tr="Burada zaten bir klip hazırlanıyor. Hazır olunca yeniden dene.",
        ),
        "visuals_full": lambda: say(
            en="Your Visuals are full. Remove one, then try again.",
            tr="Görsellerin dolu. Birini silip yeniden dene.",
        ),
        "take_unavailable": lambda: say(
            en="This version cannot be used. Pick or make another one.",
            tr="Bu sürüm kullanılamıyor. Başka bir sürüm seç ya da yenisini yap.",
        ),
        "change_not_current": lambda: say(
            en="The clip has changed since then. Open it again, then undo.",
            tr="Klip o zamandan beri değişti. Yeniden açıp geri al.",
        ),
        "busy": lambda: say(
            en="Kria is working on this edit. Try again in a moment.",
            tr="Kria bu video üzerinde çalışıyor. Birazdan yeniden dene.",
        ),
        "placement_refused": lambda: say(
            en="The clip does not fit here. Check the cards around it, then try again.",
            tr="Klip buraya sığmıyor. Çevresindeki kartlara bakıp yeniden dene.",
        ),
        "storage_failed": lambda: say(
            en="The clip is made but could not be saved. Try again.",
            tr="Klip hazır ama kaydedilemedi. Yeniden dene.",
        ),
        "budget_unavailable": lambda: say(
            en="Kria cannot make clips right now. Try again later.",
            tr="Kria şu anda klip hazırlayamıyor. Daha sonra yeniden dene.",
        ),
        "consent_required": lambda: say(
            en="Allow generated media to make clips.",
            tr="Klip hazırlamak için oluşturulan medyaya izin ver.",
        ),
        "clip_failed": lambda: say(
            en="The clip could not be made. Try another version.",
            tr="Klip hazırlanamadı. Başka bir sürüm dene.",
        ),
        "take_removed": lambda: say(
            en="You removed this version from Visuals. Pick or make another one.",
            tr="Bu sürümü Görseller'den sildin. Başka bir sürüm seç ya da yenisini yap.",
        ),
        "outcome_unknown": lambda: say(
            en="This version is late. It may still arrive, or you can make another one.",
            tr="Bu sürüm gecikti. Yine de gelebilir. İstersen yenisini yap.",
        ),
        "clip_lost": lambda: say(
            en="This version did not go through. Make another one.",
            tr="Bu sürüm hazırlanamadı. Yenisini yap.",
        ),
    }[code]()


def _language(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> str | None:
    thread = db.scalar(
        select(CreationThread)
        .where(
            CreationThread.creator_id == owner_id,
            CreationThread.active_plan_item_id == item_id,
        )
        .order_by(CreationThread.updated_at.desc())
        .limit(1)
    )
    return thread_reply_language(thread)


def _told(cutaway: dict[str, Any]) -> dict[str, Any]:
    for take in cutaway["takes"]:
        take["message"] = _message(take["code"], take.get("reason")) if take["code"] else None
    return cutaway


async def _run(
    user: CurrentUser,
    item_id: uuid.UUID,
    native_client: bool,
    client_protocol: int | None,
    action: Callable[[Session], _T],
    *,
    buys: bool = False,
) -> _T:
    """``buys``: the route asks fal for a price or a take, so the effect list gates it too."""
    _native(native_client, client_protocol)
    gate = cutaways.unavailable_reason if buys else cutaways.closed_reason
    if not cutaways.build_ok(client_protocol):
        raise HTTPException(426, "Update Kria to continue")

    def run() -> _T:
        with sync_session() as db:
            refused, reason, consent = None, None, None
            try:
                if missing := gate(user.id):
                    raise CutawayRefused("unavailable", missing)
                answer = action(db)
            except CutawayRefused as exc:
                refused, reason = exc.code, exc.reason
            except HTTPException as exc:
                if exc.detail != {"code": CONSENT_REQUIRED_CODE}:
                    raise
                refused, consent = "consent_required", exc
            except ValueError as exc:  # `owned_item`
                if "not found" not in str(exc).lower():
                    raise
                refused = "not_found"
            db.rollback()
            with reply_language_for(_language(db, user.id, item_id)):
                if consent is not None:
                    detail = {**consent.detail, "message": _message(refused)}
                    raise HTTPException(consent.status_code, detail)
                if refused is not None:
                    status = 404 if refused in ("not_found", "unavailable") else 409
                    told = {"code": refused, "message": _message(refused, reason)}
                    if reason:  # KRI-1834: only when a gate or limit said why
                        told["reason"] = reason
                    raise HTTPException(status, told)
                if isinstance(answer, dict):
                    _told(answer)
                elif isinstance(answer, list):
                    answer = [_told(cutaway) for cutaway in answer]
                return answer

    return await run_in_threadpool(run)


@router.get("/{item_id}/cutaways")
async def list_cutaways(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> CutawaysOut:
    listed = await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.list_cutaways(db, user.id, item_id),
    )
    return CutawaysOut(cutaways=listed)


@router.post("/{item_id}/cutaways/quote")
async def quote_cutaway(
    item_id: uuid.UUID,
    body: QuoteBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> QuoteOut:
    offer = await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.quote_cutaway(
            db,
            user.id,
            item_id,
            quote=body.quote,
            said_at_s=body.said_at_s,
            cutaway_id=body.cutaway_id,
        ),
        buys=True,
    )
    return QuoteOut.model_validate(offer, from_attributes=True)


@router.post("/{item_id}/cutaways")
async def make_cutaway(
    item_id: uuid.UUID,
    body: MakeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.approve_take(
            db,
            user.id,
            item_id,
            digest=body.digest,
            quote=body.quote,
            said_at_s=body.said_at_s,
            cutaway_id=body.cutaway_id,
        ),
        buys=True,
    )


@router.post("/{item_id}/cutaways/{cutaway_id}/takes")
async def try_another_take(
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    body: TakeBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.approve_take(
            db, user.id, item_id, digest=body.digest, cutaway_id=cutaway_id
        ),
        buys=True,
    )


@router.post("/{item_id}/cutaways/{cutaway_id}/poll")
async def poll_cutaway(
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
    body: MoveBody | None = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.poll_cutaway(db, user.id, item_id, cutaway_id, _left(body)),
    )


@router.post("/{item_id}/cutaways/{cutaway_id}/takes/{take_id}/choose")
async def choose_take(
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    take_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
    body: MoveBody | None = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.choose_take(db, user.id, item_id, cutaway_id, take_id, _left(body)),
    )


@router.post("/{item_id}/cutaways/{cutaway_id}/changes/{change_id}/undo")
async def undo_change(
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    change_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
    body: MoveBody | None = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.undo_change(db, user.id, item_id, cutaway_id, change_id, _left(body)),
    )
