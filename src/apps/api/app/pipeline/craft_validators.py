"""Deterministic craft validators over a normalized edit timeline.

Pure functions. They never raise into a render path and never reject a job.
``block_default`` means coerce a default back, and only in enforce mode.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from app.pipeline.craft_rules import craft_mode, craft_rules_available, craft_stamp

log = structlog.get_logger()

_FRAME_S = 1.0 / 30.0
_SPEED_EPS = 0.05
_FLAT_CV = 0.15
_SIMILAR_RATIO = 1.15
_BREAK_RATIO = 1.8
_PAYOFF_HOLD_S = 2.0
_BURST_CUT_S = 1.2
_VOICE_LEAD_S = 0.5
_MONTAGE_OPEN_S = 1.0
_END_FADE_PASS_S = 0.3
_BLUNT_DROP_MS = 80.0


@dataclass
class CraftCut:
    cut_id: str
    start_s: float
    end_s: float
    media_id: str = ""
    transition_in: str = "hard-cut"
    speed_factor: float = 1.0
    action_peak_s: float | None = None
    payoff: bool = False


@dataclass
class CraftTimeline:
    format: str = "montage"
    cuts: list[CraftCut] = field(default_factory=list)
    sfx: list[dict[str, Any]] = field(default_factory=list)
    music_windows: list[dict[str, Any]] = field(default_factory=list)
    end_fade_s: float | None = None
    text_rows: list[dict[str, Any]] = field(default_factory=list)
    creator_pace: str | None = None
    creator_length_s: float | None = None
    creator_cadence: str | None = None
    creator_asked_speed: bool = False
    creator_asked_transition: bool = False
    template_authored: bool = False
    pacing_curve: str | None = None
    first_word_s: float | None = None
    beats_s: list[float] = field(default_factory=list)
    pulse_hits_s: list[float] = field(default_factory=list)
    audio_samples: list[tuple[float, float]] = field(default_factory=list)
    opening_frames: list[dict[str, Any]] = field(default_factory=list)
    title_hook: bool = False
    legibility_verdict: str | None = None
    duration_s: float | None = None


def _result(
    rule_id: str,
    check: str,
    status: str,
    severity: str,
    evidence: dict[str, Any] | None = None,
    repair: str = "none",
) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "check": check,
        "status": status,
        "severity": severity,
        "evidence": evidence or {},
        "repair": repair,
    }


def _skipped(rule_id: str, check: str, reason: str) -> dict[str, Any]:
    return _result(rule_id, check, "skipped", "warn", {"reason": reason})


def _durations(timeline: CraftTimeline) -> list[float]:
    return [max(0.0, cut.end_s - cut.start_s) for cut in timeline.cuts]


def _cv(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    mean = statistics.fmean(values)
    if mean <= 0:
        return 0.0
    return statistics.pstdev(values) / mean


def _has_rhythm_break(durations: list[float]) -> bool:
    run = 1
    for index in range(1, len(durations)):
        prev = durations[index - 1]
        current = durations[index]
        similar = prev > 0 and abs(current - prev) / prev <= (_SIMILAR_RATIO - 1.0)
        if similar:
            run += 1
            continue
        if run >= 3 and prev > 0 and current >= _BREAK_RATIO * prev:
            return True
        run = 1
    return False


def optin_effect_gate(timeline: CraftTimeline) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    keep = timeline.creator_asked_speed or timeline.template_authored
    keep_flash = timeline.creator_asked_transition or timeline.template_authored
    for cut in timeline.cuts:
        token = (cut.transition_in or "").strip().lower().replace("_", "-")
        ramp = token in {"speed-ramp", "speed_ramp"} or abs(cut.speed_factor - 1.0) > _SPEED_EPS
        flash = token in {"flash", "fade-white", "fade_white", "flash-white", "flash_white"}
        if ramp and not keep:
            findings.append(
                {
                    "cut_id": cut.cut_id,
                    "kind": "speed_ramp",
                    "speed_factor": cut.speed_factor,
                    "transition_in": cut.transition_in,
                }
            )
        if flash and not keep_flash:
            findings.append(
                {"cut_id": cut.cut_id, "kind": "flash", "transition_in": cut.transition_in}
            )
    if timeline.template_authored and any(
        abs(cut.speed_factor - 1.0) > _SPEED_EPS
        or (cut.transition_in or "").lower().replace("_", "-") in {"speed-ramp", "speed_ramp"}
        for cut in timeline.cuts
    ):
        return _result(
            "craft_13_optin_ramps_flash",
            "optin_effect_gate",
            "pass",
            "block_default",
            {"speed_ramp_kept": "template"},
        )
    if not findings:
        return _result("craft_13_optin_ramps_flash", "optin_effect_gate", "pass", "block_default")
    return _result(
        "craft_13_optin_ramps_flash",
        "optin_effect_gate",
        "fail",
        "block_default",
        {"findings": findings},
        repair="coerce",
    )


def flat_rate_pacing(timeline: CraftTimeline) -> dict[str, Any]:
    if timeline.format not in {"montage", "slider"}:
        return _result("craft_03_rhythm_then_break", "flat_rate_pacing", "not_applicable", "warn")
    if timeline.creator_pace or timeline.creator_length_s or timeline.creator_cadence:
        if (timeline.creator_pace or "").lower() == "fast":
            return _result(
                "craft_03_rhythm_then_break",
                "flat_rate_pacing",
                "pass",
                "warn",
                {"exempt": "creator_fast"},
            )
        return _result(
            "craft_03_rhythm_then_break",
            "flat_rate_pacing",
            "not_applicable",
            "warn",
            {"reason": "creator_pace_or_length"},
        )
    if timeline.pacing_curve == "steady_phrase":
        return _result(
            "craft_03_rhythm_then_break",
            "flat_rate_pacing",
            "pass",
            "warn",
            {"exempt": "steady_phrase"},
        )
    durations = _durations(timeline)
    if len(durations) < 6:
        return _result(
            "craft_03_rhythm_then_break",
            "flat_rate_pacing",
            "not_applicable",
            "warn",
            {"reason": "fewer_than_6_cuts"},
        )
    cv = _cv(durations)
    rhythm_break = _has_rhythm_break(durations)
    flat = cv < _FLAT_CV and timeline.pacing_curve is None
    if flat or not rhythm_break:
        return _result(
            "craft_03_rhythm_then_break",
            "flat_rate_pacing",
            "fail",
            "warn",
            {
                "cv": round(cv, 4),
                "rhythm_break": rhythm_break,
                "pacing_curve": timeline.pacing_curve,
            },
            repair="suggest",
        )
    return _result(
        "craft_03_rhythm_then_break",
        "flat_rate_pacing",
        "pass",
        "warn",
        {"cv": round(cv, 4), "rhythm_break": True, "pacing_curve": timeline.pacing_curve},
    )


def blunt_silence_cutoff(timeline: CraftTimeline) -> dict[str, Any]:
    fade = timeline.end_fade_s
    if fade is not None and fade + 1e-9 >= _END_FADE_PASS_S:
        return _result(
            "craft_17_reverb_tail",
            "blunt_silence_cutoff",
            "pass",
            "warn",
            {"end_fade_s": fade},
        )
    samples = timeline.audio_samples
    if samples:
        drop = _end_drop_ms(samples)
        if drop is not None and drop < _BLUNT_DROP_MS and (fade is None or fade < _END_FADE_PASS_S):
            return _result(
                "craft_17_reverb_tail",
                "blunt_silence_cutoff",
                "fail",
                "warn",
                {"drop_ms": drop, "end_fade_s": fade, "suggest": "extend the end fade to ≥ 0.8 s"},
                repair="suggest",
            )
        return _result(
            "craft_17_reverb_tail",
            "blunt_silence_cutoff",
            "pass",
            "warn",
            {"drop_ms": drop, "end_fade_s": fade},
        )
    if fade is not None and fade < _END_FADE_PASS_S:
        return _result(
            "craft_17_reverb_tail",
            "blunt_silence_cutoff",
            "fail",
            "warn",
            {"end_fade_s": fade, "suggest": "extend the end fade to ≥ 0.8 s"},
            repair="suggest",
        )
    if not timeline.music_windows and fade is None:
        return _skipped("craft_17_reverb_tail", "blunt_silence_cutoff", "mix_plan_unknown")
    return _result(
        "craft_17_reverb_tail", "blunt_silence_cutoff", "pass", "warn", {"end_fade_s": fade}
    )


def _end_drop_ms(samples: list[tuple[float, float]]) -> float | None:
    """samples: (time_s, dbfs). Return ms from last >-30 to first <-60 at the end."""
    if len(samples) < 2:
        return None
    last_loud = None
    first_silent = None
    for time_s, dbfs in samples:
        if dbfs > -30:
            last_loud = time_s
            first_silent = None
        elif last_loud is not None and dbfs < -60 and first_silent is None:
            first_silent = time_s
    if last_loud is None or first_silent is None:
        return None
    return max(0.0, (first_silent - last_loud) * 1000.0)


def payoff_hold(timeline: CraftTimeline) -> dict[str, Any]:
    if timeline.format != "montage":
        return _result("craft_06_payoff_hold", "payoff_hold", "not_applicable", "warn")
    durations = _durations(timeline)
    if not durations:
        return _skipped("craft_06_payoff_hold", "payoff_hold", "no_cuts")
    payoff_index = None
    for index, cut in enumerate(timeline.cuts):
        if cut.payoff:
            payoff_index = index
    if payoff_index is None and len(durations) >= 5:
        burst = durations[-5:-1]
        if len(burst) >= 4 and all(value <= _BURST_CUT_S + 1e-9 for value in burst):
            payoff_index = len(durations) - 1
    if payoff_index is None:
        return _result(
            "craft_06_payoff_hold",
            "payoff_hold",
            "pass",
            "warn",
            {"reason": "no_payoff_marked"},
        )
    hold = durations[payoff_index]
    audio_silence = "unknown" if not timeline.music_windows else "planned"
    if hold + 1e-9 < _PAYOFF_HOLD_S:
        return _result(
            "craft_06_payoff_hold",
            "payoff_hold",
            "advisory",
            "warn",
            {
                "payoff_hold_s": round(hold, 3),
                "cut_id": timeline.cuts[payoff_index].cut_id,
                "audio_silence": audio_silence,
            },
            repair="suggest",
        )
    return _result(
        "craft_06_payoff_hold",
        "payoff_hold",
        "pass",
        "warn",
        {"payoff_hold_s": round(hold, 3), "audio_silence": audio_silence},
    )


def frame0_preamble(timeline: CraftTimeline) -> dict[str, Any]:
    if timeline.format in {"lipsync", "slider"}:
        return _result("craft_05_zero_preamble", "frame0_preamble", "not_applicable", "warn")
    if timeline.format in {"voiceover", "talk_to_camera"}:
        start = timeline.first_word_s
        if start is None:
            return _skipped("craft_05_zero_preamble", "frame0_preamble", "no_speech_timing")
        if start > _VOICE_LEAD_S:
            status = "advisory" if timeline.format == "talk_to_camera" else "fail"
            return _result(
                "craft_05_zero_preamble",
                "frame0_preamble",
                status,
                "warn",
                {"first_word_s": start},
                repair="suggest",
            )
        return _result(
            "craft_05_zero_preamble",
            "frame0_preamble",
            "pass",
            "warn",
            {"first_word_s": start},
        )
    frames = timeline.opening_frames
    if not frames:
        return _skipped("craft_05_zero_preamble", "frame0_preamble", "no_opening_frames")
    blank = all(bool(frame.get("blank") or frame.get("title_only")) for frame in frames)
    motion = any(bool(frame.get("motion")) for frame in frames)
    if blank and not motion and not timeline.title_hook:
        return _result(
            "craft_05_zero_preamble",
            "frame0_preamble",
            "fail",
            "warn",
            {"opening_s": _MONTAGE_OPEN_S, "frames": len(frames)},
            repair="suggest",
        )
    return _result("craft_05_zero_preamble", "frame0_preamble", "pass", "warn")


def beat_late_cut(timeline: CraftTimeline) -> dict[str, Any]:
    if not timeline.beats_s or not timeline.cuts:
        return _result("craft_02_cut_early_on_beat", "beat_late_cut", "not_applicable", "warn")
    late: list[dict[str, Any]] = []
    for cut in timeline.cuts:
        boundary = cut.end_s
        nearest = min(timeline.beats_s, key=lambda beat: abs(beat - boundary))
        delta_frames = (boundary - nearest) / _FRAME_S
        peak_on_beat = (
            cut.action_peak_s is not None and abs(cut.action_peak_s - nearest) <= _FRAME_S
        )
        if 2.0 - 1e-6 <= delta_frames <= 4.0 + 1e-6 and peak_on_beat:
            late.append({"cut_id": cut.cut_id, "frames_late": round(delta_frames, 2)})
    if late:
        return _result(
            "craft_02_cut_early_on_beat",
            "beat_late_cut",
            "advisory",
            "warn",
            {"late_cuts": late},
            repair="suggest",
        )
    return _result("craft_02_cut_early_on_beat", "beat_late_cut", "pass", "warn")


def pulse_offset(timeline: CraftTimeline) -> dict[str, Any]:
    if not timeline.pulse_hits_s or not timeline.beats_s:
        return _result("craft_16_protect_auditory_pulse", "pulse_offset", "not_applicable", "warn")
    drifted: list[dict[str, Any]] = []
    for hit in timeline.pulse_hits_s:
        nearest = min(timeline.beats_s, key=lambda beat: abs(beat - hit))
        frames = abs(hit - nearest) / _FRAME_S
        if frames > 2.0 + 1e-6:
            drifted.append({"hit_s": hit, "frames": round(frames, 2)})
    if drifted:
        return _result(
            "craft_16_protect_auditory_pulse",
            "pulse_offset",
            "advisory",
            "warn",
            {"drifted": drifted},
            repair="suggest",
        )
    return _result("craft_16_protect_auditory_pulse", "pulse_offset", "pass", "warn")


def legibility_floor(timeline: CraftTimeline) -> dict[str, Any]:
    if timeline.legibility_verdict is None:
        return _skipped(
            "craft_12_separate_graphics", "legibility_floor", "no_legibility_measurement"
        )
    verdict = timeline.legibility_verdict
    status = "pass" if verdict in {"pass", "ok", "readable"} else "fail"
    return _result(
        "craft_12_separate_graphics",
        "legibility_floor",
        status,
        "warn",
        {"verdict": verdict},
        repair="none" if status == "pass" else "suggest",
    )


def sfx_fights_action(timeline: CraftTimeline) -> dict[str, Any]:
    fighting = [
        row
        for row in timeline.sfx
        if str(row.get("role") or row.get("name") or "").lower()
        in {"whoosh", "riser", "whooshes", "risers"}
        and not timeline.creator_asked_transition
    ]
    if fighting:
        return _result(
            "craft_14_solo_sfx_audit",
            "sfx_fights_action",
            "advisory",
            "warn",
            {"fighting_sfx": fighting},
            repair="suggest",
        )
    return _result("craft_14_solo_sfx_audit", "sfx_fights_action", "pass", "warn")


_CHECKS = (
    optin_effect_gate,
    flat_rate_pacing,
    blunt_silence_cutoff,
    payoff_hold,
    frame0_preamble,
    beat_late_cut,
    pulse_offset,
    legibility_floor,
    sfx_fights_action,
)


def run_craft_validators(timeline: CraftTimeline) -> list[dict[str, Any]]:
    """Run every Layer 2 check. Never raises."""
    try:
        if craft_mode() == "off":
            return []
        if not craft_rules_available():
            return [
                _skipped("craft_registry", "registry", "registry_unavailable"),
            ]
        results = []
        for check in _CHECKS:
            try:
                results.append(check(timeline))
            except Exception as exc:  # noqa: BLE001 — validators never fail a render
                log.warning("craft_validator_failed", check=check.__name__, error=str(exc))
                results.append(_skipped("craft_validator", check.__name__, "validator_error"))
        return results
    except Exception as exc:  # noqa: BLE001
        log.warning("craft_validator_failed", error=str(exc))
        return [_skipped("craft_registry", "registry", "validator_error")]


def timeline_from_plan(plan: Any, *, fmt: str = "montage") -> CraftTimeline:
    """Build a CraftTimeline from a unified montage plan or a plain receipt."""
    cuts: list[CraftCut] = []
    receipt: dict[str, Any] = {}
    snapshot = plan.get("snapshot") if isinstance(plan, dict) else getattr(plan, "snapshot", None)
    if isinstance(plan, dict):
        fast_cuts = list(
            plan.get("fast_cuts")
            or (snapshot.get("fast_cuts") if isinstance(snapshot, dict) else None)
            or []
        )
    else:
        fast_cuts = list(
            getattr(snapshot, "fast_cuts", None) or getattr(plan, "fast_cuts", None) or []
        )
    cursor = 0.0
    for index, cut in enumerate(fast_cuts):
        if isinstance(cut, dict):
            duration = float(cut.get("output_duration_s") or 0.0)
            cut_id = str(cut.get("cut_id") or f"c{index}")
            media_id = str(cut.get("media_id") or "")
            transition = str(cut.get("transition") or "hard-cut")
            speed = float(cut.get("playback_rate") or 1.0)
        else:
            duration = float(getattr(cut, "output_duration_s", 0.0) or 0.0)
            cut_id = str(getattr(cut, "cut_id", f"c{index}"))
            media_id = str(getattr(cut, "media_id", ""))
            transition = str(getattr(cut, "transition", "hard-cut") or "hard-cut")
            speed = float(getattr(cut, "playback_rate", 1.0) or 1.0)
        cuts.append(
            CraftCut(
                cut_id=cut_id,
                start_s=cursor,
                end_s=cursor + duration,
                media_id=media_id,
                transition_in=transition,
                speed_factor=speed,
            )
        )
        cursor += duration
    # Never call plan.record() here: record() attaches the craft receipt, and
    # that path builds this timeline. Reading the plan fields keeps the two apart.
    if isinstance(plan, dict):
        receipt = plan
    else:
        pacing_receipt = getattr(plan, "glossary_receipt", None)
        receipt = {
            "pacing": pacing_receipt if isinstance(pacing_receipt, dict) else {},
            "clip_speeds": list(getattr(plan, "clip_speeds", None) or []),
        }
    pacing = receipt.get("pacing") if isinstance(receipt.get("pacing"), dict) else {}
    speeds = receipt.get("clip_speeds") if isinstance(receipt.get("clip_speeds"), list) else []
    creator_speed = any(isinstance(row, dict) and row.get("status") == "ramp" for row in speeds)
    first_word = receipt.get("first_word_s")
    try:
        first_word_s = float(first_word) if first_word is not None else None
    except (TypeError, ValueError):
        first_word_s = None
    sfx = receipt.get("sfx") if isinstance(receipt.get("sfx"), list) else []
    return CraftTimeline(
        format=fmt,
        cuts=cuts,
        sfx=[row for row in sfx if isinstance(row, dict)],
        creator_asked_speed=creator_speed,
        pacing_curve=pacing.get("pacing_curve") if isinstance(pacing, dict) else None,
        first_word_s=first_word_s,
        duration_s=cursor or None,
        end_fade_s=0.5,
    )


def attach_decoded_review_inputs(timeline: CraftTimeline, video_path: str | None) -> list[float]:
    """Measure title contrast and the opening frame from a rendered video.

    Returns the timestamps that were decoded. Missing media leaves the timeline
    unchanged so the review can skip with a reason.
    """
    if not video_path or not Path(video_path).is_file():
        return []
    checked: list[float] = []
    try:
        from app.pipeline.caption_legibility import (  # noqa: PLC0415
            GRID_H,
            GRID_W,
            MIN_CONTRAST,
            GreyFrame,
            sample_grey,
            worst_contrast,
        )
        from app.pipeline.phone_title_legibility import title_legibility_pass  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 — review measurement never fails a review
        log.warning("craft_review_measure_unavailable", error=str(exc)[:200])
        return []
    title_at = 0.2
    pixels = sample_grey(video_path, title_at)
    if pixels:
        frame = GreyFrame(
            pixels=pixels,
            width=GRID_W,
            height=GRID_H,
            start_s=title_at,
            end_s=title_at + _FRAME_S,
        )
        contrast = worst_contrast("#FFFFFF", (0.15, 0.40, 0.85, 0.62), [frame])
        row = {
            "id": "title",
            "text": "TITLE",
            "color": "#FFFFFF",
            "size_px": 64,
            "start_s": 0.0,
            "end_s": 2.0,
            "source_params": {"title_look": {"face": "inter"}},
        }
        try:
            title_legibility_pass(
                [row],
                [frame],
                canvas=type("Canvas", (), {"width": 1080, "height": 1920})(),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("craft_title_legibility_failed", error=str(exc)[:200])
        if contrast is not None:
            timeline.legibility_verdict = "pass" if contrast >= MIN_CONTRAST else "fail"
            checked.append(title_at)
    if timeline.format == "montage" and not timeline.opening_frames:
        opening = sample_grey(video_path, 0.0)
        if opening:
            values = list(opening)
            mean = sum(values) / len(values)
            variance = sum((value - mean) ** 2 for value in values) / len(values)
            timeline.opening_frames = [
                {"blank": variance < 8.0, "title_only": False, "motion": variance >= 8.0}
            ]
            checked.append(0.0)
    return checked


def timeline_from_recipe(recipe: Any, *, fmt: str = "montage") -> CraftTimeline:
    """Build a CraftTimeline from a template recipe's slots."""
    slots = recipe.get("slots") if isinstance(recipe, dict) else getattr(recipe, "slots", None)
    cuts: list[CraftCut] = []
    cursor = 0.0
    for index, slot in enumerate(slots or []):
        if not isinstance(slot, dict):
            continue
        duration = float(slot.get("target_duration_s") or slot.get("duration_s") or 0.0)
        cuts.append(
            CraftCut(
                cut_id=str(slot.get("position") or f"c{index}"),
                start_s=cursor,
                end_s=cursor + duration,
                media_id=str(slot.get("clip_id") or ""),
                transition_in=str(slot.get("transition_in") or "hard-cut"),
                speed_factor=float(slot.get("speed_factor") or 1.0),
            )
        )
        cursor += duration
    return CraftTimeline(format=fmt, cuts=cuts, duration_s=cursor or None, end_fade_s=0.5)


