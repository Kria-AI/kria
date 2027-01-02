"""Texts placed in chat keep clear of what Instagram and TikTok draw over the video (KRI-1994).

Incident (2026-12-31, Montage, job aafcfec2): "move the opening title to the top, its center about
11% down" put a two-line title 7% down. Posted on Instagram, the account name and the audio line
covered its first line, and nothing in the chat had said so. "The top" itself meant 12%.

What can go wrong, written before the fix. Each is a test below:

 1. The incident: an exact spot under the account name is applied with no word about it.
 2. The creator's exact spot is silently changed.
 3. "At the top" (the named spot, alone or as part of a corner) lands under the
    account name, whatever the number of lines.
 4. A clear spot gets a warning, or a turn that does not touch the text warns about it or moves it.
 5. The chat and the iPhone editor's guide use different numbers.
 6. A text low on the right, under the like button, gets no word.
 7. Measuring a text changes it (the renderer fits a whole-pixel size and writes it back).
 8. A text already at the old top ignores "put it at the top", which the reply itself suggests.
 9. A subtitle added "below" in the same turn is drawn over the moved title.
10. A landscape video is moved or warned about.
11. Splitting a text word by word moves it, or "at the top" sends a side-aligned one to the middle.
12. "At the bottom" lands under the apps' description; a tilted text runs off the top.
13. A wide centred text gets "a little further left", which cannot work.
14. Kria puts the title at the top and its own receipt says it did not.
15. A notice survives the repair that took the move back.
16. The lines of a stacked title all land on one height.
17. Lining texts up on the left gets a comment about a height nobody asked to change.
18. An exact height that happens to be a corner's number ("12% down", "85 percent of the frame") is
    read as "the top"/"the bottom" and moved.
19. A size change of 12% in the same turn makes "at the top" an exact height.
20. Of two texts in one turn, one named and one exact, both get the same treatment.
21. "The top, on the right" loses the word when the parser turns it into numbers.
22. "8% from the left and 12% down" has the numbers of the top left corner and is moved like it.
23. "Top centre" keeps a side text's own x, so it runs off the left edge.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.kria.brief_checks import TextStyleRow, _row_at
from app.kria.plan_review import repair_compiled
from app.pipeline import platform_safe_area as area
from app.pipeline.canvas import PORTRAIT
from app.pipeline.phone_text_style import measure_box
from app.schemas.text_style_intent import LABEL_ANCHORS
from app.services.kria_editor_ops import build_editor_snapshot, compile_editor_ops
from app.services.kria_editor_ops_text import keep_text_clear_of_apps
from tests.services.test_kria_editor_ops import _job, _variant

pytestmark = pytest.mark.journey("kri-1994-text-safe-area")

TITLE = "Bu ızgarayı özel yapan ne?"
GUIDE = Path(__file__).resolve().parents[3] / "ios/Kria/Features/NativePreviewDangerZones.swift"


def _edit(ops_patch: dict, **row) -> tuple[dict, list[str]]:
    compiled = _compile([{"op": "patch_text_style", "bar_index": 0, "patch": ops_patch}], **row)
    return compiled.payload.text_elements[0], compiled.notices


def _compile(ops: list[dict], orientation: str | None = None, **row):
    variant = _variant()
    if orientation:
        variant["output_orientation"] = orientation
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
    return compile_editor_ops(_job(variant), variant, ops)


def _as_dict(row) -> dict:
    return row if isinstance(row, dict) else row.model_dump(mode="json", exclude_none=True)


def test_an_exact_spot_under_the_account_name_is_kept_and_said() -> None:
    row, notices = _edit({"position": "custom", "y_frac": 0.11})
    assert _as_dict(row)["y_frac"] == 0.11
    assert len(notices) == 1 and "account name" in notices[0] and TITLE in notices[0]


@pytest.mark.parametrize("patch", [{"position": "top"}])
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


def _box(row) -> tuple[float, float, float, float]:
    return measure_box(_as_dict(row))


@pytest.mark.parametrize(
    ("patch", "row"),
    [
        ({"position": "top"}, {"y_frac": 0.12}),
        ({"position": "top"}, {"position": "top", "x_frac": None, "y_frac": None}),
    ],
)
def test_a_text_at_the_old_top_still_moves_when_asked(patch: dict, row: dict) -> None:
    moved, notices = _edit(patch, **row)
    assert _box(moved)[1] == pytest.approx(area.SAFE_TOP, abs=0.003)
    assert notices == []


@pytest.fixture
def texts_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.kria_editor_ops._editor_capabilities",
        lambda _job, _variant: {"text_elements": True},
    )


def _say(ops: list[dict]):
    """The model's raw answer through the real parser, then the compiler. Two texts on screen."""
    variant = _variant()
    first = variant["text_elements"][0]
    first.update({"text": TITLE, "position": "custom", "x_frac": 0.3, "y_frac": 0.5})
    first.update({"size_px": 76.0, "alignment": "left", "max_width_frac": 0.6})
    other = {**first, "id": "text-2"}
    variant["text_elements"].append(other)
    other.update({"text": "Don Julio, Palermo", "position": "custom", "x_frac": 0.3})
    other.update({"y_frac": 0.6, "size_px": 48.0, "alignment": "left", "max_width_frac": 0.6})
    job = _job(variant)
    answer = {"intent": "edit", "ops": ops, "confidence": 0.95, "reply": "Done."}
    answer |= {"suggestions": [], "needs_clarification": False}
    output = EditCopilotAgent(None).parse(
        json.dumps(answer),
        EditCopilotInput(
            utterance="Move my texts",
            prior_turns=[],
            variant_snapshot=build_editor_snapshot(job, variant),
        ),
    )
    assert output.outcome == "proposed", output.rejection_reasons
    compiled = compile_editor_ops(job, variant, output.ops)
    return [_as_dict(row) for row in compiled.payload.text_elements[:2]], compiled.notices


