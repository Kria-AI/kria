"""Scenes planned with the first video, on real Postgres (KRI-1716).

A creator asks for a Talking video and names one scene in her request. The draft turn leaves its
render approval waiting (seeded as that turn's commit leaves it). From there each step is the real
code: the planned open (one proposer call), the scene set routes, the proposer and designer agents
with the provider replayed, the scene operation and its render task (the KRI-1706 FFmpeg
stand-in), the real dispatch, and the real Talking worker. The worker runs on its harness job, as
in the KRI-1660 test, because it reads footage this test does not have: its transcript, footage
binding and face sampling are replaced, and it reads the planned scenes of the dispatched job on
Postgres. ``tests/kria/test_scene_planned_postgres.py`` and
``scripts/kria/score_kri1716_scene_planned.py`` (``make kria-replay FIXTURE=kri1716_scene_planned``)
drive it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import func, select

import app.routes.scene_sets as routes
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.kria import scene_backend, scene_set
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorAgentApproval,
    CreatorAgentTurn,
    CreatorEditDraft,
    GeneratedMediaOperation,
    Job,
    PlanItem,
    PlanItemAsset,
    User,
)
from app.services import generated_scenes
from app.services.client_protocol import SCENE_SETS_FEATURE, set_client_features
from app.services.scene_set_backend import SceneSetBackend
from app.tasks.scene_render import run_scene_render
from tests.kria.scene_set_chain import Replay, cite, scene_answer
from tests.services.scene_harness import enable_scenes, ink_renderer, install_bucket

PROTOCOL = settings.scene_set_min_client_protocol
FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "kria_replay" / "kri1716_scene_planned"
FIXTURE: dict[str, Any] = json.loads((FIXTURE_PATH / "fixture.json").read_text())
TAKE_S: float = FIXTURE["take"]["take_s"]
MEDIA_ID = "analysis-proxy-ios-take.mp4"


def _flags(monkeypatch, user_id: uuid.UUID) -> None:  # noqa: ANN001
    for key, value in {
        "phone_rendering_enabled": True,
        "phone_render_user_ids": [],
        "phone_subtitled_rendering_enabled": True,
        "subtitled_archetype_enabled": True,
        "kria_runtime_v2_phone_enabled": True,
        "kria_runtime_v2_phone_user_ids": [],
        "speech_cleanup_mode": "opt_in",
        "guided_edit_capability_enabled": True,
        "phone_subtitled_editor_lanes_enabled": True,
        "sound_effects_enabled": True,
        "kria_suggestion_generated_overlay_enabled": False,
    }.items():
        monkeypatch.setattr(settings, key, value)
    enable_scenes(monkeypatch, user_id)
    from app.services.phone_rollout import PHONE_SUBTITLED_EDITOR_FEATURES

    # The editor a placed scene lives in: a scene the first video took is found there after it.
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted({*settings.phone_render_verified_features, *PHONE_SUBTITLED_EDITOR_FEATURES}),
    )


def segments(sentences: list[list]) -> list[dict[str, Any]]:
    return [{"start_s": a, "end_s": b, "text": text} for a, b, text in sentences]


def whisper_words(sentences: list[list] = FIXTURE["take"]["whisper"]) -> list[Any]:  # noqa: B006
    """The worker's own words: each word evenly inside its spoken line."""
    from app.pipeline.transcribe import Word

    out = []
    for start, end, text in sentences:
        parts = text.split()
        step = (end - start) / len(parts)
        out += [
            Word(
                text=part,
                start_s=round(start + i * step, 3),
                end_s=round(start + (i + 1) * step, 3),
                confidence=1.0,
            )
            for i, part in enumerate(parts)
        ]
    return out


@dataclass
class World:
    user_id: uuid.UUID
    thread_id: uuid.UUID
    item_id: uuid.UUID
    replay: Replay


