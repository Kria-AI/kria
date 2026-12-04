"""Mirrored caption guides on the server (KRI-1703).

The iPhone app draws a left-aligned caption with its LEFT edge at x 0.22, a right-aligned one
with its RIGHT edge at x 0.78, a centred one at 0.5, and wraps side captions at most 0.56 wide.
Every place the server writes or defaults a CAPTION's horizontal anchor must say the same, or the
preview and the export disagree. Titles, labels and pins keep their own anchors.
"""

import pytest

from app.agents._schemas.text_element import TextElement
from app.kria.caption_look_ask import _zone
from app.pipeline.canvas import PORTRAIT
from app.pipeline.phone_captions import caption_look_from_variant
from app.pipeline.phone_text_style import _place
from app.services import phone_text_styling as styling

LEFT_X, CENTER_X, RIGHT_X, SIDE_WIDTH = 0.22, 0.5, 0.78, 0.56

CUES = [
    {"text": "two words", "start_s": 0.0, "end_s": 2.0},
    {
        "text": "a much longer caption that has to wrap onto more lines",
        "start_s": 2.0,
        "end_s": 6.0,
    },
]


def _variant(alignment, **style):
    return {"caption_editor_style": {"alignment": alignment, **style}}


def test_the_variant_default_left_edge_is_the_left_guide():
    look = caption_look_from_variant(_variant("left"))
    assert (look.text_anchor, look.position_x_frac) == ("left", pytest.approx(LEFT_X))


def test_the_variant_default_right_edge_is_the_right_guide():
    look = caption_look_from_variant(_variant("right"))
    assert (look.text_anchor, look.position_x_frac) == ("right", pytest.approx(RIGHT_X))


def test_the_variant_default_centre_stays_on_the_frame_centre():
    look = caption_look_from_variant(_variant("center"))
    assert look.position_x_frac == pytest.approx(CENTER_X)


@pytest.mark.parametrize("alignment", ["left", "right"])
@pytest.mark.parametrize("stored", [None, 0.9, 1.0])
def test_a_side_caption_never_wraps_wider_than_the_side_width(alignment, stored):
    style = {} if stored is None else {"max_width_frac": stored}
    look = caption_look_from_variant(_variant(alignment, **style))
    assert look.max_width_frac == pytest.approx(SIDE_WIDTH)


def test_a_narrower_stored_side_width_is_kept():
    look = caption_look_from_variant(_variant("left", max_width_frac=0.5))
    assert look.max_width_frac == pytest.approx(0.5)


def test_a_centred_caption_keeps_its_own_width():
    assert caption_look_from_variant(_variant("center")).max_width_frac is None
    assert caption_look_from_variant(
        _variant("center", max_width_frac=0.9)
    ).max_width_frac == pytest.approx(0.9)


@pytest.mark.parametrize("alignment", ["left", "right", "center"])
def test_a_stored_x_and_line_overrides_are_never_rewritten(alignment):
    overrides = {"cue-1": {"position_x_frac": 0.31, "position_y_frac": 0.4}}
    look = caption_look_from_variant(
        _variant(alignment, position_x_frac=0.31, line_overrides=overrides)
    )
    assert look.position_x_frac == pytest.approx(0.31)
    assert look.line_overrides == overrides


def _policy(**fields):
    return {
        "version": 1,
        "preferences": {},
        "requested": {},
        "selected_fonts": {"caption": "Inter", "title": "Inter"},
        "selection_roles": ["caption", "title"],
        "selection_calls": 2,
        "_environment_sampled": True,
        "_background_frames": [],
        "_caption_boxes": [],
        "_face_boxes": [],
        **fields,
    }


def _generated(cues=CUES, **fields):
    with styling.phone_text_policy_scope(_policy(**fields)):
        return styling.generation_caption_look(cues, canvas=PORTRAIT)


ASKED_SPOTS = [
    pytest.param({"caption_ask": {"position": "top_left"}}, id="asked"),
    pytest.param({"preferences": {"caption": {"position": "top_left"}}}, id="saved-account-spot"),
    pytest.param({"requested": {"caption": {"position": "top_left"}}}, id="named-this-turn"),
]


@pytest.mark.parametrize("policy", ASKED_SPOTS)
@pytest.mark.parametrize("cues", [CUES, []], ids=["with-cues", "no-cues"])
def test_an_asked_left_spot_pins_the_left_edge_to_the_left_guide(policy, cues):
    look = _generated(cues, **policy)
    assert look.text_anchor == "left"
    assert look.position_x_frac == pytest.approx(LEFT_X)
    assert look.max_width_frac <= SIDE_WIDTH + 1e-9


@pytest.mark.parametrize("position", ["top_right", "bottom_right"])
@pytest.mark.parametrize("cues", [CUES, []], ids=["with-cues", "no-cues"])
def test_an_asked_right_spot_pins_the_right_edge_to_the_right_guide(position, cues):
    look = _generated(cues, caption_ask={"position": position})
    assert look.text_anchor == "right"
    assert look.position_x_frac == pytest.approx(RIGHT_X)
    assert look.max_width_frac <= SIDE_WIDTH + 1e-9


@pytest.mark.parametrize("position", ["top", "middle", "bottom"])
def test_an_asked_centre_spot_stays_on_the_frame_centre(position):
    look = _generated(caption_ask={"position": position})
    assert look.text_anchor == "center"
    assert look.position_x_frac == pytest.approx(CENTER_X)


def test_the_asked_spot_zones_follow_the_guides():
    assert _zone("top_left")[0] == pytest.approx(LEFT_X)
    assert _zone("top_left")[2] == pytest.approx(LEFT_X + SIDE_WIDTH)
    assert _zone("bottom_right")[2] == pytest.approx(RIGHT_X)
    assert _zone("bottom_right")[0] == pytest.approx(RIGHT_X - SIDE_WIDTH)
    assert (_zone("top")[0], _zone("top")[2]) == (pytest.approx(0.16), pytest.approx(0.84))


# The shared fit slides a corner row in by the animation sweep, so the anchor is a band rather
# than a point: 0.06 and 0.82 before the slide, never the caption guides 0.22 / 0.78.
@pytest.mark.parametrize("role", ["title", "label", "pinned"])
@pytest.mark.parametrize(
    ("position", "alignment", "x_low", "x_high"),
    [("top_left", "left", 0.05, 0.12), ("top_right", "right", 0.74, 0.82)],
)
def test_titles_labels_and_pins_keep_the_shared_corner_anchors(
    role, position, alignment, x_low, x_high
):
    row = TextElement(
        id=f"{role}-0",
        text="Hello there",
        start_s=0.0,
        end_s=3.0,
        font_family="Inter",
        size_px=60,
        max_width_frac=0.68,
    ).model_dump(mode="json", exclude_none=True)
    placed = _place(
        row,
        role=role,
        wanted={"position": position},
        obstacles=[],
        canvas=PORTRAIT,
        position_fixed=True,
    )
    assert placed["alignment"] == alignment
    assert x_low <= placed["x_frac"] <= x_high
