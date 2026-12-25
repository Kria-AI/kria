"""Editor ops v2, generated clips from chat (KRI-1822).

``request_cutaway {quote, said_at_s?, idea?, mode?}`` asks Kria to offer a silent clip over words
the creator says, or with ``mode: "punchline"`` a visual joke right after a setup phrase
(KRI-1826). It is no draft edit: the parser keeps it out of ``ops`` (``SERVER_ACTIONS``) and
the turn starts it through ``app.kria.cutaway_chat``. Offered only where ``cutaway_chat.view``
opened the family ``cutaway`` and wrote ``snapshot["cutaways"]``.
"""

from __future__ import annotations

import math
from typing import Any

from app.agents.editor_ops_v2 import OpSpec

FAMILY = "cutaway"
SERVER_ACTIONS = frozenset({"request_cutaway"})
MAX_QUOTE_CHARS = 300
MAX_IDEA_CHARS = 300
MODES = frozenset({"cover", "punchline"})


def offered(snapshot: Any) -> dict[str, Any] | None:
    """The cutaway section chat may use; None when the snapshot offers no clips."""
    section = snapshot.get("cutaways") if isinstance(snapshot, dict) else None
    return section if isinstance(section, dict) else None


def _clean(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned if cleaned and len(cleaned) <= limit else None


def _quote(value: object) -> tuple[str, bool] | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    if not cleaned:
        return None
    return cleaned, len(cleaned) > MAX_QUOTE_CHARS


def _said_at(value: object) -> float | None | bool:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return False
    return number


def _coerce_request_cutaway(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    parsed = _quote(payload.get("quote"))
    idea = payload.get("idea")
    said = _said_at(payload.get("said_at_s"))
    mode = payload.get("mode", "cover")
    if offered(snapshot) is None or parsed is None or said is False or mode not in MODES:
        state.invalid_value()
        return None
    quote, too_long = parsed
    op: dict[str, Any] = {"quote": quote[:MAX_QUOTE_CHARS] if too_long else quote}
    if too_long:
        op["too_long"] = True
        op["quote"] = quote[:MAX_QUOTE_CHARS]
    if said is not None:
        op["said_at_s"] = said
    if mode != "cover":
        op["mode"] = mode
    if idea is not None:
        cleaned = _clean(idea, MAX_IDEA_CHARS)
        if cleaned is None:
            state.invalid_value()
            return None
        op["idea"] = cleaned
    return op


SPECS: list[OpSpec] = [
    OpSpec(
        name="request_cutaway",
        required=frozenset({"quote"}),
        fields=frozenset({"quote", "said_at_s", "idea", "mode"}),
        family=frozenset({FAMILY}),
        coerce=_coerce_request_cutaway,
    ),
]


def register_handlers() -> None:
    """No compile handler: these never reach the draft compiler."""
