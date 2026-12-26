"""Offer a generated clip over speech from chat (KRI-1822).

The copilot reads the creator's message. Where chat clips are open (``view``), it may answer
with ``request_cutaway {quote, said_at_s?, idea?}``. The model decides what she asked for;
nothing here reads her words.

The ask is no draft edit and never pays. A turn only starts an offer:

1. ``check`` finds the quoted words on the edited-video clock (including after a pause cut),
   refuses a collision or a missing quote. When the creator's own footage already shows the
   words (``shows``), it names that footage and offers no clip; the same passage asked for again
   gets the clip. A weaker match only names the footage beside the offer.
2. After the commit, ``run`` writes a passage-specific prompt (or the template), stores it so
   the later quote digest stays stable, and posts one ``cutaway_offer`` event. Make clip is
   still the paid step.

Gate (``view``): ``cutaways.available``, a Talking or Voiceover host, and ``cutaways.build_ok``
on the sending build. Closed: no ``cutaway`` family and no ``cutaways`` section, so the
copilot's prompt is what it was.

Failure list and guard: ``tests/kria/test_cutaway_chat_postgres.py``.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.cutaway_prompt import prompt_for, write_prompt
from app.agents.editor_ops_v2.cutaway_chat import MAX_QUOTE_CHARS
from app.kria.contracts import MAX_PLAN_RESPONSE_CHARS, KriaTurnPlan
from app.kria.reply_language import say
from app.kria.text_trim import trim_at_word
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentTurn,
    PlanItem,
    PlanItemAsset,
)
from app.services.cutaways import (
    CutawayQuote,
    CutawayRefused,
    align_said_at,
    available,
    build_ok,
    ordered_offer_records,
    quote_cutaway,
    said_span,
    template_prompt,
)
from app.services.generated_scenes import is_generated_scene, not_a_scene
from app.services.scene_set_backend import load_take
from app.services.visual_talking_takes import without_adopted
from app.services.word_forms import same_word
from app.text_fold import loose_words

log = structlog.get_logger()

EVENT_TYPE = "cutaway_offer"
STATE_KEY = "cutaway_offers"
STARTED_KEY = "cutaway_offer_ids"
CHAT_NAMESPACE = uuid.UUID("9c2a7e14-5b80-4d31-a6f2-1e8c0b4d7a95")
MAX_STORED_OFFERS = 20
MAX_STARTED_IDS = 40
# Words that say nothing about a picture, folded without marks (`loose_text`). They also tell which
# language a text is in, so the short ones are here too.
_SMALL_WORDS = {
    "en": frozenset(
        (
            "the and but for with this that these those from when then than are was were been "
            "being has have had did does not you your yours our ours they them their his her hers "
            "its who what where which there here into onto over about just really very some all "
            "can could will would should also like because got get "
            "while even only every each still always never again during "
            "show shows showing clip clips video videos shot shots scene footage "
            "an of on in to by at it is my we he she"
        ).split()
    ),
    "tr": frozenset(
        (
            "bir ile icin ama fakat gibi daha cok ben sen biz siz bana sana bunu sunu onu benim "
            "senin bizim onun bunun olan olarak oldu olmak var yok ise diye sonra once simdi "
            "goster klip klibi "
            "iken bile hep hala sadece artik kadar "
            "ve bu su da de ne ki"
        ).split()
    ),
    "de": frozenset(
        (
            "der die das den dem des ein eine einen einem einer und oder aber mit von vom zum zur "
            "fur auf aus bei ich wir ihr sie ist sind war waren habe haben hat hatte nicht mich "
            "mir uns mein meine dein deine sehr auch dann wenn zeig zeige "
            "wahrend nur noch schon immer eines "
            "im am an in es er du zu"
        ).split()
    ),
}
_STOP = frozenset().union(*_SMALL_WORDS.values())
# How a picture is filmed, not what it shows. A trailing "*" takes any ending.
_FILMED_AS = tuple(
    tuple(phrase.split())
    for phrase in (
        "slow motion, slow mo, slowmo, slomo, close up*, closeup*, black and white, time lapse*, "
        "timelapse*, hyperlapse*, wide angle*, wide shot*, medium shot*, long shot*, low angle*, "
        "high angle*, drone shot*, drone view, drone footage, aerial shot*, aerial view, "
        "aerial drone, bird s eye view, birds eye view, top down, point of view, pov, "
        "depth of field, extreme close, extreme wide, tracking shot*, cinematic*, handheld, "
        "zoom*, bokeh, macro shot*, "
        "agir cekim*, yakin cekim*, yakin plan*, genis aci*, genis plan*, siyah beyaz*, "
        "zaman atlamali*, hizlandirilmis cekim*, hizlandirilmis, kus bakisi*, drone cekim*, "
        "drone goruntu*, havadan cekim*, sinematik*, alan derinligi*, "
        "zeitlupe*, zeitraffer*, nahaufnahme*, grossaufnahme*, detailaufnahme*, "
        "schwarz weiss*, schwarzweiss*, weitwinkel*, luftaufnahme*, drohnenaufnahme*, "
        "drohnenflug*, drohnenvideo*, vogelperspektive, filmisch*, kinoreif*, halbtotale*, "
        "scharfentiefe, tiefenscharfe"
    ).split(", ")
)
# Things that may be the picture or the filming ("a portrait of a dog"). Footage never shows them.
_FILMING_THINGS = frozenset(
    (
        "camera cameras lens portrait portraits photo photos picture image background foreground "
        "footage angle aerial drone view blurred lighting "
        "kamera kamerayi kameraya portre portresi fotograf fotografi goruntu goruntusu cekim "
        "cekimi arka plan planda isik isikla "
        "portrat portrats foto fotos bild aufnahme hintergrund vordergrund drohne licht"
    ).split()
)
_MIN_LETTERS = 3
# How much of what she said her own footage must show before chat offers no clip.
_MIN_SHOWN_WORDS = 2
_MIN_SHOWN_SHARE = 0.75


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


_ACTIONS = TypeAdapter(list[OfferCutaway])


@dataclass(frozen=True)
class CutawayTurn:
    actions: tuple[OfferCutaway, ...]
    sentences: tuple[str, ...]
    # The passages answered with her own footage only: ``{quote, item_id, from_s, to_s}``, seconds
    # on the recording. Stored on the turn's plan, so asking again is known after a reload.
    footage: tuple[dict[str, Any], ...] = ()

    @property
    def reply(self) -> str:
        return " ".join(self.sentences)

    @property
    def answered(self) -> bool:
        return bool(self.actions or self.footage)

    def payload(self) -> list[dict[str, Any]] | None:
        return [action.model_dump(mode="json") for action in self.actions] or None

    def plan(self) -> KriaTurnPlan:
        from app.kria.turn_outcome import refusal_diagnostics  # noqa: PLC0415

        return KriaTurnPlan(
            mode="respond",
            turn_value="progress" if self.answered else "recovery",
            response=self.reply,
            cutaway_actions=self.payload(),
            cutaway_footage=list(self.footage) or None,
            diagnostics=None if self.answered else refusal_diagnostics("cutaway_chat_not_started"),
        )

    def carry(self, plan: KriaTurnPlan) -> KriaTurnPlan:
        update: dict[str, Any] = {
            "cutaway_actions": self.payload(),
            "cutaway_reply": self.reply,
            "cutaway_footage": list(self.footage) or None,
        }
        if plan.mode == "respond":
            room = MAX_PLAN_RESPONSE_CHARS - len(self.reply) - 1
            base = plan.response or ""
            if not self.actions:
                base = _without_prepared_claim(base)
            update["response"] = f"{trim_at_word(base, room)} {self.reply}".strip()
            if not self.answered and plan.turn_value == "progress":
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


def _begins(words: list[str], phrase: tuple[str, ...]) -> bool:
    return len(words) >= len(phrase) and all(
        word.startswith(part[:-1]) if part.endswith("*") else word == part
        for word, part in zip(words, phrase, strict=False)
    )


def _content_words(text: str) -> set[str]:
    words, kept = loose_words(text), []
    while words:
        filmed = max((len(p) for p in _FILMED_AS if _begins(words, p)), default=0)
        if not filmed:
            kept.append(words[0])
        words = words[filmed or 1 :]
    return {word for word in kept if len(word) >= _MIN_LETTERS} - _STOP


def _languages(*texts: str) -> tuple[str, ...]:
    """The language the first text with small words has the most of; all of them when none tells."""
    for text in texts:
        words = loose_words(text)
        hits = {name: sum(w in small for w in words) for name, small in _SMALL_WORDS.items()}
        if most := max(hits.values()):
            return tuple(name for name, count in hits.items() if count == most)
    return tuple(_SMALL_WORDS)


def _found_and_missing(
    wanted: set[str], shown: set[str], languages: tuple[str, ...]
) -> tuple[int, int]:
    """How many different things she named are in the footage, and how many are not. All forms of a
    word, hers and the footage's, are one thing, so two of them never count twice."""
    things: list[set[str]] = []
    for word in sorted(wanted | shown):
        same = [t for t in things if any(same_word(word, other, languages) for other in t)]
        things = [t for t in things if t not in same] + [{word}.union(*same)]
    named = [thing for thing in things if thing & wanted]
    found = sum(bool(thing & shown) for thing in named)
    return found, len(named) - found


