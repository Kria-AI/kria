"""Check a provider's video and make the copy the phone places (KRI-1818)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.pipeline.canvas import PORTRAIT, Canvas
from app.pipeline.reframe import _encoding_args
from app.pipeline.scene_doc import SCENE_FPS

_TIMEOUT_S = 90
_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
# Two real clips of 3 s ran 3.04 s. Nobody misses this much, and a refused clip is still paid for.
_MAX_SHORT_S = 0.25


class UnusableClip(ValueError):
    pass


def check_provider_clip(path: Path, seconds: float) -> None:
    """Refuse a clip our copy cannot be made from. The phone only plays the copy, which has its own
    check, so any format that decodes will do.

    A probe reads only the index, which a cut-off file can still have, so every frame is decoded and
    counted against what the index promises, if it promises any. Edit lists may hide one frame. A
    fragmented file promises nothing, so the frames must also last the ``seconds`` we paid for.
    """
    entries = "stream=nb_frames,color_transfer:frame=best_effort_timestamp_time"
    command = [
        *("ffprobe", "-v", "error", "-select_streams", "v:0"),
        *("-show_entries", entries, "-of", "json", str(path)),
    ]
    counted = subprocess.run(command, capture_output=True, timeout=_TIMEOUT_S, check=False)
    # The decoder covers up damage and still counts the frame, so any complaint refuses the clip.
    if counted.returncode != 0 or counted.stderr:
        raise UnusableClip(f"the clip does not decode: {counted.stderr[:200]!r}")
    probed = json.loads(counted.stdout)
    stream = next(iter(probed["streams"]), {})
    times = [frame.get("best_effort_timestamp_time") for frame in probed.get("frames", [])]
    if None in times:
        raise UnusableClip("the clip does not say when each frame is shown")
    decoded = len(times)
    promised = int(stream.get("nb_frames", decoded))
    if decoded < 2 or promised - decoded > 1:
        raise UnusableClip(f"the clip decodes {decoded} of {promised} frames")
    # The last frame is shown for as long as the others.
    lasts = (float(times[-1]) - float(times[0])) * decoded / (decoded - 1)
    if lasts < seconds - _MAX_SHORT_S:
        raise UnusableClip(f"the clip lasts {lasts:.2f} s of the {seconds:g} s asked for")
    if stream.get("color_transfer") in _HDR_TRANSFERS:
        raise UnusableClip("the clip is HDR, and our copy does no tone mapping")


def make_phone_copy(
    source: Path, target: Path, canvas: Canvas = PORTRAIT, *, frames: int | None = None
) -> None:
    """``frames``: the copy has exactly that many, from the clip's first picture to its last. An
    effect on a cut ends on the creator's own next frame, so it can neither be cut short nor held,
    and a provider only sells whole seconds."""
    timing, exactly = f"fps={SCENE_FPS},", ()
    if frames is not None:
        stretch = (frames - 1) / SCENE_FPS / _between_first_and_last(source)
        timing = (
            f"setpts=(PTS-STARTPTS)*{stretch:.9f},fps={SCENE_FPS}:round=near,"
            "tpad=stop_mode=clone:stop=2,"
        )
        exactly = ("-frames:v", str(frames))
    picture = (
        f"{timing}"
        f"scale={canvas.width}:{canvas.height}:force_original_aspect_ratio=increase:flags=lanczos"
        ":out_color_matrix=bt709:out_range=tv,"
        f"crop={canvas.width}:{canvas.height},setsar=1,format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )
    command = [
        *("ffmpeg", "-v", "error", "-i", str(source), "-map", "0:v:0", "-an", "-vf", picture),
        *exactly,
        *_encoding_args(str(target), preset="fast", crf="18", include_audio=False, canvas=canvas),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)


def still_copy(picture: Path, target: Path, canvas: Canvas = PORTRAIT, *, frames: int) -> None:
    """A phone copy that shows one picture for ``frames``."""
    shape = (
        f"scale={canvas.width}:{canvas.height}:force_original_aspect_ratio=increase:flags=lanczos"
        ":out_color_matrix=bt709:out_range=tv,"
        f"crop={canvas.width}:{canvas.height},setsar=1,format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )
    command = [
        *("ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(SCENE_FPS)),
        *("-i", str(picture), "-an", "-vf", shape, "-frames:v", str(frames)),
        *_encoding_args(str(target), preset="fast", crf="18", include_audio=False, canvas=canvas),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)


def join_clips(
    clips: list[tuple[Path, int, int]], target: Path, canvas: Canvas = PORTRAIT, *, fade: int
) -> None:
    """One clip from phone copies, each given as its file, its first frame that counts and how many
    do. Neighbours share ``fade`` frames, in which the one turns into the other. Each part is
    encoded on its own, so that a long one never has more than two files open."""
    parts = []
    for n, (clip, first, count) in enumerate(clips):
        skip = fade if n else 0  # the part before has shown them
        begin, length = first + skip, count - skip
        graph = f"[0:v]trim=start_frame={begin}:end_frame={begin + length},setpts=PTS-STARTPTS"
        inputs = ["-i", str(clip)]
        if n + 1 < len(clips):
            other, at, _ = clips[n + 1]
            inputs += ["-i", str(other)]
            graph += (
                f"[a];[1:v]trim=start_frame={at}:end_frame={at + fade},setpts=PTS-STARTPTS[b];"
                f"[a][b]xfade=duration={fade / SCENE_FPS:.9f}"
                f":offset={(length - fade) / SCENE_FPS:.9f}"
            )
        part = target.with_name(f"{target.stem}-part-{n}.mp4")
        command = [
            *("ffmpeg", "-y", "-v", "error", *inputs),
            *("-filter_complex", f"{graph},fps={SCENE_FPS},format=yuv420p[v]", "-map", "[v]"),
            *("-an", "-frames:v", str(length)),
            *_encoding_args(str(part), preset="fast", crf="18", include_audio=False, canvas=canvas),
        ]
        subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)
        parts.append(part)
    listed = target.with_suffix(".txt")
    listed.write_text("".join(f"file '{part}'\n" for part in parts))
    command = [
        *("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listed)),
        *("-map", "0:v:0", "-c", "copy", "-movflags", "+faststart", str(target)),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)


def _between_first_and_last(source: Path) -> float:
    command = [
        *("ffprobe", "-v", "error", "-select_streams", "v:0"),
        *("-show_entries", "frame=best_effort_timestamp_time", "-of", "json", str(source)),
    ]
    probed = subprocess.run(command, check=True, capture_output=True, timeout=_TIMEOUT_S)
    times = [
        float(frame["best_effort_timestamp_time"]) for frame in json.loads(probed.stdout)["frames"]
    ]
    return times[-1] - times[0]
