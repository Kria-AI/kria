"""KRI-1717 (b): a generated scene as a clip of a phone Montage, through the real routes.

A Montage has no speech: a scene is her own prompt made into a silent clip of the sequence, an
opening clip or one between two of hers, played whole. Same chain as ``test_scene_set_backend.py``
(the real designer behind a replayed provider, the real operation, render task with the FFmpeg ink
stand-in, draft and Save) on a unified-montage ``guided_story`` edit.

Failure list (written before the code; each row is a test below):

  M1  the chain: opening a set asks no model and offers no idea (``no_speech``); two own prompts
      are designed once each from her prompt alone (her words spread over the clip's length,
      ``prompt_is_hers``), rendered and placed: the first opens the video, the second plays
      between her clip 1 and clip 2. One draft revision each. Each scene clip is exactly its
      scene's length, from its first frame, rate 1, silent, with hard cuts on both sides; her
      clips keep their windows and the video grows by the scenes' lengths. A Save plays the
      scenes on the story track at those places, muted. Undo takes exactly one clip out, in one
      revision, and the video is back to her clips plus the other scene. A made row says
      ``mode: clip``: its ``scene-`` id alone also names a Talking cover (KRI-1716).
  M2  a one-clip montage: the opening only. A second scene finds no room and is refused before
      it is designed, also when both are picked together (the first still rendering).
  M3  a transition at the insert point is forced to a hard cut on both sides; the video then
      grows by the scene's length plus the overlap that transition had (surfaced: not ``L``).
  M4  a beat-synced background song (on-beat and off-beat song start): ``L`` is whole beat
      intervals, nearest 3 s within 2 to 8 s, in whole frames, recorded as snapped; every later
      cut stays on a beat (within one frame); the song keeps its start and plays on under the
      silent scene, not ducked.
  M5  no song: ``L`` is 3 s, not snapped (M1).
  M6  a KRI-1713 change (Edit prompt, Try again, Edit words) on a scene clip is refused as
      ``placement_refused`` before anything is designed, rendered or counted.
  M7  a Save that changes a scene clip's length, trims its start or retimes it is refused
      (``length_changed``); one frame of wire rounding is not a change. A chat edit that would
      change it is refused too, so no draft dead-ends at the Save.
  M8  a Turkish own prompt: the design is asked in Turkish with her Turkish words; nothing reads a
      word list.
  M9  a build below ``scene_clips_min_client_protocol``, one that does not name ``sceneClips``,
      an account outside ``scene_clips_user_ids`` (KRI-1851), or the scene switch off: a Montage
      is not offered scenes and no make designs. The editor's capability map says ``scene_clips``
      only while the open route would take the edit.
  M10 a lip-sync song montage, a montage with a voice over it and a montage the unified montage
      did not plan are not hosts.
  M11 the design input holds no clip analysis: a sentinel in her clips' records and in the
      approved snapshot's media never reaches the designer, and no proposer call is made.
  M12 a designer ``simplified`` outcome (her prompt as on-screen text) fails the make
      (``scene_not_designed``) and records nothing; a frame check that would fall back to her
      words fails it (``scene_frames_failed``) without rendering that fallback, also when the
      remake is identical to the render that failed.
  M13 a lane an inserted clip would leave on the wrong second (colour moments, timed cards,
      drawings) refuses the scene (``placement_refused``) before it is designed.
  M14 a Save under her bound render contract re-pins the clip order with the scenes in it and
      the new length.
  M15 the gate closes after a scene was placed: its Save and its Undo still work.
  M18 a scene keeps hard cuts on both sides: a chat edit over all clips puts its transition on the
      other cuts only, one that names only a scene's edge is refused, a move of a clip that has a
      transition to a scene leaves a hard cut there (the move itself is allowed), and a Save with
      a transition on a scene's edge is refused (``scene_hard_cut``).
  M16 a scene that would take the video past the editor's length limit is refused before it is
      designed.
  M17 (KRI-1911) someone speaks in her clips: the scene is written in that language, not the
      chat's; most of the speech wins, and a clip that is not in the edit has no say. With no
      speech the chat's language stays.

Known gap, pinned: an opening title anchored at 0 s stays there, drawn over an opening scene.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend
from app.models import CreationThread, Job, PlanItem, PlanItemAsset
from app.services.client_protocol import (
    SCENE_CLIPS_FEATURE,
    SCENE_SETS_FEATURE,
    clear_request_context,
    set_client_features,
    set_client_protocol,
)
from tests.kria import scene_change_chain as cc
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import ink_renderer, require_test_database

require_test_database()

VARIANT = "guided_story"
FRAME = 1 / 30
SONG_GENERATION = 77  # protocol-literal-ok
SONG_S = 100.0
# 128 BPM: six beats are 2.8125 s, not a whole number of frames.
BEAT = 60 / 128
SENTINEL = "SENTINEL-CLIP-RECORD"
PROMPTS = ("A big 3 for our third win", "Our route to the final, drawn on")


def _song_beats() -> list[float]:
    return [round(k * BEAT, 6) for k in range(1, int(SONG_S / BEAT))]


def _beat_durations(start: float, targets: tuple[float, ...]) -> tuple[float, ...]:
    """Clip lengths whose cuts land on the song's beats on the video, near ``targets``."""
    video = [b - start for b in _song_beats() if b - start > 0]
    cuts = [min(video, key=lambda v: abs(v - t)) for t in targets]
    return tuple(round(b - a, 3) for a, b in zip([0.0, *cuts], cuts, strict=False))


