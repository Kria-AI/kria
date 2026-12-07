"""Catch wrong moments after trims, untrusted scores and inherited title effects."""

import pytest

from app.pipeline.guided_story import compile_proposal_execution_plan
from app.pipeline.unified_montage import BriefView, UnifiedClip, plan_unified_montage
from app.schemas.research import ResearchEvidence
from app.services.creation_text_composition import _lanes, creation_model_snapshot
from app.services.kria_editor_ops import apply_text_lane_ops
from app.services.researched_text import (
    ResearchUnavailable,
    design_windows,
    primary_evidence,
    research_windows,
)


def test_only_official_event_sources_survive():
    def report(host):
        return {"title": "uefa.com", "url": f"https://{host}/report"}

    evidence = ResearchEvidence(
        retrieved_at="2026-12-06",
        search_entry_html="Search",
        facts=[
            {
                "id": "game",
                "text": "Full time",
                "sources": [
                    report("www.uefa.com"),
                    report("uefa.com.example.org"),
                    report("fakeuefa.com"),
                ],
            }
        ],
    )
    assert [s.url for s in primary_evidence(evidence).facts[0].sources] == [
        "https://www.uefa.com/report"
    ]
    evidence.facts[0].sources.pop(0)
    with pytest.raises(ResearchUnavailable):
        primary_evidence(evidence)


@pytest.mark.parametrize("design", [None, "A2", "B1"])
def test_one_continuous_upload_has_local_evidence_for_different_parts(design):
    clip = UnifiedClip(
        media_id="race",
        proxy_path="analysis-proxy-race.mp4",
        generation="1",
        duration_s=40,
        analysis={
            "understanding": {
                "summary": "A race from the stands",
                "notable_moments": [
                    {"start_s": 0, "end_s": 4, "description": "parking lot"},
                    {"start_s": 14, "end_s": 20, "description": "runners at the start"},
                    {"start_s": 30, "end_s": 38, "description": "finish clock"},
                ],
            }
        },
    )
    proposal = plan_unified_montage([clip], BriefView(target_duration_s=40)).snapshot
    _, slots = _lanes(compile_proposal_execution_plan(proposal))
    slots[0].update(
        source_start_s=6, source_end_s=38, output_start_s=0, output_end_s=16, duration_s=16
    )
    model = creation_model_snapshot(
        proposal, texts=[], slots=slots, constraints={}, text_requirements=None
    )
    windows = design_windows(model, design) if design else research_windows(model)
    assert [(w["start_s"], w["end_s"]) for w in windows] == [(4, 7), (12, 16)]
    assert [w["seen"][0]["text"] for w in windows] == ["runners at the start", "finish clock"]
    assert all(w["media_ids"] == ["race"] for w in windows)


def test_automatic_research_rows_do_not_repeat_title_treatment():
    title = {
        "id": "title",
        "text": "Race day",
        "role": "generative_intro",
        "effect": "fade-in",
        "stroke_width": 5,
        "start_s": 0,
        "end_s": 3,
        "animation_phases": {"entrance": "fade"},
    }
    op = {
        "op": "add_text",
        "text": "The final lap",
        "start_s": 8,
        "end_s": 12,
        "research": {"version": 1},
    }
    state = apply_text_lane_ops([title], [], [op])
    assert state.text[0]["stroke_width"] == 5
    row = state.text[-1]
    assert (
        row.get("stroke_width", 0) == 0
        and row["effect"] == "static"
        and not row.get("animation_phases")
    )
    styled = apply_text_lane_ops(
        [title], [], [{**op, "patch": {"stroke_width": 3, "effect": "fade-in"}}]
    )
    assert styled.text[-1]["stroke_width"] == 3 and styled.text[-1]["effect"] == "fade-in"
