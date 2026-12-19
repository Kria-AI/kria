"""KRI-1757 with KRI-1658/1659: a chat colour replaces a paused background movie on a lane where
the creator left a gap empty on purpose, and the gap is still empty after Save and reopen.

Review ask (Tadic, #prs 2026-12-13, on #2687 after #2563 merged): run the combined case before
merging, with #2563's `test_section_layout_gap_save_reopen_postgres.py` as the neighbour.
`test_take_synced_background_colour_chat.py` proves the colour on a paused movie without a gap;
the two gap files prove the gap without a paused movie. This file puts them on one timeline.

Real Postgres and the handlers the iPhone app calls, with that file's own steps (`_save`,
`_chat`, `_reopen`): the editor Save route, the chat turn (`submit_turn`, then the worker task
`run_kria_turn`), the job read the editor reopens with and the device-render read the phone draws
from. Only the model's answer is written by hand (no model call) and no storage is touched.

The lane is the one the worker lays for a paused background (KRI-1752) after a speech cut: the
take-length movie as the fill, laid again as one window per kept stretch (0-3.5 s, 3.5-4.5 s,
5.5-10 s), and the creator's photo at 4.5-5.5 s. The job's approved strategy marks the movie
``take_synced``. In the editor she pulls the first stretch's end back to 2 s, so 2-3.5 s shows her
own take (an ``own`` row), and Saves. Then she asks chat for a plain white background.

Ways it can go wrong, written down before the test:

 1. the editor Save of the trimmed movie lane drops the gap's ``own`` row, or stretches a movie
    piece back over the gap, so the movie shows there;
 2. chat reads the lane as stored (the movie's pieces and her take tile the video: a lane made of
    bars, #2559) or the colour as hidden (#2563), and asks where the colour should go instead of
    setting it; or reads the sections gate as closed in the worker, where there is no request;
 3. the colour keeps the movie's pieces, so the movie still plays over the colour (KRI-1757);
 4. the colour rebuilds the lane without the layout rows, so the gap's ``own`` row is lost and
    the colour shows there instead of her take;
 5. the colour drops the creator's photo, or moves it (its 4.5-5.5 s timing changes);
 6. the draft is right but its Save, or the phone recipe that Save pins, is not: the recipe still
    names the movie, or draws the colour in the gap, or disagrees with the lane;
 7. the reopened lane (rebuilt from the database) brings the movie's pieces back or loses the gap;
 8. what comes next undoes it: a later Save that does not send the background, or the reopened
    lane Saved back after one more trim in the editor;
 9. the checks are blind: the colour Saved with the movie's pieces kept, or without the gap's
    ``own`` row, passes them (the controls).
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from app.agents.editor_ops_v2 import background as bars
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.models import CreatorAgentSession, Job, PlanItem
from app.services.client_protocol import clear_request_context
from tests.integration.test_background_gap_save_reopen_postgres import (
    _chat,
    _reopen,
    _save,
    _shows,
    assert_the_gap_is_empty,
)
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project
from tests.routes.test_background_bars_chat_ops import DURATION, _spans
from tests.routes.test_take_synced_background_colour_chat import MARKED, MOVIE, PHOTO
from tests.routes.test_take_synced_background_colour_chat import _job as take_synced_job

# Her trim: the movie's first piece pulled back from 3.5 s to 2 s in the editor.
GAP = (2.0, 3.5)
# The photo she placed, where the worker laid it after the cut.
HER_PHOTO = [(PHOTO.media_id, 4.5, 5.5)]
WHITE = "#FFFFFF"


@pytest.fixture(autouse=True)
def _runtime(monkeypatch):
    """The runtime switches `_chat` needs, as the file it comes from sets them."""
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    clear_request_context()
    yield
    clear_request_context()


def _seed(monkeypatch):
    """The paused-movie edit in the database (`take_synced_job` with the sections gate open: only
    that build draws her own take in a gap), on a thread chat can reach, the strategy's
    ``take_synced`` mark on the job, nothing Saved yet."""
    user_id, thread_id, session_id = _seed_runtime_project()
    seed = take_synced_job(monkeypatch, sections=True)
    clear_request_context()
    with sync_session() as db:
        session = db.get(CreatorAgentSession, session_id, with_for_update=True)
        item = db.get(PlanItem, session.plan_item_id, with_for_update=True)
        db.add(
            Job(
                id=seed.id,
                user_id=user_id,
                status=seed.status,
                mode="generative",
                raw_storage_path="",
                selected_platforms=["tiktok"],
                content_plan_item_id=item.id,
                content_plan_ownership_epoch=0,
                all_candidates=copy.deepcopy(MARKED),
                assembly_plan=copy.deepcopy(seed.assembly_plan),
            )
        )
        db.flush()
        item.current_job_id = seed.id
        session.target_job_id = seed.id
        session.target_variant_id = "subtitled"
        session.target_generation_id = "first"
        session.manifest_hash = "a" * 64
        db.commit()
    return SimpleNamespace(user_id=user_id, thread_id=thread_id, item_id=item.id, job_id=seed.id)


def _trimmed(lane: dict) -> dict:
    """The lane after her drag in the editor (`retime_bar` is the port of that drag,
    `normalizeBars` included): the movie's first piece now ends at 2 s."""
    (first,) = [i for i, w in enumerate(lane["windows"]) if w["start_s"] == 0.0]
    assert lane["windows"][first]["media_id"] == MOVIE.media_id
    return bars.retime_bar(copy.deepcopy(lane), first, 0.0, GAP[0], DURATION)


