"""KRI-1658: a background gap left empty on purpose stays empty after Save and reopen.

Review ask (Tadic, #prs 2026-12-11): "verify that an intentionally empty background gap stays
empty after Save/reopen before merging." The creator trims a picture's bar so a stretch of the
video shows her own take again, Saves, and comes back later, in the editor or through chat.

Real Postgres, and the handlers the iPhone app calls: the editor Save route, the chat turn
(`submit_turn`, then the worker task `run_kria_turn`), the job read the editor reopens with and
the device-render read the phone draws from. Only the model's answer is written by hand (no model
call) and no storage is touched (the three pictures are already pinned on the job).

Ways the gap can be lost, written down before the test:

 1. the Save keeps the bars but drops the ``own`` row of the gap, so the hidden placeholder
    picture shows there;
 2. the Save, or the recipe it pins, stretches the bar before or after the gap over it;
 3. the saved lane and the pinned phone recipe disagree: the editor shows a gap and the phone
    draws a picture there (or the other way round);
 4. the row does not survive the database: numbers or row order change on the JSON round trip,
    or the reopen rebuilds the lane from the recipe without the gap;
 5. a chat edit somewhere else (her corner, the pictures' zoom, another picture removed or
    moved) rewrites the lane and fills or shrinks the gap, in the draft the editor shows, in
    the Save of that draft, or in the recipe that Save pins;
 6. the chat turn runs in the worker, where there is no request: the sections gate reads closed
    there, the op takes the path from before bars and strips every ``own`` row;
 7. a later Save that does not send the background (another lane changed) rebuilds it without
    the gap;
 8. the lane the app reopened is refused when it is Saved again, or the Save conflicts with the
    revision the chat Save pinned;
 9. the check is blind: a lane whose gap was filled passes it (the control at the bottom).
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from types import SimpleNamespace

import pytest
from fastapi import Response
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.kria.api_schemas import SubmitTurnBody
from app.kria.planner import PlannedKriaTurn, adapt_editor_action
from app.kria.portable_speaker_background import SPEAKER_FRAME_PRESETS
from app.kria.runtime import submit_turn
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentSession,
    CreatorEditDraft,
    Job,
    PlanItem,
    User,
)
from app.routes import generative_jobs as gj
from app.routes.device_render import get_device_render
from app.routes.plan_items import editor_commit_item
from app.services.client_protocol import clear_request_context
from app.tasks.kria_runtime import run_kria_turn
from tests.agents.test_background_bars_parity import assert_lane_is_sound
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project
from tests.routes.test_background_bars_chat_ops import (
    DURATION,
    EDITOR,
    A,
    B,
    C,
    _spans,
    _w,
    bars_job,
)
from tests.routes.test_speaker_sections_editor import NEW, set_client_protocol

# 3-5 s of the 10 s video: the creator pulled picture A's end back to 3 s (`EDITOR`).
GAP = (3.0, 5.0)


@pytest.fixture(autouse=True)
def _runtime(monkeypatch):
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    clear_request_context()
    yield
    clear_request_context()


def _seed(monkeypatch) -> SimpleNamespace:
    """A phone Talking edit in the database, on a thread chat can reach: three pinned pictures,
    one whole-video background, nothing Saved yet."""
    user_id, thread_id, session_id = _seed_runtime_project()
    seed = bars_job(monkeypatch, None, focus=True)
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
                all_candidates={},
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
        return SimpleNamespace(
            user_id=user_id, thread_id=thread_id, item_id=item.id, job_id=seed.id
        )


def _as_the_app() -> None:
    """What the request middleware records for a build that draws sections (protocol 59)."""
    set_client_protocol(NEW)


async def _save(case, **sections):
    """The editor's Save route, on the baseline the app last loaded."""
    _as_the_app()
    try:
        async with AsyncSessionLocal() as db:
            user = await db.get(User, case.user_id)
            job = await db.get(Job, case.job_id)
            baseline = gj.variant_render_baseline(gj._find_variant(job, "subtitled"))
            response = await editor_commit_item(
                str(case.item_id),
                "subtitled",
                gj.EditorCommitRequest(**(copy.deepcopy(sections) | {"base_generation": baseline})),
                user,
                db,
                native_client=True,
            )
            assert getattr(response, "ok", False), getattr(response, "body", response)
            return response
    finally:
        clear_request_context()


