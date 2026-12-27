"""Drawing a boundary picture, ranking a pair and looking at a finished take, on drawn frames
(KRI-1830). The numbered failure list is in ``tests/kria/test_transitions_postgres.py``."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from app.pipeline import boundary_pictures as pictures
from app.pipeline import transition_frames
from tests.fixtures import transition_clips as clips

CANVAS = [1080, 1920]
SIZE = (720, 1280)


def corners() -> np.ndarray:
    """1080x1920 with a different colour in each quarter."""
    frame = np.zeros((1920, 1080, 3), np.uint8)
    frame[:960, :540], frame[:960, 540:] = (200, 0, 0), (0, 200, 0)
    frame[960:, :540], frame[960:, 540:] = (0, 0, 200), (200, 200, 0)
    return frame


def draw(source: np.ndarray, **look: object) -> np.ndarray:
    return pictures.draw(source, {"canvas": CANVAS, **look}, SIZE)


# ── 1: the picture the video shows ──────────────────────────────────────────────


def test_1_a_plain_clip_covers_the_canvas():
    shown = draw(corners())
    assert [tuple(shown[y, x]) for y, x in ((5, 5), (5, 715), (1275, 5), (1275, 715))] == [
        (200, 0, 0),
        (0, 200, 0),
        (0, 0, 200),
        (200, 200, 0),
    ]


def test_1_the_crop_is_cut_out_first_and_then_covers():
    shown = draw(corners(), source_crop={"x": 0.5, "y": 0.0, "width": 0.5, "height": 0.5})
    assert (shown == (0, 200, 0)).all()


def test_1_a_wide_clip_is_cut_at_its_sides():
    wide = np.zeros((1080, 1920, 3), np.uint8)
    wide[:, 960 - 304 : 960 + 304] = 255
    assert (draw(wide) == 255).all()


def test_1_scale_position_and_turn_are_the_phones():
    """`AVPlayerPreviewComposer.transform`: cover, scale, turn clockwise, then move right and
    down in canvas pixels, over black."""
    half = draw(corners(), transform={"scale": 0.5})
    assert tuple(half[10, 10]) == (0, 0, 0) and tuple(half[330, 190]) == (200, 0, 0)
    moved = draw(corners(), transform={"scale": 0.5, "position_x": 270, "position_y": 480})
    assert tuple(moved[330, 190]) == (0, 0, 0) and tuple(moved[1270, 710]) == (200, 200, 0)
    turned = draw(corners(), transform={"scale": 0.5, "rotation_degrees": 90})
    # Clockwise: the red top left quarter goes to the top right.
    assert tuple(turned[600, 400]) == (200, 0, 0) and tuple(turned[600, 320]) == (0, 0, 200)


def test_1_the_dim_and_the_coloured_backdrop_are_in_the_picture():
    look = {"transform": {"scale": 0.5}, "backdrop": {"kind": "color", "color": "#6496C8"}}
    shown = draw(corners(), **look, dim=0.5)
    assert tuple(shown[5, 5]) == (50, 75, 100) and tuple(shown[330, 190]) == (100, 0, 0)


@pytest.mark.parametrize(
    "look",
    [
        {"look": "golden_hour"},
        {"still_layout": "supporting_card"},
        {"backdrop": {"kind": "blur"}},
        {"backdrop": {"kind": "media", "asset_id": "x"}},
    ],
)
def test_1_a_look_that_is_not_rebuilt_exactly_is_refused(look):
    with pytest.raises(pictures.PictureUnsupported):
        draw(corners(), **look)


def test_1_the_bars_of_an_analysis_copy_are_not_part_of_the_clip():
    """The phone fits a 4:3 clip into 640x360 with black at both sides."""
    copy = np.zeros((360, 640, 3), np.uint8)
    copy[:, 80:560] = 180
    inside = pictures.without_proxy_bars(copy, (4000, 3000))
    assert inside.shape == (360, 480, 3) and (inside == 180).all()
    assert pictures.without_proxy_bars(copy, (3840, 2160)).shape == copy.shape


def test_1_the_frame_is_the_one_on_screen_at_that_second(tmp_path):
    path = tmp_path / "clip.mp4"
    greys = [np.full((64, 64, 3), 10 + n * 8, np.uint8) for n in range(24)]
    path.write_bytes(clips.encode(greys, 24, crf=1))
    late, early = pictures.read_frames(path, [10 / 24 + 0.03, 3 / 24])
    assert abs(int(late.mean()) - 90) <= 2 and abs(int(early.mean()) - 34) <= 2


# ── 3: which pairs connect ──────────────────────────────────────────────────────


def pair(a: str, b: str, step: tuple[float, float] = (2, 2)) -> transition_frames.Connection:
    shown = [clips.scene(kind, clips.PORTRAIT, moved) for kind, moved in ((a, 0), (b, 0))]
    earlier = clips.scene(a, clips.PORTRAIT, -step[0])
    later = clips.scene(b, clips.PORTRAIT, step[1])
    return transition_frames.connection(*shown, earlier, later)


def test_3_a_shared_round_shape_connects_and_unrelated_shots_do_not():
    alike, apart = pair("sun", "lamp"), pair("fence", "grass")
    assert alike.connects and not apart.connects
    assert alike.score > apart.score


def test_3_shots_that_move_against_each_other_rank_lower():
    together, against = pair("sun", "lamp", (6, 6)), pair("sun", "lamp", (6, -6))
    assert together.motion > 0.8 and against.motion < 0.3
    assert together.score > against.score


def test_3_two_black_pictures_have_nothing_to_travel_through():
    black = np.zeros((640, 360, 3), np.uint8)
    assert not transition_frames.connection(black, black, black, black).connects


# ── 5: a finished take ──────────────────────────────────────────────────────────


@pytest.fixture
def shots(tmp_path):
    kept = [clips.scene(kind, (720, 1280)) for kind in ("sun", "grass")]
    for side, picture in zip(("start", "end"), kept, strict=True):
        Image.fromarray(picture).save(tmp_path / f"{side}.png")
    return kept


def inspect(tmp_path, clip: bytes, sides: tuple[str, str] = ("start", "end")) -> dict:
    path = tmp_path / "take.mp4"
    path.write_bytes(clip)
    start, end = (tmp_path / f"{side}.png" for side in sides)
    return transition_frames.inspect_take(path, path, start, end)


@pytest.mark.parametrize("made", [clips.smooth, clips.fast])
def test_5_one_move_from_picture_to_picture_passes(tmp_path, shots, made):
    found = inspect(tmp_path, made(*shots))
    assert found["failed"] is None, found
    assert {found["checks"][name]["status"] for name in ("ends", "jump", "hold")} == {"passed"}


@pytest.mark.parametrize(
    ("made", "failed"), [(clips.arch, "jump"), (clips.clock, "jump"), (clips.hold, "hold")]
)
def test_5_the_arch_the_clock_and_a_long_hold_are_never_seamless(tmp_path, shots, made, failed):
    found = inspect(tmp_path, made(*shots))
    assert (found["verdict"], found["failed"]) == ("failed", failed), found
    # The pictures at both ends are right, so looking at those alone would accept it.
    assert found["checks"]["ends"]["status"] == "passed"


def test_5_swapped_pictures_are_caught(tmp_path, shots):
    found = inspect(tmp_path, clips.smooth(*shots), ("end", "start"))
    assert found["failed"] == "ends"


def test_5_new_writing_is_caught_and_an_unread_take_is_not_called_clean(
    tmp_path, shots, monkeypatch
):
    monkeypatch.setattr(transition_frames.shutil, "which", lambda _name: None)
    found = inspect(tmp_path, clips.smooth(*shots))
    assert found["checks"]["words"] == {"status": "unverified", "reason": "ocr_unavailable"}
    assert (found["verdict"], found["failed"]) == ("unverified", None)

    monkeypatch.setattr(transition_frames.shutil, "which", lambda _name: "tesseract")
    source = [clips.scene("sun", (360, 640)), clips.scene("grass", (360, 640))]
    monkeypatch.setattr(
        transition_frames, "_words", lambda f: {"lisboa"} if f.shape == source[0].shape else set()
    )
    assert inspect(tmp_path, clips.smooth(*shots))["failed"] == "words"
