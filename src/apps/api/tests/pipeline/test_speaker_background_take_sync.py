"""KRI-1752: a take-synced background movie laid over the cut timeline.

The failure list is `docs/reviews/kri-1752-background-pause-failure-modes.md` (rules 1-14, 27).
"""

from __future__ import annotations

import random

import pytest
from pydantic import ValidationError

from app.config import settings
from app.pipeline.phone_subtitled_lanes import (
    PhoneSubtitledLanes,
    SubtitledBackground,
    SubtitledBackgroundWindow,
    lay_take_synced_spans,
    remap_lanes_for_cut,
    strip_unsupported_background,
)
from app.pipeline.silence_cut import CutPlan, Removal
from app.services.client_protocol import clear_request_context


def _rows(layout):
    return [
        (round(s.start_s, 3), round(s.end_s, 3), round(s.source_start_s, 3)) for s in layout.spans
    ]


def _assert_playable(layout, *, media_s: float, budget: int = 40) -> None:
    assert len(layout.spans) <= budget
    for span in layout.spans:
        assert span.end_s - span.start_s >= 0.5
        assert 0 <= span.source_start_s < media_s
        assert span.source_start_s + (span.end_s - span.start_s) <= media_s + 1e-9
    for earlier, later in zip(layout.spans, layout.spans[1:], strict=False):
        assert later.start_s >= earlier.end_s


def test_each_kept_stretch_plays_the_movie_at_the_same_take_time():
    layout = lay_take_synced_spans([(2.0, 5.0), (7.0, 12.0)], media_s=12.0)

    assert _rows(layout) == [(0.0, 3.0, 2.0), (3.0, 8.0, 7.0)]
    assert layout.max_drift_s == 0.0 and layout.skipped is None


def test_a_stretch_under_half_a_second_joins_the_longer_neighbour_and_says_the_drift():
    layout = lay_take_synced_spans([(0.0, 4.0), (5.0, 5.3), (6.0, 8.0)], media_s=8.0)

    assert _rows(layout) == [(0.0, 4.3, 0.0), (4.3, 6.3, 6.0)]
    assert layout.max_drift_s == pytest.approx(1.0)


def test_a_short_first_stretch_takes_the_alignment_of_the_one_after_it():
    layout = lay_take_synced_spans([(1.0, 1.2), (3.0, 8.0)], media_s=8.0)

    assert _rows(layout) == [(0.0, 5.2, 2.8)]
    assert layout.max_drift_s == pytest.approx(1.8)


def test_over_the_window_cap_the_smallest_jumps_merge_first():
    keep, cursor, big_boundaries, kept_s = [], 0.0, [], 0.0
    for index in range(60):
        keep.append((cursor, cursor + 0.6))
        kept_s += 0.6
        big = index % 6 == 5
        if big and index < 59:
            big_boundaries.append(round(kept_s, 3))
        cursor += 0.6 + (2.0 if big else 0.05)

    layout = lay_take_synced_spans(keep, media_s=cursor)

    _assert_playable(layout, media_s=cursor)
    assert len(layout.spans) == 40
    starts = {round(s.start_s, 3) for s in layout.spans}
    assert set(big_boundaries) <= starts, "a two-second jump merged before a 50 ms one"
    assert 0 < layout.max_drift_s < 1.0


def test_authored_windows_keep_their_time_and_the_movie_fills_around_them():
    layout = lay_take_synced_spans([(0.0, 4.0), (6.0, 12.0)], media_s=12.0, occupied=[(2.0, 5.0)])

    assert _rows(layout) == [(0.0, 2.0, 0.0), (5.0, 10.0, 7.0)]


def test_a_gap_under_half_a_second_between_authored_windows_is_left_to_the_fill():
    layout = lay_take_synced_spans([(0.0, 10.0)], media_s=10.0, occupied=[(2.0, 5.0), (5.3, 7.0)])

    assert _rows(layout) == [(0.0, 2.0, 0.0), (7.0, 10.0, 7.0)]


@pytest.mark.parametrize(
    ("media_s", "budget", "reason"),
    [
        (10.0, 0, "no_window_budget"),
        (8.9, 40, "media_shorter_than_take"),
        (None, 40, "media_duration_unknown"),
    ],
)
def test_what_cannot_be_laid_says_why_and_lays_nothing(media_s, budget, reason):
    layout = lay_take_synced_spans([(0.0, 4.0), (6.0, 10.0)], media_s=media_s, budget=budget)

    assert layout.spans == () and layout.skipped == reason


def test_a_movie_a_few_frames_short_never_makes_a_window_run_past_its_end():
    layout = lay_take_synced_spans([(0.0, 2.0), (4.0, 10.0)], media_s=9.9)

    _assert_playable(layout, media_s=9.9)
    assert _rows(layout) == [(0.0, 2.0, 0.0), (2.0, 8.0, 3.9)]


