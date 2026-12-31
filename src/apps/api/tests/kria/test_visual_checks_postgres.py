"""Kria looks at a finished picture change before the creator does (docs/pipelines/visual-asks.md,
rows C1 to C9). What the model says is HAND-WRITTEN and fal is the fake one; the worker's steps, the
second order, the draft and the Save are real."""

# ruff: noqa: F811 - the fixtures come from the suite of the asks
from __future__ import annotations

import copy
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from PIL import Image

from app.agents import _openai_vision as vision
from app.config import settings
from app.database import sync_session
from app.models import GeneratedMediaOperation
from app.pipeline import boundary_pictures
from app.services import visual_asks
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    clips,
    footage,
    ok,
    pin,
    refused,
    save,
    slots,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import (  # noqa: F401 - fixtures
    PLANE,
    SNOW,
    asked,
    call,
    chat,
    finish,
    generated,
    tap,
)
from tests.kria.test_visual_asks_postgres import world as asks_world  # noqa: F401

pytestmark = pytest.mark.timeout(150)

GOOD = {"faults": [], "seen": "Snow falls in the street.", "again": ""}
BAD = {
    "faults": ["cartoon", "wrong"],
    "seen": "The snow is made of cartoon stars.",
    "again": "In Video 1, real wet snow falls in large soft flakes through the whole street and "
    "settles on the roofs. Keep the camera and the people as they are.",
}
WORSE = {**BAD, "faults": ["wrong", "cartoon", "people"]}


