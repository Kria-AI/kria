"""A generated clip over the creator's own words, from quote to card to undo (KRI-1817).

The wire contract and the failure list are in docs/pipelines/generated-scenes.md, "Generated
cutaways". Every paid take is one operation of `fal_video_jobs`; every move in the edit is one draft
revision of `scene_placement`. This module joins the two and keeps no state of its own: which take
is active is read from the draft, and ``request_metadata["cutaway"]`` on each take holds the rest.

Writes to that field happen under the post's row lock, in the transaction of the draft revision they
describe, so a take can never be placed twice or be marked placed without its card.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, replace
from typing import Any, Literal, NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.agents._runtime import RunContext
from app.config import settings
from app.models import CreationThread, GeneratedMediaOperation, Job, PlanItem, User
from app.services import scene_placement
from app.services.client_protocol import (
    CUTAWAY_CARD_ID_PROTOCOL,
    GENERATED_CUTAWAYS_FEATURE,
    GENERATED_CUTAWAYS_PROTOCOL,
    current_client_features,
    parse_client_features,
)
from app.services.effect_routing import (
    UnavailableReason,
    budget_reason,
    family_unavailable,
    listed,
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
from app.services.scene_placement import BUSY, PlacementRefused
from app.services.scene_set_backend import SceneTake, load_take
from app.services.visual_pool_capacity import VISUALS_FULL, VisualsFull, has_room_sync
from app.text_fold import same_spoken_words, spoken_words, word_key

MIN_CUTAWAY_S = 1.5
SHORTEST_CLIP_S = 2
LONGEST_CLIP_S = 3
# The longest joke after a punchline (KRI-1826). Nothing marks her first reaction frame, so the
# joke ends at her next word, and never later than this: a silent smile after it stays on screen.
JOKE_S = 2.0
# How far from the setup's end a joke may start and still land on the punchline: never before its
# last word (a rounding's worth), and a little later when the creator drags it.
JOKE_EARLY_S = 0.02
JOKE_LATE_S = 0.25
SAME_PLACE_S = 1.0  # a word this far away on the recording was said another time
PROMPT_VERSION = "cutaway-template.v1"
OFFERS_STATE_KEY = "cutaway_offers"
OFFER_IDS_STATE_KEY = "cutaway_offer_ids"
_NAMESPACE = uuid.UUID("3d1f0a52-6c1e-5f0b-9a37-52c5d3a7e911")
_FIELD = "cutaway"
_MAKING = frozenset({"pending", "submitting", "queued"})
_NO_EDIT = frozenset({"not_editable", "no_video", "project_archived"})
_EPS = 1e-3

# How a clip meets the words (KRI-1826): ``cover`` plays over them, ``punchline`` plays after the
# creator-approved setup phrase, up to her next word.
Mode = Literal["cover", "punchline"]
MODES: tuple[Mode, ...] = ("cover", "punchline")


# The registry's text-to-video effects (`effect_routing.EFFECTS`). A clip request names no effect:
# these routes make one kind of clip, so the two ids are one shared purchase switch. Listing either
# opens new clips; only leaving both out closes them.
CUTAWAY_EFFECTS = ("09", "10")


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
    """Does the calling app draw clips, each card naming the clip it buys? The number alone also
    admits another branch's build.

    ``features`` is the calling request's tokens, or a turn's stamped ``client_features``.
    Omitted, the current request's tokens are used.
    """
    declared = current_client_features() if features is None else parse_client_features(features)
    return bool(
        protocol is not None
        and protocol
        >= max(
            GENERATED_CUTAWAYS_PROTOCOL,
            CUTAWAY_CARD_ID_PROTOCOL,
            settings.kria_minimum_client_protocol,
        )
        and GENERATED_CUTAWAYS_FEATURE in declared
    )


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


class Spot(NamedTuple):
    """Where on the speech clock a clip for a passage starts, and how long it may run."""

    start_s: float
    length_s: float


class Passage(NamedTuple):
    """Quoted words the video plays. ``start_s`` and ``end_s`` are on the speech clock
    (`scene_placement.Clock`), ``said_at_s`` is the first word's second on the recording, ``last``
    the index of its last word."""

    start_s: float
    end_s: float
    said_at_s: float
    last: int


class JokeWindow(NamedTuple):
    """Where a joke may sit, on the speech clock (KRI-1826): from the end of the setup's last word
    up to her next word. Placement, review, another version and chat's offer all read this rule."""

    start_s: float
    until_s: float

    def holds(self, clock: Any, start_s: float, end_s: float) -> bool:
        """Does a card from ``start_s`` to ``end_s`` on the video still sit in the window?"""
        at = clock.to_video(self.start_s)
        lands = at - JOKE_EARLY_S <= start_s <= at + JOKE_LATE_S
        return lands and end_s <= clock.to_video(self.until_s) + 0.1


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
    mode: Mode = "cover"
    # A joke is bought only with the prompt chat wrote and she reviewed (KRI-1826).
    joke_unwritten: bool = False
    prompt_version: str = PROMPT_VERSION


