"""Kria writes the ideas for the illustrated opening, through the phone's routes (KRI-1828).

The model that looks and the one that makes the clip are fakes. The pictures cut from the stored
clips, both ledgers, the paid operation, the draft and the Save are real.

Failure list, written before the tests. Each number is a test here.

 1. The creator fills something in before Kria has anything to show, or must write a title.
 2. The model sees another frame than the one the clip starts on, or another opening shot.
 3. Reading ideas buys a clip, or opening the page again pays for the same look twice.
 4. A tap buys twice, above the price shown, or while the first clip is still being made.
 5. What the creator typed is ignored, rewritten away, or needs the model to be there.
 6. A bad answer reaches the creator: an unknown picture, lettering, no title, a broken reply.
 7. An idea is used after the video opens on another clip.
 8. A video that cannot take an inserted clip gets ideas that can never be placed.
 9. A failed clip can never be tried again.
10. A closed switch still gives ideas, or the chat's public state carries the prompts.
"""

# ruff: noqa: F811 - the fixtures come from the suite of the intro itself
from __future__ import annotations

import io
import json
import re
import uuid
from typing import Any

import numpy as np
import pytest
from PIL import Image

from app.agents import _openai_vision as vision
from app.agents._runtime import TransientError
from app.config import settings
from app.database import sync_session
from app.models import CreationThread
from app.services import intro_ideas
from tests.kria import effect_group_chain as phone
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    ask,
    footage,
    intro_clip,
    ok,
    paid,
    refused,
    save,
    slots,
    words_shown,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(120)

MOVE = (
    "The camera dives into the pink gelato until its melting swirl covers the whole frame and "
    "loosens into blue ink lines. The lines draw a steep street in true perspective, colour "
    "floods in, and the camera lands softly on the real street. Live action, one speed ramp."
)
IDEA = {
    **{"picture_id": "p1", "name": "Gelato into street", "line": "The gelato melts into ink."},
    **{"prompt": MOVE, "zoom": 2.0, "center_x": 0.4, "center_y": 0.6},
    **{"title": "Lisboa", "subtitle": "The gelato run"},
}


