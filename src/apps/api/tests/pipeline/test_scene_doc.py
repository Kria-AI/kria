"""Scene document checker, from the failure list in docs/pipelines/generated-scenes.md.

Written before `app/pipeline/scene_doc.py`. Rendering cases (emoji drawn in colour, RTL
paragraphs, frame counts, crashes, negative controls) run in `make verify-scenes`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.pipeline.scene_doc import (
    MAX_PRIMITIVES,
    MAX_SCENE_FRAMES,
    SceneDoc,
    check_scene_doc,
    compile_primitives,
)

_REFERENCES = Path(__file__).resolve().parents[2] / "prompts" / "scene_references"


def _text(**overrides) -> dict:
    node = {
        "id": "title",
        "type": "text",
        "text": "Four steps",
        "font": "Inter",
        "size": 96,
        "color": "#FFFFFF",
        "width": 900,
        "max_lines": 2,
        "x": 540,
        "y": 600,
    }
    node.update(overrides)
    return node


def _doc(*nodes: dict, duration: int = 180, background: dict | None = None) -> dict:
    return {
        "duration_frames": duration,
        "background": background or {"type": "solid", "color": "#101418"},
        "nodes": list(nodes),
    }


def _rect(index: int) -> dict:
    return {
        "id": f"r{index}",
        "type": "rect",
        "x": 100 + (index % 10) * 80,
        "y": 200 + (index // 10) * 80,
        "width": 40,
        "height": 40,
        "fill": "#2E7D32",
    }


def _codes(issues) -> set[str]:
    return {issue.code for issue in issues}


def test_clean_text_scene_passes_without_repairs() -> None:
    check = check_scene_doc(_doc(_text()))
    assert check.ok, check.errors
    assert check.repairs == ()


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_empty_text_is_refused(text: str) -> None:
    check = check_scene_doc(_doc(_text(text=text)))
    assert not check.ok
    assert "invalid" in _codes(check.errors)


def test_zero_nodes_is_refused() -> None:
    check = check_scene_doc(_doc())
    assert not check.ok
    assert "invalid" in _codes(check.errors)


def test_exactly_max_primitives_is_accepted_and_one_more_is_refused() -> None:
    at_limit = [_rect(i) for i in range(MAX_PRIMITIVES)]
    check = check_scene_doc(_doc(*at_limit))
    assert check.ok, check.errors
    assert len(compile_primitives(check.doc)) == MAX_PRIMITIVES

    over = check_scene_doc(_doc(*at_limit, _rect(MAX_PRIMITIVES)))
    assert "too_many_nodes" in _codes(over.errors)


def test_parts_count_toward_the_primitive_limit() -> None:
    pitch = {"id": "pitch", "type": "pitch", "x": 540, "y": 640, "width": 640, "height": 960}
    rects = [_rect(i) for i in range(MAX_PRIMITIVES)]
    check = check_scene_doc(_doc(pitch, *rects))
    assert "too_many_nodes" in _codes(check.errors)


@pytest.mark.parametrize(
    ("duration", "ok"),
    [(MAX_SCENE_FRAMES, True), (MAX_SCENE_FRAMES + 1, False), (60, True), (59, False)],
)
def test_duration_bounds(duration: int, ok: bool) -> None:
    check = check_scene_doc(_doc(_text(), duration=duration))
    assert check.ok is ok


def test_two_keyframes_on_one_frame_keep_the_last() -> None:
    node = _text(keyframes={"opacity": [{"frame": 0, "value": 0}, {"frame": 0, "value": 1}]})
    check = check_scene_doc(_doc(node))
    assert check.ok, check.errors
    assert "keyframe_duplicate" in _codes(check.repairs)
    assert [k.value for k in check.doc.nodes[0].keyframes["opacity"]] == [1]


def test_unsorted_keyframes_are_sorted() -> None:
    node = _text(keyframes={"opacity": [{"frame": 20, "value": 1}, {"frame": 0, "value": 0}]})
    check = check_scene_doc(_doc(node))
    assert check.ok, check.errors
    assert "keyframe_order" in _codes(check.repairs)
    assert [k.frame for k in check.doc.nodes[0].keyframes["opacity"]] == [0, 20]


def test_keyframe_past_the_end_is_refused() -> None:
    node = _text(keyframes={"opacity": [{"frame": 0, "value": 0}, {"frame": 181, "value": 1}]})
    check = check_scene_doc(_doc(node, duration=180))
    assert "keyframe_out_of_range" in _codes(check.errors)


def test_unknown_font_is_repaired_to_inter() -> None:
    check = check_scene_doc(_doc(_text(font="Helvetica Neue")))
    assert check.ok, check.errors
    assert "unknown_font" in _codes(check.repairs)
    assert check.doc.nodes[0].font == "Inter"


def test_turkish_letters_swap_a_face_that_cannot_draw_them() -> None:
    check = check_scene_doc(_doc(_text(text="İstanbul ışığı", font="Alte Haas Grotesk")))
    assert check.ok, check.errors
    assert "glyph_fallback" in _codes(check.repairs)
    assert check.doc.nodes[0].font != "Alte Haas Grotesk"


def test_arabic_moves_to_a_face_that_draws_it() -> None:
    check = check_scene_doc(_doc(_text(text="مرحبا بالعالم")))
    assert check.ok, check.errors
    assert check.doc.nodes[0].font.startswith("Noto Sans Arabic")


def test_hebrew_with_no_covering_face_is_refused() -> None:
    check = check_scene_doc(_doc(_text(text="שלום עולם")))
    assert "glyphs_missing" in _codes(check.errors)


def test_emoji_do_not_count_as_missing_glyphs() -> None:
    check = check_scene_doc(_doc(_text(text="⚽ 3-1 🔥")))
    assert check.ok, check.errors
    assert check.repairs == ()


def test_text_past_the_canvas_edge_is_refused() -> None:
    check = check_scene_doc(_doc(_text(x=900)))
    assert "text_off_canvas" in _codes(check.errors)


def test_text_may_start_off_canvas_while_invisible() -> None:
    node = _text(
        keyframes={
            "x": [{"frame": 0, "value": 1400}, {"frame": 1, "value": 540}],
            "opacity": [{"frame": 0, "value": 0}, {"frame": 1, "value": 1, "easing": "hold"}],
        }
    )
    check = check_scene_doc(_doc(node))
    assert check.ok, check.errors


def test_visible_slide_in_from_off_canvas_is_refused() -> None:
    node = _text(keyframes={"x": [{"frame": 0, "value": 1400}, {"frame": 20, "value": 540}]})
    check = check_scene_doc(_doc(node))
    assert "text_off_canvas" in _codes(check.errors)


def test_text_in_the_caption_zone_is_refused() -> None:
    check = check_scene_doc(_doc(_text(y=1500)))
    assert "text_in_caption_zone" in _codes(check.errors)


def test_text_inside_a_group_uses_the_group_transform() -> None:
    group = {"id": "g", "type": "group", "x": 540, "y": 1500, "children": [_text(x=0, y=0)]}
    check = check_scene_doc(_doc(group))
    assert "text_in_caption_zone" in _codes(check.errors)


def test_small_text_is_refused() -> None:
    check = check_scene_doc(_doc(_text(size=40, scale=0.5)))
    assert "text_too_small" in _codes(check.errors)


def test_text_that_never_shows_is_refused() -> None:
    check = check_scene_doc(_doc(_text(opacity=0.3)))
    assert "text_never_visible" in _codes(check.errors)


def test_low_contrast_ink_is_repaired_to_white_on_black() -> None:
    check = check_scene_doc(
        _doc(_text(color="#333333"), background={"type": "solid", "color": "#000000"})
    )
    assert check.ok, check.errors
    assert "low_contrast" in _codes(check.repairs)
    assert check.doc.nodes[0].color == "#FFFFFF"


def test_contrast_uses_the_node_the_text_sits_on() -> None:
    card = {
        "id": "card",
        "type": "rect",
        "x": 540,
        "y": 600,
        "width": 960,
        "height": 300,
        "fill": "#FFD400",
    }
    check = check_scene_doc(_doc(card, _text(on="card", color="#FFFFFF")))
    assert check.ok, check.errors
    assert check.doc.nodes[1].color == "#000000"


def test_no_ink_reads_on_a_black_to_white_gradient() -> None:
    background = {"type": "gradient", "colors": ["#000000", "#FFFFFF"], "angle": 90}
    check = check_scene_doc(_doc(_text(), background=background))
    assert "low_contrast" in _codes(check.errors)


def test_on_must_name_an_earlier_filled_node() -> None:
    check = check_scene_doc(_doc(_text(on="missing")))
    assert "unknown_on" in _codes(check.errors)


def test_duplicate_ids_are_refused() -> None:
    check = check_scene_doc(_doc(_text(), _text(y=300)))
    assert "duplicate_id" in _codes(check.errors)


def test_groups_nested_too_deep_are_refused() -> None:
    node: dict = _rect(0)
    for depth in range(4):
        node = {"id": f"g{depth}", "type": "group", "children": [node]}
    check = check_scene_doc(_doc(node))
    assert "group_too_deep" in _codes(check.errors)


def test_raw_mapping_and_model_both_check() -> None:
    raw = _doc(_text())
    assert check_scene_doc(raw).ok
    assert check_scene_doc(SceneDoc.model_validate(raw)).ok


def test_unknown_fields_are_refused() -> None:
    check = check_scene_doc(_doc(_text(shader="void main(){}")))
    assert "invalid" in _codes(check.errors)


@pytest.mark.parametrize("path", sorted(_REFERENCES.glob("*.json")), ids=lambda p: p.stem)
def test_reference_scenes_pass_without_repairs(path: Path) -> None:
    check = check_scene_doc(json.loads(path.read_text()))
    assert check.ok, check.errors
    assert check.repairs == ()


def test_there_are_five_reference_scenes() -> None:
    assert len(list(_REFERENCES.glob("*.json"))) == 5


def test_caption_zone_matches_the_phone_caption_band() -> None:
    from app.pipeline.phone_subtitled_lanes import CAPTION_BAND_TOP_FRAC  # noqa: PLC0415
    from app.pipeline.scene_doc import CAPTION_ZONE_TOP_FRAC  # noqa: PLC0415

    assert CAPTION_ZONE_TOP_FRAC == CAPTION_BAND_TOP_FRAC
