"""Offer a generated clip over speech from chat (KRI-1822).

The copilot reads the creator's message. Where chat clips are open (``view``), it may answer
with ``request_cutaway {quote, said_at_s?, idea?}``. The model decides what she asked for;
nothing here reads her words.

The ask is no draft edit and never pays. A turn only starts an offer:

1. ``check`` finds the quoted words on the edited-video clock (including after a pause cut),
   refuses a collision or a missing quote, and offers the clip even when uploaded footage
   shares a word with the quote.
2. After the commit, ``run`` writes a passage-specific prompt (or the template), stores it so
   the later quote digest stays stable, and posts one ``cutaway_offer`` event. Make clip is
   still the paid step.

A joke (``mode: "punchline"``, KRI-1826) quotes the setup phrase and plays after it. The turn
says a joke will be written; ``run`` asks the writer for a metaphor and posts, before the card, a
status line for her tone review with what fal gets in her language (``cutaway_prompt.joke_for``:
the prompt itself in English, else its checked pitch). A writer that finds no clean joke posts a
sentence and no card. Rejecting the idea is asking again: the newest offer's prompt is the one
quoted, and nothing is paid before Make clip.

Gate (``view``): ``cutaways.available``, a Talking or Voiceover host, and ``cutaways.build_ok``
on the sending build. Closed: no ``cutaway`` family and no ``cutaways`` section, so the
copilot's prompt is what it was.

Failure list and guard: ``tests/kria/test_cutaway_chat_postgres.py``.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.cutaway_prompt import PROMPT_VERSION as WRITER_VERSION
from app.agents.cutaway_prompt import prompt_for, write_joke, write_prompt
from app.agents.editor_ops_v2.cutaway_chat import MAX_QUOTE_CHARS
from app.kria.contracts import MAX_PLAN_RESPONSE_CHARS, KriaTurnPlan
from app.kria.reply_language import say
from app.kria.text_trim import trim_at_word
from app.models import CreationThread, CreationThreadEvent, CreatorAgentTurn, PlanItemAsset
from app.services.cutaways import (
    CutawayRefused,
    align_said_at,
    available,
    build_ok,
    ordered_offer_records,
    quote_cutaway,
    template_prompt,
)
from app.services.generated_scenes import is_generated_scene, not_a_scene
from app.services.scene_set_backend import load_take
from app.text_fold import word_key

log = structlog.get_logger()

EVENT_TYPE = "cutaway_offer"
STATE_KEY = "cutaway_offers"
STARTED_KEY = "cutaway_offer_ids"
CHAT_NAMESPACE = uuid.UUID("9c2a7e14-5b80-4d31-a6f2-1e8c0b4d7a95")
MAX_STORED_OFFERS = 20
MAX_STARTED_IDS = 40
_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
        "from",
        "when",
        "show",
        "clip",
        "over",
        "bir",
        "bu",
        "ve",
        "ile",
        "icin",
        "için",
    }
)


class OfferCutaway(BaseModel):
    """One offered clip over quoted words. Nothing is paid here."""

    model_config = ConfigDict(extra="forbid")
    kind: str = "offer"
    offer_id: uuid.UUID
    cutaway_id: uuid.UUID
    quote: str = Field(min_length=1, max_length=300)
    said_at_s: float
    start_s: float
    idea: str = ""
    mode: Literal["cover", "punchline"] = "cover"


_ACTIONS = TypeAdapter(list[OfferCutaway])


@dataclass(frozen=True)
class CutawayTurn:
    actions: tuple[OfferCutaway, ...]
    sentences: tuple[str, ...]

    @property
    def reply(self) -> str:
        return " ".join(self.sentences)

    def payload(self) -> list[dict[str, Any]] | None:
        return [action.model_dump(mode="json") for action in self.actions] or None

    def plan(self) -> KriaTurnPlan:
        from app.kria.turn_outcome import refusal_diagnostics  # noqa: PLC0415

        return KriaTurnPlan(
            mode="respond",
            turn_value="progress" if self.actions else "recovery",
            response=self.reply,
            cutaway_actions=self.payload(),
            diagnostics=None if self.actions else refusal_diagnostics("cutaway_chat_not_started"),
        )

    def carry(self, plan: KriaTurnPlan) -> KriaTurnPlan:
        update: dict[str, Any] = {
            "cutaway_actions": self.payload(),
            "cutaway_reply": self.reply,
        }
        if plan.mode == "respond":
            room = MAX_PLAN_RESPONSE_CHARS - len(self.reply) - 1
            base = plan.response or ""
            if not self.actions:
                base = _without_prepared_claim(base)
            update["response"] = f"{trim_at_word(base, room)} {self.reply}".strip()
            if not self.actions and plan.turn_value == "progress":
                update["turn_value"] = "recovery"
        return plan.model_copy(update=update)


def _sentences(text: str) -> list[str]:
    """Split a reply on sentence punctuation without a regex."""
    parts: list[str] = []
    buf: list[str] = []
    chars = text.strip()
    index = 0
    while index < len(chars):
        buf.append(chars[index])
        at_end = index + 1 == len(chars)
        if chars[index] in ".!?" and (at_end or chars[index + 1].isspace()):
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
            while index + 1 < len(chars) and chars[index + 1].isspace():
                index += 1
        index += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _claims_prepared(sentence: str) -> bool:
    """True when Kria's own reply sentence claims the edit was prepared."""
    folded = sentence.casefold()
    return (
        "prepar" in folded  # kri667: Kria's own refused-clip reply, not the creator request
        or "hazırlad" in folded  # kri667: Kria's own refused-clip reply, not the creator request
        or "vorbereitet" in folded  # kri667: Kria's own refused-clip reply, not the creator request
    )