def _montage(
    world: Any,
    *,
    durations: tuple[float, ...] = (2.0, 2.5, 2.0),
    song_start: float | None = None,
    song_mode: str = "background",
    broll: tuple[int, ...] = (),
    source_starts: tuple[float, ...] | None = None,
    freeze_holds: dict[int, float] | None = None,
    clip_lengths: tuple[float, ...] | None = None,
    clip_of: tuple[int, ...] | None = None,
    photos: tuple[int, ...] = (),
    contract: bool = False,
) -> dict[str, Any]:
    """The edit as the unified montage leaves it: a ``fast_montage`` approval of silent clips,
    the guided plan, the receipt and the pinned phone recipe (her song as the bed when
    ``song_start`` is set; her bound render contract, which pins the clip order and the
    length, with ``contract``). ``song_mode="lipsync"`` pins every clip as a take filmed to
    the song where it plays, except the clips at ``broll``. Every clip is 10 s long and plays
    from 1 s in, unless ``clip_lengths`` and ``source_starts`` say otherwise; ``freeze_holds``
    is how long a cut holds its last frame. ``clip_of`` names the clip each cut plays when one
    clip plays more than once (``clip_lengths`` and ``broll`` then go by clip, the rest by cut).
    The clips at ``photos`` are HEIC photos from Visuals."""
    from app.kria.device_render import make_device_request
    from app.kria.media_sources import OriginalMediaDescriptor
    from app.pipeline.guided_story import GuidedStoryExecutionPlan, compile_execution_plan
    from app.pipeline.phone_guided_plan import compile_phone_guided_plan
    from app.schemas.edit_proposal import (
        EditProposalSnapshot,
        FastMontageCut,
        MediaRef,
        StoryBeat,
        canonical_media_digest,
    )
    from app.schemas.user_song import UserSongPlan, UserSongTake
    from app.services.device_render import pin_device_request
    from app.services.phone_sources import (
        PHONE_SOURCES_FIELD,
        PHONE_VISUALS_FIELD,
        PhoneSourceBinding,
        PhoneVisualBinding,
    )
    from tests.pipeline.user_song_helpers import song_bed

    source_starts = source_starts or (1.0,) * len(durations)
    clip_of = clip_of or tuple(range(len(durations)))
    clips = max(clip_of) + 1
    clip_lengths = clip_lengths or (10,) * clips
    freeze_holds = freeze_holds or {}
    refs = [
        MediaRef(
            lane="asset" if i in photos else "clip",
            media_id=str(uuid.uuid5(world.item_id, f"photo-{i}")) if i in photos else f"clip-{i}",
            gcs_path=(
                f"users/{world.user_id}/plan/{world.item_id}/pool/photo-{i}.heic"
                if i in photos
                else f"generative-jobs/{world.job_id}/sources/analysis-proxy-clip-{i}.mp4"
            ),
            generation="123",
            kind="image" if i in photos else "video",
            duration_s=None if i in photos else clip_lengths[i],
            analysis={"description": SENTINEL},
        )
        for i in range(clips)
    ]
    cuts = [
        FastMontageCut(
            cut_id=f"cut-{i}",
            media_id=ref.media_id,
            source_start_s=source_starts[i],
            source_end_s=round(source_starts[i] + duration - freeze_holds.get(i, 0.0), 6),
            output_duration_s=duration,
            freeze_hold_s=freeze_holds.get(i),
            role="hook" if i == 0 else "build",
        )
        for i, (ref, duration) in enumerate(
            zip((refs[clip] for clip in clip_of), durations, strict=True)
        )
    ]
    total = round(sum(durations), 3)
    extra: dict[str, Any] = {}
    bed = None
    receipt: dict[str, Any] = {"internal_cuts": len(durations) - 1}
    if song_start is not None:
        takes = {}
        if song_mode == "lipsync":
            # Song time = take time + delta.
            starts = [sum(durations[:i]) for i in range(len(durations))]
            takes = {
                ref.media_id: UserSongTake(delta_s=round(song_start + start - source_starts[i], 6))
                for i, (ref, start) in reversed(
                    list(enumerate(zip((refs[clip] for clip in clip_of), starts, strict=True)))
                )
                if clip_of[i] not in broll
            }
        extra["user_song"] = UserSongPlan(
            mode=song_mode,
            plan_item_id=str(world.item_id),
            generation=SONG_GENERATION,
            duration_s=SONG_S,
            window_start_s=song_start,
            window_end_s=song_start + total,
            takes=takes,
        )
        bed = song_bed(
            plan_item_id=str(world.item_id), generation=str(SONG_GENERATION), duration_s=SONG_S
        )
        receipt["user_song"] = {"mode": song_mode, "window_start_s": song_start}
    snapshot = EditProposalSnapshot(
        direction="fast_montage",
        duration_s=total,
        title="Match day",
        video_reuse_policy="once" if clips == len(durations) else "distinct_windows",
        media=refs,
        fast_cuts=cuts,
        story_beats=[
            StoryBeat(
                beat_id="story",
                topic="Match day",
                media_ids=[r.media_id for r in refs],
                duration_s=total,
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
                duration_s=clip_length,
                width=1080,
                height=1920,
                has_audio=False,
            ),
        )
        for m, clip_length in zip(refs, clip_lengths, strict=True)
        if m.kind == "video"
    )
    visuals = tuple(
        PhoneVisualBinding(
            media_id=m.media_id,
            gcs_path=m.gcs_path,
            generation=m.generation,
            sha256=hashlib.sha256(m.media_id.encode()).hexdigest(),
            byte_count=1000,
        )
        for m in refs
        if m.kind == "image"
    )
    variant = {
        "variant_id": VARIANT,
        "resolved_archetype": "guided_story",
        "render_destination": "device",
        "render_status": "awaiting_device",
        "render_generation_id": chain.GENERATION,
        "duration_s": plan["resolved_duration_s"],
        "text_mode": "agent_text",
        "intro_mode": "linear",
        "intro_layout": "linear",
        "text_elements": copy.deepcopy(plan["text_elements"]),
    }
    job = SimpleNamespace(
        id=world.job_id,
        user_id=world.user_id,
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            "guided_edit": guided,
            "guided_story_execution_plan": plan,
            "unified_montage": receipt,
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
            **(
                {PHONE_VISUALS_FIELD: [v.model_dump(mode="json") for v in visuals]}
                if photos
                else {}
            ),
            "variants": [variant],
        },
    )
    if contract:
        from app.services.creator_render_contract import CONTRACT_FIELD, build_render_contract

        order = tuple(m["media_id"] for m in plan["story_timeline"])
        bound = build_render_contract({}, generation_id=chain.GENERATION, clip_order=order)
        job.assembly_plan[CONTRACT_FIELD] = bound.rebind(
            duration_s=total, order_ids=order, order_required=True, order_basis="editor"
        ).model_dump(mode="json")
    pin_device_request(
        job,
        make_device_request(
            job_id=job.id,
            variant_id=VARIANT,
            revision=1,
            recipe=compile_phone_guided_plan(
                GuidedStoryExecutionPlan.model_validate(plan), bindings, visuals, song=bed
            ),
        ),
        base_generation=chain.GENERATION,
    )
    return job.assembly_plan


