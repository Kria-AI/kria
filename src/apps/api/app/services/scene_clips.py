"""A generated scene as a clip of a phone Montage (KRI-1717, Montage half).

A Montage has no speech, so a scene is the creator's own prompt made into a silent clip of the
sequence: an opening clip, or a clip between two of hers, played whole. Its length ``L`` is
decided before it is designed, and the scene is designed and rendered at exactly ``L``.

* **Length.** A requested length wins. Otherwise use 3 s, or, if beats are known (the
  song analysis ``beats_s`` against the song's start in the edit), ``L`` is the span of whole
  beat intervals nearest 3 s that fits the timeline, in whole frames. Every later cut moves by
  ``L`` against the song. An insertion point within a frame of its beat
  (a cut the planner snapped, rounded to frames, or moved by an earlier scene's rounding) is
  taken up into ``L``, so the scene ends on the beat and the rounding never adds up scene after
  scene; a point further off (a song that starts between beats) keeps the plain span.
* **Where.** The first scene opens the video; each later one goes at the first boundary after
  her clip 1, clip 2, ... that is not next to another scene. Never after the last clip. Clip
  records are not read: the place is structural.
* **Identity.** A scene clip is an editor source (the server-side admission a phone makes for a
  Visuals video, ``_editor_sources_v1``) whose row carries ``scene_clip``; its timeline slot is
  ``scene-<asset id>``, which is also the placement id the scene set's Undo names.
* **Whole length.** A slot of a scene clip plays the scene from its first frame, at rate 1, for
  its own length (one frame of wire rounding). A Save or a chat edit that changes that is
  refused (``length_changed``): to change it, take it out.
* **Hard cuts.** Both edges of a scene clip are cuts. A chat edit keeps them cuts
  (`harden_scene_edges`), also after a move; a Save with anything else is refused
  (``scene_hard_cut``).

Lanes the editor cannot move with an inserted clip refuse the scene before it is designed
(`blocked_lanes`): the colour moments and the exact-timed cards keep the video seconds they were
pinned at, and drawings are not projected through a timeline change.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from app.pipeline.scene_doc import MAX_SCENE_S, SCENE_FPS

SCENE_CLIP_FIELD = "scene_clip"
SLOT_PREFIX = "scene-"
DEFAULT_LENGTH_S = 3.0
MIN_LENGTH_S = 2.0
FRAME_S = 1.0 / SCENE_FPS


def slot_id(asset_id: object) -> str:
    return f"{SLOT_PREFIX}{asset_id}"


def whole_frames(seconds: float) -> float:
    return round(seconds * SCENE_FPS) / SCENE_FPS


# -- where ---------------------------------------------------------------------------------------


def _first_room(scenes: Sequence[bool]) -> int | None:
    """The opening, then the boundary after her clip 1, clip 2, ...; never after the last slot
    and never beside a scene."""
    clips_end = [index + 1 for index, scene in enumerate(scenes) if not scene]
    for at in (0, *clips_end):
        if at >= len(scenes):
            continue
        if scenes[at] or (at > 0 and scenes[at - 1]):
            continue
        return at
    return None


def next_index(scenes: Sequence[bool], reserved: int = 0) -> int | None:
    """Where the next scene goes in the active slots (True for a scene, in play order): 0 opens
    the video, ``i`` plays between slot ``i - 1`` and slot ``i``. ``reserved`` scenes still
    being made take the first rooms, so a scene with no room left is refused before its
    design is paid for."""
    flags = list(scenes)
    for _ in range(reserved):
        at = _first_room(flags)
        if at is None:
            return None
        flags.insert(at, True)
    return _first_room(flags)


def fits(*, slots: int, sources: int, total_s: float) -> bool:
    """Would the edit, with its new scene clips, stay inside the editor's limits: the timeline's
    slots and length, and the sources one revision may name. Checked before a scene is designed,
    because the placement would refuse it after the design and the render were paid for."""
    from app.schemas.edit_proposal import (  # noqa: PLC0415
        MAX_EDIT_PROPOSAL_MEDIA,
        MAX_PROPOSAL_DURATION_S,
    )
    from app.services.editor_limits import EDITOR_MAX_TIMELINE_SLOTS  # noqa: PLC0415

    return (
        slots <= EDITOR_MAX_TIMELINE_SLOTS
        and sources <= MAX_EDIT_PROPOSAL_MEDIA
        and total_s <= float(MAX_PROPOSAL_DURATION_S) + 1e-6
    )


# -- length --------------------------------------------------------------------------------------


def scene_length(at_s: float, beats: Sequence[float]) -> tuple[float, bool]:
    """``L`` for a scene that starts at ``at_s`` on the video, and whether it snapped to the
    song's beats (``beats`` on the video's clock). The span is a difference of two beat times,
    so an insertion point between beats (an off-beat song start) still moves every later cut by
    whole beats."""
    beats = sorted(b for b in beats if math.isfinite(b))
    if not beats:
        return DEFAULT_LENGTH_S, False
    anchor = min(range(len(beats)), key=lambda i: (abs(beats[i] - at_s), i))
    offset = at_s - beats[anchor]
    offset = offset if abs(offset) <= FRAME_S + 1e-9 else 0.0
    spans = [
        span
        for span in (whole_frames(beat - beats[anchor] - offset) for beat in beats[anchor + 1 :])
        if MIN_LENGTH_S - 1e-9 <= span <= MAX_SCENE_S + 1e-9
    ]
    if not spans:
        return DEFAULT_LENGTH_S, False
    return min(spans, key=lambda span: (abs(span - DEFAULT_LENGTH_S), span)), True


def effective_plan(assembly: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any] | None:
    """The guided plan the phone plays now: the last Save's, else the worker's, else the
    approval's."""
    from app.services.phone_editor import (  # noqa: PLC0415
        PHONE_EDITOR_PLAN_FIELD,
        PHONE_EDITOR_SAVED_PLAN_FIELD,
    )

    for plan in (
        variant.get(PHONE_EDITOR_SAVED_PLAN_FIELD),
        variant.get(PHONE_EDITOR_PLAN_FIELD),
        assembly.get("guided_story_execution_plan"),
    ):
        if isinstance(plan, dict):
            return plan
    return None


