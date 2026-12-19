from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from app.services.editor_limits import MOTION_FPS

if TYPE_CHECKING:
    from app.agents._schemas.creator_agent import ResolvedCreatorManifest
    from app.kria.brief import BriefRequirement, BriefUpdate, CreativeBrief

# "sequence" is the stored word for a full-screen cut on the main track.
PhotoPlacement = Literal["overlay", "sequence"]
PHOTO_PLACEMENT_FACT = "photo_placement"
# The ``op`` of the chat card that asks which photos go on top of a video.
PHOTO_OVERLAY_OP = "photo_overlay"


def _placement_fact(requirement: BriefRequirement | BriefUpdate) -> PhotoPlacement | None:
    if requirement.kind != "style":
        return None
    value = requirement.facts.get(PHOTO_PLACEMENT_FACT)
    return value if value in ("overlay", "sequence") else None


def requirement_photo_placement(
    requirement: BriefRequirement | BriefUpdate,
) -> PhotoPlacement | None:
    """The placement a GLOBAL requirement sets for every photo (the "all photos" default)."""
    if requirement.scope != "global":
        return None
    return _placement_fact(requirement)


def requirement_photo_placement_for_photo(
    requirement: BriefRequirement | BriefUpdate,
) -> PhotoPlacement | None:
    """The placement a requirement scoped ``clip:<photo id>`` sets for that one photo.

    Same scoping ``asset_holds`` uses for one photo's length. Which photo the scope names is
    the reader's to resolve (``resolve_clip_scope``), so this only reads the fact.
    """
    scope = requirement.scope
    if not isinstance(scope, str) or not scope.startswith("clip:"):
        return None
    return _placement_fact(requirement)


def is_photo_placement_requirement(requirement: BriefRequirement | BriefUpdate) -> bool:
    """A global or a per-photo placement requirement (the readers that treat both alike)."""
    return (
        requirement_photo_placement(requirement) is not None
        or requirement_photo_placement_for_photo(requirement) is not None
    )


def photo_placement_of(brief: CreativeBrief | None) -> PhotoPlacement | None:
    if brief is None:
        return None
    for requirement in reversed(brief.live()):
        placement = requirement_photo_placement(requirement)
        if placement is not None:
            return placement
    return None


@dataclass(frozen=True)
class PhotoUse:
    """What one photo of the edit does: a card on top of a video, or a full-screen cut."""

    media_id: str
    placement: PhotoPlacement
    order: int


def own_photo_placements(
    requirements: Iterable[BriefRequirement], visuals: Iterable[str]
) -> dict[str, PhotoPlacement]:
    """Each photo of ``visuals`` a per-photo requirement names, with its placement.

    A scope that names no photo of ``visuals`` (or two of them, by an ambiguous tail) decides
    nothing. The latest requirement wins, as ``asset_holds`` reads holds.
    """
    from app.kria.asset_holds import resolve_clip_scope  # noqa: PLC0415 - import cycle

    ids = list(dict.fromkeys(str(media_id) for media_id in visuals))
    own: dict[str, PhotoPlacement] = {}
    for req in requirements:
        if (placement := requirement_photo_placement_for_photo(req)) is None:
            continue
        media_id = resolve_clip_scope(req.scope.split(":", 1)[1], ids)
        if media_id is not None:
            own[media_id] = placement
    return own


def place_photos(
    visuals: Iterable[str],
    *,
    default: PhotoPlacement | None,
    own: Mapping[str, PhotoPlacement],
    footage_order: Sequence[str] = (),
) -> list[PhotoUse]:
    """One ``PhotoUse`` per photo: its own rule, else ``default``, else full screen.

    ``order`` is the photo's place in the creator's picked ``footage_order``; a photo it does
    not list follows the listed ones in ``visuals`` order.
    """
    ids = list(dict.fromkeys(str(media_id) for media_id in visuals))
    listed = {str(media_id): index for index, media_id in enumerate(footage_order)}
    uses = [
        PhotoUse(
            media_id=media_id,
            placement=own.get(media_id, default or "sequence"),
            order=listed.get(media_id, len(listed) + index),
        )
        for index, media_id in enumerate(ids)
    ]
    return sorted(uses, key=lambda use: use.order)


