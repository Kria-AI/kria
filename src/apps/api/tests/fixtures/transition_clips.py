"""Drawn clips for the transition tests (KRI-1830). No creator footage and nothing downloaded."""

from __future__ import annotations

import io
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

PORTRAIT, LANDSCAPE = (360, 640), (640, 360)


def scene(kind: str, size: tuple[int, int], moved: float = 0.0) -> np.ndarray:
    """``sun`` and ``lamp`` share a round warm shape. ``fence`` shares nothing with ``grass``."""
    w, h = size
    if kind in ("sun", "lamp"):
        ground, disc = {
            "sun": ((36, 60, 110), (250, 170, 60)),
            "lamp": ((60, 40, 70), (250, 190, 90)),
        }[kind]
        image = Image.new("RGB", size, ground)
        draw = ImageDraw.Draw(image)
        r, cx, cy = min(w, h) * 0.3, w / 2 + moved, h * 0.45
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=disc)
        draw.rectangle((0, h * 0.8, w, h), fill=tuple(c // 2 for c in ground))
    elif kind == "fence":
        image = Image.new("RGB", size, (20, 30, 160))
        draw = ImageDraw.Draw(image)
        for x in range(-40, w + 40, 40):
            draw.rectangle((x + moved % 40, 0, x + moved % 40 + 14, h), fill=(230, 240, 255))
    elif kind == "grass":
        noise = np.random.default_rng(7).integers(0, 70, (h // 8, w // 8, 1))
        base = np.array([[[50, 110, 20]]]) + noise
        image = Image.fromarray(base.astype(np.uint8)).resize(size, Image.Resampling.BICUBIC)
        image = image.filter(ImageFilter.GaussianBlur(1))
        ImageDraw.Draw(image).rectangle((0, 0, w, h * 0.25), fill=(200, 60, 30))
    else:
        raise ValueError(kind)
    return np.asarray(image)


def encode(frames: Sequence[np.ndarray], fps: int, *, crf: int = 14) -> bytes:
    height, width = frames[0].shape[:2]
    with tempfile.TemporaryDirectory(prefix="drawn-clip-") as folder:
        path = Path(folder) / "clip.mp4"
        subprocess.run(
            [
                *("ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"),
                *("-s", f"{width}x{height}", "-r", str(fps), "-i", "-"),
                *("-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"),
                *("-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"),
                *("-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf)),
                *("-movflags", "+faststart", str(path)),
            ],
            input=b"".join(np.ascontiguousarray(frame).tobytes() for frame in frames),
            check=True,
            timeout=120,
        )
        return path.read_bytes()


@cache
def footage(kind: str, size: tuple[int, int] = PORTRAIT, speed: float = 0.4) -> bytes:
    """A clip of 10 s at 30 fps, like the analysis copy the phone uploads."""
    return encode([scene(kind, size, n * speed) for n in range(300)], 30)


def heic(kind: str, size: tuple[int, int] = PORTRAIT) -> bytes:
    """A photo as an iPhone stores it."""
    import pillow_heif

    out = io.BytesIO()
    pillow_heif.from_pillow(Image.fromarray(scene(kind, size))).save(out, quality=90)
    return out.getvalue()


def blend(a: np.ndarray, b: np.ndarray, share: float) -> np.ndarray:
    return np.clip(a * (1.0 - share) + b * share, 0, 255).astype(np.uint8)


def take(start: np.ndarray, end: np.ndarray, at: Callable[[float], np.ndarray]) -> bytes:
    """2 s as the provider sends it: 24 fps, one frame more, ``start`` first and ``end`` last."""
    middle = [at(n / 48) for n in range(1, 48)]
    return encode([start, *middle, end], 24)


def smooth(start: np.ndarray, end: np.ndarray) -> bytes:
    return take(start, end, lambda t: blend(start, end, t))


def arch(start: np.ndarray, end: np.ndarray) -> bytes:
    """What example 01 did: into a dark tunnel, then a hard cut to the end picture at its exit."""
    dark = np.full_like(start, 8)
    return take(start, end, lambda t: blend(start, dark, t / 0.6) if t < 0.6 else end)


def clock(start: np.ndarray, end: np.ndarray) -> bytes:
    """What example 04 did: a jump in time, with clock detail neither picture has."""
    from PIL import ImageFont

    face = Image.fromarray(end)
    font = ImageFont.load_default(size=90)
    ImageDraw.Draw(face).text((face.width * 0.4, face.height * 0.3), "XII", (20, 20, 20), font)
    invented = np.asarray(face)
    zoomed = lambda t: _zoom(start, 1 + t)  # noqa: E731
    return take(
        start,
        end,
        lambda t: zoomed(t) if t < 0.5 else blend(invented, end, (t - 0.5) * 2),
    )


def hold(start: np.ndarray, end: np.ndarray) -> bytes:
    middle = blend(start, end, 0.5)

    def at(t: float) -> np.ndarray:
        if t < 0.3:
            return blend(start, middle, t / 0.3)
        return middle if t < 0.7 else blend(middle, end, (t - 0.7) / 0.3)

    return take(start, end, at)


def fast(start: np.ndarray, end: np.ndarray) -> bytes:
    """A speed ramp: slow, then most of the way in a few frames, then slow. It is one move."""
    return take(start, end, lambda t: blend(start, end, 1 / (1 + np.exp(-(t - 0.5) * 16))))


def _zoom(frame: np.ndarray, scale: float) -> np.ndarray:
    image = Image.fromarray(frame)
    w, h = image.size
    box = (
        w / 2 - w / 2 / scale,
        h / 2 - h / 2 / scale,
        w / 2 + w / 2 / scale,
        h / 2 + h / 2 / scale,
    )
    return np.asarray(image.resize((w, h), Image.Resampling.BILINEAR, box=box))
