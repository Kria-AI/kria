"""KRI-1658 + KRI-1659 (review hold, Tadic 2026-12-05): a gap the creator trimmed in the iPhone
editor keeps showing her own footage after a separate framing request in chat.

The flow under test, with nothing stubbed but the model's JSON:

1. the creator trims a background bar in the editor, which leaves a gap (her own video);
2. she re-frames herself somewhere else in the editor;
3. Save, and the edit is opened again (the chat's base is projected from the saved variant);
4. she asks chat for a different framing ("put me bottom left", "make me big again", "make me
   small for the whole video", "small in part 2", "only the picture from 4 to 7");
5. the chat draft is Saved through the real Save and the phone recipe is recompiled.

After 5 the gap must still be her own video: an ``own`` row over it and no picture under it, in
the saved lane and in the recipe the phone draws.

What step 2 writes depends on the lane (`NativeEditorSession.setSpeakerFrame` /
`writeSpeakerSectionFrame`), so there are three lanes:

 a. a lane the editor made of bars (its only layout rows are ``own`` gaps): no layout row is under
    the playhead on a picture, so the re-frame is the whole-video ``speaker_frame``;
 b. a lane laid out per part at creation (the planner's ``small`` / ``picture`` rows), re-framed
    with "This part": the row under the playhead becomes ``small`` at the new frame;
 c. the same lane re-framed with "Whole video": the ``speaker_frame`` is set, ``small`` / ``full``
    rows go, ``own`` and ``picture`` rows stay.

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
    _drawn,
    bars_job,
    chat,
    commit,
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


# name -> (the lane after steps 1 and 2, the gap she trimmed, the take's parts, a part with a
# picture that is not the gap)
LANES: dict[str, tuple[dict, tuple[float, float], list[tuple[float, float]], int]] = {
    "editor lane, whole-video frame": (
        {**copy.deepcopy(EDITOR), "speaker_frame": dict(DRAGGED)},
        (3.0, 5.0),
        [(0.0, 3.0), (3.0, 5.0), (5.0, 8.0), (8.0, DURATION)],
        1,
    ),
    "planner lane, this part": (
        _this_part(),
        (5.0, 6.0),
        [(0.0, 2.0), (2.0, 5.0), (5.0, 8.0), (8.0, DURATION)],
        2,
    ),
    "planner lane, whole video": (
        _whole_video(),
        (5.0, 6.0),
        [(0.0, 2.0), (2.0, 5.0), (5.0, 8.0), (8.0, DURATION)],
        2,
    ),
}

# KRI-1659's op is not in KRI-1658's branch: there the cases skip, so this file is the same on both.
needs_kri_1659 = pytest.mark.skipif(
    not hasattr(bars, "own_over"), reason="set_section_layout on bars is KRI-1659"
)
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
CASES = [
    pytest.param(
        lane,
        ask,
        id=f"{lane}: {ask}",
        marks=[needs_kri_1659] if "set_section_layout" in str(ASKS[ask](1)) else [],
    )
    for lane in LANES
    for ask in ASKS
]


def _saved_and_reopened(monkeypatch, lane_name: str):
    """Steps 1-3: the lane is Saved through the real editor Save; `chat` then projects its base
    from the saved variant, which is what opening the edit again does."""
    lane, gap, parts, part = LANES[lane_name]
    job = bars_job(monkeypatch, copy.deepcopy(lane))
    _variant(job)["caption_cues"] = []
    _variant(job)["speaker_sections"] = [
        {"index": n, "start_s": start, "end_s": end, "text": f"part {n}"}
        for n, (start, end) in enumerate(parts, start=1)
    ]
    saved = _variant(job)["speaker_background"]
    assert_her_own_video(saved, _drawn(job), gap), "the fixture itself must have the gap"
    return job, gap, part


def assert_her_own_video(lane: dict, drawn: tuple[list, list], gap: tuple[float, float]) -> None:
    """The gap is her own footage: an `own` row covers all of it and no picture is under it, in
    the saved lane and in what the phone recipe draws."""
    start, end = gap
    own = [
        (r["start_s"], r["end_s"]) for r in lane.get("layout_windows", []) if r["layout"] == "own"
    ]
    assert any(a <= start + 1e-6 and b >= end - 1e-6 for a, b in own), ("no own row", own, gap)
    assert not any(
        w["start_s"] < end - 1e-6 and start < w["end_s"] - 1e-6 for w in lane.get("windows", [])
    ), "a picture is under the gap"
    drawn_windows, drawn_layouts = drawn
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
    assert_her_own_video(saved, _drawn(job), gap)
    assert_lane_is_sound(saved, DURATION)


def test_the_check_notices_a_gap_drawn_over_the_hidden_fill():
    """Negative control: the lane the old `set_speaker_frame` wrote for the planner lane (every
    layout row dropped for the one corner) fails the same check."""
    lane, gap, _, _ = LANES["planner lane, this part"]
    old = {k: v for k, v in copy.deepcopy(lane).items() if k != "layout_windows"}
    old["speaker_frame"] = dict(DRAGGED)
    with pytest.raises(AssertionError, match="no own row"):
        assert_her_own_video(old, ([], []), gap)
