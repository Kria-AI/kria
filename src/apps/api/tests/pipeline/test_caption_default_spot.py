"""An unasked caption stays low and centred; a spot the creator chose still decides (KRI-1703).

Replays the face boxes and watermark of two production jobs (ac927419, 326042db): faces cover
the lower frame, so the shared obstacle fit used to walk down its cascade to a top-left anchor
at the 30 px floor, and that one look then drew every caption of the video.
"""

import pytest

from app.pipeline.canvas import PORTRAIT
from app.pipeline.phone_text_style import _READABLE_FLOOR_PX
from app.services import phone_text_styling as styling

# The three face boxes the production jobs sampled, one per stretch of the video.
FACE_BOXES = [
    (0.196, 0.363, 0.808, 0.74),
    (0.214, 0.359, 0.827, 0.736),
    (0.173, 0.353, 0.756, 0.713),
]
CUES = [
    {"text": "Devlet Fenerbahçe'ye bir stat teklif etti", "start_s": 0.0, "end_s": 3.0},
    {"text": "ve karşılığında Kadıköy'ü yani kimliğini istedi", "start_s": 3.0, "end_s": 7.0},
    {"text": "Bu 75.000 kişilik stat Euro 2032 için yapılıyor", "start_s": 7.0, "end_s": 12.0},
]


def _look(*, faces=True, cues=CUES, **policy_fields):
    policy = {
        "version": 1,
        "preferences": {},
        "requested": {},
        "selected_fonts": {"caption": "Inter", "title": "Inter"},
        "selection_roles": ["caption", "title"],
        "selection_calls": 2,
        "_environment_sampled": True,
        "_background_frames": [],
        "_caption_boxes": [],
        "_face_boxes": [
            {"start_s": 20.0 * i, "end_s": 20.0 * (i + 1), "box": box, "kind": "face"}
            for i, box in enumerate(FACE_BOXES)
        ]
        if faces
        else [],
        **policy_fields,
    }
    with styling.phone_text_policy_scope(policy):
        return styling.generation_caption_look(cues, canvas=PORTRAIT)


# No saved spot, or the "bottom" every account starts with: nobody placed the captions.
UNASKED = [
    pytest.param({}, id="no-saved-spot"),
    pytest.param({"preferences": {"caption": {"position": "bottom"}}}, id="saved-bottom"),
    pytest.param({"preferences": {"all_text": {"position": "bottom"}}}, id="all-text-bottom"),
]


@pytest.mark.parametrize("policy", UNASKED)
def test_unasked_captions_over_faces_stay_low_and_centred(policy):
    look = _look(**policy)
    assert look.text_anchor == "center"
    assert look.position_x_frac == pytest.approx(0.5)
    assert 0.72 <= look.position_y_frac <= 0.84
    assert look.text_size_px >= _READABLE_FLOOR_PX


@pytest.mark.parametrize("policy", UNASKED)
def test_unasked_captions_without_obstacles_are_centred_and_low_too(policy):
    look = _look(faces=False, **policy)
    assert look.text_anchor == "center"
    assert look.position_x_frac == pytest.approx(0.5)
    assert 0.72 <= look.position_y_frac <= 0.84
    assert look.text_size_px >= _READABLE_FLOOR_PX


def test_a_short_caption_without_obstacles_keeps_its_normal_size():
    look = _look(
        faces=False,
        cues=[{"text": "Short caption", "start_s": 0.0, "end_s": 3.0}],
        preferences={"caption": {"position": "bottom"}},
    )
    assert look.text_anchor == "center"
    assert look.position_x_frac == pytest.approx(0.5)
    assert look.text_size_px == 78


@pytest.mark.parametrize(
    ("policy", "anchor", "x_max", "y_max"),
    [
        pytest.param({"caption_ask": {"position": "top_left"}}, "left", 0.2, 0.3, id="asked"),
        pytest.param(
            {"preferences": {"caption": {"position": "top_left"}}},
            "left",
            0.2,
            0.3,
            id="saved-account-spot",
        ),
        pytest.param(
            {"requested": {"caption": {"position": "top_left"}}},
            "left",
            0.2,
            0.3,
            id="named-this-turn",
        ),
    ],
)
def test_a_spot_the_creator_chose_still_decides_the_placement(policy, anchor, x_max, y_max):
    look = _look(**policy)
    assert look.text_anchor == anchor
    assert look.position_x_frac <= x_max
    assert look.position_y_frac <= y_max
