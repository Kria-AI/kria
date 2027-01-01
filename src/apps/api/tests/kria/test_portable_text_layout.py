from unittest.mock import patch

import pytest

from app.pipeline import text_overlay_skia as cloud
from app.pipeline.canvas import Canvas
from app.pipeline.portable_text_layout import UnsupportedPortableText, compile_text_overlay

pytestmark = pytest.mark.journey("kri-548-caption-watermark")


@pytest.mark.parametrize("shaped", [False, True])
@pytest.mark.parametrize("anchor", ["left", "center", "right"])
@pytest.mark.parametrize("fixed", [False, True])
def test_compiled_runs_match_actual_cloud_layout(shaped, anchor, fixed):
    canvas = Canvas(600, 400)
    overlay = {
        "text": "AV fi İstanbul çok güzel\nA second line of text",
        "start_s": 0.2,
        "end_s": 2,
        "font_family": "Inter",
        "text_size_px": 36,
        "text_anchor": anchor,
        "vertical_anchor": "center",
        "position_x_frac": 0.4,
        "position_y_frac": 0.6,
        "letter_spacing": 0.04,
        "line_spacing": 1.2,
        "shape_text": shaped,
        "preserve_font_size": fixed,
        "text_color": "#E84A8A",
        "stroke_width": 2,
        "shadow_style": "high_visibility",
        "glow_color": "#123456",
        "glow_strength": 0.6,
        "text_gradient": {"colors": ["#FF0000", "#0000FF"], "angle_deg": 135},
    }
    layer, asset = compile_text_overlay(overlay, layer_id="test", canvas=canvas)
    with patch.object(cloud, "_draw_line_with_layers") as draw:
        import skia

        cloud._draw_overlay_on_canvas(
            skia.Surface(600, 400).getCanvas(), overlay, 0, 1.8, render_canvas=canvas
        )
    assert len(layer.runs) == draw.call_count
    assert asset.catalog == "font"
    for run, call in zip(layer.runs, draw.call_args_list, strict=True):
        _, text, x, baseline, font, color, stroke, shadow = call.args
        assert (run.text, run.x, run.baseline_y) == (text, x, baseline)
        assert run.font_size == font.getSize()
        assert run.stroke_width == stroke * 2
        assert run.letter_spacing == call.kwargs["letter_spacing_px"]
        assert run.shaped == call.kwargs["shape_text"]
        assert (run.glyphs is None) == shaped
        assert run.gradient is not None
        assert len(run.blur_layers) == 4  # two glow layers, then ambient/contact shadows
        assert [blur.sigma for blur in run.blur_layers] == [8, 20, 14, 3]
        assert run.font_asset_id == asset.id


@pytest.mark.parametrize(
    "extra",
    [
        {"effect": "dissolve-out"},
        {"emoji_prefix": "🙂"},
        # `behind_subject` is no longer refused: the phone lane stamps or strips it
        # (`tests/kria/test_text_behind_subject_phone.py`).
        {"theme_transition": {"type": "unknown"}},
        {"spans": [{"text": "hello"}]},
    ],
)
def test_compiler_refuses_treatments_it_cannot_preserve(extra):
    with pytest.raises(UnsupportedPortableText):
        compile_text_overlay(
            {"text": "Hello", "start_s": 0, "end_s": 2, **extra},
            layer_id="test",
            canvas=Canvas(600, 400),
        )


def test_normalized_motion_is_preserved_but_static_dispatch_ignores_it():
    overlay = {
        "text": "Hello",
        "start_s": 0,
        "end_s": 2,
        "effect": "pop-in",
        "motion": {"version": 2, "speed": 0.53},
    }
    layer, _ = compile_text_overlay(overlay, layer_id="test", canvas=Canvas(600, 400))
    assert layer.motion.speed == 0.53
    layer, _ = compile_text_overlay(
        {**overlay, "effect": "static"}, layer_id="test", canvas=Canvas(600, 400)
    )
    assert layer.motion is None


