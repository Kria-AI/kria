"""Replay gate for nova.plan.scene_proposer (KRI-1708). Replay only, no network, no spend.

Ten real Talking transcripts (5 English, 5 Turkish) with hand-authored model answers, plus one
bad answer per row of the failure list (docs/pipelines/scene-ideas.md). See scene_ideas_replay.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.agents.scene_proposer import SceneProposerAgent, SceneProposerOutput
from app.pipeline.phone_talking_cutaways import HOOK_FREE_S
from app.services.scene_ideas import SceneClip, build_input, propose_scene_ideas

from .scene_ideas_replay import (
    CONTROLS,
    build_report,
    load_real_brief,
    load_real_clips,
    load_talks,
    load_words,
    run_control,
    run_talk_report,
)

TALKS = load_talks()


def test_ten_real_transcripts_five_per_language() -> None:
    assert len(TALKS) == 10
    assert sorted(t["language"] for t in TALKS) == ["en"] * 5 + ["tr"] * 5
    for talk in TALKS:
        assert len(load_words(talk["source"])) >= 20, talk["id"]


@pytest.mark.parametrize("talk", TALKS, ids=lambda t: t["id"])
def test_talk_ideas_quote_real_words_at_the_right_time(talk) -> None:
    report = run_talk_report(talk)
    assert report["passed"], report["problems"]
    for idea in report["ideas"]:
        assert idea["quote"] and idea["quote_end_s"] > idea["quote_start_s"]


def test_a_transcript_with_nothing_to_show_returns_no_ideas() -> None:
    quiet = [t for t in TALKS if not t["answer"]["ideas"]]
    assert {t["language"] for t in quiet} == {"en", "tr"}
    for talk in quiet:
        report = run_talk_report(talk)
        assert report["passed"] and report["ideas"] == [] and report["dropped"] == []


@pytest.mark.parametrize("control", CONTROLS, ids=lambda c: f"{c.failure}-{c.id}")
def test_failure_list_control(control) -> None:
    result = run_control(control)
    assert result.passed, result.problems


def test_every_failure_row_has_a_control() -> None:
    covered = {c.failure for c in CONTROLS}
    assert covered >= {"F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F12", "F13"}


@pytest.mark.parametrize("talk", TALKS, ids=lambda t: t["id"])
def test_prompt_renders_every_sentence_and_the_language_line(talk) -> None:
    scene_input = build_input(
        load_words(talk["source"]), take_s=talk["take_s"], language=talk["language"]
    )
    prompt = SceneProposerAgent(None).render_prompt(scene_input)
    for sentence in scene_input.sentences:
        assert f"{sentence.id} | " in prompt
    assert ("Creator chat language" in prompt) == (talk["language"] == "tr")
    for sentence in scene_input.sentences:
        if sentence.e <= HOOK_FREE_S:
            assert not sentence.cover and not sentence.segment, sentence.id


def test_clips_and_brief_reach_the_model_but_not_the_traces() -> None:
    talk = next(t for t in TALKS if t["id"] == "en_curvan_fashion_show")
    brief, request = load_real_brief()
    clips = load_real_clips()
    seen = []

    def run(scene_input):
        seen.append(scene_input)
        return SceneProposerOutput()

    result = propose_scene_ideas(
        load_words(talk["source"]),
        take_s=talk["take_s"],
        language="en",
        brief=brief,
        request=request,
        clips=[SceneClip(c["media_id"], c["analysis"], c["kind"]) for c in clips],
        run_agent=run,
    )
    assert result.ideas == () and result.skipped is None
    (scene_input,) = seen
    agent = SceneProposerAgent(None)
    prompt = agent.render_prompt(scene_input)
    assert "green screen" in prompt and "Cut the pauses and the sentence I restarted" in prompt
    assert "A man with a beard stands on a bus" in prompt
    assert "Now we'll we'll take the bus" not in prompt, "a clip's own transcript is not sent"
    assert {v["id"] for v in scene_input.clips} <= {c["media_id"] for c in clips}
    traced = json.dumps(agent.project_input_for_observability(scene_input.model_dump()))
    assert "green screen" not in traced and "bearded" not in traced and "Lumo" not in traced


def test_report_passes() -> None:
    report = build_report()
    if target := os.environ.get("SCENE_IDEAS_REPORT"):
        Path(target).write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    assert report["passed"], [
        (r["id"], r["problems"]) for r in report["talks"] + report["controls"] if not r["passed"]
    ]
