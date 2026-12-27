"""What the iPhone app sends for a transition and a loop, and what the real routes answer.

``tests/fixtures/cut_effects_wire.json`` holds one whole order of each, recorded here from the real
routes with the fake provider. ``CutEffectWireTests.swift`` makes the same moves with the app's own
client, compares what it sends with these requests and reads these answers. So neither side can
change a route, a field or a word it decides by while the other keeps the old one.

Record again after a deliberate change: ``KRIA_RECORD_WIRE=1 pytest <this file>``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from app.pipeline import transition_frames
from tests.fixtures import transition_clips as clips
from tests.kria import effect_group_chain as phone
from tests.kria import test_loops_postgres as loop_tests
from tests.kria import test_transitions_postgres as cut_tests
from tests.kria.test_cut_effects_postgres import world as cut_world  # noqa: F401
from tests.kria.test_transitions_postgres import world as transition_world  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(120)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "cut_effects_wire.json"
#: What the app decides by. Everything else is compared by kind only.
DECIDES = frozenset(
    {"state", "code", "recommended", "estimate_usd", "seconds", "can_choose", "pending"}
    | {"bypassed", "sound", "duration_s", "balance", "opening_closes", "has_music", "passes"}
)


def kind(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {name: kind(part, name) for name, part in value.items()}
    if isinstance(value, list):
        return [kind(part) for part in value]
    if key in DECIDES:
        return value
    return "number" if isinstance(value, int | float) else type(value).__name__


class Recorder:
    def __init__(self, world: Any) -> None:
        self.world = world
        self.steps: list[dict[str, Any]] = []

    def __call__(self, name: str, method: str, path: str, body: dict | None = None) -> Any:
        answer = self.world.http(method, f"/plan-items/{self.world.edit.item_id}{path}", json=body)
        read = answer.json() if answer.content else None
        self.steps.append(
            {
                "name": name,
                "method": method,
                "path": path,
                "body": body,
                "status": answer.status_code,
                "answer": read,
            }
        )
        return read


def agrees(name: str, steps: list[dict[str, Any]]) -> None:
    kept = json.loads(FIXTURE.read_text()) if FIXTURE.exists() else {}
    if os.environ.get("KRIA_RECORD_WIRE") == "1":
        FIXTURE.write_text(json.dumps({**kept, name: steps}, indent=1, ensure_ascii=False) + "\n")
        return
    assert [step["name"] for step in steps] == [step["name"] for step in kept[name]]
    for now, before in zip(steps, kept[name], strict=True):
        assert now["status"] == before["status"], now
        assert kind(now["answer"]) == kind(before["answer"]), now["name"]


@pytest.fixture(autouse=True)
def nobody_reads_words(monkeypatch):
    """Some machines have Tesseract and some not. Without it the answer carries a word of caution,
    and that is the answer the app has more to do with."""
    unread = transition_frames.check("unverified", reason="ocr_unavailable")
    monkeypatch.setattr(transition_frames, "_new_words", lambda *_: unread)


def test_a_transition_as_the_app_orders_it(transition_world):  # noqa: F811
    world = transition_world
    ask, cut, idea = Recorder(world), cut_tests.pair(world), cut_tests.IDEA
    ask("options", "POST", "/transitions/options", cut)
    group_id = ask("add", "POST", "/transitions", {**cut, "duration_s": 2, "balance": 0.5})[
        "group_id"
    ]
    one = f"/transitions/{group_id}"
    digest = ask("quote", "POST", f"{one}/quote", {"idea": idea})["digest"]
    other = {**idea, "opening": "warm fog"}
    ask("make refused", "POST", f"{one}/takes", {"idea": other, "digest": digest})
    ask("make", "POST", f"{one}/takes", {"idea": idea, "digest": digest})
    world.work()
    phone.posters(world)
    [effect] = ask("list", "GET", "/transitions")["transitions"]
    [take] = effect["takes"]
    ask("choose", "POST", f"{one}/takes/{take['take_id']}/choose")
    ask("quote again", "POST", f"{one}/quote", {"idea": idea})
    ask("change", "POST", one, {"bypassed": True})
    ask("remove", "DELETE", one)
    ask("list empty", "GET", "/transitions")
    agrees("transition", ask.steps)


def test_a_loop_as_the_app_orders_it(transition_world):  # noqa: F811
    world = transition_world
    world.kinds = ("sun", "fence", "lamp")
    ask, idea = Recorder(world), loop_tests.IDEA
    ask("options", "POST", "/loop/options")
    ask("add", "POST", "/loop", {"duration_s": 2})
    world.fake.media = clips.smooth(*loop_tests.boundary(world))
    digest = ask("quote", "POST", "/loop/quote", {"idea": idea})["digest"]
    ask("make", "POST", "/loop/takes", {"idea": idea, "digest": digest})
    world.work()
    phone.posters(world)
    [take] = ask("read", "GET", "/loop")["loop"]["takes"]
    ask("choose", "POST", f"/loop/takes/{take['take_id']}/choose")
    ask("change", "POST", "/loop/change", {"sound": "fade"})
    ask("remove", "DELETE", "/loop")
    agrees("loop", ask.steps)
