"""A photo timing edit keeps the confirmed order through the real guided phone Save."""

from __future__ import annotations

import copy
import hashlib
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.config import settings
from app.kria.device_render import make_device_request
from app.kria.media_sources import OriginalMediaDescriptor
from app.pipeline.guided_story import GuidedStoryExecutionPlan, compile_execution_plan
from app.pipeline.phone_guided_plan import compile_phone_guided_plan
from app.routes import generative_jobs as gj
from app.schemas.edit_proposal import (
    EditProposalSnapshot,
    FastMontageCut,
    MediaRef,
    StoryBeat,
    canonical_media_digest,
)
from app.services.authored_editor import prepare_authored_editor_commit
from app.services.creator_render_contract import (
    CONTRACT_FIELD,
    CreatorRenderContractError,
    build_render_contract,
    read_render_contract,
    verify_phone_recipe,
)
from app.services.device_render import CONTRACT_REVISIONS_FIELD, device_status, pin_device_request
from app.services.editor_empty_drafts import editor_sections, stage_saved_draft_baseline
from app.services.kria_editor_ops import build_editor_snapshot, compile_editor_ops
from app.services.phone_editor_sources import EDITOR_SOURCES_FIELD
from app.services.phone_sources import (
    PHONE_SOURCES_FIELD,
    PHONE_VISUALS_FIELD,
    PhoneSourceBinding,
    PhoneVisualBinding,
)
from tests.services.test_photo_timeline_duration import _photo_chat_turn