def _style(bar: int, **patch) -> dict:
    return {"op": "patch_text_style", "bar_index": bar, "patch": patch}


@pytest.mark.usefixtures("texts_open")
def test_an_exact_height_is_not_a_named_spot() -> None:
    """What the live model sent for "down to 85 percent of the frame height" (KRI-524 capture):
    a height alone. "12% down" is its twin at the top."""
    (title, _), notices = _say([_style(0, position="custom", y_frac=0.12)])
    assert title["y_frac"] == 0.12
    assert len(notices) == 1 and "account name" in notices[0]
    (title, _), notices = _say([_style(0, position="custom", y_frac=0.85)])
    assert title["y_frac"] == 0.85


@pytest.mark.usefixtures("texts_open")
def test_a_smaller_title_at_the_top_still_clears_the_apps() -> None:
    (title, _), notices = _say([_style(0, position="top", size_px=66.9)])  # 12% smaller
    assert title["size_px"] == pytest.approx(66.9, abs=0.5)
    assert _box(title)[1] == pytest.approx(area.SAFE_TOP, abs=0.003)
    assert notices == []


@pytest.mark.usefixtures("texts_open")
@pytest.mark.parametrize("named", [0, 1])
def test_each_text_of_a_turn_follows_its_own_ask(named: int) -> None:
    exact = 1 - named
    rows, notices = _say(
        [_style(named, position="top"), _style(exact, position="custom", y_frac=0.12)]
    )
    assert _box(rows[named])[1] == pytest.approx(area.SAFE_TOP, abs=0.003)
    assert rows[exact]["y_frac"] == 0.12
    assert len(notices) == 1 and rows[exact]["text"] in notices[0]


@pytest.mark.usefixtures("texts_open")
@pytest.mark.parametrize(
    "patch",
    [
        {"position": "top", "x_frac": 0.3},  # the word with a side of its own
        {"position": "top_left"},
    ],
)
def test_the_top_with_a_side_still_clears_the_apps(patch: dict) -> None:
    (title, _), notices = _say([_style(0, **patch)])
    assert _box(title)[1] == pytest.approx(area.SAFE_TOP, abs=0.003)
    assert title["x_frac"] == patch.get("x_frac", 0.08)
    assert "named_spot" not in title
    assert notices == []