def _strategy() -> dict[str, Any]:
    from app.agents._schemas.creator_agent import CreativeStrategy

    return CreativeStrategy(
        direction="native",
        edit_format="subtitled",
        audio_strategy="original_audio",
        pacing="balanced",
        rationale="Her take with captions.",
        selected_media_ids=[MEDIA_ID],
    ).model_dump(mode="json", exclude_none=True)


def seed(
    monkeypatch,  # noqa: ANN001
    *,
    request: str = FIXTURE["request"],
    understanding: list[list] = FIXTURE["take"]["understanding"],  # noqa: B006
    features: tuple[str, ...] = (SCENE_SETS_FEATURE,),
    protocol: int | None = PROTOCOL,
    approval: bool = True,
    message: bool = True,
) -> World:
    """A creator's Talking take before its first video, her request, and the draft turn's
    commit: a strategy draft and its render approval waiting on her."""
    from tests.kria.test_runtime_postgres_integration import _seed_runtime_project

    install_bucket(monkeypatch)
    user_id, thread_id, session_id = _seed_runtime_project()
    _flags(monkeypatch, user_id)
    monkeypatch.setattr(generated_scenes, "_enqueue", lambda operation_id: None)
    monkeypatch.setattr(generated_scenes, "enqueue_poster", lambda asset_id: None)
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        item = db.get(PlanItem, thread.active_plan_item_id)
        path = f"users/{user_id}/raw/{MEDIA_ID}"
        item.edit_format = "subtitled"
        item.item_status = "ready"
        item.clip_gcs_paths = [path]
        item.clip_assignments = [
            {
                "media_id": MEDIA_ID,
                "manifest_identity": MEDIA_ID,
                "gcs_path": path,
                "kind": "video",
                "duration_s": TAKE_S,
                "has_audio": True,
                "storage_generation": "1",
                "analysis": {
                    "duration_s": TAKE_S,
                    "width": 320,
                    "height": 568,
                    "understanding": {"speech": {"segments": segments(understanding)}},
                },
                "upload_contract": {
                    "purpose": "analysis_proxy",
                    "proxy": {
                        "original": {
                            "kind": "video",
                            "sha256": "c" * 64,
                            "byte_count": 9_000_000,
                            "duration_s": TAKE_S,
                            "width": 1080,
                            "height": 1920,
                            "has_audio": True,
                        },
                        "duration_s": TAKE_S,
                        "width": 320,
                        "height": 568,
                        "frame_rate": 30.0,
                        "timing_version": 1,
                    },
                },
            }
        ]
        item_id = item.id
        if not message:
            db.commit()
            return _world(monkeypatch, user_id, thread_id, item_id)
        thread.revision += 1
        stamp: dict[str, Any] = {"turn_status": "completed"}
        if protocol is not None:
            stamp["client_protocol"] = protocol
        if features:
            stamp["client_features"] = sorted(features)
        message = CreationThreadEvent(
            thread_id=thread_id,
            sequence=2,
            revision=thread.revision,
            role="user",
            event_type="user_message",
            content=request,
            payload=stamp,
        )
        db.add(message)
        db.flush()
        if approval:
            turn = CreatorAgentTurn(
                thread_id=thread_id,
                session_id=session_id,
                source_event_id=message.id,
                client_event_id=f"turn-{uuid.uuid4()}",
                request_digest=hashlib.sha256(request.encode()).hexdigest(),
                status="awaiting_approval",
            )
            db.add(turn)
            db.flush()
            document = {"kind": "strategy", "edit_format": "subtitled", "strategy": _strategy()}
            draft = CreatorEditDraft(
                creator_id=user_id,
                thread_id=thread_id,
                item_id=item.id,
                variant_key="strategy",
                draft_revision=1,
                snapshot_json=document,
                snapshot_hash=hashlib.sha256(json.dumps(document).encode()).hexdigest(),
            )
            db.add(draft)
            db.flush()
            db.add(
                CreatorAgentApproval(
                    creator_id=user_id,
                    thread_id=thread_id,
                    session_id=session_id,
                    turn_id=turn.id,
                    draft_id=draft.id,
                    draft_revision=1,
                    target_ownership_epoch=0,
                    consequence_summary="Make the video",
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                    status="pending",
                )
            )
        db.commit()
    return _world(monkeypatch, user_id, thread_id, item_id)


