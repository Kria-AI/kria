"""KRI-1703 device fixture: server-compiled captions on the caption guides, for the iPhone check.

The phone's editor preview compiles captions itself (`NativeEditorRenderCompiler`), but the saved
video is drawn from the recipe the server compiles (`phone_captions.compile_caption_layers`). The
creator sees the first and posts the second, so both must put a caption at the same place.

``src/apps/ios/Tests/Fixtures/KRI1703CaptionAlignment.json`` holds, for Center, Left and Right on a
portrait and a landscape canvas, the caption layers the server compiles for one short, one medium
and one wrapped cue from the ``caption_editor_style`` the iPhone writes for that alignment (the
guide x, a stored width of 0.68, the low default height 0.78). ``CaptionAlignmentParityTests``
(KriaTests) compiles the same edit with the phone compiler, exports both through the phone engine
and measures every cue's ink in the preview, the preview's own export and the saved-video export.

Failure modes, written before the code (after fix #2 of KRI-1703):
  (a) a centred cue's ink leaves the frame centre on either compiler;
  (b) a left- or right-aligned cue leaves its guide, so short and long cues do not share one edge;
  (c) the left guide reaches into the Kria mark's keep-out on a portrait canvas, so the saved video
      pushes every left caption right of the mark while the preview keeps it on the guide, and
      whether that happens depends on how low and long the cues are;
  (d) the guides stop being mirrored, or the server's and the phone's guide numbers drift apart;
  (e) a landscape caption is placed with portrait numbers.

KRI-1844 adds ``y_cases``: the same caption at 0.30, 0.50, 0.70 and 0.78 of the frame height,
once as the lane-wide spot alone (``caption_margin_v`` here, ``caption_meta.y_frac`` on the
phone, as a chat move or the height slider leaves a variant without a stored style y) and once
as the style's own ``position_y_frac``. Failure modes, written before the code:
  (f) the phone hangs a lane-wide y from the block's bottom edge while the saved video centres
      the block on it, so the preview sits about half a line higher than the saved video;
  (g) the style y stops meaning the block's centre on either side;
  (h) a y at the top or middle of the band is clamped or lifted differently on the two sides.

This module checks (a)-(h) on the server side and regenerates the fixture; the iPhone test checks
the same on rendered frames. Regenerate after a deliberate compiler change, on macOS::

    cd src/apps/api && .venv/bin/python -m tests.pipeline.test_caption_alignment_fixture
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from app.services.editor_limits import CAPTION_SIZE_EARLIER_MAX_PX, CAPTION_SIZE_MAX_PX

FIXTURE = (
    Path(__file__).resolve().parents[5] / "src/apps/ios/Tests/Fixtures/KRI1703CaptionAlignment.json"
)
_CANVASES = {"portrait": (1080, 1920), "landscape": (1920, 1080)}
_ALIGNMENTS = ("center", "left", "right")
# A short, a medium and a wrapped cue: the sizes that drifted apart in KRI-1703.
_CUE_TEXTS = [
    "Merhaba!",
    "Simit ve çay fiyatları uygun",
    "Simit ve çay fiyatları uygun değil mi, bugün hepsi burada, hemen gel",
]
# Each piece of a cue split in time (KRI-632) must outlast the device test's 0.5 s rest offset.
_CUE_SPACING_S = 3.0
_CUE_DURATION_S = 2.8
# The low default spot (`_place_default_caption`), level with the mark on a portrait canvas.
_POSITION_Y = 0.78
_STORED_WIDTH = 0.68
# The most outline and size the caption look accepts (`caption_look_from_variant`), the
# default outline, and the top before KRI-1779 raised it.
_MAX_OUTLINE_PX = 12
_DEFAULT_OUTLINE_PX = 0
_MAX_SIZE_PX = CAPTION_SIZE_MAX_PX
_EARLIER_MAX_SIZE_PX = CAPTION_SIZE_EARLIER_MAX_PX
# Ink against an anchor: a zero-stroke glyph's side bearing. CoreText and FreeType both leave
# "Merhaba!" about 7-8 px inside the right guide; a cue pushed off its guide moves by tens of
# pixels. The iPhone alignment check uses the same 10 px edge slack.
_EDGE_TOLERANCE_PX = 10.0
_CENTRE_TOLERANCE_PX = 4.0
_POSITION_TOLERANCE_PX = 0.5
# KRI-1844: the heights a creator reaches with "a little up" from the low default, and the top
# and middle of the band. A lane y round-trips through a whole-pixel MarginV.
_Y_FRACS = (0.30, 0.50, 0.70, 0.78)
_Y_SHAPES = ("lane", "style")
_MARGIN_ROUNDING_PX = 1.0
# Ink centre against the block centre: cap height and descenders are not symmetric about the
# line box. A block hung from its bottom edge is about half a line (40+ px) off.
_Y_INK_CENTRE_TOLERANCE_PX = 16.0


def _cues() -> list[dict[str, Any]]:
    return [
        {
            "text": text,
            "start_s": index * _CUE_SPACING_S,
            "end_s": index * _CUE_SPACING_S + _CUE_DURATION_S,
        }
        for index, text in enumerate(_CUE_TEXTS)
    ]


def _editor_style(alignment: str) -> dict[str, Any]:
    """What the iPhone stores after Position Left / Center / Right on every caption."""
    from app.pipeline.phone_captions import CaptionGuides

    return {
        "alignment": alignment,
        "position_x_frac": CaptionGuides.x_for(alignment),
        "position_y_frac": _POSITION_Y,
        "max_width_frac": _STORED_WIDTH,
    }


def _y_case(shape: str, y_frac: float) -> dict[str, Any]:
    """One caption height as the server stores it (``variant``) and the phone reads it
    (``caption_meta``). ``lane``: the spot is only the lane-wide y, beside a stored style that
    has no y of its own (a variant made before generations stored the y, after a chat move or
    the height slider). ``style``: the style's own y, as new generations store it."""
    from app.pipeline.captions import y_frac_to_margin_v

    style = {
        key: value for key, value in _editor_style("center").items() if key != "position_y_frac"
    }
    if shape == "lane":
        variant = {"caption_margin_v": y_frac_to_margin_v(y_frac), "caption_editor_style": style}
        meta = {"style": "sentence", "y_frac": y_frac, "appearance": style}
    else:
        style = {**style, "position_y_frac": y_frac}
        variant = {"caption_editor_style": style}
        meta = {"style": "sentence", "appearance": style}
    return {
        "name": f"y-{shape}-{y_frac:.2f}",
        "shape": shape,
        "y_frac": y_frac,
        "variant": variant,
        "caption_meta": meta,
    }