def photo_uses_from(
    requirements: Iterable[BriefRequirement],
    visuals: Iterable[str],
    footage_order: Sequence[str] = (),
) -> list[PhotoUse]:
    """``place_photos`` over live ``requirements``: the photo's own fact, then the global one
    (the latest wins), then ``"sequence"``."""
    reqs = list(requirements)
    ids = list(visuals)
    default: PhotoPlacement | None = None
    for req in reqs:
        default = requirement_photo_placement(req) or default
    return place_photos(
        ids,
        default=default,
        own=own_photo_placements(reqs, ids),
        footage_order=footage_order,
    )


def resolve_photo_uses(
    brief: CreativeBrief | None, visuals: Iterable[str], footage_order: Sequence[str] = ()
) -> list[PhotoUse]:
    return photo_uses_from(brief.live() if brief is not None else (), visuals, footage_order)


def overlay_photo_ids(uses: Iterable[PhotoUse]) -> list[str]:
    return [use.media_id for use in uses if use.placement == "overlay"]


@dataclass(frozen=True)
class PhotoPlacementEvidence:
    expected: frozenset[str]
    overlay_ids: frozenset[str] = frozenset()
    sequence_ids: frozenset[str] = frozenset()
    overlay_available: bool = True
    unavailable_reason: str | None = None
    draft: bool = False
    # The photos a rule of their own governs, so the global rule's receipt leaves them out.
    own_ids: frozenset[str] = frozenset()
    # How many videos of the creator's own a card could sit over (draft evidence only).
    base_videos: int = 0


def draft_photo_placement(
    strategy: Mapping[str, Any],
    manifest: ResolvedCreatorManifest,
    brief: CreativeBrief | None = None,
) -> PhotoPlacementEvidence | None:
    from app.agents._schemas.edit_format import GUIDED_EDIT_FORMATS
    from app.kria.turn_visuals import turn_visuals

    if (strategy.get("edit_format") or manifest.edit_format) not in GUIDED_EDIT_FORMATS:
        return None
    # The edit's photos are the ones `turn_visuals` keeps: a model pick naming only videos
    # does not make a photo "not expected".
    kept = turn_visuals(
        ((m.media_id, m.kind) for m in manifest.media if m.kind == "image"),
        strategy=strategy,
        brief=brief,
    )
    expected = frozenset(kept)
    selected = (
        frozenset(str(value) for value in strategy.get("selected_media_ids") or [])
        if strategy.get("media_scope") == "selected"
        else None
    )
    own = own_photo_placements(brief.live() if brief is not None else (), expected)
    media = [
        m
        for m in manifest.media
        if (
            m.media_id in expected
            if m.kind == "image"
            else selected is None or m.media_id in selected
        )
    ]
    base_videos = sum(1 for m in media if m.kind == "video" and not m.media_id.startswith("asset-"))
    base_video = base_videos > 0
    capability = manifest.capabilities.get("timed_cards")
    return PhotoPlacementEvidence(
        expected=expected,
        overlay_available=bool(
            capability
            and capability.available
            and base_video
            and not manifest.has_voiceover
            and strategy.get("audio_strategy") != "voiceover"
            and strategy.get("render_program") != "native"
        ),
        draft=True,
        own_ids=frozenset(own),
        base_videos=base_videos,
    )


def _ids(rows: object) -> frozenset[str]:
    if not isinstance(rows, list):
        return frozenset()
    return frozenset(str(row).removeprefix("asset-") for row in rows if isinstance(row, str))


def planned_photo_placement(record: Mapping[str, Any]) -> PhotoPlacementEvidence | None:
    if record.get("photo_placement") not in ("overlay", "sequence"):
        return None
    expected = _ids(record.get("photo_placement_photo_ids"))
    return PhotoPlacementEvidence(
        expected=expected,
        overlay_ids=_ids(record.get("photo_overlay_ids")),
        sequence_ids=expected & _ids(record.get("clip_ids")),
        overlay_available=not bool(record.get("photo_placement_unavailable")),
        unavailable_reason=record.get("photo_placement_unavailable"),
        own_ids=_ids(record.get("photo_own_ids")),
    )


