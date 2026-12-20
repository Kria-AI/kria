"""Deterministic reference-frame extraction for editable AI effects (KRI-1821).

Failure modes written before the implementation:

1. Variable frame rate: picking by ``frame_index / fps`` lands on the wrong picture.
   The extractor must use the frame whose presentation timestamp is on screen at
   the requested time (last PTS <= requested time).
2. Portrait rotation: coded landscape pixels with a Display Matrix must be sampled
   upright, and the stored rotation must be the probed value.
3. HDR: HLG/PQ sources must record HDR-to-SDR conversion and hash the converted
   pixels, not the tagged HDR bytes.
4. Framing: a pre-effect crop changes the selected pixels and the hash. Editable
   overlays, titles, downstream grade and volume are not applied.
5. Two-frame entries 01-08 bind ``start_image_url`` then ``end_image_url``.
   Swapping that order is the wrong-content control and must fail the pair check.
6. Short handles / insufficient footage, abrupt motion, overlaid source titles,
   and unsupported crops or mixed aspects are flagged.
7. Logs never contain signed URLs or raw pixel/media bytes.
8. NaN or negative requested timestamps must be rejected instead of silently
   selecting the first frame.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from app.services.effect_joins import inspect_join_risks
from app.services.reference_frames import (
    TWO_FRAME_ENTRIES,
    Framing,
    ReferenceFrameError,
    bind_two_frame_inputs,
    extract_frame_pair,
    extract_reference_frame,
    pair_order_is_valid,
)

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)

SIGNED_URL = (
    "https://storage.googleapis.com/nova-test/clip.mp4?X-Goog-Signature=deadbeef&X-Goog-Expires=300"
)


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, capture_output=True, timeout=30)


def _color_clip(
    path: Path,
    *,
    color: str,
    size: str = "160x90",
    duration: float = 1.0,
    rate: int = 10,
    extra_vf: str | None = None,
) -> Path:
    vf = extra_vf or "null"
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s={size}:r={rate}:d={duration}",
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(path),
        ]
    )
    return path


def _probe_frame_pts(path: Path) -> list[float]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_frames",
            "-show_entries",
            "frame=best_effort_timestamp_time",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    frames = json.loads(result.stdout).get("frames", [])
    return [float(frame["best_effort_timestamp_time"]) for frame in frames]


def _make_vfr_clip(path: Path) -> Path:
    """Red for 0.2s, then green. Uneven frame spacing so CFR indexing is wrong."""
    red = path.with_name("vfr-red.mp4")
    green = path.with_name("vfr-green.mp4")
    _color_clip(red, color="red", duration=0.2, rate=10)
    _color_clip(green, color="0x00AA00", duration=0.8, rate=5)
    listing = path.with_name("vfr.txt")
    listing.write_text(f"file '{red}'\nfile '{green}'\n")
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-vsync",
            "vfr",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ]
    )
    return path


def _tag_rotation(src: Path, dest: Path, rotation: int) -> Path:
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-display_rotation",
            str(rotation),
            "-i",
            str(src),
            "-c",
            "copy",
            str(dest),
        ]
    )
    return dest


def _hdr_clip(path: Path, transfer: str) -> Path:
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x336699:s=160x90:r=10:d=0.6",
            "-c:v",
            "libx265",
            "-pix_fmt",
            "yuv420p10le",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            transfer,
            "-colorspace",
            "bt2020nc",
            # FFmpeg 8 libx265 ignores -color_trc unless x265 also gets transfer=.
            "-x265-params",
            f"log-level=error:colorprim=bt2020:transfer={transfer}:colormatrix=bt2020nc",
            "-an",
            str(path),
        ]
    )
    return path


def _mean_rgb(path: Path) -> tuple[float, float, float]:
    raw = path.with_suffix(".rgb")
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            str(raw),
        ]
    )
    data = raw.read_bytes()
    pixels = len(data) // 3
    r = sum(data[i] for i in range(0, len(data), 3)) / pixels
    g = sum(data[i] for i in range(1, len(data), 3)) / pixels
    b = sum(data[i] for i in range(2, len(data), 3)) / pixels
    return r, g, b


def test_vfr_selects_the_frame_on_screen_at_the_requested_pts(tmp_path: Path) -> None:
    clip = _make_vfr_clip(tmp_path / "vfr.mp4")
    pts = _probe_frame_pts(clip)
    assert pts, "VFR fixture produced no frames"
    # 0.35s is after the red head and inside the green tail. A 10 fps index
    # would still be near the start; the on-screen frame is green.
    frame = extract_reference_frame(
        clip,
        source_id="src-a",
        revision="r1",
        presentation_pts_s=0.35,
        out_dir=tmp_path / "out",
    )
    on_screen = max(t for t in pts if t <= 0.35 + 1e-4)
    assert frame.presentation_pts_s == pytest.approx(on_screen, abs=0.02)
    red, green, _blue = _mean_rgb(Path(frame.image_path))
    assert green > red
    rgb_path = tmp_path / "vfr.rgb"
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            frame.image_path,
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            str(rgb_path),
        ]
    )
    assert frame.pixel_hash == hashlib.sha256(rgb_path.read_bytes()).hexdigest()
    assert len(frame.pixel_hash) == 64
    assert frame.source_id == "src-a"
    assert frame.revision == "r1"


def test_portrait_rotation_samples_upright_pixels(tmp_path: Path) -> None:
    # Marker sits on the LEFT of coded landscape pixels. rotation=-90 is the
    # iPhone portrait case: transpose CW brings the left edge to the top.
    marked = tmp_path / "landscape-marked.mp4"
    _color_clip(
        marked,
        color="black",
        size="320x180",
        duration=0.5,
        extra_vf="drawbox=x=0:y=60:w=40:h=60:color=red:t=fill",
    )
    tagged = _tag_rotation(marked, tmp_path / "portrait-flag.mp4", -90)
    frame = extract_reference_frame(
        tagged,
        source_id="src-rot",
        revision="r1",
        presentation_pts_s=0.1,
        out_dir=tmp_path / "rot",
    )
    assert frame.rotation_degrees == pytest.approx(-90)
    assert frame.height > frame.width
    # Top band of the upright frame holds the marker that was on the left.
    top = tmp_path / "top.png"
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            frame.image_path,
            "-vf",
            "crop=iw:ih/5:0:0",
            str(top),
        ]
    )
    red, green, blue = _mean_rgb(top)
    assert red > green and red > blue


@pytest.mark.parametrize("transfer", ["arib-std-b67", "smpte2084"])
def test_hdr_records_sdr_conversion_metadata(tmp_path: Path, transfer: str) -> None:
    clip = _hdr_clip(tmp_path / f"{transfer}.mp4", transfer)
    frame = extract_reference_frame(
        clip,
        source_id="src-hdr",
        revision="r1",
        presentation_pts_s=0.1,
        out_dir=tmp_path / "hdr",
    )
    assert frame.color_conversion.source_transfer == transfer
    assert frame.color_conversion.applied == "hdr_to_sdr"
    assert frame.pixel_hash
    sdr = extract_reference_frame(
        _color_clip(tmp_path / "sdr.mp4", color="0x336699", duration=0.6),
        source_id="src-sdr",
        revision="r1",
        presentation_pts_s=0.1,
        out_dir=tmp_path / "sdr-out",
    )
    assert sdr.color_conversion.applied == "none"


def test_pre_effect_crop_changes_hash_and_overlays_are_not_sampled(tmp_path: Path) -> None:
    clip = tmp_path / "split.mp4"
    _color_clip(
        clip,
        color="blue",
        size="160x90",
        duration=0.5,
        extra_vf="drawbox=x=80:y=0:w=80:h=90:color=yellow:t=fill",
    )
    full = extract_reference_frame(
        clip,
        source_id="src-crop",
        revision="r1",
        presentation_pts_s=0.1,
        out_dir=tmp_path / "full",
    )
    cropped = extract_reference_frame(
        clip,
        source_id="src-crop",
        revision="r1",
        presentation_pts_s=0.1,
        framing=Framing(x=0.5, y=0.0, width=0.5, height=1.0),
        out_dir=tmp_path / "crop",
    )
    assert cropped.pixel_hash != full.pixel_hash
    assert cropped.framing == Framing(x=0.5, y=0.0, width=0.5, height=1.0)
    red, green, blue = _mean_rgb(Path(cropped.image_path))
    assert red > 150 and green > 150  # yellow half
    # Downstream title/grade/volume are join fields, not extraction inputs.
    again = extract_reference_frame(
        clip,
        source_id="src-crop",
        revision="r1",
        presentation_pts_s=0.1,
        framing=Framing(x=0.5, y=0.0, width=0.5, height=1.0),
        out_dir=tmp_path / "crop2",
        title="THE GELATO RUN",
        color_grade="warm",
        volume=0.2,
    )
    assert again.pixel_hash == cropped.pixel_hash


def test_two_frame_pair_binds_start_then_end(tmp_path: Path) -> None:
    start = _color_clip(tmp_path / "start.mp4", color="red", duration=0.6)
    end = _color_clip(tmp_path / "end.mp4", color="blue", duration=0.6)
    pair = extract_frame_pair(
        start_path=start,
        end_path=end,
        start_source_id="src-start",
        end_source_id="src-end",
        start_revision="r1",
        end_revision="r2",
        start_pts_s=0.5,
        end_pts_s=0.0,
        out_dir=tmp_path / "pair",
        entry="08",
    )
    bound = bind_two_frame_inputs(pair)
    assert list(bound) == ["start_image_url", "end_image_url"]
    assert bound["start_image_url"] == pair.start.image_path
    assert bound["end_image_url"] == pair.end.image_path
    assert pair.start.source_id == "src-start"
    assert pair.end.source_id == "src-end"
    assert pair_order_is_valid(pair, bound)
    swapped = {"start_image_url": bound["end_image_url"], "end_image_url": bound["start_image_url"]}
    assert pair_order_is_valid(pair, swapped) is False
    assert TWO_FRAME_ENTRIES == tuple(f"{i:02d}" for i in range(1, 9))


def test_short_handles_abrupt_motion_titles_and_mixed_aspects(tmp_path: Path) -> None:
    short = _color_clip(tmp_path / "short.mp4", color="gray", duration=0.25, rate=10)
    start = extract_reference_frame(
        short,
        source_id="short",
        revision="r1",
        presentation_pts_s=0.2,
        out_dir=tmp_path / "short-out",
        source_start_s=0.0,
        source_end_s=0.25,
    )
    jump = tmp_path / "jump.mp4"
    _run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=160x90:r=10:d=0.3",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:s=160x90:r=10:d=0.3",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(jump),
        ]
    )
    motion = extract_reference_frame(
        jump,
        source_id="jump",
        revision="r1",
        presentation_pts_s=0.25,
        out_dir=tmp_path / "jump-out",
        source_start_s=0.0,
        source_end_s=0.6,
    )
    titled = tmp_path / "titled.mp4"
    _color_clip(
        titled,
        color="0x335577",
        size="160x90",
        duration=0.6,
        extra_vf="drawbox=x=10:y=4:w=140:h=16:color=white:t=fill",
    )
    title_frame = extract_reference_frame(
        titled,
        source_id="titled",
        revision="r1",
        presentation_pts_s=0.2,
        out_dir=tmp_path / "title-out",
        source_start_s=0.0,
        source_end_s=0.6,
    )
    landscape = extract_reference_frame(
        _color_clip(tmp_path / "land.mp4", color="red", size="160x90", duration=0.6),
        source_id="land",
        revision="r1",
        presentation_pts_s=0.2,
        out_dir=tmp_path / "land-out",
    )
    portrait = extract_reference_frame(
        _color_clip(tmp_path / "port.mp4", color="blue", size="90x160", duration=0.6),
        source_id="port",
        revision="r1",
        presentation_pts_s=0.2,
        out_dir=tmp_path / "port-out",
    )
    risks = inspect_join_risks(
        start=start,
        end=motion,
        start_source_end_s=0.25,
        end_source_start_s=0.0,
        target_aspect=9 / 16,
    )
    assert "short_handle" in risks or "insufficient_footage" in risks
    motion_risks = inspect_join_risks(
        start=motion,
        end=title_frame,
        start_source_end_s=0.6,
        end_source_start_s=0.0,
        target_aspect=16 / 9,
    )
    assert "abrupt_motion" in motion_risks
    assert "overlaid_source_title" in inspect_join_risks(
        start=title_frame,
        end=landscape,
        start_source_end_s=0.6,
        end_source_start_s=0.0,
        target_aspect=16 / 9,
    )
    mixed = inspect_join_risks(
        start=landscape,
        end=portrait,
        start_source_end_s=0.6,
        end_source_start_s=0.0,
        target_aspect=9 / 16,
    )
    assert "unsupported_aspect" in mixed
    bad_crop = inspect_join_risks(
        start=landscape,
        end=landscape,
        start_source_end_s=0.6,
        end_source_start_s=0.0,
        target_aspect=16 / 9,
        end_framing=Framing(x=1.2, y=0.0, width=0.5, height=1.0),
    )
    assert "unsupported_crop" in bad_crop


def test_logs_never_include_signed_urls_or_raw_media(tmp_path: Path) -> None:
    clip = _color_clip(tmp_path / "log.mp4", color="red", duration=0.4)
    with capture_logs() as logs:
        frame = extract_reference_frame(
            clip,
            source_id="src-log",
            revision="r1",
            presentation_pts_s=0.1,
            out_dir=tmp_path / "log-out",
            media_url=SIGNED_URL,
        )
    blob = json.dumps(logs)
    assert "X-Goog-Signature" not in blob
    assert "deadbeef" not in blob
    assert SIGNED_URL not in blob
    raw = Path(frame.image_path).read_bytes()
    assert raw[:8] != b""  # file exists
    assert raw.hex() not in blob
    assert "\\x89PNG" not in blob


@pytest.mark.parametrize("requested", [float("nan"), float("-inf"), -0.1])
def test_invalid_presentation_timestamps_are_rejected(tmp_path: Path, requested: float) -> None:
    clip = _color_clip(tmp_path / "pts.mp4", color="red", duration=0.4)
    with pytest.raises(ReferenceFrameError, match="timestamp"):
        extract_reference_frame(
            clip,
            source_id="src-pts",
            revision="r1",
            presentation_pts_s=requested,
            out_dir=tmp_path / "pts-out",
        )
