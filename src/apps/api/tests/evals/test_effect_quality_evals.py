"""KRI-1833: cached evaluation of transitions and cutaways. Zero paid calls.

Failure modes written before the harness:
- F1 01 hard cut at the tunnel exit is rejected even when start/end frames match
- F2 04 temporal jump and invented clock detail are rejected even when endpoints match
- F3 03 palace gates and 08 Lisbon pass as positive controls
- F4 start/end-only scoring would accept the two negatives (wrong-content control)
- F5 unverified is distinct from passed
- F6 an unsafe take never replaces the approved edit
- F7 native changes and restoration make zero paid calls
- F8 a silent endpoint switch is refused
- F9 a paid model is not the default judge
- F10 live paid evaluation needs separate approval and budget
- F11 public reports contain no creator media or signed links
- F12 zero-kept cohorts are flagged; cost per accepted take is not reported as zero
- F13 Turkish, English, short handles, captions, faces, logos, portrait, landscape,
  mixed frame rates and compromised input are covered
- F14 a clean 01 take with the hard-cut defect removed passes every check
- F15 invented clock fails only when digit glyphs are present, not on the sunset
- F16 embedded source marks are measured from decoded frames; a clean frame passes
- F17 a truncated clip fails decode; a valid clip passes
- F18 a late snap-hold fails; a continuous blend does not
- F19 speech masking uses the measured face band, not a hardcoded pass
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.evals.effect_checks import (
    embedded_source_mark,
    invented_clock_detail,
    source_holds,
    speech_masking,
)
from app.evals.effect_media import (
    canvas_for,
    decode_video,
    draw_anchor,
    encode_video,
    treatment_frames,
    write_truncated,
)
from app.evals.effect_quality import (
    DEFAULT_JUDGE,
    EndpointLocked,
    LiveEvalRefused,
    PaidLedger,
    admit_take,
    default_judge,
    evaluate_edges,
    evaluate_example,
    harness_passed,
    load_catalog,
    require_live_approval,
    resolve_endpoint,
    run_evaluation,
)

CATALOG = load_catalog()
PROMPTS = {
    "01": (
        "One uninterrupted live-action FPV speed ramp. Accelerate hard forward and slightly "
        "down, aiming directly into the shadowed road tunnel under the central stone arch. "
        "Masonry rushes over the lens with strong natural radial motion blur, deep shade "
        "briefly fills the frame. Shoot out of the far end into bright daylight, now gliding "
        "forward on the sunny marina walkway in the exact end image. Smoothly decelerate. "
        "The architecture stays solid. No cuts, fades, titles or graphic effects."
    ),
    "04": (
        "An impossible optical match cut in one continuous camera move. Punch in very quickly "
        "toward the small round clock face near the top of the tower, centering it as it gets "
        "huge. A warm amber sun glint expands across the whole lens for a brief instant. Pull "
        "rapidly back from that same glowing golden disc, now the setting sun on the horizon "
        "beyond the sea, easing to a stop in the exact end frame. Photographic realism, smooth "
        "speed ramp. No crossfade, invented text or overlays."
    ),
}


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> dict:
    out = tmp_path_factory.mktemp("effect-eval")
    return run_evaluation(out_dir=out)


def test_catalog_locks_the_eleven_verbatim_examples():
    examples = CATALOG["examples"]
    assert [example["id"] for example in examples] == [f"{i:02d}" for i in range(1, 12)]
    by_id = {example["id"]: example for example in examples}
    assert by_id["01"]["prompt"] == PROMPTS["01"]
    assert by_id["04"]["prompt"] == PROMPTS["04"]
    assert by_id["01"]["endpoint"] == "alibaba/happy-wan/image-to-video"
    assert by_id["09"]["endpoint"] == "alibaba/happy-wan/prime/text-to-video"
    assert by_id["11"]["endpoint"] == "elevenlabs/music/v2.5"
    assert by_id["01"]["payload"]["aspect_ratio"] == "9:16"
    assert by_id["08"]["payload"]["duration"] == 3
    assert CATALOG["cleared"] is True
    assert CATALOG["media_kind"] == "synthetic"


def test_negative_fixtures_fail_even_when_endpoints_match(report: dict):
    by_id = {effect["id"]: effect for effect in report["effects"]}
    for example_id in ("01", "04"):
        generated = by_id[example_id]["treatments"]["generated"]
        assert generated["checks"]["endpoints"]["status"] == "passed"
        assert generated["endpoints_only"] == "passed"
        assert generated["verdict"] == "failed"
        if example_id == "01":
            assert generated["checks"]["hard_cut"]["status"] == "failed"
        else:
            assert generated["checks"]["temporal_jump"]["status"] == "failed"
            assert generated["checks"]["invented_clock"]["status"] == "failed"


def test_positive_controls_pass(report: dict):
    by_id = {effect["id"]: effect for effect in report["effects"]}
    assert by_id["03"]["generated_verdict"] == "passed"
    assert by_id["08"]["generated_verdict"] == "passed"


def test_four_treatments_share_identical_material(report: dict):
    for effect in report["effects"]:
        if effect["family"] == "music":
            continue
        assert set(effect["treatments"]) == {
            "unchanged_cut",
            "native_movement",
            "animated_still",
            "generated",
        }
        hashes = effect["reference_hashes"]
        assert len(hashes["start"]) == 64
        assert len(hashes["end"]) == 64
        generated = effect["treatments"]["generated"]["checks"]
        for key in (
            "intermediate_frames",
            "timing",
            "holds",
            "motion_jumps",
            "legibility",
            "speech_masking",
        ):
            assert key in generated
        assert effect["human_verdict"]["human"] in {"reject", "keep", "hold", "unverified"}


def test_unverified_is_not_passed(report: dict):
    music = next(effect for effect in report["effects"] if effect["id"] == "11")
    assert music["generated_verdict"] == "unverified"
    assert music["generated_verdict"] != "passed"
    ocr = next(edge for edge in report["edges"] if edge["id"] == "ocr-unavailable")
    assert ocr["status"] == "unverified"
    assert ocr["status"] != "passed"


def test_edge_cases_match_expected_status(report: dict):
    kinds = {edge["kind"] for edge in report["edges"]}
    assert {
        "english",
        "turkish",
        "short_handles",
        "embedded_captions",
        "faces",
        "logos",
        "portrait",
        "landscape",
        "mixed_frame_rates",
        "compromised_input",
    } <= kinds
    unmatched = [edge["id"] for edge in report["edges"] if not edge["matched"]]
    assert unmatched == []


def test_rejected_take_never_replaces_approved_edit(report: dict):
    by_id = {effect["id"]: effect for effect in report["effects"]}
    for example_id in ("01", "04"):
        admitted = by_id[example_id]["admitted"]
        assert admitted["kept"] == "approved"
        assert admitted["rejected_take"] == f"take-{example_id}"
        assert admitted["alternatives"] == [
            "original",
            "prior_take",
            "separately_approved_variation",
        ]
    kept = admit_take(
        {"id": "approved"},
        {"id": "take", "unsafe": True},
        "failed",
    )
    assert kept["kept"] == "approved"
    offered = admit_take({"id": "approved"}, {"id": "take-03"}, "passed")
    assert offered["kept"] == "approved"
    assert offered["offered_as"] == "separately_approved_variation"
    for effect in report["effects"]:
        assert effect["admitted"]["kept"] == "approved"


def test_native_changes_and_restore_make_zero_paid_calls(report: dict):
    assert report["paid_calls"] == 0
    ledger = PaidLedger()
    ledger.native_change()
    ledger.restore()
    assert ledger.calls == 0
    with pytest.raises(LiveEvalRefused):
        ledger.paid_generate()


def test_endpoint_lock_and_default_judge():
    example = CATALOG["examples"][0]
    assert resolve_endpoint(example) == example["endpoint"]
    with pytest.raises(EndpointLocked):
        resolve_endpoint(example, "alibaba/happy-wan/prime/text-to-video")
    assert default_judge() == DEFAULT_JUDGE
    with pytest.raises(LiveEvalRefused):
        default_judge("gpt-4o")


def test_live_paid_evaluation_requires_approval_and_budget():
    assert require_live_approval({})["mode"] == "cached_ci"
    with pytest.raises(LiveEvalRefused):
        require_live_approval({"KRIA_EFFECT_EVAL_LIVE": "1"})
    with pytest.raises(LiveEvalRefused):
        require_live_approval(
            {
                "KRIA_EFFECT_EVAL_LIVE": "1",
                "KRIA_EFFECT_EVAL_APPROVED": "1",
                "KRIA_EFFECT_EVAL_BUDGET_USD": "0",
            }
        )
    allowed = require_live_approval(
        {
            "KRIA_EFFECT_EVAL_LIVE": "1",
            "KRIA_EFFECT_EVAL_APPROVED": "1",
            "KRIA_EFFECT_EVAL_BUDGET_USD": "2",
        }
    )
    assert allowed["mode"] == "live_paid"
    assert allowed["budget_usd"] == 2.0


def test_accounting_and_release_hold(report: dict):
    accounting = report["accounting"]
    assert "zero_kept_control" in accounting["zero_kept_cohorts"]
    zero = next(row for row in accounting["cohorts"] if row["cohort"] == "zero_kept_control")
    assert zero["zero_kept"] is True
    assert zero["cost_per_accepted_take"] is None
    assert accounting["rejected_charges_usd"] > 0
    assert "p50" in accounting["cohorts"][0]["latency_ms"]
    assert report["release"]["decision"] == "hold"
    assert report["live_eval"]["status"] == "not_run"
    assert report["live_eval"]["requires"] == [
        "KRIA_EFFECT_EVAL_APPROVED",
        "KRIA_EFFECT_EVAL_BUDGET_USD",
    ]


def _example(example_id: str) -> dict:
    return dict(next(example for example in CATALOG["examples"] if example["id"] == example_id))


def _decoded_still(frame, tmp_path: Path, name: str):
    path = tmp_path / f"{name}.mp4"
    encode_video([frame, frame], path, 30)
    decoded, _meta = decode_video(path)
    return decoded[0]


def test_clean_negative_fixture_passes_when_defect_removed(tmp_path: Path):
    clean = _example("01")
    clean["generated_defect"] = None
    row = evaluate_example(clean, tmp_path)
    generated = row["treatments"]["generated"]
    assert generated["checks"]["endpoints"]["status"] == "passed"
    assert generated["checks"]["hard_cut"]["status"] == "passed"
    assert generated["verdict"] == "passed"
    assert all(item["status"] == "passed" for item in generated["checks"].values())


def test_invented_clock_detects_digits_not_the_sunset(tmp_path: Path):
    size = canvas_for("9:16")
    start = _decoded_still(draw_anchor("04", "start", size), tmp_path, "clock-start")
    end = _decoded_still(draw_anchor("04", "end", size), tmp_path, "clock-end")
    clean = _example("04")
    clean["generated_defect"] = None
    clean_row = evaluate_example(clean, tmp_path)
    assert clean_row["treatments"]["generated"]["checks"]["invented_clock"]["status"] == "passed"
    assert clean_row["treatments"]["generated"]["verdict"] == "passed"

    plain_end = invented_clock_detail([end, end, end], start, end)
    assert plain_end["status"] == "passed"

    shipped = evaluate_example(_example("04"), tmp_path)
    invented = shipped["treatments"]["generated"]["checks"]["invented_clock"]
    assert invented["status"] == "failed"
    assert invented["sunset_glyphs"] >= 6

    digit_end = _decoded_still(
        draw_anchor("04", "end", size, clock_digits=True), tmp_path, "clock-digits"
    )
    digits = invented_clock_detail([digit_end, digit_end, digit_end], start, end)
    assert digits["status"] == "failed"

    raw_start = draw_anchor("04", "start", size).astype("float32")
    raw_digit_end = draw_anchor("04", "end", size, clock_digits=True).astype("float32")
    blend_frames = []
    for i in range(12):
        t = i / 11
        mixed = raw_start * (1.0 - t) + raw_digit_end * t
        blend_frames.append(mixed.clip(0, 255).astype("uint8"))
    blend_path = tmp_path / "digit-blend.mp4"
    encode_video(blend_frames, blend_path, 30)
    blend_decoded, _meta = decode_video(blend_path)
    blend_digits = invented_clock_detail(blend_decoded, start, end)
    assert blend_digits["status"] == "failed"
    assert blend_digits["sunset_glyphs"] >= 6


def test_embedded_captions_are_measured_from_decoded_frames(tmp_path: Path):
    captioned = treatment_frames(_example("05"), "generated", caption="KAYNAK YAZI")
    clean = treatment_frames(_example("05"), "generated")
    captioned_path = tmp_path / "captioned.mp4"
    clean_path = tmp_path / "clean.mp4"
    encode_video(captioned, captioned_path, 30)
    encode_video(clean, clean_path, 30)
    captioned_decoded, _ = decode_video(captioned_path)
    clean_decoded, _ = decode_video(clean_path)
    assert embedded_source_mark(captioned_decoded)["status"] == "failed"
    assert embedded_source_mark(clean_decoded)["status"] == "passed"

    edges = {row["id"]: row for row in evaluate_edges(tmp_path)}
    assert edges["embedded-captions"]["status"] == "failed"
    assert edges["embedded-captions"]["detail"]["reason"] == "embedded_source_mark"
    assert edges["clean-uncaptioned"]["status"] == "passed"
    assert edges["clean-uncaptioned"]["detail"]["reason"] == "no_embedded_mark"


def test_compromised_input_depends_on_decode(tmp_path: Path):
    frames = treatment_frames(_example("01"), "generated")
    good = tmp_path / "good.mp4"
    bad = tmp_path / "truncated.mp4"
    encode_video(frames, good, 30)
    write_truncated(bad, good)
    decoded, meta = decode_video(good)
    assert meta["frames"] >= 2
    assert len(decoded) == meta["frames"]
    try:
        decode_video(bad)
        truncated_decoded = True
    except ValueError:
        truncated_decoded = False
    assert truncated_decoded is False

    edges = {row["id"]: row for row in evaluate_edges(tmp_path)}
    assert edges["valid-clip"]["status"] == "passed"
    assert edges["compromised-truncated"]["status"] == "failed"
    assert edges["compromised-truncated"]["detail"]["reason"] == "compromised_input"


def test_source_holds_fail_a_late_snap_and_pass_a_blend(tmp_path: Path):
    late = evaluate_example(_example("02"), tmp_path)
    blend = evaluate_example(_example("03"), tmp_path)
    assert late["treatments"]["generated"]["checks"]["holds"]["status"] == "failed"
    assert late["treatments"]["generated"]["checks"]["holds"]["late_hold"] is True
    assert blend["treatments"]["generated"]["checks"]["holds"]["status"] == "passed"
    frames = treatment_frames(_example("03"), "generated")
    path = tmp_path / "blend.mp4"
    encode_video(frames, path, 30)
    decoded, meta = decode_video(path)
    start = decoded[0]
    end = decoded[-1]
    assert source_holds(decoded, meta["fps"], start=start, end=end)["status"] == "passed"

    held = [frame.copy() for frame in decoded]
    for frame in held[4:8]:
        frame[:] = 0
    broken = source_holds(held, meta["fps"], start=start, end=end)
    assert broken["status"] == "failed"
    assert broken["broken_hold"] is True


def test_speech_masking_uses_the_measured_face_band(report: dict, tmp_path: Path):
    by_id = {effect["id"]: effect for effect in report["effects"]}
    for example_id in ("09", "10"):
        measured = by_id[example_id]["treatments"]["generated"]["checks"]["speech_masking"]
        assert "covered_frames" in measured
        assert measured.get("reason") != "cutaway_covers_picture_audio_kept"
        assert measured["status"] == "passed"

    frames = treatment_frames(_example("09"), "generated")
    path = tmp_path / "speech.mp4"
    encode_video(frames, path, 24)
    decoded, _meta = decode_video(path)
    box = (
        int(decoded[0].shape[1] * 0.30),
        int(decoded[0].shape[0] * 0.18),
        int(decoded[0].shape[1] * 0.70),
        int(decoded[0].shape[0] * 0.52),
    )
    masked = [frame.copy() for frame in decoded]
    for frame in masked:
        frame[box[1] : box[3], box[0] : box[2]] = 0
    assert speech_masking(masked, speech=True, face_box=box)["status"] == "failed"
    assert speech_masking(decoded, speech=True, face_box=box)["status"] == "passed"


def test_public_report_has_no_creator_media(report: dict, tmp_path: Path):
    blob = json.dumps(report)
    for token in ("fal.media", "FAL_KEY", "signature=", "/Users/", "creator footage"):
        assert token not in blob
    written = tmp_path / "report.json"
    written.write_text(json.dumps(report))
    assert harness_passed(report)
