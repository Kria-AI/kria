"""KRI-1393: the copilot's tool definitions and its parser are one contract.

Fails when an operation the parser accepts has no tool, when a tool names an operation the
parser does not know, when a tool's fields or required fields differ from the parser's, when
no edit could ever offer an operation as a tool, or when the rules prompt stops matching what
the tool transport rewrites. Also when a patch value the JSON answer accepts (a null that removes
a dim, a tilt or a text pill) is refused by its tool, or when a clip field the edit keeps closed
(dim, tilt, source audio, or a crop or look the edit sets false) is offered as a tool argument the
parser will then refuse.

KRI-1648, inside ``patch_slots`` ``tilt``. The ways its tool schema can be wrong:
- it lists ``zoom`` / ``zoom_delta`` while ``tilt_zoom`` is closed, or a ``media`` backdrop
  (the kind, or its ``asset_id``) while ``tilt_backdrop_media`` is closed: the model asks, the
  parser refuses;
- it drops either one on an edit that opens it, so the model cannot ask for what the parser takes;
- closing one of the two closes the other;
- closing them also drops the angle, a blank / blur / colour backdrop, or the null that
  straightens a clip;
- the tool reads a capability more loosely than the parser (any truthy value, not ``true``);
- narrowing one edit's tool changes the tool of a later edit, or the full contract built
  without an edit.
"""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator

from app.agents._creator_wire import copilot_operation_schemas, copilot_schema
from app.agents.copilot_tools import (
    REPLY_TOOL,
    copilot_tools,
    operation_tool,
    patch_fields,
    tools_rules,
)
from app.agents.edit_copilot import (
    _OP_FIELDS,
    _OP_REQUIRED,
    _VALID_OPS,
    SLIDE_POST_SURFACE,
    EditCopilotAgent,
    EditCopilotInput,
    _op_fields,
)
from app.agents.editor_ops_v2.split_screen import _MODELS as SPLIT_SCREEN_MODELS

_OPEN_VIDEO = {
    "editor_ops_version": 2,
    "allowed_op_families": ["all", "text", "visual_media"],
    "label_facts": True,
    "visual_library": [{"id": "upload-1", "kind": "video"}],
    "effect_groups": [{"id": "moment-1"}],
    "visual_media_actions": [
        "review_library_visuals",
        "request_new_picture",
        "request_visual_variation",
        "reuse_visual",
        "animate_visuals",
        "crop_visual",
        "trim_visual",
    ],
}
_OPEN_SLIDES = {**_OPEN_VIDEO, "surface": SLIDE_POST_SURFACE}


def test_every_parser_op_has_exactly_one_tool_and_every_tool_is_a_parser_op():
    tools = {name: operation_tool(name) for name in _OP_FIELDS}
    assert set(tools) == set(_VALID_OPS)
    assert REPLY_TOOL not in _VALID_OPS


@pytest.mark.parametrize("name", sorted(_OP_FIELDS))
def test_tool_fields_and_required_fields_are_the_parsers(name):
    parameters = operation_tool(name).parameters
    assert set(parameters["properties"]) == set(_op_fields(name)) - {"integrity"}
    required = (
        set(SPLIT_SCREEN_MODELS[name].model_json_schema().get("required", []))
        if name in SPLIT_SCREEN_MODELS
        else set(_OP_REQUIRED[name])
    )
    assert set(parameters["required"]) == required
    assert parameters["additionalProperties"] is False
    assert "$ref" not in str(parameters)


def test_some_edit_offers_every_op_as_a_tool(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "custom_effects_enabled", True)
    offered = {
        tool.name
        for snapshot in (_OPEN_VIDEO, _OPEN_SLIDES)
        for tool in copilot_tools(snapshot, {})
    }
    assert offered - {REPLY_TOOL} == set(_VALID_OPS)


def test_a_closed_family_is_not_offered():
    tools = {tool.name for tool in copilot_tools({"allowed_op_families": ["text"]}, {})}
    assert "edit_text" in tools
    assert not tools & {"set_clip_duration", "swap_music", "add_sfx", "set_caption_meta"}


