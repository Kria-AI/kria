"""Three frames of a made scene, and what their pixels say about it (KRI-1718).

The frame check (`app/services/scene_frame_check.py`) looks at three frames of every made scene.
This module picks the frames and runs the free, deterministic half: it decodes the JPEGs the model
would see and measures them, so a model that calls an unreadable frame readable is overruled.
No renderer, no settings, no network.

Frames: the first frame where at least half of what the scene shows is readable, the settled
frame (the latest frame with the most on screen, as the variety report reads it) and the frame
halfway between. Text is judged only on a frame where its composed opacity is readable and its
reveal is finished, so a frame that lands mid-entrance does not fail a healthy scene.

Pixel findings, each a stable code:

* ``black_frame``: almost every pixel near black.
* ``empty_frame``: the settled frame is flat, nothing drawn on it at all (a solid or a smooth
  gradient). Earlier frames are not judged for it: they may be flat mid-entrance.
* ``text_missing``: a text the document shows at this frame has almost no pixels of its colour
  inside its box.
* ``text_low_contrast``: the text's colour against the typical background under it misses
  ``MIN_PIXEL_CONTRAST`` (``MIN_PIXEL_CONTRAST_LARGE`` for large text).
* ``text_on_busy_background``: the typical background passes, but the background pixels most
  like the text (the nearest ``BUSY_QUANTILE``) fail: letters lost in a busy picture or pattern.
  Not judged for text on a backing or a declared fill, which the checker measured.

The bars sit below the checker's 4.5:1 because they read decoded JPEG pixels, not declared
colours: anti-aliasing and compression pull every measurement down a little.
"""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from app.pipeline.scene_doc import (
    CANVAS_W,
    READABLE_OPACITY,
    SceneDoc,
    ScenePrimitive,
    TextNode,
    compile_primitives,
    contrast_ratio,
    device_box,
    matrix_scale,
    relative_luminance,
)

FRAME_COUNT = 3
JPEG_WIDTH = 540
JPEG_QUALITY = 82
MAX_JPEG_BYTES = 128 * 1024  # `_openai_vision.MAX_IMAGE_BYTES`
SETTLED_OPACITY = READABLE_OPACITY
SETTLED_SHARE = 0.95

BLACK_MEAN = 10.0  # 8-bit luma
BLACK_P99 = 30.0
EDGE_BLOCK = 8  # px
EDGE_RANGE = 48.0  # luma range inside a block that marks an edge
EMPTY_EDGE_FRACTION = 0.0005
INK_DISTANCE = 64.0  # RGB distance: a pixel this close to the text colour is ink
BACKGROUND_DISTANCE = 120.0  # and this far from it is background
MIN_INK_SHARE = 0.002  # of the text box
MIN_BACKGROUND_SHARE = 0.05
MIN_PIXEL_CONTRAST = 3.0
MIN_PIXEL_CONTRAST_LARGE = 2.2
LARGE_TEXT_UNITS = 64.0
BUSY_QUANTILE = 0.1


@dataclass(frozen=True)
class FrameFinding:
    code: str
    frame: int
    text_id: str | None = None
    measured: float | None = None


@dataclass(frozen=True)
class FrameReading:
    frame: int
    findings: tuple[FrameFinding, ...]
    texts_judged: tuple[str, ...]
    edge_fraction: float