def _spoken(word: str) -> str:
    """One word to compare with `same_spoken_words`: "4-3-3," is "433"."""
    return "".join(spoken_words(word))


def _runs(quote: str, words: list[str]) -> list[tuple[int, int]]:
    """First and last index in ``words`` of every place that says ``quote``."""
    keys = [key for key in map(_spoken, quote.split()) if key]
    said = [(i, key) for i, key in enumerate(map(_spoken, words)) if key]
    size = len(keys)
    return [
        (said[at][0], said[at + size - 1][0])
        for at in range(len(said) - size + 1)
        if size and same_spoken_words([key for _, key in said[at : at + size]], keys)
    ]


def _find(
    take: SceneTake, quote: str, near_s: float | None = None, *, within_s: float = SAME_PLACE_S
) -> Passage | None:
    """Where the video says ``quote``: its first place, or the one recorded nearest ``near_s``."""
    places = _places(take, quote)
    if near_s is None:
        return places[0] if places else None
    place = min(places, key=lambda place: abs(place.said_at_s - near_s), default=None)
    return place if place and abs(place.said_at_s - near_s) <= within_s else None


def _places(take: SceneTake, quote: str) -> list[Passage]:
    words = take.words
    return [
        Passage(
            words[a]["start_s"],
            words[b]["end_s"],
            words[a].get("said_at_s", words[a]["start_s"]),
            b,
        )
        for a, b in _runs(quote, [word["text"] for word in words])
    ]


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


def _next_word_s(take: SceneTake, passage: Passage) -> float:
    """When she speaks again after the passage, on the speech clock; the end of the speech when she
    does not. A word timed to start before the passage ends starts when it ends. Nothing else can
    mark her first reaction frame (KRI-1826 gate)."""
    later = (w["start_s"] for w in take.words[passage.last + 1 :])
    return max(passage.end_s, min(later, default=take.take_s))


def joke_window(take: SceneTake, passage: Passage) -> JokeWindow:
    return JokeWindow(passage.end_s, _next_word_s(take, passage))


def _spot(
    take: SceneTake, passage: Passage, mode: Mode = "cover", longest_s: float = LONGEST_CLIP_S
) -> Spot | None:
    """Where a clip for the passage goes, or None when there is no room. A cover starts with the
    first word and runs for the words, at least 2 s; a joke fills its `JokeWindow`, up to 2 s."""
    window = joke_window(take, passage)
    start = window.start_s if mode == "punchline" else passage.start_s
    if any(a - _EPS <= start < b for a, b in take.occupied):
        return None
    room = min([take.take_s, *(a for a, _ in take.occupied if a > start)]) - start
    if mode == "punchline":
        length = min(JOKE_S, longest_s, room, window.until_s - start)
    else:
        length = min(max(passage.end_s - start, SHORTEST_CLIP_S), longest_s, room)
    return Spot(start, round(length, 3)) if length >= MIN_CUTAWAY_S - _EPS else None


def _in_the_way(take: SceneTake, passage: Passage, mode: Mode = "cover") -> str:
    """Why `_spot` found no room. Moving a card is no help when the video itself ends, and none
    when she speaks again too soon after a setup. ``take_s`` is the end of the speech when the edit
    has more than one source."""
    start = passage.end_s if mode == "punchline" else passage.start_s
    if take.take_s - start < MIN_CUTAWAY_S - _EPS:
        return "video_ends"
    if mode == "punchline" and joke_window(take, passage).until_s - start < MIN_CUTAWAY_S - _EPS:
        return "punchline_too_short"
    return "no_room"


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


class Prompt(NamedTuple):
    """A prompt and the version of what wrote it, read from one place so they never disagree."""

    text: str
    version: str


def stored_prompt(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, cutaway_id: uuid.UUID
) -> Prompt | None:
    """The prompt chat wrote for this offer, so a later quote keeps the same digest."""
    thread = db.scalar(
        select(CreationThread).where(
            CreationThread.active_plan_item_id == item_id,
            CreationThread.creator_id == owner_id,
        )
    )
    rec = newest_offer_for(thread.state if thread is not None else None, cutaway_id) or {}
    text, version = rec.get("prompt"), rec.get("prompt_version")
    if not isinstance(text, str) or not text.strip():
        return None
    if not isinstance(version, str) or not version:  # an offer stored before versions were
        version = "cutaway-writer.v1" if text != template_prompt(rec.get("quote") or "") else None
    return Prompt(text, version or PROMPT_VERSION)


