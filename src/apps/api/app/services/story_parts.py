"""Story parts: a creator's media split into the stretches of the day it was filmed in.

Prod thread b44103a6 (2026-12-15): 10 Salzburg/stadium photos and 6 Linz videos from one away
trip. Nobody stated an order, so the phone montage played them in upload order with the photos
spread evenly, and the morning market ended up between the goals. Capture time and place were on
every item and went unused.

``segment_story_parts`` is the one rule: dated items are sorted by when they were filmed and cut
into parts where more than ``SPLIT_GAP`` passes between two of them or the place changes; an
undated item plays where its camera number puts it among the dated ones, else at the end of the
part it looks most like (prod thread b165db1a). ``default_order`` is the order nobody chose
(``STORY_PARTS_ORDER_ENABLED``): the parts in time order, exactly as the unified montage plays
it; with nothing dated, the planner's own story order where it may stand (``planner_ids``, prod
thread 88edb12f). The clip-order card, the ledger the card projects and the montage planner all
read it from here, over what the draft plays (``played_inputs``), so the card shows the order
that plays.

No model call. The one query, the item's Visuals (``_pool_query``), runs only in the loaders.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal, TypeVar

import structlog
from pydantic import BaseModel, ConfigDict, field_validator

from app.text_fold import loose_text, loose_words

log = structlog.get_logger()

SPLIT_GAP = timedelta(hours=2)

PartBasis = Literal["time_gap", "place_change", "visual", "attachment"]
# Why an undated item plays where it does: its camera number sits there among the dated items',
# it looks like the part, or nothing places it and it ends the last part.
Placement = Literal["camera_number", "looks_like", "last_part"]

_T = TypeVar("_T")

# Words that say nothing about where a shot was, so they never make two items "look alike".
_STOP_WORDS = frozenset(
    "a an and at by for from in into of on or out the to under with over near "
    "people person group crowd shot view scene".split()
)


def story_parts_order_on() -> bool:
    """``STORY_PARTS_ORDER_ENABLED``: an order nobody stated plays part by part in filming time.
    Off = the upload order, with Visuals spread between the clips, byte-identical."""
    from app.config import settings  # noqa: PLC0415

    return bool(settings.story_parts_order_enabled)


# The iPhone's own file name, as the app sends it (`<asset id>-IMG_7332.HEIC`, `IMG_E7332.JPG`
# once edited): one counter numbers every photo and video in the order they were taken.
_CAMERA_NAME = re.compile(r"(?:^|[^A-Za-z0-9])IMG_E?(\d{4})\.[A-Za-z0-9]+$")


def camera_number(filename: object) -> int | None:
    """The camera's sequence number in an iPhone file name (``IMG_7332.HEIC`` -> 7332), else
    None (a saved image, a screenshot, a renamed file)."""
    found = _CAMERA_NAME.search(filename) if isinstance(filename, str) else None
    return int(found.group(1)) if found else None


class MediaRecord(BaseModel):
    """What segmentation reads about one item: a clip or a Visuals-pool photo or video.

    ``media_id`` is the id the card, the ledger and the render contract use (``asset-<uuid>`` for
    a Visual). ``place`` is the geocoded label (``ClipPlace.label``), ``theme`` the clip record's
    setting, else its subject. ``camera_number`` is the number in its file name
    (``camera_number``). ``city`` is the place without its neighbourhood (``city_of``): what a
    part's own search may say of where it was filmed.
    """

    model_config = ConfigDict(frozen=True)

    media_id: str
    kind: Literal["video", "image"] = "video"
    capture_time: datetime | None = None
    place: str | None = None
    theme: str = ""
    camera_number: int | None = None
    city: str | None = None

    @field_validator("capture_time", mode="after")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        # A naive time cannot be ordered against an aware one; it is "undated", like
        # `ClipCapture` treats it at upload.
        return value if value is None or value.tzinfo is not None else None


class StoryPart(BaseModel):
    part_id: str
    media_ids: list[str]
    start_at: datetime | None = None
    end_at: datetime | None = None
    place: str | None = None
    theme: str = ""
    basis: PartBasis
    creator_label: str | None = None
    context_known: bool = False
    # Undated members -> why they play where they do (``Placement``).
    placed: dict[str, Placement] = {}
    # The members' most common city (``city_of``), never their neighbourhood. Kept out of the
    # plan's record: only a part's own search reads it (KRI-1859).
    city: str | None = None

    @property
    def label(self) -> str | None:
        """The part's name on the card: the creator's words, else the place without its country."""
        if self.creator_label:
            return self.creator_label
        if not self.place:
            return None
        parts = [part.strip() for part in self.place.split(",") if part.strip()]
        return ", ".join(parts[:2]) or None


def _place_key(place: str | None) -> str | None:
    return (loose_text(place) or None) if place else None


def content_words(text: str) -> frozenset[str]:
    """The folded words of ``text`` that can say what a shot shows (three letters or more, not
    a stop word)."""
    return frozenset(w for w in loose_words(text) if len(w) > 2 and w not in _STOP_WORDS)


def _most_common(values: Iterable[str | None]) -> str | None:
    counts = Counter(value for value in values if value)
    if not counts:
        return None
    top = max(counts.values())
    return next(value for value in counts if counts[value] == top)


def segment_story_parts(items: Sequence[MediaRecord]) -> list[StoryPart]:
    """``items`` (in upload order) as story parts, in the order they play.

    With fewer than two dated items there is no filming order to follow: one ``attachment`` part
    holds everything in upload order. Otherwise the dated items, sorted by capture time (camera
    number, then upload order, on a tie), start a new part where the gap to the previous one is
    over ``SPLIT_GAP`` (``time_gap``) or where the place changes (``place_change``). A place
    change between two placed items is cut at the largest gap between them, so an item with no
    place goes with the side it was filmed closer to.

    An undated item (prod thread b165db1a: library photos whose capture never reached the
    server) plays where its camera number puts it, right after the dated item numbered just
    below it (before the one just above when nothing is below), when the dated items' numbers
    can be trusted (``_numbers_follow_time``); where those two neighbours sit in different parts
    it joins the one it looks more like, the earlier on a tie. Otherwise it ends the part whose
    dated items' themes share the most words with its own, the last part when none share any:
    where it was filmed inside the part is not known, so it never splits two moments that are.
    A repeated media id counts once, at its first position.
    """
    seen: set[str] = set()
    records = [r for r in items if not (r.media_id in seen or seen.add(r.media_id))]
    if not records:
        return []
    upload = {record.media_id: index for index, record in enumerate(records)}
    timed = [record for record in records if record.capture_time is not None]
    if len(timed) < 2:
        return [_part("p1", records, records, "attachment")]
    numbered = _numbers_follow_time(timed, records)

    def number(record: MediaRecord) -> float:
        return record.camera_number if numbered and record.camera_number is not None else math.inf

    dated = sorted(
        timed, key=lambda record: (record.capture_time, number(record), upload[record.media_id])
    )
    starts: dict[int, PartBasis] = {0: "time_gap"}
    for k in range(1, len(dated)):
        if dated[k].capture_time - dated[k - 1].capture_time > SPLIT_GAP:  # type: ignore[operator]
            starts[k] = "time_gap"
    runs = sorted(starts)
    for begin, end in zip(runs, [*runs[1:], len(dated)], strict=True):
        placed = [k for k in range(begin, end) if _place_key(dated[k].place)]
        for a, b in zip(placed, placed[1:], strict=False):
            if _place_key(dated[a].place) == _place_key(dated[b].place):
                continue
            cut = max(
                range(a + 1, b + 1),
                key=lambda k: (dated[k].capture_time - dated[k - 1].capture_time, -k),  # type: ignore[operator]
            )
            starts[cut] = "place_change"

    bounds = sorted(starts)
    groups = [
        list(dated[begin:end]) for begin, end in zip(bounds, [*bounds[1:], len(dated)], strict=True)
    ]
    part_of = {record.media_id: g for g, group in enumerate(groups) for record in group}
    themes = [content_words(" ".join(record.theme for record in group)) for group in groups]
    # A dated item sorts by its own time; an undated one by its neighbour's, just after it (1)
    # or just before it (-1); one nothing places, after every dated item of its part.
    keys: dict[str, tuple] = {
        record.media_id: (0, record.capture_time, 0, number(record), upload[record.media_id])
        for record in dated
    }
    members: list[list[MediaRecord]] = [list(group) for group in groups]
    placements: list[dict[str, Placement]] = [{} for _ in groups]
    by_number = sorted((r for r in dated if r.camera_number is not None), key=number)
    for record in records:
        if record.capture_time is not None:
            continue
        words = content_words(record.theme)
        scores = [len(words & theme) for theme in themes]
        neighbours = _camera_neighbours(record, by_number) if numbered else None
        if neighbours is not None:
            below, above = neighbours
            if below is not None and (
                above is None
                or part_of[below.media_id] == part_of[above.media_id]
                or scores[part_of[below.media_id]] >= scores[part_of[above.media_id]]
            ):
                anchor, side = below, 1
            else:
                anchor, side = above, -1
            g = part_of[anchor.media_id]  # type: ignore[union-attr]
            keys[record.media_id] = (
                0,
                anchor.capture_time,  # type: ignore[union-attr]
                side,
                record.camera_number,
                upload[record.media_id],
            )
            placements[g][record.media_id] = "camera_number"
        else:
            best = max(scores)
            g = scores.index(best) if best else len(groups) - 1
            keys[record.media_id] = (1, upload[record.media_id])
            placements[g][record.media_id] = "looks_like" if best else "last_part"
        members[g].append(record)

    parts: list[StoryPart] = []
    for index, (begin, group) in enumerate(zip(bounds, members, strict=True)):
        ordered = sorted(group, key=lambda record: keys[record.media_id])
        part = _part(f"p{index + 1}", ordered, group, starts[begin])
        parts.append(part.model_copy(update={"placed": placements[index]}))
    return parts


def _numbers_follow_time(dated: Sequence[MediaRecord], records: Sequence[MediaRecord]) -> bool:
    """The camera numbers can place an undated item: at least two dated items carry one, and
    sorted by capture time their numbers only go up (one phone, one camera roll, no wrap). A
    number shared, or one that goes down, means two devices or a renamed file: never guessed
    from."""
    numbered = sorted(
        (r for r in dated if r.camera_number is not None),
        key=lambda r: (r.capture_time, r.camera_number),
    )
    numbers = [r.camera_number for r in numbered]
    return (
        len(numbers) >= 2
        and all(a < b for a, b in zip(numbers, numbers[1:], strict=False))  # type: ignore[operator]
        and len({r.camera_number for r in records if r.camera_number is not None})
        == sum(1 for r in records if r.camera_number is not None)
    )


def _camera_neighbours(
    record: MediaRecord, by_number: Sequence[MediaRecord]
) -> tuple[MediaRecord | None, MediaRecord | None] | None:
    """The dated items numbered just below and just above ``record`` (``by_number`` is the dated
    numbered items in number order), or None when it has no number or its number is far outside
    theirs (a photo from another day is not read as one of this trip's)."""
    n = record.camera_number
    if n is None:
        return None
    low, high = by_number[0].camera_number, by_number[-1].camera_number
    span = max(high - low, 1)  # type: ignore[operator]
    if not low - span <= n <= high + span:  # type: ignore[operator]
        return None
    below = next((r for r in reversed(by_number) if r.camera_number < n), None)  # type: ignore[operator]
    above = next((r for r in by_number if r.camera_number > n), None)  # type: ignore[operator]
    return (below, above) if below is not None or above is not None else None


def _part(
    part_id: str, ordered: Sequence[MediaRecord], members: Sequence[MediaRecord], basis: PartBasis
) -> StoryPart:
    times = [record.capture_time for record in members if record.capture_time is not None]
    by_time = sorted(members, key=lambda record: (record.capture_time is None, record.capture_time))
    place = _most_common(record.place for record in by_time)
    return StoryPart(
        part_id=part_id,
        media_ids=[record.media_id for record in ordered],
        start_at=min(times) if times else None,
        end_at=max(times) if times else None,
        place=place,
        theme=_most_common(record.theme for record in by_time) or "",
        basis=basis,
        context_known=place is not None,
        city=_most_common(record.city for record in by_time),
    )


def scatter(items: Sequence[_T], extras: Sequence[_T]) -> list[_T]:
    """Spread ``extras`` evenly between ``items``; the first stays an item.

    Extra ``j`` of ``m`` goes after ``round((j + 1) * n / (m + 1))`` of the ``n`` items (at least
    one), so 6 clips and 2 photos read C C P C C P C C.
    """
    n, m = len(items), len(extras)
    after = [max(1, int(math.floor((j + 1) * n / (m + 1) + 0.5))) for j in range(m)]
    merged: list[_T] = []
    pending = list(zip(after, extras, strict=True))
    for index, item in enumerate(items, start=1):
        merged.append(item)
        while pending and pending[0][0] <= index:
            merged.append(pending.pop(0)[1])
    merged.extend(extra for _slot, extra in pending)
    return merged


def story_order(
    clips: Sequence[MediaRecord], visuals: Sequence[MediaRecord]
) -> list[StoryPart] | None:
    """The parts the clips and Visuals play in, or None when fewer than two of them are dated
    (then nothing has a filming order and the upload order stands). An undated Visual is in a
    part like an undated clip (prod thread b165db1a: spread evenly over the whole list, two
    stadium photos played among the morning market's)."""
    parts = segment_story_parts([*clips, *visuals])
    return parts if parts and parts[0].basis != "attachment" else None


_STORY_DIRECTIONS = frozenset({"guided_story", "text_explainer"})


def planner_ids(strategy: Mapping[str, Any] | None) -> tuple[str, ...]:
    """The planner's own ordered pick, when it may stand as the story order nobody stated.

    Prod thread 88edb12f: library-reused media carry no capture time, so no story parts form, and
    the planner had listed its pick as the story it described (daytime market, night walk,
    stadium). That list is inferred, not asked for (`main_creator.txt` never asks for an order),
    so it counts only for a story the model both picked and described: ``selection_author``
    "model" over a ``selected`` scope, a guided story or explainer direction with a
    ``story_structure``, and nothing else ordering it (an ordering choice, an order row, an
    editorial plan). Empty otherwise."""
    if not isinstance(strategy, Mapping):
        return ()
    intents = strategy.get("resolved_clip_intents")
    if (
        strategy.get("selection_author") != "model"
        or strategy.get("media_scope") != "selected"
        or strategy.get("direction") not in _STORY_DIRECTIONS
        or not strategy.get("story_structure")
        or strategy.get("ordering_choice") is not None
        or strategy.get("editorial_plan") is not None
        or any(
            isinstance(intent, Mapping) and intent.get("op") == "order"
            for intent in (intents if isinstance(intents, list) else ())
        )
    ):
        return ()
    return tuple(dict.fromkeys(str(m) for m in strategy.get("selected_media_ids") or () if m))


def planner_order(items: Sequence[MediaRecord], listed: Sequence[str]) -> list[str] | None:
    """``items`` in the order the planner listed them (``planner_ids``), or None when it lists
    fewer than two of them.

    An item it did not list (a photo ``turn_visuals`` keeps that the pick left out) plays after
    the listed item whose theme shares the most words with its own, the earlier one on a tie, as
    ``segment_story_parts`` joins an undated item to the part it looks like. One that shares no
    word plays before the next listed item it was uploaded beside (a camera roll is added in the
    order it was shot), else after the previous one, else last."""
    ids = [record.media_id for record in items]
    known = set(ids)
    rank = {
        media_id: i for i, media_id in enumerate(m for m in dict.fromkeys(listed) if m in known)
    }
    if len(rank) < 2:
        return None
    words = {record.media_id: content_words(record.theme) for record in items}
    before: dict[str, list[str]] = {}
    after: dict[str, list[str]] = {}
    last: list[str] = []
    for index, media_id in enumerate(ids):
        if media_id in rank:
            continue
        shared, _earlier, anchor = max(
            (len(words[media_id] & words[other]), -rank[other], other) for other in rank
        )
        if shared:
            after.setdefault(anchor, []).append(media_id)
            continue
        nxt = next((m for m in ids[index + 1 :] if m in rank), None)
        prev = next((m for m in reversed(ids[:index]) if m in rank), None)
        if nxt is not None:
            before.setdefault(nxt, []).append(media_id)
        elif prev is not None:
            after.setdefault(prev, []).append(media_id)
        else:
            last.append(media_id)
    order: list[str] = []
    for media_id in sorted(rank, key=rank.__getitem__):
        order.extend([*before.get(media_id, ()), media_id, *after.get(media_id, ())])
    return [*order, *last]


DefaultBasis = Literal["attachment", "story_parts", "planner_order", "capture_time"]


def default_order(
    clips: Sequence[MediaRecord],
    visuals: Sequence[MediaRecord],
    *,
    enabled: bool,
    planner: Sequence[str] = (),
    capture_asked: bool = False,
) -> tuple[list[str], list[StoryPart], DefaultBasis]:
    """The order nobody chose: ``(media ids, parts, basis)``.

    ``enabled`` (``story_parts_order_on``): the story parts in time order, every Visual in one;
    with fewer than two dated items the planner's story order
    (``planner_order`` over ``planner``, ``planner_ids``), else the clips in upload order with
    every Visual spread between them (the unified montage's own default, KRI-217). Off: the clips
    in upload order only, the order the clip-order card listed before story parts.

    ``capture_asked`` (the brief asks for filming order): the montage's own capture order
    (``unified_montage._order``), which the render contract pins: clips and dated Visuals by
    capture time, undated clips in their upload slot, undated Visuals spread between them. The
    parts only name them.
    """
    clip_ids = [record.media_id for record in clips]
    if not enabled:
        return clip_ids, [], "attachment"
    if capture_asked:
        from app.services.clip_facts import order_by_capture_time  # noqa: PLC0415

        timed = [*clips, *(v for v in visuals if v.capture_time is not None)]
        chronology = order_by_capture_time(
            [record.media_id for record in timed],
            {r.media_id: r.capture_time for r in timed if r.capture_time is not None},
        )
        if chronology.basis == "capture_time":
            undated = [record.media_id for record in visuals if record.capture_time is None]
            named = story_order(clips, [v for v in visuals if v.capture_time is not None])
            return scatter(chronology.ordered_ids, undated), named or [], "capture_time"
    parts = story_order(clips, visuals)
    if parts is None:
        listed = planner_order([*clips, *visuals], planner) if planner else None
        if listed is not None:
            return listed, [], "planner_order"
        return scatter(clip_ids, [record.media_id for record in visuals]), [], "attachment"
    return [media_id for part in parts for media_id in part.media_ids], parts, "story_parts"


def label_parts(parts: Sequence[StoryPart], labels: Mapping[str, str]) -> list[StoryPart]:
    """``parts`` with the creator's words for each (``creator_label``, KRI-1816): the words most of
    its media carry, by media id (``story_context_ask.creator_labels``), so a part of the played
    selection is named like the part of the whole day she answered for. Unnamed parts as given."""
    named: list[StoryPart] = []
    for part in parts:
        words = _most_common(labels.get(media_id) for media_id in part.media_ids)
        named.append(
            part.model_copy(update={"creator_label": words, "context_known": True})
            if words
            else part
        )
    return named


def part_labels(parts: Sequence[StoryPart]) -> dict[str, str]:
    """media id -> its part's name, for the parts that have one (two or more parts only: one part
    is the whole video and names nothing)."""
    if len(parts) < 2:
        return {}
    return {media_id: part.label for part in parts if part.label for media_id in part.media_ids}


# ── records from stored rows ───────────────────────────────────────────────────────────────────
#
# The montage planner builds its records from `UnifiedClip`s (`unified_montage._story_record`);
# these build the same records from the rows the card and the ledger read. Same sources: a clip's
# time and place come from its facts, only with clip facts on; a Visual's from its own capture.


def theme_of(analysis: object) -> str:
    """The clip record's setting, else its subject (a photo's record has no ``understanding``)."""
    if not isinstance(analysis, Mapping):
        return ""
    understanding = analysis.get("understanding")
    if isinstance(understanding, Mapping):
        setting = understanding.get("setting")
        if isinstance(setting, str) and setting.strip():
            return " ".join(setting.split())
    for key in ("subject", "description"):
        value = analysis.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return ""


def place_of(facts: Iterable[Any]) -> str | None:
    """The geocoded place among ``facts`` (``ClipFact`` or its prompt dict), else None."""
    for fact in facts:
        row = fact.prompt_dict() if hasattr(fact, "prompt_dict") else fact
        if isinstance(row, Mapping) and row.get("kind") == "place" and row.get("value"):
            return str(row["value"])
    return None


def assignment_record(row: Mapping[str, Any], *, facts_on: bool) -> MediaRecord | None:
    """A ``clip_assignments`` row as a record, as ``_unified_montage_clips`` reads it."""
    from app.services.clip_facts import (  # noqa: PLC0415
        assignment_facts,
        capture_time_from_facts,
        facts_for_prompt,
    )

    media_id = row.get("media_id")
    if not isinstance(media_id, str) or not media_id:
        return None
    facts = facts_for_prompt(assignment_facts(row)) if facts_on else []
    return MediaRecord(
        media_id=media_id,
        kind="image" if row.get("kind") == "image" else "video",
        capture_time=capture_time_from_facts(facts),
        place=place_of(facts),
        theme=theme_of(row.get("analysis")),
        camera_number=camera_number(row.get("source_filename")),
    )


def _get(row: object, key: str) -> Any:
    return row.get(key) if isinstance(row, Mapping) else getattr(row, key, None)


def pool_media_id(row: object) -> str:
    """A Visuals row's id as the card and the ledger use it: a snapshot row's own ``asset-`` id,
    a ``PlanItemAsset``'s ``asset-<uuid>``."""
    if isinstance(row, Mapping):
        return str(row.get("media_id") or "")
    return f"asset-{row.id}"  # type: ignore[attr-defined]


def pool_record(row: object) -> MediaRecord:
    """A Visuals row (``PlanItemAsset`` or a media-snapshot row) as a record, as
    ``generative_build.unified_visual`` reads it."""
    from app.services.clip_facts import visual_capture_time  # noqa: PLC0415

    capture = _get(row, "capture")
    return MediaRecord(
        media_id=pool_media_id(row),
        kind="image" if _get(row, "kind") == "image" else "video",
        capture_time=visual_capture_time(capture),
        place=visual_place(capture),
        theme=theme_of(_get(row, "analysis")),
        camera_number=camera_number(_get(row, "source_filename")),
    )


def city_of(capture: object) -> str | None:
    """The city and country the phone geocoded (``ClipCapture.place``), never the neighbourhood,
    else None: without a city nothing says where a part was (a country alone is no place)."""
    from app.kria.media_sources import ClipCapture  # noqa: PLC0415

    if not isinstance(capture, ClipCapture):
        try:
            capture = ClipCapture.model_validate(capture) if isinstance(capture, Mapping) else None
        except ValueError:
            return None
    place = getattr(capture, "place", None)
    if place is None or not place.locality:
        return None
    return ", ".join(dict.fromkeys(part for part in (place.locality, place.country) if part))


def visual_place(capture: object) -> str | None:
    """Where a Visual was taken, from its own capture blob (never its analysis)."""
    from app.services.clip_facts import slide_asset_facts  # noqa: PLC0415

    return place_of(slide_asset_facts(SimpleNamespace(capture=capture, analysis=None)))


def card_row(row: object) -> dict[str, Any]:
    """A Visuals row as the card names it (``clip_order_ledger.labels_for`` reads the subject)."""
    analysis = _get(row, "analysis")
    return {
        "media_id": pool_media_id(row),
        "kind": "image" if _get(row, "kind") == "image" else "video",
        "analysis": dict(analysis) if isinstance(analysis, Mapping) else {},
        "source_filename": _get(row, "source_filename"),
    }


@dataclass(frozen=True)
class LedgerBase:
    """The order the clip-order ledger replays over (its ``attachment_ids``), the parts it came
    from, and the rows that name every item in it (clip assignments, then Visuals)."""

    ids: tuple[str, ...]
    parts: tuple[StoryPart, ...] = ()
    rows: tuple[Mapping[str, Any], ...] = ()
    basis: DefaultBasis = "attachment"

    @property
    def labels(self) -> dict[str, str]:
        return part_labels(self.parts)

    @property
    def story(self) -> bool:
        """The order nobody moved is the AI's (filming time, or the planner's story), not the
        upload order."""
        return self.basis != "attachment"

    @property
    def placed(self) -> dict[str, Placement]:
        """Each undated item's ``Placement`` (``StoryPart.placed``)."""
        return {media_id: why for part in self.parts for media_id, why in part.placed.items()}

    def card_fields(self) -> dict[str, Any]:
        """What ``clip_order_card.build_card`` reads off the base."""
        return {
            "parts": self.labels,
            "story": self.story,
            "ordering_basis": self.basis if self.story else None,
            "placed": self.placed if self.basis == "story_parts" else {},
        }


def played_inputs(
    assignments: Sequence[Mapping[str, Any]],
    pool: Sequence[object],
    *,
    strategy: Mapping[str, Any] | None,
    brief: Any,
) -> tuple[list[Mapping[str, Any]], list[object]]:
    """The clips and Visuals a draft's montage plays: the one played set the card, its ledger
    base and the approval pin are built from (prod thread 88edb12f: the card filtered by the
    model's pick and hid three photos the montage played).

    The clips dispatch hands the worker (``_creator_selected_clip_paths`` without a proposal,
    then ``_collapse_duplicate_uploads``), in the order they were added. The Visuals only for a
    montage without a recorded voiceover (``planner._held_visual_pool``): the ones
    ``turn_visuals`` keeps (every photo no creator signal rules out, never the model's pick
    alone), minus a photo placed on top of the video. No strategy: everything, as before."""
    rows = [row for row in assignments if isinstance(row, Mapping)]
    if not isinstance(strategy, Mapping):
        return rows, list(pool)
    clips = _played_clip_rows(rows, strategy, brief)
    if strategy.get("edit_format") != "montage" or strategy.get("audio_strategy") == "voiceover":
        return clips, []
    from app.kria.photo_placement import overlay_photo_ids, resolve_photo_uses  # noqa: PLC0415
    from app.kria.turn_visuals import turn_visuals  # noqa: PLC0415

    kinds = [(pool_media_id(row), _get(row, "kind") or "") for row in pool]
    kept = turn_visuals(kinds, strategy=strategy, brief=brief)
    photos = [media_id for media_id, kind in kinds if kind == "image"]
    on_top = set(overlay_photo_ids(resolve_photo_uses(brief, photos)))
    return clips, [row for row in pool if pool_media_id(row) in kept - on_top]


def _played_clip_rows(
    rows: list[Mapping[str, Any]], strategy: Mapping[str, Any], brief: Any
) -> list[Mapping[str, Any]]:
    paths = [str(row.get("gcs_path") or "") for row in rows]
    if not all(paths):
        return rows
    from app.tasks.content_plan_build import (  # noqa: PLC0415
        _collapse_duplicate_uploads,
        _creator_selected_clip_paths,
    )

    owner = SimpleNamespace(id=None, clip_assignments=[dict(row) for row in rows])
    try:
        kept = _creator_selected_clip_paths(owner, paths, dict(strategy), without_proposal=True)
        kept, _aliases = _collapse_duplicate_uploads(
            owner,
            kept,
            dict(strategy),
            brief_binding={"brief": brief.model_dump(mode="json")} if brief is not None else None,
        )
    except ValueError:  # a partial strategy dispatch would refuse: the card lists every clip
        return rows
    played = set(kept)
    return [row for row in rows if row.get("gcs_path") in played]


def ledger_base(
    assignments: Sequence[Mapping[str, Any]],
    pool: Sequence[object],
    *,
    facts_on: bool,
    enabled: bool,
    strategy: Mapping[str, Any] | None = None,
    brief: Any = None,
) -> LedgerBase:
    """What the card and the ledger start from before anybody moves anything.

    Off: the clips in the order they were added, named by their own rows (byte-identical to the
    ledger before story parts). On: ``default_order`` over what the draft plays
    (``played_inputs``; the whole item without a ``strategy``), so the card lists the photos
    where the montage plays them, in the planner's story order when nothing is dated and the
    brief states no order (the unified montage's own rule)."""
    rows = [row for row in assignments if isinstance(row, Mapping)]
    clip_ids = tuple(
        dict.fromkeys(
            r["media_id"] for r in rows if isinstance(r.get("media_id"), str) and r["media_id"]
        )
    )
    if not enabled:
        return LedgerBase(clip_ids, (), tuple(rows))
    played_rows, played_pool = played_inputs(rows, pool, strategy=strategy, brief=brief)
    clips = [r for r in (assignment_record(row, facts_on=facts_on) for row in played_rows) if r]
    seen: set[str] = set()
    clip_records = [r for r in clips if not (r.media_id in seen or seen.add(r.media_id))]
    visuals = [pool_record(row) for row in played_pool]
    visuals = [v for v in visuals if v.media_id not in seen and not seen.add(v.media_id)]
    ids, parts, basis = default_order(
        clip_records,
        visuals,
        enabled=True,
        planner=() if _order_stated(brief) else planner_ids(strategy),
        capture_asked=_capture_asked(brief),
    )
    return LedgerBase(
        tuple(ids), tuple(parts), (*rows, *(card_row(row) for row in pool)), basis=basis
    )


def _order_stated(brief: Any) -> bool:
    """The brief states an order (the unified montage then never plays its own story order)."""
    if brief is None:
        return False
    from app.pipeline.unified_montage import brief_view  # noqa: PLC0415

    return brief_view(brief).order_said


def _capture_asked(brief: Any) -> bool:
    """The brief asks for filming order, live or kept (the montage then orders by capture time,
    ``plan_unified_montage``)."""
    if brief is None:
        return False
    from app.pipeline.unified_montage import brief_view  # noqa: PLC0415

    view = brief_view(brief)
    return bool(view.order_by_capture or view.kept_filming_order)


def _pool_query(item: Any) -> Any:
    """The item's creator-visible Visuals, as the manifest lists them (``planner
    ._snapshot_visual_rows``), and the owner whose clip-facts gate applies."""
    from sqlalchemy import select  # noqa: PLC0415

    from app.models import ContentPlan, PlanItemAsset  # noqa: PLC0415
    from app.services.creator_sessions import CREATOR_VISIBLE_ASSET_STATES  # noqa: PLC0415
    from app.services.generated_scenes import not_a_scene  # noqa: PLC0415

    owner = select(ContentPlan.user_id).where(ContentPlan.id == item.content_plan_id)
    rows = (
        select(PlanItemAsset)
        .where(
            PlanItemAsset.plan_item_id == item.id,
            PlanItemAsset.user_id == owner.scalar_subquery(),
            PlanItemAsset.status.in_(CREATOR_VISIBLE_ASSET_STATES),
            PlanItemAsset.deduplicated_to_asset_id.is_(None),
            not_a_scene(),
        )
        .order_by(PlanItemAsset.created_at, PlanItemAsset.id)
    )
    return rows, owner


def _from_loaded(
    item: Any, pool: Iterable[Any], owner_id: object, strategy: Any, brief: Any
) -> LedgerBase:
    from app.config import settings  # noqa: PLC0415
    from app.services.visual_talking_takes import without_adopted  # noqa: PLC0415

    # KRI-1340: a Visual adopted as a Talking take is footage now, never also a Visual.
    return ledger_base(
        item.clip_assignments or [],
        list(without_adopted(pool, item.clip_assignments)),
        facts_on=settings.clip_facts_for(owner_id),
        enabled=True,
        strategy=strategy if isinstance(strategy, Mapping) else None,
        brief=brief,
    )


async def load_ledger_base(
    db: Any, item: Any, *, strategy: Mapping[str, Any] | None = None, brief: Any = None
) -> LedgerBase:
    """``ledger_base`` for a plan item (async session). Off: no query, the clips alone.

    ``strategy`` and ``brief`` are the draft's (``played_inputs``). The card describes the order,
    it never breaks a turn: Visuals that cannot be read leave the clips alone in the base
    (logged)."""
    if not story_parts_order_on():
        return ledger_base(item.clip_assignments or [], (), facts_on=False, enabled=False)
    try:
        rows, owner = _pool_query(item)
        pool = (await db.execute(rows)).scalars().all()
        owner_id = (await db.execute(owner)).scalar_one_or_none()
    except Exception:  # noqa: BLE001
        log.warning("story_parts_pool_unread", exc_info=True)
        pool, owner_id = [], None
    return _from_loaded(item, pool, owner_id, strategy, brief)


def load_ledger_base_sync(
    db: Any, item: Any, *, strategy: Mapping[str, Any] | None = None, brief: Any = None
) -> LedgerBase:
    """``load_ledger_base`` for a sync session (the turn worker)."""
    if not story_parts_order_on():
        return ledger_base(item.clip_assignments or [], (), facts_on=False, enabled=False)
    try:
        rows, owner = _pool_query(item)
        pool = db.execute(rows).scalars().all()
        owner_id = db.execute(owner).scalar_one_or_none()
    except Exception:  # noqa: BLE001
        log.warning("story_parts_pool_unread", exc_info=True)
        pool, owner_id = [], None
    return _from_loaded(item, pool, owner_id, strategy, brief)


def base_id(media_id: object, known: Collection[str]) -> str | None:
    """An editor or recipe id in the ledger's id space: a Visual's bare, ``visual-`` or
    ``asset-`` id reads as its ``asset-`` id when the ledger holds it."""
    text = str(media_id or "")
    if not text:
        return None
    if text in known:
        return text
    bare = text.removeprefix("visual-").removeprefix("asset-")
    return f"asset-{bare}" if f"asset-{bare}" in known else text
