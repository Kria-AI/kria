"""Texts placed in chat keep clear of what Instagram and TikTok draw over the video (KRI-1994).

Incident (2026-12-31, Montage, job aafcfec2): "move the opening title to the top, its center about
11% down" put a two-line title 7% down. Posted on Instagram, the account name and the audio line
covered its first line, and nothing in the chat had said so. "The top" itself meant 12%.

What can go wrong, written before the fix. Each is a test below:

 1. The incident: an exact spot under the account name is applied with no word about it.
 2. The creator's exact spot is silently changed.
 3. "At the top" (the named spot, or the 0.12 the chat model is taught for it) lands under the
    account name, whatever the number of lines.
 4. A clear spot gets a warning, or a turn that does not touch the text warns about it or moves it.
 5. The chat and the iPhone editor's guide use different numbers.
 6. A text low on the right, under the like button, gets no word.
 7. Measuring a text changes it (the renderer fits a whole-pixel size and writes it back).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.pipeline import platform_safe_area as area
from app.pipeline.phone_text_style import measure_box
from app.services.kria_editor_ops import compile_editor_ops
from tests.services.test_kria_editor_ops import _job, _variant

TITLE = "Bu ızgarayı özel yapan ne?"
GUIDE = Path(__file__).resolve().parents[3] / "ios/Kria/Features/NativePreviewDangerZones.swift"


def _edit(ops_patch: dict, **row) -> tuple[dict, list[str]]:
    variant = _variant()
    variant["text_elements"][0].update(
        {
            "text": TITLE,
            "position": "custom",
            "x_frac": 0.06,
            "y_frac": 0.64896,
            "size_px": 76.0,
            "alignment": "left",
            "max_width_frac": 0.68,
            "font_family": "Montserrat Bold",
            **row,
        }
    )
    op = {"op": "patch_text_style", "bar_index": 0, "patch": ops_patch}
    compiled = compile_editor_ops(_job(variant), variant, [op])
    return compiled.payload.text_elements[0], compiled.notices


def _as_dict(row) -> dict:
    return row if isinstance(row, dict) else row.model_dump(mode="json", exclude_none=True)


def test_an_exact_spot_under_the_account_name_is_kept_and_said() -> None:
    row, notices = _edit({"position": "custom", "y_frac": 0.11})
    assert _as_dict(row)["y_frac"] == 0.11
    assert len(notices) == 1 and "account name" in notices[0] and TITLE in notices[0]


@pytest.mark.parametrize("patch", [{"position": "top"}, {"position": "custom", "y_frac": 0.12}])
@pytest.mark.parametrize(
    "text", ["Kısa", TITLE, "Bu ızgarayı özel yapan şey nedir, biliyor musun?"]
)
def test_the_top_starts_below_what_the_apps_cover(patch: dict, text: str) -> None:
    row, notices = _edit(patch, text=text)
    top = measure_box(_as_dict(row))[1]
    assert top == pytest.approx(area.SAFE_TOP, abs=0.003)
    assert _as_dict(row)["x_frac"] == 0.06  # "the top" says a height: the text keeps its side
    assert notices == []


def test_a_clear_spot_gets_no_word() -> None:
    row, notices = _edit({"position": "custom", "y_frac": 0.25})
    assert _as_dict(row)["y_frac"] == 0.25 and notices == []


def test_a_turn_that_leaves_the_place_alone_neither_moves_nor_warns() -> None:
    row, notices = _edit({"color": "#FFFFFF"}, y_frac=0.12)
    assert _as_dict(row)["y_frac"] == 0.12 and notices == []


def test_a_text_under_the_like_button_is_said() -> None:
    _row, notices = _edit(
        {"position": "custom", "x_frac": 0.95, "y_frac": 0.6, "alignment": "right"}
    )
    assert len(notices) == 1 and "like and share" in notices[0]


def test_the_numbers_are_the_iphone_guides() -> None:
    swift = dict(
        re.findall(r"static let (\w+): CGFloat = ([\d.]+)", GUIDE.read_text(encoding="utf-8"))
    )
    assert area.SAFE_TOP == float(swift["top"])
    assert area.SAFE_BOTTOM == pytest.approx(1 - float(swift["bottom"]))
    assert area.BUTTON_COLUMN_TOP == float(swift["buttonColumnTop"])
    assert area.BUTTON_COLUMN_LEFT == pytest.approx(1 - float(swift["buttonColumnRight"]))


def test_measuring_a_text_leaves_its_size_as_asked() -> None:
    for patch in ({"position": "top", "size_px": 91.2}, {"y_frac": 0.3, "size_px": 91.2}):
        row, _notices = _edit(patch)
        assert _as_dict(row)["size_px"] == 91.2
