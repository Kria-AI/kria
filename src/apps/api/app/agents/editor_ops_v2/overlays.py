"""Editor ops v2, overlay lane (KRI-661): picture cards on a phone Talking edit.

A Talking edit shows the creator's photos and videos either ON TOP of the speaker
(a small card) or FULL SCREEN (a cutaway). Chat could not change either: the
family was never offered for a phone edit and no handler compiled the legacy
``patch_overlay`` / ``remove_overlay`` ops. This lane adds:

* ``set_overlay_display``: one op that flips every card (or every photo, every
  video, or one card) between ``pip`` and ``fullscreen`` -- "put all my photos on
  top" must not cost thirty ``patch_overlay`` ops.
* compile handlers for ``add_overlay``, ``patch_overlay`` and ``remove_overlay``.
  ``add_overlay`` places one accepted generated image (KRI-1253) or one generated scene, always
  full screen (KRI-1706): the snapshot's ``overlays.asset_pool`` lists only those, and the
  card's path comes from the server's rows (``state.pool_assets``), never from the model.
* ``replace_overlay_media`` (KRI-1713), compile-only: one card shows another pool asset in the
  same window. A changed scene and its Undo use it (``scene_placement.replace``).

Cards are addressed by ``overlay_index`` into ``snapshot.overlays.cards``. The Save
(`phone_subtitled_editor._overlays_from_sections`) is the authority on what a card
may become; the handlers here only keep the draft honest (valid ranges, and the Save's
own full-screen rule, `overlay_apply.validate_fullscreen_constraints`: nothing shares
a moment with a full-screen card) so a bad ask fails as a plain sentence in chat
instead of a 422 on Save.

Do not import app.agents.edit_copilot / app.services.kria_editor_ops at module top
level (circular); import lazily inside functions.
"""

from __future__ import annotations

import math
import uuid
from typing import Any

from pydantic import ValidationError

from app.agents._schemas.visual_editor import VisualEditorStyle
from app.agents.editor_ops_v2 import OpSpec
from app.kria.clip_tilt import wrap_degrees
from app.kria.reply_language import say
from app.pipeline.phone_scene_segments import is_segment_row

DISPLAY_MODES = ("pip", "fullscreen")
KINDS = ("image", "video", "all")
# Where a card lands when it leaves full screen: the upper-right corner, clear of the
# caption band and of a centred face (the same default the card matcher starts from).
PIP_DEFAULT_GEOMETRY = {"x_frac": 0.74, "y_frac": 0.22, "scale": 0.36}
POSITION_PRESETS = {"top": 0.18, "center": 0.5, "bottom": 0.82}
PATCHABLE = ("start_s", "end_s", "x_frac", "y_frac", "scale", "display_mode")
# KRI-1141: a card's tilt, clockwise on screen like `patch_slots.tilt`. `rotation_deg` replaces the
# card's angle, `rotation_delta_deg` adds to it. Both are patch_overlay keys only while the snapshot
# opens `overlays.tilt`; they are stored as the card's `editor_style.rotation_deg`.
TILT_KEYS = ("rotation_deg", "rotation_delta_deg")
TILT_MAX_TURN_DEG = 360.0


def tilt_open(snapshot: object) -> bool:
    """Does this snapshot offer to tilt a picture card (`overlays.tilt`)?"""
    overlays = snapshot.get("overlays") if isinstance(snapshot, dict) else None
    return isinstance(overlays, dict) and overlays.get("tilt") is True


def coerce_tilt_keys(patch: dict, state: Any) -> dict | None:
    """The cleaned tilt keys of a `patch_overlay` patch, ``{}`` when it has none, None if invalid.

    An absolute angle is wrapped into -180..180 here; a relative one is added to the card's own
    angle when the op is applied. Either may be up to a full turn either way.
    """
    if "rotation_deg" in patch and "rotation_delta_deg" in patch:
        state.invalid_value(_tilt_shape_note())
        return None
    clean: dict[str, float] = {}
    for key in TILT_KEYS:
        if key not in patch:
            continue
        value = patch[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or abs(value) > TILT_MAX_TURN_DEG
        ):
            state.invalid_value(
                say(
                    en="A tilt needs an angle in degrees, up to a full turn to the left or right.",
                    tr="Eğim için en fazla tam bir tur sola veya sağa olacak şekilde derece "
                    "cinsinden bir açı gerekiyor.",
                )
            )
            return None
        clean[key] = wrap_degrees(float(value)) if key == "rotation_deg" else float(value)
    return clean


def _tilt_shape_note() -> str:
    return say(
        en="A tilt is one angle: either the angle to set or the degrees to add, not both.",
        tr="Eğim tek bir açıdır: ya ayarlanacak açı ya da eklenecek derece, ikisi birden değil.",
    )