@pytest.mark.usefixtures("texts_open")
@pytest.mark.parametrize(
    ("corner", "x", "y", "side"),
    [
        ("top_left", 0.08, 0.12, "left"),
        ("top_right", 0.92, 0.12, "right"),
        ("top_center", 0.5, 0.12, "center"),
    ],
)
def test_a_corner_by_name_moves_and_the_same_numbers_stay(
    corner: str, x: float, y: float, side: str
) -> None:
    (named, _), notices = _say([_style(0, position=corner)])
    assert (named["x_frac"], named["alignment"]) == (x, side)
    assert _box(named)[1] == pytest.approx(area.SAFE_TOP, abs=0.003)
    assert _box(named)[0] >= 0
    assert notices == []
    (exact, _), notices = _say([_style(0, position="custom", x_frac=x, y_frac=y, alignment=side)])
    assert (exact["x_frac"], exact["y_frac"], exact["alignment"]) == (x, y, side)
    assert len(notices) == 1 and "account name" in notices[0]


@pytest.mark.usefixtures("texts_open")
def test_a_corner_with_a_height_of_its_own_keeps_that_height() -> None:
    (title, _), _ = _say([_style(0, position="top_left", y_frac=0.12)])
    assert title["y_frac"] == 0.12


def test_a_subtitle_added_below_clears_the_moved_title() -> None:
    compiled = _compile(
        [
            {"op": "patch_text_style", "bar_index": 0, "patch": {"position": "top"}},
            {
                "op": "add_text",
                "text": "Don Julio, Palermo",
                "start_s": 0.0,
                "end_s": 2.0,
                "below": True,
                "patch": {"size_px": 48},
            },
        ],
        size_px=90.0,
    )
    title, subtitle = compiled.payload.text_elements[0], compiled.payload.text_elements[-1]
    assert _as_dict(subtitle)["text"] == "Don Julio, Palermo"
    assert _box(subtitle)[1] >= _box(title)[3] - 0.003


@pytest.mark.parametrize("y", [0.11, 0.12])
def test_a_landscape_video_is_left_alone(y: float) -> None:
    compiled = _compile(
        [
            {
                "op": "patch_text_style",
                "bar_index": 0,
                "patch": {"position": "custom", "y_frac": y},
            }
        ],
        orientation="landscape",
    )
    assert _as_dict(compiled.payload.text_elements[0])["y_frac"] == y
    assert compiled.notices == []


def _split(patch: dict | None, **row) -> list[dict]:
    op = {
        "op": "replace_text_sequence",
        "selector": {"ids": ["text-1"]},
        "target_ids": ["text-1"],
        "expected_count": 1,
        "expected_source_text": TITLE,
        "segments": ["Bu ızgarayı", "özel yapan ne?"],
        **({"patch": patch} if patch else {}),
    }
    return [_as_dict(piece) for piece in _compile([op], **row).payload.text_elements[:2]]


def test_splitting_a_text_does_not_move_it() -> None:
    assert [piece["y_frac"] for piece in _split(None, y_frac=0.12)] == [0.12, 0.12]


def test_split_pieces_sent_to_the_top_keep_their_side() -> None:
    pieces = _split({"position": "top"}, x_frac=0.08)
    assert [piece["x_frac"] for piece in pieces] == [0.08, 0.08]
    assert all(_box(piece)[1] == pytest.approx(area.SAFE_TOP, abs=0.003) for piece in pieces)


@pytest.mark.parametrize("text", ["Kısa", TITLE])
def test_the_bottom_ends_above_what_the_apps_cover(text: str) -> None:
    row, notices = _edit(
        {"position": "bottom"}, text=text, alignment="center", x_frac=0.5, max_width_frac=0.5
    )
    bottom = _box(row)[3]
    assert bottom <= area.SAFE_BOTTOM + 0.003 and bottom > 0.8
    assert notices == []


