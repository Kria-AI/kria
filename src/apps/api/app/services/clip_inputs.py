"""The piece of a creator's own footage that a generated change starts from.

A piece is a silent MP4 in its post's folder, cut to exactly the seconds that are priced and cropped
as the video shows it. Its identity is the hash of its bytes. Loading proves who owns it and that it
is still the approved one, before anything is spent. Failure modes: rows 40 to 48 of
docs/pipelines/generated-media-fal.md.
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from google.api_core.exceptions import NotFound
from PIL import Image

from app import storage
from app.pipeline import boundary_pictures
from app.services import reference_frames
from app.services.phone_visuals import _owned_pool_path
from app.services.reference_frames import Framing, ReferenceFrameError

FPS = 24
MAX_CLIP_BYTES = 20 * 1024 * 1024
_SIZES = {"9:16": (720, 1280), "16:9": (1280, 720)}
_TIMEOUT_S = 90
_TAGGED = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
_TO_BT709 = f"scale=out_color_matrix=bt709:out_range=tv,setsar=1,format=yuv420p,{_TAGGED}"
_ENCODED = (
    *("-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p"),
    *("-maxrate", "9M", "-bufsize", "9M"),  # 15 s stay below `MAX_CLIP_BYTES`
    *("-r", str(FPS), "-colorspace", "bt709", "-color_primaries", "bt709"),
    *("-color_trc", "bt709", "-map_metadata", "-1", "-movflags", "+faststart"),
)
# The last picture may stand for the moment after it, never for a missing piece of footage.
_MAX_SHORT_S = 0.05


class ClipRefused(ValueError):
    """``code`` is stable for callers."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ClipInput:
    path: str
    generation: str
    sha256: str
    seconds: float

    def identity(self) -> dict[str, Any]:
        """What an approval is for. Where the piece is stored is not part of it."""
        return {"sha256": self.sha256, "seconds": self.seconds}

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