def _covers(wanted: set[str], shown: set[str], languages: tuple[str, ...]) -> bool:
    found, missing = _found_and_missing(wanted, shown, languages)
    return found >= _MIN_SHOWN_WORDS and found >= _MIN_SHOWN_SHARE * (found + missing)


@dataclass(frozen=True)
class FootageRow:
    """Asset fields copied before the session rolls back, so matching needs no later load."""

    kind: str
    status: str
    analysis: dict[str, Any]
    user_context: str | None
    source_filename: str | None


def _usable(asset: FootageRow | PlanItemAsset) -> bool:
    """A ready video the creator brought herself. Generated clips are never her footage."""
    analysis = asset.analysis if isinstance(asset.analysis, dict) else {}
    return (
        asset.kind == "video"
        and asset.status == "ready"
        and not analysis.get("cutaway")
        and not is_generated_scene(analysis)
    )


def _description(asset: FootageRow | PlanItemAsset) -> str:
    """What Kria saw in the footage and what the creator wrote about it."""
    analysis = asset.analysis if isinstance(asset.analysis, dict) else {}
    parts = (analysis.get("subject"), analysis.get("description"), asset.user_context)
    return " ".join(str(part) for part in parts if part)


def matching_footage(
    assets: list[FootageRow] | list[PlanItemAsset], quote: str, idea: str = ""
) -> FootageRow | PlanItemAsset | None:
    """The creator's video that shares most words with the quote and the idea, file name included.
    One word is enough to name it; `shows` decides whether it replaces the offer."""
    wanted = _content_words(f"{quote} {idea}")
    best: tuple[int, FootageRow | PlanItemAsset] | None = None
    for asset in filter(_usable, assets):
        seen = _description(asset)
        shown = _content_words(f"{seen} {asset.source_filename or ''}") - _FILMING_THINGS
        score, _ = _found_and_missing(wanted, shown, _languages(f"{quote} {idea}", seen))
        if score and (best is None or score > best[0]):
            best = (score, asset)
    return best[1] if best else None


