"""Place and size the creator's uploaded pictures from chat (KRI-1784).

``set_visual_media_layout {target_ids | all, copy_from | x_frac, y_frac, scale}`` is one bulk op
over the ``visual_media`` rows of the snapshot (creator-uploaded ``visual_blocks``). Only a
picture on top of the video has a place; a full-screen one is skipped by ``all`` and refused when
named.

``layout_edited`` means "the creator dragged this one by hand". Chat never sets it. A typed spot
clears it on every target, and a copy clears it on each target it actually moves.
"""

from __future__ import annotations

import copy
import math
from typing import Any

from app.agents._schemas.visual_block import MediaBlock
from app.agents.editor_ops_v2 import OpSpec
from app.kria.reply_language import say

OP = "set_visual_media_layout"
GEOMETRY = ("x_frac", "y_frac", "scale")
# A still's pixel size is not stored, so its drawn height is assumed to be at most that of a 9:16
# picture. A wider picture ends up a little further from the top or bottom edge than it needs.
TALLEST_PICTURE = 16 / 9


def _fullscreen_note() -> str:
    return say(
        en="A full-screen picture covers the video, so it has no position or size to change.",
        tr="Tam ekran görsel videonun tamamını kaplar; değiştirilecek bir konumu ya da boyutu yok.",
    )


def _default(field: str) -> Any:
    return MediaBlock.model_fields[field].default


def on_top(row: dict[str, Any]) -> bool:
    return (row.get("display_mode") or _default("display_mode")) == "overlay"


def _placement(row: dict[str, Any]) -> dict[str, float]:
    return {key: row[key] if row.get(key) is not None else _default(key) for key in GEOMETRY}


def placement_fields(row: dict[str, Any]) -> dict[str, Any]:
    """What the snapshot shows about where one picture sits."""
    fields: dict[str, Any] = {"display_mode": "overlay" if on_top(row) else "fullscreen"}
    if on_top(row):
        fields |= _placement(row)
    if row.get("layout_edited") is True:
        fields["layout_edited"] = True
    return fields


