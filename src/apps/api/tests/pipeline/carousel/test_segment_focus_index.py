"""Real focus-mode renders, collected separately for file-based CI workers."""

from __future__ import annotations

import pytest

pytest.importorskip("skia")

from app.pipeline.carousel.choreography import FocusMoment
from app.pipeline.carousel.segment import CarouselMomentSpec, render_carousel_moment
from tests.pipeline.carousel.test_segment import pytestmark as pytestmark
from tests.pipeline.carousel.test_segment import two_clips as two_clips


@pytest.mark.timeout(180)
def test_render_carousel_moment_focus_mode_clamps_out_of_range_card_index(tmp_path, two_clips):
    """A focus_moments entry naming a card beyond the (2-clip) pool must be
    clamped into range rather than crashing — 2 clips means valid indices
    are {0, 1}."""
    a, b = two_clips
    spec = CarouselMomentSpec(
        effect="scale_sweep",
        clip_paths=(a, b),
        mode="focus",
        focus_moments=(FocusMoment(card_index=99, hold_s=0.2, zoom_s=0.2),),
        seed=0,
    )

    result = render_carousel_moment(spec, str(tmp_path))

    assert result is not None