def mixed_montage(
    monkeypatch,
    *,
    with_overlay=False,
    overlay_end=4.0,
    transition=False,
    contract=False,
    labels=False,
    song=False,
    prod=False,
    order_required=True,
):
    if prod:
        from tests._prod_profile import apply_prod_profile

        apply_prod_profile(monkeypatch)
    for name in (
        "phone_rendering_enabled",
        "guided_story_editor_v2_enabled",
        "kria_guided_timeline_ops",
        "edit_transitions_enabled",
        "phone_editor_media_enabled",
        "visual_blocks_enabled",
    ):
        monkeypatch.setattr(settings, name, True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [
            "basicComposition",
            "local1080Export",
            "positionedText",
            "animatedText",
            "audioMix",
            "stillImages",
            "visualVideos",
            "authoredText",
            "crossfade",
            "visualBlocks",
            "alphaOverlay",
            "musicBed",
        ],
    )
    job_id, user_id, item_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    video_refs = [
        MediaRef(
            lane="clip",
            media_id=f"v{i}",
            gcs_path=f"generative-jobs/{job_id}/sources/analysis-proxy-v{i}.mp4",
            generation="123",
            kind="video",
            duration_s=10,
        )
        for i in range(12)
    ]
    image_refs = [
        MediaRef(
            lane="asset",
            media_id=f"p{i}",
            gcs_path=f"users/{user_id}/plan/{item_id}/pool/p{i}.jpg",
            generation="77",
            kind="image",
        )
        for i in range(13)
    ]
    refs = [*video_refs, *image_refs]
    ordered = [ref for i in range(12) for ref in (video_refs[i], image_refs[i])] + [image_refs[-1]]
    cuts = []
    for i, ref in enumerate(ordered):
        duration = (4.46 if ref.media_id != "v11" else 4.5) if ref.kind == "video" else 1.0
        source_start = 1.0 if ref.kind == "video" else 0.0
        cuts.append(
            FastMontageCut(
                cut_id=f"cut-{i}",
                media_id=ref.media_id,
                source_start_s=source_start,
                source_end_s=source_start + duration,
                output_duration_s=duration,
                role="hook" if i == 0 else "build",
            )
        )
    duration = sum(c.output_duration_s for c in cuts)
    extra = {}
    if labels:
        from app.schemas.edit_proposal import ClipLabel

        extra["clip_labels"] = [
            ClipLabel(
                media_id=m.media_id, text=f"Photo {i}", provenance="creator", min_display_s=1.0
            )
            for i, m in enumerate(image_refs)
        ]
    bed = None
    if song:
        from app.schemas.user_song import UserSongPlan
        from tests.pipeline.user_song_helpers import song_bed

        extra["user_song"] = UserSongPlan(
            mode="background",
            plan_item_id=str(item_id),
            generation=77,
            duration_s=100,
            window_start_s=5,
            window_end_s=5 + duration,
        )
        bed = song_bed(plan_item_id=str(item_id), generation="77", duration_s=100)
    snapshot = EditProposalSnapshot(
        direction="fast_montage",
        duration_s=round(duration, 3),
        title="Synthetic montage",
        opening_title="Match day",
        video_reuse_policy="once",
        media=refs,
        fast_cuts=cuts,
        story_beats=[
            StoryBeat(
                beat_id="story",
                topic="Scene",
                media_ids=[ref.media_id for ref in ordered[:4]],
                duration_s=round(duration, 3),
            )
        ],
        **extra,
    )
    guided = {
        "proposal_version": 1,
        "media_digest": canonical_media_digest(refs),
        "approved_proposal": snapshot.model_dump(mode="json"),
        "media_identities": [
            {k: getattr(m, k) for k in ("lane", "media_id", "gcs_path", "generation", "kind")}
            for m in refs
        ],
    }
    plan = compile_execution_plan(guided, track=None)
    bindings = tuple(
        PhoneSourceBinding(
            media_id=m.media_id,
            proxy_path=m.gcs_path,
            generation=m.generation,
            original=OriginalMediaDescriptor(
                sha256=hashlib.sha256(m.media_id.encode()).hexdigest(),
                byte_count=1000,
                duration_s=10,
                width=1920,
                height=1080,
                has_audio=True,
            ),
        )
        for m in video_refs
    )
    visuals = tuple(
        PhoneVisualBinding(
            media_id=m.media_id,
            gcs_path=m.gcs_path,
            generation=m.generation,
            sha256=hashlib.sha256(m.media_id.encode()).hexdigest(),
            byte_count=1000,
        )
        for m in image_refs
    )
    variant = {
        "variant_id": "guided_story",
        "resolved_archetype": "guided_story",
        "render_destination": "device",
        "render_status": "awaiting_device",
        "render_generation_id": "first",
        "duration_s": plan["resolved_duration_s"],
        "text_mode": "agent_text",
        "intro_mode": "linear",
        "intro_layout": "linear",
        "text_elements": copy.deepcopy(plan["text_elements"]),
    }
    job = SimpleNamespace(
        id=job_id,
        user_id=user_id,
        status="awaiting_device",
        current_phase=None,
        mode="content_plan",
        all_candidates={"clip_paths": [m.gcs_path for m in video_refs]},
        assembly_plan={
            "guided_edit": guided,
            "guided_story_execution_plan": plan,
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
            PHONE_VISUALS_FIELD: [v.model_dump(mode="json") for v in visuals],
            "variants": [variant],
        },
    )
    if contract:
        order = tuple(
            f"asset-{m['media_id']}" if m["lane"] == "asset" else m["media_id"]
            for m in plan["story_timeline"]
        )
        bound = build_render_contract({}, generation_id="first", clip_order=order)
        job.assembly_plan[CONTRACT_FIELD] = bound.rebind(
            duration_s=duration,
            order_ids=order,
            order_required=order_required,
            order_basis="editor",
        ).model_dump(mode="json")
    pin_device_request(
        job,
        make_device_request(
            job_id=job.id,
            variant_id="guided_story",
            revision=1,
            recipe=compile_phone_guided_plan(
                GuidedStoryExecutionPlan.model_validate(plan), bindings, visuals=visuals, song=bed
            ),
        ),
        base_generation="first",
    )
    variant = job.assembly_plan["variants"][0]
    revision = gj._guided_v2_revision(job, variant)
    if with_overlay:
        p = image_refs[0]
        assets = {p.media_id: {"status": "ready", "gcs_path": p.gcs_path, "kind": "image"}}
        gj.prepare_editor_commit(
            job,
            "guided_story",
            gj.EditorCommitRequest(
                base_generation=variant["render_generation_id"],
                guided_revision_number=revision["revision_number"],
                visual_blocks=[
                    {
                        "id": "overlay",
                        "kind": "media",
                        "asset_id": p.media_id,
                        "src_gcs_path": p.gcs_path,
                        "media_kind": "image",
                        "start_s": overlay_end - 1.0,
                        "end_s": overlay_end,
                        "display_mode": "overlay",
                        "scale": 0.4,
                    }
                ],
            ),
            visual_assets=assets,
        )
        variant = job.assembly_plan["variants"][0]
        revision = gj._guided_v2_revision(job, variant)
    if transition:
        compiled = compile_editor_ops(
            job,
            variant,
            [
                {
                    "op": "patch_slots",
                    "selector": {"all": True},
                    "patch": {"transition_after": "crossfade", "transition_duration_s": 0.3},
                }
            ],
        )
        gj.prepare_editor_commit(job, "guided_story", compiled.payload)
        variant = job.assembly_plan["variants"][0]
        revision = gj._guided_v2_revision(job, variant)
    return job, variant, revision