def attach_craft_receipt(
    record: dict[str, Any], timeline: CraftTimeline | None = None
) -> dict[str, Any]:
    """Stamp craft metadata and validator results onto a receipt. Never raises."""
    try:
        if craft_mode() == "off":
            return record
        record["craft"] = craft_stamp()
        if timeline is None:
            timeline = timeline_from_plan(record)
        results = run_craft_validators(timeline)
        record["craft"]["validators"] = results
        record["craft"]["validator_results"] = {row["check"]: row["status"] for row in results}
        log.info(
            "craft_validator_results",
            craft_mode=craft_mode(),
            craft_format=timeline.format,
            craft_validator_results=record["craft"]["validator_results"],
            craft_rules_hash=record["craft"]["hash"],
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("craft_rules_load_failed", error=str(exc))
    return record


def build_craft_review(
    *,
    fmt: str,
    validators: list[dict[str, Any]],
    joins: list[dict[str, Any]] | None = None,
    fighting_sfx: list[Any] | None = None,
    blunt_cutoffs_s: list[float] | None = None,
    frames_checked_s: list[float] | None = None,
    opening_earns_attention: bool | None = None,
    payoff_hold_s: float | None = None,
    repair: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stamp = craft_stamp()
    join_rows = list(joins or [])
    by_check = {
        str(row.get("check")): row
        for row in validators
        if isinstance(row, dict) and row.get("check")
    }
    cut_join_fail = any(row.get("carrier") == "none" for row in join_rows)
    solo_status, solo_reason = _review_step_status(
        [by_check.get("blunt_silence_cutoff"), by_check.get("sfx_fights_action")],
        missing_reason="solo_audio_inputs_missing",
    )
    if fighting_sfx or blunt_cutoffs_s:
        solo_status, solo_reason = "fail", None
    legibility_status, legibility_reason = _review_step_status(
        [by_check.get("legibility_floor")],
        missing_reason="no_legibility_measurement",
    )
    payoff_rows = [by_check.get("payoff_hold"), by_check.get("frame0_preamble")]
    payoff_status, payoff_reason = _review_step_status(
        payoff_rows,
        missing_reason="payoff_inputs_missing",
    )
    if payoff_hold_s is not None and payoff_status in {"skipped", "not_applicable"}:
        payoff_status = "fail" if payoff_hold_s < _PAYOFF_HOLD_S else "pass"
        payoff_reason = None
    hold_evidence = (by_check.get("payoff_hold") or {}).get("evidence") or {}
    if payoff_hold_s is None and isinstance(hold_evidence, dict):
        payoff_hold_s = hold_evidence.get("payoff_hold_s")
    return {
        "version": stamp["version"],
        "hash": stamp["hash"],
        "format": fmt,
        "mode": stamp["mode"] if stamp["mode"] in {"shadow", "enforce"} else "shadow",
        "steps": {
            "cut_join": {
                "status": "fail" if cut_join_fail else ("pass" if join_rows else "skipped"),
                "joins": join_rows,
                "failed_rule_ids": ["craft_13_optin_ramps_flash"] if cut_join_fail else [],
                **({} if join_rows else {"reason": "no_join_carriers"}),
            },
            "solo_audio": {
                "status": solo_status,
                "fighting_sfx": list(fighting_sfx or []),
                "blunt_cutoffs_s": list(blunt_cutoffs_s or []),
                "failed_rule_ids": ["craft_17_reverb_tail"] if solo_status == "fail" else [],
                **({"reason": solo_reason} if solo_reason else {}),
            },
            "legibility": {
                "status": legibility_status,
                "frames_checked_s": list(frames_checked_s or []),
                "failed_rule_ids": (
                    ["craft_12_separate_graphics"] if legibility_status == "fail" else []
                ),
                **({"reason": legibility_reason} if legibility_reason else {}),
            },
            "payoff": {
                "status": payoff_status,
                "opening_earns_attention": opening_earns_attention,
                "payoff_hold_s": payoff_hold_s,
                "failed_rule_ids": (
                    ["craft_06_payoff_hold"]
                    if payoff_status == "fail"
                    else (
                        ["craft_05_zero_preamble"]
                        if (by_check.get("frame0_preamble") or {}).get("status") == "fail"
                        else []
                    )
                ),
                **({"reason": payoff_reason} if payoff_reason else {}),
            },
        },
        "validators": validators,
        "repair": repair or {"attempted": False, "applied": [], "rounds": 0},
    }


def _review_step_status(
    rows: list[dict[str, Any] | None], *, missing_reason: str
) -> tuple[str, str | None]:
    """Fold Layer 2 results into one review step. Skip only when inputs are missing."""
    present = [row for row in rows if isinstance(row, dict)]
    if not present:
        return "skipped", missing_reason
    statuses = [str(row.get("status") or "") for row in present]
    if any(status == "fail" for status in statuses):
        return "fail", None
    if any(status == "advisory" for status in statuses):
        return "advisory", None
    if any(status == "pass" for status in statuses):
        return "pass", None
    if statuses and all(status == "not_applicable" for status in statuses):
        return "not_applicable", None
    reasons = []
    for row in present:
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        reason = evidence.get("reason")
        if reason:
            reasons.append(str(reason))
    return "skipped", ",".join(reasons) if reasons else missing_reason


def coerce_timeline_defaults(timeline: CraftTimeline) -> tuple[CraftTimeline, list[str]]:
    """Apply block_default coercions in enforce mode. Shadow logs only."""
    applied: list[str] = []
    mode = craft_mode()
    if mode == "off":
        return timeline, applied
    gate = optin_effect_gate(timeline)
    if gate["status"] != "fail":
        return timeline, applied
    if mode == "shadow":
        log.info("craft_would_coerce", findings=gate["evidence"].get("findings"))
        return timeline, applied
    keep_speed = timeline.creator_asked_speed or timeline.template_authored
    keep_flash = timeline.creator_asked_transition or timeline.template_authored
    for cut in timeline.cuts:
        token = (cut.transition_in or "").strip().lower().replace("_", "-")
        if not keep_speed and (
            token in {"speed-ramp", "speed_ramp"} or abs(cut.speed_factor - 1.0) > _SPEED_EPS
        ):
            cut.speed_factor = 1.0
            cut.transition_in = "hard-cut"
            applied.append("speed_ramp_coerced_to_normal")
            log.info("speed_ramp_coerced_to_normal", cut_id=cut.cut_id)
        if not keep_flash and token in {"flash", "fade-white", "fade_white", "flash-white"}:
            cut.transition_in = "hard-cut"
            applied.append("flash_interstitial_coerced")
    return timeline, applied
