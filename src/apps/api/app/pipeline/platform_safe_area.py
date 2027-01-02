"""What Instagram Reels and TikTok cover on a 9:16 video, in fractions of the frame.

The same numbers as the iPhone editor's guide (``NativePreviewDangerZones.swift``), measured from
real playback for KRI-1768 (``docs/reviews/kri-1768/safe-zone-measurements.md``). Until this
module the guide was only drawn while a text was dragged by hand: the chat and the automatic
layouts kept calling 12% down "the top", under the account name. ``test_platform_safe_area``
fails when the two files disagree.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from app.pipeline.canvas import Canvas

SAFE_TOP = 0.15
SAFE_BOTTOM = 1.0 - 0.12
# From this height down, the like/comment/share buttons cover everything right of the edge.
BUTTON_COLUMN_TOP = 0.48
BUTTON_COLUMN_LEFT = 1.0 - 0.20

CoveredEdge = Literal["top", "bottom", "buttons"]
_EPSILON = 0.002  # about 4 px of 1920: a block resting on a line is clear


def covered_edge(box: tuple[float, float, float, float]) -> CoveredEdge | None:
    """The app controls ``box`` (left, top, right, bottom) reaches under, or None when clear."""
    _left, top, right, bottom = box
    if top < SAFE_TOP - _EPSILON:
        return "top"
    if bottom > SAFE_BOTTOM + _EPSILON:
        return "bottom"
    if bottom > BUTTON_COLUMN_TOP + _EPSILON and right > BUTTON_COLUMN_LEFT + _EPSILON:
        return "buttons"
    return None


def turned_box(
    row: Mapping[str, Any], box: tuple[float, float, float, float], canvas: Canvas
) -> tuple[float, float, float, float]:
    """``box`` as drawn when ``row`` is tilted (``rotation_deg``, around its own anchor)."""
    angle = math.radians(float(row.get("rotation_deg") or 0))
    if not angle:
        return box
    cx = float(row.get("x_frac") if row.get("x_frac") is not None else 0.5) * canvas.width
    cy = float(row.get("y_frac") if row.get("y_frac") is not None else 0.5) * canvas.height
    corners = [
        (x * canvas.width - cx, y * canvas.height - cy)
        for x in (box[0], box[2])
        for y in (box[1], box[3])
    ]
    xs = [(cx + x * math.cos(angle) - y * math.sin(angle)) / canvas.width for x, y in corners]
    ys = [(cy + x * math.sin(angle) + y * math.cos(angle)) / canvas.height for x, y in corners]
    return min(xs), min(ys), max(xs), max(ys)