def test_random_cuts_always_give_windows_the_compiler_and_engine_accept():
    rng = random.Random(1752)
    for _ in range(300):
        keep, cursor = [], rng.choice([0.0, rng.uniform(0, 2)])
        for _segment in range(rng.randint(1, 90)):
            length = rng.uniform(0.05, 3.0)
            keep.append((cursor, cursor + length))
            cursor += length + rng.uniform(0.01, 3.0)
        total = sum(end - start for start, end in keep)

        layout = lay_take_synced_spans(keep, media_s=cursor)

        _assert_playable(layout, media_s=cursor)
        if total >= 0.5:
            # With no authored windows the whole cut timeline is covered, edge to edge.
            assert layout.spans[0].start_s == 0.0
            assert layout.spans[-1].end_s == pytest.approx(total)
            for earlier, later in zip(layout.spans, layout.spans[1:], strict=False):
                assert later.start_s == earlier.end_s


# ------------------------------------------------------------------ the lane


def _background(**changes) -> SubtitledBackground:
    return SubtitledBackground(
        **{"media_id": "movie", "gcs_path": "pool/movie.mp4", "generation": "1", "kind": "video"}
        | changes
    )


def _window(media_id: str, start: float, end: float, source: float = 0.0):
    return SubtitledBackgroundWindow(
        media_id=media_id,
        gcs_path=f"pool/{media_id}.mp4",
        generation="1",
        kind="video",
        source_start_s=source,
        start_s=start,
        end_s=end,
    )


CUT = CutPlan(
    keep_segments=[(1.0, 4.0), (6.0, 12.0)],
    removed=[Removal(0.0, 1.0, "silence"), Removal(4.0, 6.0, "silence")],
    time_saved_s=3.0,
)


def _remap(background, *, media_s=12.0, plan=CUT):
    lanes, dropped = remap_lanes_for_cut(
        PhoneSubtitledLanes(background=background), plan, background_media_s=media_s
    )
    return lanes.background, dropped


def _windows(background):
    return [
        (w.media_id, round(w.start_s, 3), round(w.end_s, 3), round(w.source_start_s, 3))
        for w in background.windows
    ]


def test_the_mark_is_absent_from_every_dump_unless_set():
    assert "take_synced" not in _background().model_dump(mode="json")
    assert _background(take_synced=True).model_dump(mode="json")["take_synced"] is True


@pytest.mark.parametrize(
    "changes", [{"kind": "image"}, {"source_start_s": 1.0}], ids=["photo", "offset"]
)
def test_only_a_video_from_zero_can_be_take_synced(changes):
    with pytest.raises(ValidationError):
        _background(take_synced=True, **changes)


def test_a_cut_turns_the_marked_fill_into_one_window_per_kept_stretch():
    background, dropped = _remap(_background(take_synced=True))

    assert _windows(background) == [("movie", 0.0, 3.0, 1.0), ("movie", 3.0, 9.0, 6.0)]
    assert dropped == frozenset()
    assert background.shown_windows == (), "its own stretches are not a changing background"
    SubtitledBackground.model_validate(background.model_dump(mode="json"))


def test_an_authored_window_wins_and_the_movie_fills_around_it():
    background, _ = _remap(_background(take_synced=True, windows=(_window("other", 2.0, 3.5),)))

    assert _windows(background) == [
        ("movie", 0.0, 1.0, 1.0),
        ("other", 1.0, 2.5, 0.0),
        ("movie", 2.5, 3.0, 3.5),
        ("movie", 3.0, 9.0, 6.0),
    ]
    assert background.shown_windows == background.windows


def test_an_unmarked_fill_is_left_alone_by_a_cut():
    plain = _background()

    assert _remap(plain)[0] == plain


def test_nothing_cut_means_nothing_laid():
    marked = _background(take_synced=True)
    plan = CutPlan(keep_segments=[(0.0, 12.0)], removed=[], time_saved_s=0.0)

    assert _remap(marked, plan=plan)[0] == marked


def test_a_movie_far_shorter_than_the_take_keeps_looping_as_before():
    background, _ = _remap(_background(take_synced=True), media_s=5.0)

    assert background == _background()


@pytest.mark.parametrize("closed", ["pause_flag", "windows_token"])
def test_a_closed_gate_takes_the_mark_off(monkeypatch, closed):
    clear_request_context()
    monkeypatch.setattr(settings, "speaker_background_enabled", True)
    monkeypatch.setattr(settings, "speaker_background_pause_enabled", closed != "pause_flag")
    features = ["speakerBackground"]
    if closed != "windows_token":
        features.append("speakerBackgroundWindows")
    monkeypatch.setattr(settings, "phone_render_verified_features", features)

    lanes = strip_unsupported_background(
        PhoneSubtitledLanes(background=_background(take_synced=True))
    )

    assert lanes.background == _background()
