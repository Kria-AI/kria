"""Ask for any picture change from chat (docs/pipelines/visual-asks.md).

The copilot reads the creator's message. Where asks are open (``view``) it may answer with
``request_visual {kind, slot_index, request, prompt}``. The model decides what she asked for, on
which clip and how to say it to the picture model; nothing here reads her words.

It travels with the clip offers of `cutaway_chat` (the plan's ``cutaway_actions``, their task and
their redrive). ``check`` keeps the asks whose clip can take one and says so in the chat's language.
After the commit ``start`` stores the ask and posts one ``visual_offer`` event. Nothing here pays.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.kria.reply_language import say
from app.kria.text_trim import trim_at_word
from app.models import CreationThread, Job
from app.services import visual_asks

log = structlog.get_logger()

EVENT_TYPE = "visual_offer"


class AskVisual(BaseModel):
    """One ask, as `visual_asks.record` stores it."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["visual"]
    offer_id: uuid.UUID
    cutaway_id: None = None
    ask: dict[str, Any]


def visible_events(rows: list[Any]) -> list[Any]:
    """Hide ``visual_offer`` from an app that cannot draw its card."""
    from app.services.client_protocol import (  # noqa: PLC0415
        CLIP_EDITS_FEATURE,
        current_client_features,
    )

    if CLIP_EDITS_FEATURE in current_client_features():
        return rows
    return [row for row in rows if row.event_type != EVENT_TYPE]


async def view(
    db: AsyncSession,
    *,
    thread: CreationThread,
    item_id: uuid.UUID,
    job: Job,
    variant: dict[str, Any],
) -> dict[str, Any] | None:
    """The ``visual_asks`` section of the copilot's snapshot, or None while asks are closed."""
    from app.kria.cutaway_chat import sending_build  # noqa: PLC0415
    from app.services.scene_host import scene_host  # noqa: PLC0415

    owner_id = thread.creator_id
    if not visual_asks.enabled_for(owner_id):
        return None
    _, features = await sending_build(db)
    if not visual_asks.available(owner_id, features):
        return None
    if scene_host(variant, job) != "montage":
        return None
    kept = ((thread.state or {}).get(visual_asks.STATE_KEY) or {}).values()
    return {
        "asked": [
            {key: ask.get(key) for key in ("kind", "request", "slot_id")}
            for ask in kept
            if ask.get("item_id") == str(item_id)
        ][-8:]
    }


def _check_sync(
    owner_id: uuid.UUID, item_id: uuid.UUID, slot_id: str, kind: visual_asks.Kind
) -> visual_asks.Seat:
    from app.database import sync_session  # noqa: PLC0415

    with sync_session() as db:
        return visual_asks.check(db, owner_id, item_id, slot_id, kind)


def _sentence(kind: str, place: visual_asks.Seat) -> str:
    told = (
        say(
            en="I can make that change on the clip. The price is on the card, and nothing is made "
            "until you tap Make it.",
            tr="Bu değişikliği klipte yapabilirim. Fiyatı kartta yazıyor, sen Oluştur'a dokunana "
            "kadar hiçbir şey yapılmaz.",
        )
        if kind == "change_clip"
        else say(
            en="I can make a new clip for that. The price is on the card, and nothing is made "
            "until you tap Make it.",
            tr="Bunun için yeni bir klip yapabilirim. Fiyatı kartta yazıyor, sen Oluştur'a "
            "dokunana kadar hiçbir şey yapılmaz.",
        )
    )
    if visual_asks.covers(place) >= place.length_s - 0.1:
        return told
    first = say(
        en="It covers the first {seconds} seconds of the clip.",
        tr="Klibin ilk {seconds} saniyesini kaplar.",
        seconds=str(round(visual_asks.covers(place))),
    )
    return f"{told} {first}"


async def check(
    *,
    turn_id: str,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    asks: list[dict[str, Any]],
    snapshot: dict[str, Any],
) -> tuple[list[AskVisual], list[str]]:
    """The asks this turn starts and what it says. One per clip."""
    slots = snapshot.get("slots") or []
    actions: list[AskVisual] = []
    sentences: list[str] = []
    seen: set[str] = set()
    for index, ask in enumerate(asks):
        slot_id = str(slots[ask["slot_index"]].get("slot_id") or "")
        if slot_id in seen:
            continue
        seen.add(slot_id)
        try:
            place = await asyncio.to_thread(_check_sync, owner_id, item_id, slot_id, ask["kind"])
        except visual_asks.AskRefused as exc:
            sentences.append(visual_asks.message(exc.code))
            continue
        ask_id = uuid.uuid5(uuid.UUID(turn_id), f"visual:{index}")
        actions.append(
            AskVisual(
                kind="visual",
                offer_id=ask_id,
                ask=visual_asks.record(
                    ask_id,
                    item_id,
                    ask["kind"],
                    trim_at_word(ask["request"], visual_asks.MAX_REQUEST_CHARS),
                    ask["prompt"],
                    place,
                ),
            )
        )
        sentences.append(_sentence(ask["kind"], place))
    return actions, list(dict.fromkeys(sentences))


async def start(
    db: AsyncSession, thread_id: uuid.UUID, owner_id: uuid.UUID, action: AskVisual
) -> str:
    """The stored ask and its card, together or not at all (row 13)."""
    from app.kria import cutaway_chat  # noqa: PLC0415
    from app.kria.runtime import _append_event  # noqa: PLC0415

    thread = await cutaway_chat._locked(db, thread_id, owner_id)
    if thread is None:
        return "gone"
    started = [str(item) for item in ((thread.state or {}).get(cutaway_chat.STARTED_KEY) or [])]
    if str(action.offer_id) in started:
        await db.rollback()
        return "exists"
    thread.state = {
        **visual_asks.with_record(thread.state, action.ask),
        cutaway_chat.STARTED_KEY: cutaway_chat._trim_started([*started, str(action.offer_id)]),
    }
    await _append_event(
        db,
        thread,
        role="assistant",
        event_type=EVENT_TYPE,
        content=None,
        payload={"v": 1, "item_id": action.ask["item_id"], "ask_id": str(action.offer_id)},
        client_event_id=f"{EVENT_TYPE}:{action.offer_id}",
    )
    await db.commit()
    return "offered"
