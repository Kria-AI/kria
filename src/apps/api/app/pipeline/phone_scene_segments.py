"""A generated scene as its own segment of a phone Talking edit (KRI-1715).

"A full background with animated text, then cut to my video": the take PAUSES for the scene and
resumes at the second it stopped, so the video grows by the scene's length and nothing she said
is lost. It is the insert lane of parent KRI-1151 (`phone_talking_inserts`) with a Visuals video
in place of one of her clips, played silent.

**Clocks.** Three, and every function here names the one it takes:

* the original take: the first speaker's source seconds (`overlay_transcript`, scene ideas);
* the cut take: her kept seconds with no pause counted (`PhoneInsert.at_take_s`);
* the video: what plays, every cut and every pause counted. Captions, text, cards, sounds,
  drawings and the segment rows below are all on this clock.

**The row.** In the editor a segment is a ``media_overlays`` row with ``display_mode:
"segment"``, on the video clock, as long as its scene (`segment_row`). The pinned recipe is
where it lives between Saves: the editor projection derives the row from the recipe's
``insert-`` clip (`rows_from_recipe`), and a Save turns rows back into inserts
(`merge_pauses`). Everything else on the video clock moves when a scene is added or taken out
(`ripple`, `unripple`), once, when the draft is written: a Save never moves a lane.

**Ripple policy** (a scene at video second ``p`` lasting ``L``):

| Lane | At or after ``p`` | Across ``p`` |
| --- | --- | --- |
| captions | ``+L`` | split by word: each word plays once, on its own side |
| text rows | ``+L`` | split in two (``-b``), a part under 0.3 s dropped; "whole video" rows stay |
| cards | ``+L`` | split in two (``-b``); a video card's second part resumes its footage |
| other segments | ``+L`` | cannot happen: ``p`` inside a segment is refused |
| sound effects | ``+L`` | an effect that started keeps playing (not split) |
| music bed | not moved: it plays on under the scene, which is silent | |

Lanes with no rule refuse the scene (`unrippled_lanes`): a speaker background (it would mask
the scene), colour moments (the editor never sends them back), footage cutaways (recipe-only),
tilted speaker clips (their ids shift), pictures (`visual_blocks`, tied to their footage
length), drawings, camera effects, timed cards and more than one take. A caller places the
scene as a cover instead.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.pipeline.phone_subtitled_plan import INSERT_CLIP_PREFIX, PhoneInsert
from app.pipeline.phone_talking_inserts import _warp_cues, _warp_rows
from app.services.phone_sources import PhoneVisualBinding

SEGMENT_DISPLAY = "segment"
SEGMENT_ID_PREFIX = "scene-segment-"
# A row's window may differ from its scene's length by one 30 fps frame (rounding on the wire).
LENGTH_TOLERANCE_S = 1 / 30 + 1e-3
_EPS = 1e-6
_MIN_PART_S = 0.3


class SegmentRefused(ValueError):
    """The scene cannot pause the video here. ``code`` names why; the message is for the creator."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class Pause:
    """One clip the take pauses for: where, on the cut take, and for how long."""

    key: str
    at_take_s: float
    duration_s: float
    scene: bool


def is_segment_row(row: object) -> bool:
    return isinstance(row, Mapping) and row.get("display_mode") == SEGMENT_DISPLAY


def segment_row(*, asset_id: str, gcs_path: str, start_s: float, duration_s: float) -> dict:
    """The editor row of a scene that plays at ``start_s`` on the video clock."""
    start = round(float(start_s), 6)
    return {
        "id": f"{SEGMENT_ID_PREFIX}{asset_id}",
        "kind": "video",
        "src_gcs_path": gcs_path,
        "display_mode": SEGMENT_DISPLAY,
        "position": "custom",
        "start_s": start,
        "end_s": round(start + float(duration_s), 6),
        "clip_trim_start_s": 0.0,
        "x_frac": 0.5,
        "y_frac": 0.5,
        "scale": 1.0,
        "z": 0,
    }


def segment_windows(rows: Sequence[object]) -> list[tuple[float, float]]:
    return sorted(
        (float(row["start_s"]), float(row["end_s"]))  # type: ignore[index]
        for row in rows
        if is_segment_row(row)
    )


# -- clocks ------------------------------------------------------------------------------------


