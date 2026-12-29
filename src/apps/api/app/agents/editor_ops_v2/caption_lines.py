"""One caption line's size and place from chat (KRI-1394): the editor's caption style scope.

``patch_caption_line {cue_id | all, size_px?, position_x_frac?, position_y_frac?}`` writes what
the phone's ``NativeEditorSession.writeCaptionStyle`` writes on a Save (``setCaptionGestureSize``
/ ``setCaptionGesturePosition`` / ``setCaptionStyleSize`` / ``placeCaptions`` and the "apply to
all" of ``finishCaptionGesture``):

* one line: ``caption_meta.appearance.line_overrides[<cue id>]`` gains the values;
* every line: ``size_px`` goes to ``caption_meta.size_px`` (and leaves each cue's own size), a
  position to ``caption_meta.appearance``; the same key leaves every line's override.

The phone's clamps apply (size ``CAPTION_SIZE_MIN_PX`` up to what the sending build's editor
shows, ``chat_caption_size_max_px`` (KRI-1779); x 0.05-0.95, y 0.10-0.90; the Save's
``EditorCaptionLinePlacement`` bounds). The device render reads ``line_overrides`` by cue id
(``NativeEditorRenderCompiler``), so a line is addressed by a cue id the snapshot lists;
captions kept as text rows (no cue list) are not offered.

KRI-1844: ``position_y_delta`` is a step up (negative) or down from where the line sits now, for
"a little up" asks; the server adds it, so the model never guesses an absolute height. A move
that goes away from the caption spot this turn's brief typed is refused before anything is
written (`guard_caption_direction`).

Offered only while the snapshot carries the ``caption_lines`` family (a phone edit whose editor
offers ``caption_style_scope``), so every other snapshot and prompt is byte-identical.

KRI-1844 face guard: a move whose block would overlap a face the video was made with
(``caption_face_boxes``, kept by `phone_text_styling.generation_style_fields`) stops at the last
clear spot on the way from where the captions are, and the reply says so. A spot the creator
named this turn wins (KRI-1177). A video made before faces were kept moves as asked.
"""

from __future__ import annotations

import copy
import math
from typing import Any

from app.agents.editor_ops_v2 import OpSpec
from app.kria.reply_language import say
from app.services.client_protocol import chat_caption_size_max_px
from app.services.editor_limits import CAPTION_SIZE_MIN_PX

FAMILY = "caption_lines"
CLOSED_NOTE = (
    "One caption line can't be sized or moved on its own from chat on this edit.",
    "Bu düzenlemede tek bir altyazı satırını sohbetten ayrı boyutlandıramıyorum ya da "
    "taşıyamıyorum.",
)
# Field -> (low, high), the phone's clamps (`setCaptionGestureSize` / `setCaptionGesturePosition`).
# A size's top is read per message (`_bounds`): it is the sending build's (KRI-1779).
BOUNDS: dict[str, tuple[float, float] | None] = {
    "size_px": None,
    "position_x_frac": (0.05, 0.95),
    "position_y_frac": (0.10, 0.90),
}


# KRI-1844: a step in frame heights, never both with an absolute height (U1: "a little" = 0.05).
STEP_KEY = "position_y_delta"
STEP_CAP = 0.30


def _bounds(key: str) -> tuple[float, float]:
    fixed = BOUNDS[key]
    if fixed is not None:
        return fixed
    return float(CAPTION_SIZE_MIN_PX), float(chat_caption_size_max_px())


def _clamp(key: str, value: object) -> float | int | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    low, high = _bounds(key)
    clamped = min(max(number, low), high)
    return int(round(clamped)) if key == "size_px" else round(clamped, 4)


# KRI-1844: the guard walks from the current spot toward the asked one in this step.
_FACE_GUARD_STEP = 0.005
# A caption block's half height: two lines at the line spacing the layout uses (1.15), so a cue
# that wraps stays off the face too, plus the air the generation keeps above a chin.
_CAPTION_LINES = 2
_LINE_SPACING = 1.15
_FACE_AIR = 0.01
_CANVAS_H = 1920.0
STOPPED_UNDER_FACE = (
    "I stopped the captions just under your face so they don't cover it.",
    "Altyazıları yüzünü kapatmasın diye yüzünün hemen altında durdurdum.",
)
STOPPED_ABOVE_FACE = (
    "I stopped the captions just above your face so they don't cover it.",
    "Altyazıları yüzünü kapatmasın diye yüzünün hemen üstünde durdurdum.",
)
# Read after "I can't do that on this edit: " and before "Nothing was changed." (KRI-219).
NO_ROOM_PAST_FACE = (
    "The captions would cover your face if they moved that way",
    "Altyazılar o yöne giderse yüzünü kapatır",
)


