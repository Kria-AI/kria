"""Layer 2 craft validators. Pure functions, never fail a render."""

from __future__ import annotations

from app.config import settings
from app.pipeline.craft_rules import CRAFT_RULES_PATH, reset_craft_rules_cache
from app.pipeline.craft_validators import (
    CraftCut,
    CraftTimeline,
    blunt_silence_cutoff,
    flat_rate_pacing,
    frame0_preamble,
    payoff_hold,
    run_craft_validators,
)
from app.pipeline.glossary_pacing import clustered_nominals, hourglass_nominals
from app.pipeline.transitions import coerce_flash_interstitial, coerce_slot_speed
from app.pipeline.unified_montage import BriefView, UnifiedClip, plan_unified_montage


def _cuts(durations: list[float], **kwargs) -> list[CraftCut]:
    cursor = 0.0
    rows = []
    for index, duration in enumerate(durations):
        rows.append(
            CraftCut(
                cut_id=f"c{index}",
                start_s=cursor,
                end_s=cursor + duration,
                media_id=f"m{index}",
                **kwargs,
            )
        )
        cursor += duration
    return rows


def test_unasked_speed_ramp_resets_in_enforce_and_logs_in_shadow(monkeypatch, capsys):
    slot = {"transition_in": "speed-ramp", "speed_factor": 2.0}
    monkeypatch.setattr(settings, "craft_rules_mode", "shadow")
    kept = coerce_slot_speed(dict(slot), creator_asked_speed=False, template_authored=False)
    assert kept["speed_factor"] == 2.0
    assert kept["transition_in"] == "speed-ramp"
    shadow_log = capsys.readouterr().out
    assert "craft_would_coerce" in shadow_log
    monkeypatch.setattr(settings, "craft_rules_mode", "enforce")
    coerced = coerce_slot_speed(dict(slot), creator_asked_speed=False, template_authored=False)
    assert coerced["speed_factor"] == 1.0
    assert coerced["transition_in"] == "hard-cut"
    assert "speed_ramp_coerced_to_normal" in capsys.readouterr().out


def _output_windows(slots: list[dict]) -> list[tuple[float, float]]:
    cursor = 0.0
    windows = []
    for slot in slots:
        span = float(slot["source_end_s"]) - float(slot["source_start_s"])
        duration = span / float(slot["speed_factor"])
        windows.append((cursor, cursor + duration))
        cursor += duration
    return windows


def test_ramp_reset_keeps_slot_timing_within_one_frame(monkeypatch):
    """Resetting 1.8x to 1.0x must trim source, not stretch the edit."""
    monkeypatch.setattr(settings, "craft_rules_mode", "enforce")
    frame = 1.0 / 30.0
    planned = [1.2, 1.2, 1.2, 1.2, 1.2, 1.2]
    slots = []
    for index, duration in enumerate(planned):
        slots.append(
            {
                "transition_in": "speed-ramp" if index else "hard-cut",
                "speed_factor": 1.8 if index else 1.0,
                "target_duration_s": duration,
                "source_start_s": 0.0,
                "source_end_s": duration * (1.8 if index else 1.0),
            }
        )
    before = _output_windows(slots)
    coerced = [
        coerce_slot_speed(dict(slot), creator_asked_speed=False, template_authored=False)
        for slot in slots
    ]
    after = _output_windows(coerced)
    assert abs(sum(end - start for start, end in after) - sum(planned)) <= frame
    assert abs(after[-1][1] - before[-1][1]) <= frame
    for (start_a, end_a), (start_b, end_b), slot in zip(before, after, coerced):
        assert abs(start_a - start_b) <= frame
        assert abs(end_a - end_b) <= frame
        if slot["speed_factor"] == 1.0 and slot.get("craft_speed_coercion"):
            evidence = slot["craft_speed_coercion"]
            assert evidence["trimmed_source_span_s"] == slot["target_duration_s"]
            assert slot["source_end_s"] == slot["source_start_s"] + slot["target_duration_s"]


def test_creator_speed_ask_and_template_authored_keep_the_ramp(monkeypatch):
    monkeypatch.setattr(settings, "craft_rules_mode", "enforce")
    asked = coerce_slot_speed(
        {"transition_in": "speed-ramp", "speed_factor": 1.8},
        creator_asked_speed=True,
        template_authored=False,
    )
    assert asked["speed_factor"] == 1.8
    templated = coerce_slot_speed(
        {"transition_in": "speed-ramp", "speed_factor": 1.8},
        creator_asked_speed=False,
        template_authored=True,
    )
    assert templated["speed_factor"] == 1.8
    assert templated["speed_ramp_kept"] == "template"


