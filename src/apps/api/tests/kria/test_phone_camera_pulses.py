"""Zoom pulses and the held zoom-in on phone edits (KRI-1997), through the real Save, the real
chat compiler and the recipe contract.

Failure modes, one test each:
- the phone draws another curve than the cloud, or a plain pulse changes its bytes (an older
  build would then refuse a video it can draw);
- the switch ships on, or opens without the verified token or a build that draws the hold;
- a Save on any phone edit shape refuses or drops the pulse; a later Save that never mentions it
  drops it; a shorter cut leaves it past the end;
- a Range trim leaves the pulse on other footage;
- an old build is handed a hold it cannot decode, or is turned away from a pulse it can;
- with the switch off a pulse gets in, or a cloud-only rule changes;
- chat still refuses it on a phone edit, or offers it while the gate is closed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.config import Settings
from app.kria.portable_camera import CameraPulse
from app.pipeline.camera_effects import camera_effect_amount
from app.pipeline.phone_recipe_shared import with_camera_pulses
from app.routes import device_render
from app.routes import generative_jobs as gj
from app.services import phone_rollout
from app.services.client_protocol import (
    PHONE_CAMERA_PULSE_PROTOCOL,
    clear_request_context,
    set_client_protocol,
)
from app.services.device_render import device_status
from app.services.kria_editor_ops import build_editor_snapshot
from tests.agents.test_clip_dim_ai import _caps, _parse, _three_clips
from tests.routes._editor_save_matrix import VARIANT, order_required_job
from tests.routes.test_clip_dim_editor_save import _authored_session, _guided_save
from tests.routes.test_phone_subtitled_editor_commit import _sfx_payload, phone_job, save
from tests.services.test_kria_editor_ops import _job, compile_editor_ops

ROOT = Path(__file__).resolve().parents[5]
PARITY = json.loads((ROOT / "tests/fixtures/camera-pulses/parity-v1.json").read_text())
PULSE = {"id": "p1", "start_s": 1.0, "end_s": 2.0, "intensity": 0.05, "easing": "sine_pulse"}
HOLD = {"id": "h1", "start_s": 1.0, "end_s": 4.0, "intensity": 0.06, "easing": "ease_in_hold"}


@pytest.fixture(autouse=True)
def _reset_protocol():
    clear_request_context()
    yield
    clear_request_context()


def _open(monkeypatch, *, enabled=True, verified=True, protocol=PHONE_CAMERA_PULSE_PROTOCOL):
    monkeypatch.setattr(gj.settings, "phone_camera_pulses_enabled", enabled)
    tokens = set(gj.settings.phone_render_verified_features) - {"cameraEffects"}
    monkeypatch.setattr(
        gj.settings,
        "phone_render_verified_features",
        sorted(tokens | ({"cameraEffects"} if verified else set())),
    )
    if protocol is not None:
        set_client_protocol(protocol)


def _pulses(job, variant_id):
    recipe = device_status(job, variant_id).request.recipe
    return [(p.id, p.start, p.end, p.easing) for p in recipe.camera_pulses]


def test_the_shared_curve_is_the_clouds_and_a_plain_pulse_keeps_its_bytes():
    for case in PARITY["cases"]:
        effect = {**case["pulse"], "start_s": case["pulse"]["start"], "end_s": case["pulse"]["end"]}
        for sample in case["samples"]:
            assert camera_effect_amount(effect, sample["time"]) == pytest.approx(
                sample["amount"], abs=1e-9
            )
        assert CameraPulse.model_validate(case["pulse"]).model_dump() == case["pulse"]
    assert "easing" not in CameraPulse(id="a", start=0, end=1, intensity=0.04).model_dump()


def test_it_ships_off_and_needs_the_switch_the_token_and_the_build(monkeypatch):
    assert Settings.model_fields["phone_camera_pulses_enabled"].default is False
    job = phone_job(monkeypatch)
    variant = job.assembly_plan["variants"][0]
    _open(monkeypatch)
    assert gj._editor_capabilities(job, variant)["camera_effects"] is True
    for closed in (
        {"enabled": False},
        {"verified": False},
        {"protocol": PHONE_CAMERA_PULSE_PROTOCOL - 1},
    ):
        _open(monkeypatch, **closed)
        assert gj._editor_capabilities(job, variant)["camera_effects"] is False, closed


def test_a_talking_save_pins_both_shapes_and_later_saves_keep_them(monkeypatch):
    job = phone_job(monkeypatch)
    _open(monkeypatch)
    save(job, camera_effects=[PULSE, {**HOLD, "start_s": 2.0, "end_s": 4.0}])
    expected = [("p1", 1.0, 2.0, None), ("h1", 2.0, 4.0, "ease_in_hold")]
    assert _pulses(job, "subtitled") == expected
    recipe = device_status(job, "subtitled").request.recipe
    assert "cameraEffects" in recipe.required_capabilities

    variant = job.assembly_plan["variants"][0]
    gj.prepare_editor_commit(
        job,
        "subtitled",
        gj.EditorCommitRequest(
            base_generation=variant["render_generation_id"],
            sound_effects=[_sfx_payload(at_s=4.0)],
        ),
        user_id="owner",
        plan_item_id="item",
    )
    assert _pulses(job, "subtitled") == expected

    gj.prepare_editor_commit(
        job,
        "subtitled",
        gj.EditorCommitRequest(
            base_generation=job.assembly_plan["variants"][0]["render_generation_id"],
            editor_state_version=1,
            camera_effects=[],
            deletions=[{"kind": "camera_effect", "id": i} for i in ("p1", "h1")],
        ),
        user_id="owner",
        plan_item_id="item",
    )
    assert _pulses(job, "subtitled") == []


def test_a_guided_montage_save_pins_a_pulse_and_a_clip_save_keeps_it(monkeypatch):
    job, variant, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch)
    gj.prepare_editor_commit(
        job,
        VARIANT,
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant),
            editor_state_version=1,
            guided_revision_number=gj._guided_v2_revision(job, variant)["revision_number"],
            camera_effects=[PULSE],
        ),
    )
    assert _pulses(job, VARIANT) == [("p1", 1.0, 2.0, None)]
    variant = next(v for v in job.assembly_plan["variants"] if v["variant_id"] == VARIANT)
    _guided_save(job, variant, gj.editor_deletion_timeline(job, variant))
    assert _pulses(job, VARIANT) == [("p1", 1.0, 2.0, None)]


def test_an_authored_save_pins_a_pulse(monkeypatch):
    from app.services.authored_editor import prepare_authored_editor_commit

    save_slot, job = _authored_session(monkeypatch)
    _open(monkeypatch)
    save_slot(gj.TimelineSlotEdit(clip_index=1, in_s=2, duration_s=3))
    prepare_authored_editor_commit(
        job,
        "original_text",
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(job.assembly_plan["variants"][0]),
            editor_state_version=1,
            camera_effects=[PULSE],
        ),
        validation_arguments={},
    )
    assert _pulses(job, "original_text") == [("p1", 1.0, 2.0, None)]


def test_a_shorter_cut_clamps_or_drops_a_pulse_and_none_strips_it(monkeypatch):
    recipe = device_status(phone_job(monkeypatch), "subtitled").request.recipe
    total = recipe.duration
    late = {**PULSE, "id": "late", "start_s": total - 1.0, "end_s": total + 0.5}
    gone = {**PULSE, "id": "gone", "start_s": total + 1, "end_s": total + 2}
    out = with_camera_pulses(recipe, [late, gone])
    assert [(p.id, p.end <= total) for p in out.camera_pulses] == [("late", True)]
    stripped = with_camera_pulses(out, None)
    assert stripped.camera_pulses == [] and stripped == recipe
    assert with_camera_pulses(recipe, None) is recipe


def test_a_range_trim_moves_the_pulse_with_its_footage(monkeypatch):
    from tests.routes import test_phone_talking_range_commit as rng

    job = rng.talking_job(monkeypatch)
    _open(monkeypatch)
    job.assembly_plan["variants"][0]["camera_effects"] = [{**PULSE, "start_s": 6.0, "end_s": 7.0}]
    rng.save(job, [rng._row(rng._SLOT0, 1.0, 3.0), rng._row(rng._SLOT1, 5.0, 5.0)])
    assert _pulses(job, "subtitled") == [("p1", pytest.approx(5.0), pytest.approx(6.0), None)]


@pytest.mark.parametrize(
    ("row", "protocol", "allowed"),
    [
        (PULSE, PHONE_CAMERA_PULSE_PROTOCOL - 1, True),
        (HOLD, PHONE_CAMERA_PULSE_PROTOCOL - 1, False),
        (HOLD, PHONE_CAMERA_PULSE_PROTOCOL, True),
    ],
)
def test_an_old_build_is_told_to_update_only_for_a_hold(monkeypatch, row, protocol, allowed):
    job = phone_job(monkeypatch)
    _open(monkeypatch)
    save(job, camera_effects=[row])
    set_client_protocol(protocol)
    detail = device_render._client_update_detail(job, {}, device_status(job, "subtitled"))
    assert detail is None if allowed else detail["feature"] == "camera_effects"


def test_the_switch_off_refuses_a_new_pulse_and_the_token_guards_the_recipe(monkeypatch):
    job, variant, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch, enabled=False)
    with pytest.raises(HTTPException) as refused:
        gj.prepare_editor_commit(
            job,
            VARIANT,
            gj.EditorCommitRequest(
                base_generation=gj.variant_render_baseline(variant),
                editor_state_version=1,
                guided_revision_number=gj._guided_v2_revision(job, variant)["revision_number"],
                camera_effects=[PULSE],
            ),
        )
    assert refused.value.status_code == 422

    recipe = with_camera_pulses(device_status(job, VARIANT).request.recipe, [PULSE])
    phone_rollout.validate_phone_pilot_recipe(recipe)
    _open(monkeypatch, verified=False)
    with pytest.raises(phone_rollout.PhoneCapabilityUnavailable, match="Camera effects"):
        phone_rollout.validate_phone_pilot_recipe(recipe)


def test_chat_adds_a_zoom_on_a_phone_edit_only_while_it_is_open(monkeypatch):
    variant = {**_three_clips(), "render_destination": "device"}
    op = {"op": "add_camera_effect", "start_s": 1.0, "end_s": 2.0, "intensity": 0.05}
    _caps(monkeypatch, {"text_elements": True, "timeline": True, "camera_effects": True})
    snapshot = build_editor_snapshot(_job(variant), variant)
    assert "effect" in snapshot["allowed_op_families"]
    parsed = _parse(snapshot, op, utterance="add a quick zoom at one second")
    assert [row["op"] for row in parsed.ops] == ["add_camera_effect"]
    draft = compile_editor_ops(_job(variant), variant, parsed.ops)
    assert [row["start_s"] for row in draft.payload.camera_effects] == [1.0]

    _caps(monkeypatch, {"text_elements": True, "timeline": True, "camera_effects": False})
    closed = build_editor_snapshot(_job(variant), variant)
    assert "effect" not in closed["allowed_op_families"]
    assert _parse(closed, op, utterance="add a quick zoom").ops == []
