"""KRI-1659: "where you are in each part" (`set_section_layout`) on a lane made of bars, and a
plain colour on a colour nothing shows, end to end.

Follow-up to KRI-1658 (`test_background_bars_chat_ops.py`, whose job, chat turn and Save these
tests reuse): the lane is Saved through the real editor Save, then one chat turn runs with nothing
stubbed but the model's JSON, through the real parser, compile, Save and recompiled phone recipe.

Ways this can go wrong, written down before the change:

 1. `own` over a picture leaves the picture's window under the `own` row: it is invisible, and
    the editor's next bar edit (`normalizeBars`) takes the row off, so the picture comes back;
 2. `own` over part of a picture takes the whole picture away, or leaves a piece under half a
    second that the Save refuses or that flashes;
 3. `own` in the middle of a picture loses the part after it (it must become two bars), or the
    extra bar passes the 40 the wire allows;
 4. `own` over the last picture leaves a lane of nothing but her own take and a hidden fill (the
    background must go, as removing the last bar does);
 5. the hidden fill still names a picture no bar shows any more, so the Save pins bytes for
    nothing or refuses;
 6. `small`, `full` or `picture` over a gap the creator made in the editor shows her over the
    hidden fill: a picture she never put there;
 7. a stretch that is part gap, part picture is all or nothing: the part with a picture is
    refused too, or the gap is covered;
 8. the refusal of 6 also hits a lane that lays her out per part (the planner's, KRI-1558), where
    "make me smaller in part 1" over her own opening must stay done;
 9. the refusal is judged on the saved lane although an earlier op of the same reply put
    pictures on that stretch;
10. `own` over a stretch that already is her own take says it changed something;
11. a lane that is NOT made of bars (a fill that shows) is treated as one;
12. a plain colour changes a colour fill that is hidden under pictures, and the reply says done;
13. that colour question can never be answered: "replace them all" is refused again;
14. the refusal reaches a Turkish or German creator in English;
15. with the sections gate closed anything changes: the snapshot, the prompt, or what the ops
    write (the pin in `test_background_bars_chat_ops.py` still has to hold).
"""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from app.agents.editor_ops_v2 import background as bars
from app.config import settings
from app.kria import copy_catalog
from app.kria.reply_language import reply_language_for
from app.services.kria_editor_ops import KriaEditorOpError
from app.services.kria_editor_ops_diff import describe_diff
from tests.agents.test_background_bars_parity import assert_lane_is_sound
from tests.routes.test_background_bars_chat_ops import (
    DURATION,
    EDITOR,
    PLANNED,
    A,
    B,
    C,
    _close,
    _drawn,
    _layouts,
    _own,
    _snapshot,
    _spans,
    _w,
    bars_job,
    chat,
    commit,
)
from tests.routes.test_speaker_background_editor import _recipe, _variant
from tests.routes.test_speaker_sections_editor import CORNER

# The take's parts as the worker recorded them, cut where the EDITOR lane changes: part 2 is the
# gap the creator made (her own video), the others have a picture.
PARTS = [
    {"index": 1, "start_s": 0.0, "end_s": 3.0, "text": "the start"},
    {"index": 2, "start_s": 3.0, "end_s": 5.0, "text": "just me"},
    {"index": 3, "start_s": 5.0, "end_s": 8.0, "text": "the beach"},
    {"index": 4, "start_s": 8.0, "end_s": DURATION, "text": "the end"},
]
# A plain colour that pictures hide: two bars tile the video over it.
COLOUR_HIDDEN = {
    "kind": "color",
    "color": "#0000FF",
    "windows": [_w(A, 0.0, 5.0), _w(B, 5.0, DURATION)],
}
# The same colour with her own video in a gap the creator made: still nothing shows it.
COLOUR_HIDDEN_WITH_A_GAP = {
    "kind": "color",
    "color": "#0000FF",
    "windows": [_w(A, 0.0, 3.0), _w(B, 5.0, DURATION)],
    "layout_windows": [_own(3.0, 5.0)],
}
# The colour shows from 5 s on, so it is not hidden.
COLOUR_SHOWS = {"kind": "color", "color": "#0000FF", "windows": [_w(A, 0.0, 5.0)]}


