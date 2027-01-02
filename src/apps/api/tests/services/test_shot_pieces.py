"""How a long shot is cut into parts (row N1 of docs/pipelines/visual-asks.md)."""

from __future__ import annotations

import random

import pytest

from app.services.shot_pieces import FADE_FRAMES, FPS, pieces, sent_frames


@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("longest_s", [5, 10, 15])
def test_the_parts_cover_any_shot_once_and_each_can_be_bought(longest_s, exact):
    chance = random.Random(longest_s)
    for _ in range(3000):
        length_s = chance.uniform(0.1, 1800 if chance.random() < 0.1 else 120)
        cuts = [chance.uniform(0, length_s) for _ in range(chance.randint(0, 30))]
        found = pieces(length_s, cuts, longest_s=longest_s, exact=exact)
        assert found[0].start == 0
        assert found[-1].start + found[-1].frames == int(length_s * FPS + 1e-6)
        for before, after in zip(found, found[1:], strict=False):
            assert after.start == before.start + before.frames - FADE_FRAMES
            assert after.frames > 2 * FADE_FRAMES
        for piece in found:
            assert 2 <= piece.seconds <= longest_s and piece.seconds * FPS >= piece.frames - 1e-6


def test_a_seam_falls_on_the_last_pause_a_part_can_reach():
    assert [piece.start_s for piece in pieces(40, [3, 9, 13.2, 20, 26.5, 31])] == [0, 13.2, 26.5]


def test_a_shot_that_fits_one_request_is_one_part():
    [piece] = pieces(15.0, [7.0])
    assert piece.as_json() == [0, 450, 15]


@pytest.mark.parametrize(
    "shown, sent",
    [(20, 49), (60, 49), (62, 53), (75, 61), (120, 97), (146, 117), (147, 120), (150, 120)],
)
def test_n11_sent_frames_are_answered_in_full_and_keep_the_notice(shown, sent):
    assert sent_frames(shown) == sent