def _without_prepared_claim(text: str) -> str:
    """Drop sentences that claim changes were prepared; keep every other sentence."""
    kept = [part for part in _sentences(text) if not _claims_prepared(part)]
    return " ".join(kept)


def visible_events(rows: list[Any]) -> list[Any]:
    """Hide ``cutaway_offer`` from a build or account that cannot show the card."""
    from app.config import settings  # noqa: PLC0415
    from app.services.client_protocol import current_client_protocol  # noqa: PLC0415

    if settings.generated_cutaways_enabled and build_ok(current_client_protocol()):
        return rows
    return [row for row in rows if row.event_type != EVENT_TYPE]


async def _sending_build_ok(db: AsyncSession) -> bool:
    """The message this turn answers came from a build that draws clips (its stamp)."""
    from app.services.client_protocol import parse_client_features  # noqa: PLC0415
    from app.services.phone_rollout import stamped_client_protocol  # noqa: PLC0415
    from app.services.turn_checkpoint import turn_run_id  # noqa: PLC0415

    turn_id = turn_run_id.get()
    turn = await db.get(CreatorAgentTurn, uuid.UUID(str(turn_id))) if turn_id else None
    source = (
        await db.get(CreationThreadEvent, turn.source_event_id)
        if turn is not None and turn.source_event_id is not None
        else None
    )
    stamp = source.payload if source is not None and isinstance(source.payload, dict) else {}
    return build_ok(
        stamped_client_protocol(stamp.get("client_protocol")),
        parse_client_features(stamp.get("client_features")),
    )


def _host_ok(variant: dict[str, Any]) -> bool:
    from app.services.scene_host import scene_host  # noqa: PLC0415

    host = scene_host(variant)
    return host in {"talking", "voiceover"}


def _spoken_rows(owner_id: uuid.UUID, item_id: uuid.UUID) -> list[dict[str, Any]]:
    from app.database import sync_session  # noqa: PLC0415

    try:
        with sync_session() as db:
            take = load_take(db, owner_id, item_id)
    except Exception:  # noqa: BLE001 - the snapshot still opens without spoken times
        return []
    if take is None or not take.words:
        return []
    rows = []
    for word in take.words[:80]:
        rows.append(
            {
                "text": word.get("text"),
                "said_at_s": word.get("said_at_s", word.get("start_s")),
                "start_s": take.clock.to_video(float(word["start_s"]))
                if take.clock is not None
                else word.get("start_s"),
            }
        )
    return rows


