"""A shaped line's width is measured once and kept (KRI-1669).

Caption placement shaped the same line with Skia 63 times on average: 365,251
shapings for 5,762 distinct lines in one 40-cue video. `_measure_line` now keeps
each width under what the shaping reads: typeface, size, letter spacing, text.

The ways a kept width could be wrong, each with a test below:
  1. it differs from a fresh shaping in the last bit;
  2. the key misses the size, the spacing, the typeface or the text;
  3. a typeface loaded again is taken for the one loaded before;
  4. the kept widths grow without bound in a long-lived worker;
  5. the unshaped branch, which was never slow, starts going through the store.
"""

from __future__ import annotations

import itertools
import os

import pytest
import skia

from app.pipeline import text_overlay_skia as cloud

TEXTS = [
    "Bu 7. cümle Kadıköy'ü istediler ve stat teklifi geldi",
    "IŞIK ığdır İstanbul",
    "The quick brown fox",
    "مرحبا بالعالم",
    "ok 👍🏽 done",
    "a",
]
FAMILIES = ["Inter", "Playfair Display", "Noto Sans Arabic", "TikTok Sans"]
SIZES = [24.0, 40.0, 40.5, 96.0]
SPACINGS = [0.0, 1.5, -0.5]


def typeface(family: str) -> skia.Typeface:
    return cloud._resolve_typeface_for_overlay({"font_family": family}).typeface


def fresh(font: skia.Font, text: str, spacing: float) -> float:
    paragraph = cloud._shaped_paragraph(text, font, spacing, skia.Paint(AntiAlias=True))
    return float(paragraph.LongestLine)


@pytest.fixture(autouse=True)
def empty_store():
    cloud._SHAPED_LINE_WIDTHS.clear()
    yield
    cloud._SHAPED_LINE_WIDTHS.clear()


def test_a_kept_width_is_the_freshly_shaped_width_bit_for_bit():
    for family, size, spacing, text in itertools.product(FAMILIES, SIZES, SPACINGS, TEXTS):
        face = typeface(family)
        first = cloud._measure_line(skia.Font(face, size), text, spacing, shape_text=True)
        kept = cloud._measure_line(skia.Font(face, size), text, spacing, shape_text=True)
        assert first == kept == fresh(skia.Font(face, size), text, spacing), (
            family,
            size,
            spacing,
            text,
        )


def test_a_repeated_line_is_shaped_once(monkeypatch):
    shaped = []
    real = cloud._shaped_paragraph

    def counting(text, font, spacing_px, paint):
        shaped.append(text)
        return real(text, font, spacing_px, paint)

    monkeypatch.setattr(cloud, "_shaped_paragraph", counting)
    face = typeface("Inter")
    widths = {
        cloud._measure_line(skia.Font(face, 48.0), "Kadıköy'ü istediler", 0.0, shape_text=True)
        for _ in range(50)
    }
    assert shaped == ["Kadıköy'ü istediler"]
    assert len(widths) == 1


@pytest.mark.parametrize(
    "other",
    [
        {"size": 49.0},
        {"spacing": 2.0},
        {"family": "Playfair Display"},
        {"text": "Kadıköy'ü istedile"},
    ],
    ids=lambda other: next(iter(other)),
)
def test_wrong_content_control_each_part_of_the_key_changes_the_answer(other):
    base = {"family": "Inter", "size": 48.0, "spacing": 0.0, "text": "Kadıköy'ü istediler"}

    def measure(case):
        font = skia.Font(typeface(case["family"]), case["size"])
        return cloud._measure_line(font, case["text"], case["spacing"], shape_text=True), font

    first, _ = measure(base)
    changed = {**base, **other}
    second, font = measure(changed)
    assert second == fresh(font, changed["text"], changed["spacing"])
    assert second != first


def test_a_typeface_loaded_again_is_measured_for_itself():
    inter = os.path.join(cloud.FONTS_DIR, "Inter-Bold.ttf")
    playfair = os.path.join(cloud.FONTS_DIR, "PlayfairDisplay-Bold.ttf")
    widths = []
    for path in (inter, playfair, inter):
        # Loaded and dropped each round, the way a test or a one-off script does.
        font = skia.Font(skia.Typeface.MakeFromFile(path), 64.0)
        widths.append(cloud._measure_line(font, "Hamburgefonstiv", 0.0, shape_text=True))
        assert widths[-1] == fresh(font, "Hamburgefonstiv", 0.0)
    assert widths[0] == widths[2] != widths[1]


def test_the_kept_widths_are_capped(monkeypatch):
    monkeypatch.setattr(cloud, "_SHAPED_LINE_WIDTHS_MAX", 8)
    font = skia.Font(typeface("Inter"), 40.0)
    for index in range(40):
        text = f"satır {index}"
        assert cloud._measure_line(font, text, 0.0, shape_text=True) == fresh(font, text, 0.0)
        assert len(cloud._SHAPED_LINE_WIDTHS) <= 8


def test_an_unshaped_line_never_enters_the_store():
    font = skia.Font(typeface("Inter"), 40.0)
    assert cloud._measure_line(font, "plain", 0.0) == font.measureText("plain")
    assert cloud._measure_line(font, "plain", 1.5) == pytest.approx(
        sum(font.measureText(ch) for ch in "plain") + 1.5 * 4
    )
    assert cloud._SHAPED_LINE_WIDTHS == {}
