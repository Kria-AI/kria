"""What Instagram Reels and TikTok cover on a 9:16 video, in fractions of the frame.

The same numbers as the iPhone editor's guide (``NativePreviewDangerZones.swift``), measured from
real playback for KRI-1768 (``docs/reviews/kri-1768/safe-zone-measurements.md``). Until this
module the guide was only drawn while a text was dragged by hand: the chat and the automatic
layouts kept calling 12% down "the top", under the account name. ``test_platform_safe_area``
fails when the two files disagree.
"""

from __future__ import annotations

from typing import Literal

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
