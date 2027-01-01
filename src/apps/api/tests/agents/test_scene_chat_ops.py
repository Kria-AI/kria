"""Scenes from chat in the copilot (KRI-1730): the gate, the parser and the byte-identical pin.

Failure list:

  P1 chat scenes closed: the copilot's snapshot, JSON prompt and tools request for a phone
     Talking edit (overlay family open, a made scene in ASSET POOL) are byte-identical to before
     KRI-1730. The pins were computed on 8c0788db6c, the base of this change, with these inputs.
     An unrelated copilot change on main moves them: recompute them on the merge base (the same
     inputs, before this change's commits), never on this branch.
  P2 open: the ``scene`` family, MADE SCENES and SCENES FROM CHAT appear, and tools mode offers
     the two operations as tools.
  P3 the parser keeps ``request_scenes`` with her words and ``change_scene`` on a listed card and
     word key; it refuses an invented card, an unknown key, an empty request, and every scene op
     on a snapshot without the ``scenes`` section, even under an "all" family.
  P4 a scene op is no draft edit: the compile check never sees it.
  P5 the hand-written eval cases (EN and TR asks, a change, a Turkish words change, an invented
     card) replay through the real parser.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from app.agents.copilot_tools import ToolsEditCopilotAgent
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput, _parse_op, _ParseState
from app.config import settings
from app.services.kria_editor_ops import build_editor_snapshot, project_editor_draft
from tests.evals.runners.eval_runner import discover_fixtures, load_fixture, run_eval
from tests.routes.test_phone_chat_overlay_edit import _rendered_job

POOL = {
    "generated_overlay_pool": [
        {"id": "s1", "kind": "scene", "subject": "Our 4-3-3", "duration_s": 3.0}
    ]
}
MADE = {
    "made": [
        {
            "card_id": "scene-card-1",
            "title": "Three in a row",
            "shows": "A counter that climbs to 3 wins",
            "start_s": 2.6,
            "end_s": 5.6,
            "words": [{"key": "nodes.0.text", "text": "3 wins in a row", "max_chars": 18}],
        }
    ]
}
# Computed on 8c0788db6c (before KRI-1730) by building exactly these inputs. The prompt was
# re-pinned by KRI-1848, whose CLIP SLOTS block lists clips in play order (every prompt changed),
# and again (with the tools request, whose system text carries the prompt) by KRI-1848 PR C,
# whose CORRECTIONS rule lets undo_last_edit lead an ops list, and by its v154 follow-up (a
# rejected change never stays in silence), and by KRI-1928 (add_text takes "as_title").
BEFORE = {
    "snapshot": "734d950351e970a8a2cf0493645c4b0b177df78bf01d3cce0f1f0bc94e04c758",
    "prompt": "82baa19c5ce0ea626826f136d8345f87a29bd5298cbbcff3012bf3353c82479a",
    "tools": "2e4f0251116f3ece0414387cfec9561aaed154aa894683be131ae7aa2d7e19a8",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _snapshot(monkeypatch, context: dict) -> dict:  # noqa: ANN001
    monkeypatch.setattr(settings, "generated_scenes_enabled", True)
    monkeypatch.setattr(settings, "generated_scenes_user_ids", ["*"])
    job = _rendered_job(monkeypatch, fullscreen=True)
    base = project_editor_draft(job.assembly_plan["variants"][0], {}, job)
    return build_editor_snapshot(job, base, clip_context=context)


def _request(snapshot: dict) -> tuple[str, str]:
    agent_input = EditCopilotInput(
        utterance="add a scene about the formation", variant_snapshot=snapshot
    )
    prompt = EditCopilotAgent(None).render_prompt(agent_input)
    request = ToolsEditCopilotAgent(None).tool_request(agent_input)
    tools = json.dumps(
        [request.system, [tool.model_dump() for tool in request.tools]], sort_keys=True
    )
    return prompt, tools


def test_p1_closed_chat_scenes_leave_the_copilot_request_byte_identical(monkeypatch):
    snapshot = _snapshot(monkeypatch, POOL)
    prompt, tools = _request(snapshot)
    assert _sha(json.dumps(snapshot, sort_keys=True, default=str)) == BEFORE["snapshot"]
    from app.agents._skills import load_skill
    from app.pipeline.craft_rules import craft_format_for_context, craft_prompt_suffix
    from app.pipeline.glossary import skill_for_context

    skill = load_skill(skill_for_context(snapshot))
    craft = craft_prompt_suffix(("cut_pacing", "transition"), craft_format_for_context(snapshot))
    assert craft
    needle = "\n\n" + skill + "\n\n" + craft
    assert needle in prompt
    assert _sha(prompt.replace(needle, "", 1)) == BEFORE["prompt"]
    request = ToolsEditCopilotAgent(None).tool_request(
        EditCopilotInput(utterance="add a scene about the formation", variant_snapshot=snapshot)
    )
    assert needle in request.system
    tools_without_glossary = json.dumps(
        [request.system.replace(needle, "", 1), [tool.model_dump() for tool in request.tools]],
        sort_keys=True,
    )
    assert _sha(tools_without_glossary) == BEFORE["tools"]


def test_p2_open_chat_scenes_add_the_family_the_section_and_the_tools(monkeypatch):
    snapshot = _snapshot(monkeypatch, {**POOL, "chat_scenes": MADE})
    prompt, tools = _request(snapshot)
    assert "scene" in snapshot["allowed_op_families"]
    assert snapshot["scenes"] == MADE
    assert "SCENES FROM CHAT" in prompt and "MADE SCENES" in prompt
    assert "card_id='scene-card-1'" in prompt and "word key='nodes.0.text'" in prompt
    names = {tool["name"] for tool in json.loads(tools)[1]}
    assert {"request_scenes", "change_scene"} <= names


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ({"op": "request_scenes", "request": "  a scene  about the formation "}, True),
        ({"op": "request_scenes", "request": "   "}, False),
        ({"op": "request_scenes", "request": "x" * 501}, False),
        ({"op": "change_scene", "card_id": "scene-card-1", "kind": "again"}, True),
        ({"op": "change_scene", "card_id": "scene-card-9", "kind": "again"}, False),
        ({"op": "change_scene", "card_id": "scene-card-1", "kind": "redo"}, False),
        ({"op": "change_scene", "card_id": "scene-card-1", "kind": "prompt"}, False),
        (
            {
                "op": "change_scene",
                "card_id": "scene-card-1",
                "kind": "prompt",
                "prompt": "a 4-4-2",
            },
            True,
        ),
        (
            {
                "op": "change_scene",
                "card_id": "scene-card-1",
                "kind": "words",
                "words": [{"key": "nodes.0.text", "text": "Üç galibiyet"}],
            },
            True,
        ),
        (
            {
                "op": "change_scene",
                "card_id": "scene-card-1",
                "kind": "words",
                "words": [{"key": "nodes.7.text", "text": "Three"}],
            },
            False,
        ),
    ],
)
def test_p3_the_parser_keeps_only_what_the_snapshot_lists(monkeypatch, raw, kept):
    snapshot = _snapshot(monkeypatch, {**POOL, "chat_scenes": MADE})
    parsed = _parse_op(raw, snapshot, _ParseState(0.9))
    assert (parsed is not None) is kept
    if raw["op"] == "request_scenes" and kept:
        assert parsed == {"op": "request_scenes", "request": "a scene about the formation"}


@pytest.mark.parametrize("families", [None, ["all"], ["overlay", "scene"]])
def test_p3_no_scenes_section_means_no_scene_op(monkeypatch, families):
    snapshot = _snapshot(monkeypatch, POOL)
    if families is not None:
        snapshot["allowed_op_families"] = families
    state = _ParseState(0.9)
    assert _parse_op({"op": "request_scenes", "request": "a scene"}, snapshot, state) is None
    assert (
        _parse_op({"op": "change_scene", "card_id": "c", "kind": "again"}, snapshot, state) is None
    )


def test_p4_the_compile_check_never_sees_a_scene_op(monkeypatch):
    snapshot = _snapshot(monkeypatch, {**POOL, "chat_scenes": MADE})
    seen: list[list[dict]] = []
    agent = EditCopilotAgent(None)
    agent.compile_check = lambda ops: seen.append(ops) or (ops, [])
    raw = {
        "intent": "edit",
        "confidence": 0.9,
        "reply": "On it.",
        "ops": [
            {"op": "request_scenes", "request": "a scene about the formation"},
            {"op": "set_overlay_display", "display_mode": "pip", "kind": "image"},
        ],
    }
    output = agent.parse(
        json.dumps(raw), EditCopilotInput(utterance="x", variant_snapshot=snapshot)
    )
    assert [op["op"] for op in seen[0]] == ["set_overlay_display"]
    assert sorted(op["op"] for op in output.ops) == ["request_scenes", "set_overlay_display"]


SCENE_FIXTURES = [p for p in discover_fixtures("edit_copilot") if p.stem.startswith("scene_chat_")]


def test_p5_the_hand_written_cases_are_labelled_and_present():
    names = {path.stem for path in SCENE_FIXTURES}
    assert {"scene_chat_request_en", "scene_chat_request_tr"} <= names
    for path in SCENE_FIXTURES:
        meta = load_fixture(path).meta
        assert meta["source"] == "hand_written_not_recorded"
        assert "not recorded model output" in meta["case"]


@pytest.mark.parametrize("path", SCENE_FIXTURES, ids=lambda p: p.stem)
def test_p5_hand_written_cases_replay_through_the_parser(path):
    fixture = load_fixture(path)
    result = run_eval(fixture)
    assert result.error is None, result.error
    ops = result.output["ops"]
    asked = json.loads(fixture.raw_text)["ops"]
    if path.stem == "scene_chat_invented_card_refused":
        assert ops == [] and result.output["outcome"] == "failed"
    else:
        assert [op["op"] for op in ops] == [op["op"] for op in asked]
        assert ops[0] == {**asked[0], "op": asked[0]["op"]}