def test_flash_white_interstitial_is_removed_in_enforce(monkeypatch):
    inter = {"type": "flash-white", "after_slot": 1, "hold_s": 0.2}
    monkeypatch.setattr(settings, "craft_rules_mode", "shadow")
    assert (
        coerce_flash_interstitial(dict(inter), creator_asked=False, template_authored=False)
        == inter
    )
    monkeypatch.setattr(settings, "craft_rules_mode", "enforce")
    assert (
        coerce_flash_interstitial(dict(inter), creator_asked=False, template_authored=False) is None
    )
    assert (
        coerce_flash_interstitial(dict(inter), creator_asked=True, template_authored=False)["type"]
        == "flash-white"
    )
    assert (
        coerce_flash_interstitial(dict(inter), creator_asked=False, template_authored=True)["type"]
        == "flash-white"
    )


def test_flat_rate_pacing_fails_flat_and_passes_curves_and_exemptions():
    flat = CraftTimeline(format="montage", cuts=_cuts([1.2] * 8), pacing_curve=None)
    assert flat_rate_pacing(flat)["status"] == "fail"

    class _Clip:
        def __init__(self) -> None:
            self.kind = "video"
            self.duration_s = 8.0

    hourglass = [row.nominal_s for row in hourglass_nominals([_Clip() for _ in range(8)])]
    clustered = [row.nominal_s for row in clustered_nominals([_Clip() for _ in range(8)])]
    assert (
        flat_rate_pacing(
            CraftTimeline(format="montage", cuts=_cuts(hourglass), pacing_curve="hourglass")
        )["status"]
        == "pass"
    )
    assert (
        flat_rate_pacing(
            CraftTimeline(format="montage", cuts=_cuts(clustered), pacing_curve="clustered_burst")
        )["status"]
        == "pass"
    )
    assert (
        flat_rate_pacing(
            CraftTimeline(format="montage", cuts=_cuts([1.2] * 8), pacing_curve="steady_phrase")
        )["evidence"]["exempt"]
        == "steady_phrase"
    )
    assert (
        flat_rate_pacing(
            CraftTimeline(format="montage", cuts=_cuts([1.2] * 8), creator_pace="fast")
        )["evidence"]["exempt"]
        == "creator_fast"
    )


def test_blunt_silence_cutoff_fails_hard_trim_and_passes_half_second_fade():
    fade = CraftTimeline(format="montage", end_fade_s=0.5)
    assert blunt_silence_cutoff(fade)["status"] == "pass"
    hard = CraftTimeline(
        format="montage",
        end_fade_s=0.0,
        audio_samples=[(0.00, -12.0), (0.02, -12.0), (0.04, -70.0), (0.06, -80.0)],
    )
    result = blunt_silence_cutoff(hard)
    assert result["status"] == "fail"
    assert result["repair"] == "suggest"


def test_frame0_preamble_voiceover_and_not_lipsync_or_slider():
    late = CraftTimeline(format="voiceover", first_word_s=1.2)
    early = CraftTimeline(format="voiceover", first_word_s=0.2)
    assert frame0_preamble(late)["status"] == "fail"
    assert frame0_preamble(early)["status"] == "pass"
    assert (
        frame0_preamble(CraftTimeline(format="lipsync", first_word_s=1.2))["status"]
        == "not_applicable"
    )
    assert (
        frame0_preamble(CraftTimeline(format="slider", first_word_s=1.2))["status"]
        == "not_applicable"
    )


def test_payoff_hold_is_advisory_and_never_changes_durations():
    durations = [0.8, 0.8, 0.8, 0.8, 1.0]
    timeline = CraftTimeline(format="montage", cuts=_cuts(durations))
    before = [cut.end_s - cut.start_s for cut in timeline.cuts]
    result = payoff_hold(timeline)
    assert result["status"] == "advisory"
    assert result["evidence"]["payoff_hold_s"] == 1.0
    assert [cut.end_s - cut.start_s for cut in timeline.cuts] == before


def test_validators_never_raise_and_corrupt_registry_is_skipped(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "craft_rules_mode", "shadow")
    broken = tmp_path / "craft_rules.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr("app.pipeline.craft_rules.CRAFT_RULES_PATH", broken)
    reset_craft_rules_cache()
    try:
        results = run_craft_validators(CraftTimeline(format="montage", cuts=_cuts([1.2] * 8)))
        assert results
        assert results[0]["status"] == "skipped"
        plan = plan_unified_montage(
            [
                UnifiedClip(
                    media_id=f"c{i}",
                    proxy_path=f"users/u/analysis-proxy-c{i}.mp4",
                    generation="1",
                    duration_s=8.0,
                    width=1080,
                    height=1920,
                )
                for i in range(4)
            ],
            BriefView(),
        )
        receipt = plan.record()
        assert "glossary" in receipt
    finally:
        monkeypatch.setattr("app.pipeline.craft_rules.CRAFT_RULES_PATH", CRAFT_RULES_PATH)
        reset_craft_rules_cache()


def test_off_mode_skips_validators(monkeypatch):
    monkeypatch.setattr(settings, "craft_rules_mode", "off")
    assert run_craft_validators(CraftTimeline(cuts=_cuts([1.2] * 8))) == []
