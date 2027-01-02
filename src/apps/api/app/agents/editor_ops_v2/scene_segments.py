"""Editor ops v2, scene segments (KRI-1715): a made scene plays as its own part of the video.

``add_scene_segment {asset_id, at_s}`` pauses a phone Talking take at ``at_s`` (seconds on the
video, as the snapshot shows them) for a scene of ``overlays.asset_pool``, and the video grows by
the scene's length. ``at_s`` 0 is an opening scene, before her first word: an explicit place
overrides the first-seconds hook rule, as an explicit insert ask does
(`phone_talking_inserts.place_inserts`). ``remove_overlay`` on the scene's row takes it out and
closes the gap.

Every lane on the video clock moves with the scene in the same draft
(`phone_scene_segments.ripple`), so the Save compiles the rows as they are. Offered only where
`scene_segments_open` holds (the family ``scene_segment``).

Do not import app.agents.edit_copilot / app.services.kria_editor_ops at module top level
(circular); import lazily inside functions.
"""

from __future__ import annotations

import math
from typing import Any

from app.agents.editor_ops_v2 import OpSpec
from app.kria.reply_language import say
from app.pipeline.phone_scene_segments import (
    Lanes,
    Pause,
    is_segment_row,
    merge_pauses,
    ripple,
    segment_row,
    unripple,
    unrippled_lanes,
)

FAMILY = "scene_segment"
_EPS = 1e-6


def _coerce_add_scene_segment(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    overlays = snapshot.get("overlays") if isinstance(snapshot, dict) else None
    pool = overlays.get("asset_pool") if isinstance(overlays, dict) else None
    scenes = {
        row.get("id") for row in pool or [] if isinstance(row, dict) and row.get("kind") == "scene"
    }
    at = payload.get("at_s")
    if (
        payload.get("asset_id") not in scenes
        or isinstance(at, bool)
        or not isinstance(at, (int, float))
        or not math.isfinite(at)
        or at < 0
    ):
        state.invalid_value()
        return None
    return {"op": name, "asset_id": payload["asset_id"], "at_s": float(at)}


SPECS: list[OpSpec] = [
    OpSpec(
        name="add_scene_segment",
        required=frozenset({"asset_id", "at_s"}),
        fields=frozenset({"asset_id", "at_s"}),
        family=frozenset({FAMILY}),
        coerce=_coerce_add_scene_segment,
        closed_note=(
            "A scene can't pause this video yet.",
            "Bu videoda bir sahne için video henüz durdurulamıyor.",
        ),
    ),
]


def _lanes(state: Any) -> Lanes:
    return Lanes(
        captions=state.captions,
        text=state.text,
        cards=state.media_overlays,
        sounds=state.sound_effects,
    )


def _set_lanes(state: Any, lanes: Lanes) -> None:
    for name, lane, rows in (
        ("captions", "captions", lanes.captions),
        ("text", "text", lanes.text),
        ("media_overlays", "media_overlays", lanes.cards),
        ("sound_effects", "sound_effects", lanes.sounds),
    ):
        if getattr(state, lane) != rows:
            setattr(state, lane, rows)
            state.changed.add(name)
    state.text_bars = list(state.text)


def _load_sounds(state: Any) -> None:
    """The effects already playing: a Talking edit keeps them only in its pinned recipe until a
    Save writes the lane, and a scene must move them too."""
    from app.services.phone_subtitled_editor import (  # noqa: PLC0415
        project_phone_subtitled_editor_sections,
    )

    if "sound_effects" in state.variant or "sound_effects" in state.changed:
        return
    sections = project_phone_subtitled_editor_sections(
        getattr(state.job, "assembly_plan", None) or {}, state.variant
    )
    state.sound_effects = [dict(r) for r in (sections or {}).get("sound_effects") or []]


def edit_pauses(variant: dict[str, Any], rows: list[dict]) -> list[Pause]:
    """Every pause of the edit as the draft has it, in play order: the clips the worker paused
    the take for (the variant's insert receipt) and the scene rows of ``rows``."""
    from app.pipeline.phone_talking_inserts import PHONE_INSERT_CLIPS_FIELD  # noqa: PLC0415

    receipt = variant.get(PHONE_INSERT_CLIPS_FIELD)
    placed = receipt.get("placed") if isinstance(receipt, dict) else None
    footage = [
        Pause(str(r.get("media_id")), float(r["at_take_s"]), float(r["duration_s"]), False)
        for r in placed or []
        if isinstance(r, dict)
        and not r.get("scene")
        and all(
            isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool)
            for k in ("at_take_s", "duration_s")
        )
    ]
    scenes = [
        (str(r.get("id")), float(r["start_s"]), float(r["end_s"]) - float(r["start_s"]))
        for r in rows
        if is_segment_row(r)
    ]
    return merge_pauses(scenes, footage)