def _cutaway_id(item_id: uuid.UUID, passage: Passage, quote: str, mode: Mode) -> uuid.UUID:
    """One clip for these words at this place in each mode: a joke after the words is not the clip
    over them, so the id names the mode, and a card's id says which one it buys."""
    words = " ".join(filter(None, map(word_key, quote.split())))
    said = f"{item_id}:{passage.said_at_s:.2f}:{words}"
    return uuid.uuid5(_NAMESPACE, said + (":punchline" if mode == "punchline" else ""))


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
    mode: Mode | None = None,
) -> CutawayQuote:
    """What one tap would buy: the next take for ``quote`` (the place nearest ``said_at_s`` on the
    recording), or for a cutaway she already has. With words, ``cutaway_id`` is the card's own id
    and decides the mode; words alone, without ``mode``, are covered."""
    owned_item(db, owner_id, item_id)
    near_s, within_s = said_at_s, math.inf
    first: dict[str, Any] = {}
    known = _takes(db, owner_id, item_id, cutaway_id) if cutaway_id is not None else []
    if known or (cutaway_id is not None and quote is None):
        first = _facts(_known_takes(db, owner_id, item_id, cutaway_id)[0])
        quote, near_s, within_s = first["quote"], first["said_at_s"], SAME_PLACE_S
        mode = first.get("mode", "cover")
    quote = " ".join((quote or "").split())
    scene = _scene(db, owner_id, item_id)
    passage = _find(scene.take, quote, near_s, within_s=within_s)
    if passage is None:
        raise _not_found(scene.take)
    if cutaway_id is None:
        mode = mode or "cover"
        cutaway_id = _cutaway_id(item_id, passage, quote, mode)
    elif not first:  # a card for words not bought yet buys the clip its id names, and no other
        card_id = cutaway_id
        mode = next(
            (
                m
                for m in MODES
                if mode in (None, m) and _cutaway_id(item_id, passage, quote, m) == card_id
            ),
            None,
        )
        if mode is None:
            raise CutawayRefused("quote_changed")
    takes = known or _takes(db, owner_id, item_id, cutaway_id)
    if shown := scene.card_of(takes):  # a new take goes where the earlier one plays
        start_s = float(shown[1]["start_s"])
        length_s = min(float(shown[1]["end_s"]) - start_s, LONGEST_CLIP_S)
        if mode == "punchline" and not scene.standing(_facts(shown[0]), shown[1])["covered"]:
            raise CutawayRefused("joke_out_of_place")
        if length_s < MIN_CUTAWAY_S - _EPS:
            raise CutawayRefused("card_too_short")
    else:
        spot = _spot(scene.take, passage, mode)
        if spot is None:
            raise CutawayRefused(_in_the_way(scene.take, passage, mode))
        promised = _promised(_takes(db, owner_id, item_id), cutaway_id, scene.take)
        spot = _spot(promised, passage, mode)
        if spot is None:
            raise CutawayRefused("take_in_progress")
        start_s, length_s = scene.take.clock.to_video(spot.start_s), spot.length_s
    if any(map(_is_making, takes)):
        raise CutawayRefused("take_in_progress")
    if not has_room_sync(db, item_id):
        raise CutawayRefused(VISUALS_FULL)
    prompt = stored_prompt(db, owner_id, item_id, cutaway_id)
    if prompt is None and first.get("prompt"):  # the offer was trimmed: the take keeps its prompt
        prompt = Prompt(first["prompt"], first.get("prompt_version") or PROMPT_VERSION)
    payload = {
        "prompt": prompt.text if prompt else _prompt(quote),
        "duration": SHORTEST_CLIP_S if length_s <= SHORTEST_CLIP_S else LONGEST_CLIP_S,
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
        mode=mode,
        joke_unwritten=mode == "punchline" and prompt is None,
        prompt_version=prompt.version if prompt else PROMPT_VERSION,
    )


def _promised(
    takes: list[GeneratedMediaOperation], cutaway_id: uuid.UUID, take: SceneTake
) -> SceneTake:
    """The edit with the places of other cutaways' paid takes that are still to come."""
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
        if passage := _find(take, facts["quote"], facts["said_at_s"]):
            if spot := _spot(take, passage, facts.get("mode", "cover")):
                places.append((spot.start_s, spot.start_s + spot.length_s))
    return replace(take, occupied=(*take.occupied, *places))