def cut_clip(
    footage: Path,
    target: Path,
    *,
    start_s: float,
    seconds: float,
    canvas: Literal["9:16", "16:9"],
    crop: Framing | None = None,
    needed_s: float | None = None,
    rate: float = 1.0,
    until_s: float | None = None,
) -> Path:
    """``seconds`` of ``footage`` from ``start_s``, silent, in SDR and in the video's shape. When
    only the first ``needed_s`` are ever shown, the footage may end after them, and its last picture
    stands still for the rest. ``rate``: how fast the video plays it. ``until_s``: the second of the
    piece at which the video freezes, so nothing after it is shown."""
    try:
        probed = reference_frames._probe(footage)
    except ReferenceFrameError as exc:
        raise ClipRefused("clip_unusable", "The footage cannot be read") from exc
    times = probed["pts"]
    step = (times[-1] - times[0]) / max(len(times) - 1, 1)
    needed_s = seconds if needed_s is None else min(needed_s, seconds)
    if until_s is not None:
        needed_s = min(needed_s, until_s)
    if start_s < 0 or start_s + needed_s * rate > times[-1] - times[0] + step + _MAX_SHORT_S:
        raise ClipRefused("clip_too_short", "The footage is shorter than the piece")
    size = reference_frames._upright_size(probed["width"], probed["height"], probed["rotation"])
    width, height = _SIZES[canvas]
    filters = [f"setpts=(PTS-STARTPTS)/{rate:.9f}"] if abs(rate - 1) > 1e-6 else []
    if until_s is not None:
        filters.append(f"trim=end={max(until_s, 1 / FPS):.6f}")
    filters += [f"fps={FPS}", f"tpad=stop_mode=clone:stop={round(seconds * FPS)}"]
    if probed["transfer"] in reference_frames._HDR_TRANSFERS:
        filters.append(reference_frames._HDR_TO_SDR)
    if cropped := reference_frames._crop_filter(crop, *size):
        filters.append(cropped)
    filters += [
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos"
        ":out_color_matrix=bt709:out_range=tv",
        f"crop={width}:{height},setsar=1,format=yuv420p",
        _TAGGED,
    ]
    command = [
        *("ffmpeg", "-y", "-v", "error", "-ss", f"{start_s:.6f}", "-i", str(footage)),
        *("-map", "0:v:0", "-an", "-vf", ",".join(filters), "-frames:v", str(round(seconds * FPS))),
        *(*_ENCODED, str(target)),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ClipRefused("clip_unusable", "The footage cannot be cut") from exc
    return target


def still_clip(photo: Path, target: Path, *, seconds: float, canvas: str, crop: Framing) -> Path:
    """``seconds`` of a photo standing still, upright and cropped as the video shows it."""
    width, height = _SIZES[canvas]
    try:
        picture = boundary_pictures.read_photo(photo)
        shown = {"canvas": (width, height), "source_crop": asdict(crop)}
        frame = boundary_pictures.draw(picture, shown, (width, height))
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ClipRefused("clip_unusable", "The photo cannot be read") from exc
    command = [
        *("ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"),
        *("-s", f"{width}x{height}", "-r", str(FPS), "-i", "pipe:0", "-an"),
        *("-vf", f"loop=loop={round(seconds * FPS) - 1}:size=1:start=0,{_TO_BT709}"),
        *("-frames:v", str(round(seconds * FPS)), *_ENCODED, str(target)),
    ]
    try:
        subprocess.run(
            command, input=frame.tobytes(), check=True, capture_output=True, timeout=_TIMEOUT_S
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ClipRefused("clip_unusable", "The photo cannot be used") from exc
    return target


def join_pieces(parts: list[tuple[Path, int, int]], target: Path, *, frames: int) -> Path:
    """One video with hard cuts from pieces made here, each given as its file, its first frame that
    counts and how many do. The last picture stands still until there are ``frames``."""
    graph = "".join(
        f"[{n}:v]trim=start_frame={first}:end_frame={first + count},setpts=PTS-STARTPTS[v{n}];"
        for n, (_, first, count) in enumerate(parts)
    )
    graph += "".join(f"[v{n}]" for n in range(len(parts)))
    graph += f"concat=n={len(parts)}:v=1,tpad=stop_mode=clone:stop=4,fps={FPS}[v]"
    command = [
        *("ffmpeg", "-y", "-v", "error"),
        *(word for path, _, _ in parts for word in ("-i", str(path))),
        *("-filter_complex", graph, "-map", "[v]", "-an", "-frames:v", str(frames)),
        *(*_ENCODED, str(target)),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ClipRefused("clip_unusable", "The pieces cannot be joined") from exc
    return target


def store_clip(folder: str, local: Path, *, seconds: float) -> ClipInput:
    """Keep a piece under ``folder``, named by its bytes, so storing it again changes nothing."""
    content = local.read_bytes()
    if not 0 < len(content) <= MAX_CLIP_BYTES:
        raise ClipRefused("clip_unusable", "The piece is too large to send")
    sha256 = hashlib.sha256(content).hexdigest()
    path = f"{folder}piece-{sha256}.mp4"
    metadata = storage.upload_local_file_immutable(str(local), path, "video/mp4")
    return ClipInput(path, str(metadata.generation), sha256, seconds)


def load_clip(owner_id: uuid.UUID, item_id: uuid.UUID, piece: ClipInput) -> bytes:
    """The approved piece's bytes, or `ClipRefused`."""
    if not _owned_pool_path(piece.path, f"users/{owner_id}/plan/{item_id}/pool/"):
        raise ClipRefused("clip_not_owned", "The piece does not belong to this post")
    try:
        metadata = storage.object_metadata(piece.path)
        if str(metadata.generation) != piece.generation or metadata.size > MAX_CLIP_BYTES:
            raise ClipRefused("clip_changed", "The piece changed after it was approved")
        with tempfile.TemporaryDirectory(prefix="kria-piece-") as directory:
            local = Path(directory) / "piece.mp4"
            storage.download_generation_to_file(piece.path, str(local), generation=piece.generation)
            content = local.read_bytes()
    except (FileNotFoundError, NotFound) as exc:
        raise ClipRefused("clip_missing", "The piece is no longer stored") from exc
    if hashlib.sha256(content).hexdigest() != piece.sha256:
        raise ClipRefused("clip_changed", "The piece changed after it was approved")
    return content