def card_rotation(card: dict[str, Any]) -> float:
    style = card.get("editor_style")
    value = style.get("rotation_deg") if isinstance(style, dict) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _set_card_rotation(card: dict[str, Any], degrees: float) -> None:
    """Store ``degrees`` as the card's angle and keep the rest of its style (the KRI-1264 zoom and
    animation). An upright, plain card carries no style, like an untouched card."""
    try:
        style = VisualEditorStyle.model_validate(card.get("editor_style") or {})
    except ValidationError:
        style = VisualEditorStyle()
    style = style.model_copy(update={"rotation_deg": degrees})
    if style == VisualEditorStyle():
        card.pop("editor_style", None)
        return
    card["editor_style"] = style.model_dump()


def _coerce_set_overlay_display(
    name: str, payload: dict, snapshot: dict, state: Any
) -> dict | None:
    out = {"op": name}
    if payload.get("display_mode") not in DISPLAY_MODES:
        state.invalid_value()
        return None
    out["display_mode"] = payload["display_mode"]
    if "overlay_index" in payload:
        out["overlay_index"] = payload["overlay_index"]
    kind = payload.get("kind", "all")
    if kind not in KINDS:
        state.invalid_value()
        return None
    out["kind"] = kind
    return out


SPECS: list[OpSpec] = [
    OpSpec(
        name="set_overlay_display",
        required=frozenset({"display_mode"}),
        fields=frozenset({"display_mode", "kind", "overlay_index"}),
        family=frozenset({"overlay", "overlays", "media"}),
        coerce=_coerce_set_overlay_display,
    ),
]


def _placeholder_geometry(card: dict[str, Any]) -> bool:
    """A full-screen card carries stand-in geometry (centred over the speaker)."""
    return all(
        abs(float(card.get(key, default)) - default) < 1e-6
        for key, default in (("x_frac", 0.5), ("y_frac", 0.4), ("scale", 0.35))
    )


def _fullscreen_allowed() -> bool:
    from app.config import settings  # noqa: PLC0415

    return bool(getattr(settings, "phone_subtitled_fullscreen_overlays_enabled", True))


def _check_fullscreen(state: Any, touched: list[dict[str, Any]]) -> None:
    """Refuse, in plain words, a card the render would drop or the Save would refuse.

    A full-screen card this op touched needs `_MIN_FULLSCREEN_S` inside the video (the phone's
    `_compile_fullscreen_track` silently skips a shorter window). Then the Save's own rule, the
    one function the Save calls (`overlay_apply.validate_fullscreen_constraints`, KRI-1731): no
    card may share a moment with a full-screen card, whether that card is full screen or on top
    of the video. Only the cards this op touched can raise, so an edit that already carried a
    refused pair is never refused for something the creator did not change.
    """
    from app.pipeline.phone_subtitled_plan import _MIN_FULLSCREEN_S  # noqa: PLC0415
    from app.routes.generative_jobs import visual_block_variant_duration  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415
    from app.services.overlay_apply import validate_fullscreen_constraints  # noqa: PLC0415

    total = visual_block_variant_duration(state.variant) or 0.0
    for card in touched:
        if card.get("display_mode") != "fullscreen":
            continue
        start = max(float(card.get("start_s") or 0.0), 0.0)
        end = float(card.get("end_s") or 0.0)
        if (min(end, total) if total > 0 else end) - start < _MIN_FULLSCREEN_S:
            raise KriaEditorOpError(
                "A full-screen picture needs at least a third of a second on screen, "
                "inside the video -- lengthen it or keep it on top of the video"
            )
    try:
        validate_fullscreen_constraints(state.media_overlays, state.variant, touched=touched)
    except ValueError as exc:
        raise KriaEditorOpError(str(exc)) from None


def _to_pip(card: dict[str, Any]) -> None:
    card["display_mode"] = "pip"
    # Only a stand-in position is replaced: a card the creator placed keeps its place and size.
    if _placeholder_geometry(card):
        card.update(PIP_DEFAULT_GEOMETRY)


