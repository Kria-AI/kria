"""KRI-1042: the frame profile against a soft analysis proxy, read from decoded exports.

Moved unchanged out of test_actual_export_verification.py (KRI-1670) so one test file no longer
holds seven minutes of work; the source fixtures and encoders it uses still live there.
"""

# ruff: noqa: F811 -- imported pytest fixtures

from __future__ import annotations

import copy
import json
import subprocess
import uuid

import pytest

from app.services.actual_export_verification import verify_actual_export
from tests.integration.test_actual_export_verification import (
    FFMPEG,
    _single_clip,
    exports,  # noqa: F401
    ffmpeg,
    report_missing_export_evidence,  # noqa: F401
    status,
)

pytestmark = [pytest.mark.timeout(120), pytest.mark.journey("kri-492-length-ownership")]

# --- KRI-1042: frame profile against a soft analysis proxy (verifier v5) ---
#
# Failure modes written before the verifier change:
# - the phone's analysis proxy is 568x320 at ~0.7 Mbps; against it a correct export of
#   detailed handheld footage scores 0.91-0.95 SSIM, under the 0.95 bar (Lisbon job
#   3daccc8c), so the export is rejected;
# - a one- or two-frame shift either way, or a cut two frames late, moves the best match
#   to a neighbouring source frame; a lower bar must still reject it, on fast footage,
#   and on a slow zoom where the shifted picture still scores 0.89-0.95;
# - a 30 fps proxy of a 25 fps original shows some pictures twice; a repeated neighbour
#   must not read as a shift, and is no evidence against one;
# - still footage has no best frame, so below the exact bar it must not pass;
# - a wrong clip, a 2% zoom or a 1% offset keeps the timing but not the picture.

SOFT_SOURCES = {
    # Mandelbrot detail (still at this scale), then the camera over 1600x900 of it.
    "handheld": (
        0.06,
        "crop=1280:720:x='160+80*sin(2*PI*0.9*t)+16*sin(2*PI*5.3*t)'"
        ":y='90+50*sin(2*PI*0.6*t+1)+12*sin(2*PI*4.1*t)',tmix=frames=2",
    ),
    "calm": (0.02, "crop=1280:720:x='160+45*t':y='90+10*t'"),
    "zoom": (
        0.02,
        "zoompan=z=1+0.08*it:d=1:x=iw/2-(iw/zoom/2):y=ih/2-(ih/zoom/2):s=1280x720:fps=25",
    ),
    "still_grain": (0.06, "crop=1280:720:x=160:y=90,noise=alls=40:allf=t"),
}
SOFT_EXPORT = (270, 480)
# The phone's analysis proxy (~0.7 Mbps), and one sharp enough to clear the exact bar.
SOFT_PROXY_QUALITY = ("-preset", "medium", "-b:v", "700k", "-maxrate", "800k", "-bufsize", "1400k")
SHARP_PROXY_QUALITY = ("-preset", "medium", "-crf", "10")
SOFT_GEOMETRY = {
    "cover": "crop=ih*9/16:ih",
    "zoom2": "crop=ih*9/16/1.02:ih/1.02",
    "offset1": "crop=ih*9/16:ih:(iw-ih*9/16)/2+0.01*ih*9/16:0",
}


