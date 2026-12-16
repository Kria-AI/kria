"""Story parts: a creator's media split into the stretches of the day it was filmed in.

Prod thread b44103a6 (2026-12-15): 10 Salzburg/stadium photos and 6 Linz videos from one away
trip. Nobody stated an order, so the phone montage played them in upload order with the photos
spread evenly, and the morning market ended up between the goals. Capture time and place were on
every item and went unused.

``segment_story_parts`` is the one rule: dated items are sorted by when they were filmed and cut
into parts where more than ``SPLIT_GAP`` passes between two of them or the place changes; an
undated item joins the part it looks most like. ``default_order`` is the order nobody chose
(``STORY_PARTS_ORDER_ENABLED``): the parts in time order, Visuals without a capture time spread
between them, exactly as the unified montage plays it. The clip-order card, the ledger the card
projects and the montage planner all read it from here, so the card shows the order that plays.

No model call. The one query, the item's Visuals (``_pool_query``), runs only in the loaders.
"""

from __future__ import annotations

import math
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


class MediaRecord(BaseModel):
    """What segmentation reads about one item: a clip or a Visuals-pool photo or video.

    ``media_id`` is the id the card, the ledger and the render contract use (``asset-<uuid>`` for
    a Visual). ``place`` is the geocoded label (``ClipPlace.label``), ``theme`` the clip record's
    setting, else its subject.
    """

    model_config = ConfigDict(frozen=True)

    media_id: str
    kind: Literal["video", "image"] = "video"
    capture_time: datetime | None = None
    place: str | None = None
    theme: str = ""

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
    holds everything in upload order. Otherwise the dated items, sorted by capture time (upload
    order on a tie), start a new part where the gap to the previous one is over ``SPLIT_GAP``
    (``time_gap``) or where the place changes (``place_change``). A place change between two
    placed items is cut at the largest gap between them, so an item with no place goes with the
    side it was filmed closer to. An undated item joins the part whose themes share the most
    words with its own, the last part when none share any; inside a part, dated items follow
    capture time and an undated one keeps its upload slot (``order_by_capture_time``). A repeated
    media id counts once, at its first position.
    """
    from app.services.clip_facts import order_by_capture_time  # noqa: PLC0415

    seen: set[str] = set()
    records = [r for r in items if not (r.media_id in seen or seen.add(r.media_id))]
    if not records:
        return []
    upload = {record.media_id: index for index, record in enumerate(records)}
    dated = sorted(
        (record for record in records if record.capture_time is not None),
        key=lambda record: (record.capture_time, upload[record.media_id]),
    )
    if len(dated) < 2:
        return [_part("p1", records, records, "attachment")]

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
    for record in records:
        if record.capture_time is not None:
            continue
        words = content_words(record.theme)
        scores = [len(words & content_words(" ".join(m.theme for m in group))) for group in groups]
        best = max(scores)
        groups[scores.index(best) if best else len(groups) - 1].append(record)

    parts: list[StoryPart] = []
    for number, (begin, group) in enumerate(zip(bounds, groups, strict=True), start=1):
        in_upload_order = sorted(group, key=lambda record: upload[record.media_id])
        times = {r.media_id: r.capture_time for r in group if r.capture_time is not None}
        ordered_ids = order_by_capture_time([r.media_id for r in in_upload_order], times)
        by_id = {record.media_id: record for record in group}
        parts.append(
            _part(
                f"p{number}",
                [by_id[media_id] for media_id in ordered_ids.ordered_ids],
                group,
                starts[begin],
            )
        )
    return parts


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
    """The parts the clips and the dated Visuals play in, or None when fewer than two of them are
    dated (then nothing has a filming order and the upload order stands). Undated Visuals are not
    in any part: they are spread between the parts' items (``scatter``), as before."""
    parts = segment_story_parts([*clips, *(v for v in visuals if v.capture_time is not None)])
    return parts if parts and parts[0].basis != "attachment" else None