async def view(
    db: AsyncSession,
    *,
    thread: CreationThread,
    item_id: uuid.UUID,
    variant: dict[str, Any],
) -> dict[str, Any] | None:
    """The ``cutaways`` section of the copilot snapshot, or None while chat clips are closed."""
    if not (available(thread.creator_id) and _host_ok(variant) and await _sending_build_ok(db)):
        return None
    listed = []
    seen: set[str] = set()
    for rec in reversed(ordered_offer_records(thread.state)):
        if rec.get("item_id") != str(item_id):
            continue
        cutaway_id = rec.get("cutaway_id")
        if not cutaway_id or str(cutaway_id) in seen:
            continue
        seen.add(str(cutaway_id))
        listed.append(
            {
                "cutaway_id": cutaway_id,
                "quote": rec.get("quote"),
                "said_at_s": rec.get("said_at_s"),
                "start_s": rec.get("start_s"),
            }
        )
    spoken = await asyncio.to_thread(_spoken_rows, thread.creator_id, item_id)
    return {"open": True, "offers": listed, "spoken": spoken}


def _refusal(code: str) -> str:
    from app.routes.cutaways import _message  # noqa: PLC0415

    try:
        return _message(code)
    except Exception:  # noqa: BLE001
        return say(
            en="Kria cannot offer a clip for those words. Try other words.",
            tr="Kria bu sözler için klip öneremiyor. Başka sözler dene.",
        )


def _tokens(text: str) -> set[str]:
    return {
        key for key in map(word_key, text.split()) if key and key not in _STOP and len(key) >= 3
    }


@dataclass(frozen=True)
class FootageRow:
    """Asset fields copied before the session rolls back, so matching needs no later load."""

    kind: str
    status: str
    analysis: dict[str, Any]
    user_context: str | None
    source_filename: str | None


def matching_footage(
    assets: list[FootageRow] | list[PlanItemAsset], quote: str, idea: str = ""
) -> FootageRow | PlanItemAsset | None:
    """A ready creator video whose words overlap the quote. Generated cutaways never match."""
    wanted = _tokens(f"{quote} {idea}")
    if not wanted:
        return None
    best: tuple[int, FootageRow | PlanItemAsset] | None = None
    for asset in assets:
        analysis = asset.analysis if isinstance(asset.analysis, dict) else {}
        if asset.kind != "video" or asset.status != "ready":
            continue
        if analysis.get("cutaway") or is_generated_scene(analysis):
            continue
        hay = " ".join(
            str(part)
            for part in (
                analysis.get("subject"),
                analysis.get("description"),
                asset.user_context,
                asset.source_filename,
            )
            if part
        )
        score = len(wanted & _tokens(hay))
        if score and (best is None or score > best[0]):
            best = (score, asset)
    return best[1] if best else None


def _footage_line(asset: FootageRow | PlanItemAsset) -> str:
    name = (
        (asset.user_context or "").strip()
        or (asset.source_filename or "").strip()
        or say(en="your clip", tr="senin klibin")
    )
    return say(
        en="You already have a clip that may fit those words: {name}. I can still make a new one.",
        tr="Bu sözlere uyabilecek bir klibin var: {name}. Yine de yenisini yapabilirim.",
        name=name,
    )


def _quote_sync(
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    quote: str,
    said_at_s: float | None,
    mode: str = "cover",
) -> Any:  # noqa: ANN401
    from app.database import sync_session  # noqa: PLC0415

    with sync_session() as db:
        aligned = said_at_s
        if said_at_s is not None:
            try:
                take = load_take(db, owner_id, item_id)
            except Exception:  # noqa: BLE001
                take = None
            if take is not None:
                aligned = align_said_at(take, quote, said_at_s)
        return quote_cutaway(db, owner_id, item_id, quote=quote, said_at_s=aligned, mode=mode)


