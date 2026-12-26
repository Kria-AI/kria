"""What the iPhone sends and reads for an illustrated intro, against the real routes (KRI-1828).

``illustrated_intro.json`` holds each request the app makes and what the server answered.
``IllustratedIntroTests.swift`` compares the bodies the app sends with it and reads its answers.
This test makes the same requests and checks that the server still answers so.
"""

# ruff: noqa: F811 - the fixtures come from the suite of the intro itself
from __future__ import annotations

import json
import os

import pytest

from tests.kria import effect_group_chain as phone
from tests.kria.test_effect_groups_iphone import WIRE
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    WORDS,
    ask,
    colors,
    footage,
    intro_clip,
    ok,
    patch,
    request,
    save,
    world,
)
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

INTRO = WIRE.with_name("illustrated_intro.json")


def test_the_intro_answers_what_the_app_was_built_on(colors):
    world = colors
    steps: dict = {}
    names: dict[str, str] = {}

    def act(name: str, path: str, body: dict | None = None, method: str = "POST") -> dict:
        answer = ask(world, path, body, method)
        steps[name] = {
            **{"method": method, "path": path, "body": body},
            **{"status": answer.status_code, "answer": answer.json()},
        }
        return answer.json()

    def colored(name: str, warmth: float) -> None:
        """What the draft says of the picture's colors, and the clip the server gives them to."""
        ok(patch(world, "grade", warmth=warmth))
        clip = intro_clip(save(world))
        [group] = phone.variant(world)["effect_groups"]
        kept = [c for c in group["children"] if c["role"] in ("grade", "picture")]
        names[next(c for c in kept if c["role"] == "picture")["ref"]["row_id"]] = f"@{name}@"
        group = {"id": group["id"], "version": group["version"], "children": kept}
        steps[name] = {"groups": [group], "clip": clip.id, "grade": clip.grade.model_dump()}

    asked = request("insert")
    act("none", "", method="GET")
    price = act("quoted", "/quote", asked)
    names[price["approved_digest"]] = "@digest@"
    approved = {key: price[key] for key in ("version", "attempt", "approved_digest")}
    made = act("ordered", "/takes", {**asked, **approved})["take_id"]
    names[made] = "@take@"
    act("making", f"/takes/{made}", method="GET")
    world.work()
    phone.posters(world)
    act("ready", f"/takes/{made}", method="GET")
    order = {"take_id": made, "placement": "insert", "locale": "en", "words": WORDS}
    placed = act("placed", "", order)
    names[placed["intro"]["group_id"]] = "@intro@"
    act("switched", "/locale", {"locale": "tr"})
    colored("colored_insert", 0.4)
    act("moved", "", {**order, "placement": "cover", "locale": "tr", "words": {}})
    colored("colored_cover", 0.6)
    act("removed", "", method="DELETE")

    told = json.dumps(steps, ensure_ascii=False, sort_keys=True, indent=1)
    for value, name in names.items():
        told = told.replace(value, name)
    if os.environ.get("KRIA_RECORD_MOMENTS"):
        INTRO.write_text(told + "\n")
    assert json.loads(told) == json.loads(INTRO.read_text())
