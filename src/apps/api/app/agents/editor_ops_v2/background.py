"""Editor ops v2, background lane (KRI-1117): the photo or video behind a Talking speaker.

A phone Talking edit can show one Visuals-pool photo or looping muted video behind the
speaker for the whole video. This lane adds two ops:

* ``set_background {asset_id, source_start_s?}``: put a pool visual behind the speaker,
  replacing the current one. ``asset_id`` must be one of ``snapshot.background.pool`` (the
  item's ready photos and videos the server listed), the same fail-closed rule as
  ``add_overlay`` and its ``asset_pool``.
* ``remove_background``: take it away (only while one is set).

KRI-1162 (commentary-style green screen), offered only while the snapshot's ``background``
section says ``windows_available`` (family ``background_windows``, so a closed windows gate
leaves every snapshot and prompt byte-identical):

* ``set_background_sequence {asset_ids, cadence_s?}``: several pool visuals that take turns
  behind the speaker, laid out from 0 with the cadence until the edit ends (the section's
  ``duration_s``); replaces the windows, keeps the fill (the first id when none is set).
* ``set_speaker_frame {preset}`` / ``clear_speaker_frame``: the matted speaker small in a
  named corner / full-screen again. Presets only, never numbers (S37).

``set_background`` still means one fill and now clears the windows; ``remove_background``
clears everything.

KRI-1173 (a plain colour behind the speaker), same family as ``set_background``:

* ``set_background_color {color}``: a flat colour instead of a photo or video. ``color`` is a
  hex in any case or one of the named presets (EN and TR, `BACKGROUND_COLOR_PRESETS`), normalised to
  ``#RRGGBB`` uppercase here; anything else is refused in words. It keeps the timed
  backgrounds and the corner the speaker sits in (windows play over the colour), except the
  stretches of a paused background movie (KRI-1757, `take_synced_movie`), which are the fill
  the colour replaces. While the
  snapshot says ``color_available: false`` it answers as an unmet request with the section's
  ``color_reason`` (S59), never the generic "can't change that" sentence.

Qendresa item 18 (family ``background_focus``, open only while the snapshot says
``focus_available``):

* ``set_background_focus {position?, zoom?, zoom_delta?, asset_id?}``: aim the photo / video
  fill and the timed backgrounds (or only those showing ``asset_id``) at the left, centre or
  right of the picture and/or zoom them. It is about the RECORDING; the corner the speaker sits
  in is ``set_speaker_frame``'s.

KRI-1558 (family ``speaker_sections``, open only while the snapshot says ``sections_available``:
the windows gate AND the build that draws the speaker's layout per section, protocol 59). The
snapshot lists the take's SECTIONS (`talking_sections` over the caption words, output seconds) and
the ``layout_windows`` in force. A layout is ``own`` (her own take, full screen), ``full`` (her
cut-out full size over the picture), ``small`` (her cut-out small in a corner over the picture) or
``picture`` (the picture alone, her voice on):

* ``arrange_sections {asset_ids?}``: the planner's layout per section. The pictures (the named
  ones, else the ones already behind her, in order) go on the middle sections, which alternate
  ``small`` and ``picture``; the first and last sections are ``own``. Replaces the timed
  backgrounds and the one corner; "add pictures" no longer means one corner for the whole take.
* ``set_section_layout {speaker_layout, section_numbers? | start_s?/end_s?, preset?}``: one
  layout for some sections, for a stretch "from A to B", or (neither) the whole video; the rest
  keep theirs. No new picture is needed.
* ``remove_background_window {window_index}`` / ``retime_background_window {window_index,
  start_s, end_s}``: one timed background (1-based, as listed) taken away or moved.

``clear_speaker_frame`` ("put me back full screen") clears every place that makes her small: the
one corner, the ``small``/``picture`` sections and any clip's own corner, so it always applies.
``set_speaker_frame`` without a selector ("keep me in the corner the whole time") is one corner
for the whole video again: it clears the layouts per section.

KRI-1658 (a lane made of bars, only while the sections gate is open). After KRI-1656 the iPhone
editor writes timed windows with an ``own`` layout row in every gap and a media fill nothing
shows. On such a lane (`is_bars_shaped`) the ops keep the editor's rules, with a port of
``EditorSpeakerBackground+Bars.swift`` that shares ``tests/fixtures/background_bars.json`` with it:
``set_background_sequence`` and ``retime_background_window`` take the ``own`` rows off the spans
their windows cover; ``remove_background_window`` and a retime put ``own`` over the span a window
gave up (the last picture removed removes the background); ``set_speaker_frame`` keeps the ``own``
rows (every other layout row gives way to the one corner); ``set_background_color`` asks where
the colour should go, because the fill is hidden. The pieces of a paused background movie
(KRI-1757, `shown_lane`) are its fill, not bars, so the shape is read without them. Any
other lane, and every lane while the gate is closed, is handled exactly as before.

KRI-1659 (the same lane, the same gate). ``set_section_layout`` with ``own`` over a picture takes
the picture off that stretch, as removing a bar does (`own_over`): its window is trimmed, cut in
two or removed, and with no picture left the background goes. ``small`` / ``full`` / ``picture``
apply only where a picture shows, so every gap keeps her own footage (the hidden fill is not a
picture she put there). An ask that names only stretches with no picture is refused in words on a
lane whose layout rows are all the editor's ``own`` gaps; on a lane that lays her out per part
(the planner's, KRI-1558) it keeps that rule: the fill shows behind her.
``set_background_color`` also asks when the fill is a colour that pictures hide.

All of them compile into the editor Save's ``speaker_background`` section. The Save
(`generative_jobs._validate_speaker_background_section`, after
`phone_speaker_background.pin_pool_visual_for_background`) stays the authority on what the
phone can draw; this lane only keeps the draft honest so a bad ask fails as a plain sentence
in chat. The snapshot carries the section only while the editor capability is open (see
`kria_editor_ops._background_snapshot`), so a closed gate leaves every other snapshot and
prompt byte-identical.

Do not import app.agents.edit_copilot / app.services.kria_editor_ops at module top level
(circular); import lazily inside functions.
"""

from __future__ import annotations

from typing import Any

from app.agents._schemas.reaction_beats import normalise_background_color
from app.agents.editor_ops_v2 import OpSpec
from app.kria.reply_language import say

# A looping background never needs a start far into a video; the Save bounds it by the
# video's own duration.
MAX_SOURCE_START_S = 1800.0
# Mirrors `ProjectedBackground` cadence bounds of the creator strategy (`BackgroundMedia`).
DEFAULT_CADENCE_S = 4.0
MIN_CADENCE_S = 2.0
MAX_CADENCE_S = 10.0
# Qendresa item 18: what chat may set (the wire allows 0.2..4; the editor slider and chat 0.3..3).
MIN_CHAT_FOCUS_ZOOM = 0.3
MAX_CHAT_FOCUS_ZOOM = 3.0
_FOCUS_POSITIONS = {
    "left": 0.0,
    "center": 0.5,
    "centre": 0.5,
    "middle": 0.5,
    "right": 1.0,
}
DEFAULT_FOCUS = {"x": 0.5, "y": 0.5, "zoom": 1.0}


def _pool_row(snapshot: dict, asset_id: object) -> dict | None:
    section = snapshot.get("background") if isinstance(snapshot, dict) else None
    pool = section.get("pool") if isinstance(section, dict) else None
    if not isinstance(asset_id, str) or not isinstance(pool, list):
        return None
    return next(
        (row for row in pool if isinstance(row, dict) and row.get("id") == asset_id),
        None,
    )