def _pin(world: Any, **kwargs: Any) -> None:
    from app.schemas.user_song import SongAnalysis

    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        job.assembly_plan = _montage(world, **kwargs)
        item = db.get(PlanItem, world.item_id, with_for_update=True)
        item.edit_format = "montage"
        if kwargs.get("song_start") is not None:
            item.song_gcs_path = f"users/{world.user_id}/plan/{world.item_id}/song.m4a"
            item.song_generation = SONG_GENERATION
            item.song_duration_s = SONG_S
            item.song_analysis = SongAnalysis(
                generation=SONG_GENERATION,
                status="ready",
                duration_s=SONG_S,
                beats_s=_song_beats(),
            ).model_dump(mode="json")
        db.add(
            PlanItemAsset(
                plan_item_id=world.item_id,
                user_id=world.user_id,
                kind="video",
                status="ready",
                gcs_path=f"users/{world.user_id}/plan/{world.item_id}/pool/clip.mp4",
                analysis={"description": SENTINEL, "subject": SENTINEL},
            )
        )
        db.commit()


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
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
        sorted(
            {*settings.phone_render_verified_features}
            | {"musicBed", "crossfade", "authoredText", "positionedText", "animatedText"}
        ),
    )
    monkeypatch.setattr(settings, "scene_clips_min_client_protocol", chain.PROTOCOL)
    monkeypatch.setattr(settings, "scene_clips_user_ids", [str(built.user_id)])
    set_client_protocol(chain.PROTOCOL)
    set_client_features([SCENE_SETS_FEATURE, SCENE_CLIPS_FEATURE])
    for prompt in PROMPTS:
        built.replay.designs[prompt] = chain.scene_answer(prompt)
    _pin(built)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


# ── helpers ───────────────────────────────────────────────────────────────────────


async def _picked(world: Any, *own: str) -> tuple[uuid.UUID, Any]:
    set_id = uuid.uuid4()
    opened = await chain.open_set(world, set_id)
    assert opened.skipped == "no_speech" and opened.scenes == []
    view = await chain.pick(world, set_id, own=list(own))
    return set_id, [s for s in view.scenes if s.state == "making"]


async def _made(world: Any, set_id: uuid.UUID, scene_id: str, render: Any = None) -> Any:
    await chain.make(world, set_id, scene_id)
    chain.render_pending(world, render)
    view = await chain.make(world, set_id, scene_id)
    return next(s for s in view.scenes if s.id == str(scene_id))


async def _settled(world: Any, set_id: uuid.UUID, scene_id: str, render: Any) -> Any:
    """The phone polls the make route and the worker renders what is pending, until it settles."""
    for _ in range(8):
        view = await chain.make(world, set_id, scene_id)
        row = next(s for s in view.scenes if s.id == str(scene_id))
        if row.state != "making":
            return row
        chain.render_pending(world, render)
    raise AssertionError("the make never settled")


def _payload(world: Any) -> dict[str, Any]:
    draft = chain.head(world)
    return dict((draft.snapshot_json or {}).get("editor_payload") or {}) if draft else {}


def _active(world: Any) -> list[dict[str, Any]]:
    return [row for row in _payload(world).get("timeline_slots") or [] if not row.get("removed")]


def _variant(world: Any) -> dict[str, Any]:
    with sync_session() as db:
        return dict(db.get(Job, world.job_id).assembly_plan["variants"][0])


def _offers_clips(world: Any) -> bool:
    from app.routes.generative_jobs import _editor_capabilities
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    job = load_job(world)
    capabilities = _editor_capabilities(job, job.assembly_plan["variants"][0])
    assert capabilities.get("scene_clips") in (None, True), "absent for every other edit"
    return "scene_clips" in capabilities


def _scene_ids(world: Any) -> dict[int, str]:
    """Source index -> asset id of every admitted scene clip."""
    from app.services.phone_editor_sources import EDITOR_SOURCES_FIELD

    rows = (_variant(world).get(EDITOR_SOURCES_FIELD) or {}).get("sources") or []
    return {row["source_index"]: row["media_id"] for row in rows if row.get("scene_clip")}


def _layout(world: Any) -> list[tuple[str, float, float]]:
    """(``scene`` or ``clip``, duration, source start) of each active draft slot, in order."""
    scenes = _scene_ids(world)
    return [
        (
            "scene" if row["clip_index"] in scenes else "clip",
            float(row["duration_s"]),
            float(row["in_s"]),
        )
        for row in _active(world)
    ]