def assert_her_take_holds_the_gap(lane: dict) -> None:
    """The gap on a colour lane: no picture reaches into it and an own-take row holds all of it.
    `assert_the_lane_keeps_the_gap` also asks that the fill show nowhere (a lane made of bars,
    whose fill is a hidden picture); a colour is meant to show, so that one rule is left out."""
    start, end = GAP
    for media, bar_start, bar_end in _spans(lane.get("windows")):
        assert bar_end <= start + 1e-6 or bar_start >= end - 1e-6, (
            f"bar {media} {bar_start}-{bar_end}s reaches into the gap"
        )
    own = [
        (r["start_s"], r["end_s"]) for r in lane.get("layout_windows", []) if r["layout"] == "own"
    ]
    assert any(s <= start + 1e-6 and e >= end - 1e-6 for s, e in own), (
        f"no own-take row holds the gap: {lane.get('layout_windows')}"
    )


def assert_the_colour_keeps_the_gap(opened) -> None:
    """`assert_the_gap_is_empty` for a reopened colour lane: the lane keeps the gap, the phone
    recipe draws her own take over all of it (every 50 ms), and the two agree row for row."""
    start, end = GAP
    lane, layer = opened.lane, opened.layer
    assert_her_take_holds_the_gap(lane)
    drawn = {_shows(layer, start + step * 0.05) for step in range(int(round((end - start) / 0.05)))}
    assert drawn == {"her own take"}, f"the gap shows {sorted(drawn)}"
    assert [(w.start, w.end) for w in layer.windows or ()] == [
        (s, e) for _, s, e in _spans(lane.get("windows"))
    ]
    assert [(r.start, r.end, r.layout) for r in layer.layout_windows or ()] == [
        (r["start_s"], r["end_s"], r["layout"]) for r in lane.get("layout_windows", [])
    ]


def assert_the_colour_replaced_the_movie(opened) -> None:
    """Timeline and preview of a reopened project: a white fill, her photo where she left it, and
    no piece of the movie in the lane or in what the phone draws."""
    lane, layer = opened.lane, opened.layer
    assert (lane.get("kind"), lane.get("color")) == ("color", WHITE), lane
    assert _spans(lane.get("windows")) == HER_PHOTO, "the movie still shows (timeline)"
    assert layer.uses_color and layer.color == WHITE and layer.asset_id is None
    assert [(w.asset_id, w.start, w.end) for w in layer.windows] == [
        (f"visual-{PHOTO.media_id}", 4.5, 5.5)
    ], "the movie still shows (preview)"