@pytest.mark.parametrize("poison", [False, True], ids=["photo-hold", "video-endpoint-refused"])
def test_guided_split_save_reopens_photo_holds_and_exact_video_clock(monkeypatch, poison):
    """Exercise the same three-panel clock shape as the native mixed-photo Save regression."""
    from app.services.editor_empty_drafts import stage_initial_authored_baseline

    job, variant, _ = mixed_montage(monkeypatch)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "splitScreen"],
    )
    staged = stage_initial_authored_baseline(
        job, "guided_story", gj.editor_deletion_timeline(job, variant)
    )
    variant = staged.assembly_plan["variants"][0]
    catalog = gj.editor_deletion_timeline(staged, variant)
    photo = next(row for row in catalog if row["clip_index"] == 12)
    video = next(row for row in catalog if row["clip_index"] == 0)
    slots = [
        {
            "slot_id": video["slot_id"],
            "clip_index": video["clip_index"],
            "in_s": 0.5,
            "source_end_s": 3.5,
            "playback_rate": 1,
        },
        {"slot_id": photo["slot_id"], "clip_index": photo["clip_index"], "in_s": 0},
        {"slot_id": str(uuid.uuid4()), "clip_index": photo["clip_index"], "in_s": 0},
    ]
    for panel, row in enumerate(slots):
        row.update(duration_s=3, split_section_id="s", split_panel_index=panel, split_offset_s=0)
    section = {"id": "s", "duration_s": 3, "panel_count": 3, "panel_weights": [1, 1, 1]}
    text = [{"id": "manual-match", "text": "Match day", "start_s": 0, "end_s": 1}]
    payload = gj.EditorCommitRequest.model_validate(
        {
            "base_generation": gj.variant_render_baseline(variant),
            "editor_state_version": 2,
            "timeline_slots": slots,
            "split_screen_sections": [section],
            "text_elements": text,
        }
    )
    gj.prepare_editor_commit(staged, "guided_story", payload)
    variant = staged.assembly_plan["variants"][0]
    reopened = copy.deepcopy(editor_sections(staged, "guided_story"))
    rows = reopened["timeline_slots"]
    assert len(rows) == 3
    assert rows[1]["source_end_s"] is None
    assert rows[2]["source_end_s"] is None
    for row in rows:
        row["duration_s"] = 2
    rows[0]["source_end_s"] = 2.5
    if poison:
        # Old Swift checked key presence, then promoted the saved null to 2s.
        rows[1]["source_end_s"] = 2
    section = {**section, "duration_s": 2}
    before = copy.deepcopy(staged.assembly_plan)
    payload = gj.EditorCommitRequest.model_validate(
        {
            "base_generation": gj.variant_render_baseline(variant),
            "editor_state_version": 2,
            "timeline_slots": rows,
            "split_screen_sections": [section],
            "text_elements": text,
        }
    )
    if poison:
        with pytest.raises(HTTPException) as error:
            gj.prepare_editor_commit(staged, "guided_story", payload)
        assert error.value.detail == {
            "code": "phone_edit_unsupported",
            "reason": "image_source_clock",
        }
        assert staged.assembly_plan == before
        return
    gj.prepare_editor_commit(staged, "guided_story", payload)
    result = editor_sections(staged, "guided_story")
    recipe = device_status(staged, "guided_story").request.recipe
    assert recipe.duration == 2
    assert [
        (row["media_id"], row["duration_s"], row["source_end_s"])
        for row in result["timeline_slots"]
    ] == [("v0", 2, 2.5), ("p0", 2, None), ("p0", 2, None)]
    assert result["text_elements"][0]["text"] == "Match day"
    assert [
        clip.source_duration for track in recipe.tracks for clip in track.clips if clip.split_screen
    ] == [2, 2, 2]