def _kept_faces(variant: dict[str, Any]) -> list[tuple[float, float, float, float]]:
    from app.services.phone_text_styling import CAPTION_FACE_BOXES_FIELD  # noqa: PLC0415

    kept = variant.get(CAPTION_FACE_BOXES_FIELD)
    boxes = kept.get("boxes") if isinstance(kept, dict) and kept.get("version") == 1 else None
    faces = []
    for box in boxes or []:
        try:
            left, top, right, bottom = (float(value) for value in box)
        except (TypeError, ValueError):
            continue
        if right > left and bottom > top:
            faces.append((left, top, right, bottom))
    return faces


def _guard_face(
    state: Any, *, current: float, asked: float, x: float, size_px: float, stepped: bool = False
) -> float:
    """``asked``, or the last spot on the way from ``current`` whose block clears every kept
    face (KRI-1844). Adds the reply line when it stops; raises when there is no room at all.
    A spot the brief named wins (KRI-1177), but a step (``position_y_delta``) names no spot."""
    from app.pipeline.phone_captions import caption_look_from_variant  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    faces = _kept_faces(state.variant)
    named = state.caption_spot_named and not stepped
    if not faces or named or math.isclose(current, asked):
        return asked
    look = caption_look_from_variant(state.variant)
    width = look.max_width_frac or 0.68
    left = {"left": x, "right": x - width}.get(look.text_anchor, x - width / 2)
    half = _CAPTION_LINES * size_px * _LINE_SPACING / _CANVAS_H / 2 + _FACE_AIR

    def on_face(y: float) -> bool:
        return any(
            face[0] < left + width and face[2] > left and face[1] < y + half and face[3] > y - half
            for face in faces
        )

    if not on_face(asked):
        return asked
    if on_face(current):
        return asked  # already on a face: the guard has no clear spot to hold (see FM4)
    direction = 1 if asked > current else -1
    steps = int(abs(asked - current) / _FACE_GUARD_STEP)
    held = current
    for index in range(1, steps + 1):
        candidate = round(current + direction * index * _FACE_GUARD_STEP, 4)
        if on_face(candidate):
            break
        held = candidate
    if math.isclose(held, current):
        raise KriaEditorOpError(say(en=NO_ROOM_PAST_FACE[0], tr=NO_ROOM_PAST_FACE[1]))
    words = STOPPED_UNDER_FACE if direction < 0 else STOPPED_ABOVE_FACE
    state.notices.append(say(en=words[0], tr=words[1]))
    return held


def guard_caption_move(state: Any, *, asked: float) -> float:
    """`guard_caption_direction`, then `_guard_face`, for a move of every caption's height
    (`set_caption_meta.y_frac`), from the spot the captions are drawn at now."""
    from app.pipeline.phone_captions import caption_look_from_variant  # noqa: PLC0415

    look = caption_look_from_variant(state.variant)
    working = state.caption_patch.get("appearance")
    effective = {
        **current_appearance(state.variant),
        **(working if isinstance(working, dict) else {}),
    }
    current = _first_number(
        # This message's own look height is never older than its lane-wide one (KRI-1942).
        working.get("position_y_frac") if isinstance(working, dict) else None,
        state.caption_patch.get("y_frac"),
        effective.get("position_y_frac"),
        look.position_y_frac,
    )
    guard_caption_direction(state, current, asked)
    return _guard_face(
        state,
        current=current,
        asked=asked,
        x=_first_number(effective.get("position_x_frac"), look.position_x_frac),
        size_px=_first_number(state.caption_patch.get("size_px"), look.text_size_px),
    )


def _first_number(*values: object) -> float:
    """The first value that is a number: a stored key with no value (None) falls through to
    the next, ending at the look's own value."""
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    raise ValueError("no caption number to read")


