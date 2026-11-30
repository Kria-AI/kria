"""Scoped repair for photos that were incorrectly cut into a native montage."""

from __future__ import annotations

from typing import Any

from app.agents.editor_ops_v2 import OpSpec


def _coerce(_name: str, _payload: dict, snapshot: dict, state: Any) -> dict | None:
    offered = snapshot.get("timed_overlay_repair") if isinstance(snapshot, dict) else None
    if not isinstance(offered, dict) or offered.get("convertible_images", 0) < 1:
        state.reject(
            op="convert_sequential_photos_to_overlays",
            reason="capability_unavailable",
            detail="These photos cannot be safely moved onto this edit's video track.",
        )
        return None
    return {}


SPECS = [
    OpSpec(
        name="convert_sequential_photos_to_overlays",
        family=frozenset({"timed_overlay"}),
        coerce=_coerce,
    )
]


def _op_convert(state: Any, _op: dict) -> None:
    from app.services.kria_editor_ops import convert_sequential_photos_to_timed_cards

    state.slots, state.phone_timed_cards = convert_sequential_photos_to_timed_cards(
        state.job, state.variant, state.slots
    )
    state.changed.update({"timeline", "phone_timed_cards"})
    state.summary = "Put the sequential photos on top of the video"


def register_handlers() -> None:
    from app.services import kria_editor_ops

    kria_editor_ops.register_handler("convert_sequential_photos_to_overlays", _op_convert)
