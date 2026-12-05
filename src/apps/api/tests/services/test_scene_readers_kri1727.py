"""Every Visuals reader decides about a generated scene on purpose (KRI-1727), on real Postgres.

A scene is a ready ``kind="video"`` Visuals row whose ``analysis.source`` is
``generated_scene``. It shows only where she places it (a scene card, a scene segment, a
Montage's own scene clip). ``tests/test_scene_pool_readers.py`` lists every reader; these
tests run the ones that build a pool on their own, so the listing cannot drift from what they
do.

Failure list (written before the tests):

  R1  the creator manifest, the clip-intent clips, the turn's media snapshot and the
      preparation snapshot list the scene, so the model builds a story or a montage beat on it.
  R2  making a scene changes the manifest hash, so a confirmed direction goes stale for a row
      she never meant as footage.
  R3  the unified montage worker places the scene as a beat; and the dispatch gate (which
      mirrors the worker) refuses a clip-only lane because of a scene the worker would never
      place. Control: an ordinary video still refuses it.
  R4  the guided story pool and the direction it was approved against disagree about the scene,
      so their digests never match and every proposal looks stale.
  R5  the edit-guide summary shows the scene to the conversation agent.
  R6  the speaker-background pool offers the scene as a background.
  R7  Smart Captions place the scene on their own.
  R8  slides made from "all my Visuals" take the scene; and one she picks by id is refused.
  R9  the phone destination counts the scene as a Visual, so a Talking project with only a
      scene is sent down the Visuals-only path.

The accepting side (a scene card still finds its scene, through the generated-overlay pool) is
``tests/e2e_suggestions/test_scene_place_fullscreen.py``, which makes the scene for real.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import select

from app.database import AsyncSessionLocal, sync_session
from app.models import ContentPlan, Job, Persona, PlanItem, PlanItemAsset, User
from app.services.generated_image_grounding import generated_image_analysis
from app.services.generated_scenes import GENERATED_SCENE_SOURCE, scene_video_path
from tests.services.scene_harness import require_test_database

require_test_database()


@dataclass(frozen=True)
class Project:
    user_id: uuid.UUID
    item_id: uuid.UUID
    video: uuid.UUID | None
    image: uuid.UUID | None
    scene: uuid.UUID | None


def _asset(user_id, item_id, kind: str, **fields) -> PlanItemAsset:  # noqa: ANN001, ANN003
    asset_id = fields.pop("id", None) or uuid.uuid4()
    return PlanItemAsset(
        id=asset_id,
        user_id=user_id,
        plan_item_id=item_id,
        kind=kind,
        status="ready",
        media_status="ready",
        gcs_path=fields.pop("gcs_path", f"users/{user_id}/plan/{item_id}/pool/{asset_id}-x.mp4"),
        gcs_generation="7",
        aspect=9 / 16,
        **fields,
    )


def add_scene(user_id, item_id) -> uuid.UUID:  # noqa: ANN001
    scene_id = uuid.uuid4()
    with sync_session() as db:
        db.add(
            _asset(
                user_id,
                item_id,
                "video",
                id=scene_id,
                gcs_path=scene_video_path(user_id, item_id, uuid.uuid4(), "a" * 64),
                duration_s=4.0,
                source_filename="scene.mp4",
                analysis={"source": GENERATED_SCENE_SOURCE, "subject": "Our 4-3-3"},
                user_context="Our 4-3-3",
            )
        )
        db.commit()
    return scene_id


def seed(*, video: bool = True, image: bool = True, scene: bool = True) -> Project:
    user_id, item_id = uuid.uuid4(), uuid.uuid4()
    video_id = image_id = None
    with sync_session() as db:
        db.add(User(id=user_id, email=f"{user_id}@scene-readers.test"))
        db.flush()
        persona = Persona(user_id=user_id, persona_status="ready", persona={"tone": "direct"})
        db.add(persona)
        db.flush()
        plan = ContentPlan(user_id=user_id, persona_id=persona.id)
        db.add(plan)
        db.flush()
        db.add(PlanItem(id=item_id, content_plan_id=plan.id, position=0, idea="match day"))
        db.flush()
        if video:
            video_id = uuid.uuid4()
            db.add(
                _asset(
                    user_id,
                    item_id,
                    "video",
                    id=video_id,
                    duration_s=6.0,
                    source_filename="kickoff.mp4",
                    analysis={"subject": "kickoff"},
                )
            )
        if image:
            image_id = uuid.uuid4()
            db.add(
                _asset(
                    user_id,
                    item_id,
                    "image",
                    id=image_id,
                    gcs_path=f"users/{user_id}/plan/{item_id}/pool/{uuid.uuid4()}/{'b' * 64}.png",
                    source_filename="generated.png",
                    analysis=generated_image_analysis(
                        width=1024, height=1536, model="m", prompt="a crest", title="Crest"
                    ),
                )
            )
        db.commit()
    scene_id = add_scene(user_id, item_id) if scene else None
    return Project(user_id, item_id, video_id, image_id, scene_id)


def ids(*assets: uuid.UUID | None) -> set[str]:
    return {str(asset) for asset in assets if asset}


async def _item_and_persona(db, project: Project):  # noqa: ANN001, ANN202
    item = await db.get(PlanItem, project.item_id)
    persona = (
        await db.execute(select(Persona).where(Persona.user_id == project.user_id))
    ).scalar_one()
    return item, persona


async def _manifest(project: Project):  # noqa: ANN202
    from app.services.creator_sessions import resolve_item_creator_context

    async with AsyncSessionLocal() as db:
        item, persona = await _item_and_persona(db, project)
        manifest, _context = await resolve_item_creator_context(db, item, persona=persona)
    return manifest


# ── R1 + R2: the model's view of the project ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_r1_r2_model_facing_readers_skip_a_scene_and_the_hash_holds():
    from app.kria.planner import _snapshot_visual_rows
    from app.services.creator_preparation import asset_query
    from app.services.creator_sessions import load_intent_clips_for_item

    project = seed(scene=False)
    before = await _manifest(project)
    add_scene(project.user_id, project.item_id)
    after = await _manifest(project)

    listed = {ref.media_id for ref in after.media}
    assert listed == {f"asset-{project.video}", f"asset-{project.image}"}, listed
    assert after.manifest_hash == before.manifest_hash, "R2: a new scene left the hash alone"

    async with AsyncSessionLocal() as db:
        item, persona = await _item_and_persona(db, project)
        clips = await load_intent_clips_for_item(db, item, persona)
        snapshot = await _snapshot_visual_rows(db, item)
        prepared = (await db.execute(asset_query(item, project.user_id))).scalars().all()
    assert {clip.media_id for clip in clips} == {
        f"asset-{project.video}",
        f"asset-{project.image}",
    }
    assert {str(row.id) for row in snapshot} == ids(project.video, project.image)
    assert {str(row.id) for row in prepared} == ids(project.video, project.image)


# ── R3: the unified montage and its dispatch gate ────────────────────────────────────


def test_r3_the_montage_never_places_a_scene_and_its_gate_agrees():
    from app.tasks.content_plan_build import _v2_visuals_refusal
    from app.tasks.generative_build import ready_visual_rows

    project = seed()
    with sync_session() as db:
        rows = ready_visual_rows(
            db, plan_item_id=project.item_id, user_id=project.user_id, selected=None
        )
        assert {str(row.id) for row in rows} == ids(project.video, project.image)

    only_scene = seed(video=False, image=False)
    with_video = seed(image=False, scene=False)
    with sync_session() as db:
        for project_, expected in ((only_scene, None), (with_video, "guided_edit_bypass_unsafe")):
            item = db.get(PlanItem, project_.item_id)
            refusal = _v2_visuals_refusal(db, item, None, unified_phone_montage=False)
            assert refusal == expected, (project_, refusal)


# ── R4 + R5: the guided story pool, its direction digest and the edit guide ──────────


@pytest.mark.asyncio
async def test_r4_r5_the_story_pool_and_its_direction_agree_without_the_scene():
    from app.routes.plan_items import _current_direction_media_refs, _edit_guide_media_summary
    from app.tasks.edit_proposal_build import _pool_refs

    project = seed()
    with sync_session() as db:
        pool = _pool_refs(db, db.get(PlanItem, project.item_id), project.user_id)
    async with AsyncSessionLocal() as db:
        item = await db.get(PlanItem, project.item_id)
        direction = await _current_direction_media_refs(item, db, user_id=project.user_id)
        guide = await _edit_guide_media_summary(item, db, user_id=project.user_id)

    assert {ref.media_id for ref in pool} == ids(project.video, project.image)
    assert {ref.media_id for ref in direction if ref.lane == "asset"} == {
        ref.media_id for ref in pool
    }, "R4: one rule on both sides of the digest"
    assert {entry["source_filename"] for entry in guide} == {"kickoff.mp4", "generated.png"}


# ── R6 + R7: the speaker background and Smart Captions ───────────────────────────────


@pytest.mark.asyncio
async def test_r6_r7_background_and_smart_captions_never_offer_a_scene():
    from app.kria.planner import _background_pool_rows
    from app.tasks.generative_build import _load_smart_caption_assets

    project = seed()
    async with AsyncSessionLocal() as db:
        item = await db.get(PlanItem, project.item_id)
        background = await _background_pool_rows(db, item)
    assert {row["id"] for row in background} == ids(project.video, project.image)

    job_id = uuid.uuid4()
    with sync_session() as db:
        db.add(
            Job(
                id=job_id,
                user_id=project.user_id,
                raw_storage_path="raw/x.mp4",
                content_plan_item_id=project.item_id,
            )
        )
        db.commit()
    captions = _load_smart_caption_assets(str(job_id))
    assert {row["id"] for row in captions} == ids(project.video, project.image)


# ── R8: slides ───────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_r8_slides_from_all_visuals_skip_a_scene_but_a_picked_one_is_hers():
    from app.routes.plan_items import _owned_ready_slide_assets

    project = seed()
    async with AsyncSessionLocal() as db:
        item = await db.get(PlanItem, project.item_id)
        everything = await _owned_ready_slide_assets(item, None, db)
        picked = await _owned_ready_slide_assets(item, [project.scene, project.image], db)
    assert {str(row.id) for row in everything} == ids(project.video, project.image)
    assert [str(row.id) for row in picked] == [str(project.scene), str(project.image)]


# ── R9: phone destination ────────────────────────────────────────────────────────────


def test_r9_a_scene_is_no_visual_for_routing():
    from app.services.phone_destination import _pool_kinds_query

    only_scene = seed(video=False, image=False)
    with_video = seed(image=False, scene=False)
    with sync_session() as db:
        assert db.execute(_pool_kinds_query(only_scene.item_id, only_scene.user_id)).all() == []
        kinds = db.execute(_pool_kinds_query(with_video.item_id, with_video.user_id)).scalars()
        assert list(kinds) == ["video"], "control: an ordinary video is a Visual"
