"""Generated scenes in the chat on real Postgres, with the real scene backend (KRI-1723).

A phone Talking edit, the real routes, the real proposer and designer behind a replayed provider,
the real scene operation and render task (only the renderer is an FFmpeg stand-in, as in the
KRI-1706 tests) and the real draft. ``tests/routes/test_scene_set_backend.py`` and
``scripts/kria/score_kri1723_scene_set.py`` (``make kria-replay FIXTURE=kri1723_scene_set``)
drive it.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

import app.routes.scene_sets as routes
from app.agents._runtime import ModelClient, ModelInvocation
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.kria import scene_backend
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreatorEditDraft,
    GeneratedMediaOperation,
    Job,
    PlanItem,
    User,
)
from app.services import generated_scenes
from app.services.client_protocol import SCENE_SETS_FEATURE, set_client_features
from app.services.phone_sources import PHONE_SOURCES_FIELD, PHONE_VISUALS_FIELD
from app.services.scene_set_backend import SceneSetBackend
from app.tasks.scene_render import run_scene_render
from tests.services.scene_harness import enable_scenes, ink_renderer, install_bucket

PROTOCOL = settings.scene_set_min_client_protocol
GENERATION = "first"
FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "kria_replay" / "kri1723_scene_set"
FIXTURE: dict[str, Any] = json.loads((FIXTURE_PATH / "fixture.json").read_text())
TAKE_S: float = FIXTURE["take"]["take_s"]
# (start_s, end_s, text) of each sentence of the take, on the take clock.
SENTENCES: list[tuple[float, float, str]] = [tuple(s) for s in FIXTURE["take"]["sentences"]]
# A full-screen picture card the edit already has (sentence 6), and one on top of the video in
# the hook, where no scene may go anyway.
FULLSCREEN_CARD: tuple[float, float] = tuple(FIXTURE["take"]["fullscreen_card"])
PIP_CARD: tuple[float, float] = tuple(FIXTURE["take"]["pip_card"])


def words(sentences: list[tuple[float, float, str]] = SENTENCES) -> list[dict[str, Any]]:
    out = []
    for start, end, text in sentences:
        parts = text.split()
        step = (end - start) / len(parts)
        out += [
            {
                "text": part,
                "start_s": round(start + i * step, 3),
                "end_s": round(start + (i + 1) * step, 3),
            }
            for i, part in enumerate(parts)
        ]
    return out


def cues(sentences: list[tuple[float, float, str]] = SENTENCES) -> list[dict[str, Any]]:
    timed = words(sentences)
    out, cursor = [], 0
    for start, end, text in sentences:
        count = len(text.split())
        out.append(
            {"text": text, "start_s": start, "end_s": end, "words": timed[cursor : cursor + count]}
        )
        cursor += count
    return out


# The proposer's answer: four ideas, one per sentence 2-5. The third line invents a figure ("40
# shots") the creator never said: only her own edit of that line may put it on screen.
IDEAS: dict[str, Any] = FIXTURE["proposer_answer"]
EDITED_PROMPT: str = next(p["prompt"] for p in FIXTURE["picks"] if p.get("prompt"))
OWN_PROMPT: str = FIXTURE["own_prompt"]


def scene_answer(*lines: str, facts: list[dict[str, str]] = ()) -> dict[str, Any]:
    nodes = [
        {
            "id": f"line-{i}",
            "type": "text",
            "text": line,
            "font": "Inter",
            "size": 84,
            "color": "#F4EFE6",
            "width": 900,
            "max_lines": 2,
            "x": 540,
            "y": 520 + i * 240,
        }
        for i, line in enumerate(lines)
    ]
    scene = {
        "version": 1,
        "duration_frames": 90,
        "background": {"type": "solid", "color": "#141210"},
        "nodes": nodes,
    }
    return {"scene": scene, "facts": list(facts)}


def cite(shown: str, source: str, quote: str) -> dict[str, str]:
    return {"shown": shown, "source": source, "quote": quote}


DESIGNS: dict[str, dict[str, Any]] = {
    prompt: scene_answer(*spec["lines"], facts=[cite(*fact) for fact in spec["facts"]])
    for prompt, spec in FIXTURE["designer_answers"].items()
}


class Replay(ModelClient):
    """The provider for both paid agents, answering from the tables above and keeping every call.
    ``on_design`` runs inside a designer call (a race or a block)."""

    def __init__(self) -> None:
        self.ideas: dict[str, Any] = IDEAS
        self.designs = dict(DESIGNS)
        # KRI-1732: the answer to a remake after a failed frame check, by prompt; a prompt not
        # here gets its first answer again.
        self.remakes: dict[str, Any] = {}
        self.proposer_prompts: list[str] = []
        self.designer_models: list[str] = []
        self.designer_payloads: list[dict[str, Any]] = []
        self.on_design: Any = None
        self.design_error: BaseException | None = None

    def invoke(self, *, model: str, prompt: str, **_: Any) -> ModelInvocation:
        if '"catalogue"' in prompt:
            payload = json.loads(prompt.partition("Input:\n")[2])
            self.designer_models.append(model)
            self.designer_payloads.append(payload)
            if self.on_design is not None:
                self.on_design(payload)
            if self.design_error is not None:
                raise self.design_error
            prompt_ = payload["untrusted"]["prompt"]
            remake = "repair" in payload and prompt_ in self.remakes
            answer = self.remakes[prompt_] if remake else self.designs[prompt_]
            return ModelInvocation(raw_text=json.dumps(answer))
        self.proposer_prompts.append(prompt)
        return ModelInvocation(raw_text=json.dumps(self.ideas))

    def designed_prompts(self) -> list[str]:
        return [p["untrusted"]["prompt"] for p in self.designer_payloads if "repair" not in p]


@dataclass
class World:
    user_id: uuid.UUID
    thread_id: uuid.UUID
    item_id: uuid.UUID
    job_id: uuid.UUID
    replay: Replay
    rendered: list[uuid.UUID] = field(default_factory=list)


def transcript(sentences: list[tuple[float, float, str]] = SENTENCES) -> list[dict[str, Any]]:
    """The take's own words as the Talking worker stores them (``overlay_transcript``)."""
    return [{**w, "confidence": 1.0} for w in words(sentences)]


