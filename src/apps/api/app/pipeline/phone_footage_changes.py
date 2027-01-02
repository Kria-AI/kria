"""Her footage changed with AI, laid over a finished phone recipe of a Talking or Voiceover edit.

A change belongs to seconds of her footage, not to a place in the video, so it follows every word
cut, pause, range and move by itself. Each compile lays silent pictures directly over the clips that
play those seconds and under everything else: her footage, its sound and the length of the video are
those of the recipe without it. Rows T1 to T4 and T10 of docs/pipelines/visual-asks.md.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

from app.kria.portable_visual import VisualMediaPlacement
from app.kria.recipes import (
    AssetFingerprint,
    MediaAsset,
    MediaSize,
    TimelineClip,
    TimelineTrack,
)
from app.kria.recipes_v2 import EditRecipeV2
from app.pipeline.phone_recipe_shared import _recipe_clip_dims
from app.services.phone_sources import PhoneVisualBinding

TRACK = "footage-changes"
_CAPABILITIES = {"visualBlocks", "visualVideos", "alphaOverlay", "audioMix"}
# A shorter picture is a flash.
_SHORTEST_S = 0.1
_EPS = 1e-6
_WIDE = 16 / 9

Canvas = Literal["portrait", "landscape"]
Crop = tuple[float, float, float, float]
Span = tuple[float, float]


@dataclass(frozen=True)
class Change:
    """``media_id`` from ``start_s`` to ``end_s`` looks like ``visual`` from ``trim_s`` on.
    ``canvas`` is the shape the take was made in."""

    id: str
    media_id: str
    start_s: float
    end_s: float
    trim_s: float
    canvas: Canvas
    visual: PhoneVisualBinding

    @property
    def last_s(self) -> float:
        return min(self.end_s, self.start_s + (self.visual.duration_s or 0.0) - self.trim_s)


@dataclass(frozen=True)
class View:
    """What the video shows of a clip's file: the part ``crop`` of it in the shape ``canvas``.
    ``bars``: a wide clip shown whole in a vertical video."""

    canvas: Canvas
    crop: Crop | None
    bars: bool = False


def shape(recipe: EditRecipeV2) -> Canvas:
    return "landscape" if recipe.canvas.width > recipe.canvas.height else "portrait"


def view_of(recipe: EditRecipeV2, clip: TimelineClip) -> View | None:
    """None: a picture laid over the whole video would not sit on this clip."""
    move = clip.transform
    if (
        recipe.speaker_background is not None
        or clip.split_screen is not None
        or clip.speaker_frame_override is not None
        or clip.still_layout is not None
        or clip.hold_duration
        or move.rotation_degrees
        or move.position_y
    ):
        return None
    dims = _recipe_clip_dims({asset.id: asset for asset in recipe.assets}, clip.source_asset_id)
    here, crop = shape(recipe), clip.source_crop
    outer = (crop.x, crop.y, crop.width, crop.height) if crop else (0.0, 0.0, 1.0, 1.0)
    if dims is None:
        plain = move.scale == 1 and not move.position_x
        return View(here, outer if crop else None) if plain else None
    wide, high = dims[0] * outer[2], dims[1] * outer[3]
    across, down = recipe.canvas.width, recipe.canvas.height
    scale = max(across / wide, down / high) * move.scale
    shown_w, shown_h = wide * scale, high * scale
    if shown_w >= across - 1 and shown_h >= down - 1:
        part_w, part_h = min(1.0, across / shown_w), min(1.0, down / shown_h)
        left = min(1 - part_w, max(0.0, (1 - part_w) / 2 - move.position_x / shown_w))
        part = (
            outer[0] + left * outer[2],
            outer[1] + (1 - part_h) / 2 * outer[3],
            part_w * outer[2],
            part_h * outer[3],
        )
        # The middle of the whole file is what everyone takes without a crop.
        middle = crop is None and move.scale == 1 and not move.position_x
        return View(here, None if middle else tuple(round(value, 6) for value in part))
    whole = abs(shown_w - across) <= 1 or abs(shown_h - down) <= 1
    if (
        here == "portrait"
        and whole
        and not move.position_x
        and clip.backdrop is None
        and abs(wide / high - _WIDE) <= 0.03
    ):
        return View("landscape", outer if crop else None, bars=True)
    return None


def media_of(recipe: EditRecipeV2) -> dict[str, str]:
    """The file each asset of the recipe is, by the name the edit has for it."""
    return {
        asset.id: asset.visual_id if asset.kind == "visual" else asset.media_id
        for asset in recipe.asset_manifest.assets
        if asset.kind in ("visual", "original")
    }


def ends(clip: TimelineClip) -> float:
    return clip.timeline_start + clip.source_duration / clip.rate


def without_changes(recipe: EditRecipeV2) -> EditRecipeV2:
    """``recipe`` as her own footage plays. The same object when nothing was laid over it."""
    if not any(track.id.startswith(TRACK) for track in recipe.tracks):
        return recipe
    tracks = [track for track in recipe.tracks if not track.id.startswith(TRACK)]
    laid = {
        clip.source_asset_id
        for track in recipe.tracks
        if track.id.startswith(TRACK)
        for clip in track.clips
    }
    gone = laid - {clip.source_asset_id for track in tracks for clip in track.clips}
    fields = {name: getattr(recipe, name) for name in type(recipe).model_fields}
    fields.update(
        tracks=tracks,
        assets=[asset for asset in recipe.assets if asset.id not in gone],
        asset_manifest=recipe.asset_manifest.model_copy(
            update={"assets": tuple(a for a in recipe.asset_manifest.assets if a.id not in gone)}
        ),
    )
    return EditRecipeV2(**fields)


def with_changes(recipe: EditRecipeV2, changes: Iterable[Change]) -> EditRecipeV2:
    """``recipe`` with ``changes`` over her footage. Of two over the same seconds the later in the
    list plays. The same object when none of them shows."""
    recipe, newest = without_changes(recipe), list(changes)[::-1]
    if not newest:
        return recipe
    media = media_of(recipe)
    laid: dict[str, list[TimelineClip]] = {}
    used: dict[str, Change] = {}
    for track in recipe.tracks:
        if track.kind != "video":
            continue
        pieces = []
        for clip, until_s in _each(recipe, track):
            for change, start_s, end_s in _pieces(recipe, clip, until_s, media, newest):
                used[change.id] = change
                pieces.append(_picture(recipe, clip, change, start_s, end_s, len(pieces), track.id))
        if pieces:
            laid[track.id] = pieces
    if not laid:
        return recipe
    return _with(recipe, laid, used.values())


def _each(recipe: EditRecipeV2, track: TimelineTrack) -> Iterator[tuple[TimelineClip, float]]:
    """Every clip and the second of the video up to which it is seen alone."""
    clips = sorted(track.clips, key=lambda clip: clip.timeline_start)
    for index, clip in enumerate(clips):
        until_s = min(ends(clip), recipe.duration)
        if index + 1 < len(clips):
            until_s = min(until_s, clips[index + 1].timeline_start)
        yield clip, until_s


def _pieces(
    recipe: EditRecipeV2,
    clip: TimelineClip,
    until_s: float,
    media: dict[str, str],
    newest: list[Change],
) -> Iterator[tuple[Change, float, float]]:
    """The seconds of the video over ``clip`` each change plays."""
    mine = [change for change in newest if change.media_id == media.get(clip.source_asset_id)]
    view = view_of(recipe, clip) if mine else None
    if view is None:
        return
    # A picture over the cut-out of a speaker would stand behind a title and in front of her.
    free = [(clip.timeline_start, until_s)]
    for layer in recipe.text_layers:
        if layer.behind_subject:
            free = _minus(free, (layer.start, layer.end))
    for change in mine:
        if view.bars and change.canvas != "landscape":
            continue  # it shows only the middle of a clip that is shown whole
        start_s = clip.timeline_start + (change.start_s - clip.source_start) / clip.rate
        end_s = clip.timeline_start + (change.last_s - clip.source_start) / clip.rate
        for a, b in free:
            a, b = max(a, start_s), min(b, end_s)
            if b - a >= _SHORTEST_S - _EPS:
                yield change, a, b
        free = _minus(free, (start_s, end_s))


def _minus(spans: list[Span], taken: Span) -> list[Span]:
    left = [(a, min(b, taken[0])) for a, b in spans] + [(max(a, taken[1]), b) for a, b in spans]
    return sorted((a, b) for a, b in left if b - a > _EPS)


def _picture(
    recipe: EditRecipeV2,
    clip: TimelineClip,
    change: Change,
    start_s: float,
    end_s: float,
    number: int,
    track_id: str,
) -> TimelineClip:
    view = view_of(recipe, clip)
    second = clip.source_start + (start_s - clip.timeline_start) * clip.rate
    name = hashlib.sha256(f"{change.id}|{track_id}|{number}".encode()).hexdigest()[:16]
    return TimelineClip(
        id=f"{TRACK}-{name}",
        source_asset_id=change.visual.render_asset().id,
        source_start=max(0.0, change.trim_s + second - change.start_s),
        source_duration=(end_s - start_s) * clip.rate,
        timeline_start=start_s,
        rate=clip.rate,
        volume=0,
        visual_placement=VisualMediaPlacement(
            # Cards and pictures start at 1.
            order=0,
            contain=view.bars,
            window_start=start_s,
            window_end=end_s,
        ),
    )


def _with(
    recipe: EditRecipeV2, laid: dict[str, list[TimelineClip]], used: Iterable[Change]
) -> EditRecipeV2:
    manifest = {asset.id: asset for asset in recipe.asset_manifest.assets}
    assets = {asset.id: asset for asset in recipe.assets}
    for change in used:
        visual, asset = change.visual, change.visual.render_asset()
        manifest[asset.id] = asset
        assets[asset.id] = MediaAsset(
            id=asset.id,
            relative_path=asset.id,
            fingerprint=AssetFingerprint(hex=visual.sha256, byte_count=visual.byte_count),
            duration=visual.duration_s,
            natural_size=MediaSize(width=visual.width, height=visual.height),
            orientation_degrees=visual.orientation_degrees,
        )
    tracks = []
    for track in recipe.tracks:
        tracks.append(track)
        if track.id in laid:
            name = f"{TRACK}-{track.id}"
            tracks.append(TimelineTrack(id=name, kind="overlay", clips=laid[track.id]))
    fields = {name: getattr(recipe, name) for name in type(recipe).model_fields}
    fields.update(
        assets=list(assets.values()),
        asset_manifest=recipe.asset_manifest.model_copy(
            update={"assets": tuple(manifest.values())}
        ),
        tracks=tracks,
        required_capabilities=set(recipe.required_capabilities) | _CAPABILITIES,
    )
    return EditRecipeV2(**fields)
