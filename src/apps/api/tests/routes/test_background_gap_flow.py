"""KRI-1659 on the review hold of #2559 + #2563 (Tadic, 2026-12-05): a gap the creator trimmed
in the iPhone editor keeps showing her own footage after a separate framing request in chat.

This is the flow of `test_a_trimmed_gap_survives_a_reframe_a_save_a_reopen_and_a_chat_framing_ask`
(KRI-1658, `test_background_bars_chat_ops.py`), run with its own steps (`editor_save`,
`_reopened`) on more lanes and with the asks KRI-1659's op answers. Nothing is stubbed but the
model's JSON:

1. the creator trims a background bar in the editor, which leaves a gap (her own video), and Saves;
2. she re-frames herself somewhere else in the editor and Saves again;
3. the edit is opened again: the saved lane, the lane rebuilt from the pinned phone recipe and
   the recipe itself all still have the gap;
4. she asks chat for a different framing ("put me bottom left", "make me big again", "make me
   small for the whole video", "small in part 2", "only the picture from 2.5 to 7");
5. the chat draft is Saved through the real Save and the phone recipe is recompiled.

After 5 the gap must still be her own video: an ``own`` row over it and no picture under it, in
the saved lane, in the lane rebuilt from the recipe and in what the phone draws.

What step 2 writes depends on the lane (`NativeEditorSession.setSpeakerFrame` /
`writeSpeakerSectionFrame`), so there are four lanes:

 a. a lane the editor made of bars (its only layout rows are ``own`` gaps): no layout row is under
    the playhead on a picture, so the re-frame is the whole-video ``speaker_frame``;
 b. a lane laid out per part at creation (the planner's ``small`` / ``picture`` rows), re-framed
    with "This part": the row under the playhead becomes ``small`` at the new frame;
 c. the same lane re-framed with "Whole video": the ``speaker_frame`` is set, ``small`` / ``full``
    rows go, ``own`` and ``picture`` rows stay;
 d. KRI-1658's own case: the editor's lane with a ``small`` row at her frame over one picture.

Ways this can go wrong, written down before the change:

 1. "one corner for the whole video" (`set_speaker_frame`) drops every layout row because the lane
    has a ``small`` or ``picture`` row, and the gap shows her in the corner over the hidden fill;
 2. "small for the whole video" (`set_section_layout` with no part named) writes ``small`` over
    the gap for the same reason;
 3. a stretch named in seconds that crosses the gap covers the gap with it;
 4. "make me big again" (`clear_speaker_frame`) takes the gap's ``own`` row away with the rest;
 5. a layout change on another part re-writes or merges the gap's row away;
 6. the saved lane is right but the recompiled recipe draws something else in the gap;
 7. the fix keeps the gap by refusing the whole ask, so the framing she asked for is not done
    anywhere.
"""

from __future__ import annotations

import copy

import pytest

from app.agents.editor_ops_v2 import background as bars
from tests.agents.test_background_bars_parity import assert_lane_is_sound
from tests.routes.test_background_bars_chat_ops import (
    DURATION,
    EDITOR,
    PLANNED,
    REFRAMED,
    _drawn,
    _reopened,
    bars_job,
    chat,
    commit,
    editor_save,
)
from tests.routes.test_speaker_background_editor import _variant

# The frame the creator dragged herself to in step 2 (not one of the named corners).
DRAGGED = {"width_fraction": 0.5, "x_fraction": 0.3, "y_fraction": 0.3}


def _trimmed_planner_lane() -> dict:
    """Step 1 on the planner's lane: the second picture (5-8 s) now starts at 6 s, as a drag of
    its left edge does in the editor (`retime_bar` is the port of that edit)."""
    return bars.retime_bar(copy.deepcopy(PLANNED), 1, 6.0, 8.0, DURATION)


def _this_part() -> dict:
    lane = _trimmed_planner_lane()
    row = next(r for r in lane["layout_windows"] if r["layout"] == "small")
    row["speaker_frame"] = dict(DRAGGED)
    return lane


def _whole_video() -> dict:
    lane = _trimmed_planner_lane()
    lane["layout_windows"] = [
        r for r in lane["layout_windows"] if r["layout"] not in ("small", "full")
    ]
    lane["speaker_frame"] = dict(DRAGGED)
    return lane


# name -> (the lane after step 1, the lane after step 2, the gap she trimmed, the take's parts,
# a part with a picture that is not the gap)
EDITOR_PARTS = [(0.0, 3.0), (3.0, 5.0), (5.0, 8.0), (8.0, DURATION)]
PLANNER_PARTS = [(0.0, 2.0), (2.0, 5.0), (5.0, 8.0), (8.0, DURATION)]
LANES: dict[str, tuple[dict, dict, tuple[float, float], list[tuple[float, float]], int]] = {
    "editor lane, whole-video frame": (
        EDITOR,
        {**copy.deepcopy(EDITOR), "speaker_frame": dict(DRAGGED)},
        (3.0, 5.0),
        EDITOR_PARTS,
        1,
    ),
    "editor lane, a small row": (EDITOR, REFRAMED, (3.0, 5.0), EDITOR_PARTS, 1),
    "planner lane, this part": (
        _trimmed_planner_lane(),
        _this_part(),
        (5.0, 6.0),
        PLANNER_PARTS,
        2,
    ),
    "planner lane, whole video": (
        _trimmed_planner_lane(),
        _whole_video(),
        (5.0, 6.0),
        PLANNER_PARTS,
        2,
    ),
}