@pytest.mark.parametrize(
    "effect", ["fade-in", "scale-up", "slide-up", "slide-down", "pop-in", "bounce"]
)
def test_legacy_animation_keeps_its_duration_and_effect(effect):
    layer, _ = compile_text_overlay(
        {"text": "Hello", "start_s": 0.2, "end_s": 0.32, "effect": effect},
        layer_id="legacy",
        canvas=Canvas(600, 400),
    )
    assert layer.effect == ("fade-in" if effect == "pop-in" else effect)
    assert layer.motion is None
    assert layer.start == 0.2
    assert layer.end == 0.32


@pytest.mark.parametrize("rotation", [0, 23])
@pytest.mark.parametrize("glow", [0, 1])
def test_ink_reveal_bounds_match_actual_styled_cloud_clip(rotation, glow):
    overlay = {
        "text": "Hello\nA second line",
        "start_s": 0,
        "end_s": 2,
        "font_family": "Inter",
        "text_size_px": 36,
        "effect": "ink-reveal",
        "rotation_deg": rotation,
        "shadow_style": "high_visibility",
        "stroke_width": 2,
        "glow_color": "#123456",
        "glow_strength": glow,
    }
    canvas = Canvas(600, 400)
    layer, _ = compile_text_overlay(overlay, layer_id="ink", canvas=canvas)

    class Capture:
        clips = []

        def save(self):
            pass

        def restore(self):
            pass

        def translate(self, *args):
            pass

        def scale(self, *args):
            pass

        def rotate(self, *args):
            pass

        def clipRect(self, rect, **kwargs):
            self.clips.append((rect.left(), rect.top(), rect.right(), rect.bottom()))

    capture = Capture()
    with patch("app.pipeline.text_overlay_skia._draw_line_with_layers"):
        cloud._draw_centered_text(
            capture, overlay["text"], overlay, render_canvas=canvas, reveal_progress=0.5
        )
    bounds = layer.reveal_bounds
    assert bounds is not None
    assert capture.clips == [
        pytest.approx(
            (bounds.left, bounds.top, (bounds.left + bounds.right) / 2, bounds.bottom), abs=0.0001
        )
    ]


def test_dissolve_compiles_settled_text_with_explicit_seed_and_ignores_motion():
    overlay = {
        "text": "Dissolve",
        "start_s": 0,
        "end_s": 4,
        "font_family": "Inter",
        "text_size_px": 36,
    }
    static, font = compile_text_overlay(overlay, layer_id="test", canvas=Canvas(600, 400))
    dissolve, same_font = compile_text_overlay(
        {**overlay, "effect": "dissolve-out", "motion": {"version": 2, "speed": 4}},
        layer_id="test",
        canvas=Canvas(600, 400),
        dissolve_seed=138,
    )
    assert dissolve.runs == static.runs
    assert dissolve.motion is None
    assert dissolve.dissolve_seed == 138
    assert same_font == font


def test_slide_in_matches_actual_cloud_static_hold():
    import numpy as np

    canvas = Canvas(300, 200)
    overlay = {
        "text": "Hello",
        "font_family": "Inter",
        "text_size_px": 32,
        "start_s": 0,
        "end_s": 4,
        "effect": "slide-in",
        "motion": {"version": 2, "speed": 4, "exit_s": 1},
    }
    assert not cloud._is_animated(overlay)
    expected = (
        cloud._draw_frame({**overlay, "effect": "static"}, 0, 4, render_canvas=canvas)
        .toarray()
        .copy()
    )
    for time in [0, 0.2, 1, 3.9]:
        actual = cloud._draw_frame(overlay, time, 4, render_canvas=canvas).toarray().copy()
        np.testing.assert_array_equal(actual, expected)
    layer, _ = compile_text_overlay(overlay, layer_id="slide-in", canvas=canvas)
    assert layer.effect == "slide-in"
    assert layer.motion is None


