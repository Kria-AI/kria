"""Chat selects sentence IDs. The server owns the original words and timestamps."""

from typing import Any

from app.agents.editor_ops_v2 import OpSpec
from app.kria.reply_language import say
from app.kria.spoken_text_ask import SPOKEN_TEXT_ELEMENT_PREFIX

FAMILY = "montage_captions"
OP = "caption_clips"


def _selected(ids: object, choices: dict) -> list[tuple[str, dict]]:
    if (
        not isinstance(ids, list)
        or not ids
        or not all(isinstance(k, str) and k in choices for k in ids)
    ):
        return []
    selected = sorted(
        ((k, choices[k]) for k in dict.fromkeys(ids)), key=lambda pair: pair[1]["start_s"]
    )
    if any(a["end_s"] > b["start_s"] for (_, a), (_, b) in zip(selected, selected[1:])):
        return []
    return selected


def _coerce(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    picks = _selected(payload.get("target_ids"), snapshot.get(FAMILY) or {})
    named = snapshot.get("requested_caption_sources")
    if not picks or (named and {line["media_id"] for _, line in picks} != set(named)):
        state.reject(
            op=name,
            reason="stale_target",
            detail="Choose complete non-overlapping sentence IDs from the requested cuts only.",
        )
        return None
    return {"target_ids": [key for key, _ in picks]}


def _apply(state: Any, op: dict) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError
    from app.services.montage_captions import caption_element

    picks = _selected(op.get("target_ids"), state.montage_captions)
    if not picks:
        raise KriaEditorOpError("Those sentences no longer fit the selected clips.")
    for key, line in picks:
        row_id = f"{SPOKEN_TEXT_ELEMENT_PREFIX}{key}"
        if any(
            row.get("id") == row_id
            or (
                row.get("text") == line["text"]
                and abs(float(row.get("start_s") or 0) - line["start_s"]) < 0.001
                and abs(float(row.get("end_s") or 0) - line["end_s"]) < 0.001
            )
            for row in state.text
        ):
            continue
        state.text.append(caption_element(key, line["text"], line["start_s"], line["end_s"]))
        state.changed.add("text")
    if "text" not in state.changed:
        raise KriaEditorOpError("Those sentences already have captions.")
    state.summary = say(
        en="Added captions to selected clips", tr="Seçilen kliplere altyazı eklendi"
    )


SPECS = [
    OpSpec(
        name=OP,
        required=frozenset({"target_ids"}),
        family=frozenset({FAMILY}),
        coerce=_coerce,
        closed_note=(
            "This cut has no complete transcribed lines.",
            "Bu kesitte tam bir cümle yok.",
        ),
    )
]


def register_handlers() -> None:
    from app.services.kria_editor_ops import register_handler

    register_handler(OP, _apply)
