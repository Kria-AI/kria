"""Editor ops v2, generated clips from chat (KRI-1822).

``request_cutaway {quote, said_at_s?, idea?}`` asks Kria to offer a silent clip over words the
creator says. It is no draft edit: the parser keeps it out of ``ops`` (``SERVER_ACTIONS``) and
the turn starts it through ``app.kria.cutaway_chat``. Offered only where ``cutaway_chat.view``
opened the family ``cutaway`` and wrote ``snapshot["cutaways"]``.

``request_joke`` (KRI-1826) takes the same fields and asks for a joke idea: a picture that plays
over a figurative phrase and ends as she reacts. Offered only where the section also lists
``jokes``, which opens the family ``cutaway_joke``, so every other prompt stays as it was.

``request_visual {kind, slot_index, request, prompt, from_s?, to_s?}`` asks for any picture change
over one clip. In a Talking or Voiceover edit only ``change_clip``, for a part of the clip if the
two seconds of the video are given. Offered only where ``visual_chat.view`` wrote
``snapshot["visual_asks"]``, which opens the family ``visual_ask``. Where that section says
``graphics`` (a Montage), which opens the family ``visual_graphic``, it takes one more kind:
``add_graphic``, with ``at_s`` and ``length_s``.

``request_look {title, request, prompt, photo_id?}`` asks for one look over the whole video. Offered
only where that section also lists ``looks``, which opens the family ``visual_look``.
"""

from __future__ import annotations

import math
from typing import Any

from app.agents.editor_ops_v2 import OpSpec

FAMILY = "cutaway"
JOKE_FAMILY = "cutaway_joke"
VISUAL_FAMILY = "visual_ask"
LOOK_FAMILY = "visual_look"
SERVER_ACTIONS = frozenset({"request_cutaway", "request_joke", "request_visual", "request_look"})
MAX_QUOTE_CHARS = 300
MAX_IDEA_CHARS = 300
MAX_REQUEST_CHARS = 400
MAX_PROMPT_CHARS = 1200
MAX_TITLE_CHARS = 40
VISUAL_KINDS = ("change_clip", "new_clip")
GRAPHIC_KIND = "add_graphic"
MAX_GRAPHIC_PROMPT_CHARS = MAX_PROMPT_CHARS  # what the scene designer takes


def offered(snapshot: Any) -> dict[str, Any] | None:
    """The cutaway section chat may use; None when the snapshot offers no clips."""
    section = snapshot.get("cutaways") if isinstance(snapshot, dict) else None
    return section if isinstance(section, dict) else None


def jokes_offered(snapshot: Any) -> list[Any] | None:
    """The project's joke ideas; None when the snapshot offers no jokes."""
    ideas = (offered(snapshot) or {}).get("jokes")
    return ideas if isinstance(ideas, list) else None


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
    if offered(snapshot) is None or parsed is None or said is False:
        state.invalid_value()
        return None
    quote, too_long = parsed
    op: dict[str, Any] = {"quote": quote[:MAX_QUOTE_CHARS] if too_long else quote}
    if too_long:
        op["too_long"] = True
        op["quote"] = quote[:MAX_QUOTE_CHARS]
    if said is not None:
        op["said_at_s"] = said
    if idea is not None:
        cleaned = _clean(idea, MAX_IDEA_CHARS)
        if cleaned is None:
            state.invalid_value()
            return None
        op["idea"] = cleaned
    return op


def _coerce_request_joke(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    if jokes_offered(snapshot) is None:
        state.invalid_value()
        return None
    return _coerce_request_cutaway(name, payload, snapshot, state)


def _seconds(value: object) -> float | None:
    """A number of seconds, 0 when left out, None when it is none."""
    return 0.0 if value is None else (None if (said := _said_at(value)) is False else said)


def _coerce_graphic(payload: dict, op: dict[str, Any], state: Any) -> dict | None:
    at_s, length_s = _seconds(payload.get("at_s")), _seconds(payload.get("length_s"))
    if at_s is None or length_s is None or len(op["prompt"]) > MAX_GRAPHIC_PROMPT_CHARS:
        state.invalid_value()
        return None
    return {**op, "at_s": at_s, "length_s": length_s}


def _coerce_request_visual(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    slots = snapshot.get("slots") if isinstance(snapshot, dict) else None
    index = payload.get("slot_index")
    kind = payload.get("kind")
    request = _clean(payload.get("request"), MAX_REQUEST_CHARS)
    prompt = _clean(payload.get("prompt"), MAX_PROMPT_CHARS)
    if (
        not isinstance(snapshot.get("visual_asks"), dict)
        or type(index) is not int
        or not isinstance(slots, list)
        or not 0 <= index < len(slots)
        or slots[index].get("removed")
        or not (
            kind in (snapshot["visual_asks"].get("kinds") or VISUAL_KINDS)
            or (kind == GRAPHIC_KIND and snapshot["visual_asks"].get("graphics") is True)
        )
        or request is None
        or prompt is None
    ):
        state.invalid_value()
        return None
    op = {"kind": kind, "slot_index": index, "request": request, "prompt": prompt}
    if kind == GRAPHIC_KIND:
        return _coerce_graphic(payload, op, state)
    from_s, to_s = _said_at(payload.get("from_s")), _said_at(payload.get("to_s"))
    if not snapshot["visual_asks"].get("parts") or (from_s is None and to_s is None):
        return op
    if any(at is None or at is False for at in (from_s, to_s)) or to_s <= from_s:
        state.invalid_value()
        return None
    return {**op, "from_s": from_s, "to_s": to_s}


def _coerce_request_look(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    section = snapshot.get("visual_asks") if isinstance(snapshot, dict) else None
    looks = section.get("looks") if isinstance(section, dict) else None
    title = _clean(payload.get("title"), MAX_TITLE_CHARS)
    request = _clean(payload.get("request"), MAX_REQUEST_CHARS)
    prompt = _clean(payload.get("prompt"), MAX_PROMPT_CHARS)
    photo_id = payload.get("photo_id")
    known = [row["id"] for row in looks["photos"]] if isinstance(looks, dict) else []
    if (
        not isinstance(looks, dict)
        or None in (title, request, prompt)
        or (photo_id is not None and photo_id not in known)
    ):
        state.invalid_value()
        return None
    op = {"title": title, "request": request, "prompt": prompt}
    return {**op, "photo_id": photo_id} if photo_id else op


SPECS: list[OpSpec] = [
    OpSpec(
        name="request_cutaway",
        required=frozenset({"quote"}),
        fields=frozenset({"quote", "said_at_s", "idea"}),
        family=frozenset({FAMILY}),
        coerce=_coerce_request_cutaway,
    ),
    OpSpec(
        name="request_joke",
        required=frozenset({"quote"}),
        fields=frozenset({"quote", "said_at_s", "idea"}),
        family=frozenset({JOKE_FAMILY}),
        coerce=_coerce_request_joke,
    ),
    OpSpec(
        name="request_visual",
        required=frozenset({"kind", "slot_index", "request", "prompt"}),
        fields=frozenset(
            {"kind", "slot_index", "request", "prompt", "from_s", "to_s", "at_s", "length_s"}
        ),
        family=frozenset({VISUAL_FAMILY}),
        coerce=_coerce_request_visual,
    ),
    OpSpec(
        name="request_look",
        required=frozenset({"title", "request", "prompt"}),
        fields=frozenset({"title", "request", "prompt", "photo_id"}),
        family=frozenset({LOOK_FAMILY}),
        coerce=_coerce_request_look,
    ),
]


def register_handlers() -> None:
    """No compile handler: these never reach the draft compiler."""