def video_beats(item: Any, plan: dict[str, Any], revision: dict[str, Any] | None) -> list[float]:
    """Her background song's beats on the video's clock, or none: no song, a song she removed,
    or an analysis of another generation. The song starts where the edit starts it (her move of
    the start in the editor wins over the plan's)."""
    from app.schemas.user_song import SongAnalysis  # noqa: PLC0415

    song = plan.get("user_song")
    if not isinstance(song, dict) or song.get("mode") != "background":
        return []
    edit = (revision or {}).get("user_song") or {}
    if edit.get("removed"):
        return []
    start = float(
        edit["window_start_s"] if edit.get("window_start_s") is not None else song["window_start_s"]
    )
    try:
        analysis = SongAnalysis.model_validate(getattr(item, "song_analysis", None) or {})
    except ValueError:
        return []
    if (
        analysis.status != "ready"
        or analysis.generation != int(song["generation"])
        or getattr(item, "song_generation", None) != analysis.generation
    ):
        return []
    return sorted(b - start for b in analysis.beats_s if b - start >= -FRAME_S / 2)


def length_receipt(ed: Any, edit: dict[str, Any], at_s: float, binding: Any) -> dict[str, Any]:
    """What the scene clip's admission records: its own length, where it starts on the video and
    whether that length is whole beats of her song from there."""
    from app.routes.generative_jobs import _guided_v2_revision  # noqa: PLC0415

    plan = effective_plan(ed.job.assembly_plan or {}, ed.variant) or {}
    wanted, snapped = scene_length(
        at_s, video_beats(ed.item, plan, _guided_v2_revision(ed.job, edit))
    )
    length = float(binding.duration_s)
    return {
        "length_s": length,
        "at_s": round(at_s, 3),
        "on_beats": snapped and abs(wanted - length) <= FRAME_S / 2 + 1e-6,
    }


# -- identity ------------------------------------------------------------------------------------


