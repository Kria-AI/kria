"""Plays a phone recipe on the test machine and joins the file to itself (KRI-1831).

This is not the phone's renderer. It lays the same source frames on the same output frames, with
the server's drawing of a clip, so it can show a doubled or missing frame and a jump in the sound
at the join. It says nothing about how a phone encodes them.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from app.pipeline import boundary_pictures
from app.pipeline.phone_cut_effects import FPS, TRACK_ID, _anchor, _ends

SIZE = (180, 320)
RATE = 48_000
Load = Callable[[str], bytes]


def pictures(recipe: Any, load: Load, folder: Path) -> list[np.ndarray]:
    total = round(recipe.duration * FPS)
    shown: list[np.ndarray | None] = [None] * total
    under = [clip for track in recipe.tracks if track.kind == "video" for clip in track.clips]
    over = [clip for track in recipe.tracks if track.id == TRACK_ID for clip in track.clips]
    for number, clip in enumerate([*under, *over]):
        frames = [n for n in range(total) if clip.timeline_start - 1e-6 <= n / FPS]
        frames = [n for n in frames if n / FPS < _ends(clip) - 1e-6]
        path = folder / f"source-{number}.mp4"
        path.write_bytes(load(clip.source_asset_id))
        seconds = [clip.source_start + (n / FPS - clip.timeline_start) * clip.rate for n in frames]
        look = json.loads(_anchor(recipe, clip, frames[0]).look)
        read: list[np.ndarray] = []
        for part in range(0, len(seconds), 40):  # ffmpeg takes no longer list
            read += boundary_pictures.read_frames(path, seconds[part : part + 40])
        for n, frame in zip(frames, read, strict=True):
            shown[n] = boundary_pictures.draw(frame, look, SIZE)
    assert all(frame is not None for frame in shown)
    return shown


def music(recipe: Any, *, hertz: float = 201.3) -> np.ndarray:
    """The music bed as a steady tone, with the fades the recipe asks for."""
    out = np.zeros(round(recipe.duration * RATE))
    for track in recipe.tracks:
        for clip in track.clips if track.kind == "audio" else ():
            if clip.source_asset_id != recipe.audio.music_asset_id:
                continue
            first = round(clip.timeline_start * RATE)
            length = min(round(clip.source_duration / clip.rate * RATE), len(out) - first)
            at = np.arange(length) / RATE
            level = np.full(length, 0.5)
            if clip.audio_fade_in:
                level *= np.clip(at / clip.audio_fade_in, 0, 1)
            if clip.audio_fade_out:
                level *= np.clip((length / RATE - at) / clip.audio_fade_out, 0, 1)
            tone = np.sin(2 * np.pi * hertz * (clip.source_start + at))
            out[first : first + length] += level * tone
    return out


def twice(frames: list[np.ndarray], sound: np.ndarray, folder: Path) -> tuple[Any, np.ndarray]:
    """Encodes one file, joins it to itself and decodes the result."""
    height, width = frames[0].shape[:2]
    raw, once, joined = folder / "sound.raw", folder / "once.mov", folder / "twice.mov"
    raw.write_bytes((sound * 32767).astype("<i2").tobytes())
    _ffmpeg(
        *("-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", str(FPS)),
        *("-i", "-", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", str(raw)),
        *("-c:v", "libx264", "-preset", "veryfast", "-crf", "8", "-bf", "0"),
        *("-pix_fmt", "yuv444p", "-c:a", "pcm_s16le", str(once)),
        sent=b"".join(frame.tobytes() for frame in frames),
    )
    listed = folder / "twice.txt"
    listed.write_text(f"file '{once}'\nfile '{once}'\n")
    _ffmpeg("-f", "concat", "-safe", "0", "-i", str(listed), "-c", "copy", str(joined))
    video = _ffmpeg("-i", str(joined), "-map", "0:v", "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
    audio = _ffmpeg("-i", str(joined), "-map", "0:a", "-f", "s16le", "-")
    decoded = np.frombuffer(video, np.uint8).reshape(-1, height, width, 3)
    return decoded, np.frombuffer(audio, "<i2").astype(float) / 32767


def _ffmpeg(*args: str, sent: bytes | None = None) -> bytes:
    done = subprocess.run(
        ["ffmpeg", "-v", "error", *args], input=sent, capture_output=True, check=True, timeout=120
    )
    return done.stdout
