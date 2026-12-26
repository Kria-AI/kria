"""An effect on a cut, compiled onto a finished phone recipe (KRI-1827).

The effect replaces the picture around a cut and nothing else: one silent full-screen overlay goes
over the clips, which keep their places, so the length, the beats and every audio sample are those
of the recipe without it. The cut is looked up in the recipe each time, because the compiler may
refit a clip's source window and only the recipe says which frame the phone draws.

A take starts and ends on the two frames that stay visible (`ResolvedCut.before` and ``after``).
Those are already on screen, so its first and last frame are not played again: an effect of ``n``
frames needs a take of exactly ``n + 2``.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Literal

from app.kria.portable_visual import VisualMediaPlacement
from app.kria.recipes import (
    AssetFingerprint,
    MediaAsset,
    MediaSize,
    TimelineClip,
    TimelineTrack,
)
from app.kria.recipes_v2 import EditRecipeV2
from app.services.phone_sources import PhoneVisualBinding
from app.services.scene_clips import SLOT_PREFIX

FPS = 30
TRACK_ID = "cut-effects"
LOOP_FADE_S = 1.0
# A cut on the millisecond clock may sit a hair past its frame; the phone rounds to 1/60000 s.
_EPS = 1e-3
_CAPABILITIES = {"visualBlocks", "visualVideos", "alphaOverlay", "audioMix"}

BlockCode = Literal[
    "clip_missing",
    "not_neighbours",
    "transition",
    "scene_clip",
    "clip_too_short",
    "full_screen_visual",
    "timed_card",
    "protected_dialogue",
    "other_cut_effect",
    "loop_moved",
    "end_fade",
    "colour_effect",
]


class CutBlocked(Exception):
    """The effect cannot play on this cut as the video is now. The cut itself still can."""

    def __init__(self, code: BlockCode) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Anchor:
    """A frame of the creator's own video that stays visible beside the effect."""

    frame: int
    media_id: str
    source_s: float
    look: str
    """Everything but the footage's second that decides what the frame shows."""

    def names(self) -> list[str]:
        """This frame and its neighbours in the source. The approved plan is on a millisecond clock
        and a Save re-clocks it to whole frames, which can move an anchor by one source frame."""
        index = round(self.source_s * FPS)
        return [f"{self.look}@{index + shift}" for shift in (0, -1, 1)]


@dataclass(frozen=True)
class ResolvedCut:
    start: int
    cut: int
    end: int
    before: Anchor
    after: Anchor

    @property
    def frames(self) -> int:
        return self.end - self.start

    @property
    def take_frames(self) -> int:
        return self.frames + 2

    @property
    def digest(self) -> str:
        """Names the two boundary pictures and the length. A take is ordered with it."""
        return self._digest(self.before.names()[0], self.after.names()[0])

    def made_for(self, take: Mapping[str, Any]) -> bool:
        ordered = set(take.get("input_sha256") or [])
        return any(
            self._digest(before, after) in ordered
            for before in self.before.names()
            for after in self.after.names()
        )

    def _digest(self, before: str, after: str) -> str:
        return hashlib.sha256(f"cut-effect/1|{self.frames}|{before}|{after}".encode()).hexdigest()