def cut_clock(
    sentences: list[tuple[float, float, str]] = SENTENCES,
) -> list[tuple[float, float, str]]:
    """The sentences after a cleanup cut took one second out after the first: the clock the
    caption cues are on. A scene placed from these would land a second early."""
    return [
        (start - (1.0 if i else 0.0), end - (1.0 if i else 0.0), text)
        for i, (start, end, text) in enumerate(sentences)
    ]


def talking_variant(sentences: list[tuple[float, float, str]] = SENTENCES) -> dict[str, Any]:
    return {
        "variant_id": "subtitled",
        "resolved_archetype": "subtitled",
        "render_destination": "device",
        "render_status": "awaiting_device",
        "render_generation_id": GENERATION,
        "duration_s": TAKE_S,
        "caption_cues": cues(cut_clock(sentences)),
        "overlay_transcript": transcript(sentences),
        "voiceover_caption_style": "sentence",
        "video_path": "generative-jobs/talking/output.mp4",
    }


def _pinned_plan(
    job_id: uuid.UUID,
    user_id: uuid.UUID,
    item_id: uuid.UUID,
    keep_segments: list[tuple[float, float]] | None = None,
    sentences: list[tuple[float, float, str]] = SENTENCES,
) -> dict[str, Any]:
    from app.pipeline.phone_subtitled_lanes import PhoneSubtitledLanes
    from app.pipeline.phone_subtitled_plan import compile_phone_subtitled_plan
    from app.services.device_render import make_device_request, pin_device_request
    from tests.pipeline.test_phone_subtitled_plan import _binding, _overlay_card, _photo_visual

    prefix = f"users/{user_id}/plan/{item_id}/pool/"
    photo = _photo_visual(gcs_path=f"{prefix}photo-1.jpg")
    cards = [
        _overlay_card(
            id="card-fullscreen",
            gcs_path=photo.gcs_path,
            start_s=FULLSCREEN_CARD[0],
            end_s=FULLSCREEN_CARD[1],
            display_mode="fullscreen",
        ),
        _overlay_card(
            id="card-pip", gcs_path=photo.gcs_path, start_s=PIP_CARD[0], end_s=PIP_CARD[1]
        ),
    ]
    bindings = (_binding(duration_s=TAKE_S),)
    recipe = compile_phone_subtitled_plan(
        bindings,
        caption_cues=[
            {k: c[k] for k in ("text", "start_s", "end_s")} for c in cues(cut_clock(sentences))
        ],
        visuals=(photo,),
        lanes=PhoneSubtitledLanes(overlays=cards),
        keep_segments=keep_segments,
    )
    job = SimpleNamespace(
        id=job_id,
        user_id=user_id,
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
            PHONE_VISUALS_FIELD: [photo.model_dump(mode="json")],
            "variants": [talking_variant(sentences)],
        },
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id="subtitled", revision=1, recipe=recipe),
        base_generation=GENERATION,
    )
    return job.assembly_plan