def _world(monkeypatch, user_id, thread_id, item_id) -> World:  # noqa: ANN001
    set_client_features(SCENE_SETS_FEATURE)
    replay = Replay()
    replay.ideas = FIXTURE["proposer_answer"]
    replay.designs = {
        prompt: scene_answer(*spec["lines"], facts=[cite(*fact) for fact in spec["facts"]])
        for prompt, spec in FIXTURE["designer_answers"].items()
    }
    scene_backend.register_backend(SceneSetBackend(client=replay))
    return World(user_id, thread_id, item_id, replay)


# -- the chat ----------------------------------------------------------------------------------


async def call(world: World, handler: Any, *args: Any) -> Any:
    async with AsyncSessionLocal() as db:
        user = await db.get(User, world.user_id)
        return await handler(
            str(world.thread_id), *args, user, db, native_client=True, client_protocol=PROTOCOL
        )


async def pick(world: World, set_id: uuid.UUID, picks=(), own=()) -> Any:  # noqa: ANN001
    body = routes.ScenePickBody(
        picks=[routes.scene_set.ScenePick(scene_id=i, prompt=p) for i, p in picks], own=list(own)
    )
    return await call(world, routes.pick_scenes, set_id, body)


async def make(world: World, set_id: uuid.UUID, scene_id: str | uuid.UUID) -> Any:
    return await call(world, routes.make_scene, set_id, uuid.UUID(str(scene_id)))


async def undo(world: World, set_id: uuid.UUID, scene_id: str | uuid.UUID) -> Any:
    return await call(world, routes.undo_scene, set_id, uuid.UUID(str(scene_id)))


def set_ids(world: World) -> dict[str, uuid.UUID]:
    return {p: scene_set.planned_set_id(world.thread_id, p) for p in ("named", "ideas")}


def scene_events(world: World) -> list[dict[str, Any]]:
    with sync_session() as db:
        return [
            dict(row.payload)
            for row in db.scalars(
                select(CreationThreadEvent)
                .where(
                    CreationThreadEvent.thread_id == world.thread_id,
                    CreationThreadEvent.event_type == scene_set.EVENT_TYPE,
                )
                .order_by(CreationThreadEvent.sequence)
            )
        ]


def newest(world: World) -> dict[str, dict[str, Any]]:
    """Each set as the creator last saw it."""
    out: dict[str, dict[str, Any]] = {}
    for payload in scene_events(world):
        out[payload["set_id"]] = payload
    return out


def operations(world: World) -> list[GeneratedMediaOperation]:
    with sync_session() as db:
        rows = db.scalars(
            select(GeneratedMediaOperation)
            .where(GeneratedMediaOperation.plan_item_id == world.item_id)
            .order_by(GeneratedMediaOperation.created_at)
        ).all()
        for row in rows:
            db.expunge(row)
        return list(rows)


def render_pending(world: World) -> list[str]:
    return [
        run_scene_render(op.id, render=ink_renderer())
        for op in operations(world)
        if op.state == "pending"
    ]


def drafts(world: World) -> int:
    with sync_session() as db:
        return int(
            db.scalar(
                select(func.count())
                .select_from(CreatorEditDraft)
                .where(
                    CreatorEditDraft.item_id == world.item_id,
                    CreatorEditDraft.variant_key != "strategy",
                )
            )
        )


# -- approve, dispatch, render -----------------------------------------------------------------