async def _reopen(case) -> SimpleNamespace:
    """Opening the project again: the lane the editor loads (the job read) and the layer the
    phone draws (the device-render read), each from its own route on a fresh session."""
    _as_the_app()
    try:
        async with AsyncSessionLocal() as db:
            user = await db.get(User, case.user_id)
            status = await gj.get_generative_job_status(str(case.job_id), user, Response(), db)
        async with AsyncSessionLocal() as db:
            user = await db.get(User, case.user_id)
            device = await get_device_render(case.job_id, user, variant_id="subtitled", db=db)
    finally:
        clear_request_context()
    (variant,) = [v for v in status.model_dump()["variants"] if v["variant_id"] == "subtitled"]
    return SimpleNamespace(
        lane=variant.get("speaker_background"),
        layer=device.request.recipe.speaker_background,
        revision=device.request.identity.recipe_revision,
    )


async def _chat(monkeypatch, case, said: str, *ops: dict) -> SimpleNamespace:
    """One chat turn through the runtime: the app submits the message, the worker runs it with
    no request around it. Returns what the creator is told and the draft the editor shows."""

    async def answered(*_a, **_k):
        return PlannedKriaTurn(
            plan=adapt_editor_action(reply="Done.", ops=list(ops), request_render=False),
            manifest_hash="a" * 64,
            context_hash="b" * 64,
        )

    monkeypatch.setattr("app.tasks.kria_runtime._plan_with_live_agent", answered)
    _as_the_app()
    try:
        with sync_session() as db:
            revision = db.get(CreationThread, case.thread_id).revision
        async with AsyncSessionLocal() as db:
            accepted, _ = await submit_turn(
                db,
                thread_id=case.thread_id,
                creator_id=case.user_id,
                body=SubmitTurnBody(
                    message=said,
                    client_event_id=f"gap-{uuid.uuid4().hex}",
                    expected_thread_revision=revision,
                ),
            )
    finally:
        clear_request_context()
    result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
    assert result["status"] == "completed", result
    with sync_session() as db:
        event = (
            db.execute(
                select(CreationThreadEvent)
                .where(
                    CreationThreadEvent.thread_id == case.thread_id,
                    CreationThreadEvent.role == "assistant",
                )
                .order_by(CreationThreadEvent.sequence.desc())
            )
            .scalars()
            .first()
        )
        draft = db.execute(
            select(CreatorEditDraft).where(
                CreatorEditDraft.thread_id == case.thread_id, CreatorEditDraft.is_head.is_(True)
            )
        ).scalar_one_or_none()
        return SimpleNamespace(
            event=event.event_type,
            reply=event.content,
            changes=(event.payload or {}).get("changes"),
            payload=None if draft is None else draft.snapshot_json["editor_payload"],
        )


def _shows(layer, t: float) -> str:
    """What the phone draws behind her at ``t`` from the pinned recipe layer."""
    for row in layer.layout_windows or ():
        if row.layout == "own" and row.start <= t < row.end:
            return "her own take"
    for window in layer.windows or ():
        if window.start <= t < window.end:
            return f"picture {window.asset_id}"
    return f"the fill {layer.asset_id or layer.color}"


def assert_the_lane_keeps_the_gap(lane, gap: tuple[float, float] = GAP) -> None:
    """Timeline: no bar reaches into the gap and an own-take row holds all of it."""
    start, end = gap
    assert lane is not None, "the background is gone"
    for media, bar_start, bar_end in _spans(lane.get("windows")):
        assert bar_end <= start + 1e-6 or bar_start >= end - 1e-6, (
            f"bar {media} {bar_start}-{bar_end}s reaches into the gap"
        )
    own = [
        (row["start_s"], row["end_s"])
        for row in lane.get("layout_windows", [])
        if row["layout"] == "own"
    ]
    assert any(s <= start + 1e-6 and e >= end - 1e-6 for s, e in own), (
        f"no own-take row holds the gap: {lane.get('layout_windows')}"
    )
    assert_lane_is_sound(lane, DURATION)


def assert_the_gap_is_empty(opened, gap: tuple[float, float] = GAP) -> None:
    """Timeline and preview of a reopened project: the lane keeps the gap, the phone recipe
    draws her own take over all of it, and the two agree row for row."""
    start, end = gap
    lane, layer = opened.lane, opened.layer
    assert_the_lane_keeps_the_gap(lane, gap)
    assert layer is not None, "the phone recipe has no background"
    # Preview: what the phone draws, every 50 ms across the gap.
    steps = int(round((end - start) / 0.05))
    drawn = {_shows(layer, start + step * 0.05) for step in range(steps)}
    assert drawn == {"her own take"}, f"the gap shows {sorted(drawn)}"
    # 3: the recipe is the saved lane, row for row.
    assert [(w.start, w.end) for w in layer.windows or ()] == [
        (s, e) for _, s, e in _spans(lane.get("windows"))
    ]
    assert [(r.start, r.end, r.layout) for r in layer.layout_windows or ()] == [
        (r["start_s"], r["end_s"], r["layout"]) for r in lane.get("layout_windows", [])
    ]