class Looker:
    """The model that looks. ``answers`` are what it writes, the last one for ever."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answers: list[Any] = [GOOD]

    def invoke_images(self, _client, prompt, frames, schema, **_):  # noqa: ANN001, ANN201
        self.calls.append({"prompt": prompt, "frames": frames})
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        raw = answer if isinstance(answer, str) else json.dumps({"schema_version": 1, **answer})
        return vision.VisionResult(
            raw_text=raw,
            response_id=f"resp_{len(self.calls)}",
            status="completed",
            usage=vision.VisionUsage(input_tokens=2500, output_tokens=300),
            model_used=vision.VISION_MODEL,
        )


@pytest.fixture
def world(asks_world, monkeypatch):  # noqa: ANN001, ANN201
    looker = Looker()
    monkeypatch.setattr(
        vision.OpenAIVisionClient,
        "invoke_images",
        lambda *args, **kw: looker.invoke_images(*args, **kw),
    )
    monkeypatch.setattr(settings, "ai_openai_monthly_budget_usd", 100)
    monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 100)
    asks_world.looker = looker
    return asks_world


def bought(world: Any, chat: Any, *answers: Any, ask: dict = SNOW) -> str:
    world.looker.answers = list(answers)
    [ask_id] = asked(world, chat, ask)
    assert ok(tap(world, ask_id))["state"] == "making"
    return ask_id


def steps(world: Any) -> None:
    """The first clip is finished and looked at. The message for the second one waits."""
    from app.services import fal_video_jobs as jobs  # noqa: PLC0415

    while world.queue and world.queue[0][0] != "remake":
        kind, operation_id, attempt = world.queue.pop(0)
        if kind == "poll":
            jobs.poll_video_job(operation_id, attempt=attempt, client=world.fake.client())
        else:
            jobs.admit_video_job(operation_id)


def words(world: Any) -> list[str]:
    return [sent["payload"]["prompt"] for sent in world.fake.submits]


def test_c1_a_bad_clip_is_made_again_with_better_words_before_she_sees_one(world, chat):
    ask_id = bought(world, chat, BAD, GOOD)
    steps(world)
    waiting = ok(call(world, ask_id))
    assert (waiting["state"], waiting["code"]) == ("making", None)
    assert refused(call(world, ask_id, "/place", "POST")) == "ask_unavailable"
    assert generated(save(world)) == []
    assert finish(world, ask_id)["state"] == "placed"
    ending = "One continuous shot, no added text or logos."
    assert words(world) == [SNOW["prompt"], f"{BAD['again']} {ending}"]
    [first, second] = sorted(world.operations(), key=lambda op: op.created_at)
    [clip] = generated(save(world))
    assert str(second.asset_id) in clip.source_asset_id
    assert str(first.asset_id) not in clip.source_asset_id


def test_c1_a_good_clip_is_placed_and_nothing_more_is_bought(world, chat):
    ask_id = bought(world, chat, GOOD)
    assert finish(world, ask_id)["state"] == "placed"
    assert len(world.looker.calls) == len(world.fake.submits) == 1


@pytest.mark.parametrize("why", ["no budget", "no answer", "broken reply", "off"])
def test_c2_without_a_look_the_clip_is_placed_as_before(world, chat, monkeypatch, why):
    if why == "no budget":
        monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 0)
    if why == "off":
        monkeypatch.setattr(settings, "visual_checks_enabled", False)
    answer = {"no answer": RuntimeError("down"), "broken reply": '{"faults": ["ugly"]}'}
    ask_id = bought(world, chat, answer.get(why, BAD))
    assert finish(world, ask_id)["state"] == "placed"
    assert len(world.fake.submits) == 1


def test_c3_after_two_bad_ones_she_decides(world, chat):
    ask_id = bought(world, chat, WORSE, BAD)
    shown = finish(world, ask_id)
    assert (shown["state"], shown["code"]) == ("ready", "ask_not_good")
    assert "didn't come out well" in shown["message"]
    assert len(world.fake.submits) == 2
    ok(tap(world, ask_id))  # a finished clip is never bought again
    assert finish(world, ask_id)["state"] == "ready" and len(world.fake.submits) == 2
    assert ok(call(world, ask_id, "/place", "POST"))["state"] == "placed"
    second = max(world.operations(), key=lambda op: op.created_at)
    [clip] = generated(save(world))
    assert str(second.asset_id) in clip.source_asset_id
    assert ok(call(world, ask_id, method="DELETE"))["state"] == "removed"


def test_c3_of_two_bad_ones_she_gets_the_better(world, chat):
    ask_id = bought(world, chat, BAD, WORSE)
    finish(world, ask_id)
    ok(call(world, ask_id, "/place", "POST"))
    first = min(world.operations(), key=lambda op: op.created_at)
    [clip] = generated(save(world))
    assert str(first.asset_id) in clip.source_asset_id


@pytest.mark.parametrize("why", ["switched off", "fal fails", "no money"])
def test_c4_without_a_second_one_she_gets_the_first(world, chat, monkeypatch, why):
    ask_id = bought(world, chat, BAD)
    steps(world)
    if why == "switched off":
        monkeypatch.setattr(settings, "visual_asks_user_ids", [str(uuid.uuid4())])
    elif why == "no money":
        monkeypatch.setattr(settings, "ai_fal_video_budget_usd", 0.01)
    else:
        world.fake.fail_with = "internal_error"
    world.work()
    monkeypatch.setattr(settings, "visual_asks_user_ids", ["*"])
    shown = finish(world, ask_id)
    assert (shown["state"], shown["code"]) == ("ready", "ask_not_good")
    assert ok(call(world, ask_id, "/place", "POST"))["state"] == "placed"


def aged(world: Any, minutes: int) -> None:
    with sync_session() as db:
        [row] = world.operations()
        take = db.get(GeneratedMediaOperation, row.id)
        note = copy.deepcopy(take.request_metadata["look"])
        note["at"] = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
        take.request_metadata = {**take.request_metadata, "look": note}
        db.commit()


def test_c5_a_lost_message_is_sent_again(world, chat):
    ask_id = bought(world, chat, BAD, GOOD)
    steps(world)
    world.queue.clear()
    ok(call(world, ask_id))
    assert world.queue == []  # it may still be on its way
    aged(world, 3)
    assert ok(call(world, ask_id))["state"] == "making"
    assert finish(world, ask_id)["state"] == "placed"
    assert len(world.fake.submits) == 2


def test_c5_nobody_waits_for_ever(world, chat):
    ask_id = bought(world, chat, BAD)
    steps(world)
    [message] = world.queue
    world.queue.clear()
    aged(world, 11)
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["code"]) == ("ready", "ask_not_good")
    assert visual_asks.remake(message[1]) == "skipped"
    assert len(world.fake.submits) == 1


def test_c6_a_message_that_comes_twice_buys_one(world, chat):
    ask_id = bought(world, chat, BAD, GOOD)
    steps(world)
    [message] = world.queue
    world.queue.append(message)
    assert finish(world, ask_id)["state"] == "placed"
    assert len(world.fake.submits) == 2


def test_c7_it_sees_what_the_video_shows_beside_her_footage_and_her_words(world, chat, tmp_path):
    kept = slots(world)
    kept[1] = {**kept[1], "in_s": 9.0, "duration_s": 1.0}  # starts one second into its piece
    save(world, timeline_slots=kept)
    ask_id = bought(world, chat, GOOD)
    assert finish(world, ask_id)["state"] == "placed"
    [seen] = world.looker.calls
    assert SNOW["request"] in seen["prompt"] and "BEFORE" in seen["prompt"]
    assert "on screen for 1.0 seconds" in seen["prompt"]
    piece = tmp_path / "piece.mp4"
    [upload] = [r.content for r in world.fake.requests if r.method == "PUT"]
    piece.write_bytes(upload)
    sheets = [np.asarray(Image.open(io.BytesIO(jpeg))) for jpeg in seen["frames"]]
    for sheet, frame in zip(
        sheets, boundary_pictures.read_frames(piece, [1.05, 1.5, 1.95]), strict=True
    ):
        assert sheet.shape[1] == 432 * 2 + 16
        assert sheet[60:, 10:420].mean() == pytest.approx(float(frame.mean()), abs=4)


def test_c7_a_new_clip_is_judged_alone(world, chat):
    ask_id = bought(world, chat, GOOD, ask=PLANE)
    assert finish(world, ask_id)["state"] == "placed"
    [seen] = world.looker.calls
    assert "no footage to compare" in seen["prompt"]
    assert Image.open(io.BytesIO(seen["frames"][0])).width == 432


def test_c8_nothing_is_bought_for_a_clip_that_changed(world, chat):
    ask_id = bought(world, chat, BAD)
    steps(world)
    kept = slots(world)
    kept[1] = {**kept[1], "in_s": 5.0}
    save(world, timeline_slots=kept)
    shown = finish(world, ask_id)
    assert (shown["state"], shown["code"]) == ("ready", "ask_clip_gone")
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize("again", ["", "Snow.", f"{BAD['again']} A big title says SNOW."])
def test_c9_words_that_cannot_be_sent_leave_the_first_ones(world, chat, again):
    ask_id = bought(world, chat, {**BAD, "again": again}, GOOD)
    assert finish(world, ask_id)["state"] == "placed"
    assert words(world) == [SNOW["prompt"]] * 2