def parts_job(monkeypatch, lane: dict | None = EDITOR, *, colour: bool = False):
    """`bars_job` whose take has the four PARTS (the worker's recorded list, no caption words)."""
    job = bars_job(monkeypatch, lane, colour=colour)
    _variant(job)["caption_cues"] = []
    _variant(job)["speaker_sections"] = copy.deepcopy(PARTS)
    return job


def said(compiled) -> list[str]:
    """What the chat's "Done: ..." line names (`describe_diff` over the compiled diff)."""
    diff = compiled.diff
    return describe_diff(diff.entries, live_text_count=diff.live_text_count, limit=None)


def _layout(speaker_layout: str, **where) -> dict:
    return {"op": "set_section_layout", "speaker_layout": speaker_layout, **where}


def _after_the_editors_next_bar_edit(lane: dict) -> dict:
    """The lane as the iPhone editor leaves it after any bar edit (`normalizeBars`, which the
    parity fixture holds the server port to)."""
    out = copy.deepcopy(lane)
    bars.normalize_bars(out, DURATION)
    return out


# ------------------------------------------------------------- 1, 2, 5. her own take over a picture


def test_her_own_take_over_a_picture_trims_it_and_the_picture_stays_gone(monkeypatch):
    job = parts_job(monkeypatch)
    # From 1 s to 6 s: the end of A, the gap, and the start of B.
    parsed, compiled = chat(job, _layout("own", start_s=1, end_s=6))
    assert parsed.outcome == "proposed"
    assert compiled.changes == ["Put you full screen from 1s to 6s"]
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(A, 0.0, 1.0), (B, 6.0, 8.0), (C, 8.0, DURATION)]
    assert _layouts(saved) == [(1.0, 6.0, "own")]
    assert_lane_is_sound(saved, DURATION)
    assert _drawn(job) == ([(0.0, 1.0), (6.0, 8.0), (8.0, DURATION)], [(1.0, 6.0, "own")])
    # 1: the editor's next bar edit changes nothing, so no picture comes back.
    assert _after_the_editors_next_bar_edit(saved) == saved


def test_the_control_what_the_op_wrote_before_brings_the_picture_back():
    """The negative control of the test above: the lane `set_section_layout` used to write (the
    `own` row laid over the windows) is what the editor's next bar edit undoes."""
    before_this_change = {**copy.deepcopy(EDITOR), "layout_windows": [_own(1.0, 6.0)]}
    with pytest.raises(AssertionError, match="a window under own"):
        assert_lane_is_sound(before_this_change, DURATION)
    repaired = _after_the_editors_next_bar_edit(before_this_change)
    assert _layouts(repaired) == [(3.0, 5.0, "own")], "her own take is back to the gap only"
    assert _spans(repaired["windows"]) == _spans(EDITOR["windows"]), "and the pictures show again"


def test_her_own_take_in_a_named_part_takes_that_parts_picture_away(monkeypatch):
    job = parts_job(monkeypatch)
    parsed, compiled = chat(job, _layout("own", section_numbers=[3]))
    assert parsed.outcome == "proposed"
    assert said(compiled) == ["Changed the pictures behind you", "Put you full screen in part 3"]
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(A, 0.0, 3.0), (C, 8.0, DURATION)]
    assert _layouts(saved) == [(3.0, 8.0, "own")], "one row with the gap before it"
    assert_lane_is_sound(saved, DURATION)


def test_a_piece_under_half_a_second_goes_with_it_and_the_hidden_fill_moves_on(monkeypatch):
    job = parts_job(monkeypatch)
    # 0.3 s of A would be left: no bar that short can be Saved, so A goes whole.
    _, compiled = chat(job, _layout("own", start_s=0.3, end_s=5))
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(B, 5.0, 8.0), (C, 8.0, DURATION)]
    assert _layouts(saved) == [(0.0, 5.0, "own")], "2: her own take covers the leftover too"
    assert saved["media_id"] == B, "5: the hidden fill names a picture a bar still shows"
    assert_lane_is_sound(saved, DURATION)
    # The reply names the change she sees, not the placeholder that moved under it.
    assert "Put a new picture behind you" not in said(compiled)


# ------------------------------------------------------------- 3. inside one picture