def test_authored_background_has_explicit_native_geometry():
    from app.pipeline.canvas import PORTRAIT
    from app.pipeline.portable_text_layout import compile_text_overlay

    layer, _ = compile_text_overlay(
        {
            "text": "Highlight",
            "start_s": 0,
            "end_s": 2,
            "font_family": "Inter",
            "text_size_px": 72,
            "effect": "none",
            "background_color": "#00FF00",
        },
        layer_id="highlight",
        canvas=PORTRAIT,
    )
    assert layer.background is not None
    assert layer.background.color.green == 1
    assert layer.background.color.red == 0
    assert layer.background.width > 16
    assert layer.background.height > 8
    assert layer.background.radius == 4


def _karaoke_overlay(**extra) -> dict:
    words = "one two three four five".split()
    return {
        "text": " ".join(words),
        "effect": "karaoke-line",
        "start_s": 0.0,
        "end_s": 2.0,
        "font_family": "TikTok Sans",
        "text_size_px": 78,
        "position_y_frac": 0.5,
        "word_timings": [
            {"text": word, "start_s": 0.2 * i, "end_s": 0.2 * (i + 1)}
            for i, word in enumerate(words)
        ],
        **extra,
    }


def _rows(layer) -> list[list[str]]:
    rows: dict[float, list[str]] = {}
    for run in layer.runs:
        rows.setdefault(run.baseline_y, []).append(run.text)
    return [rows[baseline] for baseline in sorted(rows)]


def test_karaoke_row_sizes_pin_the_rows_and_keep_word_timing():
    """Phone captions re-break a karaoke cue around the device watermark
    (KRI-548) by naming its rows; the word order and timing are untouched."""
    canvas = Canvas(1080, 1920)
    natural, _ = compile_text_overlay(_karaoke_overlay(), layer_id="k", canvas=canvas)
    pinned, _ = compile_text_overlay(
        _karaoke_overlay(karaoke_row_sizes=[2, 3]), layer_id="k", canvas=canvas
    )

    assert _rows(natural) == [["one", "two", "three", "four", "five"]]
    assert _rows(pinned) == [["one", "two"], ["three", "four", "five"]]
    assert pinned.karaoke.starts == natural.karaoke.starts
    assert pinned.anchor_y == natural.anchor_y


@pytest.mark.parametrize("sizes", [[2, 2], [5, 1], [0, 5], [2.5, 2.5], [True, 4], "2,3", []])
def test_karaoke_row_sizes_that_do_not_partition_the_words_wrap_as_usual(sizes):
    canvas = Canvas(1080, 1920)
    natural, _ = compile_text_overlay(_karaoke_overlay(), layer_id="k", canvas=canvas)
    layer, _ = compile_text_overlay(
        _karaoke_overlay(karaoke_row_sizes=sizes), layer_id="k", canvas=canvas
    )
    assert layer == natural


def test_treatment_f_stamps_srgb_blend_and_karaoke_scrim_when_the_gate_is_open(monkeypatch):
    from app.config import settings
    from app.kria.portable_text import SCRIM_SUPPORTED_EFFECTS

    monkeypatch.setattr(settings, "informative_text_designs_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", ["textDesigns"])
    canvas = Canvas(1080, 1920)
    overlay = {
        "text": "Bright sky",
        "start_s": 0.0,
        "end_s": 1.5,
        "font_family": "Inter",
        "text_size_px": 54,
        "text_color": "#FFFFFF",
        "outline_px": 0,
        "shadow_style": "caption_hybrid_f_bright",
        "srgb_blend": True,
        "scrim": {
            "top_frac": 0.0,
            "bottom_frac": 0.40,
            "color": "#0B0E12",
            "opacity": 0.18,
            "stops": [(0.0, 0.18), (0.50, 0.12), (1.0, 0.0)],
        },
        "position_y_frac": 0.22,
    }
    layer, _ = compile_text_overlay(overlay, layer_id="caption-0", canvas=canvas)
    assert layer.srgb_blend is True
    assert layer.scrim is not None
    assert layer.scrim.top == pytest.approx(0.0)
    assert layer.scrim.height == pytest.approx(0.40 * 1920)
    assert layer.runs[0].stroke_width == 0
    assert len(layer.runs[0].blur_layers) == 3
    karaoke, _ = compile_text_overlay(
        {**_karaoke_overlay(), **{k: overlay[k] for k in ("shadow_style", "srgb_blend", "scrim")}},
        layer_id="caption-k",
        canvas=canvas,
    )
    assert "karaoke-line" in SCRIM_SUPPORTED_EFFECTS
    assert "lyric-line" in SCRIM_SUPPORTED_EFFECTS
    assert karaoke.effect == "karaoke-line"
    from app.services.client_protocol import (
        KARAOKE_LYRIC_SCRIM_PROTOCOL,
        set_client_protocol,
    )

    set_client_protocol(KARAOKE_LYRIC_SCRIM_PROTOCOL)
    karaoke, _ = compile_text_overlay(
        {**_karaoke_overlay(), **{k: overlay[k] for k in ("shadow_style", "srgb_blend", "scrim")}},
        layer_id="caption-k",
        canvas=canvas,
    )
    assert karaoke.scrim is not None
    mid, _ = compile_text_overlay(
        {k: v for k, v in overlay.items() if k != "scrim"}
        | {"shadow_style": "caption_hybrid_f_mid"},
        layer_id="caption-mid",
        canvas=canvas,
    )
    assert mid.srgb_blend is True
    assert mid.scrim is None


