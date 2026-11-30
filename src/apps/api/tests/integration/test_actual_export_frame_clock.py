"""KRI-810: the exact displayed-frame clock, read from decoded exports.

Moved unchanged out of test_actual_export_verification.py (KRI-1670) so one test file no longer
holds seven minutes of work; the source fixtures and encoders it uses still live there.
"""

# ruff: noqa: F811 -- imported pytest fixtures

from __future__ import annotations

import json
import subprocess
import uuid

import numpy as np
import pytest

from app.services import actual_export_verification as measured
from app.services.actual_export_verification import verify_actual_export
from tests.integration.test_actual_export_verification import (
    FFMPEG,
    FFPROBE,
    _single_clip,
    encode,
    exports,  # noqa: F401
    ffmpeg,
    report_missing_export_evidence,  # noqa: F401
    status,
)

pytestmark = [pytest.mark.timeout(120), pytest.mark.journey("kri-492-length-ownership")]

# --- KRI-810: exact displayed-frame clock ---
#
# Failure modes written before the verifier change (plan F3/F4/F6-F9/F12):
# - a non-frame-grid source_start (1.508 s at 30 fps) makes the last sample of a
#   clip compare the neighbour of the frame the renderer displayed;
# - a one-frame display tolerance must not compound into a wider window, so a
#   moving picture shifted by one or two whole frames still fails;

CLOCK_START = 1.508
CLOCK_DURATION = 2.812


@pytest.fixture(scope="module")
def moving(exports):
    """Every frame differs: diagonal stripes advance 23 px per 30 fps frame."""
    root, _, _ = exports
    path = root / "moving.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "nullsrc=s=640x360:r=30:d=6,"
        r"geq=lum='255*lt(mod(X+Y-N*23\,150)\,75)':cb=128:cr=128,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        path,
    )
    return path


def _cut(root, source, *, start, duration, fps=30):
    path = root / f"{uuid.uuid4()}.mp4"
    ffmpeg(
        "-i",
        source,
        "-filter_complex",
        f"[0:v]trim=start={start}:duration={duration},setpts=PTS-STARTPTS[v]",
        "-map",
        "[v]",
        "-r",
        fps,
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        path,
    )
    return path


