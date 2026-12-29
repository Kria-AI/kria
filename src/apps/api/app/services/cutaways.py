"""A generated clip over the creator's own words, from quote to card to undo (KRI-1817).

The wire contract and the failure list are in docs/pipelines/generated-scenes.md, "Generated
cutaways". Every paid take is one operation of `fal_video_jobs`; every move in the edit is one draft
revision of `scene_placement`. This module joins the two and keeps no state of its own: which take
is active is read from the draft, and ``request_metadata["cutaway"]`` on each take holds the rest.

Writes to that field happen under the post's row lock, in the transaction of the draft revision they
describe, so a take can never be placed twice or be marked placed without its card.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Literal, NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session, defer
from sqlalchemy.orm.attributes import flag_modified

from app.agents._runtime import RunContext
from app.config import settings
from app.models import CreationThread, GeneratedMediaOperation, Job, PlanItem, User
from app.services import effect_groups, punchline, scene_placement
from app.services.client_protocol import (
    GENERATED_CUTAWAYS_FEATURE,
    GENERATED_CUTAWAYS_PROTOCOL,
    PUNCHLINE_FEATURE,
    current_client_features,
    parse_client_features,
)
from app.services.effect_routing import (
    EffectAsk,
    EffectRoutingRefused,
    TimeRange,
    UnavailableReason,
    budget_reason,
    family_unavailable,
    listed,
    suggest_effect,
)
from app.services.fal_video_jobs import (
    HAPPY_WAN_PRIME_T2V,
    MAX_ADMISSION_TRIES,
    VideoJobRefused,
    quote_video_job,
    submit_video_job,
)
from app.services.generated_media import owned_item, retry_generated_storage
from app.services.generated_scenes import generated_scenes_available
from app.services.punchline import spoken_runs
from app.services.scene_placement import BUSY, PlacementRefused
from app.services.scene_set_backend import SceneTake, load_take
from app.services.visual_pool_capacity import VISUALS_FULL, VisualsFull, has_room_sync
from app.text_fold import word_key

MIN_CUTAWAY_S = 1.5
SHORTEST_CLIP_S = 2
LONGEST_CLIP_S = 3
SAME_PLACE_S = 1.0  # a word this far away on the recording was said another time
PROMPT_VERSION = "cutaway-template.v1"
JOKE_PROMPT_VERSION = "punchline-idea.v2"
OFFERS_STATE_KEY = "cutaway_offers"
OFFER_IDS_STATE_KEY = "cutaway_offer_ids"
_NAMESPACE = uuid.UUID("3d1f0a52-6c1e-5f0b-9a37-52c5d3a7e911")
IDEAS_STATE_KEY = "cutaway_ideas"
_FIELD = "cutaway"
_MAKING = frozenset({"pending", "submitting", "queued"})
_NO_EDIT = frozenset({"not_editable", "no_video", "project_archived"})
_EPS = 1e-3


# The registry's text-to-video effects (`effect_routing.EFFECTS`). A clip request names no effect:
# these routes make one kind of clip, so the two ids are one shared purchase switch. Listing either
# opens new clips; only leaving both out closes them.
CUTAWAY_EFFECTS = ("09", "10")
JOKE_EFFECT = "10"
# Why a joke has no place, as the creator is told it.
_NO_JOKE_ROOM = {
    "words_changed": "quote_not_found",
    "too_short": "joke_too_short",
    "idea_rejected": "idea_rejected",
    "unknown": "idea_not_found",
}


class CutawayRefused(Exception):
    """``code`` is one of the contract's refusal codes; ``reason`` says which gate, when one did."""

    def __init__(self, code: str, reason: UnavailableReason | None = None) -> None:
        self.code = code
        self.reason = reason or (
            UnavailableReason.BUDGET_OUT if code == "budget_unavailable" else None
        )
        super().__init__(code)


def closed_reason(user_id: uuid.UUID) -> UnavailableReason | None:
    """Why this account may not use clips at all, the ones it has included, or None."""
    if reason := family_unavailable(user_id, "illustrative"):
        return reason
    if not generated_scenes_available(user_id):
        return UnavailableReason.NEEDS_SCENES
    return None


def unavailable_reason(user_id: uuid.UUID) -> UnavailableReason | None:
    """Why this account may not buy a new clip now, or None when it may. The effect list closes
    only this: listing, polling, choosing and Undo keep working for clips already bought."""
    return closed_reason(user_id) or listed(CUTAWAY_EFFECTS)


def available(user_id: uuid.UUID) -> bool:
    return unavailable_reason(user_id) is None


def build_ok(protocol: int | None, features: object = None) -> bool:
    """Does the calling app draw clips? The number alone also admits another branch's build.

    ``features`` is the calling request's tokens, or a turn's stamped ``client_features``.
    Omitted, the current request's tokens are used.
    """
    declared = current_client_features() if features is None else parse_client_features(features)
    return bool(
        protocol is not None
        and protocol >= max(GENERATED_CUTAWAYS_PROTOCOL, settings.kria_minimum_client_protocol)
        and GENERATED_CUTAWAYS_FEATURE in declared
    )


def jokes_ok(features: object = None) -> bool:
    """Does the calling app show joke ideas? An older build shows a joke as an ordinary clip.
    ``features`` as in `build_ok`."""
    declared = current_client_features() if features is None else parse_client_features(features)
    return PUNCHLINE_FEATURE in declared


def unavailable_to(
    user_id: uuid.UUID, native_client: bool, protocol: int | None
) -> UnavailableReason | None:
    """Why the app may not show clips to this account, or None when it may: the gate of the routes
    for clips already bought. With only the effect list closed the app keeps the creator's clips and
    their controls, and a new quote is refused with ``effect_off``. A server gate is named first, so
    the app is told to update only when that helps."""
    if reason := closed_reason(user_id):
        return reason
    return None if native_client and build_ok(protocol) else UnavailableReason.UPDATE_APP


def capability(user_id: uuid.UUID, native_client: bool, protocol: int | None) -> bool:
    """May the app show clips to this account?"""
    return unavailable_to(user_id, native_client, protocol) is None


class Left(NamedTuple):
    """Where the phone shows the take a move takes off the card (KRI-1888). The phone never writes
    the draft, so a trim made there and not saved yet reaches the server only this way."""

    take_id: uuid.UUID
    trim_s: float