def dispatch(world: World) -> uuid.UUID:
    """Her approval's dispatch: the real job factory on Postgres (the KRI-1660 test's seams)."""
    from app.kria.brief import CreativeBrief
    from app.kria.brief_binding import BriefBinding, snapshot_media
    from app.tasks.content_plan_build import dispatch_item_render_for

    with sync_session() as db:
        row = db.get(PlanItem, world.item_id)
        item = type("Item", (), {})()
        item.clip_gcs_paths = list(row.clip_gcs_paths)
        item.clip_assignments = list(row.clip_assignments)
    binding = BriefBinding.create(
        world.thread_id,
        CreativeBrief(version=1),
        latest_message=FIXTURE["request"],
        full_creator_request=FIXTURE["request"],
        media_snapshot=snapshot_media(item),
    ).model_dump(mode="json")
    with ExitStack() as stack:
        for target, value in (
            ("app.services.smart_captions.resolve_smart_captions_context_sync", None),
            ("app.services.edit_proposals.validate_approved_proposal_media_sync", (None, None)),
        ):
            stack.enter_context(patch(target, return_value=value))
        stack.enter_context(patch("app.services.job_dispatch.enqueue_orchestrator_sync"))
        result = dispatch_item_render_for(
            str(world.item_id),
            None,
            bypass_guided_edit_gate=True,
            allow_phone_unapproved_montage=True,
            phone_speech_cleanup_unattended=True,
            creator_strategy=_strategy(),
            creator_request=binding["creator_request"],
            creator_brief_binding=binding,
            creator_client_protocol=PROTOCOL,
        )
    assert result.outcome == "dispatched", result
    with sync_session() as db:
        approval = db.scalar(
            select(CreatorAgentApproval).where(CreatorAgentApproval.thread_id == world.thread_id)
        )
        approval.status = "approved"
        turn = db.get(CreatorAgentTurn, approval.turn_id)
        turn.status = "observing"
        db.commit()
    return uuid.UUID(str(result.job_id))


def _bind(_open, *, job_id, pins, measure_text=False):  # noqa: ANN001, ANN202, ARG001
    """Footage binding: the bytes the pins name, as `bind_phone_visual_assets` returns them."""
    from app.services.phone_sources import PhoneVisualBinding

    return tuple(
        PhoneVisualBinding(
            media_id=media_id,
            gcs_path=path,
            generation=generation,
            sha256="a" * 64,
            byte_count=100,
            kind=kind,
            **(
                {"duration_s": 3.0, "width": 1080, "height": 1920, "orientation_degrees": 0}
                if kind == "video"
                else {}
            ),
        )
        for media_id, (kind, path, generation) in pins.items()
    )


def render_first_video(
    world: World,
    job_id: uuid.UUID,
    whisper: list[list] = FIXTURE["take"]["whisper"],  # noqa: B006
    before: Any = None,
) -> Any:
    """The real Talking worker on its harness job, reading the dispatched job's planned scenes
    and the scenes it keeps from the last version (KRI-1864). ``before(mp)`` sets one more stub.
    Its transport stubs (probe, transcript, binding) are undone after it, so a scene rendered
    later is probed for real. ``whisper`` is what the worker hears, line by line."""
    import pytest

    import app.services.phone_overlay_grounding as ogm
    import app.services.phone_visuals as phone_visuals_mod
    import app.services.pipeline_trace as pt
    from app.services import carried_scenes, planned_scenes
    from app.tasks import generative_build as gb
    from tests.tasks.test_phone_subtitled_narrated_dispatch import _setup_subtitled

    real = planned_scenes.ready_for_job
    real_pool = ogm._load_ready_pool_assets
    real_place = carried_scenes.place
    dispatched = str(job_id)
    with sync_session() as db:
        carried = (db.get(Job, job_id).all_candidates or {}).get(carried_scenes.FIELD)
    with pytest.MonkeyPatch.context() as mp:
        job, *_ = _setup_subtitled(mp, transcript_words=whisper_words(whisper), duration_s=TAKE_S)
        # The recipe names the job it was made for; a Save on Postgres checks it.
        job.id = job_id
        if carried is not None:
            job.all_candidates[carried_scenes.FIELD] = carried
        _flags(mp, world.user_id)
        mp.setattr(ogm.settings, "gemini_api_key", "", raising=False)
        mp.setattr(ogm, "sample_face_regions", lambda *a, **k: ([], {"attempted": 0}))
        # Her Visuals as the worker reads them: the made scenes are in the pool, so the generic
        # pass must leave them to the planned cards.
        mp.setattr(
            ogm,
            "_load_ready_pool_assets",
            lambda _open, **_: real_pool(sync_session, job_id=dispatched),
        )
        mp.setattr(pt, "record_pipeline_event", lambda *a, **k: None)
        mp.setattr(phone_visuals_mod, "bind_phone_visual_assets", _bind)
        mp.setattr(
            planned_scenes,
            "ready_for_job",
            lambda _open, **_: real(sync_session, job_id=dispatched),
        )
        mp.setattr(
            carried_scenes, "place", lambda _open, *a, **k: real_place(sync_session, *a, **k)
        )
        if before is not None:
            before(mp)
        gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device", job.error_detail
    with sync_session() as db:
        row = db.get(Job, job_id)
        # What the dispatch wrote stays, as in production: the approved contract is in it.
        row.assembly_plan = {**(row.assembly_plan or {}), **copy.deepcopy(job.assembly_plan)}
        row.status = "awaiting_device"
        db.get(PlanItem, world.item_id).current_job_id = job_id
        db.commit()
    return job