def test_her_own_take_inside_a_picture_leaves_two_bars_of_it(monkeypatch):
    job = parts_job(monkeypatch)
    _, compiled = chat(job, _layout("own", start_s=6, end_s=7))
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [
        (A, 0.0, 3.0),
        (B, 5.0, 6.0),
        (B, 7.0, 8.0),
        (C, 8.0, DURATION),
    ]
    assert {w["source_start_s"] for w in saved["windows"]} == {0.0}
    assert _layouts(saved) == [(3.0, 5.0, "own"), (6.0, 7.0, "own")]
    assert_lane_is_sound(saved, DURATION)
    assert _drawn(job)[0] == [(0.0, 3.0), (5.0, 6.0), (7.0, 8.0), (8.0, DURATION)]


def test_more_bars_than_the_wire_holds_is_refused_in_words(monkeypatch):
    job = parts_job(monkeypatch)
    # Forty pictures (the most the wire holds) on a 30 s video; cutting the first in two would
    # make forty-one. Not Saved first: only what the op may write is asked.
    crowded = {
        "media_id": A,
        "kind": "image",
        "source_start_s": 0.0,
        "windows": [_w(A, 0.0, 9.5), *(_w(B, 9.5 + i * 0.5, 10.0 + i * 0.5) for i in range(39))],
        "layout_windows": [_own(29.0, 30.0)],
    }
    monkeypatch.setitem(_variant(job), "duration_s", 30.0)
    monkeypatch.setitem(_variant(job), "speaker_background", crowded)
    assert _snapshot(job)["background"]["fill_hidden"] is True
    with pytest.raises(KriaEditorOpError, match="more pieces than fit"):
        chat(job, _layout("own", start_s=2, end_s=3))
    # Trimming its end makes no new bar, so that is fine.
    _, compiled = chat(job, _layout("own", start_s=9, end_s=9.5))
    assert len(compiled.payload.speaker_background.windows) == 40


# ------------------------------------------------------------- 4. the last picture


def test_her_own_take_over_every_picture_removes_the_background(monkeypatch):
    job = parts_job(monkeypatch)
    parsed, compiled = chat(job, _layout("own"))
    assert parsed.outcome == "proposed"
    assert compiled.changes == [
        "Put you full screen for the whole video, so nothing is behind you now"
    ]
    assert said(compiled) == ["Removed the background behind you"]
    assert "speaker_background" in compiled.payload.model_fields_set
    assert compiled.payload.speaker_background is None
    assert commit(job, compiled) is None
    assert _recipe(job).speaker_background is None


# ------------------------------------------------------------- 10. nothing to change


def test_her_own_take_where_she_already_is_says_so(monkeypatch):
    job = parts_job(monkeypatch)
    with pytest.raises(KriaEditorOpError, match="already like that"):
        chat(job, _layout("own", section_numbers=[2]))


# ------------------------------------------------------------- 6, 14. a gap has no picture


@pytest.mark.parametrize("speaker_layout", ["small", "full", "picture"])
def test_a_gap_the_creator_made_is_not_drawn_over_the_hidden_fill(monkeypatch, speaker_layout):
    job = parts_job(monkeypatch)
    parsed, compiled = chat(job, _layout(speaker_layout, section_numbers=[2]))
    assert parsed.ops == [] and compiled is None
    assert parsed.outcome == "unsupported"
    assert parsed.reply == bars.NO_PICTURE_THERE
    assert "Background tool" in parsed.reply
    assert [(r["op"], r["reason"]) for r in parsed.rejection_reasons] == [
        ("set_section_layout", "capability_unavailable")
    ]


def test_the_refusal_is_in_the_creators_language(monkeypatch):
    job = parts_job(monkeypatch)
    with reply_language_for("tr"):
        turkish, _ = chat(job, _layout("small", start_s=3, end_s=5))
    assert turkish.reply == bars.NO_PICTURE_THERE_TR
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    german_text = copy_catalog.translate("de", bars.NO_PICTURE_THERE)
    assert german_text and german_text != bars.NO_PICTURE_THERE
    with reply_language_for("de"):
        german, _ = chat(job, _layout("small", start_s=3, end_s=5))
    assert german.reply == german_text


# ------------------------------------------------------------- 7. part gap, part picture


