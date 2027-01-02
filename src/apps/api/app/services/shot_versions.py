"""A clip changed with AI and the picture that shows the change are one thing to the creator.

The change is stored as a full-screen picture over its clip (``visual-<ask>``), and her own footage
stays underneath. When an edit from chat moves, trims, cuts or removes the clip, the picture goes
with the seconds it was made from. ``NativeShotVersions.swift`` does the same for edits by hand, and
both number the pieces of a cut alike. Rows S1 to S4 of docs/pipelines/visual-asks.md.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from app.agents._schemas.visual_block import SHOT_VERSION_ROW

if TYPE_CHECKING:
    from app.services.scene_clips import Slot

_FRAME_S = 1 / 30
# A shorter picture is refused (MIN_MEDIA_DURATION_S).
_SHORTEST_S = 0.1


def ask_of(row_id: Any) -> str | None:
    """The ask a picture belongs to. The second piece of a cut is ``visual-<ask>~2``."""
    found = SHOT_VERSION_ROW.match(str(row_id))
    return found.group(1) if found else None


def _is_change(row: Any) -> bool:
    return (
        isinstance(row, dict)
        and row.get("kind") == "media"
        and row.get("display_mode") != "overlay"
        and ask_of(row.get("id")) is not None
    )


def _owner(row: dict[str, Any], segments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The clip it starts in and does not play past. Two clips share the seconds of a transition:
    the later one counts."""
    start, end = float(row["start_s"]), float(row["end_s"])
    for segment in reversed(segments):
        opens, closes = segment["output_start_s"], segment["output_end_s"]
        if opens - _FRAME_S <= start < closes - _FRAME_S and end <= closes + _FRAME_S:
            return segment
    return None


def of_another(row: dict[str, Any], clips: list[Slot], slot_id: str) -> bool:
    """Is it the change of another clip than ``slot_id``? Two clips of a transition share its
    seconds, so the change of one also lies over the other (row S8)."""
    segments = [
        {"id": clip.slot_id, "output_start_s": clip.start_s, "output_end_s": clip.end_s}
        for clip in clips
    ]
    clip = _owner(row, segments) if _is_change(row) else None
    return clip is not None and clip["id"] != slot_id


def _belongs(segment: dict[str, Any], old: dict[str, Any], known: set[str]) -> bool:
    if segment["media_id"] != old["media_id"]:
        return False
    if segment["segment_id"] == old["segment_id"]:
        return True
    return (
        segment["segment_id"] not in known and segment.get("parent_segment_id") == old["segment_id"]
    )


def _rate(segment: dict[str, Any]) -> float:
    played = segment["duration_s"] - float(segment.get("freeze_hold_s") or 0)
    used = segment["source_end_s"] - segment["source_start_s"]
    return used / played if played > 1e-6 and used > 1e-6 else 1.0


def _piece(row: dict[str, Any], old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any] | None:
    same = ("source_start_s", "source_end_s", "duration_s")
    if all(abs(old[key] - new[key]) < 1e-6 for key in same):
        moved = new["output_start_s"] - old["output_start_s"]
        if abs(moved) < 1e-6:
            return copy.deepcopy(row)
        return {
            **copy.deepcopy(row),
            "start_s": float(row["start_s"]) + moved,
            "end_s": float(row["end_s"]) + moved,
        }
    start, end = float(row["start_s"]), float(row["end_s"])
    trim = float(row.get("trim_start_s") or 0)
    made = float(row.get("source_duration_s") or trim + end - start)
    last = min(made, float(row.get("trim_end_s") or made))
    # The second of her footage at which the AI clip starts.
    origin = old["source_start_s"] + (start - old["output_start_s"] - trim) * _rate(old)
    begins = (origin - new["source_start_s"]) / _rate(new)
    opens, closes = max(0.0, begins), min(new["duration_s"], begins + last)
    if closes - opens < _SHORTEST_S:
        return None
    return {
        **copy.deepcopy(row),
        "start_s": new["output_start_s"] + opens,
        "end_s": new["output_start_s"] + closes,
        "trim_start_s": max(0.0, opens - begins),
    }


def follow(
    rows: list[dict[str, Any]],
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    *,
    current: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]] | None:
    """The pictures once the clips went from ``before`` to ``after`` (output segments), or None when
    no change with AI moves. ``current``: the pictures as the same request already left them; one it
    took out stays out."""
    known = {segment["segment_id"] for segment in before}
    now = copy.deepcopy(rows if current is None else current)
    used = {str(row.get("id")) for row in [*rows, *now]}
    changed = False
    for row in rows:
        at = next((i for i, other in enumerate(now) if other.get("id") == row.get("id")), None)
        if not _is_change(row) or at is None or (old := _owner(row, before)) is None:
            continue
        places = [segment for segment in after if _belongs(segment, old, known)]
        # The clip itself first: it keeps the row the ask knows.
        places.sort(key=lambda segment: segment["segment_id"] != old["segment_id"])
        pieces = [piece for place in places if (piece := _piece(row, old, place)) is not None]
        for piece in pieces[1:]:
            number = 2
            while f"visual-{ask_of(row['id'])}~{number}" in used:
                number += 1
            piece["id"] = f"visual-{ask_of(row['id'])}~{number}"
            used.add(piece["id"])
        if pieces != [now[at]]:
            now[at : at + 1] = pieces
            changed = True
    return now if changed else None
