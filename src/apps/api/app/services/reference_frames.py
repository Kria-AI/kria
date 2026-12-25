"""Deterministic reference frames for editable AI openings and transitions (KRI-1821).

Frames are sampled after display rotation, HDR-to-SDR conversion and pre-effect
framing, and before editable overlays, titles, downstream grade or volume. The
hash is SHA-256 of the selected rgb24 pixels. No model is called.

Two-frame prompt entries 01-08 bind the approved pair as ``start_image_url`` then
``end_image_url``. Signed URLs and raw media never enter logs.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import structlog
from PIL import Image

log = structlog.get_logger()

TWO_FRAME_ENTRIES = tuple(f"{i:02d}" for i in range(1, 9))
_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
_PROBE_TIMEOUT_S = 30
_EXTRACT_TIMEOUT_S = 30
_PTS_EPS = 1e-4
# HDR-to-SDR without the reframe scaler: keep the upright frame size so a later
# crop still names the same pixels the export will show.
_HDR_TO_SDR = (
    "zscale=t=linear:npl=400,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=mobius:desat=0,"
    "zscale=t=bt709:m=bt709:r=tv:dither=error_diffusion,format=yuv420p"
)


class ReferenceFrameError(ValueError):
    """The source cannot yield a deterministic reference frame."""


@dataclass(frozen=True)
class Framing:
    """Normalized crop in the upright frame, origin top-left."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class ColorConversion:
    source_transfer: str
    applied: str  # "none" | "hdr_to_sdr"


@dataclass(frozen=True)
class ExtractedReferenceFrame:
    source_id: str
    revision: str
    requested_pts_s: float
    presentation_pts_s: float
    rotation_degrees: float
    framing: Framing | None
    color_conversion: ColorConversion
    pixel_hash: str
    width: int
    height: int
    image_path: str
    source_start_s: float
    source_end_s: float
    handle_before_s: float
    handle_after_s: float
    motion_delta: float
    title_score: float
    media_path: str


@dataclass(frozen=True)
class FramePair:
    start: ExtractedReferenceFrame
    end: ExtractedReferenceFrame
    entry: str | None = None


def redact_media_ref(value: str | None) -> str | None:
    """Drop signed query strings before a media reference can be logged."""
    if not value:
        return value
    parts = urlsplit(value)
    if parts.scheme in {"http", "https"}:
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    if "?" in value:
        return value.split("?", 1)[0]
    return value


def _run(cmd: list[str], *, timeout: int) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)


def _probe(path: Path) -> dict[str, Any]:
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            "-show_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,color_transfer,color_trc,color_primaries,duration:"
            "stream_side_data=rotation:stream_tags=rotate:"
            "frame=best_effort_timestamp_time",
            str(path),
        ],
        timeout=_PROBE_TIMEOUT_S,
    )
    if result.returncode != 0:
        raise ReferenceFrameError("the source video could not be probed")
    data = json.loads(result.stdout.decode() or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise ReferenceFrameError("the source has no video stream")
    stream = streams[0]
    frames = data.get("frames") or []
    pts = []
    for frame in frames:
        raw = frame.get("best_effort_timestamp_time")
        if raw is None:
            continue
        pts.append(float(raw))
    if not pts:
        raise ReferenceFrameError("the source does not say when each frame is shown")
    rotation = 0.0
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            rotation = float(side["rotation"])
            break
    else:
        tag = (stream.get("tags") or {}).get("rotate")
        if tag not in (None, ""):
            rotation = float(tag)
    transfer = str(stream.get("color_transfer") or stream.get("color_trc") or "").lower()
    primaries = str(stream.get("color_primaries") or "").lower()
    # Same iPhone HLG mis-tag fix as probe_video: bt2020 primaries with a
    # missing or SDR transfer cannot be valid SDR.
    if (
        transfer not in _HDR_TRANSFERS
        and primaries == "bt2020"
        and transfer
        in {
            "",
            "bt709",
            "unknown",
            "reserved",
        }
    ):
        transfer = "arib-std-b67"
    duration = float(stream.get("duration") or (pts[-1] - pts[0] if pts else 0.0) or 0.0)
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "rotation": rotation,
        "transfer": transfer,
        "duration": duration,
        "pts": pts,
    }


def _select_index(pts: list[float], requested: float) -> int:
    """Last frame whose presentation timestamp is on screen at ``requested``."""
    chosen = 0
    for index, stamp in enumerate(pts):
        if stamp <= requested + _PTS_EPS:
            chosen = index
        else:
            break
    return chosen