def seed(monkeypatch, sentences: list[tuple[float, float, str]] = SENTENCES) -> World:  # noqa: ANN001
    """A creator with a finished phone Talking video, scenes on for her account only. A test may
    give the take its own ``sentences`` (same take length and cards)."""
    from tests.routes.test_phone_subtitled_editor_commit import _enable_subtitled_editor
    from tests.tasks import kria_pinned_suggestion_harness as h

    install_bucket(monkeypatch)
    _enable_subtitled_editor(monkeypatch)
    seeded = h.seed_ready_thread(talking_variant(sentences))
    with sync_session() as db:
        job = db.get(Job, seeded.job_id)
        job.assembly_plan = _pinned_plan(
            seeded.job_id, seeded.user_id, seeded.item_id, sentences=sentences
        )
        job.status = "awaiting_device"
        db.commit()
    monkeypatch.setattr(settings, "kria_suggestion_generated_overlay_enabled", False)
    enable_scenes(monkeypatch, seeded.user_id)
    monkeypatch.setattr(generated_scenes, "_enqueue", lambda operation_id: None)
    monkeypatch.setattr(generated_scenes, "enqueue_poster", lambda asset_id: None)
    set_client_features(SCENE_SETS_FEATURE)
    replay = Replay()
    scene_backend.register_backend(SceneSetBackend(client=replay))
    return World(seeded.user_id, seeded.thread_id, seeded.item_id, seeded.job_id, replay)


def take_record(world: World, language: str | None) -> None:
    """The take's stored clip record with the language heard in it (None: the record has none)."""
    speech = {"has_speech": True, "transcript": "x"}
    if language is not None:
        speech["language"] = language
    with sync_session() as db:
        media_id = db.get(Job, world.job_id).assembly_plan[PHONE_SOURCES_FIELD][0]["media_id"]
        db.get(PlanItem, world.item_id, with_for_update=True).clip_assignments = [
            {
                "media_id": media_id,
                "kind": "video",
                "analysis": {"duration_s": TAKE_S, "understanding": {"speech": speech}},
            }
        ]
        db.commit()


