"""Deterministic synthetic media for the effect-quality harness (KRI-1833).

No creator footage. Frames are drawn from the example id so hashes stay stable.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "Inter-Regular.ttf"
PORTRAIT = (96, 170)
LANDSCAPE = (170, 96)
TREATMENTS = ("unchanged_cut", "native_movement", "animated_still", "generated")


def canvas_for(aspect_ratio: str) -> tuple[int, int]:
    return LANDSCAPE if aspect_ratio == "16:9" else PORTRAIT


def frame_hash(frame: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(frame).tobytes()).hexdigest()


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if FONT.exists():
        return ImageFont.truetype(str(FONT), size)
    return ImageFont.load_default()


def draw_anchor(
    example_id: str,
    which: str,
    size: tuple[int, int],
    *,
    caption: str | None = None,
    face: bool = False,
    logo: bool = False,
    clock_digits: bool = False,
    warped_face: bool = False,
    invented_logo: bool = False,
    invented_numeral: bool = False,
) -> np.ndarray:
    """A labelled synthetic still. `which` is start or end."""
    palettes = {
        "01": ((92, 86, 78), (46, 122, 168)),
        "02": ((28, 78, 140), (214, 122, 48)),
        "03": ((210, 210, 206), (36, 92, 150)),
        "04": ((70, 74, 82), (214, 132, 48)),
        "05": ((120, 24, 28), (18, 92, 42)),
        "06": ((28, 36, 78), (22, 110, 48)),
        "07": ((168, 36, 36), (236, 228, 210)),
        "08": ((236, 228, 210), (48, 86, 140)),
        "09": ((12, 18, 36), (18, 64, 28)),
        "10": ((16, 22, 40), (28, 92, 36)),
    }
    start_c, end_c = palettes.get(example_id, ((40, 40, 40), (180, 180, 180)))
    color = start_c if which == "start" else end_c
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    w, h = size
    if example_id == "01" and which == "start":
        draw.rectangle((w * 0.28, h * 0.22, w * 0.72, h * 0.78), outline=(220, 214, 200), width=4)
        draw.ellipse((w * 0.38, h * 0.42, w * 0.62, h * 0.70), fill=(24, 22, 20))
    if example_id == "04" and which == "start":
        draw.rectangle((w * 0.42, h * 0.18, w * 0.58, h * 0.82), fill=(90, 88, 84))
        draw.ellipse((w * 0.40, h * 0.16, w * 0.60, h * 0.30), outline=(230, 230, 220), width=2)
        if clock_digits:
            draw.text((w * 0.46, h * 0.19), "12", fill=(250, 250, 240), font=_font(10))
    if example_id == "04" and which == "end":
        draw.ellipse((w * 0.32, h * 0.38, w * 0.68, h * 0.62), fill=(240, 176, 64))
        if clock_digits:
            draw.text((w * 0.44, h * 0.46), "12", fill=(80, 40, 10), font=_font(10))
    if example_id == "03" and which == "start":
        draw.rectangle((w * 0.18, h * 0.20, w * 0.48, h * 0.82), outline=(240, 240, 236), width=3)
        draw.rectangle((w * 0.52, h * 0.20, w * 0.82, h * 0.82), outline=(240, 240, 236), width=3)
    if example_id == "06" and which == "start":
        mark = "18" if invented_numeral else "10"
        draw.text((w * 0.38, h * 0.40), mark, fill=(236, 206, 48), font=_font(22))
    if face:
        box = (w * 0.30, h * 0.18, w * 0.70, h * 0.52)
        draw.ellipse(box, fill=(214, 176, 142))
        eye_y = h * 0.32 if not warped_face else h * 0.40
        draw.ellipse((w * 0.40, eye_y, w * 0.46, eye_y + 6), fill=(40, 30, 24))
        draw.ellipse((w * 0.54, eye_y, w * 0.60, eye_y + 6), fill=(40, 30, 24))
    if logo or invented_logo:
        draw.rectangle((6, 6, 28, 20), fill=(240, 240, 240) if logo else (220, 40, 40))
        draw.text((8, 7), "LG" if logo else "XX", fill=(20, 20, 20), font=_font(9))
    if caption:
        draw.rectangle((0, h - 22, w, h), fill=(0, 0, 0))
        draw.text((4, h - 18), caption, fill=(255, 255, 255), font=_font(11))
    return np.asarray(image, dtype=np.uint8)


def _blend(a: np.ndarray, b: np.ndarray, t: float) -> np.ndarray:
    t = min(1.0, max(0.0, t))
    mixed = a.astype(np.float32) * (1.0 - t) + b.astype(np.float32) * t
    return np.clip(mixed, 0, 255).astype(np.uint8)


def _pan(frame: np.ndarray, shift: int) -> np.ndarray:
    if shift == 0:
        return frame
    out = np.empty_like(frame)
    if shift > 0:
        out[:, shift:] = frame[:, :-shift]
        out[:, :shift] = frame[:, :1]
    else:
        width = -shift
        out[:, :-width] = frame[:, width:]
        out[:, -width:] = frame[:, -1:]
    return out


def treatment_frames(
    example: dict,
    treatment: str,
    *,
    frames: int = 12,
    caption: str | None = None,
    face: bool = False,
    logo: bool = False,
) -> list[np.ndarray]:
    aspect = str(example["payload"].get("aspect_ratio") or "9:16")
    size = canvas_for(aspect)
    start = draw_anchor(example["id"], "start", size, caption=caption, face=face, logo=logo)
    end = draw_anchor(example["id"], "end", size, caption=caption, face=face, logo=logo)
    defect = example.get("generated_defect")
    out: list[np.ndarray] = []
    for i in range(frames):
        t = i / max(frames - 1, 1)
        if treatment == "unchanged_cut":
            out.append(start if i < frames // 2 else end)
        elif treatment == "native_movement":
            base = _blend(start, end, t)
            out.append(_pan(base, int(6 * np.sin(t * np.pi))))
        elif treatment == "animated_still":
            zoom = 1.0 + 0.08 * t
            pil = Image.fromarray(start).resize(
                (int(size[0] * zoom), int(size[1] * zoom)), Image.Resampling.BILINEAR
            )
            left = (pil.size[0] - size[0]) // 2
            top = (pil.size[1] - size[1]) // 2
            cropped = pil.crop((left, top, left + size[0], top + size[1]))
            out.append(np.asarray(cropped, dtype=np.uint8))
        elif treatment == "generated":
            out.append(
                _generated_frame(
                    example["id"],
                    defect,
                    start,
                    end,
                    i,
                    frames,
                    size,
                    caption=caption,
                    face=face,
                    logo=logo,
                )
            )
        else:
            raise ValueError(f"unknown treatment {treatment}")
    return out


def _generated_frame(
    example_id: str,
    defect: str | None,
    start: np.ndarray,
    end: np.ndarray,
    i: int,
    frames: int,
    size: tuple[int, int],
    *,
    caption: str | None,
    face: bool,
    logo: bool,
) -> np.ndarray:
    t = i / max(frames - 1, 1)
    if defect == "hard_cut_tunnel_exit":
        if i < frames // 2:
            return _blend(start, np.zeros_like(start), min(1.0, i / (frames // 2)))
        return end
    if defect == "temporal_jump_invented_clock":
        if i < frames // 2:
            return draw_anchor(example_id, "start", size, caption=caption, face=face, logo=logo)
        return draw_anchor(
            example_id,
            "end",
            size,
            caption=caption,
            face=face,
            logo=logo,
            clock_digits=True,
        )
    if defect == "late_hold":
        if i >= frames - 4:
            return end
        return _blend(start, end, t * 0.7)
    if defect == "invented_numeral":
        if i < frames // 2:
            return draw_anchor(
                example_id,
                "start",
                size,
                caption=caption,
                invented_numeral=True,
            )
        return end
    return _blend(start, end, t)


def encode_video(frames: list[np.ndarray], path: Path, fps: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    height, width = frames[0].shape[:2]
    raw = b"".join(np.ascontiguousarray(frame).tobytes() for frame in frames)
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    subprocess.run(command, input=raw, check=True, capture_output=True, timeout=30)


def decode_video(path: Path) -> tuple[list[np.ndarray], dict]:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,nb_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    # Fail on a non-zero exit or unreadable probe. ffmpeg/ffprobe can write
    # harmless diagnostics to stderr on a successful decode; treating any
    # stderr as compromised made the cached harness flake under CI load.
    if probe.returncode != 0 or not probe.stdout:
        raise ValueError("compromised_input")

    try:
        info = json.loads(probe.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("compromised_input") from exc
    stream = next(iter(info.get("streams") or []), None)
    if not stream:
        raise ValueError("compromised_input")
    width = int(stream["width"])
    height = int(stream["height"])
    rate = stream.get("r_frame_rate") or "30/1"
    num, den = rate.split("/")
    fps = float(num) / float(den or 1)
    decoded = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if decoded.returncode != 0 or not decoded.stdout:
        raise ValueError("compromised_input")
    frame_size = width * height * 3
    if len(decoded.stdout) % frame_size:
        raise ValueError("compromised_input")
    frames = [
        np.frombuffer(decoded.stdout[i : i + frame_size], dtype=np.uint8).reshape(height, width, 3)
        for i in range(0, len(decoded.stdout), frame_size)
    ]
    if len(frames) < 2:
        raise ValueError("compromised_input")
    return frames, {"width": width, "height": height, "fps": fps, "frames": len(frames)}


def write_truncated(path: Path, source: Path) -> None:
    data = source.read_bytes()
    path.write_bytes(data[: max(32, len(data) // 5)])


def encode_click_track(path: Path, *, seconds: float, bpm: float, vocals: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    hz = 880 if not vocals else 220
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={hz}:sample_rate=8000:duration={seconds}",
        "-af",
        f"tremolo=f={bpm / 60.0}:d=0.8",
        str(path),
    ]
    subprocess.run(command, check=True, capture_output=True, timeout=30)
