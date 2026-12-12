"""A made scene is placed full screen over a phone Talking edit, and the voice runs on (KRI-1706).

Failure list (written before the code; each row is a test below):

  S1  the scene is offered by id only, as a `scene` with its length, behind its own switch (the
      generated-image switch stays off here), and chat can name it in `add_overlay`.
  S2  `add_overlay` makes a full-screen video card on the server's path; a real Save pins the
      scene's exact bytes as a video and the device recipe plays it on the full-screen track
      for exactly the passage, muted, while the speaker's own track keeps running unbroken.
  S3  a scene longer than the passage is cut at the passage's end; a passage longer than the
      scene gets the speaker back when the scene ends (the card says what the render shows).
  S4  a scene never sits on top of the video: `display_mode: pip` is refused in words.
  S5  switch off or account outside the list: nothing is offered, the parser refuses the id,
      and a Save of the card is refused as any unpinned visual is.
  S6  a deleted scene is no longer offered and its card cannot be placed.
  S7  with scenes off the snapshot is byte-identical to the image-only pool (guard).
  S8  (KRI-1727) after a Save, chat moves a placed scene card on top: by index through
      `set_overlay_display` or `patch_overlay`, or in bulk ("put my pictures on top"). The
      runtime passes no pool here, so the card must be known by its own path.
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import settings
from app.database import sync_session
from app.models import Job, PlanItemAsset
from app.services import generated_overlay_pool, generated_scenes
from app.services.device_render import device_status
from app.services.generated_scenes import SceneRequest, request_scene
from app.services.kria_editor_ops import KriaEditorOpError, compile_editor_ops
from app.services.phone_sources import PHONE_VISUALS_FIELD
from app.tasks.scene_render import run_scene_render
from tests.e2e_suggestions.test_r9_place_generated_image import (
    commit,
    load_job,
    parse,
    pinned_ids,
    pool_rows,
    projected_variant,
    snapshot_with,
)
from tests.routes.test_phone_subtitled_editor_commit import phone_job
from tests.services.scene_harness import (
    FORMATION,
    STORED_GENERATION,
    enable_scenes,
    encoder,
    install_bucket,
    require_test_database,
)
from tests.tasks import kria_pinned_suggestion_harness as h

require_test_database()

FULLSCREEN_TRACK = "subtitled-fullscreen"


@pytest.fixture
def talking(monkeypatch):  # noqa: ANN001, ANN201
    """A rendered phone Talking edit on a real thread, scenes on for its creator only."""
    install_bucket(monkeypatch)
    phone = phone_job(monkeypatch)
    plan = json.loads(json.dumps(phone.assembly_plan))
    plan["variants"][0]["video_path"] = "generative-jobs/talking/output.mp4"
    seeded = h.seed_ready_thread(plan["variants"][0])
    plan = json.loads(
        json.dumps(plan)
        .replace("users/owner/plan/item/", f"users/{seeded.user_id}/plan/{seeded.item_id}/")
        .replace(str(phone.id), str(seeded.job_id))
    )
    with sync_session() as db:
        job = db.get(Job, seeded.job_id)
        job.assembly_plan = plan
        job.status = "awaiting_device"
        db.commit()
    monkeypatch.setattr(settings, "kria_suggestion_generated_overlay_enabled", False)
    enable_scenes(monkeypatch, seeded.user_id)
    monkeypatch.setattr(generated_scenes, "_enqueue", lambda operation_id: None)
    monkeypatch.setattr(generated_scenes, "enqueue_poster", lambda asset_id: None)
    return seeded


def make_scene(seeded, *, frames: int = 120) -> uuid.UUID:  # noqa: ANN001
    """One scene through the real request, task and admission (only the encoder stands in)."""
    request = SceneRequest(
        client_event_id=uuid.uuid4(),
        prompt="our 4-3-3",
        title="Our 4-3-3",
        scene={**FORMATION, "duration_frames": frames},
    )
    with sync_session() as db:
        operation = request_scene(db, owner_id=seeded.user_id, item_id=seeded.item_id, body=request)
        operation_id = operation.id
    assert run_scene_render(operation_id, render=encoder()) == "ready"
    with sync_session() as db:
        return db.scalar(
            select(PlanItemAsset.id).where(PlanItemAsset.gcs_path.like(f"%/pool/{operation_id}/%"))
        )


def add_scene(asset_id, start=4.0, end=8.0, **extra):  # noqa: ANN001, ANN003, ANN201
    return {"op": "add_overlay", "asset_id": str(asset_id), "start_s": start, "end_s": end, **extra}


def place(seeded, op):  # noqa: ANN001, ANN201
    job = load_job(seeded)
    rows = pool_rows(seeded)
    parsed = parse(op, snapshot_with(job, rows))
    assert parsed is not None
    compiled = compile_editor_ops(
        job,
        projected_variant(job),
        [parsed],
        pool_assets=generated_overlay_pool.pool_by_asset_id(rows),
    )
    return job, compiled.payload.media_overlays


def scene_card(cards, asset_id):  # noqa: ANN001, ANN201
    with sync_session() as db:
        path = db.get(PlanItemAsset, asset_id).gcs_path
    (card,) = [c for c in cards if c["src_gcs_path"] == path]
    return card


def recipe(job):  # noqa: ANN001, ANN201
    return device_status(job, "subtitled").request.recipe


# ── S1 ─────────────────────────────────────────────────────────────────────────────


def test_s1_the_scene_is_offered_by_id_behind_its_own_switch(talking):  # noqa: ANN001
    scene = make_scene(talking)
    snapshot = snapshot_with(load_job(talking), pool_rows(talking))
    assert snapshot["overlays"]["asset_pool"] == [
        {"id": str(scene), "kind": "scene", "subject": "Our 4-3-3", "duration_s": 4.0}
    ]
    assert "gcs_path" not in json.dumps(snapshot)
    assert parse(add_scene(scene), snapshot) is not None


# ── S2 ─────────────────────────────────────────────────────────────────────────────


def test_s2_placed_full_screen_pinned_by_a_save_and_the_voice_runs_on(talking):  # noqa: ANN001
    scene = make_scene(talking)
    job, cards = place(talking, add_scene(scene, src_gcs_path="users/evil/pool/x.mp4"))
    card = scene_card(cards, scene)
    assert (card["kind"], card["display_mode"], card["clip_trim_start_s"]) == (
        "video",
        "fullscreen",
        0.0,
    )
    assert (card["start_s"], card["end_s"]) == (4.0, 8.0)
    speaker_before = recipe(job).tracks[0].model_dump(mode="json")

    prep = commit(job, talking, media_overlays=list(cards))
    assert prep["render_destination"] == "device"
    assert str(scene) in pinned_ids(job), "the Save pinned the scene first"
    receipt = next(r for r in job.assembly_plan[PHONE_VISUALS_FIELD] if r["media_id"] == str(scene))
    assert (receipt["kind"], receipt["generation"]) == ("video", STORED_GENERATION)
    assert (receipt["width"], receipt["height"]) == (1080, 1920)

    compiled = recipe(job)
    assert "visualVideos" in compiled.required_capabilities
    (clip,) = next(t for t in compiled.tracks if t.id == FULLSCREEN_TRACK).clips
    assert (clip.timeline_start, clip.source_start, clip.source_duration) == (4.0, 0.0, 4.0)
    assert clip.volume == 0, "the scene is silent over her voice"
    assert compiled.tracks[0].model_dump(mode="json") == speaker_before, (
        "the speaker's own track, and so her audio, is unchanged under the scene"
    )


# ── S3 ─────────────────────────────────────────────────────────────────────────────


def test_s3_the_card_window_is_what_the_render_shows(talking):  # noqa: ANN001
    long_scene = make_scene(talking, frames=180)
    _, cards = place(talking, add_scene(long_scene, 4.0, 6.0))
    assert (scene_card(cards, long_scene)["start_s"], scene_card(cards, long_scene)["end_s"]) == (
        4.0,
        6.0,
    ), "a passage shorter than the scene cuts it there"

    short_scene = make_scene(talking, frames=120)
    job, cards = place(talking, add_scene(short_scene, 4.0, 9.0))
    assert scene_card(cards, short_scene)["end_s"] == 8.0, "the speaker is back when it ends"
    commit(job, talking, media_overlays=list(cards))
    (clip,) = next(t for t in recipe(job).tracks if t.id == FULLSCREEN_TRACK).clips
    assert (clip.timeline_start, clip.source_duration) == (4.0, 4.0)


# ── S4 ─────────────────────────────────────────────────────────────────────────────


def test_s4_a_scene_never_sits_on_top(talking):  # noqa: ANN001
    scene = make_scene(talking)
    with pytest.raises(KriaEditorOpError, match="always plays full screen"):
        place(talking, add_scene(scene, display_mode="pip"))


# ── S5 / S6 ────────────────────────────────────────────────────────────────────────


def test_s5_switch_off_offers_nothing_and_the_save_refuses_it(talking, monkeypatch):  # noqa: ANN001
    scene = make_scene(talking)
    job, cards = place(talking, add_scene(scene))
    monkeypatch.setattr(settings, "generated_scenes_user_ids", [str(uuid.uuid4())])
    assert not generated_overlay_pool.enabled_for(job.assembly_plan["variants"][0], job.user_id)
    assert pool_rows(talking) == []
    assert parse(add_scene(scene), snapshot_with(job, [])) is None
    with pytest.raises(HTTPException) as error:
        commit(job, talking, media_overlays=list(cards))
    assert "isn't a photo Kria pinned" in error.value.detail["reason"]
    assert str(scene) not in pinned_ids(job)


def test_s6_a_deleted_scene_is_no_longer_placeable(talking):  # noqa: ANN001
    scene = make_scene(talking)
    with sync_session() as db:
        db.delete(db.get(PlanItemAsset, scene))
        db.commit()
    assert pool_rows(talking) == []
    assert parse(add_scene(scene), snapshot_with(load_job(talking), [])) is None


# ── S7 ─────────────────────────────────────────────────────────────────────────────


def test_s7_with_scenes_off_the_pool_snapshot_is_the_image_pool(talking, monkeypatch):  # noqa: ANN001
    from tests.e2e_suggestions.test_r9_place_generated_image import make_image

    make_scene(talking)
    monkeypatch.setattr(settings, "kria_suggestion_generated_overlay_enabled", True)
    image = make_image(talking, "red", accepted=True)
    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    snapshot = snapshot_with(load_job(talking), pool_rows(talking))
    assert snapshot["overlays"]["asset_pool"] == [
        {"id": str(image), "kind": "image", "subject": "red card"}
    ]


# ── S8 ─────────────────────────────────────────────────────────────────────────────


def saved_change(job, seeded, op):  # noqa: ANN001, ANN201
    """One chat op on the saved edit, compiled as the runtime does: no pool assets passed."""
    parsed = parse(op, snapshot_with(job, pool_rows(seeded)))
    assert parsed is not None, op
    return compile_editor_ops(job, projected_variant(job), [parsed]).payload.media_overlays


def test_s8_a_saved_scene_card_stays_full_screen_whatever_chat_asks(talking, monkeypatch):  # noqa: ANN001
    from tests.e2e_suggestions.test_r9_place_generated_image import make_image

    scene = make_scene(talking)
    monkeypatch.setattr(settings, "kria_suggestion_generated_overlay_enabled", True)
    picture = make_image(talking, "red", accepted=True)
    job, rows = load_job(talking), pool_rows(talking)
    snapshot = snapshot_with(job, rows)
    placed = compile_editor_ops(
        job,
        projected_variant(job),
        [
            parse(add_scene(scene, 4.0, 8.0), snapshot),
            parse(add_scene(picture, 9.0, 11.0, display_mode="fullscreen"), snapshot),
        ],
        pool_assets=generated_overlay_pool.pool_by_asset_id(rows),
    ).payload.media_overlays
    commit(job, talking, media_overlays=list(placed))

    saved = projected_variant(job)["media_overlays"]
    on_scene = saved.index(scene_card(saved, scene))
    assert scene_card(saved, picture)["display_mode"] == "fullscreen"

    for op in (
        {"op": "set_overlay_display", "overlay_index": on_scene, "display_mode": "pip"},
        {"op": "patch_overlay", "overlay_index": on_scene, "patch": {"display_mode": "pip"}},
    ):
        with pytest.raises(KriaEditorOpError, match="always plays full screen"):
            saved_change(job, talking, op)
    with pytest.raises(KriaEditorOpError, match="no pictures to change"):
        saved_change(
            job, talking, {"op": "set_overlay_display", "kind": "video", "display_mode": "pip"}
        )

    moved = saved_change(job, talking, {"op": "set_overlay_display", "display_mode": "pip"})
    assert scene_card(moved, picture)["display_mode"] == "pip", "control: her picture moves"
    assert scene_card(moved, scene)["display_mode"] == "fullscreen", "the scene stays"

    retimed = saved_change(
        job, talking, {"op": "patch_overlay", "overlay_index": on_scene, "patch": {"end_s": 7.0}}
    )
    assert (scene_card(retimed, scene)["end_s"], scene_card(retimed, scene)["display_mode"]) == (
        7.0,
        "fullscreen",
    ), "a timing change still works"
