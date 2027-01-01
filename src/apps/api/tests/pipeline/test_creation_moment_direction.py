"""Moment selection in both native creation planners."""

import pytest

from app.pipeline.best_parts import select_best_parts
from app.pipeline.unified_montage import UnifiedClip, _window_start_s

pytestmark = pytest.mark.journey("kri-625-moment-quality")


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