def cut_time(original_s: float, keep_segments: Sequence[tuple[float, float]]) -> float:
    """An original-take second on the cut take. A second inside a removed span is the seam it
    falls in: the pause sits where the kept speech meets, never inside a cut."""
    t = float(original_s)
    kept = 0.0
    for start, end in keep_segments:
        if t <= start:
            return kept
        if t < end:
            return kept + (t - start)
        kept += end - start
    return kept


def video_time(take_s: float, pauses: Sequence[Pause]) -> float:
    """A cut-take second on the video: later by every pause at or before it (a new pause at the
    same instant plays after the ones already there)."""
    return take_s + sum(p.duration_s for p in pauses if p.at_take_s <= take_s + _EPS)


def take_time(video_s: float, pauses: Sequence[Pause]) -> float:
    """A video second on the cut take: earlier by every pause that ended before it. A second
    inside a pause is that pause's take point."""
    shift = 0.0
    for pause in pauses:
        start = pause.at_take_s + shift
        if video_s < start + _EPS:
            break
        if video_s < start + pause.duration_s:
            return pause.at_take_s
        shift += pause.duration_s
    return video_s - shift


def original_time(cut_s: float, keep_segments: Sequence[tuple[float, float]]) -> float:
    """A cut-take second on the original take (the inverse of `cut_time`)."""
    kept = 0.0
    for start, end in keep_segments:
        if cut_s <= kept + (end - start) + _EPS:
            return start + max(0.0, cut_s - kept)
        kept += end - start
    return keep_segments[-1][1] if keep_segments else cut_s


def merge_pauses(
    segments: Sequence[tuple[str, float, float]], footage: Sequence[Pause]
) -> list[Pause]:
    """Scene segments (``key``, video start, length) and footage pauses (cut-take points) as one
    list in play order, each scene with its cut-take point.

    Footage keeps its take point, so a scene added before it moves it later on the video. A
    scene that starts inside another pause is refused (``inside_pause``)."""
    ordered = sorted(segments, key=lambda s: s[1])
    pending = sorted(footage, key=lambda p: p.at_take_s)
    out: list[Pause] = []
    shift = 0.0
    reach = 0.0  # where the last placed pause ends on the video
    for key, start, length in ordered:
        while pending and pending[0].at_take_s + shift < start - _EPS:
            done = pending.pop(0)
            out.append(done)
            reach = done.at_take_s + shift + done.duration_s
            shift += done.duration_s
        if start < reach - _EPS:
            raise SegmentRefused(
                "inside_pause", "A scene can't start while another clip has the video paused"
            )
        at = max(0.0, round(start - shift, 6))
        out.append(Pause(key, at, float(length), True))
        shift += float(length)
        reach = start + float(length)
    out.extend(pending)
    return out


def footage_pauses(inserts: Sequence[PhoneInsert]) -> list[Pause]:
    return [Pause(i.media_id, i.at_take_s, i.duration_s, i.is_visual) for i in inserts]


# -- the Save ----------------------------------------------------------------------------------


def segment_inserts(
    rows: Sequence[object],
    *,
    visuals: Sequence[PhoneVisualBinding],
    footage: Sequence[PhoneInsert],
) -> tuple[PhoneInsert, ...]:
    """Every insert a Save compiles: ``footage`` (her clips, from the pinned recipe) and one
    silent scene per segment row, in play order. Raises `SegmentRefused` for a row that names no
    pinned video, repeats a scene, changed its length or starts inside another pause."""
    by_path = {v.gcs_path: v for v in visuals if v.kind == "video"}
    scenes: dict[str, PhoneVisualBinding] = {}
    windows: list[tuple[str, float, float]] = []
    for row in rows:
        if not is_segment_row(row):
            continue
        binding = by_path.get(str(row.get("src_gcs_path")))  # type: ignore[union-attr]
        if binding is None:
            raise SegmentRefused(
                "not_pinned", "That scene isn't one Kria pinned for this video -- make it again"
            )
        if binding.media_id in scenes:
            raise SegmentRefused("repeated", "A scene can pause the video only once")
        start, end = float(row["start_s"]), float(row["end_s"])  # type: ignore[index]
        length = float(binding.duration_s or 0.0)
        if abs((end - start) - length) > LENGTH_TOLERANCE_S:
            raise SegmentRefused(
                "length_changed", "A scene that pauses the video always plays its whole length"
            )
        scenes[binding.media_id] = binding
        windows.append((binding.media_id, start, length))
    plain = [i for i in footage if not i.is_visual]
    by_key = {i.media_id: i for i in plain}
    out: list[PhoneInsert] = []
    for pause in merge_pauses(windows, footage_pauses(plain)):
        if pause.scene:
            out.append(
                PhoneInsert(binding=scenes[pause.key], at_take_s=pause.at_take_s, keep_audio=False)
            )
        else:
            out.append(by_key[pause.key])
    return tuple(out)