def _to_fullscreen(card: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    if not _fullscreen_allowed():
        raise KriaEditorOpError("Full-screen pictures are turned off right now")
    card["display_mode"] = "fullscreen"
    # A full-screen cutaway has nothing to turn about, and Save refuses its angle.
    card.pop("editor_style", None)


def _op_set_overlay_display(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError, _require_index  # noqa: PLC0415

    mode = op.get("display_mode")
    if mode not in DISPLAY_MODES:
        raise KriaEditorOpError("Overlay display must be on top or full screen")
    if op.get("overlay_index") is not None:
        index = _require_index(state.media_overlays, op.get("overlay_index"), "Overlay")
        targets = [_card_not_segment(state.media_overlays[index])]
        if mode == "pip":
            _not_a_scene_on_top(targets[0])
    else:
        kind = op.get("kind", "all")
        targets = [
            card
            for card in state.media_overlays
            if (kind == "all" or (card.get("kind") == "video") == (kind == "video"))
            and not is_segment_row(card)
            # "Put my videos on top" moves her pictures; a scene stays full screen (KRI-1727).
            and not (mode == "pip" and _is_scene_card(card))
        ]
    if not targets:
        raise KriaEditorOpError("There are no pictures to change")
    touched: list[dict[str, Any]] = []
    for card in targets:
        if (card.get("display_mode") or "pip") == mode:
            continue
        _to_pip(card) if mode == "pip" else _to_fullscreen(card)
        touched.append(card)
    if not touched:
        raise KriaEditorOpError("Those pictures already show that way")
    _check_fullscreen(state, touched)
    state.changed.add("media_overlays")


def _op_add_overlay(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    asset = state.pool_assets.get(str(op.get("asset_id")))
    if asset is None:
        raise KriaEditorOpError(
            "That picture isn't ready to place -- accept it in the editor first"
        )
    start, end = float(op["start_s"]), float(op["end_s"])
    if end <= start:
        raise KriaEditorOpError("A picture needs to stay on screen for some time")
    if asset.kind == "scene":
        _add_scene(state, op, asset, start, end)
        return
    path = asset.gcs_path
    mode = op.get("display_mode") or "pip"
    if mode not in DISPLAY_MODES:
        raise KriaEditorOpError("Overlay display must be on top or full screen")
    preset = POSITION_PRESETS.get(str(op.get("position")))
    base = (
        PIP_DEFAULT_GEOMETRY
        if preset is None
        else {**PIP_DEFAULT_GEOMETRY, "x_frac": 0.5, "y_frac": preset}
    )
    geometry = {
        key: float(op[key]) if op.get(key) is not None else base[key]
        for key in PIP_DEFAULT_GEOMETRY
    }
    card: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "kind": "image",
        "src_gcs_path": path,
        "display_mode": "pip",
        "position": "custom",
        "start_s": start,
        "end_s": end,
        "z": max((int(row.get("z") or 0) for row in state.media_overlays), default=-1) + 1,
        **geometry,
    }
    if op.get("effect_bundle_id"):
        card["effect_group_id"] = op["effect_bundle_id"]
    if mode == "fullscreen":
        _to_fullscreen(card)
    state.media_overlays.append(card)
    _check_fullscreen(state, [card])
    state.changed.add("media_overlays")


def _add_scene(state: Any, op: dict[str, Any], asset: Any, start: float, end: float) -> None:
    """A generated scene (KRI-1706) covers the speaker full screen while her voice runs on.

    A scene is drawn for the whole 1080x1920 frame, so it has no place on top of the video.
    The card's window is what the render shows (`_compile_fullscreen_track` never holds a last
    frame): a passage shorter than the scene cuts the scene at the passage's end, and a longer
    passage gets the speaker back when the scene ends.
    """
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    if (op.get("display_mode") or "fullscreen") != "fullscreen":
        raise KriaEditorOpError("A scene always plays full screen -- it can't sit on top")
    if asset.duration_s:
        end = min(end, start + asset.duration_s)
    card: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "kind": "video",
        "clip_trim_start_s": 0.0,
        "src_gcs_path": asset.gcs_path,
        "position": "custom",
        "start_s": start,
        "end_s": end,
        "z": max((int(row.get("z") or 0) for row in state.media_overlays), default=-1) + 1,
        "x_frac": 0.5,
        "y_frac": 0.4,
        "scale": 0.35,
    }
    _to_fullscreen(card)
    state.media_overlays.append(card)
    _check_fullscreen(state, [card])
    state.changed.add("media_overlays")


def _op_patch_overlay(state: Any, op: dict[str, Any]) -> None:
    from app.services.kria_editor_ops import KriaEditorOpError, _require_index  # noqa: PLC0415

    index = _require_index(state.media_overlays, op.get("overlay_index"), "Overlay")
    card = _card_not_segment(state.media_overlays[index])
    raw = op.get("patch") if isinstance(op.get("patch"), dict) else {}
    patch = {k: v for k, v in raw.items() if k in PATCHABLE}
    tilt = {k: raw[k] for k in TILT_KEYS if k in raw}
    if not patch and not tilt:
        raise KriaEditorOpError("No portable picture field was supplied")
    start = float(patch.get("start_s", card.get("start_s") or 0.0))
    end = float(patch.get("end_s", card.get("end_s") or 0.0))
    if end <= start:
        raise KriaEditorOpError("A picture needs to stay on screen for some time")
    asked = patch.pop("display_mode", None)
    if asked == "pip":
        _not_a_scene_on_top(card)
    target = asked or (card.get("display_mode") or "pip")
    geometry = {k: patch[k] for k in ("x_frac", "y_frac", "scale") if k in patch}
    if target == "fullscreen" and geometry and set(patch) <= set(geometry):
        raise KriaEditorOpError(
            "A full-screen picture has no position -- put it on top of the video first"
        )
    was_fullscreen = (card.get("display_mode") or "pip") == "fullscreen"
    if tilt and target == "fullscreen":
        raise KriaEditorOpError(
            "A full-screen picture can't be tilted -- put it on top of the video first"
        )
    if target == "pip" and was_fullscreen:
        card.update(geometry)
        _to_pip(card)
    elif target == "fullscreen" and not was_fullscreen:
        _to_fullscreen(card)
    card.update({k: v for k, v in patch.items() if target == "pip" or k in ("start_s", "end_s")})
    if tilt:
        current = card_rotation(card)
        if "rotation_delta_deg" in tilt:
            turned = wrap_degrees(current + tilt["rotation_delta_deg"])
        else:
            turned = wrap_degrees(tilt["rotation_deg"])
        if turned == current:
            raise KriaEditorOpError("That picture is already tilted that way")
        _set_card_rotation(card, turned)
    _check_fullscreen(state, [card])
    state.changed.add("media_overlays")


def _op_replace_overlay_media(state: Any, op: dict[str, Any]) -> None:
    """One card shows another pool asset (KRI-1713: a changed scene, or Undo back to the
    earlier one). The card keeps its id, window, layer and display, so a placement found by
    card id stays found; a scene shorter than the window gives the speaker back at its end."""
    from app.services.kria_editor_ops import KriaEditorOpError, _require_index  # noqa: PLC0415

    index = _require_index(state.media_overlays, op.get("overlay_index"), "Overlay")
    card = _card_not_segment(state.media_overlays[index])
    asset = state.pool_assets.get(str(op.get("asset_id")))
    if asset is None:
        raise KriaEditorOpError(
            "That picture isn't ready to place -- accept it in the editor first"
        )
    if card.get("src_gcs_path") == asset.gcs_path:
        raise KriaEditorOpError("That card already shows it")
    if asset.kind == "scene":
        if (card.get("display_mode") or "pip") != "fullscreen":
            raise KriaEditorOpError("A scene always plays full screen -- it can't sit on top")
        card.update(kind="video", src_gcs_path=asset.gcs_path, clip_trim_start_s=0.0)
    else:
        card.update(kind="image", src_gcs_path=asset.gcs_path)
        card.pop("clip_trim_start_s", None)
    _check_fullscreen(state, [card])
    state.changed.add("media_overlays")


def _is_scene_card(card: dict[str, Any]) -> bool:
    from app.services.generated_scenes import is_scene_video_path  # noqa: PLC0415

    return is_scene_video_path(card.get("src_gcs_path"))


def _not_a_scene_on_top(card: dict[str, Any]) -> None:
    """A placed scene card stays full screen: it is drawn for the whole frame (KRI-1727), the
    same rule ``add_overlay`` and ``replace_overlay_media`` hold when it is placed."""
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    if _is_scene_card(card):
        raise KriaEditorOpError("A scene always plays full screen -- it can't sit on top")


def _card_not_segment(card: dict[str, Any]) -> dict[str, Any]:
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    if is_segment_row(card):
        raise KriaEditorOpError(
            "That scene plays as its own part of the video -- it can be taken out, not moved"
        )
    return card


def _op_remove_overlay(state: Any, op: dict[str, Any]) -> None:
    from app.agents.editor_ops_v2.scene_segments import remove_segment  # noqa: PLC0415
    from app.services.kria_editor_ops import _require_index  # noqa: PLC0415

    index = _require_index(state.media_overlays, op.get("overlay_index"), "Overlay")
    if is_segment_row(state.media_overlays[index]):
        remove_segment(state, state.media_overlays[index])
        return
    state.media_overlays.pop(index)
    state.changed.add("media_overlays")


def register_handlers() -> None:
    from app.services import kria_editor_ops  # noqa: PLC0415

    kria_editor_ops.register_handler("set_overlay_display", _op_set_overlay_display)
    kria_editor_ops.register_handler("add_overlay", _op_add_overlay)
    kria_editor_ops.register_handler("patch_overlay", _op_patch_overlay)
    kria_editor_ops.register_handler("remove_overlay", _op_remove_overlay)
    # Compile-only, so it has no spec: chat asks for a change with `change_scene`
    # (`app.kria.scene_chat`), and the change writes this swap once its new scene is ready.
    kria_editor_ops.register_handler("replace_overlay_media", _op_replace_overlay_media)