def test_small_for_the_whole_video_lands_on_the_pictures_and_leaves_the_gap(monkeypatch):
    job = parts_job(monkeypatch)
    parsed, compiled = chat(job, _layout("small"))
    assert parsed.outcome == "proposed"
    assert parsed.reply.endswith(bars.ONLY_WHERE_A_PICTURE_IS)
    assert compiled.changes == [
        "Made you small in the corner for the whole video, where a photo or video is behind you"
    ]
    # The reply names the parts that changed, never "the whole video".
    assert said(compiled) == ["Made you small in the bottom-right corner in parts 1, 3, 4"]
    saved = commit(job, compiled)
    assert _layouts(saved) == [(0.0, 3.0, "small"), (3.0, 5.0, "own"), (5.0, DURATION, "small")]
    assert all(
        row["speaker_frame"] == CORNER
        for row in saved["layout_windows"]
        if row["layout"] == "small"
    )
    assert _spans(saved["windows"]) == _spans(EDITOR["windows"])
    assert_lane_is_sound(saved, DURATION)
    assert _drawn(job)[1] == [(0.0, 3.0, "small"), (3.0, 5.0, "own"), (5.0, DURATION, "small")]


def test_the_picture_alone_across_a_gap_shows_only_where_a_picture_is(monkeypatch):
    job = parts_job(monkeypatch)
    _, compiled = chat(job, _layout("picture", start_s=2, end_s=6))
    saved = commit(job, compiled)
    assert _layouts(saved) == [(2.0, 3.0, "picture"), (3.0, 5.0, "own"), (5.0, 6.0, "picture")]
    assert_lane_is_sound(saved, DURATION)


def test_a_stretch_with_a_picture_all_the_way_adds_no_note(monkeypatch):
    job = parts_job(monkeypatch)
    parsed, compiled = chat(job, _layout("small", section_numbers=[3, 4]))
    assert parsed.reply == "Done."
    assert compiled.changes == ["Made you small in the corner in those parts"]
    assert _layouts(commit(job, compiled)) == [(3.0, 5.0, "own"), (5.0, DURATION, "small")]


def test_a_piece_a_hair_under_half_a_second_in_floating_point_still_counts(monkeypatch):
    job = parts_job(monkeypatch)
    # 0.7 - 0.2 is 0.49999999999999994. Not Saved: the editor never leaves 0.2 s bare.
    lane = {**copy.deepcopy(EDITOR), "windows": [_w(A, 0.2, 5.0), _w(B, 5.0, DURATION)]}
    lane.pop("layout_windows")
    monkeypatch.setitem(_variant(job), "speaker_background", lane)
    parsed, compiled = chat(job, _layout("small", start_s=0, end_s=0.7))
    assert parsed.outcome == "proposed"
    rows = compiled.payload.speaker_background.layout_windows
    assert [(r.start_s, r.end_s, r.layout) for r in rows] == [(0.2, 0.7, "small")]
    assert compiled.changes == [
        "Made you small in the corner from 0s to 0.7s, where a photo or video is behind you"
    ]


@pytest.mark.parametrize("order", [(1, 2), (2, 1)], ids=["picture first", "gap first"])
def test_two_asks_in_one_reply_are_judged_the_same_in_either_order(monkeypatch, order):
    """Part 1 has a picture, part 2 is the gap: whichever comes first, part 1 is done and part 2
    is refused (the first ask's row must not turn the lane into one "laid out per part")."""
    job = parts_job(monkeypatch)
    parsed, compiled = chat(job, *(_layout("small", section_numbers=[n]) for n in order))
    assert [op["section_numbers"] for op in parsed.ops] == [[1]]
    assert bars.NO_PICTURE_THERE in parsed.reply
    assert _layouts(commit(job, compiled)) == [(0.0, 3.0, "small"), (3.0, 5.0, "own")]


# ------------------------------------------------------------- 8. the planner's parts


def test_a_lane_laid_out_per_part_still_makes_her_small_over_her_own_opening(monkeypatch):
    """KRI-1558: on the planner's lane "make me smaller in part 1" is done, with the lane's
    picture behind her. Only a lane whose layout rows are all the editor's gaps refuses."""
    job = parts_job(monkeypatch, PLANNED)
    assert _snapshot(job)["background"]["fill_hidden"] is True
    parsed, compiled = chat(job, _layout("small", start_s=0, end_s=2))
    assert parsed.outcome == "proposed" and parsed.reply == "Done."
    saved = commit(job, compiled)
    assert _layouts(saved)[0] == (0.0, 5.0, "small")
    assert _spans(saved["windows"]) == _spans(PLANNED["windows"])


