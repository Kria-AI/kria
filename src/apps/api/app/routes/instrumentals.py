"""Generated instrumentals under original audio (KRI-1825). Dark until the flag is on."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.agents._runtime import RunContext
from app.auth import CurrentUser, KriaClientProtocol, NativeClient
from app.database import sync_session
from app.kria.reply_language import say
from app.routes.generated_media import _native
from app.services import instrumentals
from app.services.instrumentals import InstrumentalRefused

router = APIRouter()


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuoteBody(_Body):
    picture_duration_s: float = Field(gt=0, le=600)
    locked_cuts_s: list[float] = Field(default_factory=list, max_length=100)
    prompt: str | None = Field(default=None, max_length=4000)


class ApproveBody(QuoteBody):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class EditBody(_Body):
    volume: float | None = Field(default=None, ge=0, le=2)
    mute: bool | None = None
    trim_start_s: float | None = Field(default=None, ge=0)
    trim_end_s: float | None = Field(default=None, gt=0)
    slip_s: float | None = None
    fade_in_s: float | None = Field(default=None, ge=0, le=10)
    fade_out_s: float | None = Field(default=None, ge=0, le=10)
    speech_duck_gain: float | None = Field(default=None, gt=0, le=1)
    speech_windows: list[tuple[float, float]] | None = None


class ReplaceBody(_Body):
    take_id: uuid.UUID


class CompositionBody(ApproveBody):
    prompt: str = Field(min_length=1, max_length=4000)


class QuoteOut(BaseModel):
    digest: str
    approved_digest: str
    estimate_usd: str
    price_version: str
    price_known: Literal[True]
    picture_duration_s: float
    locked_cuts_s: list[float]
    payload: dict[str, Any]


_REASONED = {
    ("unavailable", "not_invited"): lambda: say(
        en="Instrumentals are not open for your account yet.",
        tr="Enstrümantal müzik hesabın için henüz açık değil.",
    ),
    ("unavailable", "effect_off"): lambda: say(
        en="Kria cannot make an instrumental right now.",
        tr="Kria şu anda enstrümantal müzik hazırlayamıyor.",
    ),
    ("budget_unavailable", "daily_limit"): lambda: say(
        en="You made all the music you can today. Try again tomorrow.",
        tr="Bugün yapabileceğin tüm müzikleri yaptın. Yarın yeniden dene.",
    ),
}


def _message(code: str, reason: str | None = None) -> str:
    if told := _REASONED.get((code, reason)):
        return told()
    return {
        "unavailable": "Kria cannot make an instrumental right now.",
        "not_found": "This instrumental is gone.",
        "timing_unknown": "Finish the picture timing before generating music.",
        "unpriced": "This request has no known price, so it cannot be offered.",
        "over_request_ceiling": "This request costs more than one job may.",
        "quote_changed": "The edit has changed. Check the quote and try again.",
        "take_unavailable": "This version cannot be used.",
        "unsupported_edit": "That change is not available for this instrumental.",
        "locked_cuts_moved": "Replacing the song must not move locked cuts.",
        "nothing_to_undo": "There is nothing to undo.",
        "composition_unchanged": "That is the same composition.",
        "budget_unavailable": "Kria cannot make an instrumental right now.",
        "digest_mismatch": "The approval does not match this request.",
        "take_conflict": "This take was approved for another request.",
    }.get(code, "The instrumental could not be updated.")


async def _run(
    user: CurrentUser,
    native_client: bool,
    protocol: int | None,
    action: Callable,
    *,
    buys: bool = False,
):
    """``buys``: the route asks fal for a price or a take, so the effect list gates it too."""
    _native(native_client, protocol)
    gate = instrumentals.unavailable_reason if buys else instrumentals.closed_reason

    def run():
        with sync_session() as db:
            try:
                if missing := gate(user.id):
                    raise InstrumentalRefused("unavailable", missing)
                return action(db)
            except InstrumentalRefused as exc:
                status = 404 if exc.code in {"not_found", "unavailable"} else 409
                if exc.code == "unpriced":
                    status = 422
                told = {"code": exc.code, "message": _message(exc.code, exc.reason)}
                if exc.reason:  # KRI-1834: only when a gate or limit said why
                    told["reason"] = exc.reason
                raise HTTPException(status, told) from None
            except ValueError as exc:
                if "not found" not in str(exc).lower():
                    raise
                raise HTTPException(
                    404, {"code": "not_found", "message": _message("not_found")}
                ) from None

    return await run_in_threadpool(run)


@router.post("/{item_id}/instrumental/quote")
async def quote_instrumental(
    item_id: uuid.UUID,
    body: QuoteBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> QuoteOut:
    offer = await _run(
        user,
        native_client,
        client_protocol,
        lambda db: instrumentals.quote_instrumental(
            db,
            user.id,
            item_id,
            picture_duration_s=body.picture_duration_s,
            locked_cuts_s=body.locked_cuts_s,
            prompt=body.prompt,
        ),
        buys=True,
    )
    if not offer.price_known or not offer.estimate_usd or float(offer.estimate_usd) <= 0:
        raise HTTPException(422, {"code": "unpriced", "message": _message("unpriced")})
    return QuoteOut(
        digest=offer.digest,
        approved_digest=offer.approved_digest,
        estimate_usd=offer.estimate_usd,
        price_version=offer.price_version,
        price_known=True,
        picture_duration_s=offer.picture_duration_s,
        locked_cuts_s=offer.locked_cuts_s,
        payload=offer.payload,
    )


@router.post("/{item_id}/instrumental")
async def make_instrumental(
    item_id: uuid.UUID,
    body: ApproveBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> dict[str, Any]:
    ctx = RunContext(creator_id=str(user.id), usage_purpose="customer")
    return await _run(
        user,
        native_client,
        client_protocol,
        lambda db: instrumentals.approve_instrumental(
            db,
            user.id,
            item_id,
            digest=body.digest,
            picture_duration_s=body.picture_duration_s,
            locked_cuts_s=body.locked_cuts_s,
            prompt=body.prompt,
            ctx=ctx,
        ),
        buys=True,
    )


@router.get("/{item_id}/instrumental")
async def read_instrumental(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> dict[str, Any]:
    payload = await _run(
        user,
        native_client,
        client_protocol,
        lambda db: instrumentals.read_instrumental(db, user.id, item_id),
    )
    if payload.get("estimate_usd") in {None, "0", "0.0", "0.00"} and payload.get("price_known"):
        raise HTTPException(422, {"code": "unpriced", "message": _message("unpriced")})
    if payload.get("estimate_usd") in {"0", "0.0"}:
        payload["estimate_usd"] = None
        payload["price_known"] = False
    return payload


@router.post("/{item_id}/instrumental/edit")
async def edit_instrumental(
    item_id: uuid.UUID,
    body: EditBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> dict[str, Any]:
    changes = {key: value for key, value in body.model_dump().items() if value is not None}
    return await _run(
        user,
        native_client,
        client_protocol,
        lambda db: instrumentals.edit_mix(db, user.id, item_id, changes=changes),
    )


@router.post("/{item_id}/instrumental/composition")
async def change_composition(
    item_id: uuid.UUID,
    body: CompositionBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> dict[str, Any]:
    ctx = RunContext(creator_id=str(user.id), usage_purpose="customer")
    return await _run(
        user,
        native_client,
        client_protocol,
        lambda db: instrumentals.request_new_composition(
            db,
            user.id,
            item_id,
            digest=body.digest,
            picture_duration_s=body.picture_duration_s,
            prompt=body.prompt,
            locked_cuts_s=body.locked_cuts_s,
            ctx=ctx,
        ),
        buys=True,
    )


@router.post("/{item_id}/instrumental/replace")
async def replace_instrumental(
    item_id: uuid.UUID,
    body: ReplaceBody,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> dict[str, Any]:
    return await _run(
        user,
        native_client,
        client_protocol,
        lambda db: instrumentals.replace_take(db, user.id, item_id, body.take_id),
    )


@router.post("/{item_id}/instrumental/undo")
async def undo_instrumental(
    item_id: uuid.UUID,
    user: CurrentUser,
    native_client: NativeClient = False,
    client_protocol: KriaClientProtocol = None,
) -> dict[str, Any]:
    return await _run(
        user,
        native_client,
        client_protocol,
        lambda db: instrumentals.undo_change(db, user.id, item_id),
    )