def scene_sources(variant: dict[str, Any]) -> dict[str, float]:
    """Every admitted scene clip of ``variant``: its media id and its own length."""
    from app.services.phone_editor_sources import EDITOR_SOURCES_FIELD  # noqa: PLC0415

    registry = variant.get(EDITOR_SOURCES_FIELD)
    rows = registry.get("sources") if isinstance(registry, dict) else None
    return {
        str(row["media_id"]): float(row["duration_s"])
        for row in rows or []
        if isinstance(row, dict)
        and row.get("status") == "ready"
        and isinstance(row.get(SCENE_CLIP_FIELD), dict)
        and isinstance(row.get("duration_s"), (int, float))
    }


def admit(
    job: Any, plan: dict[str, Any], variant_key: str, binding: Any, receipt: dict[str, Any]
) -> dict[str, Any]:
    """Admit the scene's Visuals receipt (``binding``) as an editor source of ``plan``'s variant,
    the server's side of the phone's own Visuals admission (`tasks.editor_sources._admit`), and
    mark it a scene clip with ``receipt``. Mutates ``plan``; returns the variant. ``ValueError``
    when it cannot be admitted (an identity conflict, the source limit, or a visual the edit
    already plays as one of its own)."""
    import copy  # noqa: PLC0415

    from app.routes.generative_jobs import _guided_v2_revision  # noqa: PLC0415
    from app.services.phone_editor_sources import EDITOR_SOURCES_FIELD  # noqa: PLC0415
    from app.tasks.editor_sources import _admit  # noqa: PLC0415

    variant = next(v for v in plan["variants"] if v.get("variant_id") == variant_key)
    registry = copy.deepcopy(variant.get(EDITOR_SOURCES_FIELD) or {})
    registry.setdefault("imports", {})
    registry.setdefault("sources", [])
    _admit(
        registry,
        catalog=(_guided_v2_revision(job, variant) or {}).get("sources") or [],
        source={
            "media_id": binding.media_id,
            "lane": "asset",
            "gcs_path": binding.gcs_path,
            "generation": binding.generation,
            "kind": "video",
            "duration_s": binding.duration_s,
        },
        receipt_key="visual_binding",
        receipt=binding.model_dump(mode="json"),
        assembly=plan,
    )
    row = next((r for r in registry["sources"] if r.get("media_id") == binding.media_id), None)
    if row is None:
        raise ValueError("the scene is already part of the video")
    row[SCENE_CLIP_FIELD] = receipt
    variant[EDITOR_SOURCES_FIELD] = registry
    return variant


@dataclass(frozen=True)
class Slot:
    media_id: str
    slot_id: str
    start_s: float
    end_s: float


def timeline(job: Any, edit: dict[str, Any]) -> list[Slot]:
    """The edit's clips in play order on the video's clock, as the editor would save them."""
    from app.routes.generative_jobs import _guided_v2_revision  # noqa: PLC0415
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415
    from app.services.kria_editor_timeline import guided_segments_for_rows  # noqa: PLC0415

    guided = _guided_v2_revision(job, edit)
    if guided is None:
        return []
    rows = _variant_slots(edit, job)
    return [
        Slot(
            str(segment["media_id"]),
            str(segment["segment_id"]),
            float(segment["output_start_s"]),
            float(segment["output_end_s"]),
        )
        for segment in guided_segments_for_rows(guided, rows)
    ]


@dataclass(frozen=True)
class Occurrence:
    """One placement of a source on the timeline, as a Save segment or a chat slot has it."""

    slot_id: str
    media_id: str
    source_start_s: float
    duration_s: float
    rate: float
    held: bool


def plays_whole(scenes: dict[str, float], occurrence: Occurrence) -> bool:
    length = scenes.get(occurrence.media_id)
    return length is None or (
        abs(occurrence.duration_s - length) <= FRAME_S + 1e-6
        and occurrence.source_start_s <= FRAME_S + 1e-6
        and abs(occurrence.rate - 1.0) <= 1e-9
        and not occurrence.held
    )