def _upright_size(width: int, height: int, rotation: float) -> tuple[int, int]:
    if abs(rotation) % 180 == 90:
        return height, width
    return width, height


def _crop_filter(framing: Framing | None, width: int, height: int) -> str | None:
    if framing is None:
        return None
    if not _framing_is_supported(framing):
        raise ReferenceFrameError("the pre-effect crop is outside the upright frame")
    x = max(0, min(width - 2, int(round(framing.x * width))))
    y = max(0, min(height - 2, int(round(framing.y * height))))
    w = max(2, min(width - x, int(round(framing.width * width))))
    h = max(2, min(height - y, int(round(framing.height * height))))
    w -= w % 2
    h -= h % 2
    return f"crop={w}:{h}:{x}:{y}"


def _framing_is_supported(framing: Framing) -> bool:
    if framing.width <= 0 or framing.height <= 0:
        return False
    if framing.x < 0 or framing.y < 0:
        return False
    if framing.x + framing.width > 1.0 + 1e-6:
        return False
    if framing.y + framing.height > 1.0 + 1e-6:
        return False
    return True


def _decode_rgb(
    path: Path,
    *,
    frame_index: int,
    transfer: str,
    framing: Framing | None,
    upright: tuple[int, int],
) -> tuple[bytes, int, int, ColorConversion]:
    filters: list[str] = [f"select=eq(n\\,{frame_index})"]
    applied = "none"
    if transfer in _HDR_TRANSFERS:
        filters.append(_HDR_TO_SDR)
        applied = "hdr_to_sdr"
    crop = _crop_filter(framing, upright[0], upright[1])
    if crop:
        filters.append(crop)
    filters.append("format=rgb24")
    result = _run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-vf",
            ",".join(filters),
            "-vsync",
            "0",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        timeout=_EXTRACT_TIMEOUT_S,
    )
    if result.returncode != 0 or not result.stdout:
        raise ReferenceFrameError("the selected frame could not be decoded")
    rgb = result.stdout
    # Width/height after crop: infer from byte count using upright aspect when
    # possible, otherwise from the known crop size.
    if framing is None:
        width, height = upright
    else:
        width = max(2, int(round(framing.width * upright[0])))
        height = max(2, int(round(framing.height * upright[1])))
        width -= width % 2
        height -= height % 2
    expected = width * height * 3
    if len(rgb) != expected:
        # ffmpeg may have rounded differently; recover dimensions from the byte count
        # by trusting height from the crop/upright size.
        if height > 0 and len(rgb) % (height * 3) == 0:
            width = len(rgb) // (height * 3)
        else:
            raise ReferenceFrameError("the decoded frame size does not match the framing")
    conversion = ColorConversion(source_transfer=transfer or "bt709", applied=applied)
    return rgb, width, height, conversion


