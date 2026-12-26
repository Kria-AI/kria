"""The iPhone's inspector of a generated moment, against the real routes on Postgres (KRI-1819).

``saved_moments.json`` holds what the server answers to each thing a creator does in the inspector.
``SavedMomentTests.swift`` replays it in the app and compares the bodies the app sends with it. This
test does the same things and checks that the server still answers so.
"""

# ruff: noqa: F811 - the fixtures come from the suite of the moments themselves
from __future__ import annotations

import json
import os

import pytest

from tests.kria import effect_group_chain as phone
from tests.kria.test_effect_groups_iphone import LANES, WIRE, Names
from tests.kria.test_effect_groups_postgres import (  # noqa: F401 - fixtures
    clip,
    moments,
    spent,
    world,
)
from tests.services.scene_harness import require_test_database

pytest.importorskip("app.routes.effect_groups")
require_test_database()

pytestmark = pytest.mark.timeout(150)

MOMENTS = WIRE.with_name("saved_moments.json")


def test_the_inspector_answers_what_the_app_was_built_on(moments):
    from tests.kria.test_effect_group_edits_postgres import another_take

    saved = phone.save_edit(moments, effect_groups=phone.sections(moments)["effect_groups"])
    assert saved.status_code == 200, saved.text
    video = phone.variant(moments)
    told: dict = {"opened": {lane: video[lane] for lane in LANES}, "steps": {}}
    base = f"/plan-items/{moments.edit.item_id}/effect-groups"
    listed = moments.http("GET", base).json()

    def note(name: str, answer=None, body: dict | None = None, path: str = "") -> dict:  # noqa: ANN001
        payload = phone.read(moments)["snapshot"]["editor_payload"]
        draft = payload["sections"]
        told["steps"][name] = {
            "path": path,
            "body": body,
            "status": answer.status_code if answer is not None else 200,
            "answer": answer.json() if answer is not None else listed,
            "draft": {lane: draft[lane] for lane in LANES if lane in draft},
            # The lanes a change touched are in the payload a second time. The phone stages those.
            "touched": {lane: payload[lane] for lane in LANES if lane in payload},
        }
        return told["steps"][name]["answer"]

    def act(name: str, method: str, path: str, at: dict, **more) -> dict:  # noqa: ANN003
        body = {key: at[key] for key in ("draft_revision", "base_generation")} | more
        return note(name, moments.http(method, base + path, json=body), body, path)

    note("listed")
    opened = listed
    title = "/opening/children/title"
    listed = act("recoloured", "PATCH", title, listed, patch={"color": "#FFCC00"})
    act("stale", "PATCH", title, opened, patch={"color": "#112233"})
    listed = act("hidden", "PATCH", title, listed, patch={"visible": False})
    listed = act("undone", "POST", "/opening/undo", listed)
    texts = phone.sections(moments)["text_elements"]
    phone.write(
        moments,
        text_elements=[
            row | ({"x_frac": 0.3, "y_frac": 0.6} if row["id"] == "title-1" else {})
            for row in texts
        ],
    )
    listed = moments.http("GET", base).json()
    note("moved_by_hand")
    paid_for = another_take(moments, moments.goals["id"])
    paid = spent(moments)
    listed = moments.http("GET", base).json()
    note("candidate")
    listed = act("accepted", "POST", f"/goals/takes/{paid_for}/accept", listed)
    listed = act("restored", "POST", f"/goals/takes/{moments.goals['id']}/accept", listed)
    listed = act("rejected", "POST", f"/goals/takes/{paid_for}/reject", listed)
    act("chosen", "POST", f"/goals/takes/{paid_for}/accept", listed)
    saved = phone.save_edit(moments, effect_groups=phone.sections(moments)["effect_groups"])
    assert saved.status_code == 200, saved.text
    told["reopened"] = {lane: phone.variant(moments)[lane] for lane in LANES}
    assert spent(moments) == paid

    names = Names()
    names.seen[video["sound_effects"][0]["sound_effect_id"]] = "@sound@"
    told = names.hide(told)
    if os.environ.get("KRIA_RECORD_MOMENTS"):
        MOMENTS.write_text(
            json.dumps(told, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        )
    assert told == json.loads(MOMENTS.read_text())
