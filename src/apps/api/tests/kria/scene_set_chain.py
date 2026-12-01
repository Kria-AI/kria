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
    User,
)
from app.services import generated_scenes
from app.services.client_protocol import SCENE_SETS_FEATURE, set_client_features
from app.services.phone_sources import PHONE_SOURCES_FIELD, PHONE_VISUALS_FIELD
from app.services.scene_set_backend import SceneSetBackend
from app.tasks.scene_render import run_scene_render
from tests.services.scene_harness import enable_scenes, encoder, install_bucket

PROTOCOL = settings.scene_set_min_client_protocol
GENERATION = "first"
TAKE_S = 20.0
# (start_s, end_s, text) of each sentence of the take, on the take clock.
SENTENCES: list[tuple[float, float, str]] = [
    (0.0, 2.4, "Hey everyone, today it is football."),
    (2.6, 6.0, "We won 3 games in a row this month."),
    (6.2, 9.6, "Our coach moved us to a 4-3-3 formation."),
    (9.8, 13.2, "I scored 12 goals across the season."),
    (13.4, 16.8, "We train on Monday, Wednesday and Friday."),
    (17.0, 19.0, "See you next week."),
]
# A full-screen picture card the edit already has (sentence 6), and one on top of the video in
# the hook, where no scene may go anyway.
FULLSCREEN_CARD = (17.0, 18.5)
PIP_CARD = (0.5, 2.0)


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
IDEAS = {
    "ideas": [
        {
            "sentence": 2,
            "quote": "We won 3 games in a row",
            "title": "Three in a row",
            "shows": "A counter that climbs to 3 wins",
            "mode": "cover",
            "length_s": 3.0,
        },
        {
            "sentence": 3,
            "quote": "Our coach moved us to a 4-3-3 formation",
            "title": "Our 4-3-3",
            "shows": "The 4-3-3 drawn on a pitch",
            "mode": "cover",
            "length_s": 3.0,
        },
        {
            "sentence": 4,
            "quote": "I scored 12 goals",
            "title": "12 goals",
            "shows": "A big 12 with 40 shots behind it",
            "mode": "cover",
            "length_s": 3.0,
        },
        {
            "sentence": 5,
            "quote": "Monday, Wednesday and Friday",
            "title": "Training days",
            "shows": "The three training days as a list",
            "mode": "cover",
            "length_s": 3.0,
        },
    ]
}
EDITED_PROMPT = "A big 12 and the 40 shots I took"
OWN_PROMPT = "Our team crest"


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
    "A counter that climbs to 3 wins": scene_answer(
        "3 wins in a row", facts=[cite("3", "passage", "We won 3 games in a row")]
    ),
    "The 4-3-3 drawn on a pitch": scene_answer(
        "4-3-3", facts=[cite("4-3-3", "passage", "4-3-3 formation")]
    ),
    # Kria's own line: "40" is in that line only, never in her words.
    "A big 12 with 40 shots behind it": scene_answer(
        "12 goals",
        "40 shots",
        facts=[cite("12", "passage", "I scored 12 goals"), cite("40", "prompt", "40 shots")],
    ),
    EDITED_PROMPT: scene_answer(
        "12 goals",
        "40 shots",
        facts=[cite("12", "passage", "I scored 12 goals"), cite("40", "prompt", "40 shots")],
    ),
    "The three training days as a list": scene_answer("Monday, Wednesday, Friday"),
    OWN_PROMPT: scene_answer("Our team"),
}


class Replay(ModelClient):
    """The provider for both paid agents, answering from the tables above and keeping every call.
    ``on_design`` runs inside a designer call (a race or a block)."""

    def __init__(self) -> None:
        self.ideas: dict[str, Any] = IDEAS
        self.designs = dict(DESIGNS)
        self.proposer_prompts: list[str] = []
        self.designer_payloads: list[dict[str, Any]] = []
        self.on_design: Any = None
        self.design_error: BaseException | None = None

    def invoke(self, *, model: str, prompt: str, **_: Any) -> ModelInvocation:
        if '"catalogue"' in prompt:
            payload = json.loads(prompt.partition("Input:\n")[2])
            self.designer_payloads.append(payload)
            if self.on_design is not None:
                self.on_design(payload)
            if self.design_error is not None:
                raise self.design_error
            answer = self.designs[payload["untrusted"]["prompt"]]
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
    return [
        {"word": w["text"], "start_s": w["start_s"], "end_s": w["end_s"]} for w in words(sentences)
    ]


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


def _pinned_plan(job_id: uuid.UUID, user_id: uuid.UUID, item_id: uuid.UUID) -> dict[str, Any]:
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
        caption_cues=[{k: c[k] for k in ("text", "start_s", "end_s")} for c in cues(cut_clock())],
        visuals=(photo,),
        lanes=PhoneSubtitledLanes(overlays=cards),
    )
    job = SimpleNamespace(
        id=job_id,
        user_id=user_id,
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
            PHONE_VISUALS_FIELD: [photo.model_dump(mode="json")],
            "variants": [talking_variant()],
        },
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id="subtitled", revision=1, recipe=recipe),
        base_generation=GENERATION,
    )
    return job.assembly_plan


def seed(monkeypatch) -> World:  # noqa: ANN001
    """A creator with a finished phone Talking video, scenes on for her account only."""
    from tests.routes.test_phone_subtitled_editor_commit import _enable_subtitled_editor
    from tests.tasks import kria_pinned_suggestion_harness as h

    install_bucket(monkeypatch)
    _enable_subtitled_editor(monkeypatch)
    seeded = h.seed_ready_thread(talking_variant())
    with sync_session() as db:
        job = db.get(Job, seeded.job_id)
        job.assembly_plan = _pinned_plan(seeded.job_id, seeded.user_id, seeded.item_id)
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


def video_made(world: World, generation: str = GENERATION) -> None:
    """The finished-video review the server opens a set after."""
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
                role="assistant",
                event_type="assistant_review",
                content="Your video is ready.",
                payload={"turn_value": "review", "render_generation_id": generation},
            )
        )
        db.commit()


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
    """Run the real render task for every pending scene (the worker's part)."""
    return [
        run_scene_render(op.id, render=render or encoder())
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
