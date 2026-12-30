"""Draw one frame of a clip the way the phone's compositor does (KRI-1830).

A generated take starts and ends on two pictures of the creator's own video, so each has to be what
the video shows at that frame: the crop, the clip's transform, a plain backdrop and the dim, and
no text, card or colour moment, which the phone draws over the take as well. The geometry is
`AVPlayerPreviewComposer.transform` and `RecipeVideoCompositor.positionedSource`. A look that is
not rebuilt here exactly is refused, because a take made from another picture jumps at the join.
"""

from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from app.services.reference_frames import (
    _HDR_TO_SDR,
    _HDR_TRANSFERS,
    ReferenceFrameError,
    _probe,
    _select_index,
    _upright_size,
)

_TIMEOUT_S = 90
_TOGETHER_S = 0.5  # frames this near come from one read
SHORT_SIDE = 720  # what the provider returns


class PictureUnsupported(ValueError):
    """The phone draws this clip in a way this module does not rebuild."""


def size_for(canvas: Iterable[int], short_side: int = SHORT_SIDE) -> tuple[int, int]:
    width, height = canvas
    scale = short_side / min(width, height)
    return round(width * scale), round(height * scale)


def check_supported(picture: Mapping[str, Any]) -> None:
    if picture.get("look") or picture.get("still_layout"):
        raise PictureUnsupported("look")
    if (picture.get("backdrop") or {}).get("kind") in ("blur", "media"):
        raise PictureUnsupported("backdrop")


def read_frames(path: Path, seconds: Iterable[float]) -> list[np.ndarray]:
    """The upright RGB frames on screen at ``seconds`` of the file, in that order."""
    probe = _probe(path)
    wanted = [_select_index(probe["pts"], at) for at in seconds]
    indexes = sorted(set(wanted))
    chosen = "+".join(rf"eq(n\,{index})" for index in indexes)
    tone_map = f",{_HDR_TO_SDR}" if probe["transfer"] in _HDR_TRANSFERS else ""
    command = [
        *("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0"),
        *("-vf", f"select={chosen}{tone_map},format=rgb24", "-fps_mode", "passthrough"),
        *("-frames:v", str(len(indexes)), "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"),
    ]
    made = subprocess.run(command, capture_output=True, timeout=_TIMEOUT_S, check=False)
    width, height = _upright_size(probe["width"], probe["height"], probe["rotation"])
    if made.returncode != 0 or len(made.stdout) != width * height * 3 * len(indexes):
        raise ReferenceFrameError("the frames could not be decoded")
    frames = np.frombuffer(made.stdout, np.uint8).reshape(len(indexes), height, width, 3)
    return [frames[indexes.index(index)] for index in wanted]


def glance(path: Path, seconds: Iterable[float]) -> list[np.ndarray]:
    """`read_frames` for looking only: it seeks instead of decoding the whole file, so a picture
    can be one frame off. Never use it for a frame that is paid for."""
    wanted = list(seconds)
    rate, hdr = _stream(path)
    shots: list[list[float]] = []
    for at in sorted(set(wanted)):
        if shots and at - shots[-1][0] <= _TOGETHER_S:
            shots[-1].append(at)
        else:
            shots.append([at])
    found: dict[float, np.ndarray] = {}
    for shot in shots:
        frames = _from(path, shot[0], round((shot[-1] - shot[0]) * rate) + 1, hdr)
        for at in shot:
            found[at] = frames[min(round((at - shot[0]) * rate), len(frames) - 1)]
    return [found[at] for at in wanted]


def _stream(path: Path) -> tuple[float, bool]:
    """Frames a second, and whether the picture is HDR."""
    command = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json"]
    command += ["-show_entries", "stream=avg_frame_rate,color_transfer", str(path)]
    made = subprocess.run(command, capture_output=True, timeout=_TIMEOUT_S, check=False)
    streams = json.loads(made.stdout or b"{}").get("streams") if made.returncode == 0 else None
    if not streams:
        raise ReferenceFrameError("the source has no video stream")
    over, _, under = str(streams[0].get("avg_frame_rate") or "").partition("/")
    rate = float(over) / float(under) if over.isdigit() and under.strip("0").isdigit() else 0.0
    return rate or 30.0, str(streams[0].get("color_transfer")).lower() in _HDR_TRANSFERS


def _from(path: Path, start_s: float, count: int, hdr: bool) -> list[np.ndarray]:
    """``count`` upright frames from ``start_s``, or the last ones when the file ends there."""
    for back_s in (0.0, 0.5):
        command = ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start_s - back_s):.4f}"]
        command += ["-i", str(path), "-map", "0:v:0", "-frames:v", str(count if not back_s else 60)]
        command += ["-vf", f"{_HDR_TO_SDR},format=rgb24" if hdr else "format=rgb24"]
        command += ["-fps_mode", "passthrough", "-f", "image2pipe", "-c:v", "ppm", "pipe:1"]
        made = subprocess.run(command, capture_output=True, timeout=_TIMEOUT_S, check=False)
        if made.returncode != 0:
            break
        if frames := _ppm(made.stdout):
            return frames if not back_s else frames[-1:]
    raise ReferenceFrameError("the frames could not be decoded")


def _ppm(content: bytes) -> list[np.ndarray]:
    found, at = [], 0
    while at < len(content):
        _, size, _, _ = content[at : at + 40].split(b"\n", 3)
        width, height = map(int, size.split())
        start = content.index(b"\n255\n", at) + 5
        at = start + width * height * 3
        found.append(np.frombuffer(content[start:at], np.uint8).reshape(height, width, 3))
    return found


