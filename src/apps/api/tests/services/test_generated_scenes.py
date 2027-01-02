"""A generated scene becomes a ready video in Visuals, once, or fails in words (KRI-1706).

Failure list (written before the code; each row is a test below):

  L1  double submit: the same event and input finds the first operation, a repeat while it
      waits publishes again (a lost publish is recovered), and two deliveries make one video.
  L2  the same event with other input is refused, never answered with the first scene.
  L3  switch off, or an account outside the list: no capability, no scene, and a scene already
      queued fails as `scenes_disabled` instead of rendering.
  L4  a document the checker refuses, or one that draws a picture that is not a ready image of
      this item (KRI-1714), starts nothing: no operation, no publish.
  L5  a render that fails, a file the phone could not compose (the negative control: a
      landscape frame), and a storage failure each fail the operation with their own code and
      leave no Visuals row.
  L6  the worker dies mid-render: a redelivery inside the claim's lease waits, one after it
      renders again, the first worker's late finish is fenced off, and after two attempts the
      scene is lost rather than retried forever.
  L7  reconcile: a scene waiting behind a long render is never marked `unknown` (the image
      rule), and one nothing will finish fails as `scene_render_lost`.
  L8  budget: no paid call is made, so no ledger reservation exists; the per-creator daily
      limit refuses the next new scene, and a repeat of an earlier one is not counted.
  L9  cloud rendering off and native-device-only on: the scene is still made (no Job).
  L10 the ready row is a Visuals video with the facts a pool video records, its Turkish title
      kept, its document and prompt kept for a remake, and the backfill task makes its poster.
  L11 (added after the audit of pool readers, not before the code) the pool's stale-analysis
      sweep never sends a scene to (paid) re-analysis, and the Talking transcript matcher never
      places it on its own.
  L12 (KRI-1727) the cap on Visuals: a scene for a full Visuals is refused before anything is
      made, a repeat of one already started still answers, and the 100th place is taken. Only
      rows the upload routes count fill it (a dedupe receipt or a lapsed reservation does not;
      a live reservation does).
  L13 (KRI-1727) Visuals already full when a queued scene's turn comes, or filled while it is
      drawn: it fails as `visuals_full`, is never the 101st row, and a full one is not drawn.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.database import sync_engine, sync_session
from app.models import (
    AiCostReservation,
    ContentPlan,
    GeneratedMediaOperation,
    Job,
    Persona,
    PlanItem,
    PlanItemAsset,
    User,
)
from app.pipeline.scene_render import SceneRenderError
from app.routes.generated_media import generated_capabilities
from app.services import generated_scenes
from app.services.generated_media import reconcile_generated_media
from app.services.generated_scenes import SceneRefused, SceneRequest, request_scene
from app.services.visual_pool_capacity import MAX_POOL_ASSETS
from app.tasks.scene_render import run_scene_render
from tests.services.scene_harness import (
    FORMATION,
    STORED_GENERATION,
    enable_scenes,
    encoder,
    install_bucket,
    require_test_database,
)

require_test_database()


@pytest.fixture
def owner(monkeypatch):  # noqa: ANN001, ANN201
    with Session(sync_engine, expire_on_commit=False) as db:
        user = User(email=f"scene-{uuid.uuid4()}@example.test")
        db.add(user)
        db.flush()
        persona = Persona(user_id=user.id)
        db.add(persona)
        db.flush()
        plan = ContentPlan(user_id=user.id, persona_id=persona.id)
        db.add(plan)
        db.flush()
        item = PlanItem(content_plan_id=plan.id, position=0, idea="scenes")
        db.add(item)
        db.commit()
        user_id, item_id = user.id, item.id
    enable_scenes(monkeypatch, user_id)
    published: list[str] = []
    monkeypatch.setattr(
        generated_scenes, "_enqueue", lambda operation_id: published.append(str(operation_id))
    )
    monkeypatch.setattr(generated_scenes, "enqueue_poster", lambda asset_id: None)
    bucket = install_bucket(monkeypatch)
    return type(
        "Owner",
        (),
        {"user_id": user_id, "item_id": item_id, "published": published, "bucket": bucket},
    )


def body(event=None, **changes):  # noqa: ANN001, ANN003, ANN201
    return SceneRequest(
        client_event_id=event or uuid.uuid4(),
        prompt=changes.pop("prompt", "Our 4-3-3 with the winger's run"),
        title=changes.pop("title", "Our 4-3-3"),
        scene=changes.pop("scene", FORMATION),
    )


def start(owner, request):  # noqa: ANN001, ANN201
    with sync_session() as db:
        operation = request_scene(db, owner_id=owner.user_id, item_id=owner.item_id, body=request)
        return operation.id


def row(operation_id) -> GeneratedMediaOperation:  # noqa: ANN001
    with sync_session() as db:
        operation = db.get(GeneratedMediaOperation, operation_id)
        db.expunge(operation)
        return operation


def scene_assets(owner) -> list[PlanItemAsset]:  # noqa: ANN001
    with sync_session() as db:
        rows = db.scalars(
            select(PlanItemAsset).where(PlanItemAsset.plan_item_id == owner.item_id)
        ).all()
        for asset in rows:
            db.expunge(asset)
        return list(rows)


def age(operation_id, minutes: float) -> None:  # noqa: ANN001
    with sync_session() as db:
        db.execute(
            update(GeneratedMediaOperation)
            .where(GeneratedMediaOperation.id == operation_id)
            .values(updated_at=func.now() - timedelta(minutes=minutes))
        )
        db.commit()


# ── L1 / L2: one event, one scene ────────────────────────────────────────────────────


def test_l1_double_submit_and_double_delivery_make_one_scene(owner):  # noqa: ANN001
    request = body()
    first = start(owner, request)
    assert start(owner, request) == first, "the same event finds the first operation"
    assert owner.published == [str(first), str(first)], "a repeat while waiting publishes again"

    assert run_scene_render(first, render=encoder()) == "ready"
    assert run_scene_render(first, render=encoder()) == "skipped", "a second delivery does nothing"
    assert start(owner, request) == first
    assert len(owner.published) == 2, "a ready scene is never published again"
    assert len(scene_assets(owner)) == 1
    assert len(owner.bucket.objects) == 1


def test_l2_the_same_event_with_other_input_is_refused(owner):  # noqa: ANN001
    event = uuid.uuid4()
    start(owner, body(event))
    with pytest.raises(SceneRefused) as refused:
        start(owner, body(event, prompt="a different scene"))
    assert refused.value.code == "idempotency_conflict"


# ── L3: the switch and the account list ──────────────────────────────────────────────


def test_l3_switch_off_or_account_outside_the_list_makes_nothing(owner, monkeypatch):  # noqa: ANN001
    protocol = settings.kria_minimum_client_protocol
    monkeypatch.setattr(settings, "phone_rendering_enabled", True)
    assert generated_capabilities(owner.user_id, True, protocol)["generated_scenes"]
    assert not generated_capabilities(owner.user_id, False, protocol)["generated_scenes"]
    queued = start(owner, body())

    monkeypatch.setattr(settings, "generated_scenes_user_ids", [str(uuid.uuid4())])
    assert not generated_capabilities(owner.user_id, True, protocol)["generated_scenes"]
    with pytest.raises(SceneRefused) as refused:
        start(owner, body())
    assert refused.value.code == "scenes_unavailable"

    monkeypatch.setattr(settings, "generated_scenes_user_ids", ["*"])
    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    with pytest.raises(SceneRefused):
        start(owner, body())
    assert run_scene_render(queued, render=encoder()) == "skipped"
    assert (row(queued).state, row(queued).failure_code) == ("failed", "scenes_disabled")
    assert scene_assets(owner) == []


# ── L4: refused documents start nothing ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("scene", "code"),
    [
        ({**FORMATION, "nodes": []}, "scene_check_failed"),
        ({**FORMATION, "duration_frames": 0}, "scene_check_failed"),
        (
            {
                **FORMATION,
                "background": {"type": "picture", "asset_id": "photo-1"},
            },
            "scene_picture_missing",
        ),
    ],
)
def test_l4_a_refused_document_starts_nothing(owner, scene, code):  # noqa: ANN001
    with pytest.raises(SceneRefused) as refused:
        start(owner, body(scene=scene))
    assert refused.value.code == code
    with sync_session() as db:
        assert not db.scalar(
            select(func.count())
            .select_from(GeneratedMediaOperation)
            .where(GeneratedMediaOperation.user_id == owner.user_id)
        )
    assert owner.published == []


# ── L5: render, compose and storage failures ─────────────────────────────────────────


def _broken(doc, out_path, **_):  # noqa: ANN001, ANN003, ANN202
    raise SceneRenderError("renderer crashed mid-stream")


def test_l5_render_compose_and_storage_failures_leave_no_visual(owner, monkeypatch):  # noqa: ANN001
    crashed = start(owner, body())
    assert run_scene_render(crashed, render=_broken) == "failed"
    assert row(crashed).failure_code == "scene_render_failed"

    landscape = start(owner, body())
    assert run_scene_render(landscape, render=encoder("1920x1080")) == "failed"
    assert row(landscape).failure_code == "scene_render_failed"

    def refuse_upload(local, path, mime):  # noqa: ANN001, ANN202
        raise OSError("bucket unavailable")

    monkeypatch.setattr(generated_scenes.storage, "upload_local_file_immutable", refuse_upload)
    unstored = start(owner, body())
    assert run_scene_render(unstored, render=encoder()) == "failed"
    assert row(unstored).failure_code == "storage_failed"

    assert {row(i).state for i in (crashed, landscape, unstored)} == {"failed"}
    assert scene_assets(owner) == []


# ── L6: a worker dies mid-render ─────────────────────────────────────────────────────


def test_l6_a_dead_worker_is_recovered_once_and_fenced(owner):  # noqa: ANN001
    operation_id = start(owner, body())
    with sync_session() as db:
        dead = generated_scenes.claim_scene(db, operation_id)
    assert isinstance(dead, generated_scenes.Claim) and dead.attempt == 1

    assert run_scene_render(operation_id, render=encoder()) == "busy", "inside the lease: wait"
    age(operation_id, 9)
    assert run_scene_render(operation_id, render=encoder()) == "ready"
    assert row(operation_id).request_metadata["render_attempts"] == 2

    with sync_session() as db:
        assert generated_scenes.admit_scene(db, dead, None, None) is None, "the late finish"
    assert len(scene_assets(owner)) == 1


def test_l6_after_two_attempts_a_scene_is_lost_not_retried(owner):  # noqa: ANN001
    operation_id = start(owner, body())
    for _ in range(2):
        with sync_session() as db:
            assert isinstance(
                generated_scenes.claim_scene(db, operation_id), generated_scenes.Claim
            )
        age(operation_id, 9)
    assert run_scene_render(operation_id, render=encoder()) == "skipped"
    assert (row(operation_id).state, row(operation_id).failure_code) == (
        "failed",
        "scene_render_lost",
    )


# ── L7: reconcile ────────────────────────────────────────────────────────────────────


def test_l7_reconcile_waits_for_a_queued_scene_and_fails_a_lost_one(owner):  # noqa: ANN001
    waiting, lost = start(owner, body()), start(owner, body())
    age(waiting, 20)
    age(lost, 50)
    with sync_session() as db:
        reconcile_generated_media(db)
    assert row(waiting).state == "pending", "never `unknown`: a scene has no provider outcome"
    assert (row(lost).state, row(lost).failure_code) == ("failed", "scene_render_lost")
    assert run_scene_render(lost, render=encoder()) == "skipped", "a late message changes nothing"


# ── L8: budget ───────────────────────────────────────────────────────────────────────


def test_l8_daily_limit_refuses_new_scenes_and_books_no_credit(owner, monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(settings, "generated_scenes_daily_limit", 2)
    first = body()
    start(owner, first)
    start(owner, body())
    with pytest.raises(SceneRefused) as refused:
        start(owner, body())
    assert refused.value.code == "scene_limit_reached"
    assert start(owner, first), "a repeat of an earlier scene is not a new one"

    with sync_session() as db:
        assert not db.scalar(
            select(func.count())
            .select_from(AiCostReservation)
            .where(AiCostReservation.creator_id == owner.user_id)
        ), "rendering on our worker books no provider credit"


# ── L9: cloud rendering off ──────────────────────────────────────────────────────────


def test_l9_a_scene_is_made_with_cloud_rendering_off(owner, monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(settings, "cloud_render_execution_enabled", False)
    monkeypatch.setattr(settings, "ios_native_device_only_enabled", True)
    monkeypatch.setattr(settings, "ios_device_only_mode", True)
    operation_id = start(owner, body())
    assert run_scene_render(operation_id, render=encoder()) == "ready"
    with sync_session() as db:
        assert not db.scalar(
            select(func.count()).select_from(Job).where(Job.user_id == owner.user_id)
        ), "a scene is asset generation: no Job"


# ── L10: what the ready row is ───────────────────────────────────────────────────────


def test_l10_the_ready_scene_is_a_visuals_video_and_keeps_its_source(owner):  # noqa: ANN001
    title = "İstanbul'da 4-3-3, ışık"
    operation_id = start(owner, body(title=title))
    assert run_scene_render(operation_id, render=encoder()) == "ready"
    operation = row(operation_id)
    (asset,) = scene_assets(owner)
    assert operation.asset_id == asset.id
    assert (asset.kind, asset.status, asset.media_status) == ("video", "ready", "ready")
    assert asset.gcs_path.startswith(f"users/{owner.user_id}/plan/{owner.item_id}/pool/")
    assert asset.gcs_generation == STORED_GENERATION
    assert asset.duration_s == pytest.approx(FORMATION["duration_frames"] / 30, abs=0.05)
    assert asset.analysis["source"] == generated_scenes.GENERATED_SCENE_SOURCE
    assert (asset.analysis["video_codec"], asset.analysis["pix_fmt"]) == ("h264", "yuv420p")
    assert asset.analysis["subject"] == title and asset.user_context == title

    with sync_session() as db:
        source = generated_scenes.scene_source(
            db, owner_id=owner.user_id, item_id=owner.item_id, asset_id=asset.id
        )
    assert source.prompt == "Our 4-3-3 with the winger's run"
    assert source.doc["nodes"][0]["text"] == "Our 4-3-3"

    from app.tasks.autoplace import generate_pool_asset_preview

    generate_pool_asset_preview(str(asset.id))
    (asset,) = scene_assets(owner)
    assert asset.preview_gcs_path in owner.bucket.objects, "the Visuals grid gets a poster"
    assert asset.media_status == "ready"


# ── L11: placed only where picked ────────────────────────────────────────────────────


def test_l11_a_scene_is_never_reanalysed_or_auto_matched(owner, monkeypatch):  # noqa: ANN001
    from contextlib import nullcontext

    import app.services.phone_overlay_grounding as grounding
    from app.tasks.autoplace import analysis_is_stale

    operation_id = start(owner, body())
    assert run_scene_render(operation_id, render=encoder()) == "ready"
    (asset,) = scene_assets(owner)
    assert not analysis_is_stale(asset.analysis, kind="video")
    assert analysis_is_stale({}, kind="video"), "an unanalysed upload still is"

    row_ = {
        "id": str(asset.id),
        "gcs_path": asset.gcs_path,
        "gcs_generation": asset.gcs_generation,
        "kind": "video",
        "duration_s": asset.duration_s,
        "aspect": asset.aspect,
        "user_context": asset.user_context,
        "analysis": asset.analysis,
    }
    monkeypatch.setattr(grounding, "_load_ready_pool_assets", lambda *a, **k: [row_])
    words = [
        {"text": w, "start_s": i * 0.5, "end_s": i * 0.5 + 0.4, "confidence": 1.0}
        for i, w in enumerate("our four three three today".split())
    ]
    for layout in ("pip", "fullscreen"):
        result = grounding.ground_phone_subtitled_overlays(
            nullcontext,
            job_id=str(uuid.uuid4()),
            words=words,
            duration_s=10.0,
            clip_path=None,
            video_supported=True,
            layout=layout,
        )
        assert result.cards == [], layout
        assert str(asset.id) not in json.dumps(result.receipt), layout


# ── L12 + L13: the cap on Visuals (KRI-1727) ─────────────────────────────────────────


def fill(owner, count: int, status: str = "ready", expires_in: timedelta | None = None) -> None:  # noqa: ANN001
    from datetime import UTC, datetime

    with sync_session() as db:
        for _ in range(count):
            asset_id = uuid.uuid4()
            db.add(
                PlanItemAsset(
                    id=asset_id,
                    user_id=owner.user_id,
                    plan_item_id=owner.item_id,
                    kind="image",
                    status=status,
                    gcs_path=f"users/{owner.user_id}/plan/{owner.item_id}/pool/{asset_id}-p.jpg",
                    upload_expires_at=datetime.now(UTC) + expires_in if expires_in else None,
                )
            )
        db.commit()


def operations(owner) -> int:  # noqa: ANN001
    with sync_session() as db:
        return db.scalar(
            select(func.count())
            .select_from(GeneratedMediaOperation)
            .where(GeneratedMediaOperation.plan_item_id == owner.item_id)
        )


def made_scenes(owner) -> list[PlanItemAsset]:  # noqa: ANN001
    return [
        asset
        for asset in scene_assets(owner)
        if generated_scenes.is_generated_scene(asset.analysis)
    ]


def test_l12_a_full_visuals_refuses_a_new_scene_and_the_last_place_is_taken(owner):  # noqa: ANN001
    earlier = body()
    waiting = start(owner, earlier)
    fill(owner, MAX_POOL_ASSETS - 3)
    fill(owner, 3, status="deduped")  # a dedupe receipt takes no place
    fill(owner, 2, status="preparing", expires_in=-timedelta(hours=1))  # a lapsed reservation
    one_more = start(owner, body())
    assert run_scene_render(one_more, render=encoder()) == "ready"
    fill(owner, 1, status="preparing", expires_in=timedelta(minutes=5))  # live: takes a place
    assert run_scene_render(waiting, render=encoder()) == "ready", "the last place is hers"
    assert len(made_scenes(owner)) == 2

    started = operations(owner)
    with pytest.raises(SceneRefused) as refused:
        start(owner, body())
    assert refused.value.code == "visuals_full"
    assert operations(owner) == started, "refused before an operation exists"
    assert start(owner, earlier) == waiting, "a repeat of one already started still answers"


def test_l13_visuals_that_fill_before_or_during_the_render_fail_the_scene(owner):  # noqa: ANN001
    before = start(owner, body())
    during = start(owner, body())
    fill(owner, MAX_POOL_ASSETS - 1)
    stored = set(owner.bucket.objects)

    def fill_then_render(doc, out_path, **options):  # noqa: ANN001, ANN003, ANN202
        fill(owner, 1)  # an upload takes the last place while the scene is drawn
        return encoder()(doc, out_path, **options)

    assert run_scene_render(during, render=fill_then_render) == "failed"
    assert run_scene_render(before, render=_broken) == "failed", "full already: never drawn"
    for operation_id in (before, during):
        assert (row(operation_id).state, row(operation_id).failure_code) == (
            "failed",
            "visuals_full",
        )
    assert made_scenes(owner) == [], "never a row past the cap"
    assert not any(str(before) in path for path in set(owner.bucket.objects) - stored), (
        "full already: nothing stored"
    )
