"""Chat places uploaded pictures in bulk (`set_visual_media_layout`, KRI-1784).

Ways this can fail, each covered below. Written before the op:
* the model cannot see where a picture is, how big it is, or which one the creator dragged;
* a target is unknown, duplicated, not a creator picture (text card, AI block), or the list is
  empty;
* `target_ids` and `all` are both given, or neither;
* `copy_from` and explicit geometry are both given, or neither;
* `copy_from` is unknown or a full-screen picture (it has no place to copy);
* a named target is full screen (it has no position); `all` must skip it, not fail on it;
* every picture is full screen, or already where it is asked to be (a silent no-op);
* geometry is not a finite number, or scale / position is out of range;
* a named spot pushes the picture past the frame;
* copying marks the targets as hand-moved, or a typed spot leaves a stale marker behind;
* a picture reused elsewhere inherits the marker, so two pictures look hand-moved;
* a bundle that also removes a picture brings it back;
* a block without `layout_edited` starts serializing differently, or `true` is dropped by a
  Save, a chat turn's editor state or the draft dump, or reaches the phone recipe;
* the web drawer, which cannot stage the op, is offered it.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app.agents._schemas.visual_block import validate_visual_blocks
from app.agents.edit_copilot import (
    EditCopilotAgent,
    EditCopilotInput,
    EditorOperationParseState,
    parse_editor_operation,
)
from app.kria.api_schemas import EditorStateLanes
from app.pipeline.phone_editor_visuals import compile_editor_media_track
from app.routes.generative_jobs import EditorCommitRequest
from app.services.kria_editor_ops import (
    KriaEditorOpError,
    compile_editor_ops,
    editor_payload_dump,
)
from app.services.kria_editor_ops_diff import describe_diff
from app.services.phone_sources import PhoneVisualBinding
from tests.evals.request_following.author_action_fixtures import (
    SOURCE_PREFIX,
    Scenario,
    build,
)

OP = "set_visual_media_layout"
PLACED = [
    (0.50, 0.19, 0.24),
    (0.41, 0.16, 0.22),
    (0.58, 0.20, 0.23),
    (0.47, 0.18, 0.26),
    (0.53, 0.17, 0.25),
]


def _picture(index: int, **extra: Any) -> dict[str, Any]:
    x, y, scale = PLACED[index - 1]
    return {
        "id": f"photo-{index}",
        "kind": "media",
        "origin": "user",
        "media_kind": "image",
        "asset_id": f"photo-{index}",
        "src_gcs_path": f"{SOURCE_PREFIX}photo-{index}.jpg",
        "display_mode": "overlay",
        "x_frac": x,
        "y_frac": y,
        "scale": scale,
        "start_s": float(index * 3),
        "end_s": float(index * 3 + 2),
        "z": index,
        **extra,
    }


def _five(**extra_by_id: dict[str, Any]):
    def apply(variant: dict[str, Any]) -> None:
        variant["visual_blocks"] = [
            _picture(i, **extra_by_id.get(f"p{i}", {})) for i in range(1, 6)
        ]

    return apply


MOVED_FIRST = _five(p1={"layout_edited": True})
FULL = {"display_mode": "fullscreen"}


def _run(op: dict[str, Any], variant=MOVED_FIRST) -> dict[str, Any]:
    return build(
        Scenario(
            "visual_picture_layout",
            "Place the visuals.",
            [],
            [op],
            variant=variant,
            caps={"visual_blocks": True},
        )
    )


def _blocks(built: dict[str, Any]) -> dict[str, dict[str, Any]]:
    assert built["probe"]["parsed_ops"] == [OP], built["probe"]
    assert built["probe"].get("compiles") is True, built["probe"]
    payload = editor_payload_dump(built["compiled"].payload)
    return {row["id"]: row for row in payload["visual_blocks"]}


def _spot(row: dict[str, Any]) -> tuple[float, float, float]:
    return row["x_frac"], row["y_frac"], row["scale"]


def test_the_model_sees_each_placement_and_which_one_was_dragged(prod_profile) -> None:
    built = _run(
        {"op": OP, "all": True, "copy_from": "photo-1"}, _five(p1={"layout_edited": True}, p2=FULL)
    )
    rows = {row["id"]: row for row in built["snapshot"]["visual_media"]}
    assert _spot(rows["photo-1"]) == PLACED[0]
    assert rows["photo-1"]["display_mode"] == "overlay"
    assert rows["photo-1"]["layout_edited"] is True
    assert "layout_edited" not in rows["photo-3"]
    assert rows["photo-2"]["display_mode"] == "fullscreen"
    assert not {"x_frac", "y_frac", "scale"} & set(rows["photo-2"])

    prompt = EditCopilotAgent(None).render_prompt(
        EditCopilotInput(utterance="Move them", variant_snapshot=built["snapshot"])
    )
    lines = {line.split()[0]: line for line in prompt.splitlines() if line.startswith("id='photo-")}
    assert "pos=(0.5,0.19) scale=0.24 display=overlay moved_by_you" in lines["id='photo-1'"]
    assert "moved_by_you" not in lines["id='photo-3'"]
    assert lines["id='photo-2'"].endswith("display=fullscreen")
    assert OP in prompt


def test_copying_the_dragged_picture_places_every_picture_there(prod_profile) -> None:
    built = _run({"op": OP, "all": True, "copy_from": "photo-1"})
    blocks = _blocks(built)
    assert {_spot(row) for row in blocks.values()} == {PLACED[0]}
    assert blocks["photo-1"]["layout_edited"] is True
    assert [i for i, row in blocks.items() if "layout_edited" in row] == ["photo-1"]
    before = {row["id"]: row for row in built["variant"]["visual_blocks"]}
    for key, row in blocks.items():
        for field in ("start_s", "end_s", "z", "asset_id", "display_mode"):
            assert row[field] == before[key][field]


def test_copying_over_a_dragged_picture_drops_its_marker(prod_profile) -> None:
    variant = _five(p1={"layout_edited": True}, p4={"layout_edited": True})
    blocks = _blocks(_run({"op": OP, "target_ids": ["photo-4"], "copy_from": "photo-1"}, variant))
    assert _spot(blocks["photo-4"]) == PLACED[0]
    assert "layout_edited" not in blocks["photo-4"]
    assert blocks["photo-1"]["layout_edited"] is True


def test_a_typed_spot_moves_all_and_clears_the_markers(prod_profile) -> None:
    blocks = _blocks(_run({"op": OP, "all": True, "x_frac": 0.22, "y_frac": 0.18}))
    for index, row in enumerate(blocks.values()):
        assert _spot(row) == (0.22, 0.18, PLACED[index][2])
        assert "layout_edited" not in row


def test_a_size_alone_keeps_every_position(prod_profile) -> None:
    blocks = _blocks(_run({"op": OP, "all": True, "scale": 0.2}))
    for index, row in enumerate(blocks.values()):
        assert _spot(row) == (PLACED[index][0], PLACED[index][1], 0.2)


def test_the_receipt_counts_only_pictures_that_changed_on_screen(prod_profile) -> None:
    # photo-1 already has this size: only its marker goes, which nothing on screen shows.
    built = _run({"op": OP, "all": True, "scale": PLACED[0][2]})
    assert describe_diff(built["compiled"].diff.entries) == ["Changed 4 pictures"]


@pytest.mark.parametrize(
    ("geometry", "expected"),
    [
        ({"x_frac": 0.0, "y_frac": 0.0, "scale": 0.4}, (0.2, 0.2, 0.4)),
        ({"x_frac": 1.0, "y_frac": 1.0, "scale": 0.4}, (0.8, 0.8, 0.4)),
        ({"x_frac": -3.0, "y_frac": 9.0, "scale": 0.4}, (0.2, 0.8, 0.4)),
        ({"x_frac": 0.0, "y_frac": 0.0, "scale": 7.0}, (0.5, 0.5, 1.0)),
        ({"x_frac": 0.5, "y_frac": 0.5, "scale": 0.001}, (0.5, 0.5, 0.05)),
    ],
)
def test_a_typed_spot_stays_inside_the_frame(prod_profile, geometry, expected) -> None:
    blocks = _blocks(_run({"op": OP, "target_ids": ["photo-1"], **geometry}))
    assert _spot(blocks["photo-1"]) == pytest.approx(expected)


def test_a_zoomed_picture_is_kept_inside_by_its_drawn_width(prod_profile) -> None:
    variant = _five(p1={"editor_style": {"zoom": 2.0}})
    op = {"op": OP, "target_ids": ["photo-1"], "x_frac": 0.0, "y_frac": 0.0, "scale": 0.3}
    assert _spot(_blocks(_run(op, variant))["photo-1"]) == pytest.approx((0.3, 0.3, 0.3))


def test_all_leaves_a_full_screen_picture_alone(prod_profile) -> None:
    variant = _five(p1={"layout_edited": True}, p3=FULL)
    built = _run({"op": OP, "all": True, "copy_from": "photo-1"}, variant)
    blocks = _blocks(built)
    assert blocks["photo-3"]["display_mode"] == "fullscreen"
    assert _spot(blocks["photo-3"]) == PLACED[2]
    assert _spot(blocks["photo-5"]) == PLACED[0]


REFUSED = {
    "unknown target": {"target_ids": ["nope"], "scale": 0.2},
    "one unknown among known": {"target_ids": ["photo-2", "nope"], "scale": 0.2},
    "duplicate target": {"target_ids": ["photo-2", "photo-2"], "scale": 0.2},
    "empty target list": {"target_ids": [], "scale": 0.2},
    "target is not a list": {"target_ids": "photo-2", "scale": 0.2},
    "no targets": {"scale": 0.2},
    "all false": {"all": False, "scale": 0.2},
    "both selectors": {"all": True, "target_ids": ["photo-2"], "scale": 0.2},
    "neither source nor geometry": {"all": True},
    "both source and geometry": {"all": True, "copy_from": "photo-1", "scale": 0.2},
    "unknown source": {"all": True, "copy_from": "nope"},
    "full-screen source": {"all": True, "copy_from": "photo-3"},
    "full-screen target": {"target_ids": ["photo-3"], "scale": 0.2},
    "full-screen among targets": {"target_ids": ["photo-2", "photo-3"], "scale": 0.2},
    "text card target": {"target_ids": ["card-1"], "scale": 0.2},
    "AI block target": {"target_ids": ["ai-1"], "scale": 0.2},
    "scale not a number": {"all": True, "scale": "small"},
    "boolean position": {"all": True, "x_frac": True},
    "not finite": {"all": True, "y_frac": float("nan")},
    "already there": {"target_ids": ["photo-1"], "copy_from": "photo-1"},
}


def _mixed(variant: dict[str, Any]) -> None:
    _five(p3=FULL)(variant)
    variant["visual_blocks"] += [
        {
            "id": "card-1",
            "kind": "text_card",
            "start_s": 1.0,
            "end_s": 2.0,
            "background": {"type": "solid", "color": "#111111"},
        },
        _picture(1, id="ai-1", origin="ai"),
    ]


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_a_bad_request_changes_nothing(prod_profile, case) -> None:
    op = {"op": OP, **REFUSED[case]}
    built = _run(op, _mixed)
    assert built["compiled"] is None, built["probe"]
    # The compiler refuses it too, for a caller that did not come through the parser.
    with pytest.raises(KriaEditorOpError):
        compile_editor_ops(built["job"], built["variant"], [op])


def test_nothing_on_top_to_place_is_refused(prod_profile) -> None:
    variant = _five(**{f"p{i}": FULL for i in range(1, 6)})
    built = _run({"op": OP, "all": True, "scale": 0.2}, variant)
    assert built["compiled"] is None
    assert built["probe"]["parsed_ops"] == []


def test_a_picture_removed_in_the_same_bundle_stays_removed(prod_profile) -> None:
    built = _run({"op": OP, "all": True, "scale": 0.2})
    compiled = compile_editor_ops(
        built["job"],
        built["variant"],
        [
            {"op": "remove_visual_media", "target_ids": ["photo-2"]},
            {"op": OP, "all": True, "copy_from": "photo-1"},
        ],
    )
    rows = editor_payload_dump(compiled.payload)["visual_blocks"]
    assert [row["id"] for row in rows] == ["photo-1", "photo-3", "photo-4", "photo-5"]
    assert {_spot(row) for row in rows} == {PLACED[0]}


def test_reusing_a_dragged_picture_does_not_copy_its_marker(prod_profile) -> None:
    built = _run({"op": OP, "all": True, "scale": 0.2})
    compiled = compile_editor_ops(
        built["job"],
        built["variant"],
        [{"op": "reuse_visual", "target_ids": ["photo-1"], "at_s": 0}],
    )
    rows = editor_payload_dump(compiled.payload)["visual_blocks"]
    assert [row["id"] for row in rows if row.get("layout_edited")] == ["photo-1"]


def test_the_web_drawer_is_never_offered_the_op(prod_profile) -> None:
    built = _run({"op": OP, "all": True, "scale": 0.2})
    web = copy.deepcopy(built["snapshot"])
    web.pop("editor_ops_version")
    op = {"op": OP, "all": True, "scale": 0.2}
    assert parse_editor_operation(op, web, EditorOperationParseState(0.95)) is None


@pytest.mark.parametrize("marker", [{}, {"layout_edited": False}, {"layout_edited": None}])
def test_an_unmarked_block_never_gains_the_key(marker) -> None:
    row = _picture(1, **marker)
    saved = validate_visual_blocks([row], duration_s=30)
    committed = EditorCommitRequest(base_generation="g", visual_blocks=[row])
    assert "layout_edited" not in saved[0]
    assert "layout_edited" not in committed.visual_blocks[0].model_dump()
    assert "layout_edited" not in committed.model_dump_json()


def test_the_marker_survives_every_server_round_trip() -> None:
    row = _picture(1, layout_edited=True)
    saved = validate_visual_blocks([row], duration_s=30)
    committed = EditorCommitRequest(base_generation="g", visual_blocks=saved)
    turn_state = EditorStateLanes(base_generation="g", visual_blocks=[row])
    assert saved[0]["layout_edited"] is True
    assert editor_payload_dump(committed)["visual_blocks"][0]["layout_edited"] is True
    assert turn_state.visual_blocks[0].model_dump()["layout_edited"] is True


def test_the_marker_never_reaches_the_phone_recipe() -> None:
    binding = PhoneVisualBinding(
        media_id="photo-1",
        gcs_path=f"{SOURCE_PREFIX}photo-1.jpg",
        generation="1",
        sha256="0" * 64,
        byte_count=10,
    )

    def compiled(row: dict[str, Any]) -> str:
        return compile_editor_media_track(
            [row], visuals=(binding,), timeline_duration_s=30, assets={}, manifest={}
        ).model_dump_json()

    assert compiled(_picture(1, layout_edited=True)) == compiled(_picture(1))