def test_tools_rules_moves_each_op_definition_into_its_tool_and_keeps_the_rest():
    rules = EditCopilotAgent(None).rules_prompt(EditCopilotInput())
    system, prose = tools_rules(rules)
    assert set(prose) <= set(_OP_FIELDS)
    assert {"edit_text", "patch_text_appearance", "set_clip_duration"} <= set(prose)
    assert '{"op":"edit_text","bar_index":0,"text":"new hook"}' not in system
    assert "Return ONLY this JSON object" not in system
    assert "## Redirects for unavailable capabilities" in system
    assert "`unmet_requests` itemizes EVERY part" in system
    assert operation_tool("edit_text", prose["edit_text"]).description.endswith(
        '{"bar_index":0,"text":"new hook"}'
    )


def test_every_op_with_a_patch_offers_exactly_its_coercers_keys():
    with_patch = {name for name in _OP_FIELDS if "patch" in _op_fields(name)}
    assert set(patch_fields()) == with_patch
    for name, keys in patch_fields().items():
        assert set(operation_tool(name).parameters["properties"]["patch"]["properties"]) == keys


def test_every_null_the_json_answer_accepts_in_a_patch_its_tool_accepts():
    wire, defs = copilot_operation_schemas(), copilot_schema()["$defs"]
    nullable = []
    for name, keys in patch_fields().items():
        patch = wire[name]["properties"]["patch"]["properties"]
        tool = operation_tool(name).parameters["properties"]["patch"]["properties"]
        for key in sorted(keys & set(patch)):
            if Draft202012Validator({**patch[key], "$defs": defs}).is_valid(None):
                nullable.append((name, key))
                assert Draft202012Validator(tool[key]).is_valid(None), f"{name}.patch.{key}"
    assert {
        ("patch_slots", "dim"),
        ("patch_slots", "tilt"),
        ("patch_text", "background_color"),
    } <= set(nullable)


def _clip_edit(**capabilities: bool) -> dict:
    return {**_OPEN_VIDEO, "timeline_patch_capabilities": capabilities}


def _offered_slot_keys(snapshot: dict) -> set[str]:
    tool = next(tool for tool in copilot_tools(snapshot, {}) if tool.name == "patch_slots")
    return set(tool.parameters["properties"]["patch"]["properties"])


def _kept_ops(snapshot: dict, op: dict) -> list:
    raw = json.dumps({"intent": "edit", "ops": [op], "confidence": 0.95, "reply": "Done."})
    return EditCopilotAgent(None).parse(raw, EditCopilotInput(variant_snapshot=snapshot)).ops


@pytest.mark.parametrize(
    ("key", "closed", "opened", "value"),
    [
        ("dim", {}, {"dim": True}, 0.4),
        ("tilt", {}, {"tilt": True}, {"rotation_deg": 10}),
        ("muted", {}, {"muted": True}, True),
        ("source_audio_volume", {}, {"muted": True}, 0.5),
        (
            "source_crop",
            {"source_crop": False},
            {"source_crop": True},
            {"x": 0, "y": 0, "width": 0.5, "height": 0.5},
        ),
        ("look_preset", {"look_preset": False}, {"look_preset": True}, "golden_hour"),
    ],
)
def test_a_clip_field_the_edit_keeps_closed_is_never_offered_as_a_tool_argument(
    key, closed, opened, value
):
    op = {"op": "patch_slots", "selector": {"all": True}, "patch": {key: value}}
    closed, opened = _clip_edit(duration_s=True, **closed), _clip_edit(duration_s=True, **opened)
    assert _kept_ops(closed, op) == []
    assert key not in _offered_slot_keys(closed)
    assert _kept_ops(opened, op) != []
    assert key in _offered_slot_keys(opened)


_TILT_GATES = {"tilt_zoom", "tilt_backdrop_media"}
_MEDIA_BACKDROP = {"backdrop": {"kind": "media", "asset_id": "photo-1"}}


def _tilt_edit(**capabilities: object) -> dict:
    return {
        **_clip_edit(duration_s=True, tilt=True, **capabilities),
        "tilt_backdrop_pool": [{"id": "photo-1", "kind": "image", "label": "beach"}],
    }


