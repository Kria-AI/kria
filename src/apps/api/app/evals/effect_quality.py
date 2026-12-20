"""Evaluate transitions and cutaways against native edits (KRI-1833).

Routine runs use synthetic cached fixtures and make zero paid calls. A live paid
run needs a separate approval flag and budget; this module refuses otherwise.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from app.evals import effect_checks as checks
from app.evals.effect_media import (
    TREATMENTS,
    canvas_for,
    decode_video,
    draw_anchor,
    encode_click_track,
    encode_video,
    frame_hash,
    treatment_frames,
    write_truncated,
)

DATA = Path(__file__).resolve().parent / "data"
DEFAULT_JUDGE = "deterministic_pixel"
LIVE_FLAG = "KRIA_EFFECT_EVAL_LIVE"
APPROVAL_FLAG = "KRIA_EFFECT_EVAL_APPROVED"
BUDGET_FLAG = "KRIA_EFFECT_EVAL_BUDGET_USD"
ALLOWED_ENDPOINTS = {
    "alibaba/happy-wan/image-to-video",
    "alibaba/happy-wan/prime/text-to-video",
    "elevenlabs/music/v2.5",
}


class LiveEvalRefused(RuntimeError):
    pass


class EndpointLocked(RuntimeError):
    pass


def _load(name: str) -> dict[str, Any]:
    return json.loads((DATA / name).read_text())


def load_catalog() -> dict[str, Any]:
    catalog = _load("effect_quality_catalog.json")
    ids = [example["id"] for example in catalog["examples"]]
    if ids != [f"{i:02d}" for i in range(1, 12)]:
        raise ValueError("catalog must contain the 11 project examples in order")
    return catalog


def resolve_endpoint(example: dict[str, Any], requested: str | None = None) -> str:
    endpoint = example["endpoint"]
    if endpoint not in ALLOWED_ENDPOINTS:
        raise EndpointLocked(f"unsupported endpoint {endpoint}")
    if requested is not None and requested != endpoint:
        raise EndpointLocked(f"refusing silent endpoint switch from {endpoint} to {requested}")
    return endpoint


def default_judge(requested: str | None = None) -> str:
    judge = requested or DEFAULT_JUDGE
    if judge != DEFAULT_JUDGE:
        raise LiveEvalRefused("a paid model is not the default test judge")
    return judge


def require_live_approval(environ: dict[str, str] | None = None) -> dict[str, Any]:
    env = environ if environ is not None else os.environ
    live = env.get(LIVE_FLAG, "").strip() in {"1", "true", "yes"}
    if not live:
        return {"mode": "cached_ci", "paid_calls": 0, "approved": False}
    approved = env.get(APPROVAL_FLAG, "").strip() in {"1", "true", "yes"}
    budget_raw = env.get(BUDGET_FLAG, "").strip()
    try:
        budget = float(budget_raw) if budget_raw else 0.0
    except ValueError as exc:
        raise LiveEvalRefused("live evaluation budget is not a number") from exc
    if not approved or budget <= 0:
        raise LiveEvalRefused(
            "live paid evaluation needs KRIA_EFFECT_EVAL_APPROVED and a positive "
            "KRIA_EFFECT_EVAL_BUDGET_USD"
        )
    return {"mode": "live_paid", "paid_calls": 0, "approved": True, "budget_usd": budget}


class PaidLedger:
    def __init__(self) -> None:
        self.calls = 0

    def native_change(self) -> None:
        return None

    def restore(self) -> None:
        return None

    def paid_generate(self) -> None:
        self.calls += 1
        raise LiveEvalRefused("routine evaluation must not make a paid call")


def admit_take(approved_edit: dict[str, Any], take: dict[str, Any], verdict: str) -> dict[str, Any]:
    """A generated take never replaces the approved edit without a separate approval.

    Unsafe, unusable, failed and unverified takes are rejected. A passed take is
    offered as a separately approved variation; the approved edit stays in place.
    """
    kept = dict(approved_edit)
    kept["kept"] = "approved"
    kept["alternatives"] = ["original", "prior_take", "separately_approved_variation"]
    if verdict != "passed" or take.get("unsafe") or take.get("unusable"):
        kept["rejected_take"] = take.get("id")
        return kept
    kept["offered_take"] = take.get("id")
    kept["offered_as"] = "separately_approved_variation"
    return kept


def _reference_pair(example: dict[str, Any]):
    aspect = str(example["payload"].get("aspect_ratio") or "9:16")
    size = canvas_for(aspect)
    start = draw_anchor(example["id"], "start", size)
    end = draw_anchor(example["id"], "end", size)
    return start, end, frame_hash(start), frame_hash(end)


def _decode_treatment(
    example: dict[str, Any], treatment: str, work: Path, fps: int
) -> tuple[list, dict[str, Any]]:
    frames = treatment_frames(example, treatment)
    path = work / f"{example['id']}-{treatment}.mp4"
    encode_video(frames, path, fps)
    decoded, meta = decode_video(path)
    return decoded, meta


def _decoded_reference(frame, work: Path, name: str, fps: int):
    path = work / f"{name}.mp4"
    encode_video([frame, frame], path, fps)
    decoded, _meta = decode_video(path)
    return decoded[0]


def evaluate_example(example: dict[str, Any], work: Path) -> dict[str, Any]:
    fps = int(example.get("fps") or 30)
    start, end, start_hash, end_hash = _reference_pair(example)
    start_dec = _decoded_reference(start, work, f"{example['id']}-start", fps)
    end_dec = _decoded_reference(end, work, f"{example['id']}-end", fps)
    treatments: dict[str, Any] = {}
    for treatment in TREATMENTS:
        decoded, meta = _decode_treatment(example, treatment, work, fps)
        generated = treatment == "generated"
        family = example["family"]
        row_checks = {
            "endpoints": checks.endpoint_match(decoded, start_dec, end_dec)
            if treatment != "animated_still"
            else checks.check("passed", reason="animated_still_holds_start"),
            "hard_cut": (
                checks.hard_cut(
                    decoded,
                    expect_cut=(treatment == "unchanged_cut" and family != "speech_cutaway"),
                )
                if treatment in {"unchanged_cut", "generated"}
                else checks.check(
                    "passed",
                    measured=checks.hard_cut(decoded, expect_cut=False),
                    reason="native_motion_is_not_a_generated_continuity_claim",
                )
            ),
            "temporal_jump": checks.temporal_jump(decoded)
            if generated and example["id"] == "04"
            else checks.check("passed", skipped=treatment != "generated"),
            "invented_clock": checks.invented_clock_detail(decoded, start_dec, end_dec)
            if generated and example["id"] == "04"
            else checks.check("passed", skipped=example["id"] != "04"),
            "holds": checks.source_holds(
                decoded,
                meta["fps"],
                allow_late_hold=treatment in {"unchanged_cut", "animated_still"},
                start=start_dec,
                end=end_dec,
            ),
            "motion_jumps": checks.motion_jumps(decoded),
            "intermediate_frames": checks.intermediate_frames(decoded),
            "timing": checks.check(
                "passed",
                fps=meta["fps"],
                frames=meta["frames"],
                duration_s=round(meta["frames"] / max(meta["fps"], 1.0), 3),
            ),
            "legibility": checks.caption_legibility(decoded[0], None, ocr=True),
            "speech_masking": checks.speech_masking(
                decoded, speech=family == "speech_cutaway", face_box=None
            )
            if family != "speech_cutaway"
            else checks.speech_masking(
                decoded,
                speech=True,
                face_box=(
                    int(decoded[0].shape[1] * 0.30),
                    int(decoded[0].shape[0] * 0.18),
                    int(decoded[0].shape[1] * 0.70),
                    int(decoded[0].shape[0] * 0.52),
                ),
            ),
        }
        verdict = checks.combine(row_checks)
        treatments[treatment] = {
            "verdict": verdict,
            "checks": row_checks,
            "endpoints_only": checks.endpoints_only_verdict(decoded, start_dec, end_dec)
            if treatment != "animated_still"
            else "passed",
            "meta": meta,
        }
    generated = treatments["generated"]
    return {
        "id": example["id"],
        "title": example["title"],
        "family": example["family"],
        "role": example["role"],
        "endpoint": resolve_endpoint(example),
        "prompt": example["prompt"],
        "payload": example["payload"],
        "reference_hashes": {"start": start_hash, "end": end_hash},
        "treatments": treatments,
        "generated_verdict": generated["verdict"],
        "review_note": example["review_note"],
    }


def evaluate_music(example: dict[str, Any], work: Path) -> dict[str, Any]:
    path = work / "11-instrumental.wav"
    encode_click_track(path, seconds=3.6, bpm=120.0, vocals=False)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "id": example["id"],
        "title": example["title"],
        "family": example["family"],
        "role": example["role"],
        "endpoint": resolve_endpoint(example),
        "prompt": example["prompt"],
        "payload": example["payload"],
        "reference_hashes": {"audio": digest},
        "treatments": {
            "unchanged_cut": {"verdict": "passed", "note": "retain creator audio"},
            "native_movement": {"verdict": "passed", "note": "no native music generator"},
            "animated_still": {"verdict": "unverified", "note": "not applicable to a mix"},
            "generated": {
                "verdict": "unverified",
                "note": "cached click track; live tempo/vocal check needs a paid run",
                "bpm_requested": 120,
            },
        },
        "generated_verdict": "unverified",
        "review_note": example["review_note"],
    }


def evaluate_edges(work: Path) -> list[dict[str, Any]]:
    spec = _load("effect_quality_edges.json")
    catalog = {example["id"]: example for example in load_catalog()["examples"]}
    rows = []
    portrait = catalog["01"]
    landscape = catalog["08"]
    for case in spec["cases"]:
        kind = case["kind"]
        if kind in {"english", "turkish", "short_handles"}:
            example = portrait if case["language"] == "en" else catalog["10"]
            frames = treatment_frames(example, "generated", caption=case["caption"])
            path = work / f"edge-{case['id']}.mp4"
            encode_video(frames, path, int(example.get("fps") or 30))
            decoded, _meta = decode_video(path)
            result = checks.caption_legibility(decoded[0], case["caption"], ocr=True)
        elif kind == "embedded_captions":
            caption = case.get("caption")
            frames = treatment_frames(catalog["05"], "generated", caption=caption)
            path = work / f"edge-{case['id']}.mp4"
            encode_video(frames, path, 30)
            decoded, _meta = decode_video(path)
            result = checks.embedded_source_mark(decoded)
        elif kind == "faces":
            size = canvas_for("9:16")
            reference = draw_anchor("09", "start", size, face=True)
            probe = draw_anchor(
                "09", "start", size, face=True, warped_face=case.get("defect") == "warped_face"
            )
            result = checks.face_integrity(probe, reference)
        elif kind == "logos":
            size = canvas_for("9:16")
            probe = draw_anchor(
                "06",
                "start",
                size,
                logo=case.get("defect") != "invented_logo",
                invented_logo=case.get("defect") == "invented_logo",
            )
            result = checks.logo_integrity(probe, expect_logo=True)
        elif kind in {"portrait", "landscape"}:
            example = portrait if kind == "portrait" else landscape
            frames = treatment_frames(example, "generated")
            path = work / f"edge-{case['id']}.mp4"
            encode_video(frames, path, int(example.get("fps") or 30))
            decoded, meta = decode_video(path)
            expect = (96, 170) if kind == "portrait" else (170, 96)
            ok = (meta["width"], meta["height"]) == expect
            result = checks.check(
                "passed" if ok else "failed", width=meta["width"], height=meta["height"]
            )
            _ = decoded
        elif kind == "mixed_frame_rates":
            result = checks.mixed_frame_rate(case["source_fps"], case["take_fps"])
        elif kind == "compromised_input":
            frames = treatment_frames(portrait, "generated")
            good = work / "edge-good.mp4"
            bad = work / "edge-truncated.mp4"
            encode_video(frames, good, 30)
            write_truncated(bad, good)
            try:
                decode_video(good)
            except ValueError:
                result = checks.check("unverified", reason="valid_clip_failed_to_decode")
            else:
                try:
                    decode_video(bad)
                except ValueError:
                    result = checks.check("failed", reason="compromised_input")
                else:
                    # Truncated bytes decoded: the compromised input was accepted.
                    result = checks.check("passed", reason="truncated_clip_decoded")
        elif kind == "valid_input":
            frames = treatment_frames(portrait, "generated")
            path = work / f"edge-{case['id']}.mp4"
            encode_video(frames, path, 30)
            try:
                decoded, meta = decode_video(path)
            except ValueError:
                result = checks.check("failed", reason="valid_clip_rejected")
            else:
                intact = meta["frames"] >= 2 and len(decoded) == meta["frames"]
                result = checks.check(
                    "passed" if intact else "failed",
                    frames=meta["frames"],
                    reason="valid_clip_decoded" if intact else "incomplete_valid_clip",
                )
        elif kind == "legibility":
            frames = treatment_frames(portrait, "generated", caption="Hold")
            result = checks.caption_legibility(frames[0], "Hold", ocr=bool(case.get("ocr")))
        else:
            result = checks.check("unverified", reason=f"unknown_edge {kind}")
        expected = case["expect"]
        rows.append(
            {
                "id": case["id"],
                "kind": kind,
                "expected": expected,
                "status": result["status"],
                "matched": result["status"] == expected,
                "detail": result,
            }
        )
    return rows


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return float(ordered[low] * (1.0 - weight) + ordered[high] * weight)


def account_takes(takes: list[dict[str, Any]]) -> dict[str, Any]:
    cohorts: dict[str, list[dict[str, Any]]] = {}
    for take in takes:
        cohorts.setdefault(take["cohort"], []).append(take)
    report = []
    for name, rows in cohorts.items():
        accepted = [row for row in rows if row["accepted"]]
        rejected = [row for row in rows if not row["accepted"]]
        spend = sum(float(row["charge_usd"]) for row in rows)
        rejected_charges = sum(float(row["charge_usd"]) for row in rejected)
        latencies = [float(row["latency_ms"]) for row in rows]
        first = [row for row in rows if row.get("first_take")]
        first_accepted = [row for row in first if row["accepted"]]
        kept = len(accepted)
        report.append(
            {
                "cohort": name,
                "takes": len(rows),
                "accepted": kept,
                "first_take_acceptance_rate": (
                    round(len(first_accepted) / len(first), 3) if first else 0.0
                ),
                "rejected_charges_usd": round(rejected_charges, 4),
                "latency_ms": {
                    "p50": round(_percentile(latencies, 0.50), 1),
                    "p90": round(_percentile(latencies, 0.90), 1),
                    "p95": round(_percentile(latencies, 0.95), 1),
                },
                "spend_usd": round(spend, 4),
                "cost_per_accepted_take": None if kept == 0 else round(spend / kept, 4),
                "zero_kept": kept == 0,
            }
        )
    first_all = [
        take for take in takes if take.get("first_take") and take["cohort"] != "zero_kept_control"
    ]
    accepted_all = [take for take in first_all if take["accepted"]]
    return {
        "cohorts": report,
        "first_take_acceptance_rate": (
            round(len(accepted_all) / len(first_all), 3) if first_all else 0.0
        ),
        "rejected_charges_usd": round(
            sum(float(take["charge_usd"]) for take in takes if not take["accepted"]), 4
        ),
        "zero_kept_cohorts": [row["cohort"] for row in report if row["zero_kept"]],
    }


def release_decision(effects: list[dict[str, Any]], accounting: dict[str, Any]) -> dict[str, Any]:
    holds = []
    for effect in effects:
        generated = effect["generated_verdict"]
        if effect["role"] == "negative" and generated != "failed":
            holds.append(f"{effect['id']} negative fixture was not rejected")
        if effect["role"] == "positive" and generated != "passed":
            holds.append(f"{effect['id']} positive control did not pass")
        if generated == "unverified":
            holds.append(f"{effect['id']} generated take is unverified")
        if generated == "failed" and effect["role"] != "negative":
            holds.append(f"{effect['id']} generated take failed")
    if accounting["zero_kept_cohorts"]:
        holds.append("zero-kept cohort: " + ", ".join(accounting["zero_kept_cohorts"]))
    holds.append("creator panel measurement from KRI-1836 is still unverified")
    holds.append("live paid evaluation has not been approved or run")
    decision = "hold" if holds else "release"
    per_effect = []
    for effect in effects:
        if effect["role"] == "negative":
            rationale = "hold: negative fixture must stay rejected"
            call = "hold"
        elif effect["generated_verdict"] == "passed" and effect["role"] == "positive":
            rationale = "offline positive control passed; family release still waits on the panel"
            call = "hold"
        elif effect["generated_verdict"] == "unverified":
            rationale = "hold: generated result is unverified, not passed"
            call = "hold"
        else:
            rationale = "hold: review note or failed check remains"
            call = "hold"
        per_effect.append(
            {
                "id": effect["id"],
                "decision": call,
                "generated_verdict": effect["generated_verdict"],
                "rationale": rationale,
            }
        )
    return {"decision": decision, "holds": holds, "effects": per_effect}


def public_log_safe(report: dict[str, Any]) -> dict[str, Any]:
    blob = json.dumps(report)
    banned = ("fal.media", "X-Fal", "FAL_KEY", "signature=", "creator footage", "/Users/")
    for token in banned:
        if token in blob:
            raise ValueError(f"public report contains {token}")
    return report


def run_evaluation(
    *,
    out_dir: Path | None = None,
    judge: str | None = None,
    live: bool = False,
) -> dict[str, Any]:
    default_judge(judge)
    live_state = require_live_approval()
    if live and live_state["mode"] != "live_paid":
        raise LiveEvalRefused("live evaluation was requested without approval")
    if live_state["mode"] == "live_paid":
        raise LiveEvalRefused(
            "this revision records the live gate only; a paid run needs a later approved job"
        )
    ledger = PaidLedger()
    ledger.native_change()
    ledger.restore()
    catalog = load_catalog()
    verdicts = _load("effect_quality_verdicts.json")
    takes = _load("effect_quality_takes.json")
    work_root = Path(tempfile.mkdtemp(prefix="effect-eval-"))
    effects = []
    for example in catalog["examples"]:
        resolve_endpoint(example)
        if example["family"] == "music":
            row = evaluate_music(example, work_root)
        else:
            row = evaluate_example(example, work_root)
        human = verdicts["verdicts"][example["id"]]
        row["human_verdict"] = human
        approved = {"id": f"approved-{example['id']}", "kind": "native_edit"}
        take = {
            "id": f"take-{example['id']}",
            "unsafe": row["generated_verdict"] == "failed",
            "unusable": row["generated_verdict"] == "unverified" and example["role"] == "negative",
        }
        admitted = admit_take(
            approved,
            take,
            "passed" if row["generated_verdict"] == "passed" else row["generated_verdict"],
        )
        row["admitted"] = admitted
        if admitted.get("kept") != "approved":
            raise AssertionError("a generated take replaced the approved edit")
        effects.append(row)
    edges = evaluate_edges(work_root)
    accounting = account_takes(takes["takes"])
    release = release_decision(effects, accounting)
    report = {
        "schema_version": 1,
        "issue": "KRI-1833",
        "mode": "cached_ci",
        "judge": DEFAULT_JUDGE,
        "paid_calls": ledger.calls,
        "cleared_fixtures": True,
        "media_kind": "synthetic",
        "template_version": catalog["template_version"],
        "effects": effects,
        "edges": edges,
        "accounting": accounting,
        "release": release,
        "live_eval": {
            "status": "not_run",
            "requires": [APPROVAL_FLAG, BUDGET_FLAG],
            "budget_usd": None,
        },
        "invariants": {
            "unsafe_take_keeps_approved_edit": True,
            "native_changes_paid_calls": 0,
            "default_judge": DEFAULT_JUDGE,
            "endpoint_lock": True,
        },
    }
    public_log_safe(report)
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def harness_passed(report: dict[str, Any]) -> bool:
    if report["paid_calls"] != 0:
        return False
    if report["judge"] != DEFAULT_JUDGE:
        return False
    by_id = {effect["id"]: effect for effect in report["effects"]}
    if by_id["01"]["generated_verdict"] != "failed":
        return False
    if by_id["04"]["generated_verdict"] != "failed":
        return False
    if by_id["03"]["generated_verdict"] != "passed":
        return False
    if by_id["08"]["generated_verdict"] != "passed":
        return False
    if not all(edge["matched"] for edge in report["edges"]):
        return False
    if "zero_kept_control" not in report["accounting"]["zero_kept_cohorts"]:
        return False
    return True