def _save(world: Any, payload: dict[str, Any] | None = None) -> Any:
    """The Save the phone posts for the draft, through the real commit preparation; the device
    recipe it pins."""
    from app.routes import generative_jobs as gj
    from app.services.device_render import device_status
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    job = load_job(world)
    request = gj.EditorCommitRequest.model_validate(payload or _payload(world))
    gj.prepare_editor_commit(
        job, VARIANT, request, user_id=str(world.user_id), plan_item_id=str(world.item_id)
    )
    return device_status(job, VARIANT).request.recipe


def _story(recipe: Any) -> list[Any]:
    track = next(t for t in recipe.tracks if t.kind == "video")
    return sorted(track.clips, key=lambda c: c.timeline_start)


def _pinned_recipe(world: Any) -> Any:
    from app.services.device_render import device_status
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    return device_status(load_job(world), VARIANT).request.recipe


def _set_thread(world: Any, **state: Any) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        thread.state = {**(thread.state or {}), **state}
        db.commit()


def _set_variant(world: Any, **values: Any) -> None:
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        plan["variants"] = [{**plan["variants"][0], **values}]
        job.assembly_plan = plan
        db.commit()


# ── M1 / M5 ───────────────────────────────────────────────────────────────────────


async def test_m1_two_own_prompts_become_an_opening_clip_and_a_clip_between(world):
    before = _story(_pinned_recipe(world))
    set_id, picked = await _picked(world, *PROMPTS)
    assert world.replay.proposer_prompts == []
    revisions = chain.drafts(world)
    first = await _made(world, set_id, picked[0].id)
    assert first.state == "ready" and first.length_s == pytest.approx(3.0)
    assert (picked[0].mode, first.mode) == ("cover", "clip")
    assert chain.drafts(world) == revisions + 1
    second = await _made(world, set_id, picked[1].id)
    assert second.state == "ready"
    assert chain.drafts(world) == revisions + 2
    assert world.replay.designed_prompts() == list(PROMPTS)

    for payload in world.replay.designer_payloads:
        assert payload["untrusted"]["passage"]["text"] == payload["untrusted"]["prompt"]
        assert payload["scene"]["duration_frames"] == 90
    for op in chain.operations(world):
        design = op.request_metadata["frame_check"]["design"]
        words = design["prompt"].split()
        assert (design["language"], design["prompt_is_hers"]) == ("en", True)
        assert [w["text"] for w in design["passage"]] == words
        assert design["passage"][0]["start_s"] == 0.0 and design["passage"][-1]["end_s"] == 3.0
        steps = [w["end_s"] - w["start_s"] for w in design["passage"]]
        assert max(steps) - min(steps) < 1e-5, "her words spread evenly over the clip"
        assert design["facts"] == []
        assert op.scene_doc["duration_frames"] == 90

    assert _layout(world) == [
        ("scene", 3.0, 0.0),
        ("clip", 2.0, 1.0),
        ("scene", 3.0, 0.0),
        ("clip", 2.5, 1.0),
        ("clip", 2.0, 1.0),
    ]
    slots = _active(world)
    assert [row["transition_after"] for row in slots] == ["cut"] * 5
    assert all(row.get("muted") for row in slots if row["slot_id"].startswith("scene-"))
    assert {first.placement_id, second.placement_id} == {
        row["slot_id"] for row in slots if row["slot_id"].startswith("scene-")
    }

    recipe = _save(world)
    story = _story(recipe)
    scenes = [c for c in story if c.source_asset_id.startswith("visual-")]
    assert [(round(c.timeline_start, 3), round(c.source_duration, 3)) for c in scenes] == [
        (0.0, 3.0),
        (5.0, 3.0),
    ]
    assert all(c.volume == 0 for c in scenes)
    assert [round(c.source_duration, 3) for c in story if c not in scenes] == [
        round(c.source_duration, 3) for c in before
    ]
    assert recipe.duration == pytest.approx(6.5 + 6.0)

    revisions = chain.drafts(world)
    view = await chain.undo(world, set_id, first.id)
    assert next(s for s in view.scenes if s.id == first.id).state == "undone"
    assert chain.drafts(world) == revisions + 1
    assert [kind for kind, _, _ in _layout(world)] == ["clip", "scene", "clip", "clip"]
    assert _save(world).duration == pytest.approx(6.5 + 3.0)


async def test_m1_a_save_under_her_render_contract_rebinds_the_order_and_the_length(world):
    from app.routes import generative_jobs as gj
    from app.services.creator_render_contract import CONTRACT_FIELD, read_render_contract
    from app.services.device_render import CONTRACT_REVISIONS_FIELD
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    _pin(world, contract=True)
    set_id, picked = await _picked(world, *PROMPTS)
    scenes = [await _made(world, set_id, scene.id) for scene in picked]
    assert [s.state for s in scenes] == ["ready", "ready"]
    ids = {
        row["slot_id"][len("scene-") :]
        for row in _active(world)
        if row["slot_id"].startswith("scene-")
    }
    job = load_job(world)
    gj.prepare_editor_commit(
        job,
        VARIANT,
        gj.EditorCommitRequest.model_validate(_payload(world)),
        user_id=str(world.user_id),
        plan_item_id=str(world.item_id),
    )
    rebound = read_render_contract(
        {CONTRACT_FIELD: job.assembly_plan[CONTRACT_REVISIONS_FIELD][VARIANT]}
    )
    order = list(rebound.order_ids)
    assert [o.startswith("asset-") for o in order] == [True, False, True, False, False]
    assert {o[len("asset-") :] for o in order if o.startswith("asset-")} == ids
    assert [o for o in order if not o.startswith("asset-")] == ["clip-0", "clip-1", "clip-2"]
    assert rebound.duration_s == pytest.approx(6.5 + 6.0)