def _too_long() -> str:
    return say(
        en="Those words are too long for one clip. Pick a shorter passage.",
        tr="Bu sözler tek bir klip için çok uzun. Daha kısa bir bölüm seç.",
    )


async def check(
    db: AsyncSession,
    *,
    thread_id: uuid.UUID,
    item_id: uuid.UUID,
    asks: list[dict[str, Any]],
    snapshot: dict[str, Any],
) -> CutawayTurn:
    from app.services.turn_checkpoint import turn_run_id  # noqa: PLC0415

    turn_id = turn_run_id.get()
    thread = await db.get(CreationThread, thread_id, populate_existing=True)
    if thread is None or turn_id is None:
        await db.rollback()
        return CutawayTurn((), ())
    owner_id = thread.creator_id
    assets = [
        FootageRow(
            kind=asset.kind,
            status=asset.status,
            analysis=asset.analysis if isinstance(asset.analysis, dict) else {},
            user_context=asset.user_context,
            source_filename=asset.source_filename,
        )
        for asset in (
            await db.execute(
                select(PlanItemAsset).where(
                    PlanItemAsset.plan_item_id == item_id,
                    PlanItemAsset.user_id == owner_id,
                    not_a_scene(),  # KRI-1727: a scene is no creator footage
                )
            )
        )
        .scalars()
        .all()
    ]
    await db.rollback()
    if not isinstance(snapshot.get("cutaways"), dict):
        return CutawayTurn((), ())
    actions: list[OfferCutaway] = []
    sentences: list[str] = []
    seen_quotes: set[tuple[str, float | None, str]] = set()
    for index, ask in enumerate(asks):
        if ask.get("op") != "request_cutaway":
            continue
        quote = ask.get("quote") or ""
        if ask.get("too_long") or len(" ".join(str(quote).split())) > MAX_QUOTE_CHARS:
            sentences.append(_too_long())
            continue
        idea = ask.get("idea") or ""
        mode = ask.get("mode") or "cover"
        key = (" ".join(str(quote).split()), ask.get("said_at_s"), mode)
        if key in seen_quotes:
            continue
        seen_quotes.add(key)
        footage = matching_footage(assets, quote, idea)
        try:
            offer = await asyncio.to_thread(
                _quote_sync, owner_id, item_id, quote, ask.get("said_at_s"), mode
            )
        except CutawayRefused as exc:
            sentences.append(_refusal(exc.code))
            continue
        actions.append(
            OfferCutaway(
                offer_id=uuid.uuid5(CHAT_NAMESPACE, f"{turn_id}:offer:{index}"),
                cutaway_id=offer.cutaway_id,
                quote=offer.quote,
                said_at_s=offer.said_at_s,
                start_s=offer.start_s,
                idea=idea,
                mode=mode,
            )
        )
        if footage is not None:
            sentences.append(_footage_line(footage))
        if mode == "punchline":
            sentences.append(
                say(
                    en="I'll write a joke clip for right after those words.",
                    tr="Bu sözlerden hemen sonrası için bir şaka klibi yazacağım.",
                )
            )
            continue
        sentences.append(
            say(
                en="I can make a clip for those words. Tap Make clip when you want it.",
                tr="Bu sözler için bir klip yapabilirim. İstediğinde Klip oluştur'a dokun.",
            )
        )
    return CutawayTurn(tuple(actions), tuple(sentences))


def started(
    action: OfferCutaway, offers: dict[str, Any], started_ids: list[Any] | None = None
) -> bool:
    if isinstance(started_ids, list) and str(action.offer_id) in {
        str(item) for item in started_ids
    }:
        return True
    if not isinstance(offers, dict):
        return False
    rec = offers.get(str(action.offer_id))
    if isinstance(rec, dict) and rec.get("offer_id") == str(action.offer_id):
        return True
    rec = offers.get(str(action.cutaway_id))
    return isinstance(rec, dict) and rec.get("offer_id") == str(action.offer_id)