@pytest.mark.parametrize("saved_clock", ["rate", "freeze"])
def test_guided_video_to_photo_replacement_requires_explicit_clock_clear(monkeypatch, saved_clock):
    from app.services.editor_empty_drafts import stage_initial_authored_baseline

    job, variant, _ = mixed_montage(monkeypatch)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "variableSpeed", "freezeFrame"],
    )
    job = stage_initial_authored_baseline(
        job, "guided_story", gj.editor_deletion_timeline(job, variant)
    )
    variant = job.assembly_plan["variants"][0]
    slot = gj.editor_deletion_timeline(job, variant)[0]
    clock = (
        {"source_end_s": 4, "playback_rate": 2}
        if saved_clock == "rate"
        else {"freeze_frame_s": 1.5, "freeze_hold_s": 0.5}
    )
    gj.prepare_editor_commit(
        job,
        "guided_story",
        gj.EditorCommitRequest.model_validate(
            {
                "base_generation": gj.variant_render_baseline(variant),
                "editor_state_version": 2,
                "timeline_slots": [
                    {
                        "slot_id": slot["slot_id"],
                        "clip_index": 0,
                        "in_s": 0,
                        "duration_s": 2,
                        **clock,
                    }
                ],
            }
        ),
    )
    variant = job.assembly_plan["variants"][0]
    photo = {"slot_id": slot["slot_id"], "clip_index": 12, "in_s": 0, "duration_s": 2}

    def request(row):
        return gj.EditorCommitRequest.model_validate(
            {
                "base_generation": gj.variant_render_baseline(variant),
                "editor_state_version": 2,
                "timeline_slots": [row],
            }
        )

    before = copy.deepcopy(job.assembly_plan)
    with pytest.raises(HTTPException) as error:
        gj.prepare_editor_commit(job, "guided_story", request(photo))
    assert error.value.detail == {"code": "phone_edit_unsupported", "reason": "image_source_clock"}
    assert job.assembly_plan == before
    gj.prepare_editor_commit(
        job,
        "guided_story",
        request(
            {
                **photo,
                "playback_rate": None,
                "freeze_frame_s": None,
                "freeze_hold_s": None,
            }
        ),
    )
    saved = editor_sections(job, "guided_story")["timeline_slots"][0]
    assert saved["media_id"] == "p0"
    assert saved["duration_s"] == 2
    assert saved["source_end_s"] is None
    assert saved["freeze_hold_s"] is None
    assert saved["freeze_frame_s"] is None
    assert saved["playback_rate"] == 1


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"with_overlay": True},
        {"with_overlay": True, "overlay_end": 62.0},
        {"transition": True},
        {"contract": True},
        {"labels": True},
        {"labels": True, "contract": True},
        {"song": True, "contract": True},
        {"prod": True, "contract": True},
        {"contract": True, "order_required": False},
        {"contract": True, "with_overlay": True},
    ],
    ids=[
        "legacy-no-contract",
        "overlay",
        "late-overlay",
        "crossfades",
        "confirmed-order",
        "labels",
        "labels-confirmed-order",
        "song-confirmed-order",
        "recorded-prod-flags",
        "contract-without-original-order",
        "overlay-confirmed-order",
    ],
)
async def test_mixed_photo_chat_save_stage(monkeypatch, options):
    job, variant, revision = mixed_montage(monkeypatch, **options)
    before = build_editor_snapshot(job, variant)
    assert len(before["slots"]) == 25
    assert sum(row["media_kind"] == "image" for row in before["slots"]) == 13
    old_recipe = device_status(job, "guided_story").request.recipe
    old_order = _recipe_order(old_recipe)
    response = await _photo_chat_turn(
        monkeypatch,
        (job, variant, revision),
        "Make the photos 0.3 seconds",
        [{"op": "set_total_duration", "target_s": 0.3, "strategy": "proportional"}],
    )
    assert response.outcome == "proposed", response
    compiled = compile_editor_ops(job, variant, response.ops)
    old = copy.deepcopy(job.assembly_plan)
    prep = gj.prepare_editor_commit(job, "guided_story", compiled.payload)
    recipe = device_status(job, "guided_story").request.recipe
    after = build_editor_snapshot(job, job.assembly_plan["variants"][0])
    assert prep["render_destination"] == "device"
    assert _recipe_order(recipe) == old_order
    assert job.assembly_plan != old
    assert recipe.duration == pytest.approx(57.533333, abs=1 / 30)
    if options.get("contract"):
        rebound = read_render_contract(
            {CONTRACT_FIELD: job.assembly_plan[CONTRACT_REVISIONS_FIELD]["guided_story"]}
        )
        assert rebound.order_required
        assert tuple(rebound.order_ids) == old_order
        assert rebound.generation_id == prep["generation"]
        # A genuinely wrong order is still refused; timing and duration alone cannot pass.
        wrong = recipe.model_copy(deep=True)
        video = next(track for track in wrong.tracks if track.kind == "video")
        video.clips[0].source_asset_id, video.clips[1].source_asset_id = (
            video.clips[1].source_asset_id,
            video.clips[0].source_asset_id,
        )
        with pytest.raises(CreatorRenderContractError, match="confirmed clip order"):
            verify_phone_recipe(rebound, wrong)
    if options.get("with_overlay"):
        assert any(track.kind == "overlay" and track.clips for track in recipe.tracks)
    if options.get("song"):
        old_song = next(track for track in old_recipe.tracks if track.id == "song").clips[0]
        new_song = next(track for track in recipe.tracks if track.id == "song").clips[0]
        assert new_song.source_asset_id == old_song.source_asset_id
        assert new_song.source_start == old_song.source_start
        assert new_song.source_duration == pytest.approx(recipe.duration, abs=1 / 30)
    assert len(after["slots"]) == len(before["slots"])
    assert [r["duration_s"] for r in after["slots"] if r["media_kind"] == "image"] == pytest.approx(
        [0.3] * 13
    )
    assert [r["duration_s"] for r in after["slots"] if r["media_kind"] == "video"] == pytest.approx(
        [r["duration_s"] for r in before["slots"] if r["media_kind"] == "video"], abs=1 / 30
    )
    if options.get("labels"):
        assert {"".join(run.text for run in layer.runs) for layer in old_recipe.text_layers} == {
            "".join(run.text for run in layer.runs) for layer in recipe.text_layers
        }