def shows(asset: FootageRow | PlanItemAsset, quote: str, idea: str = "") -> bool:
    """Does this footage already show what she said? On purpose hard to reach: at least two
    different content words, and three quarters of them, stand in what Kria saw or what she wrote
    about the footage. A file name is no proof. With an idea, the footage must show the idea too
    (or the whole idea by itself), since that is the picture she asked for."""
    seen = _description(asset)
    languages = _languages(f"{quote} {idea}", seen)
    shown = _content_words(seen) - _FILMING_THINGS
    said, pictured = _content_words(quote), _content_words(idea)
    return _covers(pictured or said, shown, languages) or _covers(said | pictured, shown, languages)


def _footage_name(asset: FootageRow | PlanItemAsset) -> str:
    name = (asset.user_context or "").strip() or (asset.source_filename or "").strip()
    return trim_at_word(name, 160) if name else say(en="your clip", tr="senin klibin")


def _footage_line(asset: FootageRow | PlanItemAsset) -> str:
    return say(
        en="You already have a clip that may fit those words: {name}. I can still make a new one.",
        tr="Bu sözlere uyabilecek bir klibin var: {name}. Yine de yenisini yapabilirim.",
        name=_footage_name(asset),
    )


def _footage_only_line(asset: FootageRow | PlanItemAsset, quote: str) -> str:
    """Repeats the spoken words, so her next message can point back at them."""
    return say(
        en=(
            "You already have footage that shows “{quote}”: {name}. Use that one there. "
            "If you still want a new clip for those words, ask me again."
        ),
        tr=(
            "“{quote}” sözlerini gösteren bir görüntün zaten var: {name}. Orada onu kullan. "
            "Yine de bu sözler için yeni bir klip istersen bana tekrar söyle."
        ),
        quote=trim_at_word(quote, 160),
        name=_footage_name(asset),
    )


def _same_passage(record: Any, item_id: uuid.UUID, span: tuple[float, float]) -> bool:
    """Two asks are about one passage when the words they quote share any time on the recording,
    however each was phrased."""
    if not isinstance(record, dict) or record.get("item_id") != str(item_id):
        return False
    try:
        return float(record["from_s"]) < span[1] and float(record["to_s"]) > span[0]
    except (KeyError, TypeError, ValueError):
        return False


