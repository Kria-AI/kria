"""One part of a generated moment, changed on its own (KRI-1819).

`fields` is the one table of what may change on a layer. The phone's inspector is drawn from it,
and `patch_child` refuses whatever it does not call local, so a change is never dropped in silence.
`patch_child` is a compile handler: the phone's route and chat both send
``{"op": "patch_group_child", "group_id", "child_id", "patch"}`` through `compile_editor_ops`.

It writes the layer's own row, never its neighbours', and the record only for what no row can hold.
Nothing here reads the database or can reach the provider. docs/pipelines/video-groups.md,
"Changing one part".
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from app.config import settings
from app.kria.reply_language import say
from app.schemas.effect_group import EffectGroup, without_addresses
from app.services import effect_groups
from app.services.effect_groups import Group, Rows
from app.services.kria_editor_ops import KriaEditorOpError

OP = "patch_group_child"
LOCAL, NEW_TAKE, UNAVAILABLE = "local", "new_take", "unavailable"
GRADE = ("brightness", "contrast", "saturation", "warmth")
ON_SCREEN = ("x_frac", "y_frac", "scale")
# Saved and undone with the moment, but not drawn, so the video would not change. `_drawn` has the
# lanes that do draw one.
NOT_DRAWN = frozenset({"framing", *GRADE})
FIELDS = (
    "image",
    "framing",
    "visible",
    "text",
    "texts",
    *ON_SCREEN,
    "size_px",
    "color",
    "font_family",
    "start_s",
    "end_s",
    "at_s",
    "gain",
    *GRADE,
)
_TEXT_RANGES = {"x_frac": (0.0, 1.0), "y_frac": (0.0, 1.0), "size_px": (8.0, 1000.0)}
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_MAX_TEXT = 500
_EPS = 0.05


class ChildRefused(KriaEditorOpError):
    """``code`` is stable for the phone. ``fields`` are the ones that stood in the way."""

    def __init__(self, code: str, fields: tuple[str, ...] = ()) -> None:
        self.code, self.fields = code, fields
        super().__init__(refusal(code))


def refusal(code: str) -> str:
    return {
        "effect_groups_disabled": lambda: say(
            en="These moments cannot be changed right now.",
            tr="Bu anlar şu anda değiştirilemiyor.",
        ),
        "effect_group_missing": lambda: say(
            en="This moment is no longer in the video.",
            tr="Bu an artık videoda yok.",
        ),
        "effect_group_version": lambda: say(
            en="Update Kria to change this moment.",
            tr="Bu anı değiştirmek için Kria'yı güncelle.",
        ),
        "effect_group_child_missing": lambda: say(
            en="This part of the moment is gone.",
            tr="Anın bu parçası artık yok.",
        ),
        "effect_group_field_unavailable": lambda: say(
            en="This part of the moment cannot be changed that way.",
            tr="Anın bu parçası bu şekilde değiştirilemiyor.",
        ),
        "effect_group_not_drawn": lambda: say(
            en="Kria can't change the framing or the colours of a moment yet. Nothing was changed.",
            tr="Kria bir anın kadrajını veya renklerini henüz değiştiremiyor. "
            "Hiçbir şey değişmedi.",
        ),
        "effect_group_value_invalid": lambda: say(
            en="That value does not work for this part of the moment.",
            tr="Bu değer anın bu parçası için uygun değil.",
        ),
        "effect_group_needs_new_take": lambda: say(
            en="That needs a new version of the picture. Open the moment and tap New version to "
            "see it before anything is made. Nothing was changed.",
            tr="Bunun için görselin yeni bir sürümü gerekiyor. Anı aç ve Yeni sürüm'e dokun. "
            "Sen onaylamadan hiçbir şey hazırlanmaz. Hiçbir şey değişmedi.",
        ),
        "effect_group_child_changed": lambda: say(
            en="This part of the moment changed since you opened it. Check it, then try again.",
            tr="Anın bu parçası sen açtıktan sonra değişti. Kontrol edip yeniden dene.",
        ),
        "effect_group_revision_unknown": lambda: say(
            en="The edit has changed. Open the moment again.",
            tr="Video değişti. Anı yeniden aç.",
        ),
        "effect_group_video_changed": lambda: say(
            en="The edit has changed. Open the moment again.",
            tr="Video değişti. Anı yeniden aç.",
        ),
        "effect_group_nothing_to_undo": lambda: say(
            en="This moment has no change to undo.",
            tr="Bu anda geri alınacak bir değişiklik yok.",
        ),
        "effect_group_video_retimed": lambda: say(
            en="The video's cuts changed after that, so this moment cannot be put back on its "
            "own. Use Undo in the editor.",
            tr="Videonun kesimleri o zamandan sonra değişti, bu yüzden an tek başına geri "
            "alınamıyor. Editördeki Geri Al'ı kullan.",
        ),
        "too_many_takes": lambda: say(
            en="This moment has too many versions. Reject one, then try again.",
            tr="Bu anın çok fazla sürümü var. Birini reddedip yeniden dene.",
        ),
        "take_is_active": lambda: say(
            en="This version is in the video. Pick another one first.",
            tr="Bu sürüm videoda. Önce başka bir sürüm seç.",
        ),
        "picture_unsupported": lambda: say(
            en="This picture is a part of the video itself, so it cannot be swapped here.",
            tr="Bu görsel videonun kendi parçası, bu yüzden burada değiştirilemiyor.",
        ),
        "take_unavailable": lambda: say(
            en="This version cannot be used. Pick or make another one.",
            tr="Bu sürüm kullanılamıyor. Başka bir sürüm seç ya da yenisini yap.",
        ),
    }[code]()


# ── What may change ─────────────────────────────────────────────────────────────


def fields(group: Group, child: dict[str, Any], rows: Rows) -> dict[str, dict[str, Any]]:
    """Every field there is, for one layer: its value and whether changing it is free (``local``)
    or needs a paid ``new_take``, or why it is ``unavailable``."""
    told = _fields(group, child, rows)
    stored = {"framing": child.get("framing"), **(child.get("grade") or {})}
    for field in NOT_DRAWN - _drawn(child):
        if told[field].get("reason") != "not_this_layer":
            told[field] = {**_closed("not_drawn"), "value": stored.get(field)}
    return told


def refused_for(told: dict[str, dict[str, Any]], patch: dict[str, Any]) -> str | None:
    """The code that says why ``patch`` cannot be made on a layer with the fields ``told``."""
    shut = [told.get(key) or {} for key in patch]
    if any(field.get("edit") == NEW_TAKE for field in shut):
        return "effect_group_needs_new_take"
    shut = [field for field in shut if field.get("edit") != LOCAL]
    if not shut:
        return None
    if all(field.get("reason") == "not_drawn" for field in shut):
        return "effect_group_not_drawn"
    return "effect_group_field_unavailable"


def _drawn(child: dict[str, Any]) -> frozenset[str]:
    """Those of `NOT_DRAWN` the video does show for this layer."""
    from app.services.phone_rollout import clip_grade_client_supported  # noqa: PLC0415

    verified = settings.phone_render_verified_features
    if child["role"] == "grade":
        drawn = "clipGrade" in verified and clip_grade_client_supported()
        return frozenset(GRADE) if drawn else frozenset()
    lane = (child.get("ref") or {}).get("lane")
    crops = lane in _CROPPED and "sourceCrop" in verified
    return frozenset({"framing"}) if crops else frozenset()


def _fields(group: Group, child: dict[str, Any], rows: Rows) -> dict[str, dict[str, Any]]:
    ref = child.get("ref") or {}
    row = _row(child, rows)
    told = {field: _closed("not_this_layer") for field in FIELDS}
    if child["role"] == "picture":
        told["image"] = {"edit": NEW_TAKE, "value": group.get("active_take_id")}
    if child["role"] == "grade":
        return {**told, **{key: _open(child["grade"].get(key, 0.0)) for key in GRADE}}
    if child.get("held") is not None:
        hidden = {field: _closed("hidden") for field in _of_lane(ref.get("lane"), child)}
        return {**told, **hidden, "visible": _open(False)}
    if ref and "row_id" in ref and row is None:
        return {**told, **{f: _closed("layer_missing") for f in _of_lane(ref["lane"], child)}}
    if child["role"] == "picture":
        told["framing"] = _open(child.get("framing"))
    lane = ref.get("lane")
    if lane == "text_elements":
        told.update(_text_fields(group, child, row))
    elif lane == "media_overlays":
        told.update(_card_fields(group, child, row))
    elif lane == "sound_effects":
        told.update(at_s=_open(row.get("at_s")), gain=_open(row.get("gain", 1.0)))
    elif lane is not None:
        told.update({field: _closed("own_tool") for field in ("start_s", "end_s", "visible")})
    return told


def _open(value: Any) -> dict[str, Any]:
    return {"edit": LOCAL, "value": value}


def _closed(reason: str) -> dict[str, Any]:
    return {"edit": UNAVAILABLE, "reason": reason, "value": None}


def _of_lane(lane: str | None, child: dict[str, Any]) -> tuple[str, ...]:
    own = {
        "text_elements": (
            *("text", "texts", "x_frac", "y_frac", "size_px", "color", "font_family"),
            *("start_s", "end_s", "visible"),
        ),
        "media_overlays": (*ON_SCREEN, "start_s", "end_s", "visible"),
        "sound_effects": ("at_s", "gain"),
    }.get(lane or "", ("start_s", "end_s", "visible"))
    return (*own, "framing") if child["role"] == "picture" else own


def _row(child: dict[str, Any], rows: Rows) -> dict[str, Any] | None:
    ref = child.get("ref") or {}
    return effect_groups.row_of(rows(ref["lane"]) or [], ref) if "row_id" in ref else None


def _text_fields(group: Group, child: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    x, y = _place(row)
    told = {
        "text": _open(str(row.get("text") or "")),
        "x_frac": _open(x),
        "y_frac": _open(y),
        "visible": _open(True),
        **{key: _open(row.get(key)) for key in ("size_px", "color", "font_family")},
        **{key: _open(row.get(key)) for key in ("start_s", "end_s")},
    }
    if group.get("locale"):
        told["texts"] = _open(child.get("texts") or {})
    return told


def _place(row: dict[str, Any]) -> tuple[float, float]:
    """Where the line is drawn. Without a place of its own that is its named one, whatever
    fractions the row still holds."""
    from app.pipeline.text_overlay import _POSITION_Y  # noqa: PLC0415
    from app.services.kria_editor_ops_diff import effective_position  # noqa: PLC0415

    named, x, y = effective_position(row)
    if y is None:
        y = _POSITION_Y.get(named or "center", _POSITION_Y["center"])
    return 0.5 if x is None else x, y


def _card_fields(group: Group, child: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    from app.pipeline.phone_scene_segments import is_segment_row  # noqa: PLC0415

    if is_segment_row(row):
        return {f: _closed("plays_whole") for f in (*ON_SCREEN, "start_s", "end_s", "visible")}
    told = {key: _open(row.get(key)) for key in ("start_s", "end_s")}
    if (row.get("display_mode") or "pip") == "fullscreen":
        told.update({key: _closed("full_screen") for key in ON_SCREEN})
    else:
        told.update({key: _open(row.get(key)) for key in ON_SCREEN})
    # Only a take's picture has something to come back from: its receipt names the file.
    takes = child["role"] == "picture" and group.get("active_take_id") is not None
    told["visible"] = _open(True) if takes else _closed("own_tool")
    return told


def already(group: Group, child: dict[str, Any], rows: Rows, patch: dict[str, Any]) -> bool:
    """The layer already is what ``patch`` asks for, as when a tap is sent again."""
    told = fields(group, child, rows)
    return bool(patch) and all(
        key in told and told[key]["edit"] == LOCAL and _holds(told[key]["value"], value)
        for key, value in patch.items()
    )


def _holds(now: Any, asked: Any) -> bool:
    if isinstance(asked, dict) and isinstance(now, dict):
        return all(_holds(now.get(key), value) for key, value in asked.items())
    if isinstance(asked, dict | list) or isinstance(now, dict | list):
        return now == asked
    if _number(asked) is not None and _number(now) is not None:
        return abs(_number(asked) - _number(now)) < 1e-6
    return now == asked


# ── The change ──────────────────────────────────────────────────────────────────


def find(groups: list[Group], group_id: Any, child_id: Any) -> tuple[Group, dict[str, Any]]:
    group = next((group for group in groups if group.get("id") == group_id), None)
    if group is None:
        raise ChildRefused("effect_group_missing")
    if not effect_groups.known(group):
        raise ChildRefused("effect_group_version")
    child = next((child for child in group["children"] if child["id"] == child_id), None)
    if child is None:
        raise ChildRefused("effect_group_child_missing")
    return group, child


def patch_child(state: Any, op: dict[str, Any]) -> None:
    """The compile handler of `OP`: all of ``patch`` or none of it."""

    if not settings.effect_groups_for(getattr(state.job, "user_id", None)):
        raise ChildRefused("effect_groups_disabled")
    group, child = find(state.effect_groups, op.get("group_id"), op.get("child_id"))
    patch = op.get("patch")
    if not isinstance(patch, dict) or not patch:
        raise ChildRefused("effect_group_value_invalid")
    lanes = {
        "text_elements": state.text,
        "media_overlays": state.media_overlays,
        "sound_effects": state.sound_effects,
    }
    if (picture_lane := (child.get("ref") or {}).get("lane")) in _CROPPED:
        lanes[picture_lane] = _cropped_rows(state, picture_lane)
    told = fields(group, child, lambda lane: lanes.get(lane) or state.variant.get(lane))
    if code := refused_for(told, patch):
        shut = tuple(sorted(key for key in patch if told.get(key, {}).get("edit") != LOCAL))
        raise ChildRefused(code, ("image",) if code == "effect_group_needs_new_take" else shut)
    if "visible" in patch:
        if len(patch) > 1 or not isinstance(patch["visible"], bool):
            raise ChildRefused("effect_group_value_invalid", ("visible",))
        if patch["visible"] != told["visible"]["value"]:
            _show_or_hide(state, group, child, patch["visible"])
    else:
        patch = dict(patch)
        _write_record(state, group, child, patch)
        row = _row(child, lanes.get)
        if row is not None:
            _WRITERS[child["ref"]["lane"]](state, group, child, row, patch)
    try:
        checked = EffectGroup.model_validate(group).model_dump(mode="json", exclude_none=True)
    except ValidationError:
        raise ChildRefused("effect_group_value_invalid", tuple(sorted(patch))) from None
    group.clear()
    group.update(checked)
    state.changed.add("effect_groups")
    kind = child["role"] if child["role"] in SUMMARIES else "title"
    state.summary = say(en=SUMMARIES[kind][0], tr=SUMMARIES[kind][1])


def _write_record(state: Any, group: Group, child: dict[str, Any], patch: dict[str, Any]) -> None:
    for key in GRADE:
        if key in patch:
            child["grade"][key] = _within(patch, key, -1.0, 1.0)
    if "framing" in patch:
        child["framing"] = _merged(child.get("framing"), patch["framing"], "framing")
        if not child["framing"]:
            child.pop("framing")
    if "texts" in patch:
        _write_wording(child, group["locale"], dict(_mapping(patch["texts"], "texts")), patch)


def _write_wording(
    child: dict[str, Any], locale: str, asked: dict[str, Any], patch: dict[str, Any]
) -> None:
    """The other languages stay in the record. The one on screen is the row's own text."""
    on_screen = asked.pop(locale, None)
    if on_screen is not None:
        named = set(_mapping(on_screen, "texts"))
        if not named or not named <= {"text", "size_px"} or named & patch.keys():
            raise ChildRefused("effect_group_value_invalid", ("texts",))
        patch.update(on_screen)
    texts = _merged(child.get("texts"), asked, "texts")
    texts.setdefault(locale, {"text": ""})  # `effect_groups.settled` reads it from the row
    child["texts"] = texts


