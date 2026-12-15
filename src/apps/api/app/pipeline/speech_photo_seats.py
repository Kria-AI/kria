"""Seat the creator's Visuals photos as full-screen stills on a speech-driven phone montage.

The voiceover montage, the spoken-excerpt montage and voice-behind-footage cut around one voice.
A photo there takes over picture time and adds none: the voice (and every other audio track)
is never cut or padded, and the edit's length does not move. The seat is the full-screen
cutaway lane (``display_mode="fullscreen"``, the same lane a Talking cutaway uses), so the
picture lane under it stays exactly as the writer compiled it.

Placement is one pure rule over the compiled picture lane:

* photos go between the footage, spread evenly and in the order they were added (the unified
  writer's rule: photo ``j`` of ``m`` follows ``round((j + 1) * n / (m + 1))`` of the ``n``
  clips, at least one, so the edit still opens on a clip);
* a photo holds ``DEFAULT_HOLD_S`` unless the creator gave it its own seconds
  (``asset_holds``), which are kept exactly; the default gives way (down to the unified
  writer's minimum) to fit, a creator's number never does;
* only footage the voice does not need on screen can be covered (``muted_only`` for the
  spoken-excerpt montage, whose on-camera sections show the speaker while they talk);
* no still overlaps another, starts at 0, or runs into the last ``END_GUARD_S``.

A photo that cannot be seated raises ``PhotosHaveNoSeat`` (a creator-facing refusal), never a
quiet drop.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from app.kria.photo_placement import PHOTO_DEFAULT_HOLD_FRAMES, PHOTO_MIN_HOLD_FRAMES
from app.pipeline.phone_guided_plan import PhotosHaveNoSeat
from app.pipeline.phone_subtitled_lanes import PhoneSubtitledLanes, SubtitledOverlayCard
from app.services.editor_limits import MOTION_FPS
from app.services.phone_sources import PhoneVisualBinding

FULLSCREEN_TRACK_ID = "subtitled-fullscreen"
# A still never runs into the last stretch of the edit (the lane compiler drops a window
# shorter than 0.3 s, which would be a silent drop).
END_GUARD_S = 0.3
MIN_STILL_S = 0.3

NO_CAPABILITY = (
    "The photos you added can't go into an edit cut around your voice on this iPhone yet. "
    "Remove them from Visuals, then tap Refresh project to make this edit from your clips."
)
NO_VIDEO_SEAT = (
    "A video you added in Visuals can't go into an edit cut around your voice on this iPhone "
    "yet. Remove it from Visuals, then tap Refresh project to make this edit from your clips."
)
NO_ROOM = (
    "There isn't room in this edit to show every photo you added at the length asked. "
    "Shorten the photos or remove one from Visuals, then tap Refresh project."
)


def _frames(seconds: float, *, up: bool) -> int:
    value = seconds * MOTION_FPS
    return math.ceil(value - 1e-6) if up else math.floor(value + 1e-6)


def picture_windows(
    recipe: Any, *, video_track_id: str, muted_only: bool = False
) -> list[tuple[float, float]]:
    """Each picture clip's span on the output clock, in time order.

    ``muted_only`` keeps only clips with no sound of their own (a speaker section plays picture
    and audio from one clip, and its picture is what the voice is for).
    """
    track = next((t for t in recipe.tracks if t.id == video_track_id), None)
    spans = []
    for clip in track.clips if track else ():
        if muted_only and float(getattr(clip, "volume", 1.0) or 0.0) > 0:
            continue
        start = float(clip.timeline_start)
        spans.append((start, start + float(clip.source_duration) / float(clip.rate or 1.0)))
    return sorted(spans)


def _free_frames(spans: Sequence[tuple[float, float]], timeline_end: float) -> list[list[int]]:
    """The covered spans as whole-frame intervals, merged, inside ``[1 clip, end - guard]``."""
    limit = _frames(timeline_end - END_GUARD_S, up=False)
    merged: list[list[int]] = []
    for start, end in spans:
        left, right = _frames(start, up=True), min(_frames(end, up=False), limit)
        if left >= right:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def _desired_starts(spans: Sequence[tuple[float, float]], count: int) -> list[float]:
    """Where each photo would like to start: the boundary after its share of the clips."""
    n = len(spans)
    if n == 0:
        return [0.0] * count
    if n == 1:
        only = spans[0]
        return [only[0] + (only[1] - only[0]) * (j + 1) / (count + 1) for j in range(count)]
    starts = []
    for j in range(count):
        after = max(1, int(math.floor((j + 1) * n / (count + 1) + 0.5)))
        starts.append(spans[min(after, n - 1)][0])
    return starts


def place_photo_windows(
    holds: Sequence[float | None],
    *,
    spans: Sequence[tuple[float, float]],
    timeline_end: float,
) -> list[tuple[float, float]]:
    """One ``(start_s, end_s)`` per photo (``holds[i]`` is its creator-owned seconds or None).

    Raises ``PhotosHaveNoSeat`` when a photo has nowhere to go.
    """
    free = _free_frames(spans, timeline_end)
    if not free:
        raise PhotosHaveNoSeat(NO_ROOM)
    desired = _desired_starts(spans, len(holds))
    for default in range(PHOTO_DEFAULT_HOLD_FRAMES, PHOTO_MIN_HOLD_FRAMES - 1, -1):
        cursor = 0
        windows: list[tuple[float, float]] = []
        for want, hold in zip(desired, holds, strict=True):
            frames = max(1, _frames(hold, up=False)) if hold is not None else default
            seat = _seat(free, frames, max(_frames(want, up=True), cursor), cursor)
            if seat is None:
                break
            windows.append((seat / MOTION_FPS, (seat + frames) / MOTION_FPS))
            cursor = seat + frames
        if len(windows) == len(holds):
            return windows
        if all(hold is not None for hold in holds):
            break
    raise PhotosHaveNoSeat(NO_ROOM)


def _seat(free: Sequence[Sequence[int]], frames: int, want: int, floor: int) -> int | None:
    """The first frame a still of ``frames`` fits at, as near ``want`` as the picture allows."""
    for left, right in free:
        start = max(left, want, floor)
        if start + frames <= right:
            return start
    for left, right in free:  # nothing after ``want``: slide back toward the boundary
        start = max(left, floor, right - frames)
        if start + frames <= right and start >= floor:
            return start
    return None


def photo_cutaway_cards(
    recipe: Any,
    *,
    video_track_id: str,
    photos: Sequence[PhoneVisualBinding],
    holds: Mapping[str, float] | None = None,
    muted_only: bool = False,
    timeline_end: float | None = None,
) -> tuple[tuple[SubtitledOverlayCard, ...], list[dict[str, Any]]]:
    """The full-screen cards that seat ``photos`` (in the order given) and their receipt rows."""
    if not photos:
        return (), []
    spans = picture_windows(recipe, video_track_id=video_track_id, muted_only=muted_only)
    end = float(timeline_end if timeline_end is not None else recipe.duration)
    holds = holds or {}
    windows = place_photo_windows(
        [holds.get(photo.media_id) for photo in photos], spans=spans, timeline_end=end
    )
    cards, receipt = [], []
    for index, (photo, (start, stop)) in enumerate(zip(photos, windows, strict=True)):
        cards.append(
            SubtitledOverlayCard(
                id=f"photo-seat-{index}",
                media_id=photo.media_id,
                gcs_path=photo.gcs_path,
                generation=photo.generation,
                start_s=start,
                end_s=stop,
                kind="image",
                display_mode="fullscreen",
            )
        )
        receipt.append(
            {
                "media_id": photo.media_id,
                "visual_id": f"asset-{photo.media_id}",
                "at_s": round(start, 3),
                "end_s": round(stop, 3),
                "hold_s": round(stop - start, 3),
                "hold_basis": "explicit" if photo.media_id in holds else "default",
            }
        )
    return tuple(cards), receipt


def seat_photo_cutaways(
    recipe: Any,
    *,
    video_track_id: str,
    photos: Sequence[PhoneVisualBinding],
    holds: Mapping[str, float] | None = None,
    muted_only: bool = False,
    other_cards: Iterable[SubtitledOverlayCard] = (),
    other_visuals: Sequence[PhoneVisualBinding] = (),
) -> tuple[Any, list[dict[str, Any]], tuple[SubtitledOverlayCard, ...]]:
    """``recipe`` with ``photos`` seated as full-screen stills, the receipt rows and the cards.

    ``other_cards`` / ``other_visuals`` are the lane's other cards, kept beside the photos
    because the lane compile replaces the whole overlay lane at once.
    """
    from app.pipeline.phone_narrated_plan import replace_editor_lanes  # noqa: PLC0415

    cards, receipt = photo_cutaway_cards(
        recipe, video_track_id=video_track_id, photos=photos, holds=holds, muted_only=muted_only
    )
    if not cards:
        return recipe, receipt, ()
    try:
        sealed = replace_editor_lanes(
            recipe,
            lanes=PhoneSubtitledLanes(overlays=[*other_cards, *cards]),
            visuals=(*other_visuals, *photos),
            video_track_id=video_track_id,
        )
    except PhotosHaveNoSeat:
        raise
    except Exception as exc:  # noqa: BLE001 - the lane compiler's own refusal
        raise PhotosHaveNoSeat(NO_ROOM) from exc
    return sealed, receipt, cards


def seated_photo_count(recipe: Any) -> int:
    """How many full-screen stills the recipe's cutaway lane holds."""
    track = next((t for t in recipe.tracks if t.id == FULLSCREEN_TRACK_ID), None)
    return len(track.clips) if track else 0
