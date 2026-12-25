"""The same selected sentence on the copilot, draft, and phone Save paths."""

import copy
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents._runtime import ModelClient
from app.agents.edit_copilot import ChatEditCopilotAgent, EditCopilotInput
from app.kria import planner
from app.routes import generative_jobs as gj
from app.services.device_render import device_status
from app.services.kria_editor_ops import (
    KriaEditorOpError,
    build_editor_snapshot,
    compile_editor_ops,
    editor_compile_check,
)
from tests.routes._editor_save_matrix import order_required_job

REQUEST = "Pick one meaningful sentence each from the toast and the vows. Only add captions."
LINES = ["Testing the mic.", "Welcome to the family.", "Now the cake.", "I choose you every day."]


@pytest.fixture
def montage(monkeypatch):
    job, variant, revision = order_required_job(monkeypatch)
    rows = []
    for source, line in zip(revision["sources"], LINES, strict=True):
        rows.append(
            {
                "media_id": source["media_id"],
                "gcs_path": source["gcs_path"],
                "storage_generation": source["generation"],
                "kind": "video",
                "analysis": {
                    "understanding": {
                        "summary": "Toast" if source["media_id"] == "m1" else "Scene",
                        "speech": {
                            "has_speech": True,
                            "segments": [
                                {"start_s": 0.1, "end_s": 1.4, "text": "Crosses the cut."},
                                {"start_s": 1.2, "end_s": 1.7, "text": "Um."},
                                {"start_s": 2, "end_s": 4, "text": line},
                            ],
                        },
                    }
                },
            }
        )
    return job, variant, rows[::-1]


def snapshot(job, variant, rows):
    return build_editor_snapshot(job, variant, clip_context={"montage_assignments": rows})


def pick(menu, *words):
    return {
        "op": "caption_clips",
        "target_ids": [
            next(key for key, value in menu.items() if value["text"] == word) for word in words
        ],
    }