class Passage(NamedTuple):
    """Quoted words the video plays. ``start_s`` and ``end_s`` are on the speech clock
    (`scene_placement.Clock`), ``said_at_s`` is the first word's second on the recording."""

    start_s: float
    end_s: float
    said_at_s: float


@dataclass(frozen=True)
class CutawayQuote:
    cutaway_id: uuid.UUID
    quote: str
    digest: str
    start_s: float  # of the video
    length_s: float
    payload: dict[str, Any]
    approved_digest: str
    job_id: uuid.UUID
    said_at_s: float
    replaces_card: bool
    idea: dict[str, Any] | None = None  # KRI-1826: the approved joke this take shows


def _find(
    take: SceneTake, quote: str, near_s: float | None = None, *, within_s: float = SAME_PLACE_S
) -> Passage | None:
    """Where the video says ``quote``: its first place, or the one recorded nearest ``near_s``."""
    places = [
        Passage(first["start_s"], last["end_s"], first.get("said_at_s", first["start_s"]))
        for first, last in (
            (take.words[a], take.words[b])
            for a, b in spoken_runs(quote, [word["text"] for word in take.words])
        )
    ]
    if near_s is None:
        return places[0] if places else None
    place = min(places, key=lambda place: abs(place.said_at_s - near_s), default=None)
    return place if place and abs(place.said_at_s - near_s) <= within_s else None


def _places(take: SceneTake, quote: str) -> list[Passage]:
    return [
        Passage(first["start_s"], last["end_s"], first.get("said_at_s", first["start_s"]))
        for first, last in (
            (take.words[a], take.words[b])
            for a, b in spoken_runs(quote, [word["text"] for word in take.words])
        )
    ]


def said_span(take: SceneTake, quote: str, said_at_s: float) -> tuple[float, float] | None:
    """From when to when on the recording ``quote`` is said, at the place nearest ``said_at_s``."""

    def at(word: dict[str, Any]) -> float:
        return float(word.get("said_at_s", word["start_s"]))

    spans = [
        (at(first), at(last) + float(last["end_s"]) - float(last["start_s"]))
        for first, last in (
            (take.words[a], take.words[b])
            for a, b in spoken_runs(quote, [word["text"] for word in take.words])
        )
    ]
    return min(spans, key=lambda span: abs(span[0] - said_at_s), default=None)


def align_said_at(take: SceneTake, quote: str, said_at_s: float | None) -> float | None:
    """``said_at_s`` on the recording. A caption time from the cut video is mapped back.

    A recording match wins when it is at least as close as any cut-video match, so a
    timestamp the prompt asked for stays on the occurrence the creator named. A cut-video
    second wins only when it is strictly closer than every recording second.
    """
    if said_at_s is None:
        return None
    places = _places(take, quote)
    if not places:
        return said_at_s
    recording = min(places, key=lambda place: abs(place.said_at_s - said_at_s))
    recording_gap = abs(recording.said_at_s - said_at_s)
    video_gap = None
    video = None
    if take.clock is not None:
        video = min(places, key=lambda place: abs(take.clock.to_video(place.start_s) - said_at_s))
        video_gap = abs(take.clock.to_video(video.start_s) - said_at_s)
    if recording_gap <= SAME_PLACE_S and (video_gap is None or recording_gap <= video_gap):
        return recording.said_at_s
    if video is not None and video_gap is not None and video_gap <= SAME_PLACE_S:
        return video.said_at_s
    if recording_gap <= SAME_PLACE_S:
        return recording.said_at_s
    return said_at_s


def _window(take: SceneTake, passage: Passage, longest_s: float = LONGEST_CLIP_S) -> float | None:
    """How long a clip that starts with the passage may run, or None when there is no room."""
    start = passage.start_s
    if any(a - _EPS <= start < b for a, b in take.occupied):
        return None
    room = min([take.take_s, *(a for a, _ in take.occupied if a > start)]) - start
    wanted = max(passage.end_s - start, SHORTEST_CLIP_S)
    length = min(wanted, longest_s, room)
    return round(length, 3) if length >= MIN_CUTAWAY_S - _EPS else None


def _in_the_way(take: SceneTake, passage: Passage) -> str:
    """Why `_window` found no room. Moving a card is no help when the video itself ends.
    ``take_s`` is the end of the speech when the edit has more than one source."""
    ends = take.take_s - passage.start_s < MIN_CUTAWAY_S - _EPS
    return "video_ends" if ends else "no_room"


_KNOWN_PERSON = re.compile(
    r"\b(?:(?:lionel|leo|cristiano|kylian|erling|mohamed|mo|harry|karim|luka|robert|kevin|"
    r"jude)\s+)?"
    r"(?:messi|ronaldo|mbapp[eé]|neymar|haaland|salah|kane|benzema|modri[cć]|"
    r"lewandowski|de bruyne|vin[ií]cius|bellingham|lebron(?:\s+james)?|"
    r"arda(?:\s+g[uü]ler)?|g[uü]ler)"
    # Turkish case endings written without the apostrophe ("Messiyi").
    r"(?:[yn]?[ıiuüea]|[ıiuüea]?n[ıiuü]n|[dt][ea]n?|l[ea])?\b",
    re.I,
)


def _quote_without_person_names(quote: str) -> str:
    """The spoken words with known names replaced. A capital letter alone is not a name: places,
    days and teams carry what the clip should show."""
    return " ".join(_KNOWN_PERSON.sub("someone", quote).split()) or "the spoken passage"


def template_prompt(quote: str) -> str:
    """The fixed prompt used when chat has not stored a passage-specific one."""
    safe = _quote_without_person_names(quote)
    return (
        "Realistic cinematic cutaway for a spoken video. One continuous shot that illustrates "
        f"these words: “{safe}”. One clear subject, one simple action, one setting. Natural "
        "light, shallow depth of field, vertical framing. Any person is anonymous, with no face "
        "in view. No text, captions, logos, brand names or watermarks."
    )


def _prompt(quote: str) -> str:
    return template_prompt(quote)


