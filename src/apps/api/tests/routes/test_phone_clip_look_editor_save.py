"""Golden Hour on a phone edit's clips, through the real Save and phone writers (KRI-1996).

Failure modes, one test each:
- the look is offered without the flag, the verified token, a build that draws it or a device
  render, or on a Voiceover cut whose Save refuses it;
- an ordinary camera clip (sideways, not the canvas size) is still refused, loses its look on the
  way to the recipe, or loses its black bars with the look on;
- an old build polls a recipe its engine refuses, or is turned away from an exact-canvas look it
  has always drawn;
- a new look gets in while the gate is closed, or a stored one cannot be kept and removed then;
- a planned look on a NEW video stops following the exact-canvas rule.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

import app.routes.generative_jobs as gj
from app.pipeline.phone_guided_plan import compile_phone_guided_plan
from app.pipeline.phone_recipe_shared import apply_landscape_fit
from app.routes.device_render import _client_update_detail
from app.services.client_protocol import (
    PHONE_CLIP_LOOK_PROTOCOL,
    clear_request_context,
    set_client_protocol,
)
from app.services.device_render import device_status
from app.services.phone_rollout import recipe_looks_need_any_source
from tests.pipeline.test_phone_guided_plan import fixture as guided_fixture
from tests.routes._editor_save_matrix import VARIANT, order_required_job
from tests.routes.test_clip_dim_editor_save import _authored_session, _guided_clip, _guided_save
from tests.routes.test_phone_voiceover_cut_edits import _variant
from tests.routes.test_phone_voiceover_editor_lanes import _enable, voiceover_job


@pytest.fixture(autouse=True)
def _reset_protocol():
    clear_request_context()
    yield
    clear_request_context()


def _open(monkeypatch, *, protocol=PHONE_CLIP_LOOK_PROTOCOL):
    monkeypatch.setattr(gj.settings, "phone_clip_looks_enabled", True)
    monkeypatch.setattr(gj.settings, "edit_wide_looks_enabled", True)
    monkeypatch.setattr(
        gj.settings,
        "phone_render_verified_features",
        sorted({*gj.settings.phone_render_verified_features, "goldenHourLook"}),
    )
    set_client_protocol(protocol)


def _offered(job, variant) -> bool:
    entry = (gj._editor_capabilities(job, variant).get("clips") or {}).get("looks") or {}
    return entry.get("editable") is True


def test_the_look_is_offered_only_where_every_gate_holds(monkeypatch):
    job, variant, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch)
    assert _offered(job, variant)
    for name in ("phone_clip_looks_enabled", "edit_wide_looks_enabled"):
        monkeypatch.setattr(gj.settings, name, False)
        assert not _offered(job, variant)
        monkeypatch.setattr(gj.settings, name, True)
    set_client_protocol(PHONE_CLIP_LOOK_PROTOCOL - 1)
    assert not _offered(job, variant)
    clear_request_context()
    assert not _offered(job, variant), "a worker with no known sender offers nothing"
    set_client_protocol(PHONE_CLIP_LOOK_PROTOCOL)
    verified = gj.settings.phone_render_verified_features
    monkeypatch.setattr(
        gj.settings,
        "phone_render_verified_features",
        [token for token in verified if token != "goldenHourLook"],
    )
    assert not _offered(job, variant)


def test_a_voiceover_cut_is_never_offered_a_look(monkeypatch):
    _enable(monkeypatch)
    _open(monkeypatch)
    job, _ = voiceover_job(archetype="voiceover")
    assert not _offered(job, _variant(job))


def test_a_look_on_ordinary_footage_saves_reaches_the_recipe_and_comes_off(monkeypatch):
    job, variant, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch)
    rows = gj.editor_deletion_timeline(job, variant)
    first = rows[0]["slot_id"]
    before = _guided_clip(job, first)

    _guided_save(job, variant, rows, **{first: {"look_preset": "golden_hour"}})
    saved = gj.editor_deletion_timeline(job, _variant(job))
    assert saved[0]["look_preset"] == "golden_hour"
    graded = _guided_clip(job, first)
    assert graded.look == "golden_hour"
    assert graded.transform == before.transform, "the framing must not move"

    _guided_save(job, _variant(job), saved, **{first: {"look_preset": "none"}})
    assert _guided_clip(job, first).look is None


def test_an_authored_edit_saves_golden_hour_and_no_other_look(monkeypatch):
    save, job = _authored_session(monkeypatch)
    _open(monkeypatch)
    assert _offered(job, job.assembly_plan["variants"][0])
    row, recipe = save(
        gj.TimelineSlotEdit(clip_index=1, in_s=2, duration_s=3, look_preset="golden_hour")
    )
    assert row["look_preset"] == "golden_hour"
    assert recipe.tracks[0].clips[0].look == "golden_hour"
    with pytest.raises(HTTPException) as refused:
        save(
            gj.TimelineSlotEdit(
                slot_id=row["slot_id"], clip_index=1, in_s=2, duration_s=3, look_preset="olive_film"
            )
        )
    assert refused.value.status_code == 422


def test_an_old_build_is_told_to_update_only_for_footage_it_cannot_grade(monkeypatch):
    job, variant, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch)
    rows = gj.editor_deletion_timeline(job, variant)
    first = rows[0]["slot_id"]
    _guided_save(job, variant, rows, **{first: {"look_preset": "golden_hour"}})
    status = device_status(job, VARIANT)
    recipe = status.request.recipe
    clip = _guided_clip(job, first)
    asset = next(a for a in recipe.assets if a.id == clip.source_asset_id)
    exact = (asset.natural_size.width, asset.natural_size.height) == (
        recipe.canvas.width,
        recipe.canvas.height,
    )
    sideways = [
        a.model_copy(
            update={
                "natural_size": a.natural_size.model_copy(update={"width": 1920, "height": 1080})
            }
        )
        if a.id == asset.id
        else a
        for a in recipe.assets
    ]
    ordinary = recipe.model_copy(update={"assets": sideways})
    fitting = recipe.model_copy(
        update={
            "assets": [
                a.model_copy(
                    update={
                        "orientation_degrees": 0,
                        "natural_size": a.natural_size.model_copy(
                            update={"width": recipe.canvas.width, "height": recipe.canvas.height}
                        ),
                    }
                )
                if a.id == asset.id
                else a
                for a in recipe.assets
            ]
        }
    )
    assert recipe_looks_need_any_source(ordinary)
    assert not recipe_looks_need_any_source(fitting)
    assert recipe_looks_need_any_source(recipe) is not exact

    status = status.model_copy(
        update={"request": status.request.model_copy(update={"recipe": ordinary})}
    )
    set_client_protocol(PHONE_CLIP_LOOK_PROTOCOL - 1)
    assert _client_update_detail(job, {}, status) == {
        "code": "client_update_required",
        "feature": "clip_look",
        "minimum_client_protocol": PHONE_CLIP_LOOK_PROTOCOL,
    }
    set_client_protocol(PHONE_CLIP_LOOK_PROTOCOL)
    assert _client_update_detail(job, {}, status) is None


def test_a_closed_gate_refuses_a_new_look_and_keeps_or_removes_a_stored_one(monkeypatch):
    job, variant, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch)
    rows = gj.editor_deletion_timeline(job, variant)
    first, second = rows[0]["slot_id"], rows[1]["slot_id"]
    _guided_save(job, variant, rows, **{first: {"look_preset": "golden_hour"}})
    monkeypatch.setattr(gj.settings, "phone_clip_looks_enabled", False)
    saved = gj.editor_deletion_timeline(job, _variant(job))
    with pytest.raises(HTTPException) as refused:
        _guided_save(job, _variant(job), saved, **{second: {"look_preset": "golden_hour"}})
    assert (refused.value.status_code, refused.value.detail["code"]) == (
        422,
        "clip_look_unavailable",
    )
    _guided_save(job, _variant(job), saved, **{first: {"look_preset": "golden_hour"}})
    assert _guided_clip(job, first).look == "golden_hour"
    saved = gj.editor_deletion_timeline(job, _variant(job))
    _guided_save(job, _variant(job), saved, **{first: {"look_preset": "none"}})
    assert _guided_clip(job, first).look is None


def test_a_letterboxed_clip_keeps_its_bars_and_a_new_video_keeps_the_exact_rule():
    plan, bindings = guided_fixture()
    plain = compile_phone_guided_plan(plan, bindings, landscape_fit="fit")
    plan.story_timeline[0].look_preset = "golden_hour"
    with pytest.raises(ValueError, match="exact-canvas"):
        compile_phone_guided_plan(plan, bindings, landscape_fit="fit")
    graded = compile_phone_guided_plan(
        plan, bindings, landscape_fit="fit", looks_on_any_source=True
    )
    clip = graded.tracks[0].clips[0]
    assert clip.look == "golden_hour"
    assert clip.transform == plain.tracks[0].clips[0].transform
    assert clip.transform.scale < 1
    filled = apply_landscape_fit(graded, bindings, "fill").tracks[0].clips[0]
    assert filled.transform.scale == 1 and filled.look == "golden_hour"