class Looker:
    """The model that looks. ``answer`` is what it writes; every request is kept."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer: list[dict[str, Any]] = [IDEA]
        self.raw: str | None = None
        self.fails: Exception | None = None

    def invoke_images(self, _client, prompt, frames, schema, **_):  # noqa: ANN001, ANN201
        self.calls.append({"prompt": prompt, "frames": frames})
        if self.fails:
            raise self.fails
        turn = len(self.calls)
        written = [{**idea, "prompt": f"{idea['prompt']} Take {turn}."} for idea in self.answer]
        return vision.VisionResult(
            raw_text=self.raw or json.dumps({"schema_version": 1, "ideas": written}),
            response_id=f"resp_{turn}",
            status="completed",
            usage=vision.VisionUsage(input_tokens=6000, output_tokens=900),
            model_used=vision.VISION_MODEL,
        )

    def wish(self) -> str:
        found = re.search(r"when they left it to you\).*?\n(\".*\")\n", self.calls[-1]["prompt"])
        return json.loads(found[1])


@pytest.fixture
def world(intro_world, monkeypatch):  # noqa: ANN001, ANN201
    looker = Looker()
    monkeypatch.setattr(
        vision.OpenAIVisionClient,
        "invoke_images",
        lambda *args, **kw: looker.invoke_images(*args, **kw),
    )
    monkeypatch.setattr(settings, "ai_openai_monthly_budget_usd", 100)
    monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 100)
    intro_world.looker = looker
    return intro_world


def ideas(world: Any, **body: Any) -> dict[str, Any]:
    return ok(ask(world, "/ideas", body))


def tapped(world: Any, idea: dict[str, Any], **changed: Any) -> Any:
    body = {"tap": str(uuid.uuid4()), "estimate_usd": idea["estimate_usd"], **changed}
    return ask(world, f"/ideas/{idea['id']}/make", body)


def finish(world: Any, made: dict[str, Any]) -> str:
    world.work()
    phone.posters(world)
    return ok(ask(world, f"/takes/{made['take_id']}", method="GET"))["state"]


def place(world: Any, made: dict[str, Any]) -> dict[str, Any]:
    named = ("take_id", "placement", "locale", "words")
    return ok(ask(world, "", {key: made[key] for key in named}))["intro"]


def test_1_no_words_are_needed_and_one_tap_makes_a_clip_that_plays(world):
    [idea] = ideas(world)["ideas"]
    assert (idea["name"], idea["title"], idea["subtitle"]) == (
        *("Gelato into street", "Lisboa"),
        "The gelato run",
    )
    assert (idea["estimate_usd"], idea["seconds"]) == ("0.30", 3)
    assert paid(world)[0] == 0
    made = ok(tapped(world, idea))
    assert finish(world, made) == "ready"
    [sent] = [submit["payload"] for submit in world.fake.submits]
    assert sent["prompt"].startswith(MOVE) and sent["prompt"].count("No cuts") == 1
    placed = place(world, made)
    assert (placed["placement"], placed["ends_on_opening"]) == ("insert", True)
    recipe = save(world)
    assert intro_clip(recipe).timeline_start == 0
    assert {"Lisboa", "The gelato run"} <= words_shown(recipe)


def test_2_the_model_sees_the_moments_of_the_video_and_its_opening_shot(world):
    [idea] = ideas(world)["ideas"]
    [call] = world.looker.calls
    assert len(call["frames"]) == 6
    first = float(slots(world)[0]["in_s"])
    halves = []
    for jpeg in call["frames"]:
        both = np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"), dtype=float)
        halves.append((both[:, 40:200].mean(), both[:, -200:-40].mean()))

    def shade(at_s: float) -> float:
        """The footage: frame ``n`` has video level ``16 + n * 0.6``."""
        return at_s * 30 * 0.6 * 255 / 219

    assert all(right == pytest.approx(shade(first), abs=4) for _, right in halves)
    assert halves[1][0] == pytest.approx(shade(idea["start"]["source_s"]), abs=4)
    assert (idea["start"]["zoom"], idea["start"]["center_x"]) == (2.0, 0.4)


def test_3_the_same_video_is_looked_at_once_and_reading_buys_nothing(world, monkeypatch):
    first = ideas(world)
    assert ideas(world) == first
    assert len(world.looker.calls) == 1
    more = ideas(world, another=True)["ideas"]
    assert len(world.looker.calls) == 2 and len(more) == 2
    assert "Gelato into street: The gelato melts into ink." in world.looker.calls[1]["prompt"]
    assert more[1]["id"] == first["ideas"][0]["id"]
    monkeypatch.setattr(intro_ideas, "MAX_PAID_LOOKS", 2)
    limit = ideas(world, another=True)
    assert (limit["code"], limit["ideas"], len(world.looker.calls)) == ("ideas_limit", more, 2)
    assert world.fake.submits == []


def test_3_a_video_with_no_idea_is_not_looked_at_again(world):
    world.looker.answer = []
    assert ideas(world)["code"] == ideas(world)["code"] == "intro_no_ideas"
    assert len(world.looker.calls) == 1


def test_4_one_tap_buys_once_and_never_above_the_price(world):
    [idea] = ideas(world)["ideas"]
    assert refused(tapped(world, idea, estimate_usd="0.29")) == "intro_quote_changed"
    assert paid(world)[:2] == (0, 0)
    tap = str(uuid.uuid4())
    first, again = (ok(tapped(world, idea, tap=tap)) for _ in range(2))
    other = ok(tapped(world, idea))
    assert first["take_id"] == again["take_id"] == other["take_id"]
    assert finish(world, first) == "ready"
    assert ok(tapped(world, idea))["take_id"] == first["take_id"]
    assert len(world.fake.submits) == 1


def test_5_a_typed_prompt_reaches_the_model_and_its_idea_comes_first(world):
    ideas(world)
    world.looker.answer = [{**IDEA, "name": "Hers"}]
    said = 'start on the "tram", title Lisbon summer'
    found = ideas(world, wish=said)["ideas"]
    assert world.looker.wish() == said
    assert [idea["name"] for idea in found] == ["Hers", "Gelato into street"]


@pytest.mark.parametrize("why", ["off", "down", "nothing"])
def test_5_a_typed_prompt_works_without_the_model(world, monkeypatch, why):
    if why == "off":
        monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 0)
        assert ideas(world)["code"] == "ideas_unavailable"
    if why == "down":
        world.looker.fails = TransientError("down")
    if why == "nothing":
        world.looker.answer = []
    [idea] = ideas(world, wish="the tram melts into watercolour")["ideas"]
    assert idea["line"] == "the tram melts into watercolour" and idea["title"]
    made = ok(tapped(world, idea))
    assert finish(world, made) == "ready"
    assert world.fake.submits[0]["payload"]["prompt"].startswith("the tram melts into watercolour")
    place(world, made)


def test_6_ideas_that_cannot_be_used_are_dropped(world):
    world.looker.answer = [
        {**IDEA, "picture_id": "p9"},
        {**IDEA, "prompt": f"{MOVE} A big title appears"},
        {**IDEA, "title": " "},
        {**IDEA, "name": "Good", "zoom": 40, "center_x": -2},
    ]
    [idea] = ideas(world)["ideas"]
    assert (idea["name"], idea["start"]["zoom"], idea["start"]["center_x"]) == ("Good", 3, 0)


def test_6_a_broken_reply_is_no_answer_and_buys_nothing(world):
    world.looker.raw = '{"schema_version": 1, "ideas": [{"pic'
    assert ideas(world)["code"] == "ideas_unavailable"
    assert world.fake.submits == []


def test_7_an_idea_is_not_used_when_the_video_opens_on_another_clip(world):
    [idea] = ideas(world)["ideas"]
    kept = slots(world)
    save(world, timeline_slots=[kept[1], kept[0], kept[2]])
    assert refused(tapped(world, idea)) == "intro_idea_gone"
    assert world.fake.submits == []


def test_8_a_video_that_cannot_take_an_insert_is_covered_instead(world, monkeypatch):
    monkeypatch.setattr(intro_ideas.scene_clips, "blocked_lanes", lambda *_: ["drawings"])
    [idea] = ideas(world)["ideas"]
    made = ok(tapped(world, idea))
    assert made["placement"] == "cover"
    assert finish(world, made) == "ready"
    assert place(world, made)["ends_on_opening"]


def test_9_a_failed_clip_is_made_again_by_a_new_tap(world):
    [idea] = ideas(world)["ideas"]
    world.fake.fail_with = "internal_error"
    tap = str(uuid.uuid4())
    first = ok(tapped(world, idea, tap=tap))
    assert finish(world, first) == "failed"
    assert ok(tapped(world, idea, tap=tap))["take_id"] == first["take_id"]
    world.fake.fail_with = None
    second = ok(tapped(world, idea))
    assert second["take_id"] != first["take_id"]
    assert finish(world, second) == "ready"


def test_10_a_closed_switch_gets_nothing_and_the_chat_has_no_prompts(world, monkeypatch):
    [idea] = ideas(world)["ideas"]
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        assert intro_ideas.STATE_KEY in thread.state
    answer = world.http("GET", f"/creation-threads/{world.edit.thread_id}")
    assert answer.status_code == 200 and "pink gelato" not in answer.text
    monkeypatch.setattr(settings, "effect_groups_enabled", False)
    assert refused(ask(world, "/ideas", {})) == "effect_groups_disabled"
    assert refused(tapped(world, idea)) == "effect_groups_disabled"
    assert len(world.looker.calls) == 1