def first_video_scenes(job: Any) -> list[dict[str, Any]]:
    """The clips on the pinned recipe's full-screen track, by the Visuals id they play
    (`phone_subtitled_plan` names a bound Visual's asset ``visual-<media id>``)."""
    from app.services.device_render import device_status

    recipe = device_status(job, "subtitled").request.recipe
    track = next((t for t in recipe.tracks if t.id == "subtitled-fullscreen"), None)
    return [
        {
            "asset_id": clip.source_asset_id.removeprefix("visual-"),
            "window": [
                round(clip.timeline_start, 3),
                round(clip.timeline_start + clip.source_duration, 3),
            ],
            "muted": clip.volume == 0,
        }
        for clip in (track.clips if track is not None else ())
    ]


def approved(world: World) -> None:
    """Her approval was decided (the render it starts is not needed here)."""
    with sync_session() as db:
        for row in db.scalars(
            select(CreatorAgentApproval).where(CreatorAgentApproval.thread_id == world.thread_id)
        ):
            row.status = "approved"
        db.commit()


def creator_says(world: World, text: str) -> None:
    _append(world, role="user", event_type="user_message", content=text, payload={})


def _append(world: World, *, role: str, event_type: str, content: str, payload: dict) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        sequence = db.scalar(
            select(func.max(CreationThreadEvent.sequence)).where(
                CreationThreadEvent.thread_id == world.thread_id
            )
        )
        thread.revision += 1
        db.add(
            CreationThreadEvent(
                thread_id=world.thread_id,
                sequence=sequence + 1,
                revision=thread.revision,
                role=role,
                event_type=event_type,
                content=content,
                payload=payload,
            )
        )
        db.commit()


def video_made(world: World, generation: str) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        sequence = db.scalar(
            select(func.max(CreationThreadEvent.sequence)).where(
                CreationThreadEvent.thread_id == world.thread_id
            )
        )
        thread.revision += 1
        db.add(
            CreationThreadEvent(
                thread_id=world.thread_id,
                sequence=sequence + 1,
                revision=thread.revision,
                role="assistant",
                event_type="assistant_review",
                content="Your video is ready.",
                payload={"turn_value": "review", "render_generation_id": generation},
            )
        )
        turn = db.scalar(
            select(CreatorAgentTurn).where(CreatorAgentTurn.thread_id == world.thread_id)
        )
        if turn is not None:
            turn.status = "completed"
        db.commit()