def _step(value: object) -> float | None:
    """The asked step, capped at STEP_CAP either way; None when it is not a number."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(min(max(number, -STEP_CAP), STEP_CAP), 4)


def drawn_caption_y(variant: dict[str, Any]) -> float:
    """The shared height every caption line is drawn at now (the block centre, KRI-1844)."""
    from app.pipeline.phone_captions import caption_look_from_variant  # noqa: PLC0415

    stored = current_appearance(variant).get("position_y_frac")
    if isinstance(stored, (int, float)) and not isinstance(stored, bool):
        return float(stored)
    return float(caption_look_from_variant(variant).position_y_frac)


def guard_caption_direction(state: Any, before: float, after: float) -> None:
    """KRI-1844 (D4): refuse a caption move away from the spot this turn's brief typed.

    The way asked comes from the typed ``caption_position`` only (KRI-667): a spot above the
    captions asks for up, one below for down, and captions already in the spot ask for neither.
    """
    from app.kria.caption_look_ask import caption_spot_direction  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    asked = caption_spot_direction(getattr(state, "caption_spot", None), before)
    if asked == 0 or (after - before) * asked >= 0:
        return
    if asked < 0:
        raise KriaEditorOpError(
            say(
                en="that would move the captions lower, and you asked for them higher",
                tr="bu altyazıları aşağı taşırdı, sen yukarı istedin",
            )
        )
    raise KriaEditorOpError(
        say(
            en="that would move the captions higher, and you asked for them lower",
            tr="bu altyazıları yukarı taşırdı, sen aşağı istedin",
        )
    )


def addressable_cue_ids(variant: dict[str, Any]) -> list[str]:
    return [
        row["id"]
        for row in variant.get("caption_cues") or []
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
    ]


def current_appearance(variant: dict[str, Any]) -> dict[str, Any]:
    stored = variant.get("caption_editor_style")
    return copy.deepcopy(stored) if isinstance(stored, dict) else {}


def placement_snapshot(variant: dict[str, Any]) -> dict[str, Any]:
    """Where every caption line sits now and the lines that sit on their own.

    The shared values are what the phone draws (`caption_look_from_variant`, a 78 px default),
    so "bigger" starts from the size on screen, never from a blank.
    """
    from app.pipeline.phone_captions import caption_look_from_variant  # noqa: PLC0415

    appearance = current_appearance(variant)
    look = caption_look_from_variant(variant)
    ids = set(addressable_cue_ids(variant))
    own = {
        cue_id: {key: value for key, value in values.items() if key in BOUNDS}
        for cue_id, values in (appearance.get("line_overrides") or {}).items()
        if cue_id in ids and isinstance(values, dict)
    }
    sizes = {
        row["id"]: row["size_px"]
        for row in variant.get("caption_cues") or []
        if isinstance(row, dict) and row.get("id") in ids and row.get("size_px") is not None
    }
    for cue_id, size in sizes.items():
        own.setdefault(cue_id, {}).setdefault("size_px", size)
    return {
        "size_px": look.text_size_px,
        "position_x_frac": appearance.get("position_x_frac", look.position_x_frac),
        "position_y_frac": appearance.get("position_y_frac", look.position_y_frac),
        "lines": {cue_id: values for cue_id, values in own.items() if values},
    }


def _coerce(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    captions = snapshot.get("captions") if isinstance(snapshot, dict) else None
    placement = captions.get("line_placement") if isinstance(captions, dict) else None
    if not isinstance(placement, dict) or FAMILY not in (snapshot.get("allowed_op_families") or []):
        detail = say(en=CLOSED_NOTE[0], tr=CLOSED_NOTE[1])
        state.reject(op=name, reason="capability_unavailable", detail=detail)
        if detail not in state.reply_notes:
            state.reply_notes.append(detail)
        return None
    every = payload.get("all") is True
    cue_id = payload.get("cue_id")
    if every == (cue_id is not None):
        state.invalid_value("Name one line with cue_id, or set all: true for every line.")
        return None
    out: dict[str, Any] = {"all": True} if every else {}
    if not every:
        ids = {row.get("id") for row in captions.get("cues") or [] if isinstance(row, dict)}
        if not isinstance(cue_id, str) or cue_id not in ids:
            state.reject(
                op=name,
                reason="stale_target",
                detail="cue_id must be one of the CAPTIONS ids",
            )
            return None
        out["cue_id"] = cue_id
    for key in BOUNDS:
        if key in payload:
            value = _clamp(key, payload[key])
            if value is None:
                state.invalid_value(f"{key} must be a number.")
                return None
            out[key] = value
    if STEP_KEY in payload:
        step = _step(payload[STEP_KEY])
        if step is None or "position_y_frac" in payload:
            state.invalid_value("Send position_y_delta as a number, never with position_y_frac.")
            return None
        out[STEP_KEY] = step
    if not {*BOUNDS, STEP_KEY} & out.keys():
        state.invalid_value("Set size_px, position_x_frac, position_y_frac or position_y_delta.")
        return None
    return out


def _op_patch_caption_line(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        STAGED_CAPTION_LOOK_KEY,
        KriaEditorOpError,
    )

    values = {key: op[key] for key in BOUNDS if key in op}
    if STEP_KEY not in op and not values:
        raise KriaEditorOpError("Set a caption size or place")
    # The Save merges `appearance` key by key over the stored style, so only touched keys go:
    # this message's and the unsaved draft's, which this look replaces whole (KRI-1942).
    working = state.caption_patch.get("appearance") or state.variant.get(STAGED_CAPTION_LOOK_KEY)
    appearance = copy.deepcopy(working) if isinstance(working, dict) else {}
    effective = {**current_appearance(state.variant), **appearance}
    overrides = {
        cue_id: dict(own)
        for cue_id, own in (effective.get("line_overrides") or {}).items()
        if isinstance(own, dict)
    }
    own_y = overrides.get(str(op.get("cue_id")), {}).get("position_y_frac")
    shared_y = effective.get("position_y_frac")
    if not appearance.get("position_y_frac") and state.caption_patch.get("y_frac") is not None:
        # A lane-wide move earlier in this message is newer than a saved look's height.
        shared_y = state.caption_patch["y_frac"]
    before_y = float(
        own_y
        if _is_number(own_y) and not op.get("all")
        else shared_y
        if _is_number(shared_y)
        else drawn_caption_y(state.variant)
    )
    if STEP_KEY in op:
        values["position_y_frac"] = _stepped_y(op, before_y)
        state.caption_nudge = 1 if values["position_y_frac"] > before_y else -1
    if "position_y_frac" in values:
        from app.pipeline.phone_captions import caption_look_from_variant  # noqa: PLC0415

        guard_caption_direction(state, before_y, float(values["position_y_frac"]))
        look = caption_look_from_variant(state.variant)
        own = {} if op.get("all") else overrides.get(str(op.get("cue_id")), {})
        values["position_y_frac"] = _guard_face(
            state,
            current=before_y,
            asked=float(values["position_y_frac"]),
            stepped=STEP_KEY in op,
            x=_first_number(
                values.get("position_x_frac"),
                own.get("position_x_frac"),
                effective.get("position_x_frac"),
                look.position_x_frac,
            ),
            size_px=_first_number(
                values.get("size_px"),
                own.get("size_px"),
                state.caption_patch.get("size_px"),
                look.text_size_px,
            ),
        )
    changed = False
    if op.get("all"):
        for key, value in values.items():
            if key == "size_px":
                current = state.caption_patch.get("size_px", state.variant.get("caption_size_px"))
                state.caption_patch["size_px"] = value
                for row in state.captions:
                    if row.pop("size_px", None) is not None:
                        changed = True
                        state.changed.add("captions")
            else:
                current = effective.get(key)
                appearance[key] = value
            changed |= current != value
            for own in overrides.values():
                changed |= own.pop(key, None) is not None
        overrides = {cue_id: own for cue_id, own in overrides.items() if own}
    else:
        cue_id = str(op["cue_id"])
        if cue_id not in {row.get("id") for row in state.captions}:
            raise KriaEditorOpError("That caption line is no longer in this edit")
        own = overrides.get(cue_id, {})
        changed = {**own, **values} != own
        overrides[cue_id] = {**own, **values}
    if not changed:
        raise KriaEditorOpError("The captions already sit that way")
    if "line_overrides" in effective or overrides:
        appearance["line_overrides"] = overrides
    state.caption_patch["appearance"] = appearance
    state.changed.add("caption_meta")
    state.summary = "Changed every caption line" if op.get("all") else "Changed one caption line"


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _stepped_y(op: dict[str, Any], before_y: float) -> float:
    """The height a step lands on, kept inside the phone's range; refused when it cannot move."""
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    step = _step(op.get(STEP_KEY))
    if step is None or "position_y_frac" in op:
        raise KriaEditorOpError("Send one caption height: position_y_delta or position_y_frac")
    if step == 0:
        raise KriaEditorOpError("The captions already sit that way")
    after = _clamp("position_y_frac", before_y + step)
    if after is None or abs(float(after) - before_y) < 1e-4:
        if step < 0:
            raise KriaEditorOpError(
                say(
                    en="the captions are already as high as they go",
                    tr="altyazılar zaten olabildiğince yukarıda",
                )
            )
        raise KriaEditorOpError(
            say(
                en="the captions are already as low as they go",
                tr="altyazılar zaten olabildiğince aşağıda",
            )
        )
    return float(after)


SPECS = [
    OpSpec(
        name="patch_caption_line",
        required=frozenset(),
        fields=frozenset(
            {"cue_id", "all", "size_px", "position_x_frac", "position_y_frac", STEP_KEY}
        ),
        family=frozenset({FAMILY}),
        coerce=_coerce,
        closed_note=CLOSED_NOTE,
    )
]


def register_handlers() -> None:
    from app.services import kria_editor_ops  # noqa: PLC0415

    kria_editor_ops.register_handler("patch_caption_line", _op_patch_caption_line)