def test_her_own_take_over_a_planner_part_takes_its_picture_away_too(monkeypatch):
    job = parts_job(monkeypatch, PLANNED)
    _, compiled = chat(job, _layout("own", start_s=2, end_s=5))
    assert said(compiled) == ["Changed the pictures behind you", "Put you full screen in part 2"]
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(B, 5.0, 8.0)]
    assert _layouts(saved) == [(0.0, 5.0, "own"), (5.0, 8.0, "picture"), (8.0, DURATION, "own")]
    assert saved["media_id"] == B
    assert_lane_is_sound(saved, DURATION)
    assert _after_the_editors_next_bar_edit(saved) == saved


def test_which_lanes_read_as_the_editors_gaps_and_which_keep_the_per_part_rule(monkeypatch):
    """The lane has no marker for who made a gap, so the reading is by shape, the same one
    `set_speaker_frame` uses (KRI-1658). Each line here is a consequence a reviewer may want to
    change, so each is pinned."""
    # Once chat has laid her out on one stretch, the lane is "laid out per part": a later ask
    # on the gap follows KRI-1558's rule (the fill shows behind her) on the next turn.
    job = parts_job(monkeypatch)
    _, compiled = chat(job, _layout("small", section_numbers=[1]))
    commit(job, compiled)
    parsed, compiled = chat(job, _layout("small", section_numbers=[2]))
    assert parsed.outcome == "proposed"
    assert _layouts(commit(job, compiled))[0] == (0.0, 5.0, "small")
    # The planner's lane after "put me back full screen" has only `own` rows left, so it reads
    # as the editor's: her own opening is not drawn over the hidden fill any more.
    job = parts_job(monkeypatch, PLANNED)
    _, compiled = chat(job, {"op": "clear_speaker_frame"})
    assert _layouts(commit(job, compiled)) == [(0.0, 2.0, "own"), (8.0, DURATION, "own")]
    parsed, _ = chat(job, _layout("small", start_s=0, end_s=2))
    assert parsed.reply == bars.NO_PICTURE_THERE
    # A lane with no picture bar at all is not the editor's (it removes the background with the
    # last bar): chat hid her own fill under her own take, and can show it again.
    fill_only = {"media_id": A, "kind": "image", "source_start_s": 0.0}
    job = parts_job(monkeypatch, fill_only)
    _, compiled = chat(job, _layout("own"))
    assert _layouts(commit(job, compiled)) == [(0.0, DURATION, "own")]
    assert _snapshot(job)["background"]["fill_hidden"] is True
    with pytest.raises(KriaEditorOpError, match="already like that"):
        chat(job, _layout("own", section_numbers=[1]))
    parsed, compiled = chat(job, _layout("small"))
    assert parsed.outcome == "proposed" and parsed.reply == "Done."
    assert _layouts(commit(job, compiled)) == [(0.0, DURATION, "small")]


# ------------------------------------------------------------- 9. an earlier op of the same reply


def test_pictures_an_earlier_op_put_there_count(monkeypatch):
    """The saved lane has her own video from 3 s to 5 s; the first op of the reply puts pictures
    over the whole video, so the second is not refused for a gap that is gone."""
    job = parts_job(monkeypatch)
    parsed, compiled = chat(
        job,
        {"op": "set_background_sequence", "asset_ids": [B, C]},
        _layout("small", section_numbers=[2]),
    )
    assert [op["op"] for op in parsed.ops] == ["set_background_sequence", "set_section_layout"]
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(B, 0.0, 5.0), (C, 5.0, DURATION)]
    assert _layouts(saved) == [(3.0, 5.0, "small")]
    assert_lane_is_sound(saved, DURATION)


def test_a_gap_an_earlier_op_made_is_refused_by_the_editor_in_the_same_words(monkeypatch):
    """The other way round: the snapshot shows a picture from 5 s to 6 s, the first op moves it
    away, and the compile (the runtime's per-op check) refuses the second in plain words."""
    job = parts_job(monkeypatch)
    with pytest.raises(KriaEditorOpError) as refusal:
        chat(
            job,
            {"op": "retime_background_window", "window_index": 2, "start_s": 6, "end_s": 8},
            _layout("small", start_s=5, end_s=6),
        )
    assert str(refusal.value) == bars.NO_PICTURE_THERE