def test_karaoke_and_lyric_scrims_wait_for_the_supporting_client_protocol(monkeypatch):
    """Gatekeeper #2887 blocker 7: builds that already decode textDesigns still
    reject a scrim on karaoke-line / lyric-line. Those scrims need the later
    protocol; older builds keep the caption without the scrim."""
    from app.config import settings
    from app.services.client_protocol import (
        INFORMATIVE_TEXT_DESIGNS_PROTOCOL,
        KARAOKE_LYRIC_SCRIM_PROTOCOL,
        set_client_protocol,
    )

    monkeypatch.setattr(settings, "informative_text_designs_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", ["textDesigns"])
    canvas = Canvas(1080, 1920)
    overlay = {
        **_karaoke_overlay(),
        "shadow_style": "caption_hybrid_f_bright",
        "srgb_blend": True,
        "scrim": {
            "top_frac": 0.0,
            "bottom_frac": 0.40,
            "color": "#0B0E12",
            "opacity": 0.18,
            "stops": [(0.0, 0.18), (0.50, 0.12), (1.0, 0.0)],
        },
        "outline_px": 0,
        "text_color": "#FFFFFF",
    }
    set_client_protocol(INFORMATIVE_TEXT_DESIGNS_PROTOCOL)
    old, _ = compile_text_overlay(overlay, layer_id="caption-old", canvas=canvas)
    assert old.effect == "karaoke-line"
    assert old.scrim is None
    set_client_protocol(KARAOKE_LYRIC_SCRIM_PROTOCOL)
    new, _ = compile_text_overlay(overlay, layer_id="caption-new", canvas=canvas)
    assert new.scrim is not None
    lyric = {
        "text": "Bright sky",
        "effect": "lyric-line",
        "start_s": 0.0,
        "end_s": 1.5,
        "font_family": "Inter",
        "text_size_px": 54,
        "text_color": "#FFFFFF",
        "outline_px": 0,
        "shadow_style": "caption_hybrid_f_bright",
        "srgb_blend": True,
        "scrim": overlay["scrim"],
        "position_y_frac": 0.22,
        "fade": {"kind": "lyric", "in_ms": 0, "out_ms": 1500, "curve": "square"},
    }
    set_client_protocol(INFORMATIVE_TEXT_DESIGNS_PROTOCOL)
    old_lyric, _ = compile_text_overlay(lyric, layer_id="lyric-old", canvas=canvas)
    assert old_lyric.scrim is None
    set_client_protocol(KARAOKE_LYRIC_SCRIM_PROTOCOL)
    new_lyric, _ = compile_text_overlay(lyric, layer_id="lyric-new", canvas=canvas)
    assert new_lyric.scrim is not None


