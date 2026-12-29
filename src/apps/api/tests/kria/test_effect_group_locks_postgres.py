"""What plays whole may not be cut through a moment either (KRI-1819), on real Postgres: the lock
the phone reads, and every way of saving another length of it. The Save's own refusals are
KRI-1741's and KRI-1715's; nothing here repeats them.
"""

# ruff: noqa: F811 - the fixtures come from the suites of the edits themselves
from __future__ import annotations

import copy
import json

import pytest
from fastapi import HTTPException

from app.config import settings
from app.database import sync_session
from app.services import effect_group_edits as edits
from app.services import effect_group_inspector as inspector
from app.services.kria_editor_ops import compile_editor_ops
from tests.kria.test_effect_group_edits_postgres import (
    everything,
    listing,
    ok,
    patch,
    refused,
    undo_group,
)
from tests.kria.test_effect_groups_postgres import (  # noqa: F401 - fixtures
    clip,
    moments,
    world,
)
from tests.routes import test_scene_montage as montage
from tests.routes import test_scene_segment_commit as talking
from tests.routes.test_scene_montage import world as montage_world  # noqa: F401 - fixture
from tests.routes.test_scene_segment_commit import _phone_build  # noqa: F401 - used below

pytestmark = pytest.mark.timeout(150)


def of_picture(ref: dict) -> dict:
    return {
        "id": "scene",
        "version": 1,
        "kind": "speech_overlay",
        "placement": {"type": "cover", "start_s": 0.0, "end_s": 3.0},
        "children": [{"id": "picture", "role": "picture", "ref": ref}],
        "sources": [],
        "takes": [],
    }


def trim(part: str = "scene/picture") -> dict:
    group, child = part.split("/")
    change = {"group_id": group, "child_id": child, "patch": {"end_s": 1.0}}
    return {"op": edits.OP, **change}


async def test_26_a_montage_scene_clip_is_locked_and_her_own_clips_are_not(
    montage_world, monkeypatch
):
    world = montage_world
    monkeypatch.setattr(settings, "effect_groups_enabled", True)
    monkeypatch.setattr(settings, "effect_groups_user_ids", ["*"])
    set_id, picked = await montage._picked(world, montage.PROMPTS[0])
    await montage._made(world, set_id, picked[0].id)
    scene = montage._payload(world)["timeline_slots"][0]
    with sync_session() as db:
        told = inspector.read(db, world.user_id, world.item_id)
    lock = {"refused": ["trim", "split", "speed"], "may_move": True, "code": "length_changed"}
    assert told["locks"] == [{"lane": "timeline_slots", "row_id": scene["slot_id"], **lock}]

    # What the lock says is what a Save does, and no change to a moment gets around it.
    payload = montage._payload(world)
    payload["timeline_slots"][0] = {**scene, "duration_s": scene["duration_s"] - 1}
    with pytest.raises(HTTPException) as error:
        montage._save(world, payload)
    assert told["locks"][0]["code"] in json.dumps(error.value.detail)

    from app.services.kria_editor_ops import resolve_editor_base
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    job = load_job(world)
    draft = montage.chain.head(world)
    edit = resolve_editor_base(job, job.assembly_plan["variants"][0], draft).projected
    group = of_picture({"lane": "timeline_slots", "row_id": scene["slot_id"]})
    edit["effect_groups"] = [group]
    with pytest.raises(edits.ChildRefused) as closed:
        compile_editor_ops(job, edit, [trim()])
    assert closed.value.code == "effect_group_field_unavailable"


def test_26_a_scene_that_pauses_her_take_is_locked(monkeypatch, _phone_build):
    job = talking.segment_job(monkeypatch)
    monkeypatch.setattr(settings, "effect_groups_enabled", True)
    monkeypatch.setattr(settings, "effect_groups_user_ids", ["*"])
    talking._draft_and_save(
        job, [{"op": "add_scene_segment", "asset_id": talking.BETWEEN, "at_s": talking.GAP_S}]
    )
    edit = job.assembly_plan["variants"][0]
    card = next(row for row in edit["media_overlays"] if row["display_mode"] == "segment")
    assert [(row["lane"], row["row_id"]) for row in inspector.locks(job, edit)] == [
        ("media_overlays", card["id"])
    ]
    edit = {
        **copy.deepcopy(edit),
        "effect_groups": [of_picture({"lane": "media_overlays", "row_id": card["id"]})],
    }
    with pytest.raises(edits.ChildRefused) as closed:
        compile_editor_ops(job, edit, [trim()])
    assert (closed.value.code, closed.value.fields) == (
        "effect_group_field_unavailable",
        ("end_s",),
    )


def test_25_a_moment_is_not_put_back_onto_a_retimed_video(moments, monkeypatch):
    """A scene was set in the take since, so every second after it moved."""
    world = moments
    ok(patch(world, "opening/title", {"start_s": 1.0}))
    before = everything(world)
    clock = inspector._clock
    head = listing(world)["draft_revision"]
    ok(patch(world, "goals/picture", {"end_s": 10.4}))
    ok(undo_group(world, "opening"))
    ok(undo_group(world, "opening"))
    assert before["text_elements", "title-1"] == everything(world)["text_elements", "title-1"]

    opened: list[dict] = []

    def retimed(job, edit: dict):  # noqa: ANN001, ANN202
        opened.append(edit)
        return (clock(job, edit), len(opened))

    monkeypatch.setattr(inspector, "_clock", retimed)
    written = everything(world)
    code = refused(undo_group(world, "opening"), 409)["code"]
    assert code == "effect_group_video_retimed"
    assert everything(world) == written and listing(world)["draft_revision"] > head


def test_25_the_clock_is_the_clips_and_the_pauses(monkeypatch, _phone_build):
    job = talking.segment_job(monkeypatch)
    then = copy.deepcopy(job.assembly_plan["variants"][0])
    talking._draft_and_save(
        job, [{"op": "add_scene_segment", "asset_id": talking.BETWEEN, "at_s": talking.GAP_S}]
    )
    now = job.assembly_plan["variants"][0]
    assert inspector._clock(job, then) != inspector._clock(job, now)
    recoloured = {**now, "text_elements": [{"id": "t", "text": "Hi", "start_s": 0, "end_s": 1}]}
    assert inspector._clock(job, recoloured) == inspector._clock(job, now)
