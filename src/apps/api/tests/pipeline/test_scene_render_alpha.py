"""The see-through scene file stores full-strength colour, whatever ffmpeg is installed."""

import shutil
import subprocess

import pytest

from app.pipeline import scene_render


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_a_half_faded_drawing_keeps_its_colour(tmp_path):
    width, height = scene_render.CANVAS_W, scene_render.CANVAS_H
    out = tmp_path / "fade.mp4"
    # CanvasKit's premultiplied pixels for #F4EFE6 at half strength, over the whole frame.
    subprocess.run(
        scene_render._encode_command(width, height, str(out), transparent=True),
        input=bytes((122, 120, 115, 128)) * (width * height),
        check=True,
        capture_output=True,
    )

    def centre(track: int) -> list[int]:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(out), "-map", f"0:v:{track}", "-vf"]
            + ["crop=2:2,scale=in_color_matrix=bt709:in_range=tv,format=rgb24"]
            + ["-frames:v", "1", "-f", "rawvideo", "-"],
            check=True,
            capture_output=True,
        ).stdout
        return list(raw[:3])

    assert centre(0) == pytest.approx([244, 239, 230], abs=6)
    assert centre(1) == pytest.approx([128, 128, 128], abs=6)


@pytest.mark.parametrize("known", [True, False])
def test_the_alpha_mark_is_only_used_where_ffmpeg_knows_it(monkeypatch, known):
    monkeypatch.setattr(scene_render, "_names_alpha_mode", lambda: known)
    command = scene_render._encode_command(1080, 1920, "out.mp4", transparent=True)
    assert any("alpha_mode" in part for part in command) is known