def unstarted(
    payload: list[dict[str, Any]], offers: dict[str, Any], started_ids: list[Any] | None = None
) -> bool:
    return any(
        not started(action, offers, started_ids) for action in _ACTIONS.validate_python(payload)
    )


def _trim_offers(offers: dict[str, Any], started_ids: list[Any] | None = None) -> dict[str, Any]:
    """Keep the newest offers. Recency comes from ``started_ids``, never from JSONB key order."""
    ordered = ordered_offer_records({STATE_KEY: offers, STARTED_KEY: list(started_ids or [])})
    kept = [rec for rec in ordered if rec.get("offer_id")][-MAX_STORED_OFFERS:]
    trimmed: dict[str, Any] = {}
    for rec in kept:
        trimmed[str(rec["offer_id"])] = rec
    for rec in kept:
        if rec.get("cutaway_id"):
            trimmed[str(rec["cutaway_id"])] = rec
    return trimmed


def _trim_started(ids: list[str]) -> list[str]:
    return ids[-MAX_STARTED_IDS:]


def _video_language(owner_id: uuid.UUID, item_id: uuid.UUID | None) -> str:
    """The language the clip's writer is told: the video's (`SceneTake.language`); the chat's
    when it cannot be read, which never costs her the offer."""
    from app.database import sync_session  # noqa: PLC0415
    from app.kria.reply_language import current_reply_language  # noqa: PLC0415
    from app.services.scene_set_backend import load_take  # noqa: PLC0415

    chat = current_reply_language() or ""
    if item_id is None:
        return chat
    try:
        with sync_session() as db:
            return load_take(db, owner_id, item_id).language or chat
    except Exception as exc:  # noqa: BLE001 - a hint for the writer, never a gate
        log.warning("cutaway_chat.video_language_unread", error_type=type(exc).__name__)
        return chat