def pause_windows(pauses: list[Pause]) -> list[tuple[float, float]]:
    """Where each pause plays on the video."""
    windows, shift = [], 0.0
    for pause in pauses:
        start = pause.at_take_s + shift
        windows.append((start, start + pause.duration_s))
        shift += pause.duration_s
    return windows


def blocked_lanes(job: Any, variant: dict[str, Any], state: Any | None = None) -> list[str]:
    """What this edit carries that a scene pause cannot move yet (empty: the scene may pause)."""
    from app.services.kria_editor_ops import background_current  # noqa: PLC0415
    from app.services.phone_editor import _previous_clip_tilts  # noqa: PLC0415
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415

    receipt = variant.get("phone_talking_multi_clip")
    receipt = receipt if isinstance(receipt, dict) else {}
    recipe = _pinned_recipe(
        getattr(job, "assembly_plan", None) or {}, str(variant.get("variant_id") or "")
    )
    blocked = unrippled_lanes(
        speaker_background=(
            state.speaker_background if state is not None else background_current(job, variant)
        ),
        color_moments=variant.get("color_moments"),
        cutaways=receipt.get("cutaways"),
        clip_tilts=_previous_clip_tilts(recipe),
        visual_blocks=variant.get("visual_blocks"),
        camera_effects=variant.get("camera_effects"),
        motion_scenes=variant.get("motion_scenes"),
        timed_cards=variant.get("phone_timed_cards"),
    )
    if variant.get("drawings"):
        blocked.append("drawings")
    if len(receipt.get("speaker_media_ids") or []) > 1:
        blocked.append("more_takes")
    return blocked


def _video_length(job: Any, variant: dict[str, Any], rows: list[dict]) -> float:
    """The video's length with the scenes of ``rows``: the pinned recipe's, less the scenes it
    pauses for, plus the scenes the draft has."""
    from app.pipeline.phone_subtitled_plan import INSERT_CLIP_PREFIX  # noqa: PLC0415
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415

    recipe = _pinned_recipe(
        getattr(job, "assembly_plan", None) or {}, str(variant.get("variant_id") or "")
    )
    if recipe is None:
        return float(variant.get("duration_s") or 0.0)
    saved_scenes = sum(
        clip.source_duration
        for track in recipe.tracks
        if track.id == "subtitled"
        for clip in track.clips
        if clip.id.startswith(INSERT_CLIP_PREFIX) and clip.source_asset_id.startswith("visual-")
    )
    drafted = sum(float(r["end_s"]) - float(r["start_s"]) for r in rows if is_segment_row(r))
    return float(recipe.duration) - saved_scenes + drafted


def scene_segments_open(job: Any, variant: dict[str, Any]) -> bool:
    """May chat pause this edit for a scene now: the account and the build may, and nothing on
    the edit is a lane the pause cannot move."""
    from app.services.generated_scenes import scene_segments_available  # noqa: PLC0415

    return scene_segments_available(getattr(job, "user_id", None)) and not blocked_lanes(
        job, variant
    )


def _bundle_time(state: Any, at_s: float) -> float:
    """``at_s`` (the snapshot's clock, which the model read) on the draft as this bundle has it
    so far: scenes it already took out close their gaps, scenes it already added open theirs
    (one at the same second plays first)."""

    def segments(rows: list[dict]) -> dict[str, tuple[float, float]]:
        return {
            str(r.get("id")): (float(r["start_s"]), float(r["end_s"]) - float(r["start_s"]))
            for r in rows
            if is_segment_row(r)
        }

    before = segments([r for r in state.variant.get("media_overlays") or [] if isinstance(r, dict)])
    now = segments(state.media_overlays)
    t = at_s
    for start, length in sorted((before[key] for key in before if key not in now), reverse=True):
        t = start if start <= t < start + length else t - length if t >= start + length else t
    shift = 0.0
    for start, length in sorted(now[key] for key in now if key not in before):
        if start - shift <= t + _EPS:
            shift += length
    return t + shift


def _mid_word_end(captions: list[dict], point: float) -> float:
    """``point``, or the end of the word it falls inside: a scene never splits a word."""
    for cue in captions:
        for word in cue.get("words") or []:
            if isinstance(word, dict) and word["start_s"] + _EPS < point < word["end_s"] - _EPS:
                return float(word["end_s"])
    return point