@dataclass(frozen=True)
class PixelVerdict:
    frames: tuple[FrameReading, ...]
    findings: tuple[FrameFinding, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return not self.findings

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(sorted({finding.code for finding in self.findings}))


def on_screen(primitive: ScenePrimitive, frame: int) -> bool:
    return primitive.opacity[frame] >= SETTLED_OPACITY and primitive.draw[frame] > 0


def on_screen_counts(primitives: Sequence[ScenePrimitive], duration: int) -> list[int]:
    return [sum(on_screen(p, f) for p in primitives) for f in range(duration)]


def settled_frame(primitives: Sequence[ScenePrimitive], duration: int) -> int:
    """The latest frame with the most primitives on screen."""
    counts = on_screen_counts(primitives, duration)
    best = max(counts)
    return max(f for f, count in enumerate(counts) if count == best)


def check_frames(doc: SceneDoc) -> tuple[int, int, int]:
    """The three frames the check looks at, in order, always distinct."""
    duration = doc.duration_frames
    primitives = compile_primitives(doc)
    counts, settled = on_screen_counts(primitives, duration), settled_frame(primitives, duration)
    half = math.ceil(max(counts) / 2)
    first = next(f for f, count in enumerate(counts) if count >= half)
    if settled - first < FRAME_COUNT - 1:
        first = max(0, settled - duration // 2)
    if settled - first < FRAME_COUNT - 1:
        settled = min(duration - 1, first + duration // 2)
    return first, (first + settled) // 2, settled


def judged_texts(doc: SceneDoc, frame: int) -> list[ScenePrimitive]:
    """Texts at their full strength at ``frame``: readable, at ``SETTLED_SHARE`` of their own peak
    opacity and fully revealed (a counter counts at any reveal)."""
    return [
        p
        for p in compile_primitives(doc)
        if isinstance(p.node, TextNode)
        and p.opacity[frame] >= max(SETTLED_OPACITY, SETTLED_SHARE * max(p.opacity))
        and (p.node.counter is not None or p.draw[frame] >= 0.999)
    ]


def encode_jpeg(image: Image.Image) -> bytes:
    """The bytes the model sees: RGB, ``JPEG_WIDTH`` wide, under the transport's byte cap."""
    rgb = image.convert("RGB")
    if rgb.width != JPEG_WIDTH:
        rgb = rgb.resize((JPEG_WIDTH, round(rgb.height * JPEG_WIDTH / rgb.width)), Image.LANCZOS)
    for quality in (JPEG_QUALITY, 70, 58, 46):
        buffer = io.BytesIO()
        rgb.save(buffer, format="JPEG", quality=quality, optimize=True)
        if buffer.tell() <= MAX_JPEG_BYTES:
            break
    return buffer.getvalue()


def _linear(channel: np.ndarray) -> np.ndarray:
    c = channel / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _luminance(rgb: np.ndarray) -> np.ndarray:
    return (
        0.2126 * _linear(rgb[..., 0])
        + 0.7152 * _linear(rgb[..., 1])
        + 0.0722 * _linear(rgb[..., 2])
    )


def _edge_fraction(luma: np.ndarray) -> float:
    h = luma.shape[0] // EDGE_BLOCK * EDGE_BLOCK
    w = luma.shape[1] // EDGE_BLOCK * EDGE_BLOCK
    blocks = luma[:h, :w].reshape(h // EDGE_BLOCK, EDGE_BLOCK, w // EDGE_BLOCK, EDGE_BLOCK)
    spread = blocks.max(axis=(1, 3)) - blocks.min(axis=(1, 3))
    return float((spread > EDGE_RANGE).mean())


def _rgb(color: str) -> np.ndarray:
    return np.array([int(color[i : i + 2], 16) for i in (1, 3, 5)], dtype=np.float64)


def _text_findings(
    primitive: ScenePrimitive, frame: int, rgb: np.ndarray, scale: float
) -> list[FrameFinding]:
    node = primitive.node
    assert isinstance(node, TextNode)
    matrix = primitive.matrices[frame]
    pad = node.backing.padding if node.backing else 0.0
    half_w, half_h = node.width / 2 + pad, node.box_height / 2 + pad
    x0, y0, x1, y1 = device_box(
        matrix, [(-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h)]
    )
    height, width = rgb.shape[:2]
    left, top = max(0, int(x0 * scale)), max(0, int(y0 * scale))
    right, bottom = min(width, math.ceil(x1 * scale)), min(height, math.ceil(y1 * scale))
    if right - left < 2 or bottom - top < 2:
        return [FrameFinding("text_missing", frame, node.id)]
    crop = rgb[top:bottom, left:right].reshape(-1, 3).astype(np.float64)
    # The viewer sees the text blended into what is under it at its composed opacity; most of a
    # text box is background, so the box's median colour stands in for what is under it.
    alpha = primitive.opacity[frame]
    ink = _rgb(node.color) * alpha + np.median(crop, axis=0) * (1 - alpha)
    distance = np.linalg.norm(crop - ink, axis=1)
    ink_share = float((distance < INK_DISTANCE).mean())
    background = crop[distance > BACKGROUND_DISTANCE]
    text_l = relative_luminance("#" + "".join(f"{round(c):02X}" for c in ink))
    whole = contrast_ratio(text_l, float(np.median(_luminance(crop.reshape(-1, 1, 3)))))
    if ink_share < MIN_INK_SHARE:
        # Nothing of the text's colour: either it was never drawn, or it is drawn in a colour
        # the background swallowed. The background share tells the two apart.
        code = "text_missing" if len(background) / len(crop) > 0.5 else "text_low_contrast"
        return [FrameFinding(code, frame, node.id, round(whole, 2))]
    if len(background) / len(crop) < MIN_BACKGROUND_SHARE:
        return [FrameFinding("text_low_contrast", frame, node.id, round(whole, 2))]
    under = _luminance(background.reshape(-1, 1, 3)).ravel()
    typical = float(np.median(under))
    nearest = float(np.quantile(under, 1 - BUSY_QUANTILE if text_l > typical else BUSY_QUANTILE))
    effective = node.size * matrix_scale(matrix)
    bar = MIN_PIXEL_CONTRAST_LARGE if effective >= LARGE_TEXT_UNITS else MIN_PIXEL_CONTRAST
    typical_ratio = contrast_ratio(text_l, typical)
    nearest_ratio = contrast_ratio(text_l, nearest)
    if typical_ratio < bar:
        return [FrameFinding("text_low_contrast", frame, node.id, round(typical_ratio, 2))]
    # Text on a backing or a declared filled shape (a pitch player's number on its disc) sits
    # on a fill the checker already measured; its box also takes in whatever is around the fill,
    # which is not what the letters sit on.
    on_a_fill = node.backing is not None or primitive.on_fill is not None
    if nearest_ratio < bar and not on_a_fill:
        return [FrameFinding("text_on_busy_background", frame, node.id, round(nearest_ratio, 2))]
    return []


def read_frame(doc: SceneDoc, frame: int, image: Image.Image) -> FrameReading:
    rgb = np.asarray(image.convert("RGB"))
    luma = rgb.astype(np.float64) @ np.array([0.2126, 0.7152, 0.0722])
    edges = _edge_fraction(luma)
    if luma.mean() < BLACK_MEAN and np.percentile(luma, 99) < BLACK_P99:
        return FrameReading(frame, (FrameFinding("black_frame", frame),), (), edges)
    scale = rgb.shape[1] / CANVAS_W
    texts = judged_texts(doc, frame)
    findings = [f for p in texts for f in _text_findings(p, frame, rgb, scale)]
    return FrameReading(frame, tuple(findings), tuple(p.node.id for p in texts), round(edges, 5))


def read_frames(doc: SceneDoc, frames: Sequence[tuple[int, bytes]]) -> PixelVerdict:
    """Measure each ``(frame index, JPEG bytes)``, in frame order. Emptiness is judged on the
    last (settled) frame only: an early frame may be flat mid-entrance in a healthy scene."""
    readings = tuple(read_frame(doc, index, Image.open(io.BytesIO(jpeg))) for index, jpeg in frames)
    findings = [f for reading in readings for f in reading.findings]
    settled = readings[-1]
    black = any(f.code == "black_frame" for f in settled.findings)
    if settled.edge_fraction < EMPTY_EDGE_FRACTION and not black:
        findings.append(FrameFinding("empty_frame", settled.frame))
    return PixelVerdict(frames=readings, findings=tuple(findings))
