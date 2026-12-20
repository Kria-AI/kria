"""Deterministic checks for generated transitions and cutaways (KRI-1833).

A check is `passed`, `failed` or `unverified`. Unverified is never rewritten as passed.
Matching start and end frames is recorded and is not enough to accept a take.
"""

from __future__ import annotations

from typing import Any

import numpy as np

STATUSES = ("passed", "failed", "unverified")
HARD_CUT_RATIO = 4.5
HARD_CUT_FLOOR = 18.0
HOLD_EPS = 4.0
ENDPOINT_MSE = 80.0
FACE_MSE = 900.0


def check(status: str, **detail: Any) -> dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(f"unknown check status {status}")
    return {"status": status, **detail}


def mse(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return float("inf")
    diff = a.astype(np.float32) - b.astype(np.float32)
    return float(np.mean(diff * diff))


def frame_deltas(frames: list[np.ndarray]) -> list[float]:
    return [mse(frames[i], frames[i + 1]) for i in range(len(frames) - 1)]


def endpoint_match(frames: list[np.ndarray], start: np.ndarray, end: np.ndarray) -> dict[str, Any]:
    start_mse = mse(frames[0], start)
    end_mse = mse(frames[-1], end)
    ok = start_mse <= ENDPOINT_MSE and end_mse <= ENDPOINT_MSE
    return check(
        "passed" if ok else "failed",
        start_mse=round(start_mse, 3),
        end_mse=round(end_mse, 3),
    )


def hard_cut(frames: list[np.ndarray], *, expect_cut: bool) -> dict[str, Any]:
    deltas = frame_deltas(frames)
    if not deltas:
        return check("unverified", reason="too_few_frames")
    median = float(np.median(deltas))
    peak_at = int(np.argmax(deltas))
    peak = float(deltas[peak_at])
    threshold = max(HARD_CUT_FLOOR, HARD_CUT_RATIO * max(median, 1.0))
    found = peak >= threshold and 0 < peak_at < len(deltas) - 1
    if expect_cut:
        return check("passed" if found else "failed", peak=round(peak, 3), at=peak_at)
    return check(
        "failed" if found else "passed",
        peak=round(peak, 3),
        at=peak_at,
        threshold=round(threshold, 3),
    )


def temporal_jump(frames: list[np.ndarray]) -> dict[str, Any]:
    """A jump is a mid-clip discontinuity larger than a continuous move allows."""
    return hard_cut(frames, expect_cut=False)


CLOCK_CONTRAST = 40.0
CLOCK_GLYPH_PIXELS = 8
SUNSET_GLYPH_PIXELS = 6


def _luma(patch: np.ndarray) -> np.ndarray:
    return patch.astype(np.float32).mean(axis=2)


def _clock_glyphs(frame: np.ndarray, clock: tuple[slice, slice]) -> int:
    """Light digit strokes sit above the clock-face median."""
    luma = _luma(frame[clock])
    return int((luma - float(np.median(luma)) > CLOCK_CONTRAST).sum())


def _sunset_glyphs(frame: np.ndarray, sunset: tuple[slice, slice]) -> int:
    """Dark digit strokes sit below the sunset-disc median. Orange is not ink."""
    luma = _luma(frame[sunset])
    return int((float(np.median(luma)) - luma > CLOCK_CONTRAST).sum())


def invented_clock_detail(
    frames: list[np.ndarray], blank_start: np.ndarray, blank_end: np.ndarray
) -> dict[str, Any]:
    """Fail when a frame carries clock-digit glyphs the blank stills lack.

    The sunset disc is orange, so a dark-channel ink count is not a digit test.
    Digits are localized high-contrast marks: light strokes on the clock face,
    dark strokes on the sunset. A clean blend and the plain end still have none.
    """
    if blank_start.shape != blank_end.shape:
        return check("unverified", reason="shape_mismatch")
    h, w = blank_start.shape[:2]
    clock = (slice(int(h * 0.16), int(h * 0.32)), slice(int(w * 0.40), int(w * 0.60)))
    sunset = (slice(int(h * 0.38), int(h * 0.62)), slice(int(w * 0.32), int(w * 0.68)))
    source_clock = _clock_glyphs(blank_start, clock)
    source_sunset = _sunset_glyphs(blank_end, sunset)
    worst_clock = 0
    worst_sunset = 0
    hit = None
    for index, frame in enumerate(frames):
        if frame.shape != blank_start.shape:
            return check("unverified", reason="shape_mismatch")
        extra_clock = max(0, _clock_glyphs(frame, clock) - source_clock)
        extra_sunset = max(0, _sunset_glyphs(frame, sunset) - source_sunset)
        if extra_clock > worst_clock:
            worst_clock = extra_clock
            hit = {"frame": index, "region": "clock", "glyphs": extra_clock}
        if extra_sunset > worst_sunset:
            worst_sunset = extra_sunset
            hit = {"frame": index, "region": "sunset", "glyphs": extra_sunset}
    found = worst_clock >= CLOCK_GLYPH_PIXELS or worst_sunset >= SUNSET_GLYPH_PIXELS
    return check(
        "failed" if found else "passed",
        clock_glyphs=worst_clock,
        sunset_glyphs=worst_sunset,
        hit=hit,
    )


def source_holds(
    frames: list[np.ndarray],
    fps: float,
    *,
    allow_late_hold: bool = False,
    start: np.ndarray | None = None,
    end: np.ndarray | None = None,
) -> dict[str, Any]:
    deltas = frame_deltas(frames)
    holds = []
    run = 1
    hold_start = 0
    for i, delta in enumerate(deltas):
        if delta <= HOLD_EPS:
            run += 1
        else:
            if run >= 3:
                holds.append(
                    {
                        "start_frame": hold_start,
                        "frames": run,
                        "seconds": round(run / max(fps, 1.0), 3),
                    }
                )
            run = 1
            hold_start = i + 1
    if run >= 3:
        holds.append(
            {
                "start_frame": hold_start,
                "frames": run,
                "seconds": round(run / max(fps, 1.0), 3),
            }
        )
    fidelity = []
    broken = False
    if start is not None and end is not None:
        for hold in holds:
            held = frames[hold["start_frame"]]
            start_mse = mse(held, start)
            end_mse = mse(held, end)
            matched = None
            if start_mse <= ENDPOINT_MSE:
                matched = "start"
            elif end_mse <= ENDPOINT_MSE:
                matched = "end"
            fidelity.append(
                {
                    "start_frame": hold["start_frame"],
                    "matched": matched,
                    "start_mse": round(start_mse, 3),
                    "end_mse": round(end_mse, 3),
                }
            )
            if matched is None:
                broken = True
    late = any(item["start_frame"] >= max(0, len(frames) - 5) for item in holds)
    failed = broken or (late and not allow_late_hold)
    return check(
        "failed" if failed else "passed",
        holds=holds,
        late_hold=late,
        fidelity=fidelity,
        broken_hold=broken,
    )


def motion_jumps(frames: list[np.ndarray]) -> dict[str, Any]:
    deltas = frame_deltas(frames)
    if len(deltas) < 3:
        return check("unverified", reason="too_few_frames")
    jumps = [
        i
        for i in range(1, len(deltas))
        if deltas[i] > HARD_CUT_FLOOR * 3 and deltas[i] > 3.0 * max(deltas[i - 1], 1.0)
    ]
    return check("failed" if jumps else "passed", jumps=jumps)


def intermediate_frames(frames: list[np.ndarray]) -> dict[str, Any]:
    if len(frames) < 4:
        return check("unverified", reason="too_few_frames")
    picks = [len(frames) // 4, len(frames) // 2, (3 * len(frames)) // 4]
    samples = []
    for index in picks:
        samples.append(
            {
                "frame": index,
                "mean": round(float(frames[index].mean()), 3),
                "hash": __import__("hashlib").sha256(frames[index].tobytes()).hexdigest(),
            }
        )
    return check("passed", samples=samples)


def caption_legibility(frame: np.ndarray, caption: str | None, *, ocr: bool) -> dict[str, Any]:
    if caption is None:
        return check("passed", caption=None)
    if not ocr:
        return check("unverified", reason="ocr_unavailable", caption=caption)
    band = frame[-22:, :, :]
    contrast = float(band.max()) - float(band.min())
    ok = contrast >= 80.0
    return check("passed" if ok else "failed", contrast=round(contrast, 3), caption=caption)


def embedded_source_mark(frames: list[np.ndarray]) -> dict[str, Any]:
    """Burned-in source captions sit in a dark high-contrast band the scene lacks."""
    if not frames:
        return check("unverified", reason="no_frames")
    worst = None
    found = False
    for index, frame in enumerate(frames):
        if frame.shape[0] < 30:
            return check("unverified", reason="frame_too_short")
        band = frame[-22:, :, :]
        rest = frame[:-22, :, :]
        band_mean = float(band.mean())
        rest_mean = float(rest.mean())
        contrast = float(band.max()) - float(band.min())
        marked = band_mean < 40.0 and contrast >= 80.0 and (rest_mean - band_mean) > 20.0
        detail = {
            "frame": index,
            "band_mean": round(band_mean, 3),
            "rest_mean": round(rest_mean, 3),
            "contrast": round(contrast, 3),
        }
        if marked:
            found = True
            worst = detail
            break
        worst = detail
    return check(
        "failed" if found else "passed",
        reason="embedded_source_mark" if found else "no_embedded_mark",
        **(worst or {}),
    )


def speech_masking(
    frames: list[np.ndarray], *, speech: bool, face_box: tuple[int, int, int, int] | None
) -> dict[str, Any]:
    if not speech:
        return check("passed", speech=False)
    if face_box is None:
        return check("unverified", reason="no_face_region")
    x0, y0, x1, y1 = face_box
    covered = 0
    for frame in frames:
        region = frame[y0:y1, x0:x1]
        if region.size == 0:
            return check("unverified", reason="empty_face_region")
        if float(region.mean()) < 18.0:
            covered += 1
    # A cutaway may cover the picture; masking is a fully black mouth/face band.
    failed = covered >= max(2, len(frames) // 3)
    return check("failed" if failed else "passed", covered_frames=covered)


def face_integrity(frame: np.ndarray, reference: np.ndarray) -> dict[str, Any]:
    h, w = reference.shape[:2]
    y0, y1 = int(h * 0.18), int(h * 0.52)
    x0, x1 = int(w * 0.30), int(w * 0.70)
    score = mse(frame[y0:y1, x0:x1], reference[y0:y1, x0:x1])
    return check("failed" if score > FACE_MSE else "passed", face_mse=round(score, 3))


def logo_integrity(frame: np.ndarray, *, expect_logo: bool) -> dict[str, Any]:
    mark = frame[6:20, 6:28]
    red = float(mark[:, :, 0].mean())
    green = float(mark[:, :, 1].mean())
    invented = red > 140 and green < 90
    missing = expect_logo and float(mark.mean()) < 40
    if invented or missing:
        return check("failed", invented=invented, missing=missing)
    return check("passed", invented=False)


def mixed_frame_rate(source_fps: float, take_fps: float) -> dict[str, Any]:
    matched = abs(source_fps - take_fps) < 0.1
    return check(
        "passed" if matched else "failed",
        source_fps=source_fps,
        take_fps=take_fps,
    )


def endpoints_only_verdict(frames: list[np.ndarray], start: np.ndarray, end: np.ndarray) -> str:
    """Wrong-content control: start/end match alone would accept broken takes."""
    matched = endpoint_match(frames, start, end)
    return "passed" if matched["status"] == "passed" else "failed"


def combine(checks: dict[str, dict[str, Any]]) -> str:
    statuses = [item["status"] for item in checks.values()]
    if any(status == "failed" for status in statuses):
        return "failed"
    if any(status == "unverified" for status in statuses):
        return "unverified"
    return "passed"
