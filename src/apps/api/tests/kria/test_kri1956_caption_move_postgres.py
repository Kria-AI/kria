"""KRI-1956: "move the captions" on a Montage that plays the creator's own song.

The words of her song are the captions. A message that only talks about captions was read as "add
captions from the spoken lines of the clips"; a video with her own song has no spoken lines, so
Kria answered "I couldn't find a complete transcribed line in every requested cut" and asked no
model. Production thread 19dd6299, two turns in a row.

What can go wrong, written before the fix. Each is a test below:

 1. The request to move the captions gets that question, and the captions stay where they are
    (the incident), whichever facts the request was filed with and in EN, TR and DE.
 2. The captions move, but lose their look or their words, are added a second time, or something
    else in the video changes.
 3. The song's words are hidden and "show the captions" gets the same question.
 4. The reply says the captions moved while the draft holds the old height.
 5. "Add captions to clip 2" stops being held to clip 2: another clip gets text, or the message
    may change something other than captions.
 6. A clip named in the message has no complete spoken line: Kria must still say so,
    also when the request carries a typed look.
 7. A Montage with no captions and no spoken lines: "add captions" must still get the question,
    never a claim that it is done.
 8. Captions added earlier from the clips' spoken lines cannot be moved either.
 9. A second "add captions" to another clip, with captions already on the video, is no longer held
    to that clip.
10. "Add small captions to clip 2" (a look and a clip) puts the words of another clip on the video.
11. "Add small captions to clip 2" when clip 2 has no complete line: the model restyles the song's
    captions and the turn is staged as done, instead of the missing-line question.
12. "Make the captions on clip 2 small" must still restyle when that clip has a spoken line.

Real submit, worker, planner, tool parser, compiler, draft and Save checks on real Postgres. Only
the two model calls are replaced: how the message is filed, and the edit the model answers with
(parsed by the real agent against what it was shown).
"""

# ruff: noqa: F811
from __future__ import annotations

import asyncio
import copy
import json
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from app.agents.edit_copilot import EditCopilotAgent
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.kria import planner
from app.kria.brief import BriefUpdate
from app.models import CreationThreadEvent, CreatorAgentSession, CreatorEditDraft, Job, PlanItem
from app.routes import generative_jobs as gj
from app.tasks import generative_build as gb
from app.tasks.kria_runtime import run_kria_turn
from tests.kria.test_creative_brief import _MANIFEST
from tests.kria.test_editor_state_turns_postgres import _submit
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project
from tests.services.scene_harness import require_test_database
from tests.tasks.test_user_song_montage_job import (  # noqa: F401
    _lyrics_analysis,
    composer,
    harness,
)

require_test_database()

QUESTION = "transcribed line"
MOVE = {"op": "set_caption_meta", "patch": {"y_frac": 0.5}}
SHOW = {"op": "set_caption_meta", "patch": {"enabled": True}}
ASKED = "Full creator request (chronological):\nAdd captions"
UNASKED = "Full creator request (chronological):\nMake a fast montage"
MOVES = [
    ("Altyazıları ekranın ortasına taşı", {"captions": "on"}),
    ("Altyazıları ekranın ortasına taşı", {"captions": "on", "caption_position": "middle"}),
    ("Move the captions to the middle of the screen", {"captions": "on"}),
    (
        "Move the captions to the middle of the screen",
        {"captions": "on", "caption_position": "middle"},
    ),
    ("Verschieb die Untertitel in die Mitte", {"captions": "on"}),
    ("Verschieb die Untertitel in die Mitte", {"captions": "on", "caption_position": "middle"}),
]

# One complete line in every second of each clip, so any cut holds some.
SPOKEN = {
    media_id: [
        {"start_s": at + 0.1, "end_s": at + 0.9, "text": f"{media_id} says line {at}."}
        for at in range(20)
    ]
    for media_id in ("clip-a", "clip-b", "clip-c")
}


class Kria:
    """The two model answers for one message, and what the edit model was shown."""

    def __init__(self) -> None:
        self.filed: list[BriefUpdate] = []
        self.ops: list[dict[str, Any]] = []
        self.shown: list[dict[str, Any]] = []