def photo_size(path: Path) -> tuple[int, int]:
    """Upright. A file that is no picture has none, and `read_photo` says so."""
    register_heif_opener()
    with Image.open(path) as image:
        turned = image.getexif().get(0x0112, 1) in (5, 6, 7, 8)
        return image.size[::-1] if turned else image.size


def read_photo(path: Path) -> np.ndarray:
    register_heif_opener()  # most iPhone photos are HEIC, and PIL alone cannot open them
    with Image.open(path) as image:
        return np.asarray(ImageOps.exif_transpose(image).convert("RGB"))


def inside_proxy(size: tuple[int, int], original: tuple[int, int]) -> tuple[int, int, int, int]:
    """Left, top, width and height of the clip in its analysis copy, without the black bars.
    ``original`` is the clip's upright size."""
    width, height = size
    scale = min(width / original[0], height / original[1])
    inside_w, inside_h = original[0] * scale, original[1] * scale
    left, top = (width - inside_w) / 2, (height - inside_h) / 2
    if left < 0.5 and top < 0.5:
        return 0, 0, width, height
    # Whole pixels, inwards: a bar's edge must not show in the picture.
    x, y = math.ceil(left - 1e-6), math.ceil(top - 1e-6)
    right, bottom = math.floor(left + inside_w + 1e-6), math.floor(top + inside_h + 1e-6)
    return x, y, right - x, bottom - y


def without_proxy_bars(frame: np.ndarray, original: tuple[int, int]) -> np.ndarray:
    """The phone fits a whole clip inside a 16:9 or 9:16 analysis copy, with black bars around any
    other shape (`AVFoundationProxyGenerator.makeProxy`). ``original`` is the upright size."""
    left, top, width, height = inside_proxy((frame.shape[1], frame.shape[0]), original)
    return frame[top : top + height, left : left + width]


def draw(source: np.ndarray, picture: Mapping[str, Any], size: tuple[int, int]) -> np.ndarray:
    """``source`` (upright RGB) as the phone puts it on a canvas, at ``size`` pixels."""
    check_supported(picture)
    crop = picture.get("source_crop") or {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}
    transform = picture.get("transform") or {}
    canvas_w, canvas_h = picture["canvas"]
    out_w, out_h = size
    to_output = out_w / canvas_w

    height, width = source.shape[:2]
    crop_w, crop_h = crop["width"] * width, crop["height"] * height
    # Whole pixels, outwards. The crop's own centre and size below stay exact.
    left, top = math.floor(crop["x"] * width + 1e-6), math.floor(crop["y"] * height + 1e-6)
    right = min(width, math.ceil(crop["x"] * width + crop_w - 1e-6))
    bottom = min(height, math.ceil(crop["y"] * height + crop_h - 1e-6))
    part = source[top:bottom, left:right]
    part_h, part_w = part.shape[:2]
    middle = np.array(
        [crop["x"] * width + crop_w / 2 - left, crop["y"] * height + crop_h / 2 - top]
    )
    scale = max(out_w / crop_w, out_h / crop_h) * float(transform.get("scale", 1.0))
    drawn_w, drawn_h = crop_w * scale, crop_h * scale
    scale_x = scale_y = scale
    if scale < 1:  # a plain warp would skip pixels
        shrunk = max(1, round(part_w * scale)), max(1, round(part_h * scale))
        part = cv2.resize(part, shrunk, interpolation=cv2.INTER_AREA)
        scale_x, scale_y = part_w * scale / shrunk[0], part_h * scale / shrunk[1]
        middle *= [shrunk[0] / part_w, shrunk[1] / part_h]
        part_h, part_w = part.shape[:2]

    angle = math.radians(float(transform.get("rotation_degrees", 0.0)))
    cos, sin = math.cos(angle), math.sin(angle)
    centre_x = out_w / 2 + float(transform.get("position_x", 0.0)) * to_output
    centre_y = out_h / 2 + float(transform.get("position_y", 0.0)) * to_output
    # Image rows go down, so a positive angle here already turns clockwise on screen.
    matrix = np.array([[cos * scale_x, -sin * scale_y], [sin * scale_x, cos * scale_y]])
    # OpenCV names pixels by their centres.
    shift = np.array([centre_x, centre_y]) - matrix @ middle + matrix @ np.array([0.5, 0.5]) - 0.5
    affine = np.column_stack([matrix, shift])
    warp = {"dsize": (out_w, out_h), "flags": cv2.INTER_LINEAR}
    shown = cv2.warpAffine(part, affine, borderMode=cv2.BORDER_REPLICATE, **warp)
    cover = cv2.warpAffine(np.ones((part_h, part_w), np.float32), affine, **warp)[..., None]
    if angle == 0 and _covers(centre_x, drawn_w, out_w, centre_y, drawn_h, out_h):
        cover = np.ones_like(cover)

    under = np.zeros(3, np.float32)
    if (backdrop := picture.get("backdrop") or {}).get("kind") == "color":
        under[:] = [int(backdrop["color"][at : at + 2], 16) for at in (1, 3, 5)]
    drawn = shown.astype(np.float32) * cover + under * (1 - cover)
    drawn *= 1 - float(picture.get("dim") or 0.0)
    return np.clip(np.rint(drawn), 0, 255).astype(np.uint8)


def _covers(centre_x: float, w: float, out_w: int, centre_y: float, h: float, out_h: int) -> bool:
    return (
        abs(centre_x - out_w / 2) <= (w - out_w) / 2 + 1e-6
        and abs(centre_y - out_h / 2) <= (h - out_h) / 2 + 1e-6
    )