def changed_scene_segment(
    variant: dict[str, Any], segments: Iterable[dict[str, Any]]
) -> str | None:
    """The id of a Save segment that cuts, trims, retimes or holds a scene clip, if any."""
    scenes = scene_sources(variant)
    for segment in segments if scenes else ():
        occurrence = Occurrence(
            str(segment.get("segment_id")),
            str(segment.get("media_id")),
            float(segment.get("source_start_s") or 0.0),
            float(segment.get("duration_s") or 0.0),
            float(segment.get("playback_rate") or 1.0),
            bool(segment.get("freeze_hold_s")),
        )
        if not plays_whole(scenes, occurrence):
            return occurrence.slot_id
    return None


def changed_scene_slot(
    variant: dict[str, Any], rows: Iterable[dict[str, Any]], sources: Sequence[dict[str, Any]]
) -> bool:
    """Does a chat draft's active slot (``clip_index`` into ``sources``) change a scene clip?"""
    scenes = scene_sources(variant)
    for row in rows if scenes else ():
        index = row.get("clip_index")
        if row.get("removed") or not isinstance(index, int) or not 0 <= index < len(sources):
            continue
        occurrence = Occurrence(
            str(row.get("slot_id")),
            str(sources[index].get("media_id")),
            float(row.get("in_s") or 0.0),
            float(row.get("duration_s") or 0.0),
            float(row.get("playback_rate") or 1.0),
            bool(row.get("freeze_hold_s")),
        )
        if not plays_whole(scenes, occurrence):
            return True
    return False


def _soft_scene_edges(
    scenes: dict[str, float], placed: Sequence[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    """The rows of ``placed`` (media id and row, in play order) whose transition touches a scene."""
    return [
        row
        for (media_id, row), (after_id, _after) in zip(placed, placed[1:], strict=False)
        if (media_id in scenes or after_id in scenes)
        and not row.get("split_section_id")  # its transition is inside its own panel
        and (row.get("transition_after") or "cut") != "cut"
    ]


def soft_scene_segment(variant: dict[str, Any], segments: Iterable[dict[str, Any]]) -> bool:
    """Does a Save put a transition on a scene clip's edge?"""
    scenes = scene_sources(variant)
    return bool(_soft_scene_edges(scenes, [(str(s.get("media_id")), s) for s in segments]))


def harden_scene_edges(
    variant: dict[str, Any], rows: Iterable[dict[str, Any]], sources: Sequence[dict[str, Any]]
) -> bool:
    """Turn every transition on a scene clip's edge of a chat draft into a cut; were there any?"""
    placed = [
        (str(sources[row["clip_index"]].get("media_id")), row)
        for row in rows
        if not row.get("removed")
        and isinstance(row.get("clip_index"), int)
        and 0 <= row["clip_index"] < len(sources)
    ]
    soft = _soft_scene_edges(scene_sources(variant), placed)
    for row in soft:
        row.update(transition_after="cut", transition_duration_s=None)
    return bool(soft)


def blocked_lanes(job: Any, variant: dict[str, Any]) -> list[str]:
    """What this Montage carries that an inserted clip would leave on the wrong second."""
    from app.pipeline.phone_timed_cards import TIMED_CARDS_FIELD  # noqa: PLC0415
    from app.routes.generative_jobs import _guided_v2_revision  # noqa: PLC0415

    blocked = []
    moments = variant.get("color_moments")
    if isinstance(moments, dict) and (moments.get("moments") or moments.get("end_fade")):
        blocked.append("colour moments")
    if variant.get(TIMED_CARDS_FIELD):
        blocked.append("timed cards")
    if variant.get("drawings") or (_guided_v2_revision(job, variant) or {}).get("drawings"):
        blocked.append("drawings")
    return blocked


def prompt_passage(prompt: str, length_s: float) -> list[Any]:
    """Her prompt's words spread evenly over the scene's own clock (0 to ``L``): the designer
    reads a passage's span as the scene's length, and on a Montage her prompt is all she said."""
    from app.agents.scene_designer import PassageWord  # noqa: PLC0415

    words = [word[:48] for word in prompt.split() if word.strip()]
    step = length_s / max(1, len(words))
    return [
        PassageWord(
            text=word,
            start_s=round(i * step, 6),
            end_s=length_s if i == len(words) - 1 else round((i + 1) * step, 6),
        )
        for i, word in enumerate(words)
    ]