def scene_assets(world: World) -> dict[str, str]:
    """Each made scene's Visuals id, by its prompt."""
    with sync_session() as db:
        out = {}
        for op in operations(world):
            if op.asset_id is not None and db.get(PlanItemAsset, op.asset_id) is not None:
                out[op.request_metadata.get("prompt")] = str(op.asset_id)
        return out


async def _try_again_after_video(world: World, row: dict[str, Any], check: Any) -> None:
    """KRI-1713, the 2026-12-05 report: Try again on a scene the first video placed failed
    ``passage_gone`` before anything was designed."""
    from tests.kria import scene_change_chain as cc

    card = row["placement_id"]
    asked = len(world.replay.designer_payloads)
    view = await cc.changed(
        world, card, uuid.uuid4(), kind="again", operation_id=row["operation_id"]
    )
    change = cc.by_card(view, card).change
    payloads = world.replay.designer_payloads[asked:]
    passage = payloads[0]["untrusted"]["passage"]["text"] if payloads else None
    check(
        "Try again on a scene the first video placed designs for her words under its card",
        change.state == "ready" and bool(passage) and row["quote"].startswith(passage.rstrip(".")),
        {"change": change.model_dump(mode="json"), "passage": passage, "quote": row["quote"]},
    )


# -- the ticket's done-when --------------------------------------------------------------------