def resolve_cut(
    recipe: EditRecipeV2,
    placement: Mapping[str, Any],
    *,
    taken: Iterable[ResolvedCut] = (),
    dialogue: Iterable[tuple[float, float]] = (),
) -> ResolvedCut:
    """Where ``placement`` plays in ``recipe``, on whole output frames. ``taken`` are the other cut
    effects, ``dialogue`` the seconds of the video whose picture must stay. Raises `CutBlocked`."""
    clips, index = _pair(recipe, placement["left_slot_id"], placement["right_slot_id"])
    left, right = clips[index], clips[index + 1]
    if right.transition is not None:
        raise CutBlocked("transition")
    if any(clip.id.startswith(SLOT_PREFIX) for clip in (left, right)):
        raise CutBlocked("scene_clip")

    frames = max(1, _nearest(float(placement["duration_s"]) * FPS))
    cut = _first_frame(right.timeline_start)
    start = cut - _nearest(float(placement["balance"]) * frames)
    end = start + frames
    # The frame before the effect and the one after it stay visible, one in each clip.
    if start - 1 < _first_frame(left.timeline_start) or end >= _first_frame(_ends(right)):
        raise CutBlocked("clip_too_short")
    following = clips[index + 2] if index + 2 < len(clips) else None
    if (
        left.transition is not None
        and start - 1 < _first_frame(left.timeline_start + left.transition.duration)
    ) or (
        following is not None
        and following.transition is not None
        and end >= _first_frame(following.timeline_start)
    ):
        raise CutBlocked("transition")
    if code := _covered(recipe, dialogue, start - 1, end + 1):
        raise CutBlocked(code)
    if any(start - 1 < other.end + 1 and other.start - 1 < end + 1 for other in taken):
        raise CutBlocked("other_cut_effect")
    return ResolvedCut(
        start, cut, end, _anchor(recipe, left, start - 1), _anchor(recipe, right, end)
    )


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


def _pair(recipe: EditRecipeV2, left_id: str, right_id: str) -> tuple[list[TimelineClip], int]:
    tracks = [
        sorted(track.clips, key=lambda clip: clip.timeline_start)
        for track in recipe.tracks
        if track.kind == "video"
    ]
    if not {left_id, right_id} <= {clip.id for clips in tracks for clip in clips}:
        raise CutBlocked("clip_missing")
    for clips in tracks:
        for index, (left, right) in enumerate(pairwise(clips)):
            if (left.id, right.id) != (left_id, right_id):
                continue
            if left.split_screen or right.split_screen:
                raise CutBlocked("full_screen_visual")
            if right.timeline_start - _ends(left) <= (1 + _EPS) / FPS:
                return clips, index
    raise CutBlocked("not_neighbours")


def _covered(
    recipe: EditRecipeV2, dialogue: Iterable[tuple[float, float]], first: int, last: int
) -> BlockCode | None:
    """What of the creator's already lies on the output frames [first, last)."""
    start_s, end_s = first / FPS, last / FPS

    def on(a: float, b: float) -> bool:
        return a < end_s - _EPS / FPS and b > start_s + _EPS / FPS

    if any(on(fill.start, fill.end) for fill in recipe.visual_fills):
        return "full_screen_visual"
    for track in recipe.tracks:
        if track.kind != "overlay":
            continue
        for clip in track.clips:
            if not on(clip.timeline_start, _ends(clip)):
                continue
            if clip.visual_placement is None:
                return "timed_card"
            if clip.visual_placement.width_fraction is None:
                return "full_screen_visual"
    return "protected_dialogue" if any(on(*line) for line in dialogue) else None


def _anchor(recipe: EditRecipeV2, clip: TimelineClip, frame: int) -> Anchor:
    asset = next(a for a in recipe.asset_manifest.assets if a.id == clip.source_asset_id)
    if asset.kind == "visual" and asset.media_kind == "image":
        source_s = 0.0
    else:
        played = max(0.0, frame / FPS - clip.timeline_start) * clip.rate
        source_s = clip.source_start + min(played, max(0.0, clip.source_duration - 1 / FPS))
    look = clip.model_dump(
        mode="json",
        include={"transform", "source_crop", "still_layout", "look", "backdrop", "dim"},
    )
    look["file"] = asset.fingerprint.sha256
    look["canvas"] = [recipe.canvas.width, recipe.canvas.height]
    media_id = asset.visual_id if asset.kind == "visual" else asset.media_id
    return Anchor(frame, media_id, round(source_s, 6), json.dumps(look, sort_keys=True))


def _ends(clip: TimelineClip) -> float:
    return clip.timeline_start + clip.source_duration / clip.rate + (clip.hold_duration or 0.0)


def _first_frame(seconds: float) -> int:
    return math.ceil(seconds * FPS - _EPS)


def _last_frame(ends_at: float) -> int:
    """The last whole output frame on screen in a stretch that ends at ``ends_at``."""
    return math.ceil(ends_at * FPS - _EPS) - 1


