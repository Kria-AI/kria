"""KRI-1659: a background gap left empty on purpose stays empty after a per-part layout ask in
chat, its Save and a reopen.

Review ask (Tadic, #prs 2026-12-11, on #2559 and the PR stacked on it): "verify that an
intentionally empty background gap stays empty after Save/reopen before merging." KRI-1658's flow
(`test_background_gap_save_reopen_postgres.py`) proves it for the five chat ops that PR taught
about bars. This file runs the same flow, with that file's own steps (`_save`, `_chat`,
`_reopen`), for the op this PR owns: `set_section_layout` ("make me small in part 3", "only the
picture from 2.5 to 7", "just me in part 3").

Real Postgres and the handlers the iPhone app calls: the editor Save route, the chat turn
(`submit_turn`, then the worker task `run_kria_turn`), the job read the editor reopens with and
the device-render read the phone draws from. Only the model's answer is written by hand (no model
call) and no storage is touched.

The lane is the editor's: picture A 0-3 s, a gap she trimmed at 3-5 s (her own take), picture B
5-8 s, picture C 8-10 s; the fill is A, which nothing shows. Her take has four parts on the same
boundaries, so part 2 is the gap and part 3 is the picture after it.

Ways the gap can be lost, written down before the test:

 1. "small" / "full" / "picture" on the part next to the gap rewrites the layout rows and the
    gap's ``own`` row goes with them, so the hidden fill shows in the gap;
 2. the same ask for the whole video, or for a stretch in seconds that crosses the gap, covers
    the gap with it: she is drawn small over the hidden fill there;
 3. the ask aimed at the gap itself is done instead of refused, so the gap is no longer her own
    take; or it is refused but something is saved anyway;
 4. "just me" on the part next to the gap leaves that picture under the new ``own`` row: the
    lane says gap, the editor's next bar edit uncovers the picture again;
 5. "just me" from inside the gap into the next picture moves the gap's start or drops it;
 6. the chat turn runs in the worker, where there is no request: the sections gate reads closed
    there, the lane is not read as bars, and the op writes its row over the gap as it did
    before this change;
 7. the draft the editor shows is right, but the Save of that draft, or the recipe it pins,
    is not: the phone draws a picture in the gap, or the lane and the recipe disagree;
 8. the ask is "done" only in the lane: the recipe does not draw the layout she asked for on the
    part she named;
 9. the gap is kept by refusing every ask, so nothing she asks for next to the gap is done;
10. the lane does not survive what comes next: a Save that does not send the background, or
    the reopened lane Saved back after one more bar edit in the editor;
11. the check is blind: the lane this op wrote before the change passes it (the control).
"""

from __future__ import annotations

import copy

import pytest

from app.agents.editor_ops_v2 import background as bars
from app.agents.editor_ops_v2.background import NO_PICTURE_THERE
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.kria.portable_speaker_background import SPEAKER_FRAME_PRESETS
from app.models import Job
from app.services.client_protocol import clear_request_context
from tests.integration.test_background_gap_save_reopen_postgres import (
    GAP,
    _chat,
    _reopen,
    _save,
    _seed,
    assert_the_gap_is_empty,
    assert_the_lane_keeps_the_gap,
)
from tests.routes.test_background_bars_chat_ops import DURATION, EDITOR, A, B, C, _spans
from tests.routes.test_section_layout_bars_chat_ops import PARTS, _layout

TOP_LEFT = SPEAKER_FRAME_PRESETS["small_top_left"]


@pytest.fixture(autouse=True)
def _runtime(monkeypatch):
    """The runtime switches `_chat` needs, as the file it comes from sets them."""
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    clear_request_context()
    yield
    clear_request_context()


