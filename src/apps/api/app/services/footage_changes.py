"""Her footage changed with AI in a Talking or Voiceover edit (docs/pipelines/visual-asks.md, rows
T1 to T13).

A change is a group of its own, ``footage_change``: which file, which of its seconds, and the take
that plays over them. This module finds what of an edit can be changed (`stretches`), and puts the
changes into a compiled recipe (`compiled`). Who asks, pays and places is `visual_asks.py`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any

import structlog
from pydantic import ValidationError

from app.kria.recipes_v2 import EditRecipeV2
from app.pipeline.phone_footage_changes import (
    TRACK,
    Change,
    Crop,
    ends,
    media_of,
    view_of,
    with_changes,
    without_changes,
)
from app.schemas.effect_group import FOOTAGE_VERSION, EffectGroup
from app.services import effect_groups
from app.services.effect_groups import Group
from app.services.phone_sources import PhoneVisualBinding

log = structlog.get_logger(__name__)

HOSTS = ("talking", "voiceover")
# Two pieces of one recording with no more than this cut out between them are one shot.
_JOINED_S = 1.0
# A shorter silence between two words is no place to change from one clip to the next.
_PAUSE_S = 0.2
_EPS = 1e-3


# ── The groups ──────────────────────────────────────────────────────────────────


def footage_groups(groups: Iterable[Group]) -> list[Group]:
    return [group for group in groups if effect_groups.placed(group) == "footage"]


def take_of(group: Group) -> dict[str, Any] | None:
    active = group.get("active_take_id")
    return next((take for take in group.get("takes") or [] if take["id"] == active), None)


def plays(groups: Iterable[Group]) -> list[tuple[Any, ...]]:
    """What of ``groups`` the video shows."""
    return [
        (group["id"], group["placement"], group.get("active_take_id"))
        for group in footage_groups(groups)
        if not group["placement"]["bypassed"] and group.get("active_take_id")
    ]


def new_group(group_id: str, footage: dict[str, Any], take: dict[str, Any]) -> Group:
    """``footage``: the placement without its type. ``take``: `take_receipt`."""
    return EffectGroup.model_validate(
        {
            "id": group_id,
            "version": FOOTAGE_VERSION,
            "kind": "footage_change",
            "placement": {"type": "footage", **footage},
            "children": [{"id": "picture", "role": "picture"}],
            "takes": [take],
            "active_take_id": take["id"],
        }
    ).model_dump(mode="json", exclude_none=True)


def added(groups: list[Group], group: Group) -> list[Group]:
    """``groups`` with ``group`` on top. An earlier change all of whose seconds it takes goes."""
    mine = group["placement"]
    kept = [
        other
        for other in groups
        if other["id"] != group["id"]
        and not (
            effect_groups.placed(other) == "footage"
            and other["placement"]["media_id"] == mine["media_id"]
            and other["placement"]["start_s"] >= mine["start_s"] - _EPS
            and other["placement"]["end_s"] <= mine["end_s"] + _EPS
        )
    ]
    return [*kept, group]


# ── In the recipe ───────────────────────────────────────────────────────────────


def changes(groups: Iterable[Group], visuals: Mapping[str, PhoneVisualBinding]) -> list[Change]:
    found = []
    for group in footage_groups(groups):
        placement, take = group["placement"], take_of(group)
        visual = visuals.get(take["asset_id"]) if take else None
        if placement["bypassed"] or visual is None or visual.sha256 != take["sha256"]:
            continue
        found.append(
            Change(
                id=group["id"],
                visual=visual,
                **{key: placement[key] for key in ("media_id", "start_s", "end_s", "canvas")},
                trim_s=placement.get("trim_s") or 0.0,
            )
        )
    return found


def compiled(recipe: EditRecipeV2, variant: Mapping[str, Any]) -> EditRecipeV2:
    """``recipe`` with the changes of ``variant`` over her footage. When they cannot play, her own
    footage does: a change never costs her the Save (row T4)."""
    from app.services.cut_effects import STATE_FIELD  # noqa: PLC0415
    from app.services.phone_rollout import validate_phone_pilot_recipe  # noqa: PLC0415

    plain = without_changes(recipe)
    groups = variant.get(effect_groups.KEY) or []
    if not plays(groups):
        return plain
    try:
        stored = (variant.get(STATE_FIELD) or {}).get("visuals") or []
        visuals = {v.media_id: v for v in map(PhoneVisualBinding.model_validate, stored)}
        made = with_changes(plain, changes(groups, visuals))
        if made is not plain:
            validate_phone_pilot_recipe(made, allow_editor_media=True)
        return made
    except (ValueError, ValidationError) as exc:
        log.warning("footage_changes.not_shown", error=str(exc)[:200])
        return plain


def plain_request(request: Any) -> Any:
    """The last Save's request with her own footage, for a compile that starts from it: the pieces
    laid over the old cut must not reach the new one."""
    if not isinstance(request.recipe, EditRecipeV2) or not shown_in(request.recipe):
        return request
    return request.model_copy(update={"recipe": without_changes(request.recipe)})


def shown_in(recipe: EditRecipeV2) -> bool:
    return any(track.id.startswith(TRACK) for track in recipe.tracks)


# ── What can be changed ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Stretch:
    """Seconds ``in_s`` to ``out_s`` of one file the video plays in a row, pauses cut out between
    them counted in. ``clips`` are the names its pieces go by, in the recipe and in the editor."""

    slot_id: str
    clips: tuple[str, ...]
    media_id: str
    in_s: float
    out_s: float
    start_s: float
    end_s: float
    # None: an AI picture cannot lie over it.
    canvas: str | None
    crop: Crop | None


def stretches(
    recipe: EditRecipeV2, made_by_kria: Iterable[str] = (), *, join: bool = True
) -> list[Stretch]:
    """Her footage in play order. ``join``: pieces that only lost a pause between them are one."""
    recipe = without_changes(recipe)
    media, generated = media_of(recipe), set(made_by_kria)
    found: list[Stretch] = []
    for track in recipe.tracks:
        if track.kind != "video":
            continue
        in_order = sorted(track.clips, key=lambda clip: clip.timeline_start)
        for number, clip in enumerate(in_order):
            media_id = media.get(clip.source_asset_id)
            if media_id is None:
                continue
            view = None if media_id in generated else view_of(recipe, clip)
            piece = Stretch(
                slot_id=clip.id,
                clips=_names(track.id, clip.id, number),
                media_id=media_id,
                in_s=clip.source_start,
                out_s=clip.source_start + clip.source_duration,
                start_s=clip.timeline_start,
                end_s=ends(clip),
                canvas=view.canvas if view else None,
                crop=view.crop if view else None,
            )
            last = found[-1] if found else None
            if join and last is not None and _goes_on(last, piece):
                clips = (*last.clips, *piece.clips)
                found[-1] = replace(last, clips=clips, out_s=piece.out_s, end_s=piece.end_s)
            else:
                found.append(piece)
    return found


def _names(track_id: str, clip_id: str, number: int) -> tuple[str, ...]:
    """In the recipe, in the timeline the server sends, and in the one the app makes for itself
    when it was sent none (NativeEditorSources.swift)."""
    from app.pipeline.phone_subtitled_plan import INSERT_CLIP_PREFIX  # noqa: PLC0415
    from app.services.phone_talking_range import TALKING_SLOT_PREFIX  # noqa: PLC0415
    from app.services.phone_voiceover_timeline import _STEP_ID  # noqa: PLC0415

    nth = f"-{number}" if number else ""
    if clip_id.startswith(INSERT_CLIP_PREFIX):
        return clip_id, "native-phone-talking-" + clip_id
    if track_id == "subtitled":
        return clip_id, TALKING_SLOT_PREFIX + nth
    step = _STEP_ID.match(clip_id) if track_id == "narrated" else None
    return clip_id, *([step["step_id"]] if step else []), "native-phone-narrated-source" + nth


def _goes_on(last: Stretch, piece: Stretch) -> bool:
    return (
        last.media_id == piece.media_id
        and last.canvas is not None
        and (last.canvas, last.crop) == (piece.canvas, piece.crop)
        and -_EPS <= piece.in_s - last.out_s <= _JOINED_S
        and abs(piece.start_s - last.end_s) <= 0.05
    )


def pinned(edit: Any) -> EditRecipeV2 | None:
    """The recipe of the last Save: in these edits only it says which footage plays when."""
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415

    return _pinned_recipe(edit.job.assembly_plan or {}, edit.variant_key)


def shots(edit: Any, shown: Mapping[str, Any]) -> list[Stretch]:
    """The shots of an open Talking or Voiceover edit, in play order."""
    from app.services.scene_clips import scene_sources  # noqa: PLC0415

    recipe = pinned(edit)
    return stretches(recipe, scene_sources(dict(shown))) if recipe is not None else []


def part_of(
    edit: Any, shown: Mapping[str, Any], slot_id: str, from_s: float, to_s: float
) -> Stretch | None:
    """What the clip ``slot_id`` shows from ``from_s`` to ``to_s`` of the video."""
    whole = next((shot for shot in shots(edit, shown) if slot_id in shot.clips), None)
    recipe = pinned(edit)
    if whole is None or recipe is None:
        return None
    found = None
    for piece in stretches(recipe, join=False):
        start_s, end_s = max(from_s, piece.start_s), min(to_s, piece.end_s)
        if piece.slot_id not in whole.clips or end_s - start_s < _EPS:
            continue
        rate = _rate(piece)
        in_s = piece.in_s + (start_s - piece.start_s) * rate
        out_s = piece.in_s + (end_s - piece.start_s) * rate
        found = found or replace(whole, slot_id=piece.slot_id, in_s=in_s, start_s=start_s)
        found = replace(found, out_s=out_s, end_s=end_s)
    return found


def pauses(edit: Any, shown: Mapping[str, Any], footage: Stretch) -> tuple[float, ...]:
    """Where nobody hears a word in ``footage``, in seconds from its start, the middle of each: what
    was cut out of it, and in a Talking video the silence between two words (row T14)."""
    recipe = pinned(edit)
    if recipe is None:
        return ()
    pieces = [
        piece
        for piece in stretches(recipe, join=False)
        if piece.media_id == footage.media_id
        and piece.out_s > footage.in_s
        and piece.in_s < footage.out_s
    ]
    found = [
        (before.out_s + after.in_s) / 2
        for before, after in pairwise(pieces)
        if after.in_s - before.out_s > _EPS
    ]
    if edit.host == "talking":  # a voiceover is not spoken in the picture
        spoken = [
            (float(word["start_s"]), float(word["end_s"]))
            for cue in shown.get("caption_cues") or []
            for word in cue.get("words") or [cue]
        ]
        for (_, silent_s), (next_s, _) in pairwise(sorted(spoken)):
            if next_s - silent_s < _PAUSE_S:
                continue
            at_s = (silent_s + next_s) / 2
            found += [
                piece.in_s + (at_s - piece.start_s) * _rate(piece)
                for piece in pieces
                if piece.start_s < at_s < piece.end_s
            ]
    inside = {
        round(at_s - footage.in_s, 3) for at_s in found if footage.in_s < at_s < footage.out_s
    }
    return tuple(sorted(inside))


def _rate(piece: Stretch) -> float:
    return (piece.out_s - piece.in_s) / (piece.end_s - piece.start_s)


def still_plays(
    edit: Any, shown: Mapping[str, Any], footage: list[Any], changed: tuple[float, float]
) -> Stretch | None:
    """``footage`` (`FootageSeat.footage`) where the video first plays any of its seconds
    ``changed`` in the same shape and crop (row T7). Its ``clips`` are all that play any."""
    from app.services.scene_clips import scene_sources  # noqa: PLC0415

    recipe = pinned(edit)
    if recipe is None or len(footage) != 5:
        return None
    media_id, in_s, crop, canvas, out_s = footage
    first, clips = None, []
    for piece in stretches(recipe, scene_sources(dict(shown)), join=False):
        from_s, to_s = max(changed[0], piece.in_s), min(changed[1], piece.out_s)
        looks_same = (piece.canvas, list(piece.crop or ())) == (canvas, list(crop))
        if piece.media_id != media_id or not looks_same or to_s - from_s < 0.1:
            continue
        clips += piece.clips
        rate = _rate(piece)
        at_s = piece.start_s + (from_s - piece.in_s) / rate
        first = first or replace(piece, in_s=in_s, out_s=out_s, start_s=at_s)
    return first and replace(first, clips=tuple(clips))