ASKS = {
    "one corner for the whole video": lambda part: {
        "op": "set_speaker_frame",
        "preset": "small_bottom_left",
    },
    "big again": lambda part: {"op": "clear_speaker_frame"},
    "small for the whole video": lambda part: {
        "op": "set_section_layout",
        "speaker_layout": "small",
        "preset": "small_top_left",
    },
    "small in another part": lambda part: {
        "op": "set_section_layout",
        "speaker_layout": "small",
        "preset": "small_top_left",
        "section_numbers": [part],
    },
    "the picture alone across the gap": lambda part: {
        "op": "set_section_layout",
        "speaker_layout": "picture",
        "start_s": 2.5,
        "end_s": 7.0,
    },
}
CASES = [pytest.param(lane, ask, id=f"{lane}: {ask}") for lane in LANES for ask in ASKS]


def _saved_and_reopened(monkeypatch, lane_name: str):
    """Steps 1-3: two editor Saves through the real Save, then the edit as it is opened again."""
    trimmed, reframed, gap, parts, part = LANES[lane_name]
    job = bars_job(monkeypatch, copy.deepcopy(trimmed))
    _variant(job)["caption_cues"] = []
    _variant(job)["speaker_sections"] = [
        {"index": n, "start_s": start, "end_s": end, "text": f"part {n}"}
        for n, (start, end) in enumerate(parts, start=1)
    ]
    assert_her_own_video(job, gap)
    editor_save(job, reframed)
    assert_her_own_video(job, gap)
    return job, gap, part


def _gap_problem(lane: dict, gap: tuple[float, float]) -> str | None:
    start, end = gap
    own = [
        (r["start_s"], r["end_s"]) for r in lane.get("layout_windows", []) if r["layout"] == "own"
    ]
    if not any(a <= start + 1e-6 and b >= end - 1e-6 for a, b in own):
        return f"no own row over the gap {gap}: {own}"
    if any(
        w["start_s"] < end - 1e-6 and start < w["end_s"] - 1e-6 for w in lane.get("windows", [])
    ):
        return f"a picture is under the gap {gap}"
    return None


def assert_her_own_video(job, gap: tuple[float, float]) -> None:
    """The gap is her own footage: an `own` row covers all of it and no picture is under it, in
    the saved lane, in the lane rebuilt from the pinned recipe and in what the phone draws."""
    start, end = gap
    assert _gap_problem(_variant(job)["speaker_background"], gap) is None
    assert _gap_problem(_reopened(job), gap) is None
    drawn_windows, drawn_layouts = _drawn(job)
    assert any(
        a <= start + 1e-6 and b >= end - 1e-6 and layout == "own" for a, b, layout in drawn_layouts
    ), ("the recipe does not draw her own video in the gap", drawn_layouts, gap)
    assert not any(a < end - 1e-6 and start < b - 1e-6 for a, b in drawn_windows)


@pytest.mark.parametrize(("lane_name", "ask_name"), CASES)
def test_a_trimmed_gap_keeps_her_own_video_after_a_separate_framing_request(
    monkeypatch, lane_name, ask_name
):
    job, gap, part = _saved_and_reopened(monkeypatch, lane_name)
    before = copy.deepcopy(_variant(job)["speaker_background"])
    parsed, compiled = chat(job, ASKS[ask_name](part))
    # 7: the ask is done, not refused to protect the gap.
    assert parsed.outcome == "proposed", (parsed.outcome, parsed.reply)
    saved = commit(job, compiled)
    assert saved != before, "the framing request changed nothing"
    assert_her_own_video(job, gap)
    assert_lane_is_sound(saved, DURATION)


def test_the_check_notices_a_gap_drawn_over_the_hidden_fill(monkeypatch):
    """Negative control: the lane `set_section_layout` wrote before this change for "small for the
    whole video" on the planner's lane (one `small` row over everything, the gap included) is
    Saved the same way and fails the same check."""
    job, gap, _ = _saved_and_reopened(monkeypatch, "planner lane, this part")
    old = copy.deepcopy(_variant(job)["speaker_background"])
    old["layout_windows"] = [
        {"start_s": 0.0, "end_s": DURATION, "layout": "small", "speaker_frame": dict(DRAGGED)}
    ]
    editor_save(job, old)
    with pytest.raises(AssertionError):
        assert_her_own_video(job, gap)
    assert "no own row over the gap" in _gap_problem(_variant(job)["speaker_background"], gap)