def _write_png(rgb: bytes, width: int, height: int, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.frombytes("RGB", (width, height), rgb).save(dest, format="PNG")


def _motion_delta(current: bytes, neighbor: bytes | None) -> float:
    if not neighbor or len(neighbor) != len(current) or not current:
        return 0.0
    total = 0
    for left, right in zip(current, neighbor, strict=True):
        total += abs(left - right)
    return total / len(current)


def _title_score(rgb: bytes, width: int, height: int) -> float:
    """High-contrast band in the top of the frame, a stand-in for burned-in titles."""
    if width <= 0 or height <= 0:
        return 0.0
    band = max(1, height // 5)
    white = 0
    edges = 0
    samples = 0
    row_stride = width * 3
    for y in range(band):
        row = y * row_stride
        prev = None
        for x in range(width):
            i = row + x * 3
            luma = (rgb[i] * 3 + rgb[i + 1] * 6 + rgb[i + 2]) // 10
            if luma >= 220:
                white += 1
            if prev is not None and abs(luma - prev) >= 40:
                edges += 1
            prev = luma
            samples += 1
    if samples == 0:
        return 0.0
    white_frac = white / samples
    edge_frac = edges / samples
    # A bright band alone is not a title; burned-in titles also have edges.
    if white_frac >= 0.15 and edge_frac >= 0.005:
        return white_frac
    return 0.0


def extract_reference_frame(
    media_path: str | Path,
    *,
    source_id: str,
    revision: str,
    presentation_pts_s: float,
    out_dir: str | Path,
    framing: Framing | None = None,
    source_start_s: float | None = None,
    source_end_s: float | None = None,
    media_url: str | None = None,
    title: str | None = None,
    color_grade: str | None = None,
    volume: float | None = None,
) -> ExtractedReferenceFrame:
    """Extract one reference frame. Title, grade and volume are ignored on purpose."""
    del title, color_grade, volume  # editable downstream fields never enter the sample
    requested = float(presentation_pts_s)
    if not math.isfinite(requested) or requested < 0:
        raise ReferenceFrameError("presentation timestamp must be a finite non-negative number")
    path = Path(media_path)
    probe = _probe(path)
    pts: list[float] = probe["pts"]
    index = _select_index(pts, requested)
    upright = _upright_size(probe["width"], probe["height"], probe["rotation"])
    rgb, width, height, conversion = _decode_rgb(
        path,
        frame_index=index,
        transfer=probe["transfer"],
        framing=framing,
        upright=upright,
    )
    neighbor_rgb = None
    neighbor_index = index + 1 if index + 1 < len(pts) else index - 1
    if 0 <= neighbor_index < len(pts) and neighbor_index != index:
        neighbor_rgb, *_rest = _decode_rgb(
            path,
            frame_index=neighbor_index,
            transfer=probe["transfer"],
            framing=framing,
            upright=upright,
        )
    digest = hashlib.sha256(rgb).hexdigest()
    out = Path(out_dir)
    image_path = out / f"{source_id}-{revision}-{index}-{digest[:12]}.png"
    _write_png(rgb, width, height, image_path)
    start_s = 0.0 if source_start_s is None else float(source_start_s)
    end_s = float(probe["duration"] if source_end_s is None else source_end_s)
    selected = pts[index]
    frame = ExtractedReferenceFrame(
        source_id=source_id,
        revision=revision,
        requested_pts_s=requested,
        presentation_pts_s=selected,
        rotation_degrees=float(probe["rotation"]),
        framing=framing,
        color_conversion=conversion,
        pixel_hash=digest,
        width=width,
        height=height,
        image_path=str(image_path),
        source_start_s=start_s,
        source_end_s=end_s,
        handle_before_s=max(0.0, selected - start_s),
        handle_after_s=max(0.0, end_s - selected),
        motion_delta=_motion_delta(rgb, neighbor_rgb),
        title_score=_title_score(rgb, width, height),
        media_path=str(path),
    )
    log.info(
        "reference_frame_extracted",
        source_id=source_id,
        revision=revision,
        requested_pts_s=frame.requested_pts_s,
        presentation_pts_s=frame.presentation_pts_s,
        rotation_degrees=frame.rotation_degrees,
        color_conversion=conversion.applied,
        pixel_hash=digest,
        media=redact_media_ref(media_url or str(path)),
        width=width,
        height=height,
    )
    return frame


def extract_frame_pair(
    *,
    start_path: str | Path,
    end_path: str | Path,
    start_source_id: str,
    end_source_id: str,
    start_revision: str,
    end_revision: str,
    start_pts_s: float,
    end_pts_s: float,
    out_dir: str | Path,
    entry: str | None = None,
    start_framing: Framing | None = None,
    end_framing: Framing | None = None,
    start_source_start_s: float | None = None,
    start_source_end_s: float | None = None,
    end_source_start_s: float | None = None,
    end_source_end_s: float | None = None,
) -> FramePair:
    if entry is not None and entry not in TWO_FRAME_ENTRIES:
        raise ReferenceFrameError(f"entry {entry!r} is not a two-frame prompt")
    start = extract_reference_frame(
        start_path,
        source_id=start_source_id,
        revision=start_revision,
        presentation_pts_s=start_pts_s,
        out_dir=Path(out_dir) / "start",
        framing=start_framing,
        source_start_s=start_source_start_s,
        source_end_s=start_source_end_s,
    )
    end = extract_reference_frame(
        end_path,
        source_id=end_source_id,
        revision=end_revision,
        presentation_pts_s=end_pts_s,
        out_dir=Path(out_dir) / "end",
        framing=end_framing,
        source_start_s=end_source_start_s,
        source_end_s=end_source_end_s,
    )
    return FramePair(start=start, end=end, entry=entry)


def bind_two_frame_inputs(pair: FramePair) -> dict[str, str]:
    """Approved pair in fal order: start image, then end image."""
    return {
        "start_image_url": pair.start.image_path,
        "end_image_url": pair.end.image_path,
    }


def pair_order_is_valid(pair: FramePair, bound: dict[str, str]) -> bool:
    return (
        bound.get("start_image_url") == pair.start.image_path
        and bound.get("end_image_url") == pair.end.image_path
    )