def ordered_offer_records(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Offer records oldest first, from ``cutaway_offer_ids``. JSONB key order is ignored."""
    if not isinstance(state, dict):
        return []
    offers = state.get(OFFERS_STATE_KEY)
    records: dict[str, dict[str, Any]] = {}
    if isinstance(offers, dict):
        for rec in offers.values():
            if not isinstance(rec, dict):
                continue
            key = str(rec.get("offer_id") or rec.get("cutaway_id") or "")
            if key:
                records[key] = rec
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    started = state.get(OFFER_IDS_STATE_KEY)
    listed = {str(item) for item in started} if isinstance(started, list) else set()
    # Legacy rows written before cutaway_offer_ids stay older than every listed offer.
    for key in sorted(records):
        if key not in listed:
            ordered.append(records[key])
            seen.add(key)
    if isinstance(started, list):
        for item in started:
            key = str(item)
            rec = records.get(key)
            if rec is not None and key not in seen:
                ordered.append(rec)
                seen.add(key)
    return ordered


def newest_offer_for(
    state: dict[str, Any] | None, cutaway_id: uuid.UUID | str
) -> dict[str, Any] | None:
    """The newest stored offer for this passage, independent of JSONB key order."""
    wanted = str(cutaway_id)
    for rec in reversed(ordered_offer_records(state)):
        if rec.get("cutaway_id") == wanted:
            return rec
    return None


def stored_prompt(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, cutaway_id: uuid.UUID
) -> str | None:
    """The prompt chat wrote for this offer, so a later quote keeps the same digest."""
    thread = db.scalar(
        select(CreationThread).where(
            CreationThread.active_plan_item_id == item_id,
            CreationThread.creator_id == owner_id,
        )
    )
    rec = newest_offer_for(thread.state if thread is not None else None, cutaway_id)
    prompt = rec.get("prompt") if isinstance(rec, dict) else None
    return prompt if isinstance(prompt, str) and prompt.strip() else None


def _stored_prompt_version(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, cutaway_id: uuid.UUID
) -> str:
    """Writer version only when chat stored a passage-specific prompt, not the template."""
    thread = db.scalar(
        select(CreationThread).where(
            CreationThread.active_plan_item_id == item_id,
            CreationThread.creator_id == owner_id,
        )
    )
    rec = newest_offer_for(thread.state if thread is not None else None, cutaway_id)
    stored = rec.get("prompt_version") if isinstance(rec, dict) else None
    if stored in {"cutaway-writer.v1", PROMPT_VERSION}:
        return stored
    prompt = rec.get("prompt") if isinstance(rec, dict) else None
    if (
        isinstance(prompt, str)
        and prompt.strip()
        and prompt != template_prompt(rec.get("quote") or "")
    ):
        return "cutaway-writer.v1"
    return PROMPT_VERSION


def _edit(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> SceneTake:
    """The edit's words and cards now. A Montage has no words, and before the first video there is
    nothing to place on."""
    try:
        take = load_take(db, owner_id, item_id)
    except PlacementRefused:
        take = None
    if take is None or take.job_id is None or take.host == "montage":
        raise CutawayRefused(_why_no_edit(db, owner_id, item_id))
    return take


def _why_no_edit(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> str:
    """What to tell her when `scene_placement.editable` finds no edit: scenes say one thing for
    every cause."""
    chats = set(
        db.scalars(
            select(CreationThread.status).where(
                CreationThread.creator_id == owner_id,
                CreationThread.active_plan_item_id == item_id,
            )
        )
    )
    if "archived" in chats and "active" not in chats:
        return "project_archived"
    item = db.get(PlanItem, item_id)
    job = db.get(Job, item.current_job_id) if item and item.current_job_id else None
    return "not_editable" if job and (job.assembly_plan or {}).get("variants") else "no_video"


def _not_found(take: SceneTake) -> CutawayRefused:
    if take.words:
        return CutawayRefused("quote_not_found")
    talking = take.host == "talking"
    return CutawayRefused("talking_words_unavailable" if talking else "words_unavailable")


def _takes(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, cutaway_id: uuid.UUID | None = None
) -> list[GeneratedMediaOperation]:
    statement = (
        select(GeneratedMediaOperation)
        .options(defer(GeneratedMediaOperation.pending_content))  # up to 20 MB each
        .where(
            GeneratedMediaOperation.user_id == owner_id,
            GeneratedMediaOperation.plan_item_id == item_id,
            GeneratedMediaOperation.capability == "video",
            GeneratedMediaOperation.request_metadata.has_key(_FIELD),
        )
        .order_by(GeneratedMediaOperation.created_at, GeneratedMediaOperation.id)
        .execution_options(populate_existing=True)
    )
    if cutaway_id is not None:
        statement = statement.where(
            GeneratedMediaOperation.request_metadata[_FIELD]["id"].astext == str(cutaway_id)
        )
    return list(db.scalars(statement))


def _known_takes(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, cutaway_id: uuid.UUID
) -> list[GeneratedMediaOperation]:
    takes = _takes(db, owner_id, item_id, cutaway_id)
    if not takes:
        raise CutawayRefused("not_found")
    return takes


def _facts(take: GeneratedMediaOperation) -> dict[str, Any]:
    return take.request_metadata[_FIELD]


def _is_making(take: GeneratedMediaOperation) -> bool:
    if take.state != "provider_complete":
        return take.state in _MAKING
    tries = (take.request_metadata.get("admission") or {}).get("tries", 0)
    return take.failure_code is None or (
        take.failure_code == "storage_failed" and tries < MAX_ADMISSION_TRIES
    )


def _wanted(takes: list[GeneratedMediaOperation]) -> GeneratedMediaOperation | None:
    """The take that shows itself once it is ready: the last one she asked for. Every move in the
    edit settles the takes asked for before it."""
    waiting = [t for t in takes if not _facts(t).get("settled") and not _has_failed(t)]
    return waiting[-1] if waiting else None


def _has_failed(take: GeneratedMediaOperation) -> bool:
    if take.state == "ready":
        return take.asset_id is None
    if take.state == "unknown":
        return take.provider_request_id is None  # nothing to ask fal about: it can never arrive
    return not _is_making(take)


def _awaits_placement(takes: list[GeneratedMediaOperation]) -> bool:
    wanted = _wanted(takes)
    return wanted is not None and wanted.state == "ready"


# ── Quote and approval ────────────────────────────────────────────────────────


def quote_cutaway(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    quote: str | None = None,
    said_at_s: float | None = None,
    cutaway_id: uuid.UUID | None = None,
    idea_id: uuid.UUID | None = None,
) -> CutawayQuote:
    """What one tap would buy: the next take for ``quote`` (the place nearest ``said_at_s`` on the
    recording), for a cutaway she already has, or for a joke idea she approved."""
    owned_item(db, owner_id, item_id)
    near_s, within_s = said_at_s, math.inf
    first: dict[str, Any] = {}
    if cutaway_id is not None:
        first = _facts(_known_takes(db, owner_id, item_id, cutaway_id)[0])
        quote, near_s, within_s = first["quote"], first["said_at_s"], SAME_PLACE_S
        idea_id = first.get("idea_id")
    scene = _scene(db, owner_id, item_id)
    idea = None
    if idea_id is not None:
        idea = scene.ideas.get(str(idea_id))
        if idea is None or idea["item_id"] != str(item_id):
            raise CutawayRefused("idea_not_found")
        if idea["status"] != "approved":
            raise CutawayRefused(
                "idea_rejected" if idea["status"] == "rejected" else "idea_not_approved"
            )
        quote, near_s, within_s = idea["quote"], idea["said_at_s"], SAME_PLACE_S
        cutaway_id = uuid.UUID(idea["cutaway_id"])
    quote = " ".join((quote or "").split())
    passage = _find(scene.take, quote, near_s, within_s=within_s)
    if passage is None:
        raise _not_found(scene.take)
    if cutaway_id is None:
        words = " ".join(filter(None, map(word_key, quote.split())))
        said = f"{item_id}:{passage.said_at_s:.2f}:{words}"
        cutaway_id = uuid.uuid5(_NAMESPACE, said)
    takes = _takes(db, owner_id, item_id, cutaway_id)
    if shown := scene.card_of(takes):  # a new take goes where the earlier one plays
        start_s = float(shown[1]["start_s"])
        length_s = min(float(shown[1]["end_s"]) - start_s, LONGEST_CLIP_S)
        if length_s < MIN_CUTAWAY_S - _EPS:
            raise CutawayRefused("card_too_short")
    elif idea is not None:
        start_s, ends_s = scene.joke_window(
            idea, _promised_places(_takes(db, owner_id, item_id), cutaway_id, scene)
        )
        length_s = ends_s - start_s
    else:
        start_s, length_s = scene.take.clock.to_video(passage.start_s), _window(scene.take, passage)
        if length_s is None:
            raise CutawayRefused(_in_the_way(scene.take, passage))
        promised = _promised(_takes(db, owner_id, item_id), cutaway_id, scene)
        length_s = _window(promised, passage)
        if length_s is None:
            raise CutawayRefused("take_in_progress")
    if any(map(_is_making, takes)):
        raise CutawayRefused("take_in_progress")
    if not has_room_sync(db, item_id):
        raise CutawayRefused(VISUALS_FULL)
    if idea is not None:
        _joke_routing(owner_id, scene, idea, start_s, start_s + length_s)
        prompt = idea["prompt"]
    else:
        prompt = stored_prompt(db, owner_id, item_id, cutaway_id) or _prompt(quote)
    short = idea is not None or length_s <= SHORTEST_CLIP_S
    payload = {
        "prompt": prompt,
        "duration": SHORTEST_CLIP_S if short else LONGEST_CLIP_S,
        "resolution": "720p",
        "aspect_ratio": "9:16",
        "audio": False,
    }
    try:
        approved = quote_video_job(HAPPY_WAN_PRIME_T2V, payload).approved_digest
    except VideoJobRefused:
        raise CutawayRefused("budget_unavailable") from None
    start_s, length_s = round(start_s, 3), round(length_s, 3)
    names = {
        "item": str(item_id),
        "cutaway": str(cutaway_id),
        "after": str(takes[-1].id) if takes else None,
        "request": approved,
        "window": [start_s, length_s],
    }
    if idea is not None:
        names["joke"] = [idea["idea_id"], idea["reaction_s"]]
    digest = hashlib.sha256(json.dumps(names, sort_keys=True).encode()).hexdigest()
    return CutawayQuote(
        cutaway_id=cutaway_id,
        quote=quote,
        digest=digest,
        start_s=start_s,
        length_s=length_s,
        payload=payload,
        approved_digest=approved,
        job_id=scene.take.job_id,
        said_at_s=passage.said_at_s,
        replaces_card=bool(shown),
        idea=idea,
    )


def _joke_routing(
    owner_id: uuid.UUID, scene: _Scene, idea: dict[str, Any], start_s: float, end_s: float
) -> None:
    """The registry's own answer for a joke (KRI-1834): its effect must be open and be the one this
    module buys. The prompt stays the approved one, never the registry's."""
    ask = EffectAsk(
        intent="cutaway",
        source_ids=(str(scene.take.job_id),),
        time_range=TimeRange(start_s, end_s),
        visual_connection=f"{idea['object']}: {idea['action']}",
        style="surreal miniature",
        duration_s=SHORTEST_CLIP_S,
        language=scene.take.language or "en",
        brief="joke",
        spoken_words=idea["quote"],
    )
    try:
        effect = suggest_effect(owner_id, ask).effect_id
    except EffectRoutingRefused as exc:
        raise CutawayRefused("unavailable", exc.reason) from None
    if effect != JOKE_EFFECT:
        raise CutawayRefused("unavailable", UnavailableReason.EFFECT_OFF)


def _promised(
    takes: list[GeneratedMediaOperation], cutaway_id: uuid.UUID, scene: _Scene
) -> SceneTake:
    """The edit with the places of other cutaways' paid takes that are still to come."""
    to_speech = scene.take.clock.to_speech
    places = [(to_speech(a), to_speech(b)) for a, b in _promised_places(takes, cutaway_id, scene)]
    return replace(scene.take, occupied=(*scene.take.occupied, *places))


def _promised_places(
    takes: list[GeneratedMediaOperation], cutaway_id: uuid.UUID, scene: _Scene
) -> list[tuple[float, float]]:
    """Where other cutaways' paid takes that are still to come will play, on the video."""
    take = scene.take
    others: dict[str, list[GeneratedMediaOperation]] = {}
    for other in takes:
        if _facts(other)["id"] != str(cutaway_id):
            others.setdefault(_facts(other)["id"], []).append(other)
    places = []
    for waiting in others.values():
        wanted = _wanted(waiting)
        if wanted is None or wanted.state == "unknown":
            continue
        facts = _facts(wanted)
        if joke := scene.ideas.get(facts.get("idea_id")):
            try:
                places.append(scene.joke_window(joke))
            except CutawayRefused:
                pass  # it will not be shown
        elif passage := _find(take, facts["quote"], facts["said_at_s"]):
            if length_s := _window(take, passage):
                start_s = take.clock.to_video(passage.start_s)
                places.append((start_s, start_s + length_s))
    return places


def approve_take(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    digest: str,
    quote: str | None = None,
    said_at_s: float | None = None,
    cutaway_id: uuid.UUID | None = None,
    idea_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Buy the take ``digest`` names, once. The digest is also the take's key, so a repeated tap
    finds the take it already bought. Two taps take turns on the post's row, and the second sees
    what the first bought."""
    owned_item(db, owner_id, item_id)
    _lock(db, owner_id, item_id)
    bought = next((t for t in _takes(db, owner_id, item_id) if t.take_key == digest), None)
    if bought is not None:
        if cutaway_id not in (None, uuid.UUID(_facts(bought)["id"])):
            raise CutawayRefused("quote_changed")
        db.rollback()
        return poll_cutaway(db, owner_id, item_id, uuid.UUID(_facts(bought)["id"]))
    offer = quote_cutaway(
        db,
        owner_id,
        item_id,
        quote=quote,
        said_at_s=said_at_s,
        cutaway_id=cutaway_id,
        idea_id=idea_id,
    )
    if offer.digest != digest:
        raise CutawayRefused("quote_changed")
    facts = {
        "id": str(offer.cutaway_id),
        "quote": offer.quote,
        "said_at_s": offer.said_at_s,
        "replaces_card": offer.replaces_card,
        "prompt_version": _stored_prompt_version(db, owner_id, item_id, offer.cutaway_id),
    }
    if offer.idea is not None:
        facts |= {key: offer.idea[key] for key in ("idea_id", "object", "action")}
        facts["prompt_version"] = JOKE_PROMPT_VERSION
    try:
        submit_video_job(
            db,
            owner_id=owner_id,
            item_id=item_id,
            take_key=digest,
            model=HAPPY_WAN_PRIME_T2V,
            payload=offer.payload,
            approved_digest=offer.approved_digest,
            ctx=RunContext(
                creator_id=str(owner_id),
                plan_item_id=str(item_id),
                job_id=str(offer.job_id),
                request_id=digest[:32],
            ),
            metadata={_FIELD: facts},
        )
    except VisualsFull:
        raise CutawayRefused(VISUALS_FULL) from None
    except VideoJobRefused as exc:
        gone = exc.code == "operation_removed"
        raise CutawayRefused("not_found" if gone else "budget_unavailable") from None
    return read_cutaway(db, owner_id, item_id, offer.cutaway_id)


def _lock(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> None:
    """The creator before the post (`app.db_locks`), as `submit_video_job` takes them."""
    db.get(User, owner_id, with_for_update={"key_share": True}, populate_existing=True)
    db.get(PlanItem, item_id, with_for_update=True, populate_existing=True)


# ── What the edit shows ───────────────────────────────────────────────────────


def _joke_seconds(where: punchline.Room) -> tuple[float, float]:
    return max(where.earliest_s, where.latest_s - punchline.CLIP_S), where.latest_s


def _placed_cards(takes: list[GeneratedMediaOperation]) -> list[str]:
    """Every card Kria placed for these takes. Another card with their file is the creator's."""
    return sorted({c["card_id"] for take in takes for c in _facts(take).get("changes", [])})


@dataclass(frozen=True)
class _Scene:
    """The edit as one read: its words, and its cards and captions on the video's clock."""

    take: SceneTake
    cards: list[dict[str, Any]]
    cues: list[dict[str, Any]]
    # KRI-1826, read only when the project has joke ideas: by id, with the recording's words and
    # the parts of it the video plays. ``cut_pending``: the draft holds a cut only a Save knows.
    ideas: dict[str, dict[str, Any]] = field(default_factory=dict)
    said: list[dict[str, Any]] = field(default_factory=list)
    cut: tuple[punchline.Piece, ...] = ()
    sounds: list[dict[str, Any]] = field(default_factory=list)
    cut_pending: bool = False

    def room(self, idea: dict[str, Any]) -> punchline.Room:
        return punchline.room(joke_anchor(idea), self.said, self.cut)

    def joke_window(
        self, idea: dict[str, Any], promised: list[tuple[float, float]] | None = None
    ) -> tuple[float, float]:
        """Where a joke plays on the video: two seconds that end as the speaker reacts."""
        where = self.room(idea)
        if where.reason is not None:
            raise CutawayRefused(_NO_JOKE_ROOM[where.reason])
        wanted = _joke_seconds(where)
        cards = scene_placement.card_windows(self.take.edit or {})
        window = punchline.fit(wanted, where, cards)
        if window is not None and promised:
            window = punchline.fit(wanted, where, [*cards, *promised])
            if window is None:
                raise CutawayRefused("take_in_progress")
        if window is None:
            raise CutawayRefused("no_room")
        return window

    def place_taken(self, idea: dict[str, Any]) -> bool:
        """Do her other cards leave a joke no place, though there is room for it?"""
        where = self.room(idea)
        cards = scene_placement.card_windows(self.take.edit or {})
        return where.reason is None and punchline.fit(_joke_seconds(where), where, cards) is None

    def out_of_room(
        self, idea: dict[str, Any], card: dict[str, Any], cue: dict[str, Any] | None
    ) -> bool:
        """Is a joke's card or its cue still to be moved or taken out
        (`scene_placement.settle_jokes`)?"""
        if self.cut_pending:
            return False
        where = self.room(idea)
        group = punchline.group_of(idea["cutaway_id"])
        clips = [
            (float(c["start_s"]), float(c["end_s"]))
            for c in self.cards
            if c is card or c.get("effect_group_id") == group
        ]
        return (
            where.reason is not None
            or float(card["start_s"]) < where.earliest_s - _EPS
            or float(card["end_s"]) > where.latest_s + _EPS
            or bool(cue)
            and not any(punchline.starts_in(float(cue["at_s"]), clip) for clip in clips)
        )

    def card_of(
        self, takes: list[GeneratedMediaOperation]
    ) -> tuple[GeneratedMediaOperation, dict[str, Any]] | None:
        by_path = {t.output_path: t for t in takes if t.output_path}
        joke = any(_facts(t).get("idea_id") for t in takes)
        placed = _placed_cards(takes) if joke else ()
        for card in self.cards:
            if (shown := by_path.get(card.get("src_gcs_path"))) and (
                not joke or card["id"] in placed or punchline.is_group(card.get("effect_group_id"))
            ):
                return shown, card
        return None

    def newest_change(self, take: GeneratedMediaOperation) -> dict[str, Any] | None:
        """The newest change whose own card shows ``take``: a copy the creator made of the card is
        not it. When all of them were undone, the draft's own Undo brought the card back, and with
        it the last change."""
        showing = {c["id"] for c in self.cards if c.get("src_gcs_path") == take.output_path}
        changes = [c for c in _facts(take).get("changes", []) if c["card_id"] in showing]
        standing = [change for change in changes if not change["undone"]]
        return max(standing or changes, key=lambda change: change["n"], default=None)

    def standing(self, facts: dict[str, Any], card: dict[str, Any]) -> dict[str, bool]:
        """What ties the card to the words. `needs_review` is one of these becoming false."""
        passage = _find(self.take, facts["quote"], facts["said_at_s"])
        if passage is None:
            return {"said": False, "captioned": False, "covered": False}
        start = self.take.clock.to_video(passage.start_s)
        end = self.take.clock.to_video(passage.end_s)
        caption = " ".join(
            str(cue.get("text") or "")
            for cue in self.cues
            if float(cue["start_s"]) < end - _EPS and float(cue["end_s"]) > start + _EPS
        )
        return {
            "said": True,
            "captioned": bool(spoken_runs(facts["quote"], caption.split())),
            "covered": float(card["start_s"]) - 0.1 <= start < float(card["end_s"]),
        }


def _scene(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> _Scene:
    take = _edit(db, owner_id, item_id)

    def rows(lane: str) -> list[dict[str, Any]]:
        return [row for row in take.edit.get(lane) or [] if isinstance(row, dict)]

    scene = _Scene(take, rows("media_overlays"), rows("caption_cues"))
    ideas = {i["idea_id"]: i for i in idea_records(db.get(CreationThread, take.thread_id))}
    if not ideas or take.host != "talking":
        return scene
    ed = scene_placement.editable(db, owner_id, item_id, lock=False)
    base = scene_placement.projected(db, ed)
    return replace(
        scene,
        ideas=ideas,
        said=punchline.transcript(take.edit.get("overlay_transcript")),
        cut=scene_placement.recording(ed, base.projected),
        sounds=rows("sound_effects"),
        cut_pending=bool((base.prior_payload or {}).get("timeline_slots")),
    )


def idea_records(thread: CreationThread | None) -> list[dict[str, Any]]:
    """The project's joke ideas, oldest first (`services.cutaway_ideas` writes them)."""
    rows = (thread.state or {}).get(IDEAS_STATE_KEY) if thread is not None else None
    return [row for row in rows or [] if isinstance(row, dict)]


def joke_anchor(idea: dict[str, Any]) -> dict[str, Any]:
    """What `punchline.room` needs of an idea. It is kept on the job as well, for the Save."""
    return {
        "quote": idea["quote"],
        "said_at_s": idea["said_at_s"],
        "reaction_s": idea["reaction_s"],
        "rejected": idea["status"] == "rejected",
    }


def write_anchor(
    db: Session,
    item_id: uuid.UUID,
    idea: dict[str, Any],
    takes: list[GeneratedMediaOperation],
) -> None:
    """Under `_lock_video`, in the transaction of the move it describes and after its `_note`.
    ``paths`` and ``cards`` find a joke's card again when a client sent it without its group."""
    item = db.get(PlanItem, item_id)
    job = db.get(Job, item.current_job_id) if item and item.current_job_id else None
    if job is None:
        return
    plan = copy.deepcopy(job.assembly_plan or {})
    anchors, group = plan.setdefault(punchline.FIELD, {}), punchline.group_of(idea["cutaway_id"])
    anchors[group] = {
        **anchors.get(group, {}),
        **joke_anchor(idea),
        "paths": [t.output_path for t in takes if t.output_path],
        "cards": _placed_cards(takes),
    }
    job.assembly_plan = plan
    flag_modified(job, "assembly_plan")


_FAILED_AS = {
    "budget_unavailable": "budget_unavailable",
    "consent_required": "consent_required",
    "storage_failed": "storage_failed",
    VISUALS_FULL: VISUALS_FULL,
}


def _take_view(take: GeneratedMediaOperation) -> dict[str, Any]:
    code, can_choose = None, False
    if _is_making(take):
        state = "making"
    elif take.state == "ready":
        state, can_choose = "ready", take.asset_id is not None
        code = _facts(take).get("refused") if can_choose else "take_removed"
        if not can_choose:
            state = "failed"
    elif take.state == "unknown":
        state, code = (
            ("failed", "clip_lost") if _has_failed(take) else ("unknown", "outcome_unknown")
        )
    else:
        state, can_choose = "failed", take.state == "provider_complete"
        code = _FAILED_AS.get(take.failure_code, "clip_failed")
    reason = None
    if code == "budget_unavailable":
        reason = budget_reason(take.request_metadata.get("ledger_refusal"))
    return {
        "take_id": str(take.id),
        "state": state,
        "code": code,
        "reason": reason,
        "can_choose": can_choose,
        "asset_id": str(take.asset_id) if take.asset_id else None,
        "created_at": take.created_at,
    }


def _view(takes: list[GeneratedMediaOperation], scene: _Scene | None) -> dict[str, Any]:
    shown = scene.card_of(takes) if scene else None
    active, card = shown if shown else (None, None)
    needs_review, change = False, None
    if active is not None:
        facts = _facts(active)
        now = scene.standing(facts, card)
        needs_review = any(was and not now[tie] for tie, was in facts.get("standing", {}).items())
        change = scene.newest_change(active)
    joke = _joke_view(takes, scene, card, active or _wanted(takes) or takes[-1])
    if joke is not None:  # it is moved or taken out by itself, so there is nothing to look over
        needs_review = False
    return {
        "cutaway": True,
        "cutaway_id": _facts(takes[0])["id"],
        "quote": _facts(takes[0])["quote"],
        "pending": any(map(_is_making, takes))
        or (scene is not None and _awaits_placement(takes))
        or bool(joke and joke.pop("unsettled")),
        "needs_review": needs_review,
        "active_take_id": str(active.id) if active else None,
        "card_id": card["id"] if card else None,
        "start_s": card["start_s"] if card else None,
        "end_s": card["end_s"] if card else None,
        "undo_change_id": change["id"] if change else None,
        "takes": [_take_view(take) for take in takes],
        "punchline": joke,
    }


def _joke_view(
    takes: list[GeneratedMediaOperation],
    scene: _Scene | None,
    card: dict[str, Any] | None,
    told: GeneratedMediaOperation,
) -> dict[str, Any] | None:
    """What a joke clip is bound to (KRI-1826), or None for any other clip. ``told`` is the take the
    answer names: an idea edited since it was bought describes another picture."""
    facts = _facts(takes[0])
    if not facts.get("idea_id"):
        return None
    idea = scene.ideas.get(facts["idea_id"]) if scene else None
    where = scene.room(idea) if idea else punchline.Room(reason="unknown")
    group = punchline.group_of(facts["id"])
    sounds = scene.sounds if scene else []
    cue = next((row for row in sounds if row.get("effect_group_id") == group), None)
    allowed, reason = where.reason is None, where.reason
    if idea and allowed and card is None and _placed_cards(takes) and scene.place_taken(idea):
        reason = punchline.PLACE_TAKEN
    return {
        "idea_id": facts["idea_id"],
        "object": _facts(told)["object"],
        "action": _facts(told)["action"],
        "shows": "clip" if card else "speaker",
        "reason": reason,
        "earliest_start_s": where.earliest_s if allowed else None,
        "reaction_at_s": where.latest_s if allowed else None,
        "basis": idea["basis"] if idea else None,
        "cue_id": cue["id"] if cue else None,
        "cue_sound_effect_id": cue.get("sound_effect_id") if cue else None,
        "unsettled": bool(idea and card and scene.out_of_room(idea, card, cue)),
    }


def _scene_or_none(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> _Scene | None:
    """A cutaway outlives its edit: with no edit to place on, its takes can still be listed."""
    try:
        return _scene(db, owner_id, item_id)
    except CutawayRefused:
        return None


def read_cutaway(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, cutaway_id: uuid.UUID
) -> dict[str, Any]:
    takes = _known_takes(db, owner_id, item_id, cutaway_id)
    return _view(takes, _scene_or_none(db, owner_id, item_id))


def list_cutaways(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[dict[str, Any]]:
    owned_item(db, owner_id, item_id)
    cutaways: dict[str, list[GeneratedMediaOperation]] = {}
    for take in _takes(db, owner_id, item_id):
        cutaways.setdefault(_facts(take)["id"], []).append(take)
    scene = _scene_or_none(db, owner_id, item_id) if cutaways else None
    return [_view(takes, scene) for takes in cutaways.values()]


# ── Moves in the edit ─────────────────────────────────────────────────────────


def _lock_video(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> None:
    """For a move in the edit. A worker's write to the video is in before the edit is read, or
    waits until the move is done."""
    _lock(db, owner_id, item_id)
    item = db.get(PlanItem, item_id)
    if item is not None and item.current_job_id is not None:
        db.get(Job, item.current_job_id, with_for_update=True, populate_existing=True)


def _note(db: Session, take: GeneratedMediaOperation, **facts: Any) -> None:
    row = db.get(GeneratedMediaOperation, take.id, with_for_update=True, populate_existing=True)
    row.request_metadata = {**row.request_metadata, _FIELD: {**_facts(row), **facts}}


def poll_cutaway(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    left: Left | None = None,
) -> dict[str, Any]:
    """Put a finished take in the edit, the first time anyone asks after it is ready."""
    owned_item(db, owner_id, item_id)
    if _awaits_placement(_known_takes(db, owner_id, item_id, cutaway_id)):
        _lock_video(db, owner_id, item_id)
        takes = _known_takes(db, owner_id, item_id, cutaway_id)
        if _awaits_placement(takes):
            wanted_id = _wanted(takes).id
            try:
                _show(db, owner_id, item_id, takes, _wanted(takes), by_itself=True, left=left)
            except CutawayRefused as exc:
                db.rollback()
                _lock_video(db, owner_id, item_id)  # the rollback let others go first
                wanted = _wanted(_known_takes(db, owner_id, item_id, cutaway_id))
                still = wanted is not None and wanted.id == wanted_id
                if still and exc.code not in _NO_EDIT:  # an edit may come back
                    _note(db, wanted, settled=True, refused=exc.code)
        db.commit()
    seen = read_cutaway(db, owner_id, item_id, cutaway_id)
    if seen["punchline"] is None or not seen["pending"] or seen["card_id"] is None:
        return seen
    try:
        scene_placement.settle_jokes(db, owner_id, item_id)
    except PlacementRefused:
        db.rollback()
    return read_cutaway(db, owner_id, item_id, cutaway_id)


def choose_take(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    take_id: uuid.UUID,
    left: Left | None = None,
) -> dict[str, Any]:
    owned_item(db, owner_id, item_id)
    _lock_video(db, owner_id, item_id)
    takes = _known_takes(db, owner_id, item_id, cutaway_id)
    chosen = next((take for take in takes if take.id == take_id), None)
    if chosen is None:
        raise CutawayRefused("not_found")
    if not _take_view(chosen)["can_choose"]:
        raise CutawayRefused("take_unavailable")
    if chosen.state == "provider_complete":
        _settle(db, [take for take in takes if take.id != chosen.id])
        _note(db, chosen, settled=False, replaces_card=False)
        retry_generated_storage(db, take_id, owner_id=owner_id, item_id=item_id)
    elif _show(db, owner_id, item_id, takes, chosen, left=left) == BUSY:
        raise CutawayRefused("busy")
    db.commit()
    return read_cutaway(db, owner_id, item_id, cutaway_id)


def _settle(db: Session, takes: list[GeneratedMediaOperation]) -> None:
    for take in takes:
        if not _facts(take).get("settled"):
            _note(db, take, settled=True)


def _leave(
    db: Session,
    shown: tuple[GeneratedMediaOperation, dict[str, Any]] | None,
    left: Left | None = None,
) -> None:
    """Keep where in its video a take started, for when the creator goes back to it."""
    if shown:
        _note(db, shown[0], left_trim_s=_starts_at(shown, left))


def _starts_at(shown: tuple[GeneratedMediaOperation, dict[str, Any]], left: Left | None) -> Any:
    """Where in its video the take on the card starts: where the phone shows it, when the phone
    says so for this take and it starts inside its file, else where the draft has it."""
    take, card = shown
    if left is not None and left.take_id == take.id and left.trim_s < float(take.duration_s) - _EPS:
        return left.trim_s
    return card.get("clip_trim_start_s")


def _fits(take: GeneratedMediaOperation, length_s: Any, trim_s: Any) -> Any:
    """The earlier window, kept inside the take's file from where it starts again."""
    if length_s is None or not trim_s:
        return length_s
    return min(float(length_s), float(take.duration_s) - float(trim_s))


def _in_a_group(owner_id: uuid.UUID, scene: _Scene, card: dict[str, Any]) -> bool:
    """KRI-1819: the picture of a saved moment changes only when the creator accepts the take."""
    return settings.effect_groups_for(owner_id) and any(
        (child.get("ref") or {}).get("row_id") == card["id"]
        for group in scene.take.edit.get(effect_groups.KEY) or []
        for child in group.get("children") or []
    )


def _show(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    takes: list[GeneratedMediaOperation],
    chosen: GeneratedMediaOperation,
    *,
    by_itself: bool = False,
    left: Left | None = None,
) -> Literal["busy"] | None:
    """Make ``chosen`` the card: in place of the take that shows, else over the words. A take that
    was bought to replace a card does not bring one back ``by_itself``."""
    scene = _scene(db, owner_id, item_id)
    shown = scene.card_of(takes)
    idea = scene.ideas.get(_facts(chosen).get("idea_id"))
    if _facts(chosen).get("idea_id") and idea is None:
        raise CutawayRefused("idea_not_found")
    if idea is not None and idea["status"] == "rejected":
        raise CutawayRefused("idea_rejected")
    group = punchline.group_of(idea["cutaway_id"]) if idea else None
    if by_itself and (
        (not shown and _facts(chosen)["replaces_card"])
        or (shown and shown[0].id != chosen.id and _in_a_group(owner_id, scene, shown[1]))
    ):
        _settle(db, takes)
        return None
    if shown and shown[0].id == chosen.id:
        standing = scene.standing(_facts(chosen), shown[1])
        _settle(db, takes)
        _note(db, chosen, settled=True, refused=None, standing=standing)
        return None
    trim_s = float(_facts(chosen).get("left_trim_s") or 0.0)
    before_s = float(shown[1]["end_s"]) - float(shown[1]["start_s"]) if shown else None
    change = {
        "id": str(uuid.uuid4()),
        "n": 1 + sum(len(_facts(take).get("changes", [])) for take in takes),
        "from_take_id": str(shown[0].id) if shown else None,
        "from_length_s": before_s,
        "from_trim_s": _starts_at(shown, left) if shown else None,
        "undone": False,
    }

    def written(card: dict[str, Any]) -> None:
        _settle(db, takes)
        _leave(db, shown, left)
        _note(
            db,
            chosen,
            settled=True,
            refused=None,
            changes=[*_facts(chosen).get("changes", []), {**change, "card_id": str(card["id"])}],
            standing=scene.standing(_facts(chosen), card),
        )
        if idea is not None:
            write_anchor(db, item_id, idea, takes)

    if shown is None and idea is not None:
        start_s, end_s = scene.joke_window(idea)
        placed = _placement(
            scene_placement.place,
            db,
            owner_id,
            item_id,
            asset_id=chosen.asset_id,
            start_s=start_s,
            end_s=end_s,
            clip=True,
            group=group,
            on_write=written,
        )
    elif shown is None:
        facts = _facts(chosen)
        passage = _find(scene.take, facts["quote"], facts["said_at_s"])
        if passage is None:
            raise _not_found(scene.take)
        length_s = _window(scene.take, passage, longest_s=float(chosen.duration_s))
        if length_s is None:
            raise CutawayRefused(_in_the_way(scene.take, passage))
        placed = _placement(
            scene_placement.place,
            db,
            owner_id,
            item_id,
            asset_id=chosen.asset_id,
            start_s=passage.start_s,
            end_s=passage.start_s + length_s,
            clip=True,
            on_write=written,
        )
    else:
        placed = _placement(
            scene_placement.replace,
            db,
            owner_id,
            item_id,
            card_id=str(shown[1]["id"]),
            from_asset_id=None,
            from_path=shown[0].output_path,
            to_asset_id=chosen.asset_id,
            length_s=min(before_s, float(chosen.duration_s) - trim_s),
            trim_start_s=trim_s,
            clip=True,
            group=group,
            on_write=written,
        )
    return BUSY if placed == BUSY else None


def _placement(
    move: Any, db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, **kwargs: Any
) -> Any:
    try:
        return move(db, owner_id, item_id, **kwargs)
    except PlacementRefused as exc:
        if exc.code == "not_editable":
            raise CutawayRefused(_why_no_edit(db, owner_id, item_id)) from None
        known = exc.code == "placement_refused"
        raise CutawayRefused(exc.code if known else "take_unavailable") from None


def undo_change(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    cutaway_id: uuid.UUID,
    change_id: uuid.UUID,
    left: Left | None = None,
) -> dict[str, Any]:
    owned_item(db, owner_id, item_id)
    _lock_video(db, owner_id, item_id)
    takes = _known_takes(db, owner_id, item_id, cutaway_id)
    found = next(
        (
            (take, change)
            for take in takes
            for change in _facts(take).get("changes", [])
            if change["id"] == str(change_id)
        ),
        None,
    )
    if found is None:
        raise CutawayRefused("not_found")
    take, change = found
    scene = _scene(db, owner_id, item_id)
    if scene.newest_change(take) != change:
        if change["undone"]:
            db.rollback()
            return read_cutaway(db, owner_id, item_id, cutaway_id)
        raise CutawayRefused("change_not_current")

    def written(_card: dict[str, Any] | None) -> None:
        _settle(db, takes)
        _leave(db, scene.card_of([take]), left)
        changes = [
            {**c, "undone": True} if c["id"] == change["id"] else c for c in _facts(take)["changes"]
        ]
        _note(db, take, changes=changes)

    group = punchline.group_of(cutaway_id) if _facts(take).get("idea_id") else None
    earlier = next((t for t in takes if str(t.id) == change["from_take_id"]), None)
    if earlier is None or earlier.asset_id is None:  # nothing, or a take deleted from Visuals
        undone = _placement(
            scene_placement.remove,
            db,
            owner_id,
            item_id,
            card_id=change["card_id"],
            clip=True,
            group=group,
            on_write=written,
        )
    else:
        undone = _placement(
            scene_placement.replace,
            db,
            owner_id,
            item_id,
            card_id=change["card_id"],
            from_asset_id=None,
            from_path=take.output_path,
            to_asset_id=earlier.asset_id,
            length_s=_fits(earlier, change["from_length_s"], change["from_trim_s"]),
            trim_start_s=change["from_trim_s"],
            undo=True,
            clip=True,
            group=group,
            on_write=written,
        )
    if undone == BUSY:
        raise CutawayRefused("busy")
    return read_cutaway(db, owner_id, item_id, cutaway_id)
