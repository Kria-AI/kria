"""Check a provider's video and make the copy the phone places (KRI-1818)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.pipeline.reframe import _encoding_args
from app.pipeline.scene_doc import CANVAS_H, CANVAS_W, SCENE_FPS

_TIMEOUT_S = 90


class UnusableClip(ValueError):
    pass


def check_provider_clip(path: Path) -> None:
    """Refuse a clip the phone cannot compose, or that does not decode to its end.

    A probe reads only the index, which a cut-off file can still have, so every frame is decoded and
    counted against what the index promises. Edit lists may hide one frame.
    """
    from app.services.phone_visuals import probed_phone_video  # noqa: PLC0415

    try:
        probed_phone_video(path)
    except ValueError as exc:
        raise UnusableClip(str(exc)) from exc
    command = [
        *("ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames"),
        *("-show_entries", "stream=nb_frames,nb_read_frames", "-of", "json", str(path)),
    ]
    counted = subprocess.run(command, capture_output=True, timeout=_TIMEOUT_S, check=False)
    # The decoder covers up damage and still counts the frame, so any complaint refuses the clip.
    if counted.returncode != 0 or counted.stderr:
        raise UnusableClip(f"the clip does not decode: {counted.stderr[:200]!r}")
    stream = json.loads(counted.stdout)["streams"][0]
    try:
        promised, decoded = int(stream["nb_frames"]), int(stream["nb_read_frames"])
    except (KeyError, ValueError) as exc:
        raise UnusableClip("the clip does not say how many frames it has") from exc
    if promised - decoded > 1:
        raise UnusableClip(f"the clip decodes {decoded} of {promised} frames")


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