def _raw_frames(source, vf, size):
    raw = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(source), "-vf", f"{vf},scale={size[0]}:{size[1]}"]
        + ["-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout
    frame = size[0] * size[1] * 3
    return [raw[i * frame : (i + 1) * frame] for i in range(len(raw) // frame)]


def _held(frames, fps_in, windows, fps=30):
    """Frame n of each window shows the last source frame at/before start + n/fps."""
    return b"".join(
        frames[min(int((start + n / fps) * fps_in + 1e-6), len(frames) - 1)]
        for start, duration in windows
        for n in range(round(duration * fps))
    )


def _encode_raw(data, size, path, *quality):
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo"]
        + ["-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}", "-r", "30", "-i", "-"]
        + ["-c:v", "libx264", "-pix_fmt", "yuv420p", *quality, str(path)],
        input=data,
        check=True,
        capture_output=True,
        timeout=60,
    )
    return path


@pytest.fixture(scope="module")
def soft_proxy(exports):
    """Per footage: a 568x320 ~0.7 Mbps 30 fps proxy, and an exporter of 9:16 cuts."""
    root, _, _ = exports
    stills, built = {}, {}

    def footage(name, proxy_quality=SOFT_PROXY_QUALITY):
        if (name, proxy_quality) in built:
            return built[name, proxy_quality]
        kind, fps_in = name.rsplit("_", 1)
        scale, camera = SOFT_SOURCES[kind]
        if scale not in stills:
            stills[scale] = root / f"mandelbrot-{scale}.png"
            ffmpeg(
                "-f",
                "lavfi",
                "-i",
                f"mandelbrot=s=1600x900:maxiter=300:start_scale={scale}:end_scale={scale}",
                "-frames:v",
                1,
                stills[scale],
            )
        source = root / f"soft-{name}.mp4"
        ffmpeg(
            "-loop",
            1,
            "-framerate",
            fps_in,
            "-i",
            stills[scale],
            "-t",
            4,
            "-vf",
            f"{camera},format=yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            14,
            source,
        )
        frames = _raw_frames(source, "null", (568, 320))
        proxy = _encode_raw(
            _held(frames, int(fps_in), [(0, len(frames) / int(fps_in))]),
            (568, 320),
            root / f"soft-{name}-proxy-{len(built)}.mp4",
            *proxy_quality,
        )
        cache = {}

        def cut(windows, geometry="cover"):
            if geometry not in cache:
                cache[geometry] = _raw_frames(source, SOFT_GEOMETRY[geometry], SOFT_EXPORT)
            return _encode_raw(
                _held(cache[geometry], int(fps_in), windows),
                SOFT_EXPORT,
                root / f"{uuid.uuid4()}.mp4",
                *("-preset", "fast", "-crf", "17"),
            )

        built[name, proxy_quality] = proxy, cut
        return built[name, proxy_quality]

    return footage


def _portrait(recipe, windows):
    """Contiguous clips of source "a" at (source_start, duration), on a 9:16 canvas."""
    recipe = _single_clip(recipe, start=windows[0][0], duration=windows[0][1])
    recipe.canvas = recipe.canvas.model_copy(update={"width": 1080, "height": 1920})
    template = recipe.tracks[0].clips[0]
    clips, cursor = [], 0.0
    for index, (start, duration) in enumerate(windows):
        clip = copy.deepcopy(template)
        clip.id = f"c{index}"
        clip.source_start, clip.source_duration, clip.timeline_start = start, duration, cursor
        clips.append(clip)
        cursor += duration
    recipe.tracks[0].clips = clips
    return recipe


SOFT_WINDOWS = [(0.5, 1.9)]
ZOOM_WINDOWS = [(1.5, 1.9)]


@pytest.mark.parametrize("footage", ["handheld_25", "handheld_30"])
def test_correct_export_against_a_soft_proxy_passes_on_its_frame_profile(
    exports, soft_proxy, footage
):
    root, _, recipe = exports
    proxy, cut = soft_proxy(footage)
    report = verify_actual_export(
        cut(SOFT_WINDOWS), status(_portrait(recipe, SOFT_WINDOWS)), {"a": proxy}
    )
    (root / f"kri1042-profile-{footage}.json").write_text(json.dumps(report, indent=2))
    assert report["status"] == "checked", report
    (picture,) = [c for c in report["checks"] if c["kind"] == "picture"]
    below_bar = [s for s in picture["sample_evidence"] if s["ssim_displayed"] < 0.95]
    assert below_bar and picture["profile_samples"] == len(below_bar), picture


@pytest.mark.parametrize(
    "footage,export_windows,geometry,recipe_windows",
    [
        ("handheld_25", [(0.5 + 1 / 30, 1.9)], "cover", SOFT_WINDOWS),
        ("handheld_25", [(0.5 - 1 / 30, 1.9)], "cover", SOFT_WINDOWS),
        ("handheld_25", [(0.5 + 2 / 30, 1.9)], "cover", SOFT_WINDOWS),
        ("handheld_25", [(0.5 - 2 / 30, 1.9)], "cover", SOFT_WINDOWS),
        ("handheld_30", [(0.5 + 1 / 30, 1.9)], "cover", SOFT_WINDOWS),
        ("handheld_30", [(0.5 - 1 / 30, 1.9)], "cover", SOFT_WINDOWS),
        ("calm_25", [(0.5 - 1 / 30, 1.9)], "cover", SOFT_WINDOWS),
        ("zoom_25", [(1.5 - 1 / 30, 1.9)], "cover", ZOOM_WINDOWS),
        ("zoom_25", [(1.5 + 2 / 30, 1.9)], "cover", ZOOM_WINDOWS),
        ("zoom_25", [(1.5 - 2 / 30, 1.9)], "cover", ZOOM_WINDOWS),
        ("handheld_25", [(0.5, 1.2 + 2 / 30), (2.6, 1.0 - 2 / 30)], "cover", None),
        ("handheld_25", [(2.0, 1.9)], "cover", SOFT_WINDOWS),
        ("handheld_25", SOFT_WINDOWS, "zoom2", SOFT_WINDOWS),
        ("handheld_25", SOFT_WINDOWS, "offset1", SOFT_WINDOWS),
    ],
    ids=[
        "handheld25-1-frame-late",
        "handheld25-1-frame-early",
        "handheld25-2-frames-late",
        "handheld25-2-frames-early",
        "handheld30-1-frame-late",
        "handheld30-1-frame-early",
        "calm25-1-frame-early",
        "zoom25-1-frame-early",
        "zoom25-2-frames-late",
        "zoom25-2-frames-early",
        "handheld25-cut-2-frames-late",
        "handheld25-wrong-window",
        "handheld25-zoom-2pct",
        "handheld25-offset-1pct",
    ],
)
def test_frame_profile_never_accepts_a_shifted_or_wrong_picture(
    exports, soft_proxy, footage, export_windows, geometry, recipe_windows
):
    root, _, recipe = exports
    proxy, cut = soft_proxy(footage)
    recipe_windows = recipe_windows or [(0.5, 1.2), (2.6, 1.0)]
    report = verify_actual_export(
        cut(export_windows, geometry), status(_portrait(recipe, recipe_windows)), {"a": proxy}
    )
    assert report["status"] == "rejected", report
    assert any(c["kind"] == "picture" and c["status"] == "failed" for c in report["checks"])


def test_still_footage_below_the_exact_bar_has_no_profile_to_pass_on(exports, soft_proxy):
    """Grain over a still: every frame differs, none is the best match."""
    root, _, recipe = exports
    proxy, cut = soft_proxy("still_grain_25")
    report = verify_actual_export(
        cut(SOFT_WINDOWS), status(_portrait(recipe, SOFT_WINDOWS)), {"a": proxy}
    )
    (picture,) = [c for c in report["checks"] if c["kind"] == "picture"]
    assert min(s["ssim_displayed"] for s in picture["sample_evidence"]) < 0.95, picture
    assert (picture["status"], picture["profile_samples"]) == ("failed", 0), picture


# --- Held frames and the late-window rule (v6; found by a CI repeat run, 2026-11-21) ---
#
# Failure modes written before the verifier change:
# - a 30 fps proxy of a 25 fps original holds every sixth picture for two frames; a sample
#   on a held frame matches its displayed frame AND its next frame, so it says nothing
#   about timing, yet v5 counted it as "in place" and switched the whole-window rule off;
# - the held sample can be first, in the middle or last, and there can be two of them;
# - a low-motion sample does the same without being a held frame: displayed and next
#   both clear the exact bar (handheld phase 1, sample 1; calm footage, two per window);
# - a sample in a long hold of a variable-rate proxy has no next frame to compare at all;
# - a correct export of the same footage has held and low-motion samples too and must
#   keep passing, on sharp and on soft proxies;
# - near-still footage: codec noise alone can tip one sample to its next frame while
#   every other sample matches either frame. That is not a late export;
# - a window where every sample needed its next frame stays rejected (v3, KRI-831),
#   whatever its lead;
# - off the source grid a correct export legitimately needs next frames (KRI-810): the
#   rule applies only on the grid, as before.
#
# The proxy here is sharp, so every neighbour clears the 0.95 bar by a wide margin and the
# verdict does not depend on encoder noise. The soft-proxy case above
# (handheld25-1-frame-late) reached the same hole in about 1 CI run in 240, when the
# rate-capped proxy encode happened to lift four neighbours over the bar.
HELD_PHASES = [0.5 + k / 30 for k in range(6)]
LATE_WINDOWS = [
    *(("handheld_25", start) for start in HELD_PHASES),
    # Calm pan: two samples of five match either frame, held or not.
    ("calm_25", HELD_PHASES[0]),
    ("calm_25", HELD_PHASES[1]),
    ("still_grain_25", HELD_PHASES[0]),
]
CORRECT_WINDOWS = [
    *LATE_WINDOWS,
    # Slow zoom: most samples match either frame, with no sample needing the next one.
    ("zoom_25", HELD_PHASES[0]),
    ("zoom_25", HELD_PHASES[4]),
]


def _window_id(window):
    return f"{window[0]}-phase{HELD_PHASES.index(window[1])}"


@pytest.mark.parametrize("footage,start", LATE_WINDOWS, ids=map(_window_id, LATE_WINDOWS))
def test_one_frame_late_is_rejected_when_samples_match_either_frame(
    exports, soft_proxy, footage, start
):
    root, _, recipe = exports
    proxy, cut = soft_proxy(footage, SHARP_PROXY_QUALITY)
    report = verify_actual_export(
        cut([(start + 1 / 30, 1.9)]), status(_portrait(recipe, [(start, 1.9)])), {"a": proxy}
    )
    assert report["status"] == "rejected", report
    (picture,) = [c for c in report["checks"] if c["kind"] == "picture"]
    assert picture["status"] == "failed" and picture["on_source_grid"], picture
    assert picture["reason"] in {"whole_window_neighbour_shift", "no_sample_holds_displayed_frame"}


@pytest.mark.parametrize("footage,start", CORRECT_WINDOWS, ids=map(_window_id, CORRECT_WINDOWS))
def test_correct_export_with_either_frame_samples_passes_against_a_sharp_proxy(
    exports, soft_proxy, footage, start
):
    root, _, recipe = exports
    proxy, cut = soft_proxy(footage, SHARP_PROXY_QUALITY)
    report = verify_actual_export(
        cut([(start, 1.9)]), status(_portrait(recipe, [(start, 1.9)])), {"a": proxy}
    )
    assert report["status"] == "checked", report


def _sample(displayed, following=None, *, repeat=False):
    """Stored evidence of one sample: (error, ssim) against displayed and next."""
    row = {"error_displayed": displayed[0], "ssim_displayed": displayed[1]}
    if following is not None:
        row |= {"error_next": following[0], "ssim_next": following[1]}
    return row | ({"repeats": ["next"]} if repeat else {})


MATCH, MISS = (0.01, 0.99), (0.04, 0.80)
ON_DISPLAYED = _sample(MATCH, MISS)
ON_NEXT = _sample(MISS, MATCH)
ON_EITHER = _sample(MATCH, MATCH)
ON_HELD = _sample(MATCH, MATCH, repeat=True)
IN_A_LONG_HOLD = _sample(MATCH)


@pytest.mark.parametrize(
    "samples,lead_next,reason",
    [
        ([ON_NEXT] * 5, -0.19, "whole_window_neighbour_shift"),
        # The v3 control never depends on the lead.
        ([ON_NEXT] * 5, 0.0, "whole_window_neighbour_shift"),
        ([ON_HELD, *[ON_NEXT] * 4], -0.19, "no_sample_holds_displayed_frame"),
        ([ON_NEXT, ON_EITHER, *[ON_NEXT] * 3], -0.19, "no_sample_holds_displayed_frame"),
        ([ON_EITHER, ON_NEXT, ON_NEXT, ON_HELD, ON_HELD], -0.05, "no_sample_holds_displayed_frame"),
        ([IN_A_LONG_HOLD, *[ON_NEXT] * 4], -0.19, "no_sample_holds_displayed_frame"),
        # One sample that holds the displayed frame is positive proof of timing.
        ([ON_DISPLAYED, *[ON_NEXT] * 4], -0.12, None),
        # Noise tips one sample of near-still footage; the window does not lean late.
        ([ON_NEXT, *[ON_EITHER] * 4], 0.0, None),
        ([ON_NEXT, *[ON_EITHER] * 4], 0.004, None),
        ([ON_EITHER] * 5, -0.03, None),
        ([ON_DISPLAYED] * 5, 0.2, None),
    ],
)
def test_late_window_rule_reads_only_samples_that_tell_the_two_frames_apart(
    samples, lead_next, reason
):
    from app.services.actual_export_verification import _late_window

    neighbours = sum(sample is ON_NEXT for sample in samples)
    assert _late_window(samples, neighbours, lead_next) == reason