def _window(row: Mapping[str, Any], start_key: str, end_key: str) -> tuple[float, float] | None:
    start, end = row.get(start_key), row.get(end_key)
    if not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        for v in (start, end)
    ):
        return None
    return (float(start), float(end)) if 0 <= start < end else None


def _covered(span: tuple[float, float], windows: list[tuple[float, float]]) -> bool:
    start, end = span
    cursor = start
    for left, right in sorted(windows):
        if right <= cursor:
            continue
        if left > cursor + 1e-3:
            break
        cursor = right
        if cursor >= end - 1e-3:
            return True
    return False


def rendered_photo_placement(
    record: Mapping[str, Any], variant: Mapping[str, Any]
) -> PhotoPlacementEvidence | None:
    planned = planned_photo_placement(record)
    if planned is None:
        return None
    primary = [row for row in variant.get("story_timeline") or [] if isinstance(row, Mapping)]
    windows = [
        window
        for row in primary
        if row.get("kind") == "video" and (window := _window(row, "output_start_s", "output_end_s"))
    ]
    sequence = frozenset(
        str(row["media_id"]).removeprefix("asset-")
        for row in primary
        if row.get("kind") == "image" and row.get("media_id")
    )
    cards = variant.get("phone_timed_cards") or []
    overlays = frozenset(
        str(row["media_id"]).removeprefix("asset-")
        for row in cards
        if isinstance(row, Mapping)
        and row.get("media_id")
        and row.get("kind") == "image"
        and row.get("display_mode", "pip") == "pip"
        and isinstance(row.get("scale"), (int, float))
        and 0 < row["scale"] < 1
        and (span := _window(row, "start_s", "end_s"))
        and _covered(span, windows)
    )
    return PhotoPlacementEvidence(
        expected=planned.expected,
        overlay_ids=overlays,
        sequence_ids=sequence,
        own_ids=planned.own_ids,
    )


PHOTO_DEFAULT_HOLD_FRAMES = 36
PHOTO_MIN_HOLD_FRAMES = 9


def photo_overlay_hold_of(brief: CreativeBrief | None) -> float | None:
    if brief is None:
        return None
    for req in reversed(brief.live()):
        value = req.facts.get("photo_overlay_hold_s")
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
        ):
            return float(value)
    return None


def schedule_photo_windows(
    requests: Sequence[tuple[str, float | None]],
    *,
    video_windows: Iterable[tuple[float, float]],
    occupied: Iterable[tuple[float, float]] = (),
) -> dict[str, tuple[float, float]]:
    """Allocate whole frame intervals over video, excluding other cards."""
    free: list[tuple[int, int]] = []
    for start, end in sorted(video_windows):
        left = math.ceil(start * MOTION_FPS - 1e-6)
        right = math.floor(end * MOTION_FPS + 1e-6)
        if left >= right:
            continue
        if free and left <= free[-1][1]:
            free[-1] = (free[-1][0], max(free[-1][1], right))
        else:
            free.append((left, right))
    for start, end in occupied:
        left = math.floor(start * MOTION_FPS + 1e-6)
        right = math.ceil(end * MOTION_FPS - 1e-6)
        remaining = []
        for a, b in free:
            if right <= a or left >= b:
                remaining.append((a, b))
            else:
                if a < left:
                    remaining.append((a, left))
                if right < b:
                    remaining.append((right, b))
        free = remaining
    fixed = [
        (media_id, max(1, round(seconds * MOTION_FPS)) if seconds is not None else None)
        for media_id, seconds in requests
    ]
    for default in range(PHOTO_DEFAULT_HOLD_FRAMES, PHOTO_MIN_HOLD_FRAMES - 1, -1):
        index = 0
        cursor = free[0][0] if free else 0
        result = {}
        for media_id, count in fixed:
            frames = count if count is not None else default
            while index < len(free) and cursor + frames > free[index][1]:
                index += 1
                if index < len(free):
                    cursor = free[index][0]
            if index == len(free):
                break
            result[media_id] = (cursor / MOTION_FPS, (cursor + frames) / MOTION_FPS)
            cursor += frames
        if len(result) == len(fixed):
            return result
    raise ValueError("There isn't enough uninterrupted video to show every requested photo.")