async def test_m9_a_scene_placed_before_the_gate_closed_keeps_its_undo_and_its_save(
    world, monkeypatch
):
    set_id, picked = await _picked(world, *PROMPTS)
    made = [await _made(world, set_id, scene.id) for scene in picked]
    monkeypatch.setattr(settings, "scene_clips_min_client_protocol", chain.PROTOCOL + 1)
    assert _save(world).duration == pytest.approx(6.5 + 6.0)
    view = await chain.undo(world, set_id, made[0].id)
    assert next(s for s in view.scenes if s.id == made[0].id).state == "undone"
    assert _save(world).duration == pytest.approx(6.5 + 3.0)


async def test_known_gap_an_opening_title_stays_over_an_opening_scene(world):
    """Open product call (KRI-1717): the guided rebase keeps a title anchored at 0 s where it is,
    so it is drawn over an opening scene. Pinned so a change to it is a decision."""
    title = [r for r in _variant(world)["text_elements"] if r.get("id") == "guided-title"]
    assert [(r["start_s"], r["end_s"]) for r in title] == [(0.0, 2.2)]
    set_id, picked = await _picked(world, PROMPTS[0])
    assert (await _made(world, set_id, picked[0].id)).state == "ready"
    drafted = [r for r in _payload(world)["text_elements"] if r.get("id") == "guided-title"]
    assert [(r["start_s"], r["end_s"]) for r in drafted] == [(0.0, 2.2)]


async def test_m2_a_video_at_the_editor_s_length_limit_refuses_before_the_design(
    world, monkeypatch
):
    import app.schemas.edit_proposal as proposal

    monkeypatch.setattr(proposal, "MAX_PROPOSAL_DURATION_S", 8.0)
    set_id, picked = await _picked(world, PROMPTS[0])
    made = next(s for s in (await chain.make(world, set_id, picked[0].id)).scenes)
    assert (made.state, made.error_code) == ("failed", "placement_refused")
    assert world.replay.designer_payloads == [] and chain.operations(world) == []


# ── M2 ────────────────────────────────────────────────────────────────────────────


async def test_m2_a_one_clip_montage_takes_the_opening_only(world):
    _pin(world, durations=(4.0,))
    set_id, picked = await _picked(world, *PROMPTS)
    await chain.make(world, set_id, picked[0].id)
    view = await chain.make(world, set_id, picked[1].id)
    second = next(s for s in view.scenes if s.id == picked[1].id)
    assert (second.state, second.error_code) == ("failed", "no_room")
    assert world.replay.designed_prompts() == [PROMPTS[0]], "refused before its design"

    chain.render_pending(world)
    first = next(s for s in (await chain.make(world, set_id, picked[0].id)).scenes)
    assert first.state == "ready"
    assert [kind for kind, _, _ in _layout(world)] == ["scene", "clip"]

    later, (third,) = await _picked(world, "A big 4")
    world.replay.designs["A big 4"] = chain.scene_answer("A big 4")
    made = next(s for s in (await chain.make(world, later, third.id)).scenes)
    assert (made.state, made.error_code) == ("failed", "no_room")
    assert world.replay.designed_prompts() == [PROMPTS[0]]


# ── M3 ────────────────────────────────────────────────────────────────────────────


async def test_m3_a_transition_at_the_insert_point_becomes_hard_cuts(world):
    from app.routes import generative_jobs as gj
    from app.services.kria_editor_ops import compile_editor_ops
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    job = load_job(world)
    variant = job.assembly_plan["variants"][0]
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
    gj.prepare_editor_commit(job, VARIANT, compiled.payload)
    with sync_session() as db:
        db.get(Job, world.job_id, with_for_update=True).assembly_plan = job.assembly_plan
        db.commit()
    saved = _pinned_recipe(world).duration
    assert saved == pytest.approx(6.5 - 0.6)

    set_id, picked = await _picked(world, *PROMPTS)
    for scene in picked:
        assert (await _made(world, set_id, scene.id)).state == "ready"
    slots = _active(world)
    kinds = [kind for kind, _, _ in _layout(world)]
    assert kinds == ["scene", "clip", "scene", "clip", "clip"]
    assert [row["transition_after"] for row in slots] == ["cut", "cut", "cut", "crossfade", "cut"]
    recipe = _save(world)
    # Two scenes of 3 s, and the 0.3 s crossfade clip 1 had into clip 2 is now two hard cuts.
    assert recipe.duration == pytest.approx(saved + 6.0 + 0.3)