async def _answered_with_footage(
    db: AsyncSession, thread_id: uuid.UUID, turn_id: uuid.UUID
) -> list[Any]:
    """The passages earlier answered turns of this chat met with her own footage. The turn's own
    record is left out, so a turn that runs twice answers the same twice."""
    own = await db.get(CreatorAgentTurn, turn_id)
    if own is None:
        return []
    field = CreatorAgentTurn.plan_json["cutaway_footage"]
    rows = await db.scalars(
        select(field).where(
            CreatorAgentTurn.thread_id == thread_id,
            CreatorAgentTurn.id != own.id,
            CreatorAgentTurn.created_at <= own.created_at,
            CreatorAgentTurn.observed_event_id.is_not(None),
            func.jsonb_typeof(field) == "array",
        )
    )
    return [record for records in rows for record in records]


def _quote_sync(
    owner_id: uuid.UUID, item_id: uuid.UUID, quote: str, said_at_s: float | None
) -> tuple[CutawayQuote, tuple[float, float]]:
    """The offer, and where its words sit on the recording."""
    from app.database import sync_session  # noqa: PLC0415

    with sync_session() as db:
        try:
            take = load_take(db, owner_id, item_id)
        except Exception:  # noqa: BLE001 - quote_cutaway names the reason
            take = None
        aligned = said_at_s
        if said_at_s is not None and take is not None:
            aligned = align_said_at(take, quote, said_at_s)
        offer = quote_cutaway(db, owner_id, item_id, quote=quote, said_at_s=aligned)
        span = said_span(take, offer.quote, offer.said_at_s) if take is not None else None
        return offer, span or (offer.said_at_s, offer.said_at_s + offer.length_s)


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
    item = await db.get(PlanItem, item_id)
    rows = await db.scalars(
        select(PlanItemAsset).where(
            PlanItemAsset.plan_item_id == item_id,
            PlanItemAsset.user_id == owner_id,
            not_a_scene(),  # KRI-1727: a scene is no creator footage
        )
    )
    assets = [
        FootageRow(
            kind=asset.kind,
            status=asset.status,
            analysis=asset.analysis if isinstance(asset.analysis, dict) else {},
            user_context=asset.user_context,
            source_filename=asset.source_filename,
        )
        # KRI-1340: a take of this edit says the words, it does not show them.
        for asset in without_adopted(rows, item.clip_assignments if item else None)
    ]
    answered = await _answered_with_footage(db, thread_id, uuid.UUID(str(turn_id)))
    await db.rollback()
    if not isinstance(snapshot.get("cutaways"), dict):
        return CutawayTurn((), ())
    actions: list[OfferCutaway] = []
    sentences: list[str] = []
    own_footage: list[dict[str, Any]] = []
    seen_quotes: set[tuple[str, float | None]] = set()
    for index, ask in enumerate(asks):
        if ask.get("op") != "request_cutaway":
            continue
        quote = ask.get("quote") or ""
        if ask.get("too_long") or len(" ".join(str(quote).split())) > MAX_QUOTE_CHARS:
            sentences.append(_too_long())
            continue
        idea = ask.get("idea") or ""
        key = (" ".join(str(quote).split()), ask.get("said_at_s"))
        if key in seen_quotes:
            continue
        seen_quotes.add(key)
        try:
            offer, span = await asyncio.to_thread(
                _quote_sync, owner_id, item_id, quote, ask.get("said_at_s")
            )
        except CutawayRefused as exc:
            sentences.append(_refusal(exc.code))
            continue
        already = next((a for a in filter(_usable, assets) if shows(a, quote, idea)), None)
        if already is not None and not any(_same_passage(r, item_id, span) for r in answered):
            own_footage.append(
                {
                    "quote": offer.quote,
                    "item_id": str(item_id),
                    "from_s": round(span[0], 3),
                    "to_s": round(span[1], 3),
                }
            )
            sentences.append(_footage_only_line(already, offer.quote))
            continue
        actions.append(
            OfferCutaway(
                offer_id=uuid.uuid5(CHAT_NAMESPACE, f"{turn_id}:offer:{index}"),
                cutaway_id=offer.cutaway_id,
                quote=offer.quote,
                said_at_s=offer.said_at_s,
                start_s=offer.start_s,
                idea=idea,
            )
        )
        footage = matching_footage(assets, quote, idea)
        if footage is not None and already is None:
            sentences.append(_footage_line(footage))
        sentences.append(
            say(
                en="I can make a clip for those words. Tap Make clip when you want it.",
                tr="Bu sözler için bir klip yapabilirim. İstediğinde Klip oluştur'a dokun.",
            )
        )
    return CutawayTurn(tuple(actions), tuple(sentences), tuple(own_footage))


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
            written = await asyncio.to_thread(
                write_prompt,
                quote=action.quote,
                idea=action.idea,
                language=written_in,
                creator_id=str(owner_id),
            )
            prompt = prompt_for(action.quote, written)
            version = (
                "cutaway-writer.v1"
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
