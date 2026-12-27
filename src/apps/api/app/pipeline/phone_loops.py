"""A Montage that loops, compiled onto a finished phone recipe (KRI-1831).

The picture is one more effect of `phone_cut_effects.py`, over the last frames of the video. It
leads to the first frame, which the second pass shows next.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

from app.kria.recipes import TimelineClip
from app.kria.recipes_v2 import EditRecipeV2
from app.pipeline.phone_cut_effects import (
    _EPS,
    FPS,
    CutBlocked,
    ResolvedCut,
    _anchor,
    _covered,
    _ends,
    _first_frame,
    _nearest,
    resolve_cut,
)
from app.services.scene_clips import SLOT_PREFIX

FADE_S = 1.0


def resolve(
    recipe: EditRecipeV2,
    placement: Mapping[str, Any],
    *,
    taken: Iterable[ResolvedCut] = (),
    dialogue: Iterable[tuple[float, float]] = (),
) -> ResolvedCut:
    """`resolve_cut` for an effect on a cut, `resolve_loop` for a loop."""
    find = resolve_loop if placement.get("type") == "loop" else resolve_cut
    return find(recipe, placement, taken=taken, dialogue=dialogue)


def resolve_loop(
    recipe: EditRecipeV2,
    placement: Mapping[str, Any],
    *,
    taken: Iterable[ResolvedCut] = (),
    dialogue: Iterable[tuple[float, float]] = (),
) -> ResolvedCut:
    """The last frames of the video. ``after`` is its first frame: the next picture when the file
    plays again, so the take stops one frame before it. Raises `CutBlocked`."""
    first, last = loop_ends(recipe)
    if not {placement["left_slot_id"], placement["right_slot_id"]} <= {
        clip.id for track in recipe.tracks if track.kind == "video" for clip in track.clips
    }:
        raise CutBlocked("clip_missing")
    if (last.id, first.id) != (placement["left_slot_id"], placement["right_slot_id"]):
        raise CutBlocked("loop_moved")
    if any(clip.id.startswith(SLOT_PREFIX) for clip in (first, last)):
        raise CutBlocked("scene_clip")
    if first.split_screen or last.split_screen:
        raise CutBlocked("full_screen_visual")
    if recipe.end_fade is not None:
        raise CutBlocked("end_fade")

    total = _last_frame(recipe.duration) + 1
    start = total - max(1, _nearest(float(placement["duration_s"]) * FPS))
    # The frame before the loop stays visible, and so does the first frame of a single clip.
    if start - 1 < max(1, _first_frame(last.timeline_start)):
        raise CutBlocked("clip_too_short")
    if last.transition is not None and start - 1 < _first_frame(
        last.timeline_start + last.transition.duration
    ):
        raise CutBlocked("transition")
    for lines, begin, end in ((dialogue, start - 1, total), ((), 0, 1)):
        if code := _covered(recipe, lines, begin, end):
            raise CutBlocked(code)
        if any(
            moment.start < end / FPS and moment.end > begin / FPS for moment in recipe.color_moments
        ):
            raise CutBlocked("colour_effect")
    if any(other.end + 1 > start - 1 for other in taken):
        raise CutBlocked("other_cut_effect")
    return ResolvedCut(
        start, total, total, _anchor(recipe, last, start - 1), _anchor(recipe, first, 0)
    )


def loop_ends(recipe: EditRecipeV2) -> tuple[TimelineClip, TimelineClip]:
    """The first and the last clip of the video, when one of them is on screen at each end."""
    tracks = [track.clips for track in recipe.tracks if track.kind == "video" and track.clips]
    if len(tracks) != 1:
        raise CutBlocked("loop_moved")
    clips = sorted(tracks[0], key=lambda clip: clip.timeline_start)
    first, last = clips[0], clips[-1]
    if _first_frame(first.timeline_start) > 0 or _last_frame(_ends(last)) != _last_frame(
        recipe.duration
    ):
        raise CutBlocked("loop_moved")
    return first, last


def with_music_faded(recipe: EditRecipeV2) -> EditRecipeV2:
    """``recipe`` with its music rising at the start and falling at the end, so it does not jump
    when the file plays again. No other sound is touched: speech stays as it was recorded."""
    music = recipe.audio.music_asset_id
    beds = [
        clip
        for track in recipe.tracks
        if track.kind == "audio"
        for clip in track.clips
        if music is not None and clip.source_asset_id == music
    ]
    if not beds:
        return recipe
    opens = min(beds, key=lambda clip: clip.timeline_start).id
    closes = max(beds, key=_ends).id

    def faded(clip: TimelineClip) -> TimelineClip:
        half = clip.source_duration / clip.rate / 2
        fades = {}
        if clip.id == opens:
            fades["audio_fade_in"] = min(half, max(clip.audio_fade_in or 0.0, FADE_S))
        if clip.id == closes:
            fades["audio_fade_out"] = min(half, max(clip.audio_fade_out or 0.0, FADE_S))
        return clip.model_copy(update=fades) if fades else clip

    tracks = [
        track.model_copy(update={"clips": [faded(clip) for clip in track.clips]})
        if track.kind == "audio"
        else track
        for track in recipe.tracks
    ]
    fields = {name: getattr(recipe, name) for name in type(recipe).model_fields}
    return EditRecipeV2(**{**fields, "tracks": tracks})


def _last_frame(ends_at: float) -> int:
    """The last whole output frame on screen in a stretch that ends at ``ends_at``."""
    return math.ceil(ends_at * FPS - _EPS) - 1
