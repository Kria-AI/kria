"""KRI-1848: the one order the editor chat counts clips in: the order the screen plays them.

A timeline's slot list keeps removed rows (tombstones). The chat used to number clips by list
index in the prompt (removed rows included) and by live list position in the reply, so "the
last clip" and "clip 6" could each mean a different clip. Both now read `canonical_clip_order`.

The play order is the live rows' list order: the iPhone draws `timeline_slots` in list order
(`NativeEditorDocument`), and every timeline op moves rows in the list. A row's
`output_start_s` can be stale (it is not laid out again until a save), so it never decides the
order; `clip_order_diverges` only reports when it disagrees, as evidence for the next incident.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def _start(row: Mapping[str, Any]) -> float | None:
    value = row.get("output_start_s")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def canonical_clip_order(rows: Sequence[Any]) -> list[int]:
    """Indices of the live rows (not removed) of ``rows``, in the order they play."""
    return [i for i, row in enumerate(rows) if isinstance(row, Mapping) and not row.get("removed")]


def clip_order_diverges(rows: Sequence[Any]) -> bool:
    """True when every live row carries an output start and sorting by it (ties in list order)
    gives another order than the list's."""
    live = canonical_clip_order(rows)
    starts = [_start(rows[i]) for i in live]
    if any(start is None for start in starts):
        return False
    return [i for _start_s, i in sorted(zip(starts, live, strict=True))] != live