def build_fixture() -> dict[str, Any]:
    """The fixture as the current compiler produces it on this platform."""
    from app.kria.render_assets import RenderAssetManifest
    from app.pipeline import phone_captions

    guides = phone_captions.CaptionGuides
    cases = []
    y_cases = []
    fonts: dict[str, Any] = {}
    for orientation, (width, height) in _CANVASES.items():
        for alignment in _ALIGNMENTS:
            style = _editor_style(alignment)
            look = phone_captions.caption_look_from_variant({"caption_editor_style": style})
            layers = phone_captions.compile_caption_layers(
                _cues(), canvas_width=width, canvas_height=height, look=look
            )
            fonts.update(phone_captions.caption_font_assets(layers))
            cases.append(
                {
                    "name": f"{orientation}-{alignment}",
                    "orientation": orientation,
                    "canvas": {"width": width, "height": height},
                    "alignment": alignment,
                    "caption_editor_style": style,
                    "keepout": list(phone_captions.watermark_keepout_rect(width, height)),
                    "layers": [layer.model_dump(mode="json") for layer in layers],
                }
            )
    width, height = _CANVASES["portrait"]
    for shape in _Y_SHAPES:
        for y_frac in _Y_FRACS:
            case = _y_case(shape, y_frac)
            look = phone_captions.caption_look_from_variant(case["variant"])
            # Two cues keep the eight saved-video exports short on the device test.
            layers = phone_captions.compile_caption_layers(
                _cues()[:2], canvas_width=width, canvas_height=height, look=look
            )
            fonts.update(phone_captions.caption_font_assets(layers))
            y_cases.append(
                {
                    **case,
                    "canvas": {"width": width, "height": height},
                    "cue_count": 2,
                    "layers": [layer.model_dump(mode="json") for layer in layers],
                }
            )
    manifest = RenderAssetManifest(assets=tuple(fonts[key] for key in sorted(fonts)))
    return {
        "about": (
            "KRI-1703: server-compiled phone caption layers on the caption guides. Generated by "
            "src/apps/api/tests/pipeline/test_caption_alignment_fixture.py; do not edit by hand."
        ),
        "generated_on": sys.platform,
        "guides": {
            "left_edge": guides.LEFT_EDGE,
            "center": guides.CENTER,
            "right_edge": guides.RIGHT_EDGE,
            "side_width": guides.SIDE_WIDTH,
        },
        "cues": _cues(),
        "asset_manifest": manifest.model_dump(mode="json"),
        "cases": cases,
        "y_cases": y_cases,
    }


