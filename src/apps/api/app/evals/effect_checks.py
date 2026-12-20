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


def invented_clock_detail(frames: list[np.ndarray], blank_clock: np.ndarray) -> dict[str, Any]:
    """Invented digits sit on the clock face or on the sunset disc that replaced it."""
    h, w = blank_clock.shape[:2]
    regions = (
        (int(h * 0.16), int(h * 0.32), int(w * 0.40), int(w * 0.60)),
        (int(h * 0.38), int(h * 0.62), int(w * 0.32), int(w * 0.68)),
    )
    worst = 0.0
    for frame in frames:
        if frame.shape != blank_clock.shape:
            return check("unverified", reason="shape_mismatch")
        for y0, y1, x0, x1 in regions:
            patch = frame[y0:y1, x0:x1]
            source = blank_clock[y0:y1, x0:x1]
            # Extra dark glyph ink versus the blank source face is the invented "12".
            ink = float(np.mean(patch.min(axis=2) < 90))
            source_ink = float(np.mean(source.min(axis=2) < 90))
            worst = max(worst, ink - source_ink)
    found = worst > 0.02
    return check("failed" if found else "passed", extra_ink=round(worst, 4))


def source_holds(frames: list[np.ndarray], fps: float) -> dict[str, Any]:
    deltas = frame_deltas(frames)
    holds = []
    run = 1
    start = 0
    for i, delta in enumerate(deltas):
        if delta <= HOLD_EPS:
            run += 1
        else:
            if run >= 3:
                holds.append(
                    {
                        "start_frame": start,
                        "frames": run,
                        "seconds": round(run / max(fps, 1.0), 3),
                    }
                )
            run = 1
            start = i + 1
    if run >= 3:
        holds.append(
            {"start_frame": start, "frames": run, "seconds": round(run / max(fps, 1.0), 3)}
        )
    late = any(item["start_frame"] >= max(0, len(frames) - 5) for item in holds)
    return check("passed", holds=holds, late_hold=late)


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
