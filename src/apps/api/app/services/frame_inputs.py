"""The two stored pictures a generated clip starts and ends on (KRI-1818).

A frame is a PNG in its post's folder, named by path and storage generation. Its identity is the
hash of its pixels, the one `reference_frames` computes. Loading proves who owns it and that the
pixels are still the approved ones, before anything is spent.
"""

from __future__ import annotations

import hashlib
import io
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from google.api_core.exceptions import NotFound
from PIL import Image

from app import storage
from app.services.phone_visuals import _owned_pool_path

MAX_FRAME_BYTES = 20 * 1024 * 1024
MIN_FRAME_SIDE, MAX_FRAME_SIDE = 64, 4096


class FrameRefused(ValueError):
    """``code`` is stable for callers."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class FrameInput:
    path: str
    generation: str
    pixel_hash: str
    width: int
    height: int

    def identity(self) -> dict[str, Any]:
        """What an approval is for. Where the picture is stored is not part of it."""
        return {"pixel_hash": self.pixel_hash, "width": self.width, "height": self.height}


@dataclass(frozen=True)
class FrameInputs:
    start: FrameInput
    end: FrameInput

    def identity(self) -> dict[str, Any]:
        return {"start": self.start.identity(), "end": self.end.identity()}

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


def frame_identity(content: bytes) -> dict[str, Any]:
    """`FrameInput.identity` of these PNG bytes."""
    try:
        with Image.open(io.BytesIO(content), formats=("PNG",)) as image:
            width, height = image.size
            fits = all(MIN_FRAME_SIDE <= side <= MAX_FRAME_SIDE for side in image.size)
            if image.mode != "RGB" or not fits:
                raise FrameRefused("frame_unusable", "The frame is not a picture we can send")
            pixels = image.tobytes()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        if isinstance(exc, FrameRefused):
            raise
        raise FrameRefused("frame_unusable", "The frame is not a picture we can send") from exc
    return {"pixel_hash": hashlib.sha256(pixels).hexdigest(), "width": width, "height": height}


def load_frame(owner_id: uuid.UUID, item_id: uuid.UUID, frame: FrameInput) -> bytes:
    """The approved picture's bytes, or `FrameRefused`."""
    if not _owned_pool_path(frame.path, f"users/{owner_id}/plan/{item_id}/pool/"):
        raise FrameRefused("frame_not_owned", "The frame does not belong to this post")
    try:
        metadata = storage.object_metadata(frame.path)
        if str(metadata.generation) != frame.generation:
            raise FrameRefused("frame_changed", "The frame changed after it was approved")
        if not 0 < metadata.size <= MAX_FRAME_BYTES:
            raise FrameRefused("frame_unusable", "The frame file is too large to send")
        with tempfile.TemporaryDirectory(prefix="kria-frame-") as directory:
            local = Path(directory) / "frame.png"
            storage.download_generation_to_file(frame.path, str(local), generation=frame.generation)
            content = local.read_bytes()
    except (FileNotFoundError, NotFound) as exc:
        raise FrameRefused("frame_missing", "The frame is no longer stored") from exc
    if frame_identity(content) != frame.identity():
        raise FrameRefused("frame_changed", "The frame changed after it was approved")
    return content


def store_frame(folder: str, local: Path) -> FrameInput:
    """Keep a PNG under ``folder``, named by its bytes, so storing it again changes nothing."""
    content = local.read_bytes()
    if len(content) > MAX_FRAME_BYTES:
        raise FrameRefused("frame_unusable", "The frame file is too large to send")
    identity = frame_identity(content)
    path = f"{folder}frame-{hashlib.sha256(content).hexdigest()}.png"
    metadata = storage.upload_local_file_immutable(str(local), path, "image/png")
    return FrameInput(path=path, generation=str(metadata.generation), **identity)
