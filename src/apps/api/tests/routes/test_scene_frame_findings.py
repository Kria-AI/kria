"""The frame check after its first production run (2026-12-04, thread 876CC578): a healthy scene
must not fail its look for a text it was not asked about, and every look must be readable by
support without reaching the creator.

The incident: a Turkish Talking edit's planned scene failed both paid looks and fell back to her
own words. The findings were kept only on the operation rows, which no admin route reads; the
scene had no job yet, so the trace dropped them; the worker never logged them. Nobody could say
why. Offline, two contract defects in the check fail healthy scenes, and the corpus shows how often
each one is exposed (`app/services/scene_frame_check.py`, F10 and F11).

Failure list, written before the code:

  F10 the reply reports a text in a frame it is not listed for. The first check frame is the
      first frame where half the scene is on screen, so it lands mid-entrance by design: a text
      fading in, sliding in, drawing or counting up is visible there and not listed. The reply
      parser checks that the text id was issued but not that it was asked about in that frame,
      so the report counts, a healthy scene is remade and then falls back. It must not count; the
      look's record keeps it as ``ignored``, with its frame. 72 of 74 corpus cases (20 scenes at
      60 to 180 frames) show such a text on a check frame.
  F10b a counted problem beside an ignored one still fails the look, and only the counted one
      reaches the designer's remake.
  F11 a counter still counting at a check frame: the model is told the string the counter shows
      at the first frame it is judged at, for every frame it is listed for, so a later frame draws
      another number than the one told (2 of 74 corpus cases, the 2 s big numbers). Every listed
      frame must draw exactly the told string (`tests/evals/test_scene_frame_check_evals.py`).
  F12 support cannot read a look: ``GET /admin/creation-threads/{id}/scenes`` returns every
      scene operation of the thread, oldest first, with its state, failure code, stage, the look's
      record (codes, findings with their frames, ignored problems, the frames judged) and the
      scene document to render it again; and the worker logs each look (codes and ids only, never
      her words). The route needs the admin token.
  F13 the findings reach the creator: the scene set row she reads keeps ``frames`` and
      ``frames_codes`` only, never findings, text ids or ignored problems.
  F14 a look kept before this change (findings as ``[code, text_id]`` pairs, on an operation in
      flight or reused by a redelivered render) still feeds a remake.
"""

from __future__ import annotations

import json
import uuid

import pytest
import structlog
from fastapi.testclient import TestClient

from app.config import settings
from app.database import AsyncSessionLocal
from app.database import engine as async_engine
from app.kria import scene_backend
from app.main import app
from app.routes import admin_creation_threads
from app.services import scene_frame_check as sfc
from app.services.client_protocol import clear_request_context
from tests.kria import scene_change_chain as cc
from tests.kria import scene_set_chain as chain
from tests.routes.test_scene_frames_make import PASS, Ledger, _paid_looks, _picked, _redesigned
from tests.services.scene_harness import ink_renderer, require_test_database

require_test_database()

TOKEN = "scene-findings-admin-token"
IDEA = chain.IDEAS["ideas"][0]["shows"]


def _reply(*problems: tuple[str, str, str | None]) -> str:
    codes = {code for code, _, _ in problems}
    return json.dumps(
        {
            "schema_version": 1,
            "readable": not codes & {"unreadable_text", "cut_off_text", "missing_text"},
            "matches_idea": "off_idea" not in codes,
            "problems": [
                {"code": code, "frame_id": frame_id, "text_id": text_id}
                for code, frame_id, text_id in problems
            ],
        }
    )


def _entering_second_line() -> dict:
    """Her number on the first line from the first frame; the second line fades in from frame
    30, so the first check frame (frame 0) shows it not yet, and it is listed for f1 and f2."""
    answer = chain.scene_answer(
        "3 wins", "in a row", facts=[chain.cite("3", "passage", "We won 3")]
    )
    answer["scene"]["nodes"][1]["keyframes"] = {
        "opacity": [{"frame": 0, "value": 0}, {"frame": 30, "value": 0}, {"frame": 40, "value": 1}]
    }
    return answer


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    built.replay.designs[IDEA] = _entering_second_line()
    built.replay.remakes = {IDEA: _redesigned(_entering_second_line())}
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


@pytest.fixture
def ledger(monkeypatch):  # noqa: ANN001, ANN201
    return Ledger(monkeypatch)


async def _settled(world, set_id, row_id):  # noqa: ANN001, ANN202
    for _ in range(8):
        view = await chain.make(world, set_id, row_id)
        row = cc.row(view, row_id)
        if row.state != "making":
            return view, row
        chain.render_pending(world, render=ink_renderer())
    raise AssertionError("the make never settled")