def _clamp(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def _geometry(raw: dict[str, Any]) -> dict[str, float] | None:
    """The typed geometry inside the block schema's bounds, or None when one is not a number."""
    out: dict[str, float] = {}
    for key in GEOMETRY:
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(value):
            return None
        low = 0.05 if key == "scale" else 0.0
        out[key] = _clamp(float(value), low, 1.0)
    return out


def _inside_frame(
    place: dict[str, float], row: dict[str, Any], variant: dict[str, Any]
) -> dict[str, float]:
    """Pull the centre in until the picture is within the frame."""
    zoom = (row.get("editor_style") or {}).get("zoom") or 1.0
    width = min(1.0, place["scale"] * zoom)
    canvas = 16 / 9 if variant.get("orientation") == "landscape" else 9 / 16
    height = min(1.0, width * canvas * TALLEST_PICTURE)
    return {
        "x_frac": _clamp(place["x_frac"], width / 2, 1 - width / 2),
        "y_frac": _clamp(place["y_frac"], height / 2, 1 - height / 2),
        "scale": place["scale"],
    }


def _coerce(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    rows = {
        row["id"]: row
        for row in snapshot.get("visual_media") or []
        if isinstance(row, dict) and row.get("id")
    }

    def full_screen() -> None:
        detail = _fullscreen_note()
        state.reject(op=name, reason="capability_unavailable", detail=detail)
        if detail not in state.reply_notes:
            state.reply_notes.append(detail)

    def stale() -> None:
        state.reject(
            op=name,
            reason="stale_target",
            detail="target_ids and copy_from must be ids listed in UPLOADED VISUAL MEDIA",
        )

    every, targets = payload.get("all"), payload.get("target_ids")
    if (every not in (None, False)) == (targets is not None):
        state.invalid_value('Give either "all": true or target_ids.')
        return None
    if targets is None:
        if every is not True:
            state.invalid_value('Give either "all": true or target_ids.')
            return None
        if not any(on_top(row) for row in rows.values()):
            full_screen()
            return None
        selector: dict[str, Any] = {"all": True}
    else:
        if (
            not isinstance(targets, list)
            or not targets
            or any(not isinstance(value, str) for value in targets)
            or len(set(targets)) != len(targets)
        ):
            state.invalid_value("target_ids is a list of different picture ids.")
            return None
        if any(value not in rows for value in targets):
            stale()
            return None
        if any(not on_top(rows[value]) for value in targets):
            full_screen()
            return None
        selector = {"target_ids": targets}

    source = payload.get("copy_from")
    typed = any(payload.get(key) is not None for key in GEOMETRY)
    if (source is not None) == typed:
        state.invalid_value("Give either copy_from or x_frac / y_frac / scale.")
        return None
    if source is not None:
        if not isinstance(source, str) or source not in rows:
            stale()
            return None
        if not on_top(rows[source]):
            full_screen()
            return None
        return {**selector, "copy_from": source}
    geometry = _geometry(payload)
    if geometry is None:
        state.invalid_value("x_frac, y_frac and scale are numbers from 0 to 1.")
        return None
    return {**selector, **geometry}


def _op_set_visual_media_layout(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        _removable_visual_media,
        _visual_media_rows,
    )

    rows = copy.deepcopy(
        state.visual_blocks
        if state.visual_blocks is not None
        else _visual_media_rows(state.job, state.variant)
    )
    movable_ids = {row["id"] for row in _removable_visual_media(state.job, state.variant)}
    movable = {row["id"]: row for row in rows if row.get("id") in movable_ids}

    every, targets = op.get("all"), op.get("target_ids")
    if (every is True) == (targets is not None):
        raise KriaEditorOpError("Choose all pictures or name the ones to place")
    if targets is None:
        chosen = [row for row in movable.values() if on_top(row)]
    else:
        if (
            not isinstance(targets, list)
            or any(not isinstance(value, str) or value not in movable for value in targets)
            or len(set(targets)) != len(targets)
        ):
            raise KriaEditorOpError("A selected picture changed before the edit")
        chosen = [movable[value] for value in targets]
        if not all(on_top(row) for row in chosen):
            raise KriaEditorOpError(_fullscreen_note())
    if not chosen:
        raise KriaEditorOpError("There is no picture on top of the video to place")

    geometry = _geometry(op)
    if geometry is None:
        raise KriaEditorOpError("A picture's position and size must be numbers")
    source_id = op.get("copy_from")
    if (source_id is not None) == bool(geometry):
        raise KriaEditorOpError("Copy another picture's layout or give a position and size")
    source = None
    if source_id is not None:
        source = movable.get(source_id) if isinstance(source_id, str) else None
        if source is None or not on_top(source):
            raise KriaEditorOpError("The picture to copy from has no position on this edit")

    moved = 0
    for row in chosen:
        before = _placement(row)
        after = (
            _placement(source)
            if source is not None
            else _inside_frame({**before, **geometry}, row, state.variant)
        )
        if after != before:
            row.update(after)
            moved += 1
        if source is None or after != before:
            row.pop("layout_edited", None)
    if not moved:
        raise KriaEditorOpError("Those pictures are already there")
    state.visual_blocks = rows
    state.changed.add("visual_media")
    state.summary = f"Placed {moved} picture{'s' if moved != 1 else ''}"


SPECS = [
    OpSpec(
        name=OP,
        fields=frozenset({"target_ids", "all", "copy_from", *GEOMETRY}),
        family=frozenset({"visual_media"}),
        coerce=_coerce,
    )
]


def register_handlers() -> None:
    from app.services import kria_editor_ops  # noqa: PLC0415

    kria_editor_ops.register_handler(OP, _op_set_visual_media_layout)