def _nearest(frames: float) -> int:
    return math.floor(frames + 0.5)


# ── The overlay ─────────────────────────────────────────────────────────────────


def fits(cut: ResolvedCut, visual: PhoneVisualBinding) -> bool:
    return _nearest((visual.duration_s or 0.0) * FPS) == cut.take_frames


def with_takes(
    recipe: EditRecipeV2, played: Iterable[tuple[str, ResolvedCut, PhoneVisualBinding]]
) -> EditRecipeV2:
    """``recipe`` with each take (group id, cut, file) over its cut, under the smaller cards."""
    played = list(played)
    if not played:
        return recipe
    manifest = {asset.id: asset for asset in recipe.asset_manifest.assets}
    assets = {asset.id: asset for asset in recipe.assets}
    clips = []
    for group_id, cut, visual in played:
        asset = visual.render_asset()
        # The last frame of a loop may be cut short by the millisecond clock of the plan.
        end_s = min(cut.end / FPS, recipe.duration)
        manifest[asset.id] = asset
        assets[asset.id] = MediaAsset(
            id=asset.id,
            relative_path=asset.id,
            fingerprint=AssetFingerprint(hex=visual.sha256, byte_count=visual.byte_count),
            duration=visual.duration_s,
            # A take has the shape it was ordered in, and its digest names the canvas.
            natural_size=MediaSize(width=recipe.canvas.width, height=recipe.canvas.height),
            orientation_degrees=visual.orientation_degrees,
        )
        clips.append(
            TimelineClip(
                id=f"{TRACK_ID}-{hashlib.sha256(group_id.encode()).hexdigest()[:16]}",
                source_asset_id=asset.id,
                source_start=1 / FPS,
                source_duration=end_s - cut.start / FPS,
                timeline_start=cut.start / FPS,
                rate=1,
                volume=0,
                visual_placement=VisualMediaPlacement(
                    order=1, window_start=cut.start / FPS, window_end=end_s
                ),
            )
        )
    fields = {name: getattr(recipe, name) for name in type(recipe).model_fields}
    fields.update(
        assets=list(assets.values()),
        asset_manifest=recipe.asset_manifest.model_copy(
            update={"assets": tuple(manifest.values())}
        ),
        tracks=[
            *(_raised(track) for track in recipe.tracks),
            TimelineTrack(id=TRACK_ID, kind="overlay", clips=clips),
        ],
        required_capabilities=set(recipe.required_capabilities) | _CAPABILITIES,
    )
    return EditRecipeV2(**fields)


def _raised(track: TimelineTrack) -> TimelineTrack:
    """The phone stacks placed overlays by their order, so the others go one up."""
    if not any(clip.visual_placement for clip in track.clips):
        return track
    clips = [
        clip.model_copy(
            update={
                "visual_placement": clip.visual_placement.model_copy(
                    update={"order": clip.visual_placement.order + 1}
                )
            }
        )
        if clip.visual_placement
        else clip
        for clip in track.clips
    ]
    return track.model_copy(update={"clips": clips})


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
            fades["audio_fade_in"] = min(half, max(clip.audio_fade_in or 0.0, LOOP_FADE_S))
        if clip.id == closes:
            fades["audio_fade_out"] = min(half, max(clip.audio_fade_out or 0.0, LOOP_FADE_S))
        return clip.model_copy(update=fades) if fades else clip

    tracks = [
        track.model_copy(update={"clips": [faded(clip) for clip in track.clips]})
        if track.kind == "audio"
        else track
        for track in recipe.tracks
    ]
    fields = {name: getattr(recipe, name) for name in type(recipe).model_fields}
    return EditRecipeV2(**{**fields, "tracks": tracks})


def without_takes(recipe: EditRecipeV2) -> EditRecipeV2:
    """``recipe`` as its cuts are, for asking where an effect would play."""
    return recipe.model_copy(
        update={"tracks": [track for track in recipe.tracks if track.id != TRACK_ID]}
    )