def _ink_box(layer: dict[str, Any]) -> tuple[float, float, float, float]:
    """Left, top, right and bottom ink edge of a compiled layer, as the device draws its
    positioned glyphs."""
    from app.kria.portable_text import PortableTextLayer
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.phone_captions import CAPTION_FONT_FAMILY, caption_ink_box

    typeface = cloud._resolve_typeface_for_overlay({"font_family": CAPTION_FONT_FAMILY}).typeface
    boxes = [
        box
        for run in PortableTextLayer.model_validate(layer).runs
        if (box := caption_ink_box(run, typeface)) is not None
    ]
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _ink(layer: dict[str, Any]) -> tuple[float, float]:
    """Left and right ink edge of a compiled layer."""
    left, _, right, _ = _ink_box(layer)
    return left, right


def _lines(layer: dict[str, Any]) -> list[str]:
    rows: dict[float, list[str]] = {}
    for run in layer["runs"]:
        rows.setdefault(run["baseline_y"], []).append(run["text"])
    return [" ".join(rows[baseline]) for baseline in sorted(rows)]


def test_the_guides_are_mirrored_about_the_frame_centre() -> None:
    from app.pipeline.phone_captions import CaptionGuides

    assert CaptionGuides.CENTER == 0.5
    assert CaptionGuides.LEFT_EDGE + CaptionGuides.RIGHT_EDGE == pytest.approx(1.0)
    assert CaptionGuides.SIDE_WIDTH == pytest.approx(
        CaptionGuides.RIGHT_EDGE - CaptionGuides.LEFT_EDGE
    )


@pytest.mark.parametrize("orientation", sorted(_CANVASES))
def test_the_left_guide_clears_the_mark_for_the_largest_caption_look(orientation: str) -> None:
    """The saved video moves a left caption whose ink meets the mark's keep-out right of it
    (`_make_room_for_watermark`); the preview never does. A guide that already clears the mark,
    with a first glyph inked up to `_LEFT_EDGE_SAFETY_EM` left of its origin, is never moved, so
    both agree. That holds at every outline up to the earlier 160 px top, and at the default
    outline up to the largest size.

    KRI-1779: the largest sizes with an outline past about 8 px clear a slightly smaller overhang
    (0.085 em at 240 px and 12 px on a portrait canvas). Should such a glyph meet the mark, the
    saved video moves the caption by at most the gap below, inside the edge tolerance every cue is
    held to on its guide (`test_every_cue_sits_on_its_guide_in_the_saved_video`)."""
    from app.pipeline.phone_captions import (
        _LEFT_EDGE_SAFETY_EM,
        CaptionGuides,
        watermark_keepout_rect,
    )

    width, height = _CANVASES[orientation]
    keepout_right = watermark_keepout_rect(width, height)[2]

    def ink_left(outline: float, size: float) -> float:
        return CaptionGuides.LEFT_EDGE * width - outline - _LEFT_EDGE_SAFETY_EM * size

    for outline in range(_MAX_OUTLINE_PX + 1):
        clear = ink_left(outline, _EARLIER_MAX_SIZE_PX)
        assert clear >= keepout_right, (orientation, outline, clear, keepout_right)
    clear = ink_left(_DEFAULT_OUTLINE_PX, _MAX_SIZE_PX)
    assert clear >= keepout_right, (orientation, clear, keepout_right)
    gap = keepout_right - ink_left(_MAX_OUTLINE_PX, _MAX_SIZE_PX)
    assert gap <= _EDGE_TOLERANCE_PX, (orientation, gap)


@pytest.fixture(scope="module")
def fresh() -> dict[str, Any]:
    return json.loads(json.dumps(build_fixture()))


