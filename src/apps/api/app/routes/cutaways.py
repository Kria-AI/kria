"""Generated clips over the creator's words, iPhone app only (KRI-1817). The wire contract is in
docs/pipelines/generated-scenes.md, "Generated cutaways"."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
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

router = APIRouter()
_T = TypeVar("_T")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


SaidAt = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class QuoteBody(_Body):
    quote: str | None = Field(default=None, min_length=1, max_length=300)
    said_at_s: SaidAt | None = None
    cutaway_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one(self) -> QuoteBody:
        if (self.quote is None) == (self.cutaway_id is None):
            raise ValueError("Send the words or the cutaway")
        if self.said_at_s is not None and self.quote is None:
            raise ValueError("A cutaway has its place already")
        return self


class TakeBody(_Body):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class MakeBody(TakeBody):
    quote: str = Field(min_length=1, max_length=300)
    said_at_s: SaidAt | None = None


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


def _message(code: str) -> str:
    return {
        "unavailable": lambda: say(
            en="Kria cannot make clips right now. Try again later.",
            tr="Kria şu anda klip hazırlayamıyor. Daha sonra yeniden dene.",
        ),
        "not_found": lambda: say(
            en="This clip is gone. Pick the words again.",
            tr="Bu klip artık yok. Sözleri yeniden seç.",
        ),
        "not_editable": lambda: say(
            en="A clip covers words you say. Make a video with your voice first.",
            tr="Klip, söylediğin sözlerin üstüne gelir. Önce sesinin olduğu bir video yap.",
        ),
        "quote_not_found": lambda: say(
            en="The video does not say these words. Pick words it says.",
            tr="Videoda bu sözler geçmiyor. Videoda geçen sözleri seç.",
        ),
        "no_room": lambda: say(
            en="Another card is too close. Move it, then try again.",
            tr="Başka bir kart çok yakın. Onu taşıyıp yeniden dene.",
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
        take["message"] = _message(take["code"]) if take["code"] else None
    return cutaway


async def _run(
    user: CurrentUser,
    item_id: uuid.UUID,
    native_client: bool,
    client_protocol: int | None,
    action: Callable[[Session], _T],
) -> _T:
    _native(native_client, client_protocol)

    def run() -> _T:
        with sync_session() as db:
            refused, consent = None, None
            try:
                if not cutaways.available(user.id):
                    raise CutawayRefused("unavailable")
                answer = action(db)
            except CutawayRefused as exc:
                refused = exc.code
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
                    raise HTTPException(status, {"code": refused, "message": _message(refused)})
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
        ),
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
    )


@router.post("/{item_id}/cutaways/{cutaway_id}/poll")
async def poll_cutaway(
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.poll_cutaway(db, user.id, item_id, cutaway_id),
    )


@router.post("/{item_id}/cutaways/{cutaway_id}/takes/{take_id}/choose")
async def choose_take(
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    take_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.choose_take(db, user.id, item_id, cutaway_id, take_id),
    )


@router.post("/{item_id}/cutaways/{cutaway_id}/changes/{change_id}/undo")
async def undo_change(
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    change_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> CutawayOut:
    return await _run(
        user,
        item_id,
        native_client,
        client_protocol,
        lambda db: cutaways.undo_change(db, user.id, item_id, cutaway_id, change_id),
    )