def approve_take(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    digest: str,
    quote: str | None = None,
    said_at_s: float | None = None,
    cutaway_id: uuid.UUID | None = None,
    mode: Mode | None = None,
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
        db, owner_id, item_id, quote=quote, said_at_s=said_at_s, cutaway_id=cutaway_id, mode=mode
    )
    if offer.digest != digest:
        raise CutawayRefused("quote_changed")
    if offer.joke_unwritten:
        raise CutawayRefused("joke_not_written")
    facts = {
        "id": str(offer.cutaway_id),
        "quote": offer.quote,
        "said_at_s": offer.said_at_s,
        "replaces_card": offer.replaces_card,
        "prompt_version": offer.prompt_version,
        **(
            {"mode": offer.mode, "prompt": offer.payload["prompt"]} if offer.mode != "cover" else {}
        ),
    }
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


@dataclass(frozen=True)
class _Scene:
    """The edit as one read: its words, and its cards and captions on the video's clock."""

    take: SceneTake
    cards: list[dict[str, Any]]
    cues: list[dict[str, Any]]

    def card_of(
        self, takes: list[GeneratedMediaOperation]
    ) -> tuple[GeneratedMediaOperation, dict[str, Any]] | None:
        by_path = {t.output_path: t for t in takes if t.output_path}
        for card in self.cards:
            if shown := by_path.get(card.get("src_gcs_path")):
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
        card_start = float(card["start_s"])
        if facts.get("mode") == "punchline":
            window = joke_window(self.take, passage)
            covered = window.holds(self.take.clock, card_start, float(card["end_s"]))
        else:
            covered = card_start - 0.1 <= start < float(card["end_s"])
        caption = " ".join(
            str(cue.get("text") or "")
            for cue in self.cues
            if float(cue["start_s"]) < end - _EPS and float(cue["end_s"]) > start + _EPS
        )
        return {
            "said": True,
            "captioned": bool(_runs(facts["quote"], caption.split())),
            "covered": covered,
        }

    def baseline(self, facts: dict[str, Any], card: dict[str, Any]) -> dict[str, bool]:
        """The ties a new take of the card keeps. A joke out of its `JokeWindow` is never the
        baseline, so no take chosen or finished there clears `needs_review`."""
        ties = self.standing(facts, card)
        return {**ties, "covered": True} if facts.get("mode") == "punchline" else ties


def _scene(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> _Scene:
    take = _edit(db, owner_id, item_id)

    def rows(lane: str) -> list[dict[str, Any]]:
        return [row for row in take.edit.get(lane) or [] if isinstance(row, dict)]

    return _Scene(take, rows("media_overlays"), rows("caption_cues"))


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
    return {
        "cutaway": True,
        "cutaway_id": _facts(takes[0])["id"],
        "quote": _facts(takes[0])["quote"],
        "pending": any(map(_is_making, takes)) or (scene is not None and _awaits_placement(takes)),
        "needs_review": needs_review,
        "active_take_id": str(active.id) if active else None,
        "card_id": card["id"] if card else None,
        "start_s": card["start_s"] if card else None,
        "end_s": card["end_s"] if card else None,
        "undo_change_id": change["id"] if change else None,
        "takes": [_take_view(take) for take in takes],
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
    if by_itself and not shown and _facts(chosen)["replaces_card"]:
        _settle(db, takes)
        return None
    if shown and shown[0].id == chosen.id:
        standing = scene.baseline(_facts(chosen), shown[1])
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
            standing=scene.baseline(_facts(chosen), card),
        )

    if shown is None:
        facts = _facts(chosen)
        passage = _find(scene.take, facts["quote"], facts["said_at_s"])
        if passage is None:
            raise _not_found(scene.take)
        mode = facts.get("mode", "cover")
        spot = _spot(scene.take, passage, mode, longest_s=float(chosen.duration_s))
        if spot is None:
            raise CutawayRefused(_in_the_way(scene.take, passage, mode))
        placed = _placement(
            scene_placement.place,
            db,
            owner_id,
            item_id,
            asset_id=chosen.asset_id,
            start_s=spot.start_s,
            end_s=spot.start_s + spot.length_s,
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

    earlier = next((t for t in takes if str(t.id) == change["from_take_id"]), None)
    if earlier is None or earlier.asset_id is None:  # nothing, or a take deleted from Visuals
        undone = _placement(
            scene_placement.remove,
            db,
            owner_id,
            item_id,
            card_id=change["card_id"],
            clip=True,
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
            on_write=written,
        )
    if undone == BUSY:
        raise CutawayRefused("busy")
    return read_cutaway(db, owner_id, item_id, cutaway_id)
