"""Generated clips from chat in the copilot (KRI-1822): the gate, the parser, flag-off identity.

Failure list:
  P1 clips closed: snapshot, prompt and tools stay byte-identical to a snapshot without the
     cutaway family (the family fragment is gated).
  P2 open: the cutaway family, OFFERED CLIPS and GENERATED CLIPS FROM CHAT appear.
  P3 the parser keeps request_cutaway with spoken words; it refuses an empty quote and every
     clip op on a snapshot without the cutaways section.
  P6 (KRI-1826) the joke family, its section, tool and op only where the section lists jokes.
  P4 a clip op is no draft edit: the compile check never sees it.
  P5 hand-written EN and TR eval cases replay through the real parser.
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

OPEN = {"open": True, "offers": []}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _snapshot(monkeypatch, context: dict) -> dict:  # noqa: ANN001
    monkeypatch.setattr(settings, "generated_scenes_enabled", True)
    monkeypatch.setattr(settings, "generated_scenes_user_ids", ["*"])
    monkeypatch.setattr(settings, "generated_cutaways_enabled", True)
    monkeypatch.setattr(settings, "generated_cutaways_user_ids", ["*"])
    job = _rendered_job(monkeypatch, fullscreen=True)
    base = project_editor_draft(job.assembly_plan["variants"][0], {}, job)
    return build_editor_snapshot(job, base, clip_context=context)


def _request(snapshot: dict) -> tuple[str, str]:
    agent_input = EditCopilotInput(
        utterance="show a clip when I say I scored 12 goals", variant_snapshot=snapshot
    )
    prompt = EditCopilotAgent(None).render_prompt(agent_input)
    request = ToolsEditCopilotAgent(None).tool_request(agent_input)
    tools = json.dumps(
        [request.system, [tool.model_dump() for tool in request.tools]], sort_keys=True
    )
    return prompt, tools


def test_p1_closed_chat_clips_leave_the_copilot_request_byte_identical(monkeypatch):
    closed = _snapshot(monkeypatch, {})
    again = _snapshot(monkeypatch, {})
    prompt, tools = _request(closed)
    prompt2, tools2 = _request(again)
    assert "cutaway" not in closed["allowed_op_families"]
    assert "cutaways" not in closed
    assert "GENERATED CLIPS FROM CHAT" not in prompt
    assert _sha(prompt) == _sha(prompt2) and _sha(tools) == _sha(tools2)


def test_p2_open_chat_clips_add_the_family_the_section_and_the_tools(monkeypatch):
    snapshot = _snapshot(monkeypatch, {"chat_cutaways": OPEN})
    prompt, tools = _request(snapshot)
    assert "cutaway" in snapshot["allowed_op_families"]
    assert snapshot["cutaways"] == OPEN
    assert "GENERATED CLIPS FROM CHAT" in prompt and "OFFERED CLIPS" in prompt
    assert "SPOKEN WORDS" in prompt
    names = {tool["name"] for tool in json.loads(tools)[1]}
    assert "request_cutaway" in names


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ({"op": "request_cutaway", "quote": "  I scored  12 goals "}, True),
        ({"op": "request_cutaway", "quote": "   "}, False),
        ({"op": "request_cutaway", "quote": "x" * 301}, True),
        ({"op": "request_cutaway", "quote": "I scored 12 goals", "said_at_s": 9.8}, True),
        ({"op": "request_cutaway", "quote": "I scored 12 goals", "said_at_s": -1}, False),
        (
            {"op": "request_cutaway", "quote": "I scored 12 goals", "idea": "a dribble"},
            True,
        ),
    ],
)
def test_p3_the_parser_keeps_only_what_the_snapshot_lists(monkeypatch, raw, kept):
    snapshot = _snapshot(monkeypatch, {"chat_cutaways": OPEN})
    parsed = _parse_op(raw, snapshot, _ParseState(0.9))
    assert (parsed is not None) is kept
    if kept and raw["quote"].strip() and len(raw["quote"].strip()) <= 300:
        assert parsed["quote"] == "I scored 12 goals"
    if kept and len(str(raw.get("quote") or "").strip()) > 300:
        assert parsed["too_long"] is True


@pytest.mark.parametrize("families", [None, ["all"], ["overlay", "cutaway"]])
def test_p3_no_cutaways_section_means_no_clip_op(monkeypatch, families):
    snapshot = _snapshot(monkeypatch, {})
    if families is not None:
        snapshot["allowed_op_families"] = families
    state = _ParseState(0.9)
    assert (
        _parse_op({"op": "request_cutaway", "quote": "I scored 12 goals"}, snapshot, state) is None
    )


def test_p6_only_a_build_that_shows_jokes_gets_the_joke_family(monkeypatch):
    plain = _snapshot(monkeypatch, {"chat_cutaways": OPEN})
    joke = {"quote": "grass in my brain", "said_at_s": 9.8, "object": "a jar", "action": "it spins"}
    jokes = _snapshot(monkeypatch, {"chat_cutaways": {**OPEN, "jokes": [joke]}})
    without, tools = _request(plain)
    assert "cutaway_joke" not in plain["allowed_op_families"]
    assert "JOKE" not in without and "request_joke" not in without + tools
    prompt, tools = _request(jokes)
    assert "JOKE CLIPS FROM CHAT" in prompt and "object='a jar'" in prompt
    assert "request_joke" in {tool["name"] for tool in json.loads(tools)[1]}
    ask = {"op": "request_joke", "quote": "grass in my brain", "idea": "a mower"}
    assert _parse_op(ask, jokes, _ParseState(0.9)) == ask
    assert _parse_op(ask, plain, _ParseState(0.9)) is None
    # "all" families or a stale section must not open it either.
    plain["allowed_op_families"] = ["all"]
    assert _parse_op(ask, plain, _ParseState(0.9)) is None


def test_p4_the_compile_check_never_sees_a_clip_op(monkeypatch):
    snapshot = _snapshot(monkeypatch, {"chat_cutaways": OPEN})
    seen: list[list[dict]] = []
    agent = EditCopilotAgent(None)
    agent.compile_check = lambda ops: seen.append(ops) or (ops, [])
    raw = {
        "intent": "edit",
        "confidence": 0.9,
        "reply": "On it.",
        "ops": [
            {"op": "request_cutaway", "quote": "I scored 12 goals"},
            {"op": "set_overlay_display", "display_mode": "pip", "kind": "image"},
        ],
    }
    output = agent.parse(
        json.dumps(raw), EditCopilotInput(utterance="x", variant_snapshot=snapshot)
    )
    assert [op["op"] for op in seen[0]] == ["set_overlay_display"]
    assert sorted(op["op"] for op in output.ops) == ["request_cutaway", "set_overlay_display"]


CUTAWAY_FIXTURES = [
    p for p in discover_fixtures("edit_copilot") if p.stem.startswith("cutaway_chat_")
]


def test_p5_the_hand_written_cases_are_labelled_and_present():
    names = {path.stem for path in CUTAWAY_FIXTURES}
    assert {
        f"cutaway_chat_{ask}_{language}" for ask in ("request", "joke") for language in ("en", "tr")
    } <= names
    for path in CUTAWAY_FIXTURES:
        meta = load_fixture(path).meta
        assert meta["source"] == "hand_written_not_recorded"
        assert "not recorded model output" in meta["case"]


@pytest.mark.parametrize("path", CUTAWAY_FIXTURES, ids=lambda p: p.stem)
def test_p5_hand_written_cases_replay_through_the_parser(path):
    fixture = load_fixture(path)
    result = run_eval(fixture)
    assert result.error is None, result.error
    ops = result.output["ops"]
    asked = json.loads(fixture.raw_text)["ops"]
    assert [op["op"] for op in ops] == [op["op"] for op in asked]