def test_every_cue_sits_on_its_guide_in_the_saved_video(fresh: dict[str, Any]) -> None:
    """Short, medium and wrapped cues share one centre line, one left edge or one right edge."""
    guides = fresh["guides"]
    for case in fresh["cases"]:
        width = case["canvas"]["width"]
        assert case["layers"], case["name"]
        for layer in case["layers"]:
            left, right = _ink(layer)
            where = (case["name"], layer["id"], _lines(layer), round(left, 1), round(right, 1))
            if case["alignment"] == "center":
                assert abs((left + right) / 2 - width / 2) <= _CENTRE_TOLERANCE_PX, where
            elif case["alignment"] == "left":
                assert abs(left - guides["left_edge"] * width) <= _EDGE_TOLERANCE_PX, where
            else:
                assert abs(right - guides["right_edge"] * width) <= _EDGE_TOLERANCE_PX, where


def test_every_caption_height_is_the_block_centre_in_the_saved_video(
    fresh: dict[str, Any],
) -> None:
    """(g) + (h): whether the spot is the lane y alone or the style's own y, the saved video
    centres every caption block on it, at the top and middle of the band too."""
    for case in fresh["y_cases"]:
        expected = case["y_frac"] * case["canvas"]["height"]
        assert len(case["layers"]) >= case["cue_count"], case["name"]
        for layer in case["layers"]:
            _, top, _, bottom = _ink_box(layer)
            where = (case["name"], layer["id"], _lines(layer), round(top), round(bottom), expected)
            assert abs(layer["anchor_y"] - expected) <= _MARGIN_ROUNDING_PX, where
            # The ink straddles the spot. A block hung from its bottom edge would end at it.
            centre = (top + bottom) / 2
            assert abs(centre - expected) <= _Y_INK_CENTRE_TOLERANCE_PX, where


def test_fixture_matches_the_caption_compiler(fresh: dict[str, Any]) -> None:
    assert FIXTURE.exists(), "run this module as a script to generate the fixture"
    shared = json.loads(FIXTURE.read_text())
    for key in ("guides", "cues", "asset_manifest"):
        assert shared[key] == fresh[key], f"{key} drifted; regenerate deliberately"
    assert [case["name"] for case in shared["cases"]] == [case["name"] for case in fresh["cases"]]
    assert [case["name"] for case in shared.get("y_cases", [])] == [
        case["name"] for case in fresh["y_cases"]
    ], "y_cases drifted; regenerate"
    for old, new in zip(shared["y_cases"], fresh["y_cases"], strict=True):
        for key in ("shape", "y_frac", "variant", "caption_meta", "canvas", "cue_count"):
            assert old[key] == new[key], f"{old['name']}/{key} drifted; regenerate"
        for a, b in zip(old["layers"], new["layers"], strict=True):
            assert abs(a["anchor_y"] - b["anchor_y"]) <= _POSITION_TOLERANCE_PX, (
                old["name"],
                a["id"],
            )
    for old, new in zip(shared["cases"], fresh["cases"], strict=True):
        for key in ("orientation", "canvas", "alignment", "caption_editor_style", "keepout"):
            assert old[key] == new[key], f"{old['name']}/{key} drifted; regenerate"
        words = lambda layers: " ".join(" ".join(_lines(x)) for x in layers).split()  # noqa: E731
        assert words(old["layers"]) == words(new["layers"]), f"{old['name']} words drifted"
        # Skia measures through CoreText on macOS and FreeType on Linux, which can move a line
        # break, so the exact layout is pinned only on the platform that generated it.
        if sys.platform == shared["generated_on"]:
            assert len(old["layers"]) == len(new["layers"]), f"{old['name']} split drifted"
            for a, b in zip(old["layers"], new["layers"], strict=True):
                assert _lines(a) == _lines(b), (old["name"], a["id"])
                for run_a, run_b in zip(a["runs"], b["runs"], strict=True):
                    for key in ("x", "baseline_y"):
                        assert abs(run_a[key] - run_b[key]) <= _POSITION_TOLERANCE_PX, (
                            old["name"],
                            a["id"],
                            run_a["text"],
                            key,
                        )


if __name__ == "__main__":  # pragma: no cover - regeneration entry point
    for key, value in {
        "STORAGE_BUCKET": "nova-test",
        "STORAGE_PROVIDER": "gcs",
        "DATABASE_URL": "postgresql://postgres:postgres@localhost:5432/nova_test",
    }.items():
        os.environ.setdefault(key, value)
    FIXTURE.write_text(json.dumps(build_fixture(), indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {FIXTURE}")