# ------------------------------------------------------------- 11. a fill that shows


def test_a_lane_whose_fill_shows_is_handled_as_before(monkeypatch):
    tail = {"media_id": A, "kind": "image", "source_start_s": 0.0, "windows": [_w(B, 0.0, 6.0)]}
    job = parts_job(monkeypatch, tail)
    assert "fill_hidden" not in _snapshot(job)["background"]
    # Small over the tail: the fill is a picture she put behind the whole video.
    parsed, compiled = chat(job, _layout("small", start_s=6, end_s=DURATION))
    assert parsed.outcome == "proposed" and parsed.reply == "Done."
    assert _layouts(commit(job, compiled)) == [(6.0, DURATION, "small")]
    # Her own take over the window: the rows are written as they always were.
    job = parts_job(monkeypatch, tail)
    _, compiled = chat(job, _layout("own", start_s=2, end_s=5))
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(B, 0.0, 6.0)]
    assert _layouts(saved) == [(2.0, 5.0, "own")]


# ------------------------------------------------------------- 12, 13. a colour nothing shows


@pytest.mark.parametrize(
    "lane", [COLOUR_HIDDEN, COLOUR_HIDDEN_WITH_A_GAP], ids=["under pictures", "with a gap"]
)
def test_a_colour_on_a_colour_that_pictures_hide_asks_instead_of_saying_done(monkeypatch, lane):
    job = parts_job(monkeypatch, lane, colour=True)
    assert "fill_hidden" not in _snapshot(job)["background"], "the snapshot keeps its shape"
    parsed, compiled = chat(job, {"op": "set_background_color", "color": "white"})
    assert parsed.outcome == "clarification" and parsed.needs_clarification
    assert parsed.ops == [] and compiled is None
    assert parsed.reply == bars.FILL_HIDDEN_QUESTION


def test_the_answer_replace_them_all_works_on_a_hidden_colour_too(monkeypatch):
    job = parts_job(monkeypatch, COLOUR_HIDDEN, colour=True)
    parsed, compiled = chat(
        job,
        {"op": "remove_background"},
        {"op": "set_background_color", "color": "white"},
        say="replace all of them",
    )
    assert parsed.outcome == "proposed"
    assert commit(job, compiled) == {"kind": "color", "color": "#FFFFFF"}
    layer = _recipe(job).speaker_background
    assert layer.uses_color and layer.color == "#FFFFFF" and not layer.windows


def test_a_colour_after_an_op_that_uncovered_the_colour_is_set(monkeypatch):
    """The snapshot says pictures hide the colour; the first op of the reply takes one away, so
    the colour shows there and the second op is not answered with the question."""
    job = parts_job(monkeypatch, COLOUR_HIDDEN, colour=True)
    parsed, compiled = chat(
        job,
        {"op": "remove_background_window", "window_index": 2},
        {"op": "set_background_color", "color": "white"},
    )
    assert parsed.outcome == "proposed"
    assert [op["op"] for op in parsed.ops] == ["remove_background_window", "set_background_color"]
    saved = commit(job, compiled)
    assert saved["color"] == "#FFFFFF"
    assert _spans(saved["windows"]) == [(A, 0.0, 5.0)]


def test_a_colour_that_shows_somewhere_is_changed_as_before(monkeypatch):
    job = parts_job(monkeypatch, COLOUR_SHOWS, colour=True)
    parsed, compiled = chat(job, {"op": "set_background_color", "color": "white"})
    assert parsed.outcome == "proposed"
    saved = commit(job, compiled)
    assert saved["color"] == "#FFFFFF"
    assert _spans(saved["windows"]) == [(A, 0.0, 5.0)]


def test_a_colour_after_an_op_that_hid_the_colour_is_refused_in_words(monkeypatch):
    """The parser saw a colour that showed; the first op tiles the video with pictures over it."""
    job = parts_job(monkeypatch, COLOUR_SHOWS, colour=True)
    with pytest.raises(KriaEditorOpError, match="has nowhere to show"):
        chat(
            job,
            {"op": "set_background_sequence", "asset_ids": [B, C]},
            {"op": "set_background_color", "color": "white"},
        )