def test_worker_talking_compile_reads_the_caption_preview_build(monkeypatch):
    """Gatekeeper #2887: the first Talking recipe is compiled in a worker inside
    caption_preview_build, which does not call set_client_protocol. Protocol 82
    must keep the karaoke scrim; 55 and an unknown build must not."""
    from app.config import settings
    from app.pipeline.phone_captions import caption_preview_build
    from app.services.client_protocol import (
        INFORMATIVE_TEXT_DESIGNS_PROTOCOL,
        KARAOKE_LYRIC_SCRIM_PROTOCOL,
        clear_request_context,
        current_client_protocol,
    )

    monkeypatch.setattr(settings, "informative_text_designs_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", ["textDesigns"])
    canvas = Canvas(1080, 1920)
    overlay = {
        **_karaoke_overlay(),
        "shadow_style": "caption_hybrid_f_bright",
        "srgb_blend": True,
        "scrim": {
            "top_frac": 0.0,
            "bottom_frac": 0.40,
            "color": "#0B0E12",
            "opacity": 0.18,
            "stops": [(0.0, 0.18), (0.50, 0.12), (1.0, 0.0)],
        },
        "outline_px": 0,
        "text_color": "#FFFFFF",
    }
    clear_request_context()
    assert current_client_protocol() is None
    try:
        with caption_preview_build(KARAOKE_LYRIC_SCRIM_PROTOCOL):
            kept, _ = compile_text_overlay(overlay, layer_id="talking-82", canvas=canvas)
        assert kept.effect == "karaoke-line"
        assert kept.srgb_blend is True
        assert kept.scrim is not None

        with caption_preview_build(INFORMATIVE_TEXT_DESIGNS_PROTOCOL):
            older, _ = compile_text_overlay(overlay, layer_id="talking-55", canvas=canvas)
        assert older.srgb_blend is True
        assert older.scrim is None

        with caption_preview_build(None):
            unknown, _ = compile_text_overlay(overlay, layer_id="talking-none", canvas=canvas)
        assert unknown.scrim is None
    finally:
        clear_request_context()
    assert current_client_protocol() is None


@pytest.mark.parametrize(
    ("build", "blended"),
    [("older", False), ("unknown", False), ("designs", True), ("current", True)],
)
@pytest.mark.parametrize("effect", ["static", "karaoke-line"])
def test_a_worker_never_pins_caption_paint_an_old_build_cannot_decode(
    monkeypatch, build, blended, effect
):
    """Every default caption is Treatment F. A worker that stamps `srgb_blend` on one for a build
    below 55 locks that creator out of an ordinary video with a 426 (`text_designs_update_detail`).
    The caption keeps its shadows; only the undecodable keys are left out."""
    from app.config import settings
    from app.pipeline.caption_legibility import caption_hybrid_f_scrim
    from app.pipeline.phone_captions import phone_compile_build
    from app.services.client_protocol import (
        INFORMATIVE_TEXT_DESIGNS_PROTOCOL,
        KARAOKE_LYRIC_SCRIM_PROTOCOL,
        clear_request_context,
    )

    protocol = {
        "older": INFORMATIVE_TEXT_DESIGNS_PROTOCOL - 1,
        "unknown": None,
        "designs": INFORMATIVE_TEXT_DESIGNS_PROTOCOL,
        "current": KARAOKE_LYRIC_SCRIM_PROTOCOL,
    }[build]

    monkeypatch.setattr(settings, "informative_text_designs_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", ["textDesigns"])
    clear_request_context()
    overlay = {
        **_karaoke_overlay(),
        "effect": effect,
        "shadow_style": "caption_hybrid_f_bright",
        "srgb_blend": True,
        "scrim": caption_hybrid_f_scrim(0.22),
        "outline_px": 0,
    }
    with phone_compile_build(protocol):
        layer, _ = compile_text_overlay(overlay, layer_id="caption-0", canvas=Canvas(1080, 1920))
    assert bool(layer.srgb_blend) is blended
    if not blended:
        assert layer.scrim is None
    assert all(len(run.blur_layers) == 3 for run in layer.runs)
