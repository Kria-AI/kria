"""Read timing from a creator's scene prompt before reserving space or paying for a design."""

from __future__ import annotations

import math
import re

from app.pipeline.scene_doc import MAX_SCENE_S, SCENE_FPS

_MINUTES = re.compile(
    r"(?<![\w.:])(\d+(?:[.,]\d+)?)\s*-?\s*(?:minutes?|mins?|minuten?|dakika\w*|dk)\b"
)
_CUE = re.compile(
    r"\b(?:at|after|before|from|until|every|over|within|by|not|nicht|nach|bei|ab|bis|sonra|önce)\s*$"
)
_TEENS = "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_NUMBERS = {word: str(i) for i, word in enumerate(_TEENS, 11)}
_NUMBERS.update(
    {
        "twenty": "20",
        "thirty": "30",
        "forty": "40",
        "fifty": "50",
        "sixty": "60",
        "one": "1",
        "bir": "1",
        "eine": "1",
    }
)
_SPELLED = re.compile(
    r"\b(" + "|".join(_NUMBERS) + r")(?=[ -]+(?:seconds?|minutes?|dakika|minute)\b)"
)


def requested_seconds(prompt: str) -> float | None:
    """An explicit length in whole video frames. No single length means use normal pacing.

    Preserve impossible values for the caller to refuse before charging. Never clamp a
    creator's request down to the available slot.
    """
    from app.kria.asset_holds import _quoted_spans  # noqa: PLC0415
    from app.kria.planner import _hold_key, _stated_holds  # noqa: PLC0415
    from app.schemas.edit_proposal import seconds_negated  # noqa: PLC0415

    text = _hold_key(prompt)
    for start, end in reversed(_quoted_spans(text)):
        text = text[:start] + " " + text[end:]
    text = re.sub(r"\ba minute\b", "1 minute", text)
    text = _SPELLED.sub(lambda m: _NUMBERS[m[1]], text)
    seconds = sorted(_stated_holds(text))
    lengths = []
    for minute in _MINUTES.finditer(text):
        start, end = minute.span()
        duration = float(minute[1].replace(",", ".")) * 60
        for part in seconds.copy():
            if part[0] >= end and text[end : part[0]].strip() in ("", "and", "und", "ve"):
                duration += part[2]
                end = part[1]
                seconds.remove(part)
                break
        lengths.append((start, end, duration))
    values = {
        value
        for start, end, value in lengths + seconds
        if not _CUE.search(text[:start])
        and not re.match(r"\s+(?:sonra|önce|değil|later|ago)\b", text[end:])
        and not seconds_negated(text, start, end)
    }
    if len(values) != 1:
        return None
    value = values.pop()
    if not math.isfinite(value) or value > MAX_SCENE_S:
        return value
    return round(value * SCENE_FPS) / SCENE_FPS