def test_a_tilted_text_sent_to_the_top_stays_on_the_frame() -> None:
    row, _notices = _edit({"position": "top"}, rotation_deg=90.0, x_frac=0.5, alignment="center")
    row = _as_dict(row)
    assert area.turned_box(row, measure_box(row), PORTRAIT)[1] == pytest.approx(
        area.SAFE_TOP, abs=0.003
    )


def test_a_text_too_wide_to_clear_the_buttons_gets_no_advice() -> None:
    wide = {"alignment": "center", "x_frac": 0.5, "max_width_frac": 0.9, "size_px": 110.0}
    _row, notices = _edit({"position": "middle"}, text=f"{TITLE} {TITLE}", **wide)
    assert notices == []


@pytest.mark.parametrize(
    "row", [{}, {"text": f"{TITLE} {TITLE}", "size_px": 90.0, "alignment": "center", "x_frac": 0.5}]
)
def test_the_receipt_agrees_that_the_title_is_at_the_top(row: dict) -> None:
    placed = _as_dict(_edit({"position": "top"}, **row)[0])
    drawn = TextStyleRow(
        id=placed["id"],
        kind="title",
        position=placed["position"],
        alignment=placed["alignment"],
        x_frac=placed["x_frac"],
        y_frac=placed["y_frac"],
        layout_row=placed,
    )
    x, y, _align = LABEL_ANCHORS["top"]
    assert _row_at(drawn, x, y) is True
    low = replace(drawn, y_frac=0.6, layout_row={**placed, "y_frac": 0.6})
    assert _row_at(low, x, y) is False


def test_a_notice_goes_with_the_move_a_repair_took_back() -> None:
    compiled = _compile(
        [
            {
                "op": "patch_text_style",
                "bar_index": 0,
                "patch": {"position": "custom", "y_frac": 0.11},
            }
        ]
    )
    assert len(compiled.notices) == 1
    compiled = replace(compiled, before={"text_elements": [{"id": "x"}], **compiled.before})
    repaired, report = repair_compiled(compiled, ["clips"])
    assert report and repaired.notices == []


def test_the_lines_of_a_stacked_title_keep_their_distance() -> None:
    lines = [
        {"id": "guided-title", "text": "Bu ızgarayı", "y_frac": 0.50, "x_frac": 0.06},
        {"id": "guided-title-line-2", "text": "özel yapan ne?", "y_frac": 0.56, "x_frac": 0.06},
    ]
    rows = [
        {**line, "start_s": 0, "end_s": 2, "size_px": 76.0, "position": "top", "alignment": "left"}
        for line in lines
    ]
    for row in rows:
        row.pop("y_frac"), row.pop("x_frac")
    state = SimpleNamespace(
        text=rows,
        notices=[],
        notice_texts={},
        asked_places={row["id"]: ("top", 0.06) for row in rows},
        variant={},
        job=None,
    )
    keep_text_clear_of_apps(state, lines)
    assert rows[1]["y_frac"] - rows[0]["y_frac"] == pytest.approx(0.06, abs=1e-4)
    assert measure_box(rows[0])[1] == pytest.approx(area.SAFE_TOP, abs=0.003)


@pytest.mark.parametrize("y", [0.05, 0.93])
@pytest.mark.parametrize("same_height", [False, True])
def test_a_side_move_gets_no_word_about_the_height(y: float, same_height: bool) -> None:
    patch = {"position": "custom", "x_frac": 0.08, **({"y_frac": y} if same_height else {})}
    row, notices = _edit(patch, y_frac=y)
    assert _as_dict(row)["y_frac"] == y
    assert notices == []


def test_a_side_move_after_a_height_keeps_the_word_about_the_height() -> None:
    compiled = _compile(
        [
            {"op": "patch_text_style", "bar_index": 0, "patch": {"position": "custom", **move}}
            for move in ({"y_frac": 0.11}, {"x_frac": 0.08})
        ]
    )
    assert len(compiled.notices) == 1