def _append(world: World, *, role: str, event_type: str, content: str, payload: dict) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        sequence = (
            db.scalar(
                select(CreationThreadEvent.sequence)
                .where(CreationThreadEvent.thread_id == world.thread_id)
                .order_by(CreationThreadEvent.sequence.desc())
                .limit(1)
            )
            or 0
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


def pin_cut(
    world: World,
    keep_segments: list[tuple[float, float]],
    sentences: list[tuple[float, float, str]] = SENTENCES,
) -> None:
    """The finished video after a cleanup cut kept only ``keep_segments`` of the take: the pinned
    recipe plays them back to back, so every card on it is on the cut video's clock."""
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        anchors = (job.assembly_plan or {}).get("punchlines")
        plan = _pinned_plan(world.job_id, world.user_id, world.item_id, keep_segments, sentences)
        job.assembly_plan = {**plan, **({"punchlines": anchors} if anchors else {})}
        db.commit()


def video_made(world: World, generation: str = GENERATION) -> None:
    """The finished-video review the server opens a set after."""
    _append(
        world,
        role="assistant",
        event_type="assistant_review",
        content="Your video is ready.",
        payload={"turn_value": "review", "render_generation_id": generation},
    )


def creator_says(world: World, text: str) -> None:
    _append(
        world,
        role="user",
        event_type="user_message",
        content=text,
        payload={"turn_status": "completed"},
    )


async def call(world: World, handler: Any, *args: Any) -> Any:
    async with AsyncSessionLocal() as db:
        user = await db.get(User, world.user_id)
        return await handler(
            str(world.thread_id), *args, user, db, native_client=True, client_protocol=PROTOCOL
        )


async def open_set(world: World, set_id: uuid.UUID, request: str = "") -> Any:
    body = routes.SceneSetOpen(set_id=set_id, request=request)
    return await call(world, routes.open_scene_set, body)


async def pick(world: World, set_id: uuid.UUID, picks=(), own=()) -> Any:  # noqa: ANN001
    body = routes.ScenePickBody(
        picks=[routes.scene_set.ScenePick(scene_id=i, prompt=p) for i, p in picks], own=list(own)
    )
    return await call(world, routes.pick_scenes, set_id, body)


async def make(world: World, set_id: uuid.UUID, scene_id: str | uuid.UUID) -> Any:
    return await call(world, routes.make_scene, set_id, uuid.UUID(str(scene_id)))


async def undo(world: World, set_id: uuid.UUID, scene_id: str | uuid.UUID) -> Any:
    return await call(world, routes.undo_scene, set_id, uuid.UUID(str(scene_id)))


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


def render_pending(world: World, render: Any = None) -> list[str]:
    """Run the real render task for every pending scene (the worker's part). The default
    stand-in draws each scene's texts, so its frame check passes."""
    return [
        run_scene_render(op.id, render=render or ink_renderer())
        for op in operations(world)
        if op.state == "pending"
    ]


def head(world: World) -> CreatorEditDraft | None:
    with sync_session() as db:
        row = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.item_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        if row is not None:
            db.expunge(row)
        return row


def scene_cards(world: World) -> list[dict[str, Any]]:
    """The full-screen video cards in the draft head (scenes are the only video cards here)."""
    draft = head(world)
    payload = ((draft.snapshot_json or {}).get("editor_payload") or {}) if draft else {}
    return [
        card
        for card in payload.get("media_overlays") or []
        if card.get("kind") == "video" and card.get("display_mode") == "fullscreen"
    ]


def drafts(world: World) -> int:
    with sync_session() as db:
        return len(
            db.scalars(
                select(CreatorEditDraft).where(CreatorEditDraft.item_id == world.item_id)
            ).all()
        )


def save_plays(world: World) -> dict[str, Any]:
    """What the phone would play if the creator saved the draft now: the Save the native editor
    posts (the head's cards), through the real commit preparation and the device recipe (the
    KRI-1706 S2 path). Nothing is persisted."""
    from app.services.device_render import device_status
    from tests.e2e_suggestions.test_r9_place_generated_image import commit, load_job

    draft = head(world)
    cards = (draft.snapshot_json or {}).get("editor_payload", {}).get("media_overlays") or []
    job = load_job(world)
    prep = commit(job, world, media_overlays=list(cards))
    track = next(
        t
        for t in device_status(job, "subtitled").request.recipe.tracks
        if t.id == "subtitled-fullscreen"
    )
    scenes = [c for c in track.clips if round(c.timeline_start, 3) in (2.6, 9.8)]
    return {
        "destination": prep["render_destination"],
        "windows": sorted(
            [round(c.timeline_start, 3), round(c.timeline_start + c.source_duration, 3)]
            for c in track.clips
        ),
        "muted": bool(scenes) and all(c.volume == 0 for c in scenes),
    }


async def run_done_when(world: World) -> dict[str, Any]:
    """The ticket's done-when, from ``fixture.json``: every check with its evidence."""
    from app.kria import scene_set
    from app.services.scene_set_open import open_server_set

    expect = FIXTURE["expect"]
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, evidence: Any) -> None:
        checks.append({"check": name, "ok": bool(ok), "evidence": evidence})

    video_made(world)
    outcome = open_server_set(world.thread_id)
    check("the server opens a set after the video is made", outcome == "opened", outcome)
    set_id = scene_set.server_set_id(world.thread_id, GENERATION)
    ideas = (await open_set(world, set_id)).scenes
    check("four text-only ideas", len(ideas) == expect["ideas"], [i.title for i in ideas])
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

    chosen = [(uuid.UUID(ideas[p["idea"]].id), p.get("prompt")) for p in FIXTURE["picks"]]
    view = await pick(world, set_id, picks=chosen)
    picked = [s for s in view.scenes if s.state == "making"]
    check(
        "two of four picked, one prompt edited",
        len(picked) == 2 and [s.state for s in view.scenes].count("passed") == 2,
        [(s.title, s.state, s.prompt) for s in view.scenes],
    )
    for scene in picked:
        await make(world, set_id, scene.id)
    rendered = render_pending(world)
    check("the render task makes each scene", rendered == ["ready"] * len(picked), rendered)
    done = {}
    for scene in picked:
        view = await make(world, set_id, scene.id)
        done[scene.id] = next(s for s in view.scenes if s.id == scene.id)
    check(
        "both scenes ready and placed",
        all(s.state == "ready" and s.placement_id for s in done.values()),
        {s.title: (s.state, s.placement_id) for s in done.values()},
    )
    designed = world.replay.designed_prompts()
    check("each picked scene designed once", designed == expect["designed_prompts"], designed)
    cards = scene_cards(world)
    windows = sorted([card["start_s"], card["end_s"]] for card in cards)
    check("placed full screen over their passages", windows == expect["windows"], windows)
    saved = save_plays(world)
    check(
        "a Save of the draft plays both scenes full screen, muted, at their windows",
        saved["destination"] == "device"
        and [w for w in saved["windows"] if w in expect["windows"]] == expect["windows"]
        and saved["muted"],
        saved,
    )
    docs = {str(op.id): op.scene_doc for op in operations(world)}
    edited = next(s for s in done.values() if s.prompt == EDITED_PROMPT)
    shown = [node.get("text") for node in docs[edited.operation_id]["nodes"]]
    check("her edited line is a fact source", expect["edited_scene_shows"] in shown, shown)

    first, second = (done[s.id] for s in picked)
    before = drafts(world)
    view = await undo(world, set_id, first.id)
    remaining = [card["id"] for card in scene_cards(world)]
    undone = next(s for s in view.scenes if s.id == first.id)
    check(
        "Undo takes out that scene and keeps the other",
        undone.state == "undone" and remaining == [second.placement_id],
        {"state": undone.state, "remaining": remaining, "new_revisions": drafts(world) - before},
    )
    before = drafts(world)
    await undo(world, set_id, first.id)
    check("undoing twice changes the draft once", drafts(world) == before, drafts(world) - before)
    return {
        "fixture_id": FIXTURE["fixture_id"],
        "verdict": "VERIFIED" if all(c["ok"] for c in checks) else "NOT VERIFIED",
        "checks": checks,
        "operations": [
            {"id": str(op.id), "state": op.state, "prompt": op.request_metadata.get("prompt")}
            for op in operations(world)
        ],
        "cards": cards,
    }