async def run_done_when(world: World) -> dict[str, Any]:
    from app.services.scene_set_open import open_planned_set, open_server_set

    expect = FIXTURE["expect"]
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, evidence: Any) -> None:
        checks.append({"check": name, "ok": bool(ok), "evidence": evidence})

    outcome = open_planned_set(world.thread_id)
    check("Kria offers scenes beside the waiting approval", outcome == "opened", outcome)
    ids = set_ids(world)
    sets = newest(world)
    named, ideas = sets.get(str(ids["named"])), sets.get(str(ids["ideas"]))
    asks = [s for s in sets.values() if s["phase"] == "ideas"]
    check(
        "one ask, and the scene her request named is already picked",
        len(asks) == 1
        and named is not None
        and named["phase"] == "making"
        and [r["title"] for r in named["scenes"]] == expect["named"]
        and ideas is not None
        and [r["title"] for r in ideas["scenes"]] == expect["offered"]
        and ideas["max_scenes"] == expect["ask_cap"],
        {
            key: (s["phase"], [r["title"] for r in s["scenes"]], s["max_scenes"])
            for key, s in sets.items()
        },
    )
    spent = {
        "proposer_calls": len(world.replay.proposer_prompts),
        "designer_calls": len(world.replay.designer_payloads),
        "operations": len(operations(world)),
    }
    check(
        "nothing designed or rendered before the pick",
        spent == {"proposer_calls": 1, "designer_calls": 0, "operations": 0},
        spent,
    )
    check(
        "her request reached the proposer",
        FIXTURE["request"].split(". ")[1] in world.replay.proposer_prompts[0],
        "request quoted in the proposer prompt",
    )

    asked = named["scenes"][0]
    view = await make(world, ids["named"], asked["id"])
    check(
        "the named scene is made without a pick and waits for the video",
        next(s for s in view.scenes if s.id == asked["id"]).state == "making",
        [s.state for s in view.scenes],
    )
    chosen = next(r for r in ideas["scenes"] if r["title"] == FIXTURE["pick"])
    view = await pick(world, ids["ideas"], picks=[(uuid.UUID(chosen["id"]), None)])
    check(
        "one confirm: one idea picked, the others passed",
        [(s.title, s.state) for s in view.scenes]
        == [(t, "making" if t == FIXTURE["pick"] else "passed") for t in expect["offered"]],
        [(s.title, s.state) for s in view.scenes],
    )
    # The phone that reported the bug makes one scene of a set at a time and asks only about the
    # first until it is no longer `making`: the next scene starts from those answers.
    rendered = render_pending(world)
    view = await make(world, ids["named"], asked["id"])
    first = next(s for s in view.scenes if s.id == asked["id"])
    check(
        "a scene made before the video says it waits for the video",
        first.state == "making" and first.waits_for_video and first.frames is not None,
        {"state": first.state, "waits_for_video": first.waits_for_video, "frames": first.frames},
    )
    rendered += render_pending(world)
    await make(world, ids["named"], asked["id"])
    designed = world.replay.designed_prompts()
    check("each scene designed once", designed == expect["designed_prompts"], designed)
    check("both scenes rendered into Visuals", rendered == ["ready", "ready"], rendered)
    sets = newest(world)
    waiting = [
        (r["title"], r["state"], r["waits_for_video"])
        for key in (ids["named"], ids["ideas"])
        for r in sets[str(key)]["scenes"]
        if r["state"] != "passed"
    ]
    check(
        "asking only about the first scene made the picked one too, and both wait for the video",
        waiting == [(t, "making", True) for t in (*expect["named"], FIXTURE["pick"])],
        waiting,
    )
    check("no draft written before the video", drafts(world) == 0, drafts(world))

    job_id = dispatch(world)
    job = render_first_video(world, job_id)
    assets = scene_assets(world)
    played = first_video_scenes(job)
    scene_ids = set(assets.values())
    by_asset = {p["asset_id"]: p["window"] for p in played}
    check(
        "the first video carries both scenes once each, full screen and muted",
        sorted(p["asset_id"] for p in played if p["asset_id"] in scene_ids) == sorted(scene_ids)
        and all(p["muted"] for p in played if p["asset_id"] in scene_ids),
        played,
    )
    rendered = {prompt: by_asset.get(asset) for prompt, asset in assets.items()}
    check(
        "each scene starts where the real words say its own quote",
        rendered == expect["first_video_windows"],
        {"rendered": rendered, "estimate_before_render": expect["estimate_windows"]},
    )
    variant = job.assembly_plan["variants"][0]
    receipt = (variant.get("phone_lane_receipt") or {}).get("scenes") or {}
    check(
        "the render's receipt names both scenes as placed and re-found",
        len(receipt.get("placed") or []) == 2
        and all(r["regrounded"] for r in receipt["placed"])
        and not receipt.get("left_out"),
        receipt,
    )

    before = drafts(world)
    video_made(world, str(variant.get("render_generation_id")))
    outcome = open_server_set(world.thread_id)
    sets = newest(world)
    rows = [r for key in (ids["named"], ids["ideas"]) for r in sets[str(key)]["scenes"]]
    made = [r for r in rows if r["state"] == "ready"]
    cards = {r["card_id"] for r in receipt.get("placed") or []}
    check(
        "after the video both rows show the scene in the video, with no new draft",
        outcome == "planned"
        and len(made) == 2
        and {r["placement_id"] for r in made} == cards
        and drafts(world) == before,
        {"outcome": outcome, "rows": [(r["title"], r["state"], r["placement_id"]) for r in rows]},
    )
    lengths = {
        r["title"]: (
            round(r["length_s"], 3),
            round(
                (by_asset[assets[r["prompt"]]][1] - by_asset[assets[r["prompt"]]][0]),
                3,
            ),
        )
        for r in made
    }
    check(
        "a row is as long as its scene plays in the video, not the sliver before its own card",
        len(made) == 2 and all(abs(row - video) < 0.05 for row, video in lengths.values()),
        lengths,
    )
    check(
        "no second set is offered for the first video",
        len(sets) == 2,
        sorted(sets),
    )
    await _try_again_after_video(
        world, next(r for r in made if r["title"] in expect["named"]), check
    )
    return {
        "fixture_id": FIXTURE["fixture_id"],
        "verdict": "VERIFIED" if all(c["ok"] for c in checks) else "NOT VERIFIED",
        "checks": checks,
        "first_video_scenes": played,
        "operations": [
            {"id": str(op.id), "state": op.state, "prompt": op.request_metadata.get("prompt")}
            for op in operations(world)
        ],
    }