# ── M4 ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("song_start", [10 * BEAT, 10 * BEAT + 0.2], ids=["on-beat", "off-beat"])
async def test_m4_a_scene_on_a_beat_synced_song_keeps_every_later_cut_on_a_beat(world, song_start):
    durations = _beat_durations(song_start, (2.0, 4.4, 6.6))
    _pin(world, durations=durations, song_start=song_start)
    beats = [b - song_start for b in _song_beats()]

    def on_beat(t: float) -> bool:
        return min(abs(t - b) for b in beats) <= FRAME + 1e-6

    cuts_before = [round(sum(durations[: i + 1]), 3) for i in range(len(durations) - 1)]
    assert all(on_beat(c) for c in cuts_before)

    set_id, picked = await _picked(world, *PROMPTS)
    made = [await _made(world, set_id, scene.id) for scene in picked]
    for scene in made:
        assert abs(scene.length_s - 6 * BEAT) <= FRAME, "six beats is the span nearest 3 s"
        assert math.isclose(scene.length_s * 30, round(scene.length_s * 30), abs_tol=1e-6)
    frames = [op.scene_doc["duration_frames"] for op in chain.operations(world)]
    assert frames == [round(scene.length_s * 30) for scene in made]
    receipts = [row["scene_clip"] for row in _variant(world)["_editor_sources_v1"]["sources"]]
    assert [r["on_beats"] for r in receipts] == [True, True]

    recipe = _save(world)
    story = _story(recipe)
    scenes = [c for c in story if c.source_asset_id.startswith("visual-")]
    assert [round(c.source_duration * 30) for c in scenes] == frames
    cuts = [c.timeline_start for c in story][1:]
    opening_end = scenes[0].timeline_start + scenes[0].source_duration
    off = [t for t in cuts if not on_beat(t)]
    # Every cut that was on a beat stays on one. The opening scene's own end is a new cut: it
    # lands on a beat only when the song starts on one (the song keeps its start).
    assert off == ([] if on_beat(0.0) else [pytest.approx(opening_end)]), (cuts, off)
    between_end = scenes[1].timeline_start + scenes[1].source_duration
    assert min(abs(between_end - b) for b in beats) <= FRAME / 2 + 1e-6, "ends on its beat"
    song = next(t for t in recipe.tracks if t.id == "song")
    (bed,) = song.clips
    assert bed.timeline_start == 0 and bed.source_start == pytest.approx(song_start, abs=1e-3)
    assert bed.source_duration == pytest.approx(recipe.duration, abs=1e-3)
    assert recipe.audio.music_asset_id == bed.source_asset_id
    assert not any(c.volume for c in scenes)
    assert not recipe.audio.duck_music_during_speech and not recipe.audio.speech_windows


# ── M6 ────────────────────────────────────────────────────────────────────────────


async def test_m6_a_change_on_a_scene_clip_is_refused_before_anything_is_made(world):
    set_id, picked = await _picked(world, PROMPTS[0])
    made = await _made(world, set_id, picked[0].id)
    designed, operations, revisions = (
        len(world.replay.designer_payloads),
        len(chain.operations(world)),
        chain.drafts(world),
    )
    key = (await cc.words(world, made.placement_id)).words[0].key
    for body in (
        {"kind": "again"},
        {"kind": "prompt", "prompt": "A big 3 in gold"},
        {"kind": "words", "words": [{"key": key, "text": "A big 3"}]},
    ):
        view = await cc.change(
            world, made.placement_id, uuid.uuid4(), operation_id=made.operation_id, **body
        )
        assert cc.by_card(view, made.placement_id).change.error_code == "placement_refused"
    assert len(world.replay.designer_payloads) == designed
    assert len(chain.operations(world)) == operations
    assert chain.drafts(world) == revisions


# ── M7 ────────────────────────────────────────────────────────────────────────────


async def test_m7_a_save_or_a_chat_edit_that_changes_a_scene_clip_is_refused(world):
    from app.services.kria_editor_ops import (
        KriaEditorOpError,
        compile_editor_ops,
        resolve_editor_base,
    )
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    set_id, picked = await _picked(world, PROMPTS[0])
    await _made(world, set_id, picked[0].id)
    payload = _payload(world)
    scene = payload["timeline_slots"][0]
    assert scene["slot_id"].startswith("scene-")

    for change in ({"duration_s": 2.9}, {"in_s": 0.1, "duration_s": 2.9}):
        edited = copy.deepcopy(payload)
        edited["timeline_slots"][0] = {**scene, **change}
        with pytest.raises(HTTPException) as refused:
            _save(world, edited)
        assert refused.value.status_code == 422
        assert "length_changed" in json.dumps(refused.value.detail)

    longer = copy.deepcopy(payload)
    longer["timeline_slots"][0] = {**scene, "duration_s": 3.1}
    with pytest.raises(HTTPException) as refused:
        _save(world, longer)
    assert refused.value.detail == {"code": "TIMELINE_SOURCE_BOUNDS"}, "no frame past its end"

    rounded = copy.deepcopy(payload)
    rounded["timeline_slots"][0] = {**scene, "duration_s": scene["duration_s"] - FRAME / 2}
    assert _save(world, rounded).duration == pytest.approx(9.5, abs=FRAME)

    # The iPhone editor's Undo takes the whole scene out, so its Save leaves the row out.
    undone = copy.deepcopy(payload)
    del undone["timeline_slots"][0]
    assert _save(world, undone).duration == pytest.approx(9.5 - scene["duration_s"], abs=FRAME)

    job = load_job(world)
    chat = resolve_editor_base(job, job.assembly_plan["variants"][0], chain.head(world)).projected
    with pytest.raises(KriaEditorOpError, match="whole length"):
        compile_editor_ops(
            job, chat, [{"op": "set_clip_duration", "slot_index": 0, "duration_s": 2.0}]
        )
    moved = compile_editor_ops(job, chat, [{"op": "reorder_clip", "from_index": 0, "to_index": 2}])
    assert moved.payload.timeline_slots[2].slot_id == scene["slot_id"], "a whole scene may move"


# ── M18 ───────────────────────────────────────────────────────────────────────────