async def test_mixed_photo_reorder_rebinds_the_new_order(monkeypatch):
    job, variant, revision = mixed_montage(monkeypatch, contract=True)
    old_order = _recipe_order(device_status(job, "guided_story").request.recipe)
    response = await _photo_chat_turn(
        monkeypatch,
        (job, variant, revision),
        "Make the photos 0.3 seconds and move the second clip first",
        [
            {
                "op": "set_media_duration",
                "selector": {"scope": "timeline", "media_kind": "image", "quantifier": "all"},
                "duration_s": 0.3,
            },
            {"op": "reorder_clip", "from_index": 1, "to_index": 0},
        ],
    )
    assert response.outcome == "proposed", response
    compiled = compile_editor_ops(job, variant, response.ops)
    prep = gj.prepare_editor_commit(job, "guided_story", compiled.payload)
    recipe = device_status(job, "guided_story").request.recipe
    rebound = read_render_contract(
        {CONTRACT_FIELD: job.assembly_plan[CONTRACT_REVISIONS_FIELD]["guided_story"]}
    )
    expected = (old_order[1], old_order[0], *old_order[2:])
    assert _recipe_order(recipe) == expected
    assert rebound.order_ids == expected
    assert rebound.generation_id == prep["generation"]
    assert rebound.order_required


def _recipe_order(recipe):
    from app.kria.render_assets import OriginalRenderAsset, VisualRenderAsset

    assets = {asset.id: asset for asset in recipe.asset_manifest.assets}
    result = []
    for track in recipe.tracks:
        if track.kind != "video":
            continue
        for clip in track.clips:
            asset = assets[clip.source_asset_id]
            assert isinstance(asset, (OriginalRenderAsset, VisualRenderAsset))
            identity = (
                asset.media_id
                if isinstance(asset, OriginalRenderAsset)
                else f"asset-{asset.visual_id}"
            )
            if not result or result[-1] != identity:
                result.append(identity)
    return tuple(result)