@pytest.mark.asyncio
async def test_a_colour_replaces_the_paused_movie_and_her_gap_stays_empty(monkeypatch):
    case = _seed(monkeypatch)
    try:
        # 1. She opens the edit: the movie's pieces and her photo, as the worker laid them.
        laid = await _reopen(case)
        assert {w["media_id"] for w in laid.lane["windows"]} == {MOVIE.media_id, PHOTO.media_id}
        # 2. She trims the first piece back to 2 s in the editor and Saves; reopened, the gap
        # shows her own take (1).
        trimmed = _trimmed(laid.lane)
        await _save(case, speaker_background=trimmed)
        first = await _reopen(case)
        assert first.lane == trimmed
        assert_the_gap_is_empty(first, GAP)
        # 3. "Make the background white", run by the worker. Done, not asked about (2).
        turn = await _chat(
            monkeypatch,
            case,
            "make the background white",
            # The op as the copilot parser hands it on ("white" is normalised there, S59).
            {"op": "set_background_color", "color": WHITE},
        )
        assert turn.event == "draft_applied", turn.reply
        drafted = turn.payload["speaker_background"]
        assert (drafted["kind"], drafted["color"]) == ("color", WHITE)
        assert _spans(drafted.get("windows")) == HER_PHOTO, "3/5: the draft"
        assert_her_take_holds_the_gap(drafted)
        # 4. She Saves that draft and opens the edit again (4, 6, 7).
        await _save(case, **turn.payload)
        second = await _reopen(case)
        assert second.revision == first.revision + 1, "the chat Save pinned a new phone recipe"
        assert_the_colour_replaced_the_movie(second)
        assert_the_colour_keeps_the_gap(second)
        assert second.lane["layout_windows"] == drafted["layout_windows"]
        # 5. A later Save that does not send the background, then the reopened lane Saved back
        # after one more trim of her photo in the editor (8).
        await _save(case, sound_effects=[])
        assert (await _reopen(case)).lane == second.lane
        again = copy.deepcopy(second.lane)
        again["windows"][0]["end_s"] = 5.25
        await _save(case, speaker_background=again)
        third = await _reopen(case)
        assert third.lane == again
        assert_the_colour_keeps_the_gap(third)
        assert third.layer.uses_color and third.layer.color == WHITE
        assert [(w.asset_id, w.start, w.end) for w in third.layer.windows] == [
            (f"visual-{PHOTO.media_id}", 4.5, 5.25)
        ]
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_the_checks_fail_on_a_colour_that_kept_the_movie_or_lost_the_gap(monkeypatch):
    """9, the controls: the colour Saved the way chat wrote it before KRI-1757 (every window
    kept, the movie's pieces too), and the colour Saved without the gap's own-take row. Saved and
    reopened the same way, each fails its check."""
    case = _seed(monkeypatch)
    try:
        trimmed = _trimmed((await _reopen(case)).lane)
        await _save(case, speaker_background=trimmed)
        kept = {"kind": "color", "color": WHITE, "windows": trimmed["windows"]}
        kept["layout_windows"] = trimmed["layout_windows"]
        await _save(case, speaker_background=kept)
        with pytest.raises(AssertionError, match="the movie still shows"):
            assert_the_colour_replaced_the_movie(await _reopen(case))
        photo = [w for w in trimmed["windows"] if w["media_id"] == PHOTO.media_id]
        await _save(case, speaker_background={"kind": "color", "color": WHITE, "windows": photo})
        lost = await _reopen(case)
        assert_the_colour_replaced_the_movie(lost)
        with pytest.raises(AssertionError, match="no own-take row holds the gap"):
            assert_the_colour_keeps_the_gap(lost)
    finally:
        await async_engine.dispose()