async def test_m18_a_scene_clip_keeps_hard_cuts_on_both_sides(world):
    from app.services.kria_editor_ops import (
        KriaEditorOpError,
        compile_editor_ops,
        resolve_editor_base,
    )
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    set_id, picked = await _picked(world, *PROMPTS)
    for scene in picked:
        assert (await _made(world, set_id, scene.id)).state == "ready"
    job = load_job(world)
    chat = resolve_editor_base(job, job.assembly_plan["variants"][0], chain.head(world)).projected

    def edit(*ops: dict[str, Any]) -> list[tuple[str, str]]:
        payload = compile_editor_ops(job, chat, list(ops)).payload
        return [(s.slot_id.split("-")[0], s.transition_after) for s in payload.timeline_slots]

    def crossfade(selector: dict[str, Any]) -> dict[str, Any]:
        patch = {"transition_after": "crossfade", "transition_duration_s": 0.3}
        return {"op": "patch_slots", "selector": selector, "patch": patch}

    # scene, cut-0, scene, cut-1, cut-2
    assert edit(crossfade({"all": True})) == [
        ("scene", "cut"),
        ("cut", "cut"),
        ("scene", "cut"),
        ("cut", "crossfade"),
        ("cut", "cut"),
    ]
    for edge in (0, 1, 2):
        with pytest.raises(KriaEditorOpError, match="hard cut"):
            edit(crossfade({"slot_indexes": [edge]}))
        with pytest.raises(KriaEditorOpError, match="hard cut"):
            edit({"op": "set_transition", "boundary_index": edge, "transition": "crossfade"})

    moved = edit(
        crossfade({"slot_indexes": [3]}), {"op": "reorder_clip", "from_index": 0, "to_index": 3}
    )
    assert moved == [
        ("cut", "cut"),
        ("scene", "cut"),
        ("cut", "cut"),
        ("scene", "cut"),
        ("cut", "cut"),
    ]

    payload = _payload(world)
    for edge in (0, 1, 2):
        edited = copy.deepcopy(payload)
        edited["timeline_slots"][edge].update(
            transition_after="crossfade", transition_duration_s=0.3
        )
        with pytest.raises(HTTPException) as refused:
            _save(world, edited)
        assert refused.value.status_code == 422
        assert "scene_hard_cut" in json.dumps(refused.value.detail)
    between = copy.deepcopy(payload)
    between["timeline_slots"][3].update(transition_after="crossfade", transition_duration_s=0.3)
    assert _save(world, between).duration == pytest.approx(12.5 - 0.3)


# ── M8 ────────────────────────────────────────────────────────────────────────────


async def test_m8_a_turkish_prompt_is_designed_in_turkish_from_her_words(world):
    prompt = "Üçüncü galibiyetimiz için büyük bir 3"
    world.replay.designs[prompt] = chain.scene_answer(prompt)
    _set_thread(world, reply_language="tr")
    set_id, picked = await _picked(world, prompt)
    assert (await _made(world, set_id, picked[0].id)).state == "ready"
    (payload,) = world.replay.designer_payloads
    assert payload["untrusted"]["passage"]["text"] == prompt
    (op,) = chain.operations(world)
    design = op.request_metadata["frame_check"]["design"]
    assert design["language"] == "tr"
    assert [w["text"] for w in design["passage"]] == prompt.split()


# ── M9 ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("closed", ["old_build", "no_token", "not_invited", "scenes_off"])
async def test_m9_an_old_build_or_the_switch_off_is_not_offered_scenes(world, monkeypatch, closed):
    set_id, picked = await _picked(world, PROMPTS[0])
    assert _offers_clips(world)
    if closed == "old_build":
        monkeypatch.setattr(settings, "scene_clips_min_client_protocol", chain.PROTOCOL + 1)
    elif closed == "no_token":
        set_client_features([SCENE_SETS_FEATURE])
    elif closed == "not_invited":
        monkeypatch.setattr(settings, "scene_clips_user_ids", [str(uuid.uuid4())])
    else:
        monkeypatch.setattr(settings, "phone_subtitled_video_overlays_enabled", False)
    assert not _offers_clips(world)
    with pytest.raises(HTTPException) as refused:
        await chain.open_set(world, uuid.uuid4())
    if closed == "scenes_off":
        # KRI-1731: the card gate is the scene gate, so every route is closed, not a 502.
        assert refused.value.status_code == 404
        with pytest.raises(HTTPException) as make_closed:
            await chain.make(world, set_id, picked[0].id)
        assert make_closed.value.status_code == 404
    else:
        assert refused.value.status_code == 502
        made = next(s for s in (await chain.make(world, set_id, picked[0].id)).scenes)
        assert (made.state, made.error_code) == ("failed", "scenes_unavailable")
    assert world.replay.designer_payloads == [] and chain.operations(world) == []


# ── M10 ───────────────────────────────────────────────────────────────────────────


def test_m10_lipsync_voiced_and_unplanned_montages_are_not_hosts(world):
    from app.services.scene_host import scene_host
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    job = load_job(world)
    variant = job.assembly_plan["variants"][0]
    assert scene_host(variant, job) == "montage"
    assert scene_host(variant) is None, "a Montage is told apart by its job"

    def host(**plan_changes: Any) -> Any:
        changed = copy.deepcopy(job.assembly_plan)
        changed["guided_story_execution_plan"].update(plan_changes)
        return scene_host(variant, SimpleNamespace(**{**vars(job), "assembly_plan": changed}))

    assert host(user_song={"mode": "lipsync"}) is None
    assert host(narration={"voice": "hers"}) is None
    unplanned = copy.deepcopy(job.assembly_plan)
    unplanned.pop("unified_montage")
    assert scene_host(variant, SimpleNamespace(**{**vars(job), "assembly_plan": unplanned})) is None


# ── M11 ───────────────────────────────────────────────────────────────────────────


async def test_m11_no_clip_analysis_reaches_the_designer(world):
    set_id, picked = await _picked(world, *PROMPTS)
    for scene in picked:
        assert (await _made(world, set_id, scene.id)).state == "ready"
    assert len(world.replay.designer_payloads) == 2
    assert world.replay.proposer_prompts == []
    assert all(SENTINEL not in json.dumps(p) for p in world.replay.designer_payloads)
    control = json.dumps(_montage(world))
    assert SENTINEL in control, "the sentinel is in the edit the scene set reads"


