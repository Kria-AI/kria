"""Initial phone writers, with the same sampled proxy format as the generation job."""

import pytest

from app.pipeline.best_parts import select_best_parts
from app.pipeline.phone_text_background import HEIGHT, WIDTH
from app.pipeline.unified_montage import UnifiedClip, _window_start_s
from app.services.phone_text_styling import generation_style_rows, phone_text_generation


@phone_text_generation
def generate(job_id, snapshot, rows):
    first = generation_style_rows(rows)
    assert generation_style_rows(first) == first
    return first


def create(rows, *, top=True, requested=None, faces=()):
    # A busy, high contrast field and a clean, light area, reversed in the other shot.
    field = bytes([0, 255] * (WIDTH * HEIGHT // 4))
    sky = bytes([232] * len(field))
    return generate(
        "offline",
        {
            "phone_text_style": {
                "version": 1,
                "_environment_sampled": True,
                "selection_calls": 2,
                "_face_boxes": list(faces),
                "requested": requested or {},
                "_background_frames": [
                    {"pixels": sky + field if top else field + sky, "start_s": 0, "end_s": 4}
                ],
            }
        },
        rows,
    )


def line(key="guided-title"):
    return dict(
        id=key,
        text="Porto",
        role="generative_intro",
        start_s=0,
        end_s=2,
        position="custom",
        x_frac=0.5,
        y_frac=0.5,
        font_family="Inter",
        size_px=104,
        max_width_frac=0.8,
        alignment="center",
        color="#FFFFFF",
        effect="static",
    )


@pytest.mark.journey("kri-648-phone-text")
def test_opening_follows_footage_while_protecting_faces_and_copy():
    source = line()
    (top,) = create([source])
    (bottom,) = create([source], top=False)
    assert top["y_frac"] < 0.3 and bottom["y_frac"] > 0.6
    assert top["color"] == bottom["color"] == "#000000"
    assert top["size_px"] <= 92
    assert source["size_px"] == 104
    assert top["text"] == bottom["text"] == source["text"]
    (covered,) = create([source], faces=[{"box": (0, 0, 1, 0.48), "start_s": 0, "end_s": 4}])
    assert covered["y_frac"] > 0.5


@pytest.mark.journey("kri-648-phone-text")
def test_intent_beats_automatic_layout_and_empty_stays_empty():
    assert create([]) == []
    (fixed,) = create(
        [line()], requested={"title": {"position": "bottom_left", "font_family": "Inter"}}
    )
    assert fixed["y_frac"] > 0.6 and fixed["font_family"] == "Inter"
    for key in ("caption-1", "lyric-1", "pinned-1"):
        assert create([line(key)])[0]["y_frac"] == create([line(key)], top=False)[0]["y_frac"]


@pytest.mark.journey("kri-625-moment-quality")
@pytest.mark.parametrize("energy,expected", [(10, 4), (100, 0)])
def test_clean_action_wins_over_covered_lens_unless_creator_named_the_line(energy, expected):
    clip = UnifiedClip(
        "a",
        "a.mp4",
        "1",
        8,
        analysis={
            "best_moments": [
                dict(start_s=0, end_s=2, energy=energy),
                dict(start_s=4, end_s=6, energy=8),
            ],
            "unusable_spans": [dict(start_s=0, end_s=2, reason="covered lens")],
        },
    )
    assert select_best_parts([clip]).parts[0].source_start_s == expected
    assert _window_start_s(clip, 2) == expected