def _seed_with_parts(monkeypatch):
    """`_seed`, with the take's four parts recorded on the job as the worker records them."""
    case = _seed(monkeypatch)
    with sync_session() as db:
        job = db.get(Job, case.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        (variant,) = [v for v in plan["variants"] if v.get("variant_id") == "subtitled"]
        variant["caption_cues"] = []
        variant["speaker_sections"] = copy.deepcopy(PARTS)
        job.assembly_plan = plan
        db.commit()
    return case


def _rows(lane: dict) -> list[tuple[float, float, str]]:
    return [(r["start_s"], r["end_s"], r["layout"]) for r in lane.get("layout_windows", [])]


def _drawn_rows(layer) -> list[tuple[float, float, str]]:
    return [(r.start, r.end, r.layout) for r in layer.layout_windows or ()]


def _after_one_more_bar_edit(lane: dict) -> dict:
    """The reopened lane after the creator pulls the last picture's end back by one second in
    the editor (`retime_bar` is the port of that drag, `normalizeBars` included)."""
    last = len(lane["windows"]) - 1
    start = lane["windows"][last]["start_s"]
    return bars.retime_bar(copy.deepcopy(lane), last, start, DURATION - 1.0, DURATION)


# said, the model's op, the layout rows the saved lane must have, the bars it must have, the gap
# after the ask, what the chat's "Done: ..." line tells her
DONE = {
    "small on the part after the gap": (
        "make me small in the top left in part 3",
        _layout("small", preset="small_top_left", section_numbers=[3]),
        [(3.0, 5.0, "own"), (5.0, 8.0, "small")],
        [(A, 0.0, 3.0), (B, 5.0, 8.0), (C, 8.0, DURATION)],
        GAP,
        "Made you small in the corner in that part",
    ),
    "the picture alone on the part before the gap": (
        "show only the picture in part 1",
        _layout("picture", section_numbers=[1]),
        [(0.0, 3.0, "picture"), (3.0, 5.0, "own")],
        [(A, 0.0, 3.0), (B, 5.0, 8.0), (C, 8.0, DURATION)],
        GAP,
        "Showed the picture alone in that part",
    ),
    "small for the whole video": (
        "keep me small in the top left the whole time",
        _layout("small", preset="small_top_left"),
        [(0.0, 3.0, "small"), (3.0, 5.0, "own"), (5.0, DURATION, "small")],
        [(A, 0.0, 3.0), (B, 5.0, 8.0), (C, 8.0, DURATION)],
        GAP,
        "Made you small in the corner for the whole video, where a photo or video is behind you",
    ),
    "the picture alone across the gap": (
        "show only the picture from 2.5 to 7 seconds",
        _layout("picture", start_s=2.5, end_s=7.0),
        [(2.5, 3.0, "picture"), (3.0, 5.0, "own"), (5.0, 7.0, "picture")],
        [(A, 0.0, 3.0), (B, 5.0, 8.0), (C, 8.0, DURATION)],
        GAP,
        "Showed the picture alone from 2.5s to 7s, where a photo or video is behind you",
    ),
    "just me on the part after the gap": (
        "show just me in part 3",
        _layout("own", section_numbers=[3]),
        [(3.0, 8.0, "own")],
        [(A, 0.0, 3.0), (C, 8.0, DURATION)],
        (3.0, 8.0),
        "Put you full screen in that part",
    ),
    "just me from inside the gap into the next picture": (
        "show just me from 4 to 6 seconds",
        _layout("own", start_s=4.0, end_s=6.0),
        [(3.0, 6.0, "own")],
        [(A, 0.0, 3.0), (B, 6.0, 8.0), (C, 8.0, DURATION)],
        (3.0, 6.0),
        "Put you full screen from 4s to 6s",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(DONE))
async def test_a_gap_left_empty_stays_empty_after_a_layout_ask_its_save_and_a_reopen(
    monkeypatch, name
):
    said, op, rows, pictures, gap, told = DONE[name]
    case = _seed_with_parts(monkeypatch)
    try:
        # 1. The creator trims picture A back to 3 s in the editor and Saves; she opens the
        # project again and the gap is empty.
        await _save(case, speaker_background=EDITOR)
        first = await _reopen(case)
        assert_the_gap_is_empty(first)
        assert first.lane == EDITOR
        # 2. The layout ask in chat, run by the worker (6). 9: it is done, not refused.
        turn = await _chat(monkeypatch, case, said, op)
        assert turn.event == "draft_applied", turn.reply
        assert turn.changes == [told]
        drafted = turn.payload["speaker_background"]
        assert_the_lane_keeps_the_gap(drafted, gap)
        assert_the_lane_keeps_the_gap(drafted, GAP)
        # 3. She Saves that draft, then opens the project again (7).
        await _save(case, **turn.payload)
        second = await _reopen(case)
        assert second.revision == first.revision + 1, "the chat Save pinned a new phone recipe"
        assert_the_gap_is_empty(second, gap)
        assert_the_gap_is_empty(second, GAP)
        # 8: the ask itself was done, in the lane and in what the phone draws, and no picture
        # moved that the ask did not name (4, 5).
        assert _rows(second.lane) == rows
        assert _drawn_rows(second.layer) == rows
        assert _spans(second.lane["windows"]) == pictures
        if op["speaker_layout"] == "small":
            for row in second.lane["layout_windows"]:
                if row["layout"] == "small":
                    assert row["speaker_frame"] == TOP_LEFT
        # 10: a later Save that does not send the background, then the reopened lane Saved back
        # after one more bar edit in the editor (which re-reads every bar and gap).
        await _save(case, sound_effects=[])
        assert (await _reopen(case)).lane == second.lane
        again = _after_one_more_bar_edit(second.lane)
        await _save(case, speaker_background=again)
        third = await _reopen(case)
        assert third.lane == again
        assert_the_gap_is_empty(third, gap)
        assert_the_gap_is_empty(third, (DURATION - 1.0, DURATION))
        assert _spans(third.lane["windows"])[:-1] == pictures[:-1], "4: no picture came back"
    finally:
        await async_engine.dispose()


REFUSED = {
    "small on the gap itself": (
        "make me small in the top left in part 2",
        _layout("small", preset="small_top_left", section_numbers=[2]),
        NO_PICTURE_THERE,
    ),
    "the picture alone on the gap itself": (
        "show only the picture in part 2",
        _layout("picture", section_numbers=[2]),
        NO_PICTURE_THERE,
    ),
    "just me on the gap itself": (
        "show just me in part 2",
        _layout("own", section_numbers=[2]),
        "You're already like that there",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(REFUSED))
async def test_a_layout_ask_on_the_gap_itself_changes_nothing(monkeypatch, name):
    """3: the gap has no picture to appear over, and it already is her own take. The ask is
    answered, nothing is drafted, and the project reopens as she left it."""
    said, op, sentence = REFUSED[name]
    case = _seed_with_parts(monkeypatch)
    try:
        await _save(case, speaker_background=EDITOR)
        first = await _reopen(case)
        assert_the_gap_is_empty(first)
        turn = await _chat(monkeypatch, case, said, op)
        assert turn.event != "draft_applied", (turn.event, turn.reply)
        assert turn.payload is None, "nothing is drafted"
        assert sentence in turn.reply, turn.reply
        assert "Nothing was changed" in turn.reply
        second = await _reopen(case)
        assert second.lane == EDITOR
        assert second.revision == first.revision
        assert_the_gap_is_empty(second)
        # The lane she reopened still Saves, and the gap is still empty after it (10).
        again = _after_one_more_bar_edit(second.lane)
        await _save(case, speaker_background=again)
        third = await _reopen(case)
        assert third.lane == again
        assert_the_gap_is_empty(third)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_the_gap_check_fails_on_the_lane_this_op_wrote_before(monkeypatch):
    """11, the control: before this change "small in part 2" replaced the gap's own-take row with
    a `small` row, and "small for the whole video" laid one `small` row over everything. Saved
    and reopened the same way, both fail the check."""
    case = _seed_with_parts(monkeypatch)
    try:
        small = {"layout": "small", "speaker_frame": dict(TOP_LEFT)}
        on_the_gap = EDITOR | {"layout_windows": [{"start_s": 3.0, "end_s": 5.0} | small]}
        await _save(case, speaker_background=on_the_gap)
        with pytest.raises(AssertionError, match="no own-take row holds the gap"):
            assert_the_gap_is_empty(await _reopen(case))
        whole = EDITOR | {"layout_windows": [{"start_s": 0.0, "end_s": DURATION} | small]}
        await _save(case, speaker_background=whole)
        with pytest.raises(AssertionError, match="no own-take row holds the gap"):
            assert_the_gap_is_empty(await _reopen(case))
    finally:
        await async_engine.dispose()