def _composited(root, source, *, start, duration, fps=30, next_frame_at=None):
    """Render a cut the way a compositor does, independent of FFmpeg's resampler.

    Output frame n shows the last source frame presented at/before
    start + n/fps (held frames repeat). FFmpeg's trim + -r conversion picks a
    different frame across versions on VFR input, so it cannot stand in for
    the phone here.
    """

    def probe(entries):
        return subprocess.run(
            [
                FFPROBE,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                entries,
                "-of",
                "csv=p=0",
                str(source),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout

    width, height = (int(value) for value in probe("stream=width,height").strip().split(","))
    clock = [float(line.split(",")[0]) for line in probe("frame=pts_time").split()]
    raw = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-i",
            str(source),
            "-fps_mode",
            "passthrough",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout
    size = width * height * 3
    assert len(raw) == size * len(clock) and clock == sorted(clock)
    chosen = [
        max(i for i, t in enumerate(clock) if t <= start + n / fps + 1e-6)
        for n in range(round(duration * fps))
    ]
    if next_frame_at is not None:
        chosen[next_frame_at] = min(chosen[next_frame_at] + 1, len(clock) - 1)
    path = root / f"{uuid.uuid4()}.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        input=b"".join(raw[i * size : (i + 1) * size] for i in chosen),
        check=True,
        capture_output=True,
        timeout=60,
    )
    return path


@pytest.mark.parametrize(
    "shift_frames,expected", [(0, "checked"), (1, "rejected"), (-1, "rejected")]
)
def test_on_grid_whole_clip_frame_shift_never_counts_as_checked(
    exports, moving, shift_frames, expected
):
    """KRI-831: independent frame-clock exports, not a widened pixel threshold."""
    root, _, recipe = exports
    recipe = _single_clip(recipe, start=1.5, duration=CLOCK_DURATION)
    output = _composited(root, moving, start=1.5 + shift_frames / 30, duration=CLOCK_DURATION)
    report = verify_actual_export(output, status(recipe), {"a": moving})
    (root / f"kri831-on-grid-{shift_frames}.json").write_text(
        json.dumps({"expected": expected, "output": str(output), "report": report}, indent=2)
    )
    assert report["status"] == expected, report
    pictures = [check for check in report["checks"] if check["kind"] == "picture"]
    assert pictures
    if shift_frames:
        assert any(check["status"] == "failed" for check in pictures), report
    # KRI-1042: the stored per-sample evidence names the source frame the export
    # really showed (the previous one included), while the verdict above is unchanged.
    (picture,) = pictures
    shown = {0: "displayed", 1: "next", -1: "previous"}[shift_frames]
    assert len(picture["sample_evidence"]) == picture["samples"], picture
    for sample in picture["sample_evidence"]:
        assert sample[f"ssim_{shown}"] >= 0.95, picture["sample_evidence"]
        assert all(
            sample[f"ssim_{frame}"] < 0.95
            for frame in ("previous", "displayed", "next")
            if frame != shown and f"ssim_{frame}" in sample
        ), picture["sample_evidence"]


@pytest.mark.parametrize("order,expected", [(("a", "b"), "checked"), (("b", "a"), "rejected")])
def test_unknown_source_frame_clock_keeps_the_nominal_verdict_and_its_evidence(
    exports, monkeypatch, order, expected
):
    """KRI-1042: per-sample evidence never turns the nominal-clock fallback into missing."""
    root, sources, recipe = exports
    output = encode(root, sources, order=order)

    def unknown_clock(*args, **kwargs):
        raise ValueError("missing_frame_clock")

    monkeypatch.setattr(measured, "_frame_clock", unknown_clock)
    report = verify_actual_export(output, status(recipe), sources)
    assert report["status"] == expected, report
    pictures = [c for c in report["checks"] if c["kind"] == "picture"]
    assert {c["picture_clock"] for c in pictures} == {"nominal-v1"}
    for picture in pictures:
        assert len(picture["sample_evidence"]) == picture["samples"]
        assert all(
            set(sample) == {"ssim_displayed", "error_displayed"}
            for sample in picture["sample_evidence"]
        )


@pytest.mark.parametrize("displayed_ssim,uses_profile", [(0.94996, True), (0.95004, False)])
def test_picture_evidence_preserves_profile_threshold_decisions(
    exports, moving, monkeypatch, displayed_ssim, uses_profile
):
    from app.services.export_verification_admin import PictureSample

    root, _, recipe = exports
    recipe = _single_clip(recipe, start=1.5, duration=CLOCK_DURATION)
    output = _composited(root, moving, start=1.5, duration=CLOCK_DURATION)
    picture_scores = measured._picture_scores

    def threshold_scores(reference, actual, mask):
        _, score = picture_scores(reference, actual, mask)
        return np.float64(0.023456), np.float64(displayed_ssim if score >= 0.95 else 0.7)

    monkeypatch.setattr(measured, "_picture_scores", threshold_scores)
    report = json.loads(json.dumps(verify_actual_export(output, status(recipe), {"a": moving})))
    assert report["status"] == "checked", report
    (picture,) = [check for check in report["checks"] if check["kind"] == "picture"]
    assert picture["profile_samples"] == (picture["samples"] if uses_profile else 0), picture
    below_bar = [sample for sample in picture["sample_evidence"] if sample["ssim_displayed"] < 0.95]
    assert picture["profile_samples"] == len(below_bar), picture
    for sample in picture["sample_evidence"]:
        validated = PictureSample.model_validate(sample)
        assert validated.ssim_displayed == displayed_ssim
        assert validated.error_displayed == 0.023456


def test_on_grid_single_neighbour_frame_remains_allowed(exports, moving):
    """KRI-831: retain isolated resampling tolerance, without shifting the whole clip."""
    root, _, recipe = exports
    recipe = _single_clip(recipe, start=1.5, duration=CLOCK_DURATION)
    output = _composited(root, moving, start=1.5, duration=CLOCK_DURATION, next_frame_at=3)
    report = verify_actual_export(output, status(recipe), {"a": moving})
    (root / "kri831-single-neighbour.json").write_text(
        json.dumps({"expected": "checked", "output": str(output), "report": report}, indent=2)
    )
    assert report["status"] == "checked", report
    pictures = [check for check in report["checks"] if check["kind"] == "picture"]
    assert len(pictures) == 1
    assert pictures[0]["neighbour_samples"] == 1


def test_on_grid_original_export_keeps_resampled_proxy_tolerance(exports, moving):
    """A correct original clock need not share its resampled proxy's sample grid."""
    root, _, recipe = exports
    proxy = root / "moving-proxy-2997.mp4"
    ffmpeg(
        "-i",
        moving,
        "-r",
        "30000/1001",
        "-fps_mode",
        "cfr",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        proxy,
    )
    recipe = _single_clip(recipe, start=0, duration=CLOCK_DURATION)
    output = _composited(root, moving, start=0, duration=CLOCK_DURATION)
    request = status(recipe)
    report = verify_actual_export(output, request, {"a": proxy})
    (root / "kri831-resampled-proxy.json").write_text(
        json.dumps(
            {
                "expected": "checked",
                "output": str(output),
                "source_proxy": str(proxy),
                "request": request.model_dump(mode="json"),
                "report": report,
            },
            indent=2,
        )
    )
    assert report["status"] == "checked", report


@pytest.mark.parametrize(
    "shift_frames,expected",
    [(0, "checked"), (1, "rejected"), (2, "rejected"), (-2, "rejected")],
)
def test_off_grid_source_start_compares_the_displayed_frame_without_widening_the_window(
    exports, moving, shift_frames, expected
):
    root, _, recipe = exports
    recipe = _single_clip(recipe, start=CLOCK_START, duration=CLOCK_DURATION)
    output = _cut(root, moving, start=CLOCK_START + shift_frames / 30, duration=CLOCK_DURATION)
    report = verify_actual_export(output, status(recipe), {"a": moving})
    assert report["status"] == expected, report
    picture = [c for c in report["checks"] if c["kind"] == "picture"]
    assert picture and all(c["picture_clock"] == "output-pts-bracketed-v1" for c in picture)
    if expected == "rejected":
        assert any(c["status"] == "failed" for c in picture), report


def test_variable_frame_rate_proxy_with_held_frames_matches_its_cfr_export(exports, moving):
    """A proxy that holds frames (15 fps stretch) against the 30 fps render of it."""
    root, _, recipe = exports
    proxy = root / "moving-vfr.mp4"
    ffmpeg(
        "-i",
        moving,
        "-vf",
        "setpts='if(lt(N,45),N,45+(N-45)*2)/(30*TB)'",
        "-fps_mode",
        "vfr",
        "-t",
        "6",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        proxy,
    )
    recipe = _single_clip(recipe, start=CLOCK_START, duration=CLOCK_DURATION)
    output = _composited(root, proxy, start=CLOCK_START, duration=CLOCK_DURATION)
    report = verify_actual_export(output, status(recipe), {"a": proxy})
    assert report["status"] == "checked", [c for c in report["checks"] if c["status"] != "passed"]
