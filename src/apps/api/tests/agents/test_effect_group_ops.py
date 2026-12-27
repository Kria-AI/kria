"""One part of a moment in the copilot (KRI-1819): the gate, the parser, the tools, and today's
request where it is closed. What a turn then writes: ``test_effect_group_chat_postgres.py``.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from app.agents import copilot_tools
from app.agents.copilot_tools import ToolsEditCopilotAgent
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput, _parse_op, _ParseState
from app.kria import plan_review
from app.services.effect_group_edits import FIELDS
from app.services.kria_editor_ops import build_editor_snapshot, project_editor_draft
from tests.evals.runners.eval_runner import discover_fixtures, load_fixture, run_eval
from tests.routes.test_phone_chat_overlay_edit import _rendered_job

FIXTURES = [p for p in discover_fixtures("edit_copilot") if p.stem.startswith("effect_group_")]


def _moments() -> list[dict]:
    path = next(p for p in FIXTURES if p.stem == "effect_group_background_en")
    data = json.loads(Path(path).read_text())
    return copy.deepcopy(data["input"]["variant_snapshot"]["effect_groups"])


def _snapshot(monkeypatch, context: dict) -> dict:  # noqa: ANN001
    job = _rendered_job(monkeypatch, fullscreen=True)
    base = project_editor_draft(job.assembly_plan["variants"][0], {}, job)
    return build_editor_snapshot(job, base, clip_context=context)


def _request(snapshot: dict) -> tuple[str, str, list[dict]]:
    asked = EditCopilotInput(utterance="make the title red", variant_snapshot=snapshot)
    request = ToolsEditCopilotAgent(None).tool_request(asked)
    tools = [tool.model_dump() for tool in request.tools]
    return EditCopilotAgent(None).render_prompt(asked), request.system, tools


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def test_28_a_closed_account_sends_the_request_it_sent_before(monkeypatch):
    """The other half is `test_fixture_prompt_pins`: every recorded prompt keeps its hash."""
    closed = _snapshot(monkeypatch, {})
    prompt, system, tools = _request(closed)
    assert "effect_groups" not in closed
    assert "effect_group" not in closed["allowed_op_families"]
    told = json.dumps([prompt, system, tools])
    assert "patch_group_child" not in told and "GENERATED MOMENTS" not in told

    # Opening it only adds: with the section and its rules taken out again, the prompt is the same.
    opened = _snapshot(monkeypatch, {"effect_groups": _moments()})
    assert {key: opened[key] for key in closed if key != "allowed_op_families"} == {
        key: closed[key] for key in closed if key != "allowed_op_families"
    }
    more = _request(opened)[2]
    kept = [tool for tool in more if tool["name"] not in {"patch_group_child", "reply"}]
    assert _hash(kept) == _hash([tool for tool in tools if tool["name"] != "reply"])


def test_an_open_account_reads_each_part_with_what_it_has_now(monkeypatch):
    prompt, _system, tools = _request(_snapshot(monkeypatch, {"effect_groups": _moments()}))
    assert "GENERATED MOMENTS (one part at a time)" in prompt
    assert "group_id='opening' kind=illustrated_title start_s=0.000 end_s=3.000" in prompt
    title = next(line for line in prompt.splitlines() if "role=title" in line)
    assert "text='Lisbon'" in title and "x_frac=0.5 y_frac=0.3" in title
    assert "gain" not in title
    assert "new_version_only=image" in next(
        line for line in prompt.splitlines() if "role=picture" in line
    )
    tool = next(tool for tool in tools if tool["name"] == "patch_group_child")
    assert set(tool["parameters"]["properties"]["patch"]["properties"]) == set(FIELDS)
    assert copilot_tools.patch_fields()["patch_group_child"] == set(FIELDS)


@pytest.mark.parametrize(
    ("part", "patch", "reason"),
    [
        ("title", {"color": "#FF0000"}, None),
        ("title", {"gain": 0.2}, "capability_unavailable"),
        ("picture", {"image": "night"}, "capability_unavailable"),
        ("picture", {"framing": {"portrait": {"zoom": 2}}, "image": "x"}, "capability_unavailable"),
        ("picture", {"framing": {"portrait": {"zoom": 2}}}, "capability_unavailable"),
        ("title", {}, "invalid_value"),
        ("title", "red", "invalid_value"),
        ("nobody", {"color": "#FF0000"}, "invalid_value"),
    ],
)
def test_17_the_parser_keeps_only_what_the_part_offers(monkeypatch, part, patch, reason):
    snapshot = _snapshot(monkeypatch, {"effect_groups": _moments()})
    state = _ParseState(0.9)
    raw = {"op": "patch_group_child", "group_id": "opening", "child_id": part, "patch": patch}
    parsed = _parse_op(raw, snapshot, state)
    assert (parsed is None) is (reason is not None)
    if reason == "capability_unavailable":
        assert [item["reason"] for item in state.rejection_reasons] == [reason]
        assert state.reply_notes


@pytest.mark.parametrize("families", [None, [], ["all"], ["effect_group"]])
def test_28_without_the_section_there_is_no_such_operation(monkeypatch, families):
    snapshot = _snapshot(monkeypatch, {})
    if families is not None:
        snapshot["allowed_op_families"] = families
    raw = {"group_id": "opening", "child_id": "title", "patch": {"color": "#FF0000"}}
    assert _parse_op({"op": "patch_group_child", **raw}, snapshot, _ParseState(0.9)) is None
    assert "patch_group_child" not in {tool["name"] for tool in _request(snapshot)[2]}


def test_a_section_edit_never_carries_a_moment():
    assert "patch_group_child" in plan_review.NEVER_IN_SCOPE


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_the_hand_written_cases_replay_through_the_parser(path):
    fixture = load_fixture(path)
    assert fixture.meta["source"] == "hand_written_not_recorded"
    assert "not recorded model output" in fixture.meta["case"]
    result = run_eval(fixture)
    assert result.error is None, result.error
    told = {
        "effect_group_new_pixels_en": "New version",
        "effect_group_zoom_tr": "can't change the framing",
    }.get(path.stem)
    assert result.output["ops"] == ([] if told else json.loads(fixture.raw_text)["ops"])
    if told:
        assert told in result.output["reply"]
        assert "On it" not in result.output["reply"]


def test_the_cases_cover_the_three_languages():
    assert {path.stem.rsplit("_", 1)[1] for path in FIXTURES} == {"en", "tr", "de"}