@pytest.fixture
def kria(monkeypatch: pytest.MonkeyPatch) -> Kria:
    model = Kria()
    for name in (
        "kria_runtime_v2_enabled",
        "kria_editor_state_turns_enabled",
        "main_creator_agent_enabled",
        "kria_creative_brief_enabled",
        "kria_brief_binding_enabled",
        "guided_story_editor_v2_enabled",
    ):
        monkeypatch.setattr(settings, name, True)
    # Nothing analyzes clips here, so a turn must not wait for it.
    monkeypatch.setattr(settings, "kria_clip_understanding_enabled", False)
    monkeypatch.setattr(settings, "clip_intents_enabled", False)
    monkeypatch.setattr(
        "app.tasks.kria_runtime.enqueue_editor_commit_render", lambda *_a, **_k: None
    )
    monkeypatch.setattr("app.tasks.kria_runtime.nudge_kria_observer", lambda *_a: None)
    monkeypatch.setattr("app.kria.planner.default_client", lambda: object())
    monkeypatch.setattr("app.routes._copilot.default_client", lambda: object())
    monkeypatch.setattr(gj, "signed_get_url", lambda path, ttl: f"https://signed.test/{path}")
    monkeypatch.setattr(
        planner, "MainCreatorAgent", Mock(side_effect=AssertionError("an edit must not re-plan"))
    )

    monkeypatch.setattr(planner, "creator_context", lambda *_a: ("creator", "item"))

    async def filed(*_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(brief_updates=model.filed, request_scope="edit", clarification=None)

    monkeypatch.setattr(planner, "_call_brief_extractor", filed)
    return model


def _answer(monkeypatch: pytest.MonkeyPatch, model: Kria) -> None:
    def run(agent: EditCopilotAgent, input: Any, **_: Any) -> Any:  # noqa: ANN401
        model.shown.append(input.variant_snapshot)
        ops = [op(input.variant_snapshot) if callable(op) else op for op in model.ops]
        return agent.parse(
            json.dumps(
                {
                    "intent": "edit",
                    "confidence": 0.95,
                    "needs_clarification": False,
                    "reply": "Done.",
                    "ops": ops,
                }
            ),
            input,
        )

    monkeypatch.setattr(EditCopilotAgent, "run", run)


@pytest.fixture
def song_video(harness, composer, kria, monkeypatch):  # noqa: ANN001, ANN201
    """A finished Montage with the creator's own song, made by the real planner."""

    def build(*, request: str = ASKED, lyrics: bool = True, spoken: dict | None = None) -> Any:
        planned, _snapshot, bindings = harness(
            sync="background",
            song_analysis=_lyrics_analysis() if lyrics else None,
            creator_request=request,
        )
        gb._run_generative_job(str(planned.id))
        assert planned.status == "awaiting_device"
        _answer(monkeypatch, kria)
        user_id, thread_id, session_id = _seed_runtime_project()
        plan = json.loads(json.dumps(planned.assembly_plan))
        (variant,) = plan["variants"]
        variant.update(
            render_status="ready",
            render_generation_id="generation-1",
            render_finished_at="2026-12-28T20:19:10Z",
            video_path="generative-jobs/test/output.mp4",
        )
        job_id = uuid.uuid4()
        with sync_session() as db:
            session = db.get(CreatorAgentSession, session_id, with_for_update=True)
            item = db.get(PlanItem, session.plan_item_id, with_for_update=True)
            db.add(
                Job(
                    id=job_id,
                    user_id=user_id,
                    status="variants_ready",
                    mode="content_plan",
                    raw_storage_path="",
                    selected_platforms=["tiktok"],
                    content_plan_item_id=item.id,
                    content_plan_ownership_epoch=0,
                    all_candidates=json.loads(json.dumps(planned.all_candidates)),
                    assembly_plan=plan,
                )
            )
            db.flush()
            item.current_job_id = job_id
            item.clip_assignments = [
                {
                    "gcs_path": b.proxy_path,
                    "media_id": b.media_id,
                    "storage_generation": b.generation,
                    "kind": "video",
                    **(
                        {
                            "analysis": {
                                "understanding": {
                                    "speech": {"has_speech": True, "segments": spoken[b.media_id]}
                                }
                            }
                        }
                        if spoken and b.media_id in spoken
                        else {}
                    ),
                }
                for b in bindings
            ]
            session.target_job_id = job_id
            session.target_variant_id = variant["variant_id"]
            session.target_generation_id = "generation-1"
            session.manifest_hash = "a" * 64
            db.commit()
            item_id = str(item.id)
        monkeypatch.setattr(
            planner,
            "resolve_item_creator_context",
            AsyncMock(return_value=(_MANIFEST.model_copy(update={"item_id": item_id}), [])),
        )
        return SimpleNamespace(
            user_id=user_id, thread_id=thread_id, job_id=job_id, variant=copy.deepcopy(variant)
        )

    return build


async def say(video: Any, message: str) -> CreationThreadEvent:
    """Send ``message``, run the turn, give back Kria's line."""
    try:
        accepted = await _submit(video.user_id, video.thread_id, message)
        result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
        assert result["status"] == "completed", result
    finally:
        await async_engine.dispose()
    with sync_session() as db:
        return db.scalars(
            select(CreationThreadEvent)
            .where(
                CreationThreadEvent.thread_id == video.thread_id,
                CreationThreadEvent.role == "assistant",
            )
            .order_by(CreationThreadEvent.sequence.desc())
        ).first()


def draft(video: Any) -> dict[str, Any] | None:
    with sync_session() as db:
        head = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.thread_id == video.thread_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        return head.snapshot_json["editor_payload"] if head else None


def lyrics(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row["id"].startswith("song-caption-")]


def added(video: Any) -> list[dict[str, Any]]:
    """The text rows the draft holds that the finished video did not."""
    known = {row["id"] for row in video.variant["text_elements"]}
    return [r for r in (draft(video) or {}).get("text_elements") or [] if r["id"] not in known]


def asks(description: str, *, scope: str = "global", **facts: Any) -> list[BriefUpdate]:
    facts = {"captions": "on", **facts}
    return [BriefUpdate(kind="style", scope=scope, description=description, facts=facts)]


def caption(media_id: str) -> Any:
    """The edit model picks one spoken line of ``media_id`` from what it was shown."""

    def pick(snapshot: dict[str, Any]) -> dict[str, Any]:
        lines = snapshot["montage_captions"].items()
        return {
            "op": "caption_clips",
            "target_ids": [next(key for key, line in lines if line["media_id"] == media_id)],
        }

    return pick


@pytest.mark.asyncio
@pytest.mark.parametrize(("message", "facts"), MOVES)
async def test_the_song_captions_move_where_she_asked(song_video, kria, message, facts):
    video = song_video()
    kria.filed, kria.ops = asks(message, **facts), [MOVE]
    line = await say(video, message)
    assert QUESTION not in line.content
    assert line.event_type == "draft_applied", line.content
    assert line.content == "Done: Moved the captions to the middle."
    (receipt,) = line.payload["requirement_receipts"]
    assert (receipt["status"], receipt["verification"]) == ("met", "checked")
    held = draft(video)
    # Only the height changed: the look rides along, no caption is added or rewritten.
    look = {key: value for key, value in held["caption_meta"].items() if value}
    assert look == {"style": "sentence", "y_frac": 0.5}
    assert added(video) == []
    assert not {"timeline_slots", "mix", "caption_cues"} & held.keys()


@pytest.mark.asyncio
async def test_the_moved_captions_are_what_the_phone_draws_after_save(song_video, kria):
    video = song_video()
    kria.filed, kria.ops = asks("Altyazıları ortaya taşı"), [MOVE]
    await say(video, "Altyazıları ortaya taşı")
    held = draft(video)
    with sync_session() as db:
        job = db.get(Job, video.job_id)
        words = [row["text"] for row in lyrics(job.assembly_plan["variants"][0]["text_elements"])]
        before = drawn(job)
        gj.prepare_editor_commit(job, "guided_story", gj.EditorCommitRequest(**held))
        after = drawn(job)
        saved = lyrics(job.assembly_plan["variants"][0]["text_elements"])
    assert words and [row["text"] for row in saved] == words
    assert [text for text, _y in after] == [text for text, _y in before]
    assert {y for _text, y in before} == {0.7}
    assert {y for _text, y in after} == {0.5}


def drawn(job: Job) -> list[tuple[str, float]]:
    """Each caption line in the phone's recipe: its words and its height."""
    from app.services.device_render import device_status

    recipe = device_status(job, "guided_story").request.recipe
    return [
        ("".join(run.text for run in layer.runs), round(layer.anchor_y / 1920, 3))
        for layer in recipe.text_layers
    ]


@pytest.mark.asyncio
async def test_hidden_song_words_can_be_shown(song_video, kria):
    video = song_video(request=UNASKED)
    kria.filed, kria.ops = asks("Altyazıları göster"), [SHOW]
    line = await say(video, "Altyazıları göster")
    assert kria.shown[0]["captions"]["meta"]["enabled"] is False
    assert line.event_type == "draft_applied", line.content
    assert draft(video)["caption_meta"]["enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("facts", [{}, {"caption_position": "middle"}])
async def test_a_move_that_names_a_clip_is_not_refused_when_no_clip_speaks(song_video, kria, facts):
    video = song_video()
    kria.filed = asks("Move the captions on clip 2", scope="clip:clip-b", **facts)
    kria.ops = [MOVE]
    line = await say(video, "Move the captions on clip 2 to the middle")
    assert line.event_type == "draft_applied", line.content


@pytest.mark.asyncio
@pytest.mark.parametrize("with_lyrics", [True, False])
async def test_adding_captions_to_a_named_clip_stays_on_that_clip(song_video, kria, with_lyrics):
    video = song_video(request=ASKED if with_lyrics else UNASKED, lyrics=with_lyrics, spoken=SPOKEN)
    kria.filed = asks("Caption clip 2", scope="clip:clip-b")
    kria.ops = [caption("clip-b")]
    line = await say(video, "Add captions to clip 2")
    (shown,) = kria.shown
    assert shown["allowed_op_families"] == ["montage_captions"]
    assert {row["media_id"] for row in shown["montage_captions"].values()} == {"clip-b"}
    assert line.event_type == "draft_applied", line.content
    (row,) = added(video)
    assert row["text"].startswith("clip-b says")


@pytest.mark.asyncio
async def test_adding_captions_to_a_named_clip_changes_nothing_else(song_video, kria):
    video = song_video(spoken=SPOKEN)
    kria.filed, kria.ops = asks("Caption clip 2", scope="clip:clip-b"), [MOVE]
    line = await say(video, "Add captions to clip 2")
    assert line.event_type != "draft_applied", line.content
    assert draft(video) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("picked", ["clip-a", "clip-b"])
async def test_small_captions_for_a_named_clip_stay_on_that_clip(song_video, kria, picked):
    video = song_video(spoken=SPOKEN)
    kria.filed = asks("Small captions on clip 2", scope="clip:clip-b", caption_size="small")
    menu: dict[str, Any] = {}

    def pick(snapshot: dict[str, Any]) -> dict[str, Any]:
        menu.update(snapshot["montage_captions"])
        if picked == "clip-b":
            return caption("clip-b")(snapshot)
        # A line of another clip, as the full list would name it.
        with sync_session() as db:
            job = db.get(Job, video.job_id)
            item = db.get(PlanItem, job.content_plan_item_id)
            from app.services.kria_editor_ops import build_editor_snapshot

            full = build_editor_snapshot(
                job,
                job.assembly_plan["variants"][0],
                clip_context={"montage_assignments": item.clip_assignments},
            )["montage_captions"]
        return caption("clip-a")({"montage_captions": full})

    kria.ops = [pick]
    line = await say(video, "Add small captions to clip 2")
    if picked == "clip-a":
        assert line.event_type != "draft_applied", line.content
        assert draft(video) is None
    else:
        assert line.event_type == "draft_applied", line.content
        (row,) = added(video)
        assert row["text"].startswith("clip-b says")
    assert {row["media_id"] for row in menu.values()} == {"clip-b"}


@pytest.mark.asyncio
async def test_a_named_clip_without_a_spoken_line_is_said(song_video, kria):
    video = song_video(spoken={"clip-a": SPOKEN["clip-a"]})
    kria.filed, kria.ops = asks("Caption clip 2", scope="clip:clip-b"), [caption("clip-a")]
    line = await say(video, "Add captions to clip 2")
    assert QUESTION in line.content
    assert kria.shown == [] and draft(video) is None


@pytest.mark.asyncio
async def test_small_captions_for_a_named_clip_without_a_spoken_line_are_said(song_video, kria):
    """A typed look must not skip the missing-line question for a named silent clip.

    Song captions are on the video, clip-a speaks, clip-b does not. The model would
    otherwise restyle the song's captions and the turn would be staged as done.
    """
    video = song_video(spoken={"clip-a": SPOKEN["clip-a"]})
    kria.filed = asks("Small captions on clip 2", scope="clip:clip-b", caption_size="small")
    kria.ops = [MOVE]
    line = await say(video, "Add small captions to clip 2")
    assert QUESTION in line.content
    assert kria.shown == [] and draft(video) is None


@pytest.mark.asyncio
async def test_restyling_captions_on_a_named_clip_that_speaks_still_works(song_video, kria):
    video = song_video(spoken=SPOKEN)
    kria.filed = asks(
        "Make the captions on clip 2 small", scope="clip:clip-b", caption_size="small"
    )
    kria.ops = [{"op": "set_caption_meta", "patch": {"size_px": 42}}]
    line = await say(video, "Make the captions on clip 2 small")
    assert QUESTION not in line.content
    assert line.event_type == "draft_applied", line.content
    assert draft(video)["caption_meta"]["size_px"] == 42


@pytest.mark.asyncio
async def test_no_captions_and_no_spoken_line_still_asks(song_video, kria):
    video = song_video(request=UNASKED, lyrics=False)
    kria.filed, kria.ops = asks("Add captions"), [SHOW]
    line = await say(video, "Add captions")
    assert QUESTION in line.content
    assert kria.shown == [] and draft(video) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("facts", [{}, {"caption_position": "middle"}])
async def test_captions_added_from_a_clip_can_be_moved_later(song_video, kria, facts):
    video = song_video(request=UNASKED, lyrics=False, spoken=SPOKEN)
    kria.filed, kria.ops = asks("Caption clip 2", scope="clip:clip-b"), [caption("clip-b")]
    await say(video, "Add captions to clip 2")
    (row,) = added(video)
    kria.filed = asks("Move the captions to the middle", **facts)
    kria.ops = [
        {
            "op": "patch_text",
            "selector": {"ids": [row["id"]]},
            "target_ids": [row["id"]],
            "expected_count": 1,
            "patch": {"y_frac": 0.5},
        }
    ]
    line = await say(video, "Move the captions to the middle")
    assert line.event_type == "draft_applied", line.content
    (moved,) = added(video)
    assert (moved["text"], moved["y_frac"]) == (row["text"], 0.5)


@pytest.mark.asyncio
async def test_a_second_clip_is_captioned_alone(song_video, kria):
    video = song_video(request=UNASKED, lyrics=False, spoken=SPOKEN)
    for media_id in ("clip-b", "clip-c"):
        kria.filed = asks(f"Caption {media_id}", scope=f"clip:{media_id}")
        kria.ops = [caption(media_id)]
        await say(video, f"Add captions to {media_id}")
        shown = kria.shown[-1]
        assert shown["allowed_op_families"] == ["montage_captions"]
        assert {row["media_id"] for row in shown["montage_captions"].values()} == {media_id}
    assert [row["text"].split()[0] for row in added(video)] == ["clip-b", "clip-c"]
