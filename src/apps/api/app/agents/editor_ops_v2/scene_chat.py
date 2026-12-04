"""Editor ops v2, scenes from chat (KRI-1730; the chat path of KRI-1713).

``request_scenes {request}`` asks Kria for scene ideas built on the creator's words ("add a scene
about the formation"). ``change_scene {card_id, kind, prompt?, words?}`` makes a made scene again
(``again``), for a new idea (``prompt``) or with new words (``words``, no model).

Neither is a draft edit: the parser keeps them out of ``ops`` (``SERVER_ACTIONS``) and the turn
starts them through ``app.kria.scene_chat``. Offered only where ``scene_chat.view`` opened the
family ``scene`` and wrote ``snapshot["scenes"]``; without that section every op here is refused,
whatever families the snapshot claims.
"""

from __future__ import annotations

from typing import Any

from app.agents.editor_ops_v2 import OpSpec

FAMILY = "scene"
SERVER_ACTIONS = frozenset({"request_scenes", "change_scene"})
MAX_REQUEST_CHARS = 500
MAX_PROMPT_CHARS = 500
MAX_WORD_CHARS = 200
MAX_WORD_EDITS = 32
CHANGE_KINDS = ("prompt", "again", "words")


def made_scenes(snapshot: Any) -> dict[str, dict[str, Any]] | None:
    """The made scenes chat may change, by card id; None when the snapshot offers no scenes."""
    scenes = snapshot.get("scenes") if isinstance(snapshot, dict) else None
    if not isinstance(scenes, dict):
        return None
    return {
        row["card_id"]: row
        for row in scenes.get("made") or []
        if isinstance(row, dict) and isinstance(row.get("card_id"), str)
    }


def _clean(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned if cleaned and len(cleaned) <= limit else None


def _coerce_request_scenes(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    request = _clean(payload.get("request"), MAX_REQUEST_CHARS)
    if made_scenes(snapshot) is None or request is None:
        state.invalid_value()
        return None
    return {"request": request}


def _coerce_words(raw: object, row: dict[str, Any]) -> list[dict[str, str]] | None:
    keys = {w.get("key") for w in row.get("words") or [] if isinstance(w, dict)}
    if not isinstance(raw, list) or not raw or len(raw) > MAX_WORD_EDITS:
        return None
    words: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        key, text = item.get("key"), item.get("text")
        if key not in keys or not isinstance(text, str) or len(text) > MAX_WORD_CHARS:
            return None
        if any(w["key"] == key for w in words):
            return None
        words.append({"key": key, "text": text})
    return words


def _coerce_change_scene(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    row = (made_scenes(snapshot) or {}).get(payload.get("card_id"))
    kind = payload.get("kind")
    if row is None or kind not in CHANGE_KINDS:
        state.invalid_value()
        return None
    op: dict[str, Any] = {"card_id": row["card_id"], "kind": kind}
    if kind == "prompt":
        prompt = _clean(payload.get("prompt"), MAX_PROMPT_CHARS)
        if prompt is None:
            state.invalid_value()
            return None
        op["prompt"] = prompt
    if kind == "words":
        words = _coerce_words(payload.get("words"), row)
        if words is None:
            state.invalid_value()
            return None
        op["words"] = words
    return op


SPECS: list[OpSpec] = [
    OpSpec(
        name="request_scenes",
        required=frozenset({"request"}),
        fields=frozenset({"request"}),
        family=frozenset({FAMILY}),
        coerce=_coerce_request_scenes,
    ),
    OpSpec(
        name="change_scene",
        required=frozenset({"card_id", "kind"}),
        fields=frozenset({"card_id", "kind", "prompt", "words"}),
        family=frozenset({FAMILY}),
        coerce=_coerce_change_scene,
    ),
]


def register_handlers() -> None:
    """No compile handler: these never reach the draft compiler."""