async def run(db: AsyncSession, *, turn_id: uuid.UUID) -> list[str]:
    from app.kria.reply_language import reply_language_for, thread_reply_language  # noqa: PLC0415
    from app.kria.runtime import _append_event  # noqa: PLC0415

    turn = await db.get(CreatorAgentTurn, turn_id)
    thread = await db.get(CreationThread, turn.thread_id) if turn is not None else None
    payload = ((turn.plan_json if turn is not None else None) or {}).get("cutaway_actions")
    if thread is None or not payload:
        return []
    thread_id, owner_id, item_id = thread.id, thread.creator_id, thread.active_plan_item_id
    language = thread_reply_language(thread) or ""
    await db.rollback()
    outcomes = []
    with reply_language_for(language or None):
        written_in = await asyncio.to_thread(_video_language, owner_id, item_id)
        for action in _ACTIONS.validate_python(payload):
            thread = await db.get(CreationThread, thread_id, populate_existing=True)
            if thread is None or item_id is None:
                outcomes.append("gone")
                continue
            if not available(owner_id):
                outcomes.append("off")
                continue
            offers = dict((thread.state or {}).get(STATE_KEY) or {})
            started_ids = list((thread.state or {}).get(STARTED_KEY) or [])
            if started(action, offers, started_ids):
                outcomes.append("exists")
                await db.rollback()
                continue
            await db.rollback()
            pitch = None
            if action.mode == "punchline":
                joke = await asyncio.to_thread(
                    write_joke,
                    quote=action.quote,
                    idea=action.idea,
                    language=language,
                    creator_id=str(owner_id),
                )
                if joke is None:
                    outcomes.append(await _no_joke(db, thread_id, owner_id, action))
                    continue
                prompt, pitch, version = joke.prompt, joke.pitch, WRITER_VERSION
            else:
                written = await asyncio.to_thread(
                    write_prompt,
                    quote=action.quote,
                    idea=action.idea,
                    language=written_in,
                    creator_id=str(owner_id),
                )
                prompt = prompt_for(action.quote, written)
                version = (
                    WRITER_VERSION
                    if prompt != template_prompt(action.quote)
                    else "cutaway-template.v1"
                )
            rec = {
                "offer_id": str(action.offer_id),
                "cutaway_id": str(action.cutaway_id),
                "item_id": str(item_id),
                "quote": action.quote,
                "said_at_s": action.said_at_s,
                "start_s": action.start_s,
                "prompt": prompt,
                "prompt_version": version,
                "idea": action.idea,
                **({"mode": action.mode, "pitch": pitch} if action.mode != "cover" else {}),
            }
            locked = (
                await db.execute(
                    select(CreationThread)
                    .where(
                        CreationThread.id == thread_id,
                        CreationThread.creator_id == owner_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if locked is None:
                outcomes.append("gone")
                continue
            offers = dict((locked.state or {}).get(STATE_KEY) or {})
            started_ids = [str(item) for item in ((locked.state or {}).get(STARTED_KEY) or [])]
            if started(action, offers, started_ids):
                outcomes.append("exists")
                await db.rollback()
                continue
            offers[str(action.offer_id)] = rec
            started_ids.append(str(action.offer_id))
            offers = _trim_offers(offers, started_ids)
            locked.state = {
                **(locked.state or {}),
                STATE_KEY: offers,
                STARTED_KEY: _trim_started(started_ids),
            }
            if pitch is not None:
                await _append_event(
                    db,
                    locked,
                    role="assistant",
                    event_type="status_update",
                    content=say(
                        en="Here is the joke: {pitch} Tap Make clip if the tone fits, "
                        "or tell me what to change.",
                        tr="Şaka şöyle: {pitch} Ton uyuyorsa Klip oluştur'a dokun, "
                        "uymuyorsa neyi değiştireyim söyle.",
                        pitch=pitch,
                    ),
                    client_event_id=f"cutaway_pitch:{action.offer_id}",
                )
            await _append_event(
                db,
                locked,
                role="assistant",
                event_type=EVENT_TYPE,
                content=None,
                payload={
                    "v": 1,
                    "item_id": str(item_id),
                    "offer_id": str(action.offer_id),
                    "cutaway_id": str(action.cutaway_id),
                    "quote": action.quote,
                    "said_at_s": action.said_at_s,
                },
                client_event_id=f"{EVENT_TYPE}:{action.offer_id}",
            )
            await db.commit()
            outcomes.append("offered")
    log.info("cutaway_chat_actions", turn_id=str(turn_id), outcomes=outcomes)
    return outcomes


async def _no_joke(
    db: AsyncSession, thread_id: uuid.UUID, owner_id: uuid.UUID, action: OfferCutaway
) -> str:
    """The writer found no clean joke: say so once, and offer no card."""
    from app.kria.runtime import _append_event  # noqa: PLC0415

    locked = (
        await db.execute(
            select(CreationThread)
            .where(CreationThread.id == thread_id, CreationThread.creator_id == owner_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if locked is None:
        return "gone"
    started_ids = [str(item) for item in ((locked.state or {}).get(STARTED_KEY) or [])]
    if str(action.offer_id) in started_ids:
        await db.rollback()
        return "exists"
    started_ids.append(str(action.offer_id))
    locked.state = {**(locked.state or {}), STARTED_KEY: _trim_started(started_ids)}
    await _append_event(
        db,
        locked,
        role="assistant",
        event_type="status_update",
        content=say(
            en="I could not find a clean joke for those words. Tell me what the clip should show.",
            tr="Bu sözler için temiz bir şaka bulamadım. Klipte ne görünsün, söyle.",
        ),
        client_event_id=f"cutaway_pitch:{action.offer_id}",
    )
    await db.commit()
    return "no_joke"