def _merged(old: Any, asked: Any, field: str) -> dict[str, Any]:
    """``asked`` over ``old``, one level down. None takes a key away."""
    merged = copy.deepcopy(old or {})
    for key, value in _mapping(asked, field).items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = {**(merged.get(key) or {}), **_mapping(value, field)}
    return merged


def _mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ChildRefused("effect_group_value_invalid", (field,))
    return value


def _write_text(
    state: Any, group: Group, child: dict[str, Any], row: dict[str, Any], patch: dict[str, Any]
) -> None:
    from app.agents._schemas.text_element import _ALLOWED_FONTS  # noqa: PLC0415
    from app.services.kria_editor_ops_text import keep_authored_breaks  # noqa: PLC0415

    new: dict[str, Any] = {}
    if "text" in patch:
        text = patch["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT:
            raise ChildRefused("effect_group_value_invalid", ("text",))
        new["text"] = text
    for key, (low, high) in _TEXT_RANGES.items():
        if key in patch:
            new[key] = _within(patch, key, low, high)
    if "color" in patch and not (
        isinstance(patch["color"], str) and _COLOR.fullmatch(patch["color"])
    ):
        raise ChildRefused("effect_group_value_invalid", ("color",))
    if "font_family" in patch and not (
        isinstance(patch["font_family"], str) and patch["font_family"] in _ALLOWED_FONTS
    ):
        raise ChildRefused("effect_group_value_invalid", ("font_family",))
    new.update({key: patch[key] for key in ("color", "font_family") if key in patch})
    if {"x_frac", "y_frac"} & new.keys():
        x, y = _place(row)
        new = {"x_frac": x, "y_frac": y, **new, "position": "custom"}
    if window := _window(state, row, patch):
        new.update(window)
        state.explicit_text_ids.add(str(row["id"]))
    if "size_px" in new and (wording := (child.get("texts") or {}).get(group.get("locale"))):
        wording["size_px"] = new["size_px"]  # so it is still this language's after a switch
    if new:
        row.update(new)
        if "text" in new:
            keep_authored_breaks(row)
        state.changed.add("text")


def _write_card(
    state: Any, group: Group, child: dict[str, Any], row: dict[str, Any], patch: dict[str, Any]
) -> None:
    from app.agents.editor_ops_v2.overlays import _op_patch_overlay  # noqa: PLC0415

    new = {key: _within(patch, key, 0.0, 1.0) for key in ("x_frac", "y_frac") if key in patch}
    if "scale" in patch:
        new["scale"] = _within(patch, "scale", 0.05, 1.0)
    if window := _window(state, row, patch):
        shown = next((t for t in group["takes"] if t["id"] == group.get("active_take_id")), None)
        if shown is not None and child["role"] == "picture":
            start, end = (window.get(key, row.get(key)) for key in ("start_s", "end_s"))
            left = float(shown["duration_s"]) - float(row.get("clip_trim_start_s") or 0.0)
            if float(end) - float(start) > left + _EPS:
                raise ChildRefused("effect_group_value_invalid", tuple(sorted(window)))
        new.update(window)
    if new:
        index = next(i for i, card in enumerate(state.media_overlays) if card is row)
        _op_patch_overlay(state, {"overlay_index": index, "patch": new})


def _write_sound(
    state: Any, group: Group, child: dict[str, Any], row: dict[str, Any], patch: dict[str, Any]
) -> None:
    from app.agents.editor_ops_v2.audio import SFX_GAIN_RANGE  # noqa: PLC0415

    if "gain" in patch:
        row["gain"] = _within(patch, "gain", *SFX_GAIN_RANGE)
    if "at_s" in patch:
        row["at_s"] = _within(patch, "at_s", 0.0, _length(state))
    state.changed.add("sound_effects")


# The lanes whose picture takes a crop of its own, and what a change of one is called there.
_CROPPED = {"timeline_slots": "timeline", "visual_blocks": "visual_media"}


def _cropped_rows(state: Any, lane: str) -> list[dict[str, Any]]:
    from app.services.kria_editor_ops import _visual_media_rows  # noqa: PLC0415

    if lane == "timeline_slots":
        return state.slots
    if state.visual_blocks is None:
        state.visual_blocks = _visual_media_rows(state.job, state.variant)
    return state.visual_blocks


def _write_picture(
    state: Any, group: Group, child: dict[str, Any], row: dict[str, Any], patch: dict[str, Any]
) -> None:
    """The framing drawn, by cutting the generated clip's own row. Her clips have other rows."""
    if (crop := picture_crop(group)) is None:
        row.pop("source_crop", None)
    else:
        row["source_crop"] = crop
    state.changed.add(_CROPPED[child["ref"]["lane"]])


def picture_crop(group: Group) -> dict[str, float] | None:
    """The part of the stored copy that shows the picture's framing, or None for all of it.

    A framing is measured on the provider's own file. Our copy is the middle of that file at the
    video's shape, so a center is moved onto it, and the window is kept inside."""
    take = next((t for t in group["takes"] if t["id"] == group.get("active_take_id")), None)
    original = (take or {}).get("original") or {}
    wide, high = original.get("width") or 9, original.get("height") or 16
    side = "landscape" if wide > high else "portrait"
    framing = (effect_groups.picture(group).get("framing") or {}).get(side)
    if framing is None or framing["zoom"] <= 1:
        return None
    shape = (wide / high) / (16 / 9 if side == "landscape" else 9 / 16)
    size = 1 / framing["zoom"]
    left, top = (
        min(max(0.5 + (framing[center] - 0.5) * stretch - size / 2, 0.0), 1 - size)
        for center, stretch in (("center_x", max(1.0, shape)), ("center_y", max(1.0, 1 / shape)))
    )
    return {
        "x": round(left, 6),
        "y": round(top, 6),
        "width": round(size, 6),
        "height": round(size, 6),
    }


_WRITERS: dict[str, Callable[..., None]] = {
    "timeline_slots": _write_picture,
    "visual_blocks": _write_picture,
    "text_elements": _write_text,
    "media_overlays": _write_card,
    "sound_effects": _write_sound,
}


def _window(state: Any, row: dict[str, Any], patch: dict[str, Any]) -> dict[str, float]:
    asked = tuple(key for key in ("start_s", "end_s") if key in patch)
    if not asked:
        return {}
    length = _length(state)
    window = {key: _within(patch, key, 0.0, length + _EPS) for key in asked}
    start = window.get("start_s", float(row.get("start_s") or 0.0))
    if window.get("end_s", float(row.get("end_s") or 0.0)) <= start:
        raise ChildRefused("effect_group_value_invalid", asked)
    return window


def _length(state: Any) -> float:
    from app.routes.generative_jobs import visual_block_variant_duration  # noqa: PLC0415

    return visual_block_variant_duration(state.variant) or 86_400.0


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _within(patch: dict[str, Any], key: str, low: float, high: float) -> float:
    value = _number(patch[key])
    if value is None or not low <= value <= high:
        raise ChildRefused("effect_group_value_invalid", (key,))
    return value


def _show_or_hide(state: Any, group: Group, child: dict[str, Any], show: bool) -> None:
    """A hidden layer's row is set aside in the record, so it comes back after a Save too."""
    if child["ref"]["lane"] == "media_overlays":
        _show_picture(state, child) if show else _hide_picture(state, group, child)
        return
    if show:
        state.text.append({**child.pop("held"), "id": child["ref"]["row_id"]})
    else:
        row = _row(child, lambda _lane: state.text)
        held = without_addresses(row)
        if held.keys() != row.keys():
            raise ChildRefused("effect_group_field_unavailable", ("visible",))
        child["held"] = copy.deepcopy(held)
        state.removed_text_bars.add(id(row))
        state.text = [other for other in state.text if other is not row]
    state.changed.add("text")


def _hide_picture(state: Any, group: Group, child: dict[str, Any]) -> None:
    from app.agents.editor_ops_v2.overlays import _op_remove_overlay  # noqa: PLC0415
    from app.services.effect_group_takes import set_aside  # noqa: PLC0415

    row = _row(child, lambda _lane: state.media_overlays)
    child["held"] = set_aside(group, row)
    index = next(i for i, card in enumerate(state.media_overlays) if card is row)
    _op_remove_overlay(state, {"overlay_index": index})


def _show_picture(state: Any, child: dict[str, Any]) -> None:
    from app.agents.editor_ops_v2.overlays import _check_fullscreen  # noqa: PLC0415

    held = child["held"]
    asset = state.pool_assets.get(str(held.get("asset_id")))
    if asset is None:
        raise ChildRefused("take_unavailable")
    row = {key: value for key, value in held.items() if key != "asset_id"}
    card = {**row, "id": child["ref"]["row_id"], "kind": "video", "src_gcs_path": asset.gcs_path}
    state.media_overlays.append(card)
    _check_fullscreen(state, [card])
    child.pop("held")
    state.changed.add("media_overlays")


def hidden_pictures(groups: list[Group]) -> list[str]:
    """The Visuals a hidden picture comes back from, for the caller's pool."""
    return [
        str(asset_id)
        for group in groups
        if effect_groups.known(group)
        and (asset_id := (effect_groups.picture(group).get("held") or {}).get("asset_id"))
    ]


SUMMARIES = {
    "picture": ("Changed the picture of a moment", "Bir anın görseli değişti"),
    "title": ("Changed the words of a moment", "Bir anın yazısı değişti"),
    "cue": ("Changed the sound of a moment", "Bir anın sesi değişti"),
    "grade": ("Changed the colours of a moment", "Bir anın renkleri değişti"),
}


def summary(child: dict[str, Any]) -> tuple[str, str]:
    return SUMMARIES.get(child["role"], SUMMARIES["title"])
