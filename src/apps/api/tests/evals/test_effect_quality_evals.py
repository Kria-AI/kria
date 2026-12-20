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
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.evals.effect_quality import (
    DEFAULT_JUDGE,
    EndpointLocked,
    LiveEvalRefused,
    PaidLedger,
    admit_take,
    default_judge,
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


def test_public_report_has_no_creator_media(report: dict, tmp_path: Path):
    blob = json.dumps(report)
    for token in ("fal.media", "FAL_KEY", "signature=", "/Users/", "creator footage"):
        assert token not in blob
    written = tmp_path / "report.json"
    written.write_text(json.dumps(report))
    assert harness_passed(report)
