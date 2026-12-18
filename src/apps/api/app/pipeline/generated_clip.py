"""Check a provider's video and make the copy the phone places (KRI-1818)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.pipeline.reframe import _encoding_args
from app.pipeline.scene_doc import CANVAS_H, CANVAS_W, SCENE_FPS

_TIMEOUT_S = 90
_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}


class UnusableClip(ValueError):
    pass


def check_provider_clip(path: Path) -> None:
    """Refuse a clip our copy cannot be made from. The phone only plays the copy, which has its own
    check, so any format that decodes will do.

    A probe reads only the index, which a cut-off file can still have, so every frame is decoded and
    counted against what the index promises, if it promises any. Edit lists may hide one frame.
    """
    entries = "stream=nb_frames,nb_read_frames,color_transfer"
    command = [
        *("ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames"),
        *("-show_entries", entries, "-of", "json", str(path)),
    ]
    counted = subprocess.run(command, capture_output=True, timeout=_TIMEOUT_S, check=False)
    # The decoder covers up damage and still counts the frame, so any complaint refuses the clip.
    if counted.returncode != 0 or counted.stderr:
        raise UnusableClip(f"the clip does not decode: {counted.stderr[:200]!r}")
    stream = next(iter(json.loads(counted.stdout)["streams"]), {})
    decoded = int(stream.get("nb_read_frames", 0))
    promised = int(stream.get("nb_frames", decoded))
    if not decoded or promised - decoded > 1:
        raise UnusableClip(f"the clip decodes {decoded} of {promised} frames")
    if stream.get("color_transfer") in _HDR_TRANSFERS:
        raise UnusableClip("the clip is HDR, and our copy does no tone mapping")


def make_phone_copy(source: Path, target: Path) -> None:
    picture = (
        f"fps={SCENE_FPS},"
        f"scale={CANVAS_W}:{CANVAS_H}:force_original_aspect_ratio=increase:flags=lanczos"
        ":out_color_matrix=bt709:out_range=tv,"
        f"crop={CANVAS_W}:{CANVAS_H},setsar=1,format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )
    command = [
        *("ffmpeg", "-v", "error", "-i", str(source), "-map", "0:v:0", "-an", "-vf", picture),
        *_encoding_args(str(target), preset="fast", crf="18", include_audio=False),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)
