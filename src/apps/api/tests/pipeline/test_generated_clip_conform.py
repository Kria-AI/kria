"""A take of 73 frames at 24 fps fills a slot of 90 at 30 fps, first picture to last (KRI-1828)."""

import io
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat

from app.pipeline.canvas import LANDSCAPE, PORTRAIT
from app.pipeline.generated_clip import make_phone_copy
from tests.fixtures.fake_fal import fake_two_frame_clip

FIRST, LAST = (200, 40, 40), (40, 60, 200)


def picture(color: tuple[int, int, int]) -> bytes:
    kept = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(kept, "PNG")
    return kept.getvalue()


def probe(path: Path) -> dict:
    done = subprocess.run(
        [
            *("ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0"),
            *("-show_entries", "stream=width,height,r_frame_rate,nb_read_frames"),
            *("-of", "json", str(path)),
        ],
        check=True,
        capture_output=True,
    )
    return json.loads(done.stdout)["streams"][0]


def frame(path: Path, index: int) -> Image.Image:
    done = subprocess.run(
        [
            *("ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{index})"),
            *("-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"),
        ],
        check=True,
        capture_output=True,
    )
    return Image.open(io.BytesIO(done.stdout)).convert("RGB")


def off(shown: Image.Image, color: tuple[int, int, int]) -> float:
    plain = Image.new("RGB", shown.size, color)
    return max(ImageStat.Stat(ImageChops.difference(shown, plain)).mean)


@pytest.mark.parametrize(
    ("canvas", "taken"),
    [(PORTRAIT, (720, 1280)), (LANDSCAPE, (1280, 720))],
    ids=["portrait", "landscape"],
)
def test_a_take_fills_the_slot_from_its_first_picture_to_its_last(tmp_path, canvas, taken):
    source, copy = tmp_path / "take.mp4", tmp_path / "copy.mp4"
    source.write_bytes(fake_two_frame_clip(picture(FIRST), picture(LAST), 3, taken))
    came = probe(source)
    assert (came["nb_read_frames"], came["r_frame_rate"]) == ("73", "24/1")

    make_phone_copy(source, copy, canvas, frames=90)

    made = probe(copy)
    assert (made["nb_read_frames"], made["r_frame_rate"]) == ("90", "30/1")
    assert (made["width"], made["height"]) == (canvas.width, canvas.height)
    assert off(frame(copy, 0), FIRST) < 4
    assert off(frame(copy, 89), LAST) < 4
    # The middle of the take is the middle of the slot, so nothing was cut off or held.
    middle = tuple((a + b) // 2 for a, b in zip(FIRST, LAST, strict=True))
    assert off(frame(copy, 45), middle) < 6
    assert off(frame(copy, 80), LAST) > 8


def test_without_a_slot_the_copy_is_made_as_before(tmp_path):
    source, copy = tmp_path / "take.mp4", tmp_path / "copy.mp4"
    source.write_bytes(fake_two_frame_clip(picture(FIRST), picture(LAST), 3, (720, 1280)))
    make_phone_copy(source, copy)
    assert probe(copy)["nb_read_frames"] in {"91", "92"}
