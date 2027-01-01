"""Ask for any picture change from chat (docs/pipelines/visual-asks.md).

The copilot reads the creator's message. Where asks are open (``view``) it may answer with
``request_visual {kind, slot_index, request, prompt, from_s?, to_s?}``. The model decides what she
asked for, on which clip and how to say it to the picture model; nothing here reads her words.
``request_look {title, request, prompt, photo_id?}`` is the same for every shot at once
(`services/visual_looks.py`), and its card is one ``visual_look_offer`` event.
The kind ``add_graphic`` is made by Kria itself (`services/visual_graphics.py`): ``start`` also
starts making it, because nothing is bought.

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
from app.services import visual_asks, visual_graphics, visual_looks
from app.services.client_protocol import SPOKEN_CLIP_EDITS_FEATURE
from app.services.footage_changes import HOSTS

log = structlog.get_logger()

EVENT_TYPE = "visual_offer"
LOOK_EVENT_TYPE = "visual_look_offer"


class AskVisual(BaseModel):
    """One ask, as `visual_asks.record` stores it."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["visual"]
    offer_id: uuid.UUID
    cutaway_id: None = None
    ask: dict[str, Any]


class AskLook(BaseModel):
    """One look and its asks, as `visual_looks.draft` wrote them."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["visual_look"]
    offer_id: uuid.UUID
    cutaway_id: None = None
    look: dict[str, Any]
    asks: list[dict[str, Any]]


def visible_events(rows: list[Any]) -> list[Any]:
    """Hide the cards an app cannot draw."""
    from app.services.client_protocol import (  # noqa: PLC0415
        CLIP_EDITS_FEATURE,
        VISUAL_GRAPHICS_FEATURE,
        VISUAL_LOOKS_FEATURE,
        current_client_features,
    )

    needs = {EVENT_TYPE: CLIP_EDITS_FEATURE, LOOK_EVENT_TYPE: VISUAL_LOOKS_FEATURE}
    hidden = {kind for kind, name in needs.items() if name not in current_client_features()}
    if VISUAL_GRAPHICS_FEATURE not in current_client_features():
        rows = [
            row
            for row in rows
            if row.event_type != EVENT_TYPE or not visual_graphics.is_graphic(row.payload or {})
        ]
    return [row for row in rows if row.event_type not in hidden] if hidden else rows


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
    host = scene_host(variant, job)
    spoken = host in HOSTS and SPOKEN_CLIP_EDITS_FEATURE in features
    if host != "montage" and not spoken:
        return None
    section: dict[str, Any] = {
        # A new clip over speech is a cutaway there, and one clip can be the whole video.
        **({"kinds": ["change_clip"], "parts": True} if spoken else {}),
        "asked": [
            {key: ask.get(key) for key in ("kind", "request", "slot_id")}
            for ask in visual_asks.kept_asks(thread.state)
            if ask.get("item_id") == str(item_id) and not ask.get("look_id")
        ][-8:],
    }
    # Someone who speaks gets see-through scenes from the scene operations instead.
    if not spoken and visual_graphics.available(owner_id, features):
        section["graphics"] = True
    if visual_looks.available(owner_id, features):
        section["looks"] = {
            "photos": await db.run_sync(visual_looks.photos, owner_id, item_id),
            "asked": [
                {key: look.get(key) for key in ("title", "request")}
                for look in visual_looks.kept_looks(thread.state)
                if look["item_id"] == str(item_id)
            ][-4:],
        }
    return section


def _check_graphic(
    owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]
) -> tuple[visual_asks.Seat, str | None, float]:
    from app.database import sync_session  # noqa: PLC0415

    with sync_session() as db:
        return visual_graphics.check(db, owner_id, item_id, ask)


def _check_sync(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    slot_id: str,
    kind: visual_asks.Kind,
    part: tuple[float, float] | None,
) -> tuple[visual_asks.Seat, str | None]:
    from app.database import sync_session  # noqa: PLC0415

    with sync_session() as db:
        return visual_asks.check(db, owner_id, item_id, slot_id, kind, part)


def _sentence(kind: str, place: visual_asks.Seat) -> str:
    if kind == visual_graphics.KIND:
        return say(
            en="I'm making it now. It goes into your video when it's ready.",
            tr="Şimdi yapıyorum. Hazır olunca videona eklenir.",
        )
    told = (
        say(
            en="I can make that change on the clip. Nothing is made until you tap the card.",
            tr="Bu değişikliği klipte yapabilirim. Sen karta dokunana kadar hiçbir şey yapılmaz.",
        )
        if kind == "change_clip"
        else say(
            en="I can make a new clip for that. Nothing is made until you tap the card.",
            tr="Bunun için yeni bir klip yapabilirim. Sen karta dokunana kadar hiçbir şey "
            "yapılmaz.",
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
    """The asks this turn starts and what it says. One per clip, or per part of it."""
    slots = snapshot.get("slots") or []
    actions: list[AskVisual] = []
    sentences: list[str] = []
    seen: set[tuple[str, tuple[float, float] | None]] = set()
    for index, ask in enumerate(asks):
        slot_id = str(slots[ask["slot_index"]].get("slot_id") or "")
        graphic = ask["kind"] == visual_graphics.KIND
        part = (ask["from_s"], ask["to_s"]) if "from_s" in ask else None
        # Several graphics can play over one clip. A part of it has one AI version only.
        if (slot_id, part) in seen and not graphic:
            continue
        if not graphic:
            seen.add((slot_id, part))
        length_s = 0.0
        try:
            if graphic:
                place, still, length_s = await asyncio.to_thread(
                    _check_graphic, owner_id, item_id, {**ask, "slot_id": slot_id}
                )
            else:
                place, still = await asyncio.to_thread(
                    _check_sync, owner_id, item_id, slot_id, ask["kind"], part
                )
        except visual_asks.AskRefused as exc:
            sentences.append(visual_asks.message(exc.code))
            continue
        ask_id = uuid.uuid5(uuid.UUID(turn_id), f"visual:{index}")
        stored = visual_asks.record(
            ask_id,
            item_id,
            ask["kind"],
            trim_at_word(ask["request"], visual_asks.MAX_REQUEST_CHARS),
            ask["prompt"],
            place,
            still=still,
        )
        if graphic:
            stored = visual_graphics.record(stored, at_s=ask["at_s"], length_s=length_s)
        actions.append(AskVisual(kind="visual", offer_id=ask_id, ask=stored))
        sentences.append(_sentence(ask["kind"], place))
    return actions, list(dict.fromkeys(sentences))


def _look_sentence(found: visual_looks.Draft) -> str:
    shots = len(found.asks)
    if shots == found.of:
        told = say(
            en="I can give every shot this look. Nothing is made until you tap the card.",
            tr="Her çekime bu görünümü verebilirim. Sen karta dokunana kadar hiçbir şey yapılmaz.",
        )
    else:
        told = say(
            en="I can give {shots} of your {all} shots this look. Nothing is made until you tap "
            "the card.",
            tr="{all} çekimin {shots} tanesine bu görünümü verebilirim. Sen karta dokunana kadar "
            "hiçbir şey yapılmaz.",
            shots=str(shots),
            all=str(found.of),
        )
    if not found.partly:
        return told
    first = say(
        en="Shots longer than 5 seconds change for their first 5 seconds. Update Kria to change "
        "all of them.",
        tr="5 saniyeden uzun çekimlerin ilk 5 saniyesi değişir. Tamamı için Kria'yı güncelle.",
    )
    return f"{told} {first}"


async def check_look(
    *, turn_id: str, owner_id: uuid.UUID, item_id: uuid.UUID, ask: dict[str, Any]
) -> tuple[list[AskLook], list[str]]:
    """The look this turn starts and what it says. Only one in a turn."""
    look_id = uuid.uuid5(uuid.UUID(turn_id), "look")
    try:
        found = await asyncio.to_thread(
            visual_looks.draft,
            owner_id,
            item_id,
            look_id,
            title=ask["title"],
            request=trim_at_word(ask["request"], visual_asks.MAX_REQUEST_CHARS),
            prompt=ask["prompt"],
            photo_id=ask.get("photo_id"),
        )
    except visual_asks.AskRefused as exc:
        return [], [visual_asks.message(exc.code)]
    action = AskLook(kind="visual_look", offer_id=look_id, look=found.look, asks=found.asks)
    return [action], [_look_sentence(found)]


async def start(
    db: AsyncSession, thread_id: uuid.UUID, owner_id: uuid.UUID, action: AskVisual | AskLook
) -> str:
    """What is stored and its card, together or not at all (row 13)."""
    from app.kria import cutaway_chat  # noqa: PLC0415
    from app.kria.runtime import _append_event  # noqa: PLC0415

    thread = await cutaway_chat._locked(db, thread_id, owner_id)
    if thread is None:
        return "gone"
    started = [str(item) for item in ((thread.state or {}).get(cutaway_chat.STARTED_KEY) or [])]
    if str(action.offer_id) in started:
        await db.rollback()
        return "exists"
    if isinstance(action, AskLook):
        state = visual_looks.with_look(thread.state, action.look, action.asks)
        event, item_id = LOOK_EVENT_TYPE, action.look["item_id"]
    else:
        state = visual_asks.with_record(thread.state, action.ask)
        event, item_id = EVENT_TYPE, action.ask["item_id"]
    graphic = event == EVENT_TYPE and visual_graphics.is_graphic(action.ask)
    named = "look_id" if event == LOOK_EVENT_TYPE else "ask_id"
    thread.state = {
        **state,
        cutaway_chat.STARTED_KEY: cutaway_chat._trim_started([*started, str(action.offer_id)]),
    }
    await _append_event(
        db,
        thread,
        role="assistant",
        event_type=event,
        content=None,
        payload={
            **{"v": 1, "item_id": item_id, named: str(action.offer_id)},
            **({"kind": visual_graphics.KIND} if graphic else {}),
        },
        client_event_id=f"{event}:{action.offer_id}",
    )
    await db.commit()
    if graphic:
        ask = action.ask
        await asyncio.to_thread(visual_graphics.enqueue, owner_id, uuid.UUID(item_id), ask)
    return "offered"