def rows_from_recipe(recipe: Any, visuals: Sequence[PhoneVisualBinding]) -> list[dict]:
    """The segment rows a pinned recipe plays: each scene ``insert-`` clip on its main track."""
    track = next((t for t in getattr(recipe, "tracks", ()) if t.id == "subtitled"), None)
    if track is None:
        return []
    by_asset = {v.render_asset().id: v for v in visuals if v.kind == "video"}
    rows = []
    for clip in sorted(track.clips, key=lambda c: c.timeline_start):
        visual = by_asset.get(clip.source_asset_id)
        if not clip.id.startswith(INSERT_CLIP_PREFIX) or visual is None:
            continue
        rows.append(
            segment_row(
                asset_id=visual.media_id,
                gcs_path=visual.gcs_path,
                start_s=clip.timeline_start,
                duration_s=clip.source_duration,
            )
        )
    return rows


def same_scene_set(a: Sequence[PhoneInsert], b: Sequence[PhoneInsert]) -> bool:
    """Do two insert lists pause for the same scenes at the same take points?"""

    def scenes(inserts: Sequence[PhoneInsert]) -> list[tuple[str, float]]:
        return sorted((i.media_id, round(i.at_take_s, 3)) for i in inserts if i.is_visual)

    return scenes(a) == scenes(b)


# -- the draft: ripple and unripple ----------------------------------------------------------


def unrippled_lanes(
    *,
    speaker_background: object = None,
    color_moments: object = None,
    cutaways: object = (),
    clip_tilts: object = None,
    visual_blocks: object = (),
    camera_effects: object = (),
    motion_scenes: object = (),
    timed_cards: object = (),
) -> list[str]:
    """The lanes this edit carries that a scene pause cannot move yet (see the module doc)."""
    moments = color_moments if isinstance(color_moments, Mapping) else {}
    named = {
        "speaker_background": bool(speaker_background),
        "color_moments": bool(moments.get("moments") or moments.get("end_fade")),
        "cutaways": bool(cutaways),
        "clip_tilts": bool(clip_tilts),
        "visual_blocks": bool(visual_blocks),
        "camera_effects": bool(camera_effects),
        "motion_scenes": bool(motion_scenes),
        "timed_cards": bool(timed_cards),
    }
    return [name for name, present in named.items() if present]


def _whole_video(row: Mapping) -> bool:
    params = row.get("source_params")
    return isinstance(params, Mapping) and bool(params.get("whole_video"))


def _ripple_text(rows: Sequence[dict], point: float, length: float) -> list[dict]:
    """In row order (it is the draw order); a split row's two parts sit where it was."""
    return [
        moved
        for row in rows
        for moved in ([row] if _whole_video(row) else _warp_rows([row], point, length))
    ]


def _ripple_captions(cues: Sequence[dict], point: float, length: float) -> list[dict]:
    """A cue split by the pause keeps its id before it; the part after is ``<id>-b``."""
    out: list[dict] = []
    seen: set[object] = set()
    for cue in _warp_cues(cues, point, length):
        if cue.get("id") is not None and cue.get("id") in seen:
            cue = {**cue, "id": f"{cue['id']}-b"}
        seen.add(cue.get("id"))
        out.append(cue)
    return out


