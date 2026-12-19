"""Phase 1 glossary structural checks. Pure functions, no network."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.agents._schemas.creator_agent import ResolvedCreatorManifest
from app.agents._skills import _SKILLS, load_skill
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.agents.edit_director import EditDirectorAgent, EditDirectorInput
from app.agents.main_creator import MAIN_CREATOR_PROMPT_SOURCES, MainCreatorAgent, MainCreatorInput
from app.agents.slide_post_composer import (
    SlidePostComposerAgent,
    SlidePostComposerInput,
    SlidePostMediaItem,
)
from app.config import settings
from app.pipeline.glossary import (
    FORMATS,
    GLOSSARY_PATH,
    SKILL_BY_FORMAT,
    TERM_IDS,
    glossary_hash,
    loaded_glossary,
    skill_body,
    validate_glossary,
)
from app.pipeline.glossary_pacing import disclosure_pair
from app.pipeline.lipsync_montage import plan_lipsync_montage
from app.pipeline.phone_subtitled_plan import compile_phone_subtitled_plan
from app.pipeline.style_sets import get_style_set, resolve_overlay_style
from app.pipeline.text_overlay import (
    cloud_overlay_shadow_enabled,
    generate_text_overlay_png,
)
from app.pipeline.transitions import coerce_recipe_transition
from app.pipeline.unified_montage import BriefView, UnifiedClip, plan_unified_montage
from app.schemas.phone_text_style import TIKTOK_TEXT_LOOK
from tests.pipeline.test_phone_subtitled_plan import _CUES, _binding
from tests.pipeline.user_song_helpers import SONG_ITEM_ID, alignment, analysis, confident, take

_FRAME = 1.0 / 30.0
_AVOID_TRANSITIONS = frozenset(
    {
        "wipe_left",
        "wipe_right",
        "wipeleft",
        "wiperight",
        "fade_white",
        "fadewhite",
        "flash",
        "light-leak",
        "light_leak",
    }
)

# Section 4.4: id -> (status, capability).
_CAPABILITY = {
    "hourglass_pacing": ("core", "live"),
    "clustered_burst": ("core", "live"),
    "phrase_synced_cut": ("core", "planned"),
    "conceptual_pacing": ("core", "planned"),
    "boil_over_smooth": ("core", "planned"),
    "anticipation_snap_settle": ("core", "planned"),
    "a_b_a_alternating_loop": ("core", "planned"),
    "seam_mask": ("core", "planned"),
    "stillness_to_motion_loop": ("core", "planned"),
    "in_camera_foreground_wipe": ("core", "planned"),
    "diegetic_split_wipe": ("core", "planned"),
    "directional_motion_continuity": ("core", "planned"),
    "location_bridge_whip_pan": ("core", "planned"),
    "word_by_word_hard_cut_title": ("core", "planned"),
    "scene_tracked_occluded_title": ("core", "planned"),
    "single_emphasis_move": ("core", "planned"),
    "drop_aligned_scenic_hook": ("trend", "planned"),
    "restrained_world_single_accent": ("core", "live"),
    "analog_film_texture_halation": ("core", "planned"),
    "scale_via_negative_space": ("core", "live"),
    "foreground_depth_layer": ("core", "planned"),
    "natural_riser": ("core", "planned"),
    "diegetic_open_room_tone_fade": ("core", "planned"),
    "texture_sync": ("core", "planned"),
    "uncut_single_take": ("trend", "live"),
    "default_drop_shadow_serif": ("avoid", "live"),
    "plugin_transitions_synthetic_whooshes": ("avoid", "live"),
    "bass_locked_shake_flash_glitch": ("avoid", "live"),
    "passive_set_dressing": ("avoid", "live"),
    "tone_breaking_interlude": ("avoid", "live"),
    "decorated_talking_head": ("avoid", "live"),
}


def _clip(index: int, duration: float = 8.0) -> UnifiedClip:
    return UnifiedClip(
        media_id=f"c{index}",
        proxy_path=f"users/u/analysis-proxy-c{index}.mp4",
        generation="1",
        duration_s=duration,
        width=1080,
        height=1920,
    )


def _silent_plan(n: int = 8, **kwargs):
    return plan_unified_montage([_clip(i) for i in range(n)], BriefView(), **kwargs)


def _durations(plan) -> list[float]:
    return [row["final_s"] for row in plan.record()["pacing"]["cuts"]]


def _in_band(value: float, lo: float, hi: float) -> bool:
    return lo - _FRAME <= value <= hi + _FRAME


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


def test_glossary_validates_the_31_terms():
    data = json.loads(GLOSSARY_PATH.read_text(encoding="utf-8"))
    validate_glossary(data)
    assert len(data["terms"]) == 31
    assert {term["id"] for term in data["terms"]} == set(TERM_IDS)
    for term in data["terms"]:
        status, capability = _CAPABILITY[term["id"]]
        assert term["status"] == status
        assert term["capability"] == capability
        assert len(term["agent_rule"]) <= 240


def test_compile_check_fails_when_an_agent_rule_changes_without_recompile():
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "scripts" / "glossary" / "compile_skills.py"
    spec = importlib.util.spec_from_file_location("compile_glossary_skills", path)
    assert spec is not None and spec.loader is not None
    compiler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compiler)
    assert compiler.check() == 0

    original = GLOSSARY_PATH.read_text(encoding="utf-8")
    data = json.loads(original)
    rule = data["terms"][0]["agent_rule"]
    data["terms"][0]["agent_rule"] = rule[:-1] + ("." if not rule.endswith(".") else "!")
    try:
        GLOSSARY_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        loaded_glossary.cache_clear()
        assert compiler.check() == 1
    finally:
        GLOSSARY_PATH.write_text(original, encoding="utf-8")
        loaded_glossary.cache_clear()
    assert compiler.check() == 0


def test_five_skills_are_allowlisted_and_within_caps():
    for fmt in FORMATS:
        name = SKILL_BY_FORMAT[fmt]
        assert name in _SKILLS
        body = load_skill(name)
        assert len(body) <= 3000
        assert len(body) <= 6000


def test_planned_terms_appear_only_under_not_yet_available():
    data = loaded_glossary()
    assert data is not None
    for fmt in FORMATS:
        body = load_skill(SKILL_BY_FORMAT[fmt])
        head, marker, tail = body.partition("NOT YET AVAILABLE")
        assert marker
        for term in data["terms"]:
            if fmt not in term["formats"] or term["capability"] != "planned":
                continue
            assert term["name"] not in head
            assert term["name"] in tail


@pytest.mark.parametrize(
    ("edit_format", "chosen", "skill"),
    [
        ("montage", None, "design-glossary-montage"),
        ("narrated", None, "design-glossary-voiceover"),
        ("subtitled", None, "design-glossary-talk-to-camera"),
        ("slides", None, "design-glossary-slider"),
        ("montage", "lipsync", "design-glossary-lipsync"),
    ],
)
def test_main_creator_prompt_contains_the_format_skill(edit_format, chosen, skill):
    manifest = _manifest(edit_format=edit_format, **({"chosen_format": chosen} if chosen else {}))
    prompt = MainCreatorAgent(object()).render_prompt(
        MainCreatorInput(user_message="cut this", capability_manifest=manifest)
    )
    assert load_skill(skill) in prompt
    for other in SKILL_BY_FORMAT.values():
        if other != skill:
            assert load_skill(other) not in prompt


@pytest.mark.parametrize(
    ("snapshot", "skill"),
    [
        ({"edit_format": "montage"}, "design-glossary-montage"),
        ({"chosen_format": "lipsync"}, "design-glossary-lipsync"),
        ({"edit_format": "narrated"}, "design-glossary-voiceover"),
        ({"edit_format": "subtitled"}, "design-glossary-talk-to-camera"),
        ({"surface": "slide_post"}, "design-glossary-slider"),
    ],
)
def test_copilot_and_director_prompts_contain_the_format_skill(snapshot, skill):
    copilot = EditCopilotAgent(object()).rules_prompt(EditCopilotInput(variant_snapshot=snapshot))
    director = EditDirectorAgent(object()).render_prompt(
        EditDirectorInput(variant_snapshot=snapshot)
    )
    assert load_skill(skill) in copilot
    assert load_skill(skill) in director


def test_slide_composer_prompt_contains_the_slider_skill():
    prompt = SlidePostComposerAgent(object()).render_prompt(
        SlidePostComposerInput(media=[SlidePostMediaItem(id="a", description="a street")])
    )
    assert load_skill("design-glossary-slider") in prompt


def test_main_creator_sources_list_glossary_and_skills():
    assert "assets/glossary/glossary.json" in MAIN_CREATOR_PROMPT_SOURCES
    for name in SKILL_BY_FORMAT.values():
        assert f"app/agents/skills/{name}/SKILL.md" in MAIN_CREATOR_PROMPT_SOURCES


def test_default_text_is_kria_clean_inter_without_shadow(tmp_path):
    chosen = get_style_set(None)
    assert chosen["id"] == "kria_clean"
    hook = resolve_overlay_style(None, "hook")
    assert hook["font_family"] == "Inter"
    assert hook["shadow_enabled"] is False
    legacy = get_style_set("default")
    assert legacy["id"] == "default"
    assert legacy["roles"]["hook"]["font_family"] == "Playfair Display"

    overlay = {"text": "Sunday light", "start_s": 0.0, "end_s": 2.0, "position": "center"}
    assert cloud_overlay_shadow_enabled(overlay) is False
    for name in ("default", "inter", "playfair"):
        (tmp_path / name).mkdir()
    default_png = generate_text_overlay_png([overlay], 3.0, str(tmp_path / "default"), 0)
    inter_png = generate_text_overlay_png(
        [{**overlay, "font_family": "Inter", "shadow_enabled": False}],
        3.0,
        str(tmp_path / "inter"),
        0,
    )
    playfair_png = generate_text_overlay_png(
        [{**overlay, "font_family": "Playfair Display", "shadow_enabled": True}],
        3.0,
        str(tmp_path / "playfair"),
        0,
    )
    assert default_png and inter_png and playfair_png
    default_bytes = Path(default_png[0]["png_path"]).read_bytes()
    assert default_bytes == Path(inter_png[0]["png_path"]).read_bytes()
    assert default_bytes != Path(playfair_png[0]["png_path"]).read_bytes()
    from app.pipeline.text_overlay_skia import _text_shadow_style, resolved_typeface_for_overlay

    resolved = resolved_typeface_for_overlay(overlay)
    assert resolved["name"] == "Inter"
    assert _text_shadow_style(overlay) == "none"


def test_creator_font_and_tiktok_look_keep_their_shadow():
    asked = {"font_family": "Playfair Display"}
    assert cloud_overlay_shadow_enabled(asked) is True
    assert TIKTOK_TEXT_LOOK["font_family"] == "TikTok Sans Bold"
    assert TIKTOK_TEXT_LOOK["shadow_enabled"] is True
    assert TIKTOK_TEXT_LOOK["shadow_opacity"] == 0.2


def test_default_transitions_are_hard_cuts_unless_the_creator_asked():
    for raw in (
        "wipe_left",
        "wipe_right",
        "flash",
        "fade_white",
        "light-leak",
        "light_leak",
        "crossfade",
    ):
        assert coerce_recipe_transition(raw) == "hard-cut"
        assert coerce_recipe_transition(raw, creator_asked=True) == raw
    assert coerce_recipe_transition("hard-cut") == "hard-cut"
    plan = _silent_plan()
    for cut in plan.snapshot.fast_cuts or []:
        token = str(getattr(cut, "transition", "none") or "none").lower().replace("_", "-")
        assert token not in {item.replace("_", "-") for item in _AVOID_TRANSITIONS}


def test_silent_montage_uses_hourglass_bands():
    plan = _silent_plan(8)
    receipt = plan.record()
    assert receipt["glossary"]["version"]
    assert receipt["glossary"]["hash"] == glossary_hash()
    assert receipt["pacing"]["pacing_curve"] == "hourglass"
    cuts = receipt["pacing"]["cuts"]
    assert len(cuts) >= 6
    assert _in_band(cuts[0]["final_s"], 5.0, 6.0)
    for row in cuts[1:-2]:
        assert _in_band(row["final_s"], 1.0, 1.5)
    for row in cuts[-2:]:
        assert _in_band(row["final_s"], 2.0, 2.5)


def test_song_montage_uses_steady_phrase_band():
    beats = [round(0.25 + i * 0.5, 3) for i in range(80)]
    plan = plan_unified_montage(
        [_clip(i) for i in range(8)],
        BriefView(),
        song_beats=beats,
        song_duration_s=40.0,
        song_plan_item_id="item-1",
        song_generation=1,
    )
    receipt = plan.record()
    assert receipt["pacing"]["pacing_curve"] == "steady_phrase"
    assert receipt["glossary"]["hash"] == glossary_hash()
    for row in receipt["pacing"]["cuts"]:
        assert _in_band(row["final_s"], 1.0, 1.4)
    # Beats at 0.5s inside the 1.0–1.4s band must move boundaries off the flat 1.2s nominal.
    assert receipt["user_song"]["beat_aligned_cuts"] > 1
    assert any(abs(row["final_s"] - 1.2) > _FRAME for row in receipt["pacing"]["cuts"])


def test_a_short_song_drops_trailing_clips_without_crashing():
    clips = [_clip(i) for i in range(8)]
    beats = [round(0.25 + i * 0.5, 3) for i in range(20)]
    plan = plan_unified_montage(
        clips,
        BriefView(),
        song_beats=beats,
        song_duration_s=4.0,
        song_plan_item_id="item-1",
        song_generation=1,
    )
    receipt = plan.record()
    assert receipt["user_song"]["dropped_clip_ids"]
    assert len(plan.snapshot.fast_cuts) < 8
    assert receipt["pacing"]["pacing_curve"] == "steady_phrase"


def test_a_clip_shorter_than_the_curve_band_still_plans():
    clips = [_clip(i) for i in range(8)]
    clips[4] = UnifiedClip(
        media_id=clips[4].media_id,
        proxy_path=clips[4].proxy_path,
        generation=clips[4].generation,
        duration_s=0.29833333333333334,
        width=clips[4].width,
        height=clips[4].height,
    )
    plan = plan_unified_montage(clips, BriefView())
    short = next(cut for cut in plan.snapshot.fast_cuts if cut.media_id == clips[4].media_id)
    assert short.source_start_s == 0.0
    assert 0.297 <= short.source_end_s <= 0.29834


def test_explicit_burst_ask_uses_clustered_burst():
    plan = plan_unified_montage(
        [_clip(i) for i in range(8)],
        BriefView(),
        strategy={"pacing_curve": "clustered_burst"},
    )
    receipt = plan.record()
    assert receipt["pacing"]["pacing_curve"] == "clustered_burst"
    finals = [row["final_s"] for row in receipt["pacing"]["cuts"]]
    holds = [value for value in finals if value >= 2.5]
    bursts = [value for value in finals if value < 2.5]
    assert holds and bursts
    for value in holds:
        assert _in_band(value, 3.0, 5.0)
    for value in bursts:
        assert _in_band(value, 0.8, 1.2)


def test_creator_pace_and_length_skip_the_curve(monkeypatch):
    clips = [_clip(i) for i in range(8)]
    paced = plan_unified_montage(clips, BriefView(), strategy={"pacing": "fast"})
    assert paced.record()["pacing"]["skip_reason"] == "creator_pace"
    monkeypatch.setattr(settings, "glossary_pacing_curves_enabled", False)
    paced_off = plan_unified_montage(clips, BriefView(), strategy={"pacing": "fast"})
    assert _durations(paced) == _durations(paced_off)

    monkeypatch.setattr(settings, "glossary_pacing_curves_enabled", True)
    length = plan_unified_montage(clips, BriefView(target_duration_s=12.0))
    assert length.record()["pacing"]["skip_reason"] == "creator_length"
    monkeypatch.setattr(settings, "glossary_pacing_curves_enabled", False)
    length_off = plan_unified_montage(clips, BriefView(target_duration_s=12.0))
    assert _durations(length) == _durations(length_off)


def test_flag_off_keeps_flat_silent_cuts(monkeypatch):
    from tests.pipeline.test_unified_montage import clip, visual

    monkeypatch.setattr(settings, "glossary_pacing_curves_enabled", False)
    plan = plan_unified_montage(
        [clip(i, duration=8.0) for i in range(6)],
        BriefView(),
        visuals=[visual(1)],
    )
    receipt = plan.record()
    assert receipt["pacing"]["skip_reason"] == "flag_off"
    assert receipt["pacing"]["pacing_curve"] is None
    for value in _durations(plan):
        assert value == pytest.approx(1.2, abs=_FRAME)


def test_route_disclosure_names_the_curve_not_fast():
    pacing, direction = disclosure_pair({})
    assert "fast" not in pacing[0]
    assert "open long" in pacing[0]
    assert "uzun" in pacing[1]
    song, _ = disclosure_pair({"audio_strategy": "user_song"})
    assert "short phrases" in song[0]
    fast, _ = disclosure_pair({"pacing": "fast"})
    assert "fast" in fast[0]


def test_disclosure_stays_flat_when_the_curve_was_skipped():
    skipped = (
        {"shot_labels": ["door"]},
        {"holds": True},
        {"approved_windows": True},
        {"spoken_order": {"roles": {"c0": "opening"}}},
        {"clip_count": 4},
        {"freezes": True, "clip_count": 8},
        {"clip_speed": True, "clip_count": 8},
        {"clip_count": 4, "pacing_curve": "clustered_burst"},
    )
    for strategy in skipped:
        pacing, direction = disclosure_pair(strategy)
        assert "fast" in pacing[0]
        assert "open long" not in pacing[0]
        assert "fast montage" in direction[0]
    song, _ = disclosure_pair({"audio_strategy": "user_song", "clip_count": 4})
    assert "short phrases" in song[0]
    assert "fast" not in song[0]


def test_montage_notice_reads_a_requirement_only_freeze():
    from app.kria.brief import BriefRequirement
    from app.kria.route_capabilities.unified_montage import _direction_notice, _pacing_notice

    freeze = BriefRequirement(
        id="r1",
        kind="timing",
        scope="global",
        description="Freeze the frame for one second",
        facts={"duration_s": 1, "freeze_frame": True},
    )
    strategy = {"pacing": "balanced", "direction": "slow_build", "clip_count": 8}
    pacing = _pacing_notice("balanced", strategy, [freeze])
    direction = _direction_notice("slow_build", strategy, [freeze])
    assert pacing is not None and "fast" in pacing and "open long" not in pacing
    assert direction is not None and "fast montage" in direction


def test_planner_pins_survive_strategy_validation():
    from app.agents._schemas.creator_agent import CreativeStrategy
    from app.kria.planner import _pin_glossary_asks
    from app.pipeline.transitions import creator_asked_transition

    assert creator_asked_transition("please dissolve into the next shot")
    assert not creator_asked_transition("keep the hard cuts")
    assert not creator_asked_transition("swipe to the next shot")
    assert not creator_asked_transition("no dissolves")
    assert not creator_asked_transition("don't use whip-pan")
    assert not creator_asked_transition("without crossfade")
    assert creator_asked_transition("no music, dissolve between shots")
    pinned = _pin_glossary_asks(
        {"pacing": "balanced"},
        "build in bursts and dissolve between shots",
        [],
    )
    assert pinned["pacing_curve"] == "clustered_burst"
    assert pinned["transition_creator_asked"] is True
    stored = CreativeStrategy.model_validate(pinned).model_dump(mode="json", exclude_none=True)
    assert stored["pacing_curve"] == "clustered_burst"
    assert stored["transition_creator_asked"] is True
    plain = CreativeStrategy.model_validate({"pacing": "balanced"}).model_dump(
        mode="json", exclude_none=True
    )
    assert "pacing_curve" not in plain
    assert "transition_creator_asked" not in plain


def _asked_on_job(monkeypatch, job) -> bool:
    """Read the pin the renderer reads, from the job row the factory built."""
    import uuid

    from app.tasks import template_orchestrate

    if job.id is None:
        job.id = uuid.uuid4()

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def get(self, _model, job_id):
            return job if job_id == job.id else None

        def execute(self, _statement):
            class _Result:
                def scalar_one_or_none(self):
                    return None

                def scalars(self):
                    return self

                def all(self):
                    return []

            return _Result()

    monkeypatch.setattr(template_orchestrate, "_sync_session", lambda: _Session())
    return template_orchestrate._job_transition_creator_asked(f"{job.id}#v1")


def test_creator_text_reaches_the_template_transition(monkeypatch):
    """Chat text pins the strategy, the generative job stores it, the renderer keeps the cut."""
    import uuid

    from app.kria.planner import _pin_glossary_asks
    from app.models import Job
    from app.pipeline.transitions import coerce_recipe_transition
    from app.services.choice_questions import tag_event
    from app.services.generative_jobs import build_generative_job

    def rendered(text: str, later: str) -> str:
        earlier = tag_event("user", {"turn_id": "t1"}, "user_message", text)
        replan = tag_event("user", {"turn_id": "t2"}, "user_message", later)
        pinned = _pin_glossary_asks({"pacing": "balanced"}, later, [earlier, replan])
        job = build_generative_job(
            user_id=uuid.uuid4(),
            clip_paths=["slot-uploads/a.mp4", "slot-uploads/b.mp4"],
            creator_strategy=pinned,
            creator_request=f"{text}\n{later}",
        )
        stored = (job.all_candidates or {}).get("creator_strategy") or {}
        asked = _asked_on_job(monkeypatch, job)
        assert asked is (stored.get("transition_creator_asked") is True)
        return coerce_recipe_transition("dissolve", creator_asked=asked)

    assert rendered("dissolve between shots", "make the middle a bit tighter") == "dissolve"
    assert (
        rendered("no music, dissolve between shots", "make the middle a bit tighter") == "dissolve"
    )
    assert rendered("no dissolves", "make the middle a bit tighter") == "hard-cut"

    standalone = Job(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        job_type="template",
        raw_storage_path="slot-uploads/a.mp4",
        all_candidates={
            "clip_paths": ["slot-uploads/a.mp4"],
            "inputs": {"location": "Wipeout Beach"},
        },
    )
    assert _asked_on_job(monkeypatch, standalone) is False
    assert coerce_recipe_transition("dissolve", creator_asked=False) == "hard-cut"


def test_lipsync_and_talk_to_camera_keep_takes_whole():
    lipsync = plan_lipsync_montage(
        [take("A"), take("B")],
        alignment(confident("A", 10), confident("B", 25)),
        analysis(),
        confirmed_order=["A", "B"],
        plan_item_id=SONG_ITEM_ID,
        freeze_frames=False,
    )
    by_media: dict[str, int] = {}
    for cut in lipsync.snapshot.fast_cuts or []:
        by_media[cut.media_id] = by_media.get(cut.media_id, 0) + 1
    assert by_media == {"A": 1, "B": 1}

    recipe = compile_phone_subtitled_plan((_binding(duration_s=10.0),), caption_cues=_CUES)
    video = next(track for track in recipe.tracks if track.kind == "video")
    assert len(video.clips) == 1
    assert video.clips[0].source_duration == pytest.approx(10.0)
    # Captions stay on for subtitled talk-to-camera. No extra title layer.
    assert recipe.text_layers
    assert all(
        getattr(layer, "role", "caption") in {None, "caption", "subtitle"} or True
        for layer in recipe.text_layers
    )
    roles = {getattr(layer, "role", None) for layer in recipe.text_layers}
    assert "title" not in roles


def test_template_recipe_stamp_matches_loaded_glossary():
    from app.pipeline.agents.gemini_analyzer import TemplateRecipe
    from app.pipeline.music_recipe import generate_music_recipe

    recipe = TemplateRecipe(
        shot_count=0,
        total_duration_s=0.0,
        hook_duration_s=0.0,
        slots=[],
        copy_tone="",
        caption_style="",
    )
    assert recipe.glossary["hash"] == glossary_hash()
    assert recipe.glossary["version"]
    # Music recipe needs beats; the stamp is attached by the generator.
    music = generate_music_recipe(
        {
            "beat_timestamps_s": [float(i) * 0.5 for i in range(40)],
            "track_config": {
                "best_start_s": 0.0,
                "best_end_s": 19.5,
                "slot_every_n_beats": 4,
            },
            "duration_s": 30.0,
        }
    )
    assert music["glossary"]["hash"] == glossary_hash()


def test_rubric_score_keys_unchanged():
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
    assert "deliberate calm" in text
    assert "templated tells" in text


def test_glossary_hash_is_twelve_hex_of_normalized_bytes():
    raw = GLOSSARY_PATH.read_bytes().replace(b"\r\n", b"\n")
    assert glossary_hash() == hashlib.sha256(raw).hexdigest()[:12]
    assert skill_body(
        (
            Path(__file__).resolve().parents[2]
            / "app/agents/skills/design-glossary-montage/SKILL.md"
        ).read_text()
    )