async def test_authored_mixed_photo_order_commits(monkeypatch):
    from app.services.editor_empty_drafts import stage_initial_authored_baseline

    job, variant, revision = mixed_montage(monkeypatch, contract=True)
    old_order = _recipe_order(device_status(job, "guided_story").request.recipe)
    response = await _photo_chat_turn(
        monkeypatch,
        (job, variant, revision),
        "Make the photos 0.3 seconds",
        [{"op": "set_total_duration", "target_s": 0.3, "strategy": "proportional"}],
    )
    assert response.outcome == "proposed"
    compiled = compile_editor_ops(job, variant, response.ops)
    baseline = stage_initial_authored_baseline(
        job, "guided_story", gj.editor_deletion_timeline(job, variant)
    )
    payload = compiled.payload.model_copy(update={"editor_state_version": 1})
    prep = prepare_authored_editor_commit(
        baseline, "guided_story", payload, validation_arguments={}
    )
    recipe = device_status(baseline, "guided_story").request.recipe
    assert prep["render_destination"] == "device"
    assert _recipe_order(recipe) == old_order
    rebound = read_render_contract(
        {CONTRACT_FIELD: baseline.assembly_plan[CONTRACT_REVISIONS_FIELD]["guided_story"]}
    )
    assert rebound.order_ids == old_order
    assert rebound.order_required
    assert [
        clip.source_duration
        for clip in recipe.tracks[0].clips
        if clip.source_asset_id.startswith("visual-")
    ] == pytest.approx([0.3] * 13)