def _op_add_scene_segment(state: Any, op: dict[str, Any]) -> None:
    from app.kria.recipes_v2 import MAX_TIMELINE_S  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    asset = state.pool_assets.get(str(op.get("asset_id")))
    if asset is None or asset.kind != "scene" or not asset.duration_s:
        raise KriaEditorOpError("That scene isn't ready to place yet")
    if any(row.get("src_gcs_path") == asset.gcs_path for row in state.media_overlays):
        raise KriaEditorOpError(
            "That scene is already in the video -- take it out first to place it again"
        )
    blocked = blocked_lanes(state.job, state.variant, state)
    if blocked:
        raise KriaEditorOpError(
            say(
                en="A scene can't pause this video yet: it has {lanes}",
                tr="Bu videoda bir sahne için video henüz durdurulamıyor: {lanes} var",
                lanes=", ".join(b.replace("_", " ") for b in blocked),
            )
        )
    length = float(asset.duration_s)
    pauses = edit_pauses(state.variant, state.media_overlays)
    total = _video_length(state.job, state.variant, state.media_overlays)
    if total + length > MAX_TIMELINE_S:
        raise KriaEditorOpError("The video would be too long for the iPhone with that scene")
    point = _mid_word_end(state.captions, min(_bundle_time(state, float(op["at_s"])), total))
    for start, end in pause_windows(pauses):
        if start + _EPS < point < end - _EPS:
            raise KriaEditorOpError(
                "Another clip has the video paused there -- pick a moment before or after it"
            )
    _load_sounds(state)
    _set_lanes(state, ripple(_lanes(state), point, length))
    state.changed.add("media_overlays")
    state.media_overlays.append(
        segment_row(
            asset_id=str(op["asset_id"]),
            gcs_path=asset.gcs_path,
            start_s=point,
            duration_s=length,
        )
    )
    state.summary = say(en="Add a scene", tr="Sahne ekle")


def remove_segment(state: Any, row: dict[str, Any]) -> None:
    """Take a scene row out and close the gap it leaves (called by ``remove_overlay``)."""
    state.media_overlays = [r for r in state.media_overlays if r is not row]
    state.changed.add("media_overlays")
    _load_sounds(state)
    start, end = float(row["start_s"]), float(row["end_s"])
    _set_lanes(state, unripple(_lanes(state), start, end - start))


def _op_add_scene_clip(state: Any, op: dict[str, Any]) -> None:
    """Compile-only (KRI-1717): ``add_scene_clip {asset_id, at_index}`` plays a made scene of the
    pool as a clip of a phone Montage, before active slot ``at_index`` (0 opens the video; never
    after the last). The scene must already be an editor source of the edit (the scene set admits
    it). It plays whole, silent, at rate 1, with hard cuts on both sides; every other clip keeps
    its window. Chat is not taught it."""
    from app.routes.generative_jobs import _guided_v2_revision  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415
    from app.services.scene_clips import slot_id  # noqa: PLC0415

    asset_id = str(op.get("asset_id"))
    asset = state.pool_assets.get(asset_id)
    if asset is None or asset.kind != "scene" or not asset.duration_s:
        raise KriaEditorOpError("That scene isn't ready to place yet")
    sources = (_guided_v2_revision(state.job, state.variant) or {}).get("sources") or []
    index = next((i for i, row in enumerate(sources) if str(row.get("media_id")) == asset_id), None)
    if index is None:
        raise KriaEditorOpError("That scene isn't a source of this video yet")
    key = slot_id(asset_id)
    # A scene taken out and added again is a new clip, not the removed row brought back.
    state.slots = [
        row for row in state.slots if not (row.get("removed") and row.get("slot_id") == key)
    ]
    active = [i for i, row in enumerate(state.slots) if not row.get("removed")]
    if any(state.slots[i].get("slot_id") == key for i in active):
        raise KriaEditorOpError(
            "That scene is already in the video -- take it out first to place it again"
        )
    at = op.get("at_index")
    if isinstance(at, bool) or not isinstance(at, int) or not 0 <= at < len(active):
        raise KriaEditorOpError("A scene goes before one of the video's clips")
    if at:
        before = state.slots[active[at - 1]]
        before["transition_after"] = "cut"
        before["transition_duration_s"] = None
    length = float(sources[index].get("duration_s") or asset.duration_s)
    state.slots.insert(
        active[at],
        {
            "slot_id": key,
            "clip_index": index,
            "media_id": asset_id,
            "media_kind": "video",
            "source_duration_s": length,
            "in_s": 0.0,
            "duration_s": length,
            "duration_beats": None,
            "removed": False,
            "muted": True,
            "layout": "fullscreen",
            "transition_after": "cut",
            "transition_duration_s": None,
            "look_preset": "none",
        },
    )
    state.changed.add("timeline")
    state.summary = say(en="Add a scene", tr="Sahne ekle")


def register_handlers() -> None:
    from app.services import kria_editor_ops  # noqa: PLC0415

    kria_editor_ops.register_handler("add_scene_clip", _op_add_scene_clip)
    kria_editor_ops.register_handler("add_scene_segment", _op_add_scene_segment)