def _tilt_op(tilt: dict | None) -> dict:
    return {"op": "patch_slots", "selector": {"all": True}, "patch": {"tilt": tilt}}


def _tilt_tool(snapshot: dict | None) -> dict:
    if snapshot is None:
        tool = operation_tool("patch_slots")
    else:
        tool = next(tool for tool in copilot_tools(snapshot, {}) if tool.name == "patch_slots")
    return tool.parameters["properties"]["patch"]["properties"]["tilt"]


def _offered_tilt_parts(snapshot: dict | None) -> set[str]:
    """Every name the tool lists inside ``tilt``: its keys, its backdrop's keys and kinds."""
    shape = next(b for b in _tilt_tool(snapshot)["anyOf"] if b.get("type") == "object")
    backdrop = shape["properties"]["backdrop"]["properties"]
    return (
        set(shape["properties"])
        | {f"backdrop.{name}" for name in backdrop}
        | {f"backdrop.kind={kind}" for kind in backdrop["kind"]["enum"]}
    )


def _tool_takes_tilt(snapshot: dict | None, tilt: dict | None) -> bool:
    return Draft202012Validator(_tilt_tool(snapshot)).is_valid(tilt)


@pytest.mark.parametrize(
    ("gate", "parts", "tilt"),
    [
        ("tilt_zoom", {"zoom"}, {"zoom": 1.3}),
        ("tilt_zoom", {"zoom_delta"}, {"zoom_delta": 0.2}),
        ("tilt_zoom", {"zoom"}, {"rotation_deg": 8, "zoom": 1.24}),
        (
            "tilt_backdrop_media",
            {"backdrop.kind=media", "backdrop.asset_id"},
            _MEDIA_BACKDROP,
        ),
        (
            "tilt_backdrop_media",
            {"backdrop.kind=media", "backdrop.asset_id"},
            {"rotation_deg": 10, **_MEDIA_BACKDROP},
        ),
    ],
)
def test_a_tilt_part_the_edit_keeps_closed_is_never_offered_as_a_tool_argument(gate, parts, tilt):
    # The other gate is open where this one is closed, and closed where this one is open.
    (other,) = _TILT_GATES - {gate}
    closed, opened = _tilt_edit(**{other: True}), _tilt_edit(**{gate: True})
    op = _tilt_op(tilt)
    assert _kept_ops(closed, op) == []
    assert not parts & _offered_tilt_parts(closed)
    assert not _tool_takes_tilt(closed, tilt)
    assert _kept_ops(opened, op) != []
    assert parts <= _offered_tilt_parts(opened)
    assert _tool_takes_tilt(opened, tilt)
    # The full contract, built without an edit, still lists every part.
    assert parts <= _offered_tilt_parts(None)


@pytest.mark.parametrize(
    "tilt",
    [
        None,
        {"rotation_deg": 10},
        {"rotation_delta_deg": -5},
        {"backdrop": {"kind": "blank"}},
        {"backdrop": {"kind": "blur"}},
        {"rotation_deg": 6, "backdrop": {"kind": "color", "color": "#112233"}},
    ],
)
def test_a_tilt_with_its_zoom_and_photo_backdrop_closed_still_offers_the_rest(tilt):
    snapshot = _tilt_edit()
    assert _kept_ops(snapshot, _tilt_op(tilt)) != []
    assert _tool_takes_tilt(snapshot, tilt)
    assert _offered_tilt_parts(snapshot) == _offered_tilt_parts(None) - {
        "zoom",
        "zoom_delta",
        "backdrop.kind=media",
        "backdrop.asset_id",
    }


@pytest.mark.parametrize("value", [{"editable": True}, 1, "true"])
def test_a_tilt_part_opens_in_the_tool_only_on_the_value_that_opens_it_in_the_parser(value):
    snapshot = _tilt_edit(tilt_zoom=value, tilt_backdrop_media=value)
    for tilt in ({"zoom": 1.3}, _MEDIA_BACKDROP):
        assert _kept_ops(snapshot, _tilt_op(tilt)) == []
        assert not _tool_takes_tilt(snapshot, tilt)