CORNER = {"op": "set_speaker_frame", "preset": "small_bottom_right"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "op", "told"),
    [
        ("make me small in the bottom right", CORNER, "Made you small in the corner"),
        ("zoom the pictures in a bit", {"op": "set_background_focus", "zoom": 1.5}, None),
        (
            "take the last picture away",
            {"op": "remove_background_window", "window_index": 3},
            "Took that picture away",
        ),
        (
            "start the second picture a bit later",
            {"op": "retime_background_window", "window_index": 2, "start_s": 6, "end_s": 8},
            "Moved that picture to 6s-8s",
        ),
    ],
    ids=["corner", "zoom the pictures", "remove another picture", "move the next picture later"],
)
async def test_a_gap_left_empty_stays_empty_through_save_reopen_and_a_chat_edit(
    monkeypatch, said, op, told
):
    case = _seed(monkeypatch)
    try:
        # 1. The creator trims picture A back to 3 s in the editor and Saves.
        await _save(case, speaker_background=EDITOR)
        # 2. She opens the project again: the gap is empty, the bars are where she left them.
        first = await _reopen(case)
        assert_the_gap_is_empty(first)
        assert first.lane == EDITOR, "4: the lane comes back from the database as it was sent"
        # 3. A chat edit elsewhere. The draft the editor shows still has the gap (5, 6).
        turn = await _chat(monkeypatch, case, said, op)
        assert turn.event == "draft_applied", turn.reply
        if told is not None:
            assert turn.changes == [told]
        drafted = turn.payload["speaker_background"]
        assert_the_lane_keeps_the_gap(drafted)
        # 4. She Saves that draft, then opens the project again.
        await _save(case, **turn.payload)
        second = await _reopen(case)
        assert second.revision == first.revision + 1, "the chat Save pinned a new phone recipe"
        assert_the_gap_is_empty(second)
        # The ask itself was done, and no bar moved that the ask did not name.
        bars = _spans(second.lane["windows"])
        if op["op"] == "set_speaker_frame":
            assert second.lane["speaker_frame"] == SPEAKER_FRAME_PRESETS[op["preset"]]
            assert bars == _spans(EDITOR["windows"])
        elif op["op"] == "set_background_focus":
            assert all(window["focus"]["zoom"] == 1.5 for window in second.lane["windows"])
            assert bars == _spans(EDITOR["windows"])
        elif op["op"] == "remove_background_window":
            assert bars == [(A, 0.0, 3.0), (B, 5.0, 8.0)]
            assert_the_gap_is_empty(second, (8.0, DURATION))
        else:
            assert bars == [(A, 0.0, 3.0), (B, 6.0, 8.0), (C, 8.0, DURATION)]
            assert_the_gap_is_empty(second, (3.0, 6.0))
        # 5. A later Save that changes another lane and does not send the background (7), then
        # the lane she reopened Saved back with one more trim (8).
        await _save(case, sound_effects=[])
        assert (await _reopen(case)).lane == second.lane
        again = copy.deepcopy(second.lane)
        again["windows"][0]["end_s"] = 2.0
        again["layout_windows"][0]["start_s"] = 2.0
        await _save(case, speaker_background=again)
        third = await _reopen(case)
        assert_the_gap_is_empty(third, (2.0, GAP[1]))
        assert third.lane == again
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_the_gap_check_fails_when_a_bar_is_stretched_over_the_gap(monkeypatch):
    """9, the control: the same Save and reopen with picture B stretched back over 3-5 s, and
    with the gap's own-take row dropped while the bars stay put."""
    case = _seed(monkeypatch)
    try:
        stretched = EDITOR | {
            "windows": [_w(A, 0.0, 3.0), _w(B, 3.0, 8.0), _w(C, 8.0, DURATION)],
            "layout_windows": [],
        }
        del stretched["layout_windows"]
        await _save(case, speaker_background=stretched)
        with pytest.raises(AssertionError, match="reaches into the gap"):
            assert_the_gap_is_empty(await _reopen(case))
        bare = {key: value for key, value in EDITOR.items() if key != "layout_windows"}
        await _save(case, speaker_background=bare)
        with pytest.raises(AssertionError, match="no own-take row holds the gap"):
            assert_the_gap_is_empty(await _reopen(case))
    finally:
        await async_engine.dispose()
