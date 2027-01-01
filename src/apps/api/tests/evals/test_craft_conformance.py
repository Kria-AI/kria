"""Craft prompt injection, review schema, stamps, and off-mode identity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents._schemas.creator_agent import ResolvedCreatorManifest
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.agents.edit_director import EditDirectorAgent, EditDirectorInput
from app.agents.main_creator import MAIN_CREATOR_PROMPT_SOURCES, MainCreatorAgent, MainCreatorInput
from app.agents.montage_reviewer import (
    MontageReviewAgent,
    MontageReviewInput,
    MontageReviewOutput,
)
from app.agents.sfx_placement import SfxCatalogEffect, SfxPlacementAgent, SfxPlacementInput
from app.agents.slide_post_composer import (
    SlidePostComposerAgent,
    SlidePostComposerInput,
    SlidePostMediaItem,
)
from app.config import settings
from app.pipeline.craft_rules import (
    compiled_block_paths,
    craft_rules_hash,
    load_craft_block,
)
from app.pipeline.craft_validators import build_craft_review
from app.pipeline.glossary import FORMATS
from app.pipeline.template_cache import compute_text_overlay_version
from app.pipeline.unified_montage import BriefView, UnifiedClip, plan_unified_montage
from app.schemas.edit_proposal import EditProposalSnapshot
from app.tasks.creator_quality_review import _craft_review_telemetry
from app.tasks.edit_proposal_build import _montage_review_feedback


def _manifest(**changes) -> ResolvedCreatorManifest:
    base = dict(
        item_id="00000000-0000-0000-0000-000000000001",
        edit_format="montage",
        render_program="guided",
        media=[],
        capabilities={},
        context_hash="a" * 64,
        manifest_hash="b" * 64,
    )
    base.update(changes)
    return ResolvedCreatorManifest(**base)


def _clip(index: int) -> UnifiedClip:
    return UnifiedClip(
        media_id=f"c{index}",
        proxy_path=f"users/u/analysis-proxy-c{index}.mp4",
        generation="1",
        duration_s=8.0,
        width=1080,
        height=1920,
    )


def test_prompt_sources_include_craft_registry_and_blocks():
    assert "assets/glossary/craft_rules.json" in MAIN_CREATOR_PROMPT_SOURCES
    assert "app/agents/craft_blocks/cut_pacing/montage.md" in MAIN_CREATOR_PROMPT_SOURCES
    assert "app/agents/craft_blocks/title_caption/slider.md" in MAIN_CREATOR_PROMPT_SOURCES


def test_layer2_cache_key_folds_craft_rules_hash(monkeypatch):
    first = compute_text_overlay_version(force_layer2=True, settings_flag=False)
    monkeypatch.setattr("app.pipeline.craft_rules.craft_rules_hash", lambda: "ffffffffffff")
    second = compute_text_overlay_version(force_layer2=True, settings_flag=False)
    assert first != second
    assert craft_rules_hash()


def test_captured_prompts_contain_only_the_format_blocks(monkeypatch):
    monkeypatch.setattr(settings, "craft_rules_mode", "enforce")
    monkeypatch.setattr(settings, "craft_prompt_blocks_enabled", True)
    cases = [
        ("montage", _manifest(edit_format="montage"), {"edit_format": "montage"}),
        ("voiceover", _manifest(edit_format="narrated"), {"edit_format": "narrated"}),
        ("talk_to_camera", _manifest(edit_format="subtitled"), {"edit_format": "subtitled"}),
        (
            "lipsync",
            _manifest(edit_format="montage", chosen_format="lipsync"),
            {"chosen_format": "lipsync"},
        ),
        ("slider", _manifest(edit_format="slides"), {"surface": "slide_post"}),
    ]
    for fmt, manifest, snapshot in cases:
        creator = MainCreatorAgent(object()).render_prompt(
            MainCreatorInput(user_message="cut this", capability_manifest=manifest)
        )
        copilot = EditCopilotAgent(object()).rules_prompt(
            EditCopilotInput(variant_snapshot=snapshot)
        )
        director = EditDirectorAgent(object()).render_prompt(
            EditDirectorInput(variant_snapshot=snapshot)
        )
        for stage, prompt in (
            ("cut_pacing", creator),
            ("title_caption", creator),
            ("cut_pacing", copilot),
            ("transition", copilot),
            ("transition", director),
        ):
            block = load_craft_block(stage, fmt)
            if block:
                assert block in prompt
            for other in FORMATS:
                if other == fmt:
                    continue
                alien = load_craft_block(stage, other)
                if alien and alien != block:
                    assert alien not in prompt
    slider = SlidePostComposerAgent(object()).render_prompt(
        SlidePostComposerInput(media=[SlidePostMediaItem(id="a", description="a street")])
    )
    assert load_craft_block("title_caption", "slider") in slider
    assert load_craft_block("title_caption", "montage") not in slider
    sfx = SfxPlacementAgent(object()).render_prompt(
        SfxPlacementInput(
            moments=[{"start_s": 0.0, "end_s": 1.0, "description": "a pan hit"}],
            effects=[SfxCatalogEffect(effect_id="tick", name="tick")],
            duration_s=4.0,
            edit_format="montage",
        )
    )
    assert load_craft_block("audio_sfx", "montage") in sfx
    assert "whooshes on motion or transitions" not in sfx
    review = MontageReviewAgent(object()).render_prompt(
        MontageReviewInput(
            file_uri="files/a",
            source_media_id="a",
            source_duration_s=8,
            proposed_cuts=[
                {
                    "cut_id": "cut-1",
                    "media_id": "a",
                    "source_start_s": 0,
                    "source_end_s": 1,
                    "output_duration_s": 1,
                }
            ],
        )
    )
    assert load_craft_block("cut_pacing", "montage") in review
    assert "carrier" in review
    director_txt = Path("prompts/edit_director.txt").read_text(encoding="utf-8")
    sfx_txt = Path("prompts/sfx_placement.txt").read_text(encoding="utf-8")
    assert "flash for a sharp reveal" not in director_txt
    assert "never suggest flash or speed ramps unasked" in director_txt
    assert "whooshes on motion or transitions, risers into reveals" not in sfx_txt
    assert "no synthetic whooshes or risers unless the creator asked" in sfx_txt


def _every_craft_prompt() -> dict[str, str]:
    """One rendered prompt for each agent that craft rules can change."""
    snapshot = {"edit_format": "montage"}
    cut = {
        "cut_id": "cut-1",
        "media_id": "a",
        "source_start_s": 0,
        "source_end_s": 1,
        "output_duration_s": 1,
    }
    return {
        "main_creator": MainCreatorAgent(object()).render_prompt(
            MainCreatorInput(user_message="cut this", capability_manifest=_manifest())
        ),
        "edit_copilot": EditCopilotAgent(object()).rules_prompt(
            EditCopilotInput(variant_snapshot=snapshot)
        ),
        "edit_director": EditDirectorAgent(object()).render_prompt(
            EditDirectorInput(variant_snapshot=snapshot)
        ),
        "slide_post_composer": SlidePostComposerAgent(object()).render_prompt(
            SlidePostComposerInput(media=[SlidePostMediaItem(id="a", description="a street")])
        ),
        "sfx_placement": SfxPlacementAgent(object()).render_prompt(
            SfxPlacementInput(
                moments=[{"start_s": 0.0, "end_s": 1.0, "description": "a pan hit"}],
                effects=[SfxCatalogEffect(effect_id="tick", name="tick")],
                duration_s=4.0,
                edit_format="montage",
            )
        ),
        "montage_review": MontageReviewAgent(object()).render_prompt(
            MontageReviewInput(
                file_uri="files/a", source_media_id="a", source_duration_s=8, proposed_cuts=[cut]
            )
        ),
    }


def test_shadow_sends_the_same_prompts_as_off(monkeypatch):
    """Shadow only observes. A changed prompt changes what creators get before enforce is on."""
    monkeypatch.setattr(settings, "craft_prompt_blocks_enabled", True)
    monkeypatch.setattr(settings, "craft_rules_mode", "off")
    off = _every_craft_prompt()
    monkeypatch.setattr(settings, "craft_rules_mode", "shadow")
    assert _every_craft_prompt() == off
    assert not any("carrier" in prompt for prompt in off.values())
    monkeypatch.setattr(settings, "craft_rules_mode", "enforce")
    enforced = _every_craft_prompt()
    assert [name for name in off if enforced[name] == off[name]] == []
    monkeypatch.setattr(settings, "craft_prompt_blocks_enabled", False)
    assert _every_craft_prompt() == off


def test_off_mode_prompts_match_the_glossary_base(monkeypatch):
    monkeypatch.setattr(settings, "craft_rules_mode", "off")
    snapshot = {"edit_format": "montage"}
    director = EditDirectorAgent(object()).render_prompt(
        EditDirectorInput(variant_snapshot=snapshot)
    )
    assert "flash for a sharp reveal" in director
    assert load_craft_block("transition", "montage") not in director
    sfx = SfxPlacementAgent(object()).render_prompt(
        SfxPlacementInput(
            moments=[{"start_s": 0.0, "end_s": 1.0, "description": "a pan hit"}],
            effects=[SfxCatalogEffect(effect_id="tick", name="tick")],
            duration_s=4.0,
        )
    )
    assert "whooshes on motion or transitions, risers into reveals" in sfx
    assert load_craft_block("audio_sfx", "montage") not in sfx
    creator = MainCreatorAgent(object()).render_prompt(
        MainCreatorInput(user_message="cut this", capability_manifest=_manifest())
    )
    assert load_craft_block("cut_pacing", "montage") not in creator
    plan = plan_unified_montage([_clip(i) for i in range(6)], BriefView())
    receipt = plan.record()
    assert "craft" not in receipt
    assert receipt["glossary"]["hash"]


def test_receipts_carry_craft_stamp_and_snapshot_schema_is_unchanged(monkeypatch):
    monkeypatch.setattr(settings, "craft_rules_mode", "shadow")
    plan = plan_unified_montage([_clip(i) for i in range(6)], BriefView())
    receipt = plan.record()
    assert receipt["craft"]["hash"] == craft_rules_hash()
    assert receipt["craft"]["mode"] == "shadow"
    assert "craft" not in EditProposalSnapshot.model_fields
    from app.pipeline.agents.gemini_analyzer import TemplateRecipe

    recipe = TemplateRecipe(
        shot_count=0,
        total_duration_s=0.0,
        hook_duration_s=0.0,
        slots=[],
        copy_tone="",
        caption_style="",
    )
    assert recipe.craft["hash"] == craft_rules_hash()


def test_old_montage_review_fixtures_parse_without_joins():
    agent = MontageReviewAgent(None)  # type: ignore[arg-type]
    payload = {
        "overall_score": 8,
        "needs_replan": False,
        "cut_reviews": [
            {
                "cut_id": "cut-1",
                "keep": True,
                "quality_score": 8,
                "observed_action": "shot",
                "feedback": "ok",
            }
        ],
        "summary": "strong",
    }
    output = agent.parse(
        json.dumps(payload),
        MontageReviewInput(
            file_uri="files/a",
            source_media_id="a",
            source_duration_s=8,
            proposed_cuts=[
                {
                    "cut_id": "cut-1",
                    "media_id": "a",
                    "source_start_s": 0,
                    "source_end_s": 1,
                    "output_duration_s": 1,
                }
            ],
        ),
    )
    assert output.joins == []


def _review_with_a_bare_join(**overrides):
    return MontageReviewOutput(
        overall_score=9,
        needs_replan=False,
        cut_reviews=[
            {
                "cut_id": "cut-1",
                "quality_score": 9,
                "keep": True,
                "observed_action": "a ferry leaves",
                "feedback": "clear",
            }
        ],
        summary="joins",
        joins=[{"after_cut_id": "cut-1", "carrier": "none", "note": "no carrier"}],
        **overrides,
    )


def test_join_failure_feeds_the_single_replan_feedback_path(monkeypatch):
    monkeypatch.setattr(settings, "craft_rules_mode", "enforce")
    feedback = _montage_review_feedback([("src", _review_with_a_bare_join())])
    assert "no carrier" in feedback
    assert feedback.count("visual reviewer") == 1


@pytest.mark.parametrize("mode", ["shadow", "off"])
def test_a_join_failure_never_replans_outside_enforce(monkeypatch, mode):
    """Shadow changes no plan, so a bare join must not start the paid second plan."""
    monkeypatch.setattr(settings, "craft_rules_mode", mode)
    assert _montage_review_feedback([("src", _review_with_a_bare_join())]) == ""


def test_craft_review_fills_steps_from_layer2_results():
    validators = [
        {"check": "blunt_silence_cutoff", "status": "pass", "evidence": {"end_fade_s": 0.5}},
        {"check": "sfx_fights_action", "status": "pass", "evidence": {}},
        {"check": "legibility_floor", "status": "pass", "evidence": {"verdict": "pass"}},
        {
            "check": "payoff_hold",
            "status": "advisory",
            "evidence": {"payoff_hold_s": 1.2},
        },
        {"check": "frame0_preamble", "status": "pass", "evidence": {"frames": 1}},
    ]
    review = build_craft_review(
        fmt="montage",
        validators=validators,
        joins=[{"after_cut_id": "c0", "carrier": "direction", "note": "walkway leads forward"}],
        frames_checked_s=[0.0],
    )
    assert review["steps"]["cut_join"]["status"] == "pass"
    assert review["steps"]["solo_audio"]["status"] == "pass"
    assert review["steps"]["legibility"]["status"] == "pass"
    assert review["steps"]["payoff"]["status"] == "advisory"
    assert review["steps"]["payoff"]["payoff_hold_s"] == 1.2


def test_craft_review_schema_and_final_video_keys_unchanged():
    review = build_craft_review(fmt="montage", validators=[], joins=[])
    assert set(review["steps"]) == {"cut_join", "solo_audio", "legibility", "payoff"}
    assert review["steps"]["solo_audio"]["status"] == "skipped"
    assert review["steps"]["solo_audio"]["reason"] == "solo_audio_inputs_missing"
    text = (Path(__file__).parent / "rubrics" / "final_video.md").read_text(encoding="utf-8")
    for key in (
        "hook_strength",
        "text_legibility_and_timing",
        "looks_filmed_not_templated",
        "overall_quality",
        "transition_continuity",
        "optional_overlay_sfx_quality",
        "speech_cut_integrity",
    ):
        assert key in text
    telemetry = _craft_review_telemetry({"edit_format": "montage"}, object())
    assert "craft_review" in telemetry
    assert "scores" not in telemetry


def test_join_failure_replans_once_and_does_not_review_again():
    source = Path(__file__).resolve().parents[2] / "app" / "tasks" / "edit_proposal_build.py"
    text = source.read_text(encoding="utf-8")
    start = text.index('if output is not None and brief.direction == "fast_montage":')
    end = text.index("# EditProposalAgent.parse()", start)
    block = text[start:end]
    assert block.count("_review_authored_montage(") == 1
    assert block.count("review_feedback=review_feedback") == 1
    assert "montage_replanned_after_visual_review" in block


def test_montage_receipt_validators_see_the_planned_cuts(monkeypatch):
    monkeypatch.setattr(settings, "craft_rules_mode", "shadow")
    plan = plan_unified_montage([_clip(i) for i in range(6)], BriefView())
    receipt = plan.record()
    assert receipt["craft"]["validators"]
    assert any(row["check"] == "flat_rate_pacing" for row in receipt["craft"]["validators"])
    assert len(plan.snapshot.fast_cuts or []) >= 1


def test_compiled_block_inventory_covers_injected_stages():
    paths = compiled_block_paths()
    assert ("cut_pacing", "montage") in paths
    assert ("audio_sfx", "lipsync") in paths
    assert ("title_caption", "slider") in paths