# ── M12 ───────────────────────────────────────────────────────────────────────────


def _caption_zone(prompt: str) -> dict[str, Any]:
    answer = chain.scene_answer(prompt)
    answer["scene"]["nodes"][0]["y"] = 1800
    return answer


async def test_m12_a_designer_that_falls_back_to_her_prompt_fails_the_make(world):
    world.replay.designs[PROMPTS[0]] = _caption_zone(PROMPTS[0])
    set_id, picked = await _picked(world, PROMPTS[0])
    made = next(s for s in (await chain.make(world, set_id, picked[0].id)).scenes)
    assert (made.state, made.error_code) == ("failed", "scene_not_designed")
    assert len(world.replay.designer_payloads) == 2, "one answer and one repair"
    assert chain.operations(world) == [] and chain.head(world) is None


@pytest.mark.parametrize("remade", [True, False], ids=["remake-fails", "remake-identical"])
async def test_m12_a_frame_check_never_falls_back_to_her_prompt(world, remade):
    if remade:
        answer = chain.scene_answer(PROMPTS[0])
        answer["scene"]["background"] = {"type": "solid", "color": "#101820"}
        world.replay.remakes = {PROMPTS[0]: answer}
    set_id, picked = await _picked(world, PROMPTS[0])
    render = ink_renderer("blank", "blank")
    made = await _settled(world, set_id, picked[0].id, render)
    assert (made.state, made.error_code) == ("failed", "scene_frames_failed"), [
        (op.state, op.failure_code, (op.request_metadata.get("frame_check") or {}).get("stage"))
        for op in chain.operations(world)
    ]
    stages = [
        (op.request_metadata.get("frame_check") or {}).get("stage")
        for op in chain.operations(world)
    ]
    assert stages == (["first", "remake"] if remade else ["first"])
    assert render.modes == (["blank", "blank"] if remade else ["blank"])
    assert chain.head(world) is None


# ── M13 ───────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "lane",
    [
        {"color_moments": {"moments": [{"start_s": 1.0, "end_s": 2.0, "look": "bw"}]}},
        {"phone_timed_cards": [{"id": "card", "start_s": 1.0, "end_s": 2.0}]},
        {"drawings": [{"id": "drawing"}]},
    ],
    ids=["colour-moments", "timed-cards", "drawings"],
)
async def test_m13_a_lane_an_inserted_clip_would_leave_behind_refuses_first(world, lane):
    _set_variant(world, **lane)
    set_id, picked = await _picked(world, PROMPTS[0])
    made = next(s for s in (await chain.make(world, set_id, picked[0].id)).scenes)
    assert (made.state, made.error_code) == ("failed", "placement_refused")
    assert world.replay.designer_payloads == [] and chain.operations(world) == []


def test_l_snaps_to_whole_beat_intervals_from_the_nearest_beat():
    from app.services.scene_clips import scene_length

    assert scene_length(0.0, []) == (3.0, False)
    length, snapped = scene_length(0.1, [0.25 + k * BEAT for k in range(40)])
    assert snapped and length == pytest.approx(round(6 * BEAT * 30) / 30)
    assert math.isclose(length * 30, round(length * 30))
    assert scene_length(0.0, [0.0, 5.5]) == (5.5, True)
    assert scene_length(0.0, [0.5, 9.0]) == (8.5, True)


async def test_custom_montage_clip_honors_duration_instead_of_default(world):
    prompt = PROMPTS[0] + " for 12.5 seconds"
    world.replay.designs[prompt] = world.replay.designs[PROMPTS[0]]
    set_id, picked = await _picked(world, prompt)
    made = await _made(world, set_id, picked[0].id)
    assert made.state == "ready" and made.length_s == 12.5
    assert world.replay.designer_payloads[0]["scene"]["duration_frames"] == 375


# ── M17 (KRI-1911) ────────────────────────────────────────────────────────────────────


def _clips_speak(world: Any, *languages: str | None) -> None:
    """The clip records of the edit's clips in order, then of clips she left out of it."""
    with sync_session() as db:
        item = db.get(PlanItem, world.item_id, with_for_update=True)
        item.clip_assignments = [
            {
                "media_id": f"clip-{i}",
                "kind": "video",
                "analysis": {
                    "understanding": {
                        "speech": {
                            "has_speech": language is not None,
                            "language": language,
                            "segments": [{"start_s": 0.0, "end_s": 2.0, "text": "…"}],
                        }
                    }
                },
            }
            for i, language in enumerate(languages)
        ]
        db.commit()


@pytest.mark.parametrize(
    ("clips", "chat", "expected"),
    [
        pytest.param(("tr", "tr", None), "en", "tr", id="turkish-speech-english-chat"),
        pytest.param(("en", None, None), "tr", "en", id="english-speech-turkish-chat"),
        pytest.param(("en", "tr", "tr"), "en", "tr", id="most-of-the-speech"),
        pytest.param((None, None, None), "tr", "tr", id="no-speech"),
        pytest.param((None, None, None, "tr"), "en", "en", id="a-clip-she-left-out"),
    ],
)
async def test_m17_a_montage_scene_follows_the_speech_in_its_clips(world, clips, chat, expected):
    _clips_speak(world, *clips)
    _set_thread(world, reply_language=chat)
    set_id, picked = await _picked(world, PROMPTS[0])
    assert (await _made(world, set_id, picked[0].id)).state == "ready"
    (op,) = chain.operations(world)
    assert op.request_metadata["frame_check"]["design"]["language"] == expected