@pytest.mark.parametrize(
    "photo_change, video_change, refusal",
    [
        ({}, {}, None),
        (
            {"source_end_s": 3.0},
            {},
            {"code": "phone_edit_unsupported", "reason": "image_source_clock"},
        ),
        (
            {"freeze_hold_s": 0.5, "freeze_frame_s": 1.0},
            {},
            {"code": "phone_edit_unsupported", "reason": "image_source_clock"},
        ),
        ({"playback_rate": 2.0}, {}, {"code": "phone_playback_rate_unsupported"}),
        (
            {"look_preset": "olive_film"},
            {},
            {"code": "phone_edit_unsupported", "reason": "authored_clip_look"},
        ),
        ({}, {"source_end_s": 20.0}, {"code": "TIMELINE_INVALID_WINDOW"}),
    ],
)
async def test_chat_native_save_add_and_remove_native_save(
    monkeypatch, photo_change, video_change, refusal
):
    from app.services.editor_empty_drafts import stage_initial_authored_baseline

    job, variant, revision = mixed_montage(monkeypatch, contract=True)
    response = await _photo_chat_turn(
        monkeypatch,
        (job, variant, revision),
        "Make the photos 0.3 seconds",
        [{"op": "set_total_duration", "target_s": 0.3, "strategy": "proportional"}],
    )
    assert response.outcome == "proposed"
    compiled = compile_editor_ops(job, variant, response.ops)
    staged = stage_initial_authored_baseline(
        job, "guided_story", gj.editor_deletion_timeline(job, variant)
    )
    payload = compiled.payload.model_copy(update={"editor_state_version": 2})
    prep = prepare_authored_editor_commit(staged, "guided_story", payload, validation_arguments={})
    assert prep["render_destination"] == "device"
    job.assembly_plan = staged.assembly_plan
    variant = job.assembly_plan["variants"][0]
    before = _recipe_order(device_status(job, "guided_story").request.recipe)
    assert len(before) == 25
    sections = editor_sections(job, "guided_story")
    saved = copy.deepcopy(sections["timeline_slots"])
    assert len(saved) == 25
    variant["editor_state_version"] = 2
    job._saved_editor_drafts = {
        "guided_story": SimpleNamespace(snapshot={"editor_payload": {"sections": sections}})
    }
    photo_binding = copy.deepcopy(job.assembly_plan[PHONE_VISUALS_FIELD][0])
    photo_binding.update(media_id="new-photo", gcs_path="users/photos/new-photo.jpg")
    video_binding = copy.deepcopy(job.assembly_plan[PHONE_SOURCES_FIELD][0])
    video_binding.update(
        media_id="new-video",
        proxy_path=f"generative-jobs/{job.id}/sources/analysis-proxy-new-video.mp4",
    )
    variant[EDITOR_SOURCES_FIELD] = {
        "imports": {},
        "sources": [
            {
                "status": "ready",
                "source_index": 25,
                "media_id": "new-photo",
                "kind": "image",
                "lane": "asset",
                "gcs_path": photo_binding["gcs_path"],
                "generation": photo_binding["generation"],
                "duration_s": None,
                "visual_binding": photo_binding,
            },
            {
                "status": "ready",
                "source_index": 26,
                "media_id": "new-video",
                "kind": "video",
                "lane": "clip",
                "gcs_path": video_binding["proxy_path"],
                "generation": video_binding["generation"],
                "duration_s": 10,
                "source_binding": video_binding,
            },
        ],
    }
    deleted = saved.pop(-1)
    for row in saved:
        row.setdefault("look_adjustments", None)
    body = gj.EditorCommitRequest.model_validate(
        {
            "base_generation": gj.variant_render_baseline(variant),
            "editor_state_version": 2,
            "deletions": [{"kind": "clip", "id": deleted["slot_id"]}],
            "timeline_slots": saved
            + [
                {
                    "slot_id": str(uuid.uuid4()),
                    "clip_index": 25,
                    "media_kind": "image",
                    "in_s": 0,
                    "duration_s": 3,
                    **photo_change,
                },
                {
                    "slot_id": str(uuid.uuid4()),
                    "clip_index": 26,
                    "media_kind": "video",
                    "in_s": 0,
                    "duration_s": 3,
                    "source_duration_s": 10,
                    **video_change,
                },
            ],
            "split_screen_sections": [],
            "text_elements": sections["text_elements"],
        }
    )
    baseline = stage_saved_draft_baseline(job, "guided_story", body)
    normalized = gj.normalize_editor_deletion_request(baseline, "guided_story", body)
    if refusal:
        with pytest.raises(HTTPException) as refused:
            gj.require_guided_story_editor_commit(baseline, "guided_story", normalized)
            prepare_authored_editor_commit(
                baseline, "guided_story", normalized, validation_arguments={}
            )
        assert refused.value.status_code == 422
        assert refused.value.detail == refusal
        assert _recipe_order(device_status(job, "guided_story").request.recipe) == before
        return
    gj.require_guided_story_editor_commit(baseline, "guided_story", normalized)
    prep = prepare_authored_editor_commit(
        baseline, "guided_story", normalized, validation_arguments={}
    )
    recipe = device_status(baseline, "guided_story").request.recipe
    assert _recipe_order(recipe) == (*before[:-1], "asset-new-photo", "new-video")
    reopened = copy.deepcopy(editor_sections(baseline, "guided_story"))
    assert [row["media_id"] for row in reopened["timeline_slots"]][-2:] == [
        "new-photo",
        "new-video",
    ]
    assert reopened["text_elements"] == sections["text_elements"]

    # A standalone native edge trim changes only the hold. Extend a photo from
    # the original saved montage and the newly admitted photo after this Save.
    first_photo = next(
        row["media_id"] for row in reopened["timeline_slots"] if row["source_kind"] == "image"
    )
    holds = {first_photo: 2.0, "new-photo": 5.25}
    rows = copy.deepcopy(reopened["timeline_slots"])
    for row in rows:
        if row["media_id"] in holds:
            row["duration_s"] = holds[row["media_id"]]
            assert row["in_s"] == 0
            assert row.get("source_end_s") is None
            assert row.get("playback_rate") in (None, 1)
    variant = baseline.assembly_plan["variants"][0]
    extended_body = gj.EditorCommitRequest.model_validate(
        {
            "base_generation": gj.variant_render_baseline(variant),
            "editor_state_version": 2,
            "timeline_slots": rows,
            "split_screen_sections": [],
            "text_elements": reopened["text_elements"],
        }
    )
    prep = prepare_authored_editor_commit(
        baseline, "guided_story", extended_body, validation_arguments={}
    )
    assert prep["render_destination"] == "device"
    extended_recipe = device_status(baseline, "guided_story").request.recipe
    assert _recipe_order(extended_recipe) == _recipe_order(recipe)
    saved_rows = editor_sections(baseline, "guided_story")["timeline_slots"]
    assert {
        row["media_id"]: row["duration_s"] for row in saved_rows if row["media_id"] in holds
    } == holds
    for old, new in zip(reopened["timeline_slots"], saved_rows, strict=True):
        assert old["media_id"] == new["media_id"]
        if old["media_id"] not in holds:
            assert old["duration_s"] == new["duration_s"]
            assert old["in_s"] == new["in_s"]
    asset_ids = {
        asset.id: getattr(asset, "visual_id", None)
        for asset in extended_recipe.asset_manifest.assets
    }
    assert {
        asset_ids[clip.source_asset_id]: clip.source_duration
        for clip in extended_recipe.tracks[0].clips
        if asset_ids[clip.source_asset_id] in holds
    } == pytest.approx(holds)