def default_order(
    clips: Sequence[MediaRecord], visuals: Sequence[MediaRecord], *, enabled: bool
) -> tuple[list[str], list[StoryPart]]:
    """The order nobody chose: ``(media ids, parts)``.

    ``enabled`` (``story_parts_order_on``): the story parts in time order with undated Visuals
    spread between them, or, with fewer than two dated items, the clips in upload order with
    every Visual spread between them (the unified montage's own default, KRI-217). Off: the clips
    in upload order only, the order the clip-order card listed before story parts.
    """
    clip_ids = [record.media_id for record in clips]
    if not enabled:
        return clip_ids, []
    parts = story_order(clips, visuals)
    if parts is None:
        return scatter(clip_ids, [record.media_id for record in visuals]), []
    in_parts = [media_id for part in parts for media_id in part.media_ids]
    undated = [record.media_id for record in visuals if record.capture_time is None]
    return scatter(in_parts, undated), parts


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
    )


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

    @property
    def labels(self) -> dict[str, str]:
        return part_labels(self.parts)

    @property
    def story(self) -> bool:
        """The order nobody moved follows filming time, not the upload order."""
        return bool(self.parts)


def ledger_base(
    assignments: Sequence[Mapping[str, Any]],
    pool: Sequence[object],
    *,
    facts_on: bool,
    enabled: bool,
) -> LedgerBase:
    """What the card and the ledger start from before anybody moves anything.

    Off: the clips in the order they were added, named by their own rows (byte-identical to the
    ledger before story parts). On: ``default_order`` over the clips and the item's Visuals, so
    the card lists the photos where the montage plays them. A format that places no Visual leaves
    them off the strip (``clip_order_card.card_ids``)."""
    rows = [row for row in assignments if isinstance(row, Mapping)]
    clip_ids = tuple(
        dict.fromkeys(
            r["media_id"] for r in rows if isinstance(r.get("media_id"), str) and r["media_id"]
        )
    )
    if not enabled:
        return LedgerBase(clip_ids, (), tuple(rows))
    clips = [r for r in (assignment_record(row, facts_on=facts_on) for row in rows) if r]
    seen: set[str] = set()
    clip_records = [r for r in clips if not (r.media_id in seen or seen.add(r.media_id))]
    visuals = [pool_record(row) for row in pool]
    visuals = [v for v in visuals if v.media_id not in seen and not seen.add(v.media_id)]
    ids, parts = default_order(clip_records, visuals, enabled=True)
    return LedgerBase(tuple(ids), tuple(parts), (*rows, *(card_row(row) for row in pool)))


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


def _from_loaded(item: Any, pool: Iterable[Any], owner_id: object) -> LedgerBase:
    from app.config import settings  # noqa: PLC0415
    from app.services.visual_talking_takes import without_adopted  # noqa: PLC0415

    # KRI-1340: a Visual adopted as a Talking take is footage now, never also a Visual.
    return ledger_base(
        item.clip_assignments or [],
        list(without_adopted(pool, item.clip_assignments)),
        facts_on=settings.clip_facts_for(owner_id),
        enabled=True,
    )


async def load_ledger_base(db: Any, item: Any) -> LedgerBase:
    """``ledger_base`` for a plan item (async session). Off: no query, the clips alone.

    The card describes the order, it never breaks a turn: Visuals that cannot be read leave the
    clips alone in the base (logged)."""
    if not story_parts_order_on():
        return ledger_base(item.clip_assignments or [], (), facts_on=False, enabled=False)
    try:
        rows, owner = _pool_query(item)
        pool = (await db.execute(rows)).scalars().all()
        owner_id = (await db.execute(owner)).scalar_one_or_none()
    except Exception:  # noqa: BLE001
        log.warning("story_parts_pool_unread", exc_info=True)
        pool, owner_id = [], None
    return _from_loaded(item, pool, owner_id)


def load_ledger_base_sync(db: Any, item: Any) -> LedgerBase:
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
    return _from_loaded(item, pool, owner_id)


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