# ------------------------------------------------------------- the reply after a hidden swap


def test_removing_the_fills_own_picture_is_not_called_a_new_picture(monkeypatch):
    """KRI-1658's `remove_background_window` moves the hidden fill the same way; the reply named
    it "Put a new picture behind you" although nothing she sees is new."""
    job = parts_job(monkeypatch, PLANNED)
    _, compiled = chat(job, {"op": "remove_background_window", "window_index": 1})
    assert compiled.payload.speaker_background.media_id == B
    assert said(compiled) == ["Changed the pictures behind you", "Put you full screen in part 2"]


def test_the_control_a_fill_that_shows_is_still_called_a_new_picture(monkeypatch):
    fill_only = {"media_id": A, "kind": "image", "source_start_s": 0.0}
    job = parts_job(monkeypatch, fill_only)
    _, compiled = chat(job, {"op": "set_background", "asset_id": B})
    assert said(compiled) == ["Put a new picture behind you"]


# ------------------------------------------------------------- 15. the gate closed

# sha256 of what a chat turn writes for these asks with the sections gate closed
# (`_closed_gate_record`), computed on 639744f61 (KRI-1658, the commit this change starts from).
# Closing the gate by the flag or by an older app build gives the same record.
CLOSED_GATE_SHA256 = "6780b02b6e08a8dc0a7c85a109e8e25bfd1f76cd42c2a0b97837ba9167c166f6"


def _closed_gate_record(job) -> dict:
    record: dict = {}
    for name, ops in {
        "own": [_layout("own", start_s=1, end_s=6)],
        "small_gap": [_layout("small", start_s=3, end_s=5)],
        "colour": [{"op": "set_background_color", "color": "white"}],
    }.items():
        parsed, compiled = chat(job, *ops)
        record[name] = {
            "outcome": parsed.outcome,
            "reply": parsed.reply,
            "rejections": parsed.rejection_reasons,
            "changes": compiled.changes if compiled else None,
            "said": said(compiled) if compiled else None,
            "document": (
                compiled.payload.speaker_background.model_dump(exclude_none=True)
                if compiled and compiled.payload.speaker_background is not None
                else None
            ),
        }
    return record


def _digest(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, default=str).encode()).hexdigest()


@pytest.mark.parametrize("how", ["flag_off", "old_build"])
def test_gate_closed_is_byte_identical_to_before(monkeypatch, how):
    records = {}
    for name, lane in {"editor": EDITOR, "colour": COLOUR_HIDDEN}.items():
        job = bars_job(monkeypatch, lane, colour=True)
        _close(monkeypatch, how)
        # None of the new rules is even consulted while the gate is closed.
        for helper in ("own_over", "_span_parts", "_colour_fill_hidden", "is_bars_shaped"):
            monkeypatch.setattr(bars, helper, lambda *_, **__: pytest.fail("consulted"))
        records[name] = _closed_gate_record(job)
        monkeypatch.undo()
    # What the ops did before, spelled out: the per-part op is not offered at all, and the
    # colour changes the hidden fill and keeps every picture.
    for name in ("editor", "colour"):
        assert records[name]["own"]["document"] is None
        assert records[name]["small_gap"]["document"] is None
    assert records["colour"]["colour"]["document"]["color"] == "#FFFFFF"
    assert records["colour"]["colour"]["document"]["windows"] == COLOUR_HIDDEN["windows"]
    assert _digest(records) == CLOSED_GATE_SHA256


def test_the_gate_open_is_what_makes_the_difference(monkeypatch):
    """The other side of the pin: the same record with the gate open carries each new answer."""
    editor = _closed_gate_record(bars_job(monkeypatch, EDITOR, colour=True))
    assert _spans(editor["own"]["document"]["windows"]) == [
        (A, 0.0, 1.0),
        (B, 6.0, 8.0),
        (C, 8.0, DURATION),
    ]
    assert editor["small_gap"]["reply"] == bars.NO_PICTURE_THERE
    colour = _closed_gate_record(bars_job(monkeypatch, COLOUR_HIDDEN, colour=True))
    assert colour["colour"]["outcome"] == "clarification"
    assert colour["colour"]["reply"] == bars.FILL_HIDDEN_QUESTION
