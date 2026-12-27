"""What two shots have in common at a cut, and whether a finished take joins them (KRI-1830).

Both are measured from pixels, so they cost nothing and answer the same every time. No measure
here knows what a picture shows. `connection` compares colours, edges and movement, and
`inspect_take` looks for the faults the tested takes had: another first or last picture, a cut
hidden in the middle, a picture that stands still, and words or faces neither shot has.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from app.evals.effect_checks import check, combine, endpoint_match, frame_deltas, mse

# ── Do two shots connect? ───────────────────────────────────────────────────────

_SHORT = 90
_CELLS = (6, 4)
_BINS = 8
# Set on drawn pictures (tests/pipeline/test_transition_frames.py), not on creators' footage.
CONNECTED = 0.5
_WEIGHTS = {"visual": 0.4, "coverage": 0.2, "perspective": 0.2, "motion": 0.2}
_FLAT = 6.0


@dataclass(frozen=True)
class Connection:
    """Each part is 0 to 1. ``visual``: shared colours, or edges in the same places.
    ``coverage``: how much of the first picture one material fills. ``perspective``: whether lines
    run in the same directions. ``motion``: whether both shots move alike at the cut."""

    visual: float
    coverage: float
    perspective: float
    motion: float
    connects: bool

    @property
    def score(self) -> float:
        return round(sum(getattr(self, part) * w for part, w in _WEIGHTS.items()), 4)

    def view(self) -> dict[str, Any]:
        return {**asdict(self), "score": self.score}


def connection(
    before: np.ndarray, after: np.ndarray, earlier: np.ndarray, later: np.ndarray
) -> Connection:
    """``earlier`` is the frame ahead of ``before`` in its clip, ``later`` the one behind
    ``after``."""
    before, after, earlier, later = (_small(frame) for frame in (before, after, earlier, later))
    grid_a, grid_b = _edges(before), _edges(after)
    visual = max(_shared_colours(before, after), _alike(grid_a.ravel(), grid_b.ravel()))
    perspective = _alike(grid_a.sum(axis=(0, 1)), grid_b.sum(axis=(0, 1)))
    motion = _same_motion(earlier, before, after, later)
    # Two flat pictures share a colour and have nothing to travel through.
    seen = min(float(before.std()), float(after.std())) > _FLAT
    return Connection(
        visual=round(visual, 4),
        coverage=round(_one_material(before), 4),
        perspective=round(perspective, 4),
        motion=round(motion, 4),
        connects=bool(seen and visual >= CONNECTED and motion > 0),
    )


def _small(frame: np.ndarray, short: int = _SHORT) -> np.ndarray:
    height, width = frame.shape[:2]
    scale = short / min(height, width)
    size = (round(width * scale), round(height * scale))
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


def _shared_colours(a: np.ndarray, b: np.ndarray) -> float:
    def colours(frame: np.ndarray) -> np.ndarray:
        lab = cv2.cvtColor(frame, cv2.COLOR_RGB2LAB)
        counted = cv2.calcHist([lab], [0, 1, 2], None, [6, 12, 12], [0, 256] * 3)
        # A colour on the border of two bins counts in both.
        counted = sum(np.roll(counted, step, axis) for axis in range(3) for step in (-1, 0, 1))
        return counted / counted.sum()

    return float(np.minimum(colours(a), colours(b)).sum())


def _edges(frame: np.ndarray) -> np.ndarray:
    """Edge strength by place and direction."""
    grey = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), (0, 0), 1.5)
    across, down = (cv2.Sobel(grey, cv2.CV_32F, *step, ksize=3) for step in ((1, 0), (0, 1)))
    strength = np.hypot(across, down)
    strength[strength < 12] = 0
    direction = ((np.arctan2(down, across) % np.pi) / np.pi * _BINS).astype(int) % _BINS
    rows, columns = _CELLS if grey.shape[0] >= grey.shape[1] else _CELLS[::-1]
    row = np.arange(grey.shape[0])[:, None] * rows // grey.shape[0]
    column = np.arange(grey.shape[1])[None, :] * columns // grey.shape[1]
    grid = np.zeros((rows, columns, _BINS), np.float32)
    np.add.at(grid, (row, column, direction), strength)
    return grid


def _alike(a: np.ndarray, b: np.ndarray) -> float:
    a, b = a - a.mean(), b - b.mean()
    size = float(np.linalg.norm(a) * np.linalg.norm(b))
    return max(0.0, float(a @ b) / size) if size > 1e-6 else 0.0


def _one_material(frame: np.ndarray) -> float:
    lab = cv2.cvtColor(cv2.GaussianBlur(frame, (0, 0), 2), cv2.COLOR_RGB2LAB)
    levels = (lab // np.array([48, 16, 16], np.uint8)).astype(np.int32) @ np.array([10_000, 100, 1])
    largest = 0
    for level in np.unique(levels):
        _, _, stats, _ = cv2.connectedComponentsWithStats((levels == level).astype(np.uint8))
        largest = max([largest, *stats[1:, cv2.CC_STAT_AREA]])
    return float(largest) / levels.size


def _flow(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    grey = [cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY) for frame in (a, b)]
    return cv2.calcOpticalFlowFarneback(*grey, None, 0.5, 3, 15, 3, 5, 1.2, 0)


def _same_motion(
    earlier: np.ndarray, before: np.ndarray, after: np.ndarray, later: np.ndarray
) -> float:
    """1 when both move alike or both stand still, 0 when one goes against the other."""
    a, b = (
        _flow(*pair).reshape(-1, 2).mean(axis=0) for pair in ((earlier, before), (after, later))
    )
    fast = max(float(np.linalg.norm(a)), float(np.linalg.norm(b)))
    if fast < 0.3:
        return 1.0
    return max(0.0, 1 - float(np.linalg.norm(a - b)) / (2 * fast))


# ── Does the take join them? ────────────────────────────────────────────────────

_HOLD_EPS = 4.0
_LONGEST_HOLD_S = 1 / 3
# A late or early rest belongs to a take that settles; only the middle is looked at.
_MIDDLE = (0.2, 0.8)
_LOOKS = 9
_FACE_SHARE = 0.12
_WORD = 4


def inspect_take(original: Path, copy: Path, start: Path, end: Path) -> dict[str, Any]:
    """``original`` is the provider's file, ``copy`` the one the phone plays, ``start`` and ``end``
    the pictures it was asked to join. A check nobody could run is `unverified`, not `passed`."""
    pictures = [np.asarray(Image.open(path).convert("RGB")) for path in (start, end)]
    frames, fps = _decode(original)
    played, _ = _decode(copy)
    small = [_small(frame) for frame in frames]
    wanted = [_fitted(picture, played[0].shape) for picture in pictures]
    looks = [frames[round(i * (len(frames) - 1) / (_LOOKS + 1))] for i in range(1, _LOOKS + 1)]
    checks = {
        "ends": endpoint_match([_small(played[0]), _small(played[-1])], *map(_small, wanted)),
        "jump": _jump(small),
        "hold": _hold(small, fps),
        "words": _new_words(looks, pictures),
        "faces": _new_faces(looks, pictures),
    }
    failed = next((name for name, one in checks.items() if one["status"] == "failed"), None)
    return {"version": 1, "verdict": combine(checks), "failed": failed, "checks": checks}


def _fitted(picture: np.ndarray, shape: tuple[int, ...]) -> np.ndarray:
    return cv2.resize(picture, (shape[1], shape[0]), interpolation=cv2.INTER_AREA)


def _decode(path: Path) -> tuple[list[np.ndarray], float]:
    video = cv2.VideoCapture(str(path))
    try:
        fps = video.get(cv2.CAP_PROP_FPS) or 24.0
        frames = []
        while True:
            read, frame = video.read()
            if not read:
                break
            short = min(frame.shape[:2])
            if short > 360:
                frame = _small(frame, 360)
            frames.append(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    finally:
        video.release()
    if len(frames) < 4:
        raise ValueError("the clip has too few frames to look at")
    return frames, fps


def _jump(frames: Sequence[np.ndarray]) -> dict[str, Any]:
    """A cut is one step far larger than the steps beside it. A fast move has large steps, but they
    rise and fall over several frames."""
    deltas = frame_deltas(list(frames))
    for at in range(1, len(deltas) - 1):
        beside = max(deltas[at - 1], deltas[at + 1], 1.0)
        if deltas[at] > 200 and deltas[at] > 4 * beside:
            return check("failed", at=at, step=round(deltas[at], 1), beside=round(beside, 1))
    return check("passed", step=round(max(deltas), 1))


def _hold(frames: Sequence[np.ndarray], fps: float) -> dict[str, Any]:
    first, last = (round(share * (len(frames) - 1)) for share in _MIDDLE)
    longest, start = 0, first
    for index in range(first, last + 1):
        while mse(frames[start], frames[index]) > _HOLD_EPS:
            start += 1
        longest = max(longest, index - start)
    seconds = longest / fps
    status = "failed" if seconds >= _LONGEST_HOLD_S else "passed"
    return check(status, seconds=round(seconds, 3))


def _new_words(looks: Sequence[np.ndarray], pictures: Sequence[np.ndarray]) -> dict[str, Any]:
    if shutil.which("tesseract") is None:
        return check("unverified", reason="ocr_unavailable")
    try:
        known = set().union(*map(_words, pictures))
        seen = Counter(word for look in looks for word in _words(look))
    except (OSError, subprocess.SubprocessError):
        return check("unverified", reason="ocr_failed")
    # Leaves and stone read as a word once. Lettering is there in several pictures.
    new = sorted(word for word, count in seen.items() if count > 1 and word not in known)
    return check("failed" if new else "passed", count=len(new))


def _words(frame: np.ndarray) -> set[str]:
    with tempfile.TemporaryDirectory(prefix="take-words-") as directory:
        path = Path(directory) / "frame.png"
        Image.fromarray(frame).save(path)
        read = subprocess.run(
            ["tesseract", str(path), "stdout", "--psm", "11", "tsv"],
            capture_output=True,
            timeout=30,
            check=True,
            # Tesseract's threads fight each other on a busy worker: six times slower there.
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    rows = [line.split("\t") for line in read.stdout.decode(errors="replace").splitlines()[1:]]
    return {
        row[11].strip().casefold()
        for row in rows
        if len(row) == 12
        and float(row[10]) >= 85
        and len(row[11].strip()) >= _WORD
        and row[11].strip().isalpha()
    }


def _new_faces(looks: Sequence[np.ndarray], pictures: Sequence[np.ndarray]) -> dict[str, Any]:
    from app.pipeline.face_sampler_worker import _load_cascade  # noqa: PLC0415

    try:
        cascade = _load_cascade()
    except (RuntimeError, AttributeError, cv2.error):
        return check("unverified", reason="face_check_unavailable")

    def shows_a_face(frame: np.ndarray) -> bool:
        grey = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
        least = max(24, round(_FACE_SHARE * grey.shape[1]))
        found = cascade.detectMultiScale(grey, 1.1, minNeighbors=8, minSize=(least, least))
        return len(found) > 0

    if any(shows_a_face(_small(picture, 360)) for picture in pictures):
        # Nothing here tells one face from another, so a changed one is for her to see.
        return check("unverified", reason="faces_in_the_shots")
    run = longest = 0
    for look in looks:
        run = run + 1 if shows_a_face(look) else 0
        longest = max(longest, run)
    return check("failed" if longest >= 3 else "passed", looks=longest)
