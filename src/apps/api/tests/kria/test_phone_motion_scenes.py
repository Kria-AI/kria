"""Photo scenes (card stack, film strip) on phone edits (KRI-1997), through the real Save and
the recipe contract.

Failure modes, one test each:
- the switch ships on, or opens without the verified token or the scenes flag;
- a Save on any phone edit shape refuses or drops the scene; a later Save that never mentions it
  drops it; removing it leaves its photos or font in the recipe;
- a storage path reaches the phone, or a photo that was never pinned does;
- a shorter cut leaves a scene past the end, a trim leaves it on other footage, or a cut under it
  splits it in two;
- a preset the phone editor cannot make gets in;
- a Save pins photos while the gate is closed, or for a cloud edit, or without limit;
- with the switch off a scene gets in, or one stored earlier blocks every later Save.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.config import Settings
from app.pipeline.motion_scene import MOTION_RUNTIME_HASH
from app.pipeline.phone_recipe_shared import with_motion_scenes
from app.routes import generative_jobs as gj
from app.services import phone_rollout
from app.services.client_protocol import clear_request_context
from app.services.device_render import device_status
from app.services.phone_sources import PHONE_VISUALS_FIELD, PhoneVisualBinding
from app.services.phone_speaker_background import MAX_MOTION_PHOTOS, motion_pin_requests
from tests.routes._editor_save_matrix import VARIANT, order_required_job
from tests.routes.test_clip_dim_editor_save import _authored_session, _guided_save
from tests.routes.test_phone_subtitled_editor_commit import _sfx_payload, phone_job

PHOTOS = [str(uuid.UUID(int=n)) for n in (1, 2, 3)]


@pytest.fixture(autouse=True)
def _reset_protocol():
    clear_request_context()
    yield
    clear_request_context()


def _path(photo: str) -> str:
    return f"users/owner/plan/item/pool/{photo}.jpg"


def _visual(photo: str) -> PhoneVisualBinding:
    return PhoneVisualBinding(
        media_id=photo, gcs_path=_path(photo), generation="1", sha256="c" * 64, byte_count=9
    )


def _scene(preset="card_stack", start=30, end=75, scene_id="s1"):
    return {
        "id": scene_id,
        "preset_id": preset,
        "preset_version": 2,
        "start_frame": start,
        "end_frame_exclusive": end,
        "palette": {"primary": "#30352C", "accent": "#9BCAFF"},
        "intensity": 0.7,
        "params": {"assets": [{"asset_id": p, "gcs_path": _path(p)} for p in PHOTOS]},
        "motion": {"version": 2, "speed": 1, "easing": "ease-in-out-cubic", "hold_frames": 0},
    }


def _open(monkeypatch, *, enabled=True, verified=True, scenes=True):
    monkeypatch.setattr(gj.settings, "phone_motion_scenes_enabled", enabled)
    monkeypatch.setattr(gj.settings, "motion_scenes_enabled", scenes)
    tokens = set(gj.settings.phone_render_verified_features) - {"motionScenes"} | {"stillImages"}
    monkeypatch.setattr(
        gj.settings,
        "phone_render_verified_features",
        sorted(tokens | ({"motionScenes"} if verified else set())),
    )


def _pin(job):
    job.assembly_plan[PHONE_VISUALS_FIELD] = [
        *(job.assembly_plan.get(PHONE_VISUALS_FIELD) or []),
        *(_visual(p).model_dump(mode="json") for p in PHOTOS),
    ]


def _commit(job, variant_id, *, guided=False, **sections):
    variant = next(v for v in job.assembly_plan["variants"] if v["variant_id"] == variant_id)
    if sections.get("motion_scenes") is not None:
        sections["motion_runtime_hash"] = MOTION_RUNTIME_HASH
    if guided:
        sections["guided_revision_number"] = gj._guided_v2_revision(job, variant)["revision_number"]
    return gj.prepare_editor_commit(
        job,
        variant_id,
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant), editor_state_version=1, **sections
        ),
        user_id="owner",
        plan_item_id="item",
        visual_assets={
            p: {"status": "ready", "kind": "image", "gcs_path": _path(p)} for p in PHOTOS
        },
    )


def _scenes(job, variant_id):
    recipe = device_status(job, variant_id).request.recipe
    if recipe.motion_scenes is None:
        assert not [a.id for a in recipe.asset_manifest.assets if a.id.startswith("motion-")]
        return []
    assert "users/" not in recipe.model_dump_json()
    assert set(recipe.motion_scenes.image_asset_ids) == set(PHOTOS)
    return [
        (s["preset_id"], s["start_frame"], s["end_frame_exclusive"])
        for s in recipe.motion_scenes.instances
    ]


def test_it_ships_off_and_needs_both_switches_and_the_token(monkeypatch):
    assert Settings.model_fields["phone_motion_scenes_enabled"].default is False
    job = phone_job(monkeypatch)
    variant = job.assembly_plan["variants"][0]
    _open(monkeypatch)
    capabilities = gj._editor_capabilities(job, variant)
    assert capabilities["motion_scenes"] is True
    assert capabilities["motion_runtime_hash"] == MOTION_RUNTIME_HASH
    for closed in ({"enabled": False}, {"verified": False}, {"scenes": False}):
        _open(monkeypatch, **closed)
        assert gj._editor_capabilities(job, variant)["motion_scenes"] is False, closed


@pytest.mark.parametrize("preset", ["card_stack", "film_strip"])
def test_a_talking_save_pins_a_scene_keeps_it_and_removes_all_of_it(monkeypatch, preset):
    job = phone_job(monkeypatch)
    _open(monkeypatch)
    _pin(job)
    before = device_status(job, "subtitled").request.recipe
    _commit(job, "subtitled", motion_scenes=[_scene(preset)])
    assert _scenes(job, "subtitled") == [(preset, 30, 75)]
    recipe = device_status(job, "subtitled").request.recipe
    assert "motionScenes" in recipe.required_capabilities

    _commit(job, "subtitled", sound_effects=[_sfx_payload(at_s=4.0)])
    assert _scenes(job, "subtitled") == [(preset, 30, 75)]

    _commit(job, "subtitled", motion_scenes=[], deletions=[{"kind": "motion_scene", "id": "s1"}])
    assert _scenes(job, "subtitled") == []
    after = device_status(job, "subtitled").request.recipe
    assert after.required_capabilities == before.required_capabilities


def test_a_guided_montage_save_pins_a_scene_and_a_clip_save_keeps_it(monkeypatch):
    job, _, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch)
    _pin(job)
    _commit(job, VARIANT, guided=True, motion_scenes=[_scene()])
    assert _scenes(job, VARIANT) == [("card_stack", 30, 75)]
    variant = next(v for v in job.assembly_plan["variants"] if v["variant_id"] == VARIANT)
    _guided_save(job, variant, gj.editor_deletion_timeline(job, variant))
    assert _scenes(job, VARIANT) == [("card_stack", 30, 75)]


def test_an_authored_save_pins_a_scene(monkeypatch):
    from app.services.authored_editor import prepare_authored_editor_commit

    save_slot, job = _authored_session(monkeypatch)
    _open(monkeypatch)
    save_slot(gj.TimelineSlotEdit(clip_index=1, in_s=2, duration_s=3))
    _pin(job)
    prepare_authored_editor_commit(
        job,
        "original_text",
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(job.assembly_plan["variants"][0]),
            editor_state_version=1,
            motion_scenes=[_scene()],
            motion_runtime_hash=MOTION_RUNTIME_HASH,
        ),
        validation_arguments={
            "visual_assets": {
                p: {"status": "ready", "kind": "image", "gcs_path": _path(p)} for p in PHOTOS
            }
        },
    )
    assert _scenes(job, "original_text") == [("card_stack", 30, 75)]


def test_a_shorter_cut_clamps_or_drops_a_scene_and_an_unpinned_photo_is_refused(monkeypatch):
    recipe = device_status(phone_job(monkeypatch), "subtitled").request.recipe
    total = int(recipe.duration * 30)
    visuals = [_visual(p) for p in PHOTOS]
    late = _scene(start=total - 60, end=total + 30, scene_id="late")
    gone = _scene(start=total - 5, end=total + 90, scene_id="gone")
    out = with_motion_scenes(recipe, [late, gone], visuals=visuals)
    assert [(s["id"], s["end_frame_exclusive"]) for s in out.motion_scenes.instances] == [
        ("late", total)
    ]
    assert with_motion_scenes(out, None) == recipe
    assert with_motion_scenes(recipe, None) is recipe
    with pytest.raises(ValueError, match="not pinned"):
        with_motion_scenes(recipe, [_scene()], visuals=visuals[:2])


def test_another_preset_is_refused(monkeypatch):
    job = phone_job(monkeypatch)
    _open(monkeypatch)
    route = {k: v for k, v in _scene("route_trace").items() if k not in {"params", "motion"}}
    with pytest.raises(HTTPException) as refused:
        _commit(job, "subtitled", motion_scenes=[{**route, "preset_version": 1}])
    assert refused.value.detail == {"code": "phone_edit_unsupported"}


def test_only_an_open_phone_edit_pins_photos_and_never_without_limit(monkeypatch):
    job = phone_job(monkeypatch)
    _open(monkeypatch)
    payload = SimpleNamespace(motion_scenes=[_scene(), _scene("film_strip", scene_id="s2")])
    assert motion_pin_requests(job, "subtitled", payload) == PHOTOS
    many = _scene()
    many["params"] = {"assets": [{"asset_id": str(n)} for n in range(100)]}
    crowded = SimpleNamespace(motion_scenes=[many])
    assert len(motion_pin_requests(job, "subtitled", crowded)) == MAX_MOTION_PHOTOS
    assert motion_pin_requests(job, "subtitled", SimpleNamespace(motion_scenes=None)) == []
    _open(monkeypatch, enabled=False)
    assert motion_pin_requests(job, "subtitled", payload) == []
    _open(monkeypatch)
    job.assembly_plan["variants"][0]["render_destination"] = "cloud"
    assert motion_pin_requests(job, "subtitled", payload) == []


def test_the_switch_off_refuses_a_new_scene_and_a_later_save_drops_a_stored_one(monkeypatch):
    job, _, _ = order_required_job(monkeypatch, order_required=False)
    _open(monkeypatch)
    _pin(job)
    _commit(job, VARIANT, guided=True, motion_scenes=[_scene()])
    pinned = device_status(job, VARIANT).request.recipe
    phone_rollout.validate_phone_pilot_recipe(pinned)

    _open(monkeypatch, enabled=False)
    variant = next(v for v in job.assembly_plan["variants"] if v["variant_id"] == VARIANT)
    _guided_save(job, variant, gj.editor_deletion_timeline(job, variant))
    assert _scenes(job, VARIANT) == []
    with pytest.raises(HTTPException) as refused:
        _commit(job, VARIANT, guided=True, motion_scenes=[_scene(scene_id="new")])
    assert refused.value.status_code == 422

    _open(monkeypatch, verified=False)
    with pytest.raises(phone_rollout.PhoneCapabilityUnavailable, match="Motion scenes"):
        phone_rollout.validate_phone_pilot_recipe(pinned)


def test_a_range_trim_moves_the_scene_with_its_footage(monkeypatch):
    from tests.routes import test_phone_talking_range_commit as rng

    job = rng.talking_job(monkeypatch)
    _open(monkeypatch)
    _pin(job)
    job.assembly_plan["variants"][0]["motion_scenes"] = [_scene(start=180, end=210)]
    rng.save(job, [rng._row(rng._SLOT0, 1.0, 3.0), rng._row(rng._SLOT1, 5.0, 5.0)])
    assert _scenes(job, "subtitled") == [("card_stack", 150, 180)]


def test_a_voiceover_save_pins_a_scene_and_a_caption_save_keeps_it(monkeypatch):
    from tests.routes import test_phone_narrated_editor_commit as narrated

    job = narrated.phone_job(monkeypatch)
    _open(monkeypatch)
    _pin(job)
    variant_id = job.assembly_plan["variants"][0]["variant_id"]
    _commit(job, variant_id, motion_scenes=[_scene()])
    assert _scenes(job, variant_id) == [("card_stack", 30, 75)]
    _commit(job, variant_id, caption_meta={"captions_enabled": False})
    assert _scenes(job, variant_id) == [("card_stack", 30, 75)]


async def test_a_save_pins_each_photo_before_it_compiles(monkeypatch):
    from app.services import phone_speaker_background as pins

    asked = []

    async def pin(db, job, *, media_id, kind, **_):
        asked.append((media_id, kind))

    monkeypatch.setattr(pins, "pin_pool_visual_for_background", pin)
    job = phone_job(monkeypatch)
    _open(monkeypatch)
    payload = gj.EditorCommitRequest(
        base_generation="first", motion_scenes=[_scene()], motion_runtime_hash=MOTION_RUNTIME_HASH
    )
    await pins.pin_background_for_commit(None, job, "subtitled", payload, plan_item_id=uuid.uuid4())
    assert asked == [(photo, "image") for photo in PHOTOS]


def test_a_scene_over_a_cut_stays_one_scene(monkeypatch):
    from tests.routes import test_phone_talking_range_commit as rng

    job = rng.talking_job(monkeypatch)
    _open(monkeypatch)
    _pin(job)
    job.assembly_plan["variants"][0]["motion_scenes"] = [_scene(start=60, end=150)]
    rows = [rng._row(rng._SLOT0, 0.0, 3.0), rng._row(rng._SLOT1, 5.0, 5.0)]
    rng.save(job, rows)
    # The take lost the second between 3.0 s and 4.0 s, which the scene was playing over.
    assert _scenes(job, "subtitled") == [("card_stack", 60, 120)]