def answer(ops):
    return json.dumps(
        {
            "intent": "edit",
            "ops": ops,
            "reply": "Caption clips 2 and 4.",
            "confidence": 1,
            "claimed_ops": ["caption_clips"],
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [True, False])
async def test_chat_to_phone_save_preserves_picture_audio_and_existing_text(
    montage, monkeypatch, named
):
    from app.kria.brief import BriefRequirement

    requirements = (
        [
            BriefRequirement(id=f"r{i}", kind="style", scope=f"clip:m{i}", facts={"captions": "on"})
            for i in (1, 3)
        ]
        if named
        else []
    )
    job, variant, rows = montage
    before = device_status(job, "guided_story").request.recipe
    original_text = copy.deepcopy(variant["text_elements"])
    view = snapshot(job, variant, rows)
    menu = view["montage_captions"]
    assert len(menu) == 8
    selected = pick(menu, LINES[3], LINES[1])
    target = planner._EditorTarget(
        job_id=job.id,
        variant=variant,
        snapshot=view,
        conversation=[],
        compile_check=editor_compile_check(job, variant, montage_captions=menu),
    )
    monkeypatch.setattr(planner, "_load_editor_target", AsyncMock(return_value=target))

    def run(self, message, **kwargs):
        prompt = self.render_prompt(message)
        assert LINES[1] in prompt and LINES[3] in prompt
        assert "Crosses the cut." not in prompt and "analysis-proxy" not in prompt
        assert "caption_clips" in prompt
        if named:
            assert LINES[0] not in prompt and LINES[2] not in prompt
            assert "self-contained thought" in prompt
        return self.parse(answer([selected]), message)

    monkeypatch.setattr(ChatEditCopilotAgent, "run", run)
    result = await planner._plan_editor_revision(
        SimpleNamespace(rollback=AsyncMock()),
        thread_id=uuid.uuid4(),
        item=SimpleNamespace(id=uuid.uuid4()),
        user_message=REQUEST,
        requirements=requirements,
    )
    assert planner._is_fast_path_plan(result), result
    ops = result.intents[0].arguments["operations"]
    draft = compile_editor_ops(job, variant, ops, montage_captions=menu)
    payload = draft.payload
    assert payload.timeline_slots is None and payload.mix is None and payload.caption_cues is None
    assert payload.text_elements[:-2] == original_text
    assert [row["text"] for row in payload.text_elements[-2:]] == [LINES[1], LINES[3]]
    assert [(row["start_s"], row["end_s"]) for row in payload.text_elements[-2:]] == [
        (8.5, 10.5),
        (23.5, 25.5),
    ]
    assert variant["text_elements"] == original_text
    assert draft.before["text_elements"] == original_text
    gj.prepare_editor_commit(job, "guided_story", payload)
    after = device_status(job, "guided_story").request.recipe
    assert after.tracks == before.tracks
    assert after.audio == before.audio
    assert after.duration == before.duration
    assert len(after.text_layers) == len(before.text_layers) + 2
    assert all(layer in after.text_layers for layer in before.text_layers)


def test_mixed_missing_or_stale_requests_never_make_partial_changes(montage):
    job, variant, rows = montage
    view = snapshot(job, variant, rows)
    menu = view["montage_captions"]
    op = pick(menu, LINES[1], LINES[3])
    agent = ChatEditCopilotAgent(ModelClient())
    message = EditCopilotInput(variant_snapshot=view, utterance=REQUEST)
    mixed = [op, {"op": "set_mix", "music_level": 0}]
    assert not agent.parse(answer(mixed), message).ops
    with pytest.raises(KriaEditorOpError):
        compile_editor_ops(job, variant, mixed, montage_captions=menu)
    rows[0]["storage_generation"] = "replaced"
    fresh = snapshot(job, variant, rows)["montage_captions"]
    assert op["target_ids"][1] not in fresh
    with pytest.raises(KriaEditorOpError):
        compile_editor_ops(job, variant, [op], montage_captions=fresh)
    missing = {"op": "caption_clips", "target_ids": [*op["target_ids"], "invented"]}
    assert not agent.parse(answer([missing]), message).ops
    with pytest.raises(KriaEditorOpError):
        compile_editor_ops(job, variant, [missing], montage_captions=menu)


def test_server_uses_only_current_sentences_and_suppresses_duplicates(montage):
    job, variant, rows = montage
    menu = snapshot(job, variant, rows)["montage_captions"]
    op = pick(menu, LINES[1])
    op.update(text="Invented words", start_s=0, end_s=30)
    draft = compile_editor_ops(job, variant, [op], montage_captions=menu)
    row = draft.payload.text_elements[-1]
    assert (row["text"], row["start_s"], row["end_s"]) == (LINES[1], 8.5, 10.5)
    variant["text_elements"] = draft.payload.text_elements
    with pytest.raises(KriaEditorOpError):
        compile_editor_ops(job, variant, [op], montage_captions=menu)


def test_named_clips_restrict_the_model_and_require_every_source(montage):
    from app.kria.brief import BriefRequirement, plan_shape_from_editor_snapshot, route_requirements

    job, variant, rows = montage
    view = snapshot(job, variant, rows)
    requirements = [
        BriefRequirement(id=f"r{i}", kind="style", scope=f"clip:m{i}", facts={"captions": "on"})
        for i in (1, 3)
    ]
    assert route_requirements(requirements, plan_shape_from_editor_snapshot(view)) == "editor_ops"
    scoped = planner._caption_scope(view, requirements)
    assert scoped["allowed_op_families"] == ["montage_captions"]
    assert {row["position"] for row in scoped["montage_captions"].values()} == {2, 4}
    agent = ChatEditCopilotAgent(ModelClient())
    message = EditCopilotInput(variant_snapshot=scoped, utterance=REQUEST)
    menu = view["montage_captions"]
    assert not agent.parse(answer([pick(menu, LINES[0], LINES[3])]), message).ops
    assert not agent.parse(answer([pick(menu, LINES[1])]), message).ops
    assert not agent.parse(answer([{"op": "set_total_duration", "target_s": 10}]), message).ops
    both = pick(menu, LINES[1], LINES[3])
    assert agent.parse(answer([both]), message).ops == [both]


def test_current_cut_order_rates_and_repeated_footage(montage):
    job, variant, rows = montage
    initial = snapshot(job, variant, rows)
    earlier = pick(initial["montage_captions"], LINES[1])
    slots = initial["slots"]
    variant["guided_draft_slots"] = [
        {**slots[0], "removed": True},
        {**slots[1], "duration_s": 4, "playback_rate": 2},
        {**slots[1], "slot_id": "again", "duration_s": 4, "in_s": 1.5},
        {**slots[2], "duration_s": 1.5},
    ]
    menu = snapshot(job, variant, rows)["montage_captions"]
    assert earlier["target_ids"][0] not in menu
    assert {line["position"] for line in menu.values() if line["text"] == LINES[1]} == {1, 2}
    assert not any(line["text"] in {LINES[0], LINES[2], LINES[3]} for line in menu.values())
    second = next(key for key, line in menu.items() if line["position"] == 2)
    chosen = compile_editor_ops(
        job,
        variant,
        [{"op": "caption_clips", "target_ids": [second]}],
        montage_captions=menu,
    )
    line = chosen.payload.text_elements[-1]
    assert (line["text"], line["start_s"], line["end_s"]) == (LINES[1], 4.5, 6.5)
    first = next(
        line for line in menu.values() if line["position"] == 1 and line["text"] == LINES[1]
    )
    assert (first["start_s"], first["end_s"]) == (0.5, 1.5)


@pytest.mark.asyncio
async def test_missing_requested_speech_is_a_question_without_a_recut(montage, monkeypatch):
    from app.kria.brief import BriefRequirement

    job, variant, rows = montage
    view = snapshot(job, variant, rows)
    target = planner._EditorTarget(job_id=job.id, variant=variant, snapshot=view, conversation=[])
    monkeypatch.setattr(planner, "_load_editor_target", AsyncMock(return_value=target))
    monkeypatch.setattr(planner, "run_copilot_turn", AsyncMock(side_effect=AssertionError()))
    result = await planner._plan_editor_revision(
        SimpleNamespace(rollback=AsyncMock()),
        thread_id=uuid.uuid4(),
        item=SimpleNamespace(id=uuid.uuid4()),
        user_message=REQUEST,
        requirements=[
            BriefRequirement(
                id="r1", kind="style", scope="clip:unavailable", facts={"captions": "on"}
            )
        ],
    )
    assert result.mode == "respond" and result.turn_value == "question"
    assert not result.intents