def _coerce_set_background(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    row = _pool_row(snapshot, payload.get("asset_id"))
    if row is None or row.get("kind") not in ("image", "video"):
        state.invalid_value()
        return None
    start = payload.get("source_start_s", 0.0)
    if isinstance(start, bool) or not isinstance(start, (int, float)):
        state.invalid_value()
        return None
    start = float(start)
    if not 0.0 <= start <= MAX_SOURCE_START_S or start != start:
        state.invalid_value()
        return None
    duration = row.get("duration_s")
    if row["kind"] == "image":
        start = 0.0
    elif isinstance(duration, (int, float)) and duration > 0 and start >= duration:
        state.invalid_value()
        return None
    return {
        "op": name,
        "asset_id": row["id"],
        "kind": row["kind"],
        "source_start_s": start,
    }


def _coerce_set_background_color(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    section = snapshot.get("background") if isinstance(snapshot, dict) else None
    if isinstance(section, dict) and section.get("color_available") is not True:
        # S59: the lane is open but the colour gate is not -- say the snapshot's reason as an
        # unmet request, never the generic "can't change that on this edit".
        reason = str(section.get("color_reason") or "").strip() or (
            "a plain colour behind you isn't available right now"
        )
        detail = say(
            en="I can't put a plain colour behind you: {reason}.",
            tr="Arkana düz bir renk koyamıyorum: bu uygulama sürümünde henüz açık değil.",
            reason=reason,
        )
        state.reject(op=name, reason="capability_unavailable", detail=detail)
        state.reply_notes.append(detail)
        return None
    color = normalise_background_color(payload.get("color"))
    if color is None:
        detail = say(
            en=(
                "That isn't a colour I can use. Say white, black, green, blue, red, yellow "
                "or grey, or give a hex like #FFFFFF."
            ),
            tr=(
                "Bu, kullanabileceğim bir renk değil. Beyaz, siyah, yeşil, mavi, kırmızı, sarı "
                "ya da gri de, ya da #FFFFFF gibi bir kod ver."
            ),
        )
        state.reject(op=name, reason="invalid_value", detail=detail)
        state.invalid_value(detail)
        return None
    if (
        isinstance(section, dict)
        and (
            section.get("fill_hidden") is True
            # KRI-1659: the same when the fill is a colour that pictures hide. An earlier op of
            # this reply may have uncovered it (a picture taken away), so then the handler
            # decides on the lane that op left.
            or (
                _snapshot_colour_hidden(section)
                and not getattr(state, "background_lane_touched", False)
            )
        )
        and not getattr(state, "background_removed", False)
    ):
        # KRI-1658: a colour is the fill, and on a lane made of bars nothing shows the fill.
        # Ask instead of changing what nobody sees. `remove_background` earlier in the same
        # reply ("replace them all") leaves nothing over the colour, so then it applies.
        state.selector_clarification = say(en=FILL_HIDDEN_QUESTION, tr=FILL_HIDDEN_QUESTION_TR)
        return None
    return {"op": name, "color": color}


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _coerce_set_background_focus(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    section = snapshot.get("background") if isinstance(snapshot, dict) else None
    if isinstance(section, dict) and section.get("focus_available") is not True:
        detail = say(
            en="I can't aim or zoom the recordings behind you on this edit.",
            tr="Arkandaki kayıtları bu düzenlemede hizalayamıyor ya da yakınlaştıramıyorum.",
        )
        state.reject(op=name, reason="capability_unavailable", detail=detail)
        state.reply_notes.append(detail)
        return None
    cleaned: dict[str, Any] = {"op": name}
    position = payload.get("position")
    if position is not None:
        key = position.strip().lower() if isinstance(position, str) else None
        if key not in _FOCUS_POSITIONS:
            state.invalid_value()
            return None
        cleaned["position"] = "center" if key in ("centre", "middle") else key
    zoom = payload.get("zoom")
    if zoom is not None:
        number = _finite_number(zoom)
        if number is None:
            state.invalid_value()
            return None
        clamped = min(max(number, MIN_CHAT_FOCUS_ZOOM), MAX_CHAT_FOCUS_ZOOM)
        if clamped != number:
            state.reply_notes.append(
                say(
                    en="I kept the zoom between {min_chat_focus_zoom:g}x and "
                    "{max_chat_focus_zoom:g}x.",
                    tr="Yakınlaştırmayı {min_chat_focus_zoom:g}x ile "
                    "{max_chat_focus_zoom:g}x arasında tuttum.",
                    min_chat_focus_zoom=MIN_CHAT_FOCUS_ZOOM,
                    max_chat_focus_zoom=MAX_CHAT_FOCUS_ZOOM,
                )
            )
        cleaned["zoom"] = clamped
    delta = payload.get("zoom_delta")
    if delta is not None:
        number = _finite_number(delta)
        if number is None or not -2.0 <= number <= 2.0:
            state.invalid_value()
            return None
        cleaned["zoom_delta"] = number
    if not ({"position", "zoom", "zoom_delta"} & cleaned.keys()):
        state.invalid_value()
        return None
    asset_id = payload.get("asset_id")
    if asset_id is not None:
        if _pool_row(snapshot, asset_id) is None:
            state.invalid_value()
            return None
        cleaned["asset_id"] = asset_id
    return cleaned


def _coerce_set_background_sequence(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    from app.services.phone_background_sequence import MAX_WINDOWS  # noqa: PLC0415

    ids = payload.get("asset_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_WINDOWS:
        state.invalid_value()
        return None
    rows = [_pool_row(snapshot, asset_id) for asset_id in ids]
    if any(row is None or row.get("kind") not in ("image", "video") for row in rows):
        state.invalid_value()
        return None
    cadence = payload.get("cadence_s", DEFAULT_CADENCE_S)
    if (
        isinstance(cadence, bool)
        or not isinstance(cadence, (int, float))
        or not MIN_CADENCE_S <= float(cadence) <= MAX_CADENCE_S
    ):
        state.invalid_value()
        return None
    return {
        "op": name,
        "asset_ids": [row["id"] for row in rows if row is not None],
        "kinds": [row["kind"] for row in rows if row is not None],
        "cadence_s": float(cadence),
    }


def _frame_selector(name, payload, snapshot, state):
    from app.agents import edit_copilot as ec
    from app.agents.editor_ops_v2.timeline import _clean_selector

    if not snapshot.get("split_screen_available"):
        state.invalid_value()
        return None
    slots = [s for s in ec._snapshot_list(snapshot, ec._SLOT_INDEX_KEYS) if isinstance(s, dict)]
    return _clean_selector(name, payload.get("selector"), slots, state)


def _coerce_set_speaker_frame(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    from app.kria.portable_speaker_background import SPEAKER_FRAME_PRESETS, SpeakerFrame

    targeted = "selector" in payload
    preset = payload.get("preset")
    frame = payload.get("frame")
    if (preset is None) == (frame is None):
        state.invalid_value()
        return None
    out = {"op": name}
    if targeted:
        selector = _frame_selector(name, payload, snapshot, state)
        if selector is None:
            return None
        out["selector"] = selector
    if frame is not None:
        if not targeted:
            state.invalid_value()
            return None
        try:
            out["frame"] = SpeakerFrame.model_validate(frame).model_dump()
        except ValueError:
            state.invalid_value()
            return None
    elif not isinstance(preset, str) or (
        preset not in SPEAKER_FRAME_PRESETS and not (targeted and preset == "inherit")
    ):
        state.invalid_value()
        return None
    else:
        out["preset"] = preset
    return out


def _coerce_clear_speaker_frame(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    out = {"op": name}
    if "selector" in payload:
        selector = _frame_selector(name, payload, snapshot, state)
        if selector is None:
            return None
        out["selector"] = selector
    return out


def _coerce_remove_background(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    section = snapshot.get("background") if isinstance(snapshot, dict) else None
    if not isinstance(section, dict) or not section.get("current"):
        state.reject(
            op=name,
            reason="invalid_value",
            detail="There is no background behind the speaker to remove",
        )
        return None
    # KRI-1658: read by `set_background_color` later in the same reply.
    state.background_removed = True
    return {"op": name}


# Qendresa item 16 / KRI-1394: the speaker's full-screen opening is the full-screen window that
# starts at the top of the edit (`NativeEditorSession.speakerFullScreenOpening`, within 0.05 s).
OPENING_START_S = 0.05
NO_OPENING_NOTE = (
    "There is no full-screen opening of you to take away.",
    "Kaldırılacak tam ekran bir açılışın yok.",
)
OPENING_LOCKED_NOTE = (
    "Taking away the full-screen opening isn't available on this edit yet.",
    "Tam ekran açılışı kaldırmak bu düzenlemede henüz yok.",
)


def is_opening(span: object) -> bool:
    start = span.get("start_s") if isinstance(span, dict) else None
    return (
        isinstance(start, (int, float)) and not isinstance(start, bool) and start <= OPENING_START_S
    )


def _coerce_remove_full_screen_opening(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    section = snapshot.get("background") if isinstance(snapshot, dict) else None
    section = section if isinstance(section, dict) else {}
    if section.get("opening_removable") is True:
        return {"op": name}
    opening = any(is_opening(span) for span in section.get("full_screen_windows") or ())
    en, tr = OPENING_LOCKED_NOTE if opening else NO_OPENING_NOTE
    detail = say(en=en, tr=tr)
    state.reject(op=name, reason="capability_unavailable", detail=detail)
    if detail not in state.reply_notes:
        state.reply_notes.append(detail)
    return None


# KRI-1558: the speaker's layout per section.
SPEAKER_LAYOUTS = ("own", "full", "small", "picture")
MAX_LAYOUT_WINDOWS = 40
MIN_LAYOUT_S = 0.5
DEFAULT_SMALL_PRESET = "small_bottom_right"


def _sections_section(snapshot: dict) -> dict | None:
    section = snapshot.get("background") if isinstance(snapshot, dict) else None
    if isinstance(section, dict) and section.get("sections_available") is True:
        return section
    return None


def _sections_closed(name: str, state: Any) -> None:
    detail = say(
        en="I can't change where you are part by part on this edit yet.",
        tr="Bu düzenlemede yerini bölüm bölüm henüz değiştiremiyorum.",
    )
    state.reject(op=name, reason="capability_unavailable", detail=detail)
    if detail not in state.reply_notes:
        state.reply_notes.append(detail)


def _coerce_arrange_sections(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    if _sections_section(snapshot) is None:
        _sections_closed(name, state)
        return None
    out: dict[str, Any] = {"op": name}
    ids = payload.get("asset_ids")
    if ids is not None:
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_LAYOUT_WINDOWS:
            state.invalid_value()
            return None
        rows = [_pool_row(snapshot, asset_id) for asset_id in ids]
        if any(row is None or row.get("kind") not in ("image", "video") for row in rows):
            state.invalid_value()
            return None
        out["asset_ids"] = [row["id"] for row in rows if row is not None]
        out["kinds"] = [row["kind"] for row in rows if row is not None]
    return out


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _coerce_set_section_layout(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
    from app.kria.portable_speaker_background import SPEAKER_FRAME_PRESETS  # noqa: PLC0415

    section = _sections_section(snapshot)
    if section is None:
        _sections_closed(name, state)
        return None
    layout = payload.get("speaker_layout")
    if layout not in SPEAKER_LAYOUTS:
        state.invalid_value()
        return None
    out: dict[str, Any] = {"op": name, "speaker_layout": layout}
    preset = payload.get("preset")
    if preset is not None:
        if layout != "small" or preset not in SPEAKER_FRAME_PRESETS:
            state.invalid_value()
            return None
        out["preset"] = preset
    numbers = payload.get("section_numbers")
    has_span = "start_s" in payload or "end_s" in payload
    if numbers is not None and has_span:
        state.invalid_value()
        return None
    if numbers is not None:
        listed = section.get("sections") or []
        if (
            not isinstance(numbers, list)
            or not numbers
            or any(isinstance(n, bool) or not isinstance(n, int) for n in numbers)
            or any(not 1 <= n <= len(listed) for n in numbers)
        ):
            state.invalid_value()
            return None
        out["section_numbers"] = sorted(set(numbers))
    elif has_span:
        duration = _number(section.get("duration_s")) or 0.0
        start = _number(payload.get("start_s", 0.0))
        end = _number(payload.get("end_s", duration))
        if start is None or end is None:
            state.invalid_value()
            return None
        start, end = max(0.0, start), min(end, duration) if duration > 0 else end
        if end - start < MIN_LAYOUT_S:
            state.invalid_value()
            return None
        out["start_s"], out["end_s"] = round(start, 3), round(end, 3)
    if layout == "own":
        # `own` can take pictures away, so a later op of this reply is judged by its handler.
        # Another layout only writes layout rows: a second one in the same reply is still
        # judged on the snapshot, whichever comes first.
        state.background_lane_touched = True
    elif section.get("fill_hidden") is True and not getattr(
        state, "background_lane_touched", False
    ):
        # KRI-1659: on a lane made of bars a stretch with no picture is her own video, so the
        # layout goes only where a picture shows and the gaps keep her own footage. Judged on
        # the snapshot only while no earlier op of this reply rewrote the lane (the handler
        # decides on what that left).
        shown, bare = _span_parts(_asked_spans(out, section), _snapshot_spans(section, "windows"))
        if shown:
            if bare:
                note = say(en=ONLY_WHERE_A_PICTURE_IS, tr=ONLY_WHERE_A_PICTURE_IS_TR)
                if note not in state.reply_notes:
                    state.reply_notes.append(note)
        elif _editor_gaps_lane(section):
            # The ask names only stretches with no picture, on a lane whose layout rows are all
            # the editor's gaps: there is nothing to draw her over. (A lane laid out per part
            # keeps KRI-1558's rule for such an ask: the fill shows behind her.)
            detail = say(en=NO_PICTURE_THERE, tr=NO_PICTURE_THERE_TR)
            state.reject(op=name, reason="capability_unavailable", detail=detail)
            if detail not in state.reply_notes:
                state.reply_notes.append(detail)
            return None
    return out


def _touches_lane(coerce: Any) -> Any:
    """``coerce``, noting on the parse state that an accepted op of this reply rewrites the
    background lane (KRI-1659): a later op is then judged by its handler, on the lane that op
    left, not on the snapshot."""

    def wrapped(name: str, payload: dict, snapshot: dict, state: Any) -> dict | None:
        out = coerce(name, payload, snapshot, state)
        if out is not None:
            state.background_lane_touched = True
        return out

    return wrapped


def _window_index(payload: dict, snapshot: dict, state: Any) -> int | None:
    section = snapshot.get("background") if isinstance(snapshot, dict) else None
    windows = section.get("windows") if isinstance(section, dict) else None
    index = payload.get("window_index")
    if (
        isinstance(index, bool)
        or not isinstance(index, int)
        or not isinstance(windows, list)
        or not 1 <= index <= len(windows)
    ):
        state.invalid_value()
        return None
    return index


def _coerce_remove_background_window(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    if _sections_section(snapshot) is None:
        _sections_closed(name, state)
        return None
    index = _window_index(payload, snapshot, state)
    return None if index is None else {"op": name, "window_index": index}


def _coerce_retime_background_window(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    if _sections_section(snapshot) is None:
        _sections_closed(name, state)
        return None
    index = _window_index(payload, snapshot, state)
    if index is None:
        return None
    out: dict[str, Any] = {"op": name, "window_index": index}
    for key in ("start_s", "end_s"):
        if key in payload:
            number = _number(payload[key])
            if number is None or number < 0:
                state.invalid_value()
                return None
            out[key] = round(number, 3)
    if "start_s" not in out and "end_s" not in out:
        state.invalid_value()
        return None
    return out


SPECS: list[OpSpec] = [
    OpSpec(
        name="set_background",
        required=frozenset({"asset_id"}),
        fields=frozenset({"asset_id", "source_start_s"}),
        family=frozenset({"background", "speaker_background"}),
        coerce=_touches_lane(_coerce_set_background),
    ),
    # KRI-1173: the same family as set_background; availability is the snapshot's
    # `color_available`, answered in the coerce step so a closed gate is an unmet request.
    OpSpec(
        name="set_background_color",
        required=frozenset({"color"}),
        fields=frozenset({"color"}),
        family=frozenset({"background", "speaker_background"}),
        coerce=_coerce_set_background_color,
    ),
    OpSpec(
        name="remove_background",
        required=frozenset(),
        fields=frozenset(),
        family=frozenset({"background", "speaker_background"}),
        coerce=_touches_lane(_coerce_remove_background),
    ),
    # KRI-1394: offered by the BACKGROUND section's `opening_removable` (full-opening gate open).
    OpSpec(
        name="remove_full_screen_opening",
        required=frozenset(),
        fields=frozenset(),
        family=frozenset({"background", "speaker_background"}),
        coerce=_coerce_remove_full_screen_opening,
    ),
    # Qendresa item 18: own family, in `allowed_op_families` only while the focus gate is open.
    OpSpec(
        name="set_background_focus",
        required=frozenset(),
        fields=frozenset({"position", "zoom", "zoom_delta", "asset_id"}),
        family=frozenset({"background_focus"}),
        coerce=_coerce_set_background_focus,
    ),
    # KRI-1162: their own family, only in `allowed_op_families` while the windows gate is open.
    OpSpec(
        name="set_background_sequence",
        required=frozenset({"asset_ids"}),
        fields=frozenset({"asset_ids", "cadence_s"}),
        family=frozenset({"background_windows"}),
        coerce=_touches_lane(_coerce_set_background_sequence),
    ),
    OpSpec(
        name="set_speaker_frame",
        required=frozenset(),
        fields=frozenset({"preset", "frame", "selector"}),
        family=frozenset({"background_windows"}),
        coerce=_coerce_set_speaker_frame,
    ),
    OpSpec(
        name="clear_speaker_frame",
        required=frozenset(),
        fields=frozenset({"selector"}),
        family=frozenset({"background_windows"}),
        coerce=_coerce_clear_speaker_frame,
    ),
    # KRI-1558: their own family, in `allowed_op_families` only while the sections gate is open.
    OpSpec(
        name="arrange_sections",
        required=frozenset(),
        fields=frozenset({"asset_ids"}),
        family=frozenset({"speaker_sections"}),
        coerce=_touches_lane(_coerce_arrange_sections),
    ),
    OpSpec(
        name="set_section_layout",
        required=frozenset({"speaker_layout"}),
        fields=frozenset({"speaker_layout", "section_numbers", "start_s", "end_s", "preset"}),
        family=frozenset({"speaker_sections"}),
        coerce=_coerce_set_section_layout,
    ),
    OpSpec(
        name="remove_background_window",
        required=frozenset({"window_index"}),
        fields=frozenset({"window_index"}),
        family=frozenset({"speaker_sections"}),
        coerce=_touches_lane(_coerce_remove_background_window),
    ),
    OpSpec(
        name="retime_background_window",
        required=frozenset({"window_index"}),
        fields=frozenset({"window_index", "start_s", "end_s"}),
        family=frozenset({"speaker_sections"}),
        coerce=_touches_lane(_coerce_retime_background_window),
    ),
]


def _working_document(state: Any) -> dict | None:
    """The background document as this turn has it so far: an earlier op's, else the saved one."""
    from app.services.kria_editor_ops import background_current  # noqa: PLC0415

    if "speaker_background" in state.changed:
        return state.speaker_background
    return background_current(state.job, state.variant)


def _keep_full_screen(document: dict, working: object) -> None:
    """Carry the creator's full-screen opening (Qendresa item 16) onto a rebuilt document: every
    background op changes the fill, the timed backgrounds or the corner, never the opening."""
    if isinstance(working, dict) and working.get("full_screen_windows"):
        document["full_screen_windows"] = [dict(span) for span in working["full_screen_windows"]]
    # KRI-1558: the speaker's layout per section is kept the same way.
    if isinstance(working, dict) and working.get("layout_windows"):
        document["layout_windows"] = _copy_layouts(working["layout_windows"])


def _focus_of(entry: object) -> dict[str, float]:
    focus = entry.get("focus") if isinstance(entry, dict) else None
    return {**DEFAULT_FOCUS, **focus} if isinstance(focus, dict) else dict(DEFAULT_FOCUS)


def _focus_by_media(working: object) -> dict[str, dict]:
    """The focus each picture has in ``working`` (the first window or the fill showing it)."""
    found: dict[str, dict] = {}
    if not isinstance(working, dict):
        return found
    for window in working.get("windows") or ():
        if isinstance(window, dict) and window.get("focus") and window.get("media_id"):
            found.setdefault(window["media_id"], dict(window["focus"]))
    if working.get("focus") and working.get("media_id"):
        found.setdefault(working["media_id"], dict(working["focus"]))
    return found


def _op_set_background_focus(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    working = _working_document(state)
    if not isinstance(working, dict):
        raise KriaEditorOpError("Put a photo or video behind you first")
    asset_id = op.get("asset_id")
    document: dict[str, Any] = dict(working)
    if working.get("windows"):
        document["windows"] = [dict(window) for window in working["windows"]]
    targets: list[dict[str, Any]] = []
    if document.get("media_id") and asset_id in (None, document["media_id"]):
        targets.append(document)
    targets.extend(
        window
        for window in document.get("windows") or ()
        if isinstance(window, dict) and asset_id in (None, window.get("media_id"))
    )
    if not targets:
        raise KriaEditorOpError("Put a photo or video behind you first")
    changed = False
    for entry in targets:
        current = _focus_of(entry)
        new = dict(current)
        if "position" in op:
            new["x"] = _FOCUS_POSITIONS[op["position"]]
        if "zoom" in op:
            new["zoom"] = float(op["zoom"])
        if "zoom_delta" in op:
            new["zoom"] = min(
                max(current["zoom"] + float(op["zoom_delta"]), MIN_CHAT_FOCUS_ZOOM),
                MAX_CHAT_FOCUS_ZOOM,
            )
        new["zoom"] = round(new["zoom"], 4)
        if new == current:
            continue
        if new == DEFAULT_FOCUS:
            entry.pop("focus", None)  # today's drawing is never written
        else:
            entry["focus"] = new
        changed = True
    if not changed:
        raise KriaEditorOpError("That's already how they're aimed")
    state.speaker_background = document
    state.changed.add("speaker_background")
    delta = op.get("zoom_delta")
    if "position" in op:
        state.summary = "Aimed the recordings at their " + (
            "centre" if op["position"] == "center" else f"{op['position']} side"
        )
    elif isinstance(delta, (int, float)):
        state.summary = "Zoomed the recordings " + ("out" if delta < 0 else "in")
    else:
        state.summary = "Changed how far the recordings are zoomed"


def _op_set_background(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_current,
    )

    document = {
        "media_id": str(op["asset_id"]),
        "kind": op["kind"],
        "source_start_s": float(op.get("source_start_s") or 0.0),
    }
    working = _working_document(state)
    # Qendresa item 18: the same picture stays aimed; another one starts from its own default.
    if (
        isinstance(working, dict)
        and working.get("focus")
        and working.get("media_id") == document["media_id"]
    ):
        document["focus"] = dict(working["focus"])
    # KRI-1162: one fill replaces the timed backgrounds; the corner the speaker sits in stays.
    if isinstance(working, dict) and working.get("speaker_frame"):
        document["speaker_frame"] = dict(working["speaker_frame"])
    _keep_full_screen(document, working)
    if document == background_current(state.job, state.variant):
        raise KriaEditorOpError("That photo or video is already behind you")
    state.speaker_background = document
    state.changed.add("speaker_background")
    state.summary = (
        "Put the video behind you" if document["kind"] == "video" else "Put the photo behind you"
    )


def _op_set_background_color(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_current,
    )

    document: dict[str, Any] = {"kind": "color", "color": str(op["color"])}
    working = _working_document(state)
    if _bars_duration(state, working) is not None or _colour_hidden(state, working):
        # KRI-1658: the fill is hidden under bars and her own take, so a colour would change
        # nothing the creator can see. The parser asks first (`fill_hidden`); this refuses the
        # same thing on a lane an earlier op of this reply made. KRI-1659: a colour fill that
        # pictures hide is the same.
        raise KriaEditorOpError(
            "A plain colour has nowhere to show: your photos and videos cover the whole video"
        )
    # A colour only changes the fill: the timed backgrounds play over it and the corner the
    # speaker sits in stays (KRI-1173).
    if isinstance(working, dict):
        # Windows are copied whole, so each keeps its focus (Qendresa item 18). KRI-1757: the
        # stretches of a paused background movie are its fill, so the colour replaces them too.
        shown = shown_lane(state.job, working)
        if shown.get("windows"):
            document["windows"] = [dict(window) for window in shown["windows"]]
        if working.get("speaker_frame"):
            document["speaker_frame"] = dict(working["speaker_frame"])
    _keep_full_screen(document, working)
    if document == background_current(state.job, state.variant):
        raise KriaEditorOpError("That colour is already behind you")
    state.speaker_background = document
    state.changed.add("speaker_background")
    state.summary = f"Put a plain {op['color']} background behind you"


def _photo_key(media_id: object) -> str:
    """A pool photo's identity whether it is written ``asset-<id>`` or bare (S59)."""
    return str(media_id).removeprefix("asset-")


def take_synced_movie(job: Any, document: dict[str, Any]) -> str | None:
    """KRI-1757: ``document``'s fill media id when it is the take-length movie the phone baked from
    the creator's background pauses (KRI-1752), else None.

    After a speech cut the render lays that movie as one window per kept stretch, each naming the
    fill's own media, and the editor document does not mark them. The job's approved strategy does
    (``background_media.take_synced``, set only by the server repair), and on such a fill the
    worker drops every other window of the same media, so a window of this media on this fill is
    the movie itself (one background to the creator), not a picture the creator placed.
    """
    media_id = document.get("media_id")
    if document.get("kind") != "video" or not isinstance(media_id, str):
        return None
    candidates = getattr(job, "all_candidates", None)
    strategy = candidates.get("creator_strategy") if isinstance(candidates, dict) else None
    wanted = strategy.get("background_media") if isinstance(strategy, dict) else None
    if not isinstance(wanted, dict) or wanted.get("take_synced") is not True:
        return None
    named = wanted.get("media_id")
    return (
        media_id if isinstance(named, str) and _photo_key(named) == _photo_key(media_id) else None
    )


def shown_lane(job: Any, document: Any) -> Any:
    """KRI-1757: ``document`` as the creator sees it, without the stretches of a paused
    background movie (`take_synced_movie`): to the creator they are its fill, one background.
    Anything that asks whether the fill shows (a colour replacing it, a lane read as made of
    bars) asks it of this, never of the windows as stored. Anything but a dict is returned as
    it is."""
    if not isinstance(document, dict):
        return document
    movie = take_synced_movie(job, document)
    if movie is None:
        return document
    windows = [w for w in document.get("windows") or () if w.get("media_id") != movie]
    return {**document, "windows": windows}


def _op_set_background_sequence(state: Any, op: dict[str, Any]) -> None:
    from app.services import phone_background_sequence as sequence  # noqa: PLC0415
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_current,
        background_duration_s,
    )

    ids: list[str] = list(op["asset_ids"])
    kinds: list[str] = list(op["kinds"])
    duration = background_duration_s(state.variant)
    if duration < sequence.MIN_WINDOW_S:
        raise KriaEditorOpError("I can't tell how long this video is, so I can't time backgrounds")
    working = _working_document(state)
    if isinstance(working, dict) and working.get("color"):
        fill: dict[str, Any] = {"kind": "color", "color": working["color"]}  # KRI-1173
    elif isinstance(working, dict) and working.get("media_id"):
        fill = {
            "media_id": working["media_id"],
            "kind": working["kind"],
            "source_start_s": working.get("source_start_s", 0.0),
        }
        if working.get("focus"):
            fill["focus"] = dict(working["focus"])
    else:
        fill = {"media_id": ids[0], "kind": kinds[0], "source_start_s": 0.0}
    # S57: the same rule as the render worker -- every photo once, the fill never repeating one.
    layout = sequence.lay_out(
        [sequence.SequenceEntry(index=i, media_key=_photo_key(ids[i])) for i in range(len(ids))],
        cadence_s=float(op.get("cadence_s") or DEFAULT_CADENCE_S),
        take_s=duration,
        words=None,
        keep_segments=None,
        fill_key=_photo_key(fill["media_id"]) if fill.get("media_id") else None,
    )
    if not layout.windows:
        raise KriaEditorOpError("This video is too short to change backgrounds")
    known_focus = _focus_by_media(working)
    document: dict[str, Any] = {
        **fill,
        "windows": [
            {
                "media_id": ids[window.index],
                "kind": kinds[window.index],
                "source_start_s": 0.0,
                "start_s": round(window.start_s, 3),
                "end_s": round(window.end_s, 3),
                # Qendresa item 18: a picture the creator already aimed stays aimed.
                **(
                    {"focus": dict(known_focus[ids[window.index]])}
                    if ids[window.index] in known_focus
                    else {}
                ),
            }
            for window in layout.windows
        ],
    }
    if isinstance(working, dict) and working.get("speaker_frame"):
        document["speaker_frame"] = dict(working["speaker_frame"])
    _keep_full_screen(document, working)
    bars_duration = _bars_duration(state, working)
    if bars_duration is not None:
        # KRI-1658: on a lane made of bars the new pictures must not sit under her own take,
        # and a span an old picture gave up shows her own take, never the hidden fill.
        cover_with_own(
            document,
            _subtract_spans(_window_spans(document), _window_spans(working)),
            bars_duration,
        )
        normalize_bars(document, bars_duration)
        _check_bar_rows(document)
    if document == background_current(state.job, state.variant):
        raise KriaEditorOpError("Those backgrounds are already behind you")
    state.speaker_background = document
    state.changed.add("speaker_background")
    state.summary = (
        f"Put {len(set(ids))} backgrounds behind you, changing about every "
        f"{round(layout.cadence_s, 1):g} seconds"
        if len(set(ids)) > 1
        else "Put the photo behind you"
    )


def _set_occurrence_frame(state, op, override):
    from copy import deepcopy

    from app.agents.editor_ops_v2.timeline import _select
    from app.kria.portable_speaker_background import SpeakerFrameOverride
    from app.services.kria_editor_ops import (
        KriaEditorOpError,
        copy_source_occurrence,
        split_screen_available,
    )

    if not split_screen_available(state.job, state.variant):
        raise KriaEditorOpError("Independent speaker frames are unavailable on this client")
    value = SpeakerFrameOverride.model_validate(override).model_dump(exclude_none=True)
    rows = [state.slots[index] for index in _select(state, op["selector"])]
    if value["mode"] != "inherit":
        working = _working_document(state)
        if not isinstance(working, dict) or not (working.get("media_id") or working.get("color")):
            raise KriaEditorOpError("Set a speaker background before framing an occurrence")
        if any(
            copy_source_occurrence(row).get("speaker_subject") is not True
            or row.get("media_kind", "video") != "video"
            for row in rows
        ):
            raise KriaEditorOpError(
                "Select video speaker occurrences, or reset their frame to inherit first"
            )
    for row in rows:
        if value["mode"] != "inherit":
            row["speaker_subject"] = True
        row["speaker_frame_override"] = deepcopy(value)
    state.changed.add("timeline")
    state.summary = "Updated the selected speaker frames"


def _op_set_speaker_frame(state: Any, op: dict[str, Any]) -> None:
    from app.kria.portable_speaker_background import SPEAKER_FRAME_PRESETS  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    if "selector" in op:
        if op.get("preset") == "inherit":
            override = {"mode": "inherit"}
        else:
            override = {
                "mode": "custom",
                "frame": op.get("frame") or SPEAKER_FRAME_PRESETS[op["preset"]],
            }
        _set_occurrence_frame(state, op, override)
        return
    working = _working_document(state)
    if not isinstance(working, dict) or not (working.get("media_id") or working.get("color")):
        raise KriaEditorOpError(
            "Put a photo or video behind you first, then I can place you small in a corner"
        )
    frame = dict(SPEAKER_FRAME_PRESETS[op["preset"]])
    # KRI-1658: on a lane made of bars the `own` rows are stretches with no picture behind her
    # (a gap the creator trimmed in the editor, or a part the planner left as her own video), not
    # a place she was put. They stay through a corner ask, also when she framed herself elsewhere
    # in between (a `small` row): without them the gap would show her in the corner over the
    # hidden fill. Every other layout row gives way to the one corner, as KRI-1558 decided.
    kept = (
        [row for row in _copy_layouts(working.get("layout_windows")) if row.get("layout") == "own"]
        if _bars_duration(state, working) is not None
        else []
    )
    if working.get("speaker_frame") == frame and len(kept) == len(
        working.get("layout_windows") or ()
    ):
        raise KriaEditorOpError("You're already there")
    # KRI-1558: one corner for the whole video replaces the layouts per section.
    rest = {key: value for key, value in working.items() if key != "layout_windows"}
    state.speaker_background = {**rest, "speaker_frame": frame}
    if kept:
        state.speaker_background["layout_windows"] = kept
    state.changed.add("speaker_background")
    state.summary = "Made you small in the corner"


def _op_clear_speaker_frame(state: Any, op: dict[str, Any]) -> None:  # noqa: ARG001
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    if "selector" in op:
        _set_occurrence_frame(state, op, {"mode": "full"})
        return
    working = _working_document(state)
    # KRI-1558: "put me back full screen" clears EVERY place that makes her small: the one corner,
    # the sections drawn small or as the picture alone, and any clip's own corner (a per-clip
    # frame answered "you're already full screen" before). Her full-screen sections stay.
    reset_rows = False
    for row in state.slots:
        override = row.get("speaker_frame_override")
        if isinstance(override, dict) and override.get("mode") not in (None, "inherit"):
            row["speaker_frame_override"] = {"mode": "inherit"}
            reset_rows = True
    if reset_rows:
        state.changed.add("timeline")
    document = dict(working) if isinstance(working, dict) else None
    changed = False
    if document is not None and document.pop("speaker_frame", None) is not None:
        changed = True
    if document is not None and document.get("layout_windows"):
        # Her own take and her cut-out at full size are full screen already.
        kept = [w for w in document["layout_windows"] if w.get("layout") in ("own", "full")]
        if len(kept) != len(document["layout_windows"]):
            changed = True
        if kept:
            document["layout_windows"] = _copy_layouts(kept)
        else:
            document.pop("layout_windows")
    if not changed and not reset_rows:
        raise KriaEditorOpError("You're already full screen")
    if changed:
        state.speaker_background = document
        state.changed.add("speaker_background")
    state.summary = "Put you back full screen"


def _op_remove_full_screen_opening(state: Any, op: dict[str, Any]) -> None:  # noqa: ARG001
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_full_opening_open,
    )

    if not background_full_opening_open(state.job, state.variant):
        raise KriaEditorOpError("Taking away the full-screen opening isn't available on this edit")
    working = _working_document(state)
    spans = working.get("full_screen_windows") if isinstance(working, dict) else None
    opening = next((span for span in spans or () if is_opening(span)), None)
    if opening is None:
        raise KriaEditorOpError("There is no full-screen opening of you to take away")
    # The fill, the timed backgrounds, the corner and any other full-screen window (an ending)
    # stay, as `removeFullScreenOpening` keeps them.
    rest = [dict(span) for span in spans if span is not opening]
    document = {key: value for key, value in working.items() if key != "full_screen_windows"}
    if rest:
        document["full_screen_windows"] = rest
    state.speaker_background = document
    state.changed.add("speaker_background")
    state.summary = "Took away the full-screen opening"


def _op_remove_background(state: Any, op: dict[str, Any]) -> None:  # noqa: ARG001
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_current,
    )

    if state.speaker_background is None and background_current(state.job, state.variant) is None:
        raise KriaEditorOpError("There is no background behind you to remove")
    _clear_background(state)
    state.summary = "Removed the background behind you"


def _clear_background(state: Any) -> None:
    for row in state.slots:
        if row.get("speaker_frame_override") is not None:
            row["speaker_frame_override"] = {"mode": "inherit"}
            state.changed.add("timeline")
    state.speaker_background = None
    state.changed.add("speaker_background")


def _copy_layouts(windows: object) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for window in windows or ():
        if not isinstance(window, dict):
            continue
        row = {k: window[k] for k in ("start_s", "end_s", "layout") if k in window}
        if isinstance(window.get("speaker_frame"), dict):
            row["speaker_frame"] = dict(window["speaker_frame"])
        out.append(row)
    return out


def _layout_row(start: float, end: float, layout: str, preset: str | None) -> dict[str, Any]:
    from app.kria.portable_speaker_background import SPEAKER_FRAME_PRESETS  # noqa: PLC0415

    row: dict[str, Any] = {"start_s": round(start, 3), "end_s": round(end, 3), "layout": layout}
    if layout == "small":
        row["speaker_frame"] = dict(SPEAKER_FRAME_PRESETS[preset or DEFAULT_SMALL_PRESET])
    return row


def _merge_layouts(
    current: list[dict[str, Any]], spans: list[tuple[float, float]], new: dict[str, Any]
) -> list[dict[str, Any]]:
    """``current`` with ``spans`` (sorted, disjoint) set to ``new`` (a row without times).

    Windows they overlap are clipped around them; a piece left under half a second goes, and
    touching windows with the same layout merge."""
    pieces: list[dict[str, Any]] = []
    for window in current:
        parts = [(float(window["start_s"]), float(window["end_s"]))]
        for start, end in spans:
            parts = [
                piece
                for a, b in parts
                for piece in ((a, min(b, start)), (max(a, end), b))
                if piece[1] - piece[0] >= MIN_LAYOUT_S - 1e-9
            ]
        pieces.extend({**window, "start_s": round(a, 3), "end_s": round(b, 3)} for a, b in parts)
    pieces.extend({**new, "start_s": round(a, 3), "end_s": round(b, 3)} for a, b in spans)
    pieces.sort(key=lambda row: row["start_s"])
    merged: list[dict[str, Any]] = []
    for row in pieces:
        last = merged[-1] if merged else None
        if (
            last is not None
            and abs(last["end_s"] - row["start_s"]) < 1e-6
            and last.get("layout") == row.get("layout")
            and last.get("speaker_frame") == row.get("speaker_frame")
        ):
            last["end_s"] = row["end_s"]
        else:
            merged.append(dict(row))
    return merged


# KRI-1658: a lane made of bars. A line-for-line port of `EditorSpeakerBackground+Bars.swift`
# (KRI-1656) on the wire document, so the iPhone editor and chat agree on what a lane of windows,
# `own` gaps and a hidden fill is and how an edit keeps it sound. Both sides answer the cases in
# `tests/fixtures/background_bars.json` (`tests/agents/test_background_bars_parity.py` generates
# it; `BackgroundBarsParityTests` runs the Swift helpers on it). Times are compared exactly as
# the Swift does (same doubles, same epsilon, no rounding), so change both sides together.
BAR_MIN_S = MIN_LAYOUT_S + 0.001
_BAR_EPS = 1e-6
Span = tuple[float, float]


def _merged_spans(spans: list[Span]) -> list[Span]:
    """Sorted, with overlapping and touching spans joined and empty ones dropped."""
    result: list[Span] = []
    for start, end in sorted((s for s in spans if s[1] - s[0] > _BAR_EPS), key=lambda s: s[0]):
        if result and start <= result[-1][1] + _BAR_EPS:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def _subtract_spans(cuts: list[Span], spans: list[Span]) -> list[Span]:
    """``spans`` with every part inside ``cuts`` removed."""
    cuts = _merged_spans(cuts)
    result: list[Span] = []
    for span in spans:
        pieces = [span]
        for cut_start, cut_end in cuts:
            kept: list[Span] = []
            for start, end in pieces:
                if cut_end <= start + _BAR_EPS or cut_start >= end - _BAR_EPS:
                    kept.append((start, end))
                    continue
                if cut_start > start + _BAR_EPS:
                    kept.append((start, cut_start))
                if cut_end < end - _BAR_EPS:
                    kept.append((cut_end, end))
            pieces = kept
        result.extend(pieces)
    return [piece for piece in result if piece[1] - piece[0] > _BAR_EPS]


def _rows(document: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return [row for row in document.get(key) or () if isinstance(row, dict)]


def _span(row: dict[str, Any]) -> Span:
    return (float(row["start_s"]), float(row["end_s"]))


def _window_spans(document: dict[str, Any]) -> list[Span]:
    return [_span(row) for row in _rows(document, "windows")]


def fill_spans(document: dict[str, Any], duration: float) -> list[Span]:
    """Every span of ``0..duration`` no window, ``own`` row or full-screen window covers: where
    the fill itself shows."""
    if duration <= _BAR_EPS:
        return []
    covered = (
        _window_spans(document)
        + [_span(row) for row in _rows(document, "layout_windows") if row.get("layout") == "own"]
        + [_span(row) for row in _rows(document, "full_screen_windows")]
    )
    return _subtract_spans(covered, [(0.0, duration)])


def is_bars_shaped(document: object, duration: float) -> bool:
    """True when the lane is made of bars only: windows (and ``own`` gaps) tile the video, so no
    media fill of any real length shows by itself. A whole-video fill, a chat-made sequence with
    a tail and a colour fill are not."""
    if not isinstance(document, dict) or not document.get("media_id"):
        return False
    if not _rows(document, "windows") and not any(
        row.get("layout") == "own" for row in _rows(document, "layout_windows")
    ):
        return False
    return all(end - start < BAR_MIN_S for start, end in fill_spans(document, duration))


def _set_rows(document: dict[str, Any], key: str, rows: list[dict[str, Any]]) -> None:
    if rows:
        document[key] = rows
    else:
        document.pop(key, None)


def _set_layouts(document: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """Replaces the layout rows: sorted, touching rows of one layout and frame joined, pieces
    under the wire's half second dropped."""
    merged: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: float(r["start_s"])):
        last = merged[-1] if merged else None
        if (
            last is not None
            and abs(float(row["start_s"]) - float(last["end_s"])) <= _BAR_EPS
            and row.get("layout") == last.get("layout")
            and row.get("speaker_frame") == last.get("speaker_frame")
        ):
            last["end_s"] = row["end_s"]
        else:
            merged.append(dict(row))
    _set_rows(
        document,
        "layout_windows",
        [row for row in merged if float(row["end_s"]) - float(row["start_s"]) >= MIN_LAYOUT_S],
    )


def _pieces(row: dict[str, Any], cuts: list[Span]) -> list[dict[str, Any]]:
    return [
        {**row, "start_s": start, "end_s": end}
        for start, end in _subtract_spans(cuts, [_span(row)])
    ]


def cover_with_own(document: dict[str, Any], spans: list[Span], duration: float) -> None:
    """Her own take over ``spans`` (clipped to the edit): every layout row inside them gives way,
    rows outside are kept. A span shorter than a bar is skipped (`_close_slivers` hands it to a
    neighbour)."""
    clipped = [
        (start, end)
        for start, end in ((max(0.0, s), min(duration, e)) for s, e in _merged_spans(spans))
        if end - start >= MIN_LAYOUT_S
    ]
    if not clipped:
        return
    rows = [piece for row in _rows(document, "layout_windows") for piece in _pieces(row, clipped)]
    rows += [{"start_s": start, "end_s": end, "layout": "own"} for start, end in clipped]
    _set_layouts(document, rows)


def uncover_own(document: dict[str, Any], spans: list[Span]) -> None:
    """Takes ``own`` coverage off ``spans`` (rows of any other layout are untouched), so a
    window placed there shows."""
    layouts = _rows(document, "layout_windows")
    if not spans or not any(row.get("layout") == "own" for row in layouts):
        return
    rows: list[dict[str, Any]] = []
    for row in layouts:
        rows.extend(_pieces(row, spans) if row.get("layout") == "own" else [dict(row)])
    _set_layouts(document, rows)


def _close_slivers(document: dict[str, Any], duration: float) -> None:
    """Hands every media-fill gap too short to hold an ``own`` row to the bar next to it: the
    previous window grows to the gap's end, else the next window grows back, else a neighbouring
    ``own`` row does."""
    if duration <= _BAR_EPS or not document.get("media_id"):
        return
    windows = [dict(row) for row in _rows(document, "windows")]
    layouts = [dict(row) for row in _rows(document, "layout_windows")]
    own = [row for row in layouts if row.get("layout") == "own"]
    for start, end in fill_spans(document, duration):
        if end - start >= MIN_LAYOUT_S:
            continue
        before = [row for row in windows if abs(float(row["end_s"]) - start) <= _BAR_EPS]
        after = [row for row in windows if abs(float(row["start_s"]) - end) <= _BAR_EPS]
        own_before = [row for row in own if abs(float(row["end_s"]) - start) <= _BAR_EPS]
        own_after = [row for row in own if abs(float(row["start_s"]) - end) <= _BAR_EPS]
        if before:
            before[-1]["end_s"] = end
        elif after:
            after[0]["start_s"] = start
        elif own_before:
            own_before[0]["end_s"] = end
        elif own_after:
            own_after[0]["start_s"] = start
    _set_rows(document, "windows", windows)
    _set_layouts(document, layouts)


def _keep_fill_behind_windows(document: dict[str, Any]) -> None:
    """Keeps the hidden fill on something a bar still shows: while no window uses the fill's
    media, the first window's media becomes the fill (no extra bytes to pin, nothing shows it)."""
    windows = _rows(document, "windows")
    if not document.get("media_id") or not windows:
        return
    if any(
        row.get("media_id") == document["media_id"] and row.get("kind") == document.get("kind")
        for row in windows
    ):
        return
    first = windows[0]
    document["media_id"], document["kind"] = first["media_id"], first["kind"]
    document["source_start_s"] = first.get("source_start_s", 0.0)
    document.pop("focus", None)


def _clamp_to(document: dict[str, Any], duration: float) -> None:
    """Trims every window and layout row to the edit's end (the Save refuses layout rows past
    it)."""
    if duration <= _BAR_EPS:
        return
    windows: list[dict[str, Any]] = []
    for row in _rows(document, "windows"):
        if float(row["start_s"]) >= duration:
            continue
        copy = {**row, "end_s": min(float(row["end_s"]), duration)}
        if copy["end_s"] - float(copy["start_s"]) >= MIN_LAYOUT_S:
            windows.append(copy)
    _set_rows(document, "windows", windows)
    _set_layouts(
        document,
        [
            {**row, "end_s": min(float(row["end_s"]), duration)}
            for row in _rows(document, "layout_windows")
            if float(row["start_s"]) < duration
        ],
    )


def normalize_bars(document: dict[str, Any], duration: float) -> None:
    """The whole "bars mode" repair, run after every edit: windows are never hidden under
    ``own``, slivers are closed, the hidden fill still has a bar behind it, and nothing runs past
    the edit."""
    _clamp_to(document, duration)
    uncover_own(document, _window_spans(document))
    _close_slivers(document, duration)
    _keep_fill_behind_windows(document)


def remove_bar(document: dict[str, Any], index: int, duration: float) -> dict[str, Any] | None:
    """``document`` without its ``index``-th window (0-based), the freed span showing her own
    take, as the editor's Remove does in bars mode. None when no bar is left to show: the
    background goes, as "None" does in the editor."""
    out = dict(document)
    windows = [dict(row) for row in _rows(document, "windows")]
    freed = _span(windows.pop(index))
    _set_rows(out, "windows", windows)
    cover_with_own(out, [freed], duration)
    normalize_bars(out, duration)
    if not _rows(out, "windows") and all(e - s < BAR_MIN_S for s, e in fill_spans(out, duration)):
        return None
    return out


def retime_bar(
    document: dict[str, Any], index: int, start: float, end: float, duration: float
) -> dict[str, Any]:
    """``document`` with its ``index``-th window (0-based) moved to ``start..end``: the span it
    gave up shows her own take and the span it now covers does not, as a drag does in the editor."""
    out = dict(document)
    windows = [dict(row) for row in _rows(document, "windows")]
    old = _span(windows[index])
    windows[index]["start_s"], windows[index]["end_s"] = start, end
    out["windows"] = windows
    cover_with_own(out, _subtract_spans([(start, end)], [old]), duration)
    normalize_bars(out, duration)
    return out


def _bars_duration(state: Any, working: object) -> float | None:
    """The edit's length when ``working`` is a lane made of bars that chat must keep that way,
    else None. None while the sections gate is closed (only that build draws ``own`` rows), so a
    closed gate leaves every op exactly as it was."""
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        background_duration_s,
        background_sections_open,
    )

    if not isinstance(working, dict) or not background_sections_open(state.job, state.variant):
        return None
    duration = background_duration_s(state.variant)
    if duration < MIN_LAYOUT_S or not is_bars_shaped(shown_lane(state.job, working), duration):
        return None
    return duration


def _check_bar_rows(document: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    if len(_rows(document, "layout_windows")) > MAX_LAYOUT_WINDOWS:
        raise KriaEditorOpError("That's more changes of place than one video can hold")


def _colour_fill_hidden(document: object, duration: float) -> bool:
    """True when the fill is a plain colour that shows nowhere for half a second or more because
    pictures (and her own take between them) cover the video (KRI-1659). `is_bars_shaped` is the
    same question for a photo or video fill; it is a port, so it stays as the editor has it."""
    if not isinstance(document, dict) or not document.get("color") or document.get("media_id"):
        return False
    if not _rows(document, "windows"):
        return False
    return all(end - start < BAR_MIN_S for start, end in fill_spans(document, duration))


def _colour_hidden(state: Any, working: object) -> bool:
    """`_colour_fill_hidden` for the lane as this reply has it; False while the sections gate is
    closed, so a closed gate leaves the colour op exactly as it was."""
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        background_duration_s,
        background_sections_open,
    )

    if not isinstance(working, dict) or not background_sections_open(state.job, state.variant):
        return False
    duration = background_duration_s(state.variant)
    return duration >= MIN_LAYOUT_S and _colour_fill_hidden(working, duration)


def _snapshot_spans(section: dict, key: str, layout: str | None = None) -> list[Span]:
    """The spans of a snapshot ``background`` section's rows (``windows``, ``layout_windows``,
    ``full_screen_windows``), rows without two numbers skipped."""
    spans: list[Span] = []
    for row in section.get(key) or ():
        if not isinstance(row, dict) or (layout is not None and row.get("layout") != layout):
            continue
        start, end = _number(row.get("start_s")), _number(row.get("end_s"))
        if start is not None and end is not None:
            spans.append((start, end))
    return spans


def _snapshot_colour_hidden(section: dict) -> bool:
    """`_colour_fill_hidden` read off the snapshot the parser has (only while the sections gate
    is open: with it closed the section has no ``sections_available``)."""
    current = section.get("current")
    duration = _number(section.get("duration_s")) or 0.0
    if (
        section.get("sections_available") is not True
        or not isinstance(current, dict)
        or current.get("kind") != "color"
        or duration < MIN_LAYOUT_S
    ):
        return False
    return _colour_fill_hidden(
        {
            "color": current.get("color"),
            "windows": [{"start_s": s, "end_s": e} for s, e in _snapshot_spans(section, "windows")],
            "layout_windows": [
                {"start_s": s, "end_s": e, "layout": "own"}
                for s, e in _snapshot_spans(section, "layout_windows", "own")
            ],
            "full_screen_windows": [
                {"start_s": s, "end_s": e}
                for s, e in _snapshot_spans(section, "full_screen_windows")
            ],
        },
        duration,
    )


# KRI-1659: `set_section_layout` on a lane made of bars.
def _editor_gaps_lane(document: dict) -> bool:
    """True when a lane made of bars reads as the editor's: it has a picture and every layout row
    is ``own``, so those rows are the gaps between the pictures, not a place a planner or chat
    put her (the same reading as `_op_set_speaker_frame`). A lane with no picture at all is not
    one (the editor removes the background with its last bar): there chat hid her own fill."""
    return bool(_rows(document, "windows")) and all(
        row.get("layout") == "own" for row in _rows(document, "layout_windows")
    )


def _span_parts(spans: list[Span], windows: list[Span]) -> tuple[list[Span], list[Span]]:
    """``spans`` split by where a picture shows: (the parts a window covers, the parts none
    does), each at least the wire's half second (a shorter piece can hold no layout row)."""
    spans = _merged_spans(spans)
    bare = _subtract_spans(windows, spans)
    shown = _subtract_spans(bare, spans)
    floor = MIN_LAYOUT_S - 1e-9  # as `_merge_layouts`: 0.7 - 0.2 is a hair under a half
    return (
        [part for part in shown if part[1] - part[0] >= floor],
        [part for part in bare if part[1] - part[0] >= floor],
    )


def _asked_spans(op: dict[str, Any], section: dict) -> list[Span]:
    """The stretches a coerced ``set_section_layout`` names, read off the snapshot's section
    list: its parts, its ``start_s..end_s``, else the whole video."""
    if "section_numbers" in op:
        return [
            (float(row["start_s"]), float(row["end_s"]))
            for row in section.get("sections") or ()
            if isinstance(row, dict) and row.get("n") in op["section_numbers"]
        ]
    if "start_s" in op:
        return [(float(op["start_s"]), float(op["end_s"]))]
    return [(0.0, _number(section.get("duration_s")) or 0.0)]


def own_over(document: dict[str, Any], spans: list[Span], duration: float) -> dict[str, Any] | None:
    """``document`` with her own take over ``spans``: the pictures there give way, as a bar the
    editor removes does. A window keeps what it has outside the spans (two pieces when a span
    falls inside it; both keep its ``source_start_s``), and a piece under the wire's half second
    goes to her own take with them. None when no bar is left to show: the background goes."""
    out = dict(document)
    spans = _merged_spans([(max(0.0, start), min(duration, end)) for start, end in spans])
    freed = list(spans)
    windows: list[dict[str, Any]] = []
    for row in _rows(document, "windows"):
        for piece in _subtract_spans(spans, [_span(row)]):
            if piece == _span(row):
                windows.append(dict(row))
            elif piece[1] - piece[0] >= MIN_LAYOUT_S:
                windows.append({**row, "start_s": piece[0], "end_s": piece[1]})
            else:
                freed.append(piece)
    _set_rows(out, "windows", windows)
    cover_with_own(out, freed, duration)
    normalize_bars(out, duration)
    if not _rows(out, "windows") and all(e - s < BAR_MIN_S for s, e in fill_spans(out, duration)):
        return None
    return out


# What `set_section_layout` answers for `small`, `full` or `picture` on a stretch of the editor's
# lane that has no picture, and what it adds when only part of the stretch has one (`say()`
# pairs, so the copy catalog and its German file carry them).
NO_PICTURE_THERE = (
    "There's no photo or video behind you in that part: it shows your own video. Add one there "
    "in the editor's Background tool first, then I can change how you appear over it."
)
NO_PICTURE_THERE_TR = (
    "O bölümde arkanda fotoğraf ya da video yok: kendi videon görünüyor. Önce düzenleyicideki "
    "Arka Plan aracında oraya bir tane ekle, sonra onun önünde nasıl görüneceğini "
    "değiştirebilirim."
)
ONLY_WHERE_A_PICTURE_IS = "Where no photo or video is behind you, I left your own video as it is."
ONLY_WHERE_A_PICTURE_IS_TR = (
    "Arkanda fotoğraf ya da video olmayan yerlerde kendi videonu olduğu gibi bıraktım."
)

# What `set_background_color` asks on a lane made of bars (a `say()` pair, so the copy catalog
# and its German file carry it).
FILL_HIDDEN_QUESTION = (
    "Your backgrounds are photos and videos placed on parts of the video, so a plain colour "
    "has nowhere to show yet. Should the colour replace all of them for the whole video? For "
    "just one part, pick the colour in the editor's Background tool at that spot."
)
FILL_HIDDEN_QUESTION_TR = (
    "Arka planların videonun bölümlerine yerleştirilmiş fotoğraf ve videolar, bu yüzden düz "
    "bir rengin görüneceği bir yer yok. Renk hepsinin yerine, tüm video boyunca mı gelsin? "
    "Yalnızca bir bölüm için rengi düzenleyicideki Arka Plan aracında o noktada seç."
)


def _fill_and_kinds(working: object, ids: list[str], kinds: list[str]) -> dict[str, Any]:
    """The fill a rebuilt document keeps: the colour or picture now behind her, else the first
    picture named."""
    if isinstance(working, dict) and working.get("color"):
        return {"kind": "color", "color": working["color"]}
    if isinstance(working, dict) and working.get("media_id"):
        fill = {
            "media_id": working["media_id"],
            "kind": working["kind"],
            "source_start_s": working.get("source_start_s", 0.0),
        }
        if working.get("focus"):
            fill["focus"] = dict(working["focus"])
        return fill
    return {"media_id": ids[0], "kind": kinds[0], "source_start_s": 0.0}


def _op_arrange_sections(state: Any, op: dict[str, Any]) -> None:
    from app.pipeline.talking_sections import arrange_layouts  # noqa: PLC0415
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_current,
        speaker_sections_for,
    )

    working = _working_document(state)
    ids: list[str] = list(op.get("asset_ids") or ())
    kinds: list[str] = list(op.get("kinds") or ())
    if not ids and isinstance(working, dict):
        # The pictures already behind her, in the order they show (each once).
        for window in working.get("windows") or ():
            if isinstance(window, dict) and window.get("media_id") not in ids:
                ids.append(window["media_id"])
                kinds.append(window.get("kind", "image"))
        if not ids and working.get("media_id"):
            ids, kinds = [working["media_id"]], [working.get("kind", "image")]
    if not ids:
        raise KriaEditorOpError(
            "Add photos or videos from the Visuals tab first, then I can lay them over the parts"
        )
    sections = speaker_sections_for(state.variant)
    arranged = arrange_layouts(sections, ids)
    if not arranged:
        raise KriaEditorOpError("This video is too short to change where you are part by part")
    kind_of = dict(zip(ids, kinds, strict=False))
    known_focus = _focus_by_media(working)
    document: dict[str, Any] = _fill_and_kinds(working, ids, kinds)
    windows = [
        {
            "media_id": row.media_id,
            "kind": kind_of.get(row.media_id, "image"),
            "source_start_s": 0.0,
            "start_s": row.start_s,
            "end_s": row.end_s,
            **({"focus": dict(known_focus[row.media_id])} if row.media_id in known_focus else {}),
        }
        for row in arranged
        if row.media_id is not None
    ]
    if windows:
        document["windows"] = windows
    document["layout_windows"] = [
        _layout_row(row.start_s, row.end_s, row.layout, row.preset) for row in arranged
    ]
    if isinstance(working, dict) and working.get("full_screen_windows"):
        document["full_screen_windows"] = [dict(span) for span in working["full_screen_windows"]]
    if document == background_current(state.job, state.variant):
        raise KriaEditorOpError("That's already how you're laid out")
    state.speaker_background = document
    state.changed.add("speaker_background")
    shown = sum(1 for row in arranged if row.layout != "own")
    state.summary = (
        f"Laid {len(windows)} picture{'s' if len(windows) != 1 else ''} over the parts of your "
        f"video: you're full screen at the start and the end, and {shown} "
        f"part{'s' if shown != 1 else ''} in between show the picture"
    )


def _op_set_section_layout(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_current,
        background_duration_s,
        speaker_sections_for,
    )
    from app.services.phone_background_sequence import MAX_WINDOWS  # noqa: PLC0415

    working = _working_document(state)
    layout = op["speaker_layout"]
    if layout != "own" and not (
        isinstance(working, dict) and (working.get("media_id") or working.get("color"))
    ):
        raise KriaEditorOpError("Put a photo or video behind you first")
    duration = background_duration_s(state.variant)
    if "section_numbers" in op:
        sections = speaker_sections_for(state.variant)
        chosen = [s for s in sections if s.index in op["section_numbers"]]
        if len(chosen) != len(op["section_numbers"]):
            raise KriaEditorOpError("I couldn't find that part of the video")
        spans = [(s.start_s, s.end_s) for s in chosen]
        where = "in that part" if len(spans) == 1 else "in those parts"
    elif "start_s" in op:
        spans = [(float(op["start_s"]), float(op["end_s"]))]
        where = f"from {op['start_s']:g}s to {op['end_s']:g}s"
    else:
        if duration < MIN_LAYOUT_S:
            raise KriaEditorOpError("I can't tell how long this video is")
        spans = [(0.0, duration)]
        where = "for the whole video"
    # Touching spans (neighbouring sections) are one.
    joined: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1] + 1e-6:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    bars_duration = _bars_duration(state, working)
    if bars_duration is not None and layout == "own" and _rows(working, "windows"):
        # KRI-1659: on a lane made of bars her own take replaces the pictures on that stretch
        # (a window left under an `own` row is invisible, and the editor's next bar edit would
        # uncover it); with no picture left the background goes, as removing the last bar does.
        document = own_over(working, [(round(a, 3), round(b, 3)) for a, b in joined], bars_duration)
        if document is None:
            _clear_background(state)
            state.summary = f"Put you full screen {where}, so nothing is behind you now"
            return
        if len(_rows(document, "windows")) > MAX_WINDOWS:
            raise KriaEditorOpError("That would cut your pictures into more pieces than fit")
        _check_bar_rows(document)
        if document == background_current(state.job, state.variant):
            raise KriaEditorOpError("You're already like that there")
        state.speaker_background = document
        state.changed.add("speaker_background")
        state.summary = f"Put you full screen {where}"
        return
    partly = False
    if bars_duration is not None and layout != "own":
        # KRI-1659: on a lane made of bars a stretch with no picture is her own video on purpose
        # and the hidden fill is not a picture to draw her over, so the layout goes only where a
        # picture shows and every gap keeps her own footage (a gap the creator trimmed in the
        # editor survives "small for the whole video"). An ask that names ONLY stretches with no
        # picture is refused in words on a lane whose layout rows are all the editor's gaps; on a
        # lane laid out per part it keeps KRI-1558's rule (the fill shows behind her).
        shown, _ = _span_parts(joined, _window_spans(working))
        if shown:
            joined, partly = shown, shown != joined
        elif _editor_gaps_lane(working):
            raise KriaEditorOpError(NO_PICTURE_THERE)
    new = _layout_row(0.0, 0.0, layout, op.get("preset"))
    new = {k: v for k, v in new.items() if k not in ("start_s", "end_s")}
    current = _copy_layouts(working.get("layout_windows")) if isinstance(working, dict) else []
    merged = _merge_layouts(current, joined, new)
    if len(merged) > MAX_LAYOUT_WINDOWS:
        raise KriaEditorOpError("That's more changes of place than one video can hold")
    document: dict[str, Any] = dict(working) if isinstance(working, dict) else {}
    if not document:
        raise KriaEditorOpError("Put a photo or video behind you first")
    document["layout_windows"] = merged
    if document == background_current(state.job, state.variant):
        raise KriaEditorOpError("You're already like that there")
    state.speaker_background = document
    state.changed.add("speaker_background")
    state.summary = {
        "own": "Put you full screen",
        "full": "Put you big over the picture",
        "small": "Made you small in the corner",
        "picture": "Showed the picture alone",
    }[layout] + f" {where}"
    if partly:
        state.summary += ", where a photo or video is behind you"


def _op_remove_background_window(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    working = _working_document(state)
    windows = list(working.get("windows") or ()) if isinstance(working, dict) else []
    index = int(op["window_index"])
    if not 1 <= index <= len(windows):
        raise KriaEditorOpError("I couldn't find that picture")
    bars_duration = _bars_duration(state, working)
    if bars_duration is not None:
        # KRI-1658: the span the picture gave up shows her own take (even over a planner row
        # inside it), never the hidden fill; with no picture left the background goes.
        document = remove_bar(working, index - 1, bars_duration)
        if document is None:
            _clear_background(state)
            state.summary = "Took the last picture away, so nothing is behind you now"
            return
        _check_bar_rows(document)
        state.speaker_background = document
        state.changed.add("speaker_background")
        state.summary = "Took that picture away"
        return
    document = dict(working)
    rest = [dict(window) for i, window in enumerate(windows, start=1) if i != index]
    if rest:
        document["windows"] = rest
    else:
        document.pop("windows", None)
    state.speaker_background = document
    state.changed.add("speaker_background")
    state.summary = "Took that picture away"


def _op_retime_background_window(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        background_duration_s,
    )

    working = _working_document(state)
    windows = [dict(w) for w in (working.get("windows") or ())] if isinstance(working, dict) else []
    index = int(op["window_index"])
    if not 1 <= index <= len(windows):
        raise KriaEditorOpError("I couldn't find that picture")
    window = windows[index - 1]
    start = float(op.get("start_s", window["start_s"]))
    end = float(op.get("end_s", window["end_s"]))
    duration = background_duration_s(state.variant)
    if duration > 0:
        end = min(end, duration)
    if end - start < MIN_LAYOUT_S:
        raise KriaEditorOpError("A picture needs to show for at least half a second")
    before = windows[index - 2] if index >= 2 else None
    after = windows[index] if index < len(windows) else None
    if (before is not None and start < float(before["end_s"]) - 1e-6) or (
        after is not None and end > float(after["start_s"]) + 1e-6
    ):
        raise KriaEditorOpError("That would run over the next picture; move or remove it first")
    if abs(start - float(window["start_s"])) < 1e-6 and abs(end - float(window["end_s"])) < 1e-6:
        raise KriaEditorOpError("That picture already shows then")
    bars_duration = _bars_duration(state, working)
    if bars_duration is not None:
        # KRI-1658: the span the picture gave up shows her own take and the span it now covers
        # does not; a gap too short to show her is taken back by the picture next to it.
        document = retime_bar(working, index - 1, round(start, 3), round(end, 3), bars_duration)
        _check_bar_rows(document)
        if document == working:
            raise KriaEditorOpError(
                "That would leave a gap shorter than half a second, which can't show your own "
                "video. Move it by at least half a second, or right up to the next picture"
            )
        moved = document["windows"][index - 1]
        start, end = float(moved["start_s"]), float(moved["end_s"])
    else:
        window["start_s"], window["end_s"] = round(start, 3), round(end, 3)
        document = dict(working)
        document["windows"] = windows
    state.speaker_background = document
    state.changed.add("speaker_background")
    state.summary = f"Moved that picture to {start:g}s-{end:g}s"


def register_handlers() -> None:
    from app.services import kria_editor_ops  # noqa: PLC0415

    kria_editor_ops.register_handler("set_background", _op_set_background)
    kria_editor_ops.register_handler("set_background_color", _op_set_background_color)
    kria_editor_ops.register_handler("remove_background", _op_remove_background)
    kria_editor_ops.register_handler("remove_full_screen_opening", _op_remove_full_screen_opening)
    kria_editor_ops.register_handler("set_background_sequence", _op_set_background_sequence)
    kria_editor_ops.register_handler("set_background_focus", _op_set_background_focus)
    kria_editor_ops.register_handler("set_speaker_frame", _op_set_speaker_frame)
    kria_editor_ops.register_handler("clear_speaker_frame", _op_clear_speaker_frame)
    kria_editor_ops.register_handler("arrange_sections", _op_arrange_sections)
    kria_editor_ops.register_handler("set_section_layout", _op_set_section_layout)
    kria_editor_ops.register_handler("remove_background_window", _op_remove_background_window)
    kria_editor_ops.register_handler("retime_background_window", _op_retime_background_window)