async def _scenes(world) -> dict:  # noqa: ANN001
    async with AsyncSessionLocal() as db:
        out = await admin_creation_threads.creation_thread_scenes(str(world.thread_id), db)
    return out.model_dump(mode="json")


async def test_f10_a_healthy_scene_whose_look_reports_an_entering_text_is_kept(
    world, monkeypatch, ledger
):
    vision = _paid_looks(monkeypatch, _reply(("missing_text", "f0", "line-1")))
    set_id, row_id = await _picked(world)

    _, row = await _settled(world, set_id, row_id)

    assert (row.state, row.frames, row.frames_codes) == ("ready", "pass", [])
    assert len(vision.prompts) == 1 and len(world.replay.designer_payloads) == 1
    assert '"id": "line-1", "text": "in a row", "frames": ["f1", "f2"]' in vision.prompts[0]
    (made,) = chain.operations(world)
    record = made.request_metadata["frames"]
    first = record["frames"][0]
    assert (record["status"], record["findings"]) == ("pass", [])
    assert record["ignored"] == [["missing_text", "line-1", first]]


async def test_f10b_a_counted_problem_beside_an_ignored_one_still_remakes(
    world, monkeypatch, ledger
):
    _paid_looks(
        monkeypatch,
        _reply(("missing_text", "f0", "line-1"), ("unreadable_text", "f2", "line-0")),
        PASS,
    )
    set_id, row_id = await _picked(world)

    _, row = await _settled(world, set_id, row_id)

    assert (row.state, row.frames, row.frames_codes) == ("ready", "remade", ["unreadable_text"])
    repair = world.replay.designer_payloads[1]["repair"]
    assert [(i["code"], i["path"]) for i in repair["issues"]] == [
        ("unreadable_text", "text line-0")
    ]


async def test_f12_f13_support_reads_every_look_and_the_creator_sees_codes_only(
    world, monkeypatch, ledger
):
    _paid_looks(monkeypatch, _reply(("unreadable_text", "f2", "line-0")), PASS)
    set_id, row_id = await _picked(world)

    with structlog.testing.capture_logs() as logs:
        view, row = await _settled(world, set_id, row_id)

    first, remake = chain.operations(world)
    body = await _scenes(world)
    assert body["thread_id"] == str(world.thread_id)
    assert body["plan_item_id"] == str(world.item_id)
    assert [s["id"] for s in body["scenes"]] == [str(first.id), str(remake.id)]
    failed, kept = body["scenes"]
    assert (failed["state"], failed["failure_code"], failed["stage"]) == (
        "failed",
        "scene_frames_failed",
        "first",
    )
    settled = failed["frames"]["frames"][-1]
    assert failed["frames"]["findings"] == [["unreadable_text", "line-0", settled]]
    assert failed["frames"]["prompt_version"] == sfc.PROMPT_VERSION
    assert failed["scene_doc"] == first.scene_doc, "the document to render it again"
    assert (kept["state"], kept["stage"], kept["frames"]["status"]) == ("ready", "remake", "pass")
    assert kept["asset_id"] == str(remake.asset_id)

    looks = [entry for entry in logs if entry["event"] == "scene_frame_look"]
    assert [(e["operation_id"], e["status"]) for e in looks] == [
        (str(first.id), "fail"),
        (str(remake.id), "pass"),
    ]
    assert looks[0]["findings"] == [["unreadable_text", "line-0", settled]]
    assert "3 wins" not in json.dumps(looks), "the log never carries her words"

    assert (row.frames, row.frames_codes) == ("remade", ["unreadable_text"])
    shown = json.dumps(view.model_dump(mode="json"))
    assert "line-0" not in shown and "findings" not in shown and "ignored" not in shown


async def test_f12_a_thread_with_no_scene_lists_none(world):
    body = await _scenes(world)
    assert (body["plan_item_id"], body["scenes"]) == (str(world.item_id), [])


def test_f12_the_route_needs_the_admin_token(monkeypatch):
    monkeypatch.setattr(settings, "admin_api_key", TOKEN)
    path = f"/admin/creation-threads/{uuid.uuid4()}/scenes"
    try:
        with TestClient(app) as client:
            assert client.get(path).status_code == 422
            assert client.get(path, headers={"X-Admin-Token": "wrong"}).status_code == 401
            assert client.get(path, headers={"X-Admin-Token": TOKEN}).status_code == 404
    finally:
        async_engine.sync_engine.dispose(close=False)


def test_f14_a_look_kept_before_findings_had_frames_still_feeds_a_remake():
    record = {"status": "fail", "codes": ["text_missing"], "findings": [["text_missing", "line-0"]]}
    assert [(code, path) for code, path, _ in sfc.remake_issues(record)] == [
        ("text_missing", "text line-0")
    ]