def _ripple_cards(cards: Sequence[dict], point: float, length: float) -> list[dict]:
    out: list[dict] = []
    for card in cards:
        start, end = float(card.get("start_s") or 0.0), float(card.get("end_s") or 0.0)
        if end <= point + _EPS:
            out.append(card)
        elif start >= point - _EPS:
            out.append({**card, "start_s": start + length, "end_s": end + length})
        else:
            if point - start >= _MIN_PART_S:
                out.append({**card, "end_s": point})
            if end - point >= _MIN_PART_S:
                resumed = {**card, "id": f"{card.get('id')}-b", "start_s": point + length}
                resumed["end_s"] = end + length
                if card.get("kind") == "video":
                    trim = float(card.get("clip_trim_start_s") or 0.0)
                    resumed["clip_trim_start_s"] = round(trim + (point - start), 6)
                out.append(resumed)
    return out


def _ripple_sounds(sounds: Sequence[dict], point: float, length: float) -> list[dict]:
    return [
        {**s, "at_s": round(float(s.get("at_s") or 0.0) + length, 6)}
        if float(s.get("at_s") or 0.0) >= point - _EPS
        else s
        for s in sounds
    ]


@dataclass
class Lanes:
    """The video-clock lanes of a Talking draft a scene pause moves."""

    captions: list[dict]
    text: list[dict]
    cards: list[dict]
    sounds: list[dict]


def ripple(lanes: Lanes, point: float, length: float) -> Lanes:
    """``lanes`` with a scene of ``length`` seconds inserted at video second ``point``."""
    return Lanes(
        captions=_ripple_captions(lanes.captions, point, length),
        text=_ripple_text(lanes.text, point, length),
        cards=_ripple_cards(lanes.cards, point, length),
        sounds=_ripple_sounds(lanes.sounds, point, length),
    )


def _close_window(start: float, end: float, point: float, length: float) -> tuple[float, float]:
    """A window with ``[point, point + length)`` taken out of the video."""

    def mapped(t: float) -> float:
        if t <= point:
            return t
        if t >= point + length:
            return t - length
        return point

    return mapped(start), mapped(end)


def _unripple_windows(rows: Sequence[dict], point: float, length: float) -> list[dict]:
    out: list[dict] = []
    for row in rows:
        start, end = _close_window(
            float(row.get("start_s") or 0.0), float(row.get("end_s") or 0.0), point, length
        )
        if end - start <= _EPS:
            continue  # it showed only over the scene
        moved = {**row, "start_s": round(start, 6), "end_s": round(end, 6)}
        original_start = float(row.get("start_s") or 0.0)
        if row.get("kind") == "video" and point < original_start < point + length:
            # Its footage skips what played over the scene.
            skipped = point + length - original_start
            moved["clip_trim_start_s"] = round(
                float(row.get("clip_trim_start_s") or 0.0) + skipped, 6
            )
        out.append(moved)
    return out


def _unripple_captions(cues: Sequence[dict], point: float, length: float) -> list[dict]:
    out: list[dict] = []
    for cue in cues:
        words = [
            w
            for w in cue.get("words") or []
            if isinstance(w, dict)
            and not (float(w["start_s"]) >= point - _EPS and float(w["end_s"]) <= point + length)
        ]
        start, end = _close_window(float(cue["start_s"]), float(cue["end_s"]), point, length)
        if end - start <= _EPS:
            continue
        moved = {**cue, "start_s": round(start, 6), "end_s": round(end, 6)}
        if cue.get("words"):
            moved["words"] = [
                {
                    **w,
                    "start_s": round(_close_window(w["start_s"], w["end_s"], point, length)[0], 6),
                    "end_s": round(_close_window(w["start_s"], w["end_s"], point, length)[1], 6),
                }
                for w in words
            ]
        out.append(moved)
    return out


def unripple(lanes: Lanes, point: float, length: float) -> Lanes:
    """``lanes`` with the scene at ``[point, point + length)`` taken out: what was on the scene
    goes with it, everything after moves back by ``length``. Parts a ripple split stay two parts
    that meet at ``point``."""
    sounds = []
    for s in lanes.sounds:
        at = float(s.get("at_s") or 0.0)
        mapped = _close_window(at, at, point, length)[0]
        sounds.append({**s, "at_s": round(mapped, 6)} if mapped != at else s)
    return Lanes(
        captions=_unripple_captions(lanes.captions, point, length),
        text=[
            moved
            for row in lanes.text
            for moved in ([row] if _whole_video(row) else _unripple_windows([row], point, length))
        ],
        cards=_unripple_windows(lanes.cards, point, length),
        sounds=sounds,
    )
