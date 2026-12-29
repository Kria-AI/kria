"""KRI-1947: a lip-sync Save is not refused because the Editor rounds clip lengths to whole frames.

The plan cuts on milliseconds. The Editor's clock is 1/30 s, so a cut at 3.616 s sits at 3.6 s
after any Save. A take that plays from its very first frame then needs 16 ms of footage from
before it was filmed. The numbers below are the refused video's (job 50b152ff, Dec 28, 2026).

Through the real routes on real Postgres. The failure modes are numbered as in
``docs/reviews/kri-1947-lipsync-frame-rounding.md``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from app.config import settings
from app.database import sync_session
from app.models import Job
from app.pipeline.lipsync_montage import lipsync_sync_error_s
from app.services.device_render import device_status
from tests.kria import effect_group_chain as phone
from tests.kria import test_guided_own_song_save_postgres as own
from tests.kria import test_kri1921_lipsync_trim_save_postgres as trim
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()

FRAME = 1 / 30
SONG_START = 74.3
REAL = {
    "durations": (3.616, 8.184, 4.366),
    "source_starts": (0.3, 0.0, 0.1),
    "freeze_holds": {1: 1.051},
    "clip_lengths": (3.916667, 7.233333, 4.766667),
}


@contextmanager
def lipsync_world(monkeypatch: Any, song_start: float = SONG_START, **cuts: Any) -> Iterator[Any]:
    with own.own_song_world(
        monkeypatch, song_mode="lipsync", song_start=song_start, **cuts
    ) as world:
        verified = {*settings.phone_render_verified_features, "freezeFrame"}
        monkeypatch.setattr(settings, "phone_render_verified_features", sorted(verified))
        yield world


def deltas(cuts: dict[str, Any], song_start: float = SONG_START) -> dict[int, float]:
    """Where each take sits in the song, as the plan builder pins it."""
    lengths = cuts["durations"]
    return {
        i: round(song_start + round(sum(lengths[:i]), 6) - source, 6)
        for i, source in enumerate(cuts["source_starts"])
    }


@pytest.fixture
def real(monkeypatch):  # noqa: ANN001, ANN201
    with lipsync_world(monkeypatch, **REAL) as built:
        yield built


def phone_recipe(world: Any) -> Any:
    """The recipe the phone renders, as the server hands it out."""
    with sync_session() as db:
        return device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe


def windows(world: Any) -> list[tuple[float, ...]]:
    """What the phone shows: per clip its place, its first and last moment of footage, its hold."""
    [story] = [t for t in phone_recipe(world).tracks if t.kind == "video"]
    return [
        (c.timeline_start, c.source_start, c.source_start + c.source_duration, c.hold_duration or 0)
        for c in story.clips
    ]


def song_starts_at(world: Any, takes: dict[int, float]) -> float:
    """Checks that every take in the video is on the song, that no take starts before or runs
    past its footage or stands still for more than a frame unless the creator froze it, and that
    the song stops with the video. Returns the song's start."""
    recipe = phone_recipe(world)
    [song] = [c for t in recipe.tracks if t.kind == "audio" for c in t.clips]
    [story] = [t for t in recipe.tracks if t.kind == "video"]
    lengths = {asset.id: asset.duration for asset in recipe.assets}
    freezes = {row["slot_id"]: row.get("freeze_hold_s") for row in own.opened(world)}
    for clip in story.clips:
        index = int(clip.source_asset_id.rsplit("-", 1)[1])
        assert clip.source_start >= 0
        assert clip.source_start + clip.source_duration <= lengths[clip.source_asset_id] + 1e-6
        off = lipsync_sync_error_s(
            output_start_s=clip.timeline_start,
            source_start_s=clip.source_start,
            delta_s=takes[index],
            window_start_s=song.source_start,
        )
        assert off <= 0.002, (index, off)
        held = clip.hold_duration or 0.0
        if freezes[clip.id]:  # the creator's own freeze; the cut's two ends each round to a frame
            assert held == pytest.approx(freezes[clip.id], abs=2 * FRAME), (index, held)
        elif held:  # only a take with no footage left may stand still, for a frame at most
            assert held <= FRAME + 1e-6, (index, held)
            end = clip.source_start + clip.source_duration
            assert end == pytest.approx(lengths[clip.source_asset_id], abs=1e-6)
    shown = 0.0
    for clip in sorted(story.clips, key=lambda clip: clip.timeline_start):
        # A hole between two clips is black frames under the song.
        assert clip.timeline_start - shown <= 0.005, (clip.id, shown)
        shown = clip.timeline_start + clip.source_duration + (clip.hold_duration or 0.0)
    saved = own.status(world)["user_song"]
    assert saved["window_start_s"] == pytest.approx(song.source_start, abs=1e-6)
    assert saved["window_end_s"] - saved["window_start_s"] == pytest.approx(
        recipe.duration, abs=0.002
    )
    return song.source_start


def test_1_3_4_5_trimming_the_song_end_saves_and_every_take_stays_on_the_song(real):
    rows = own.opened(real)
    answer = own.send(real, **trim.trimmed(rows, drop=[2]))
    assert answer.status_code == 200, answer.text
    assert own.named(own.opened(real)) == own.named(rows[:2])
    assert song_starts_at(real, deltas(REAL)) == pytest.approx(SONG_START, abs=FRAME)


def test_2_a_save_that_changes_nothing_saves(real):
    rows = own.opened(real)
    answer = own.send(real, timeline_slots=rows)
    assert answer.status_code == 200, answer.text
    assert own.named(own.opened(real)) == own.named(rows)
    assert song_starts_at(real, deltas(REAL)) == pytest.approx(SONG_START, abs=FRAME)


def test_6_saving_again_and_again_does_not_walk_the_song_forward(real):
    starts, shown = [], []
    for _ in range(4):
        answer = own.send(real, timeline_slots=own.opened(real))
        assert answer.status_code == 200, answer.text
        starts.append(song_starts_at(real, deltas(REAL)))
        shown.append(windows(real))
    assert starts == starts[:1] * 4
    assert shown == shown[:1] * 4


@pytest.mark.parametrize("cut_s", [0.1, 0.5], ids=["three_frames", "half_a_second"])
def test_7_a_clip_really_moved_before_its_first_frame_is_still_refused(real, cut_s):
    """Shortening clip 1's end pulls clip 2 to a place in the song from before it was filmed."""
    before = (phone.variant(real), phone.read(real))
    first, *rest = own.opened(real)
    shorter = {**first, "duration_s": round(first["duration_s"] - cut_s, 6)}
    answer = own.send(real, timeline_slots=[shorter, *rest])
    trim.refused(answer, 422, "before it was filmed")
    assert (phone.variant(real), phone.read(real)) == before


def test_8_a_save_with_footage_to_spare_keeps_the_song_start(monkeypatch):
    cuts = {**REAL, "source_starts": (0.3, 0.05, 0.1)}
    with lipsync_world(monkeypatch, **cuts) as world:
        answer = own.send(world, **trim.trimmed(own.opened(world), drop=[2]))
        assert answer.status_code == 200, answer.text
        assert song_starts_at(world, deltas(cuts)) == pytest.approx(SONG_START, abs=1e-6)


def test_9_the_rounding_of_many_cuts_adds_up(monkeypatch):
    """Three cuts that each lose 16 ms put the fourth 48 ms early, at its first frame."""
    cuts = {"durations": (2.016,) * 3 + (2.0,), "source_starts": (0.3,) * 3 + (0.0,)}
    with lipsync_world(monkeypatch, song_start=20.0, **cuts) as world:
        rows = own.opened(world)
        answer = own.send(world, timeline_slots=rows)
        assert answer.status_code == 200, answer.text
        assert own.named(own.opened(world)) == own.named(rows)
        assert song_starts_at(world, deltas(cuts, 20.0)) == pytest.approx(20.0, abs=0.05)


def test_10_dropping_the_opening_clip_opens_on_a_takes_first_frame(real):
    rows = own.opened(real)
    answer = own.send(real, **trim.trimmed(rows, drop=[0]))
    assert answer.status_code == 200, answer.text
    assert own.named(own.opened(real)) == own.named(rows[1:])
    takes = deltas(REAL)
    assert song_starts_at(real, takes) == pytest.approx(takes[1], abs=FRAME)


# ── Exact boundaries (review follow-up) ───────────────────────────────────────────────────


@pytest.mark.parametrize("first", [3.616, 3.6], ids=["cut_between_frames", "cut_on_a_frame"])
def test_11_one_frame_of_real_trim_is_refused(monkeypatch, first):
    """The smallest trim the Editor can make on clip 1 puts clip 2 a frame before its footage."""
    cuts = {**REAL, "durations": (first, 8.184, 4.366)}
    with lipsync_world(monkeypatch, **cuts) as world:
        before = (phone.variant(world), phone.read(world))
        rows = own.opened(world)
        shorter = {**rows[0], "duration_s": round(rows[0]["duration_s"] - FRAME, 6)}
        answer = own.send(world, timeline_slots=[shorter, *rows[1:]])
        trim.refused(answer, 422, "before it was filmed")
        assert (phone.variant(world), phone.read(world)) == before


@pytest.mark.parametrize("trimmed", [0, 1, 2])
def test_12_a_real_trim_does_not_hide_in_the_rounding_of_many_cuts(monkeypatch, trimmed):
    """Four cuts, 48 ms lost to rounding before the last. One more frame is a real trim."""
    cuts = {"durations": (2.016,) * 3 + (2.0,), "source_starts": (0.3,) * 3 + (0.0,)}
    with lipsync_world(monkeypatch, song_start=20.0, **cuts) as world:
        rows = own.opened(world)
        rows[trimmed] = {
            **rows[trimmed],
            "duration_s": round(rows[trimmed]["duration_s"] - FRAME, 6),
        }
        trim.refused(own.send(world, timeline_slots=rows), 422, "before it was filmed")


def test_13_a_split_clip_keeps_its_share_of_the_rounding(real):
    """Splitting clip 1 moves nothing, so clip 2 still opens on its first frame."""
    for _ in range(2):  # the second Save opens the split the first one stored
        rows = own.opened(real)
        rows = own.split(rows) if len(rows) == 3 else rows
        answer = own.send(real, timeline_slots=rows)
        assert answer.status_code == 200, answer.text
        assert own.named(own.opened(real)) == own.named(rows)
        song_starts_at(real, deltas(REAL))


def test_14_a_clip_stretched_past_its_last_frame_is_refused(real):
    before = (phone.variant(real), phone.read(real))
    first, *rest = own.opened(real)
    longer = {**first, "duration_s": round(first["duration_s"] + 3 * FRAME, 6)}
    answer = own.send(real, timeline_slots=[longer, *rest])
    assert answer.status_code == 422, answer.text
    assert (phone.variant(real), phone.read(real)) == before


OPENING = {"durations": (2.0, 2.016, 2.0), "source_starts": (0.3, 0.3, 0.0)}


@pytest.mark.parametrize("second", [2.016, 2.0, 1.99], ids=["rounds_down", "on_a_frame", "up"])
def test_15_one_frame_of_real_trim_after_a_song_start_trim_is_refused(monkeypatch, second):
    """Dropping the opening clip moves the song start. That must not hide a trim."""
    cuts = {**OPENING, "durations": (2.0, second, 2.0)}
    with lipsync_world(monkeypatch, song_start=20.0, **cuts) as world:
        rows = own.opened(world)
        rows[1] = {**rows[1], "duration_s": round(rows[1]["duration_s"] - FRAME, 6)}
        answer = own.send(world, **trim.trimmed(rows, drop=[0]))
        trim.refused(answer, 422, "before it was filmed")


@pytest.mark.parametrize("dropped", [[], [0]], ids=["first_clip", "after_a_dropped_clip"])
@pytest.mark.parametrize("head", [1, 2, 10])
def test_16_trimming_the_opening_clips_head_still_saves(monkeypatch, dropped, head):
    """The song starts with the opener, so nobody leaves the song: one frame or ten."""
    with lipsync_world(monkeypatch, song_start=20.0, **OPENING) as world:
        rows = own.opened(world)
        first = len(dropped)
        rows[first] = {
            **rows[first],
            "in_s": round(rows[first]["in_s"] + head * FRAME, 6),
            "duration_s": round(rows[first]["duration_s"] - head * FRAME, 6),
        }
        sections = trim.trimmed(rows, drop=dropped) if dropped else {"timeline_slots": rows}
        answer = own.send(world, **sections)
        assert answer.status_code == 200, answer.text
        takes = deltas(OPENING, 20.0)
        expected = takes[first] + rows[first]["in_s"]
        assert song_starts_at(world, takes) == pytest.approx(expected, abs=FRAME + 0.001)


# ── A shift next to a take at its tail, and one clip in several moments (review on #2963) ──────


def unchanged(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"timeline_slots": rows}


def last_dropped(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return trim.trimmed(rows, drop=[len(rows) - 1])


# Every plan needs the 16 ms shift for clip 2, which plays from its first frame. The clip named
# plays to the last frame of its file.
AT_THEIR_TAIL = {
    "the_clip_before": {**REAL, "freeze_holds": {}, "clip_lengths": (3.916, 9.0, 6.0)},
    "the_same_clip": {**REAL, "freeze_holds": {}, "clip_lengths": (6.0, 8.184, 6.0)},
    "the_last_clip": {**REAL, "freeze_holds": {}, "clip_lengths": (6.0, 9.0, 4.466)},
    "a_clip_after": {
        "durations": (3.616, 3.0, 2.017, 3.0),
        "source_starts": (0.3, 0.0, 0.4, 0.3),
        "clip_lengths": (6.0, 6.0, 2.417, 6.0),
    },
}


@pytest.mark.parametrize("edit", [unchanged, last_dropped])
@pytest.mark.parametrize("cuts", AT_THEIR_TAIL.values(), ids=AT_THEIR_TAIL)
def test_17_a_take_already_at_its_tail_shows_no_hole(monkeypatch, cuts, edit):
    with lipsync_world(monkeypatch, **cuts) as world:
        lanes = edit(own.opened(world))
        names = own.named(lanes["timeline_slots"])
        starts, shown = [], []
        for _ in range(4):  # the edit, then three Saves that change nothing
            answer = own.send(world, **lanes)
            assert answer.status_code == 200, answer.text
            assert own.named(own.opened(world)) == names
            starts.append(song_starts_at(world, deltas(cuts)))
            shown.append(windows(world))
            lanes = {"timeline_slots": own.opened(world)}
        assert starts[0] == pytest.approx(SONG_START, abs=FRAME)
        assert starts == starts[:1] * 4
        assert shown == shown[:1] * 4


def test_18_a_shift_past_the_tail_of_another_take_is_refused(monkeypatch):
    """The last clip needs 48 ms. The first has no footage left, and one frame is all it holds."""
    cuts = {
        "durations": (2.017, 2.016, 2.016, 2.016, 2.0),
        "source_starts": (0.3, 0.3, 0.3, 4.349, 0.0),
        "clip_of": (0, 1, 2, 1, 3),
        "clip_lengths": (2.317, 7.0, 6.0, 6.0),
    }
    with lipsync_world(monkeypatch, song_start=20.0, **cuts) as world:
        before = (phone.variant(world), phone.read(world))
        rows = own.opened(world)
        answer = own.send(world, timeline_slots=rows)
        assert answer.status_code == 422, answer.text
        assert (phone.variant(world), phone.read(world)) == before
        assert own.opened(world) == rows


def test_19_a_shift_past_the_end_of_the_song_is_refused(monkeypatch):
    start = round(montage.SONG_S - sum(REAL["durations"]), 3)
    with lipsync_world(monkeypatch, song_start=start, **REAL) as world:
        before = (phone.variant(world), phone.read(world))
        rows = own.opened(world)
        answer = own.send(world, timeline_slots=rows)
        assert answer.status_code == 422, answer.text
        assert (phone.variant(world), phone.read(world)) == before
        assert own.opened(world) == rows


# Clip 1 plays twice: from its first frame, and again after clip 2.
TWICE = {
    "durations": (3.616, 3.0, 2.0, 2.5),
    "source_starts": (0.3, 0.0, 3.1, 5.0),
    "clip_of": (0, 1, 2, 1),
    "clip_lengths": (12.0, 12.0, 12.0),
}
TWICE_AT = {0: 74.0, 1: 77.916, 2: 77.816}


def halved(rows: list[dict[str, Any]], at: int) -> list[dict[str, Any]]:
    """The cut at ``at`` split one second in; the new half has no id the server knows."""
    row = rows[at]
    right = {
        **row,
        "slot_id": f"half-{at}",
        "parent_segment_id": row["slot_id"],
        "in_s": round(row["in_s"] + 1.0, 6),
        "duration_s": round(row["duration_s"] - 1.0, 6),
    }
    return [*rows[:at], {**row, "duration_s": 1.0}, right, *rows[at + 1 :]]


def moved(rows: list[dict[str, Any]], at: int, to: int) -> list[dict[str, Any]]:
    rest = [*rows[:at], *rows[at + 1 :]]
    return [*rest[:to], rows[at], *rest[to:]]


SAVES = {
    "unchanged": lambda rows: rows,
    "first_use_split": lambda rows: halved(rows, 1),
    "second_use_split": lambda rows: halved(rows, 3),
    "both_uses_split": lambda rows: halved(halved(rows, 3), 1),
    "second_use_before_clip_2": lambda rows: moved(rows, 3, 2),
    "split_half_of_the_second_use_right_after_the_first": lambda rows: moved(halved(rows, 3), 4, 2),
    "split_half_of_the_first_use_to_the_end": lambda rows: moved(halved(rows, 1), 2, 4),
}
REFUSED = {
    "first_use_opens_the_video": lambda rows: moved(rows, 1, 0),
    "second_use_opens_the_video": lambda rows: moved(rows, 3, 0),
    "split_half_of_the_second_use_opens_the_video": lambda rows: moved(halved(rows, 3), 4, 0),
    "split_half_of_the_first_use_opens_the_video": lambda rows: moved(halved(rows, 1), 2, 0),
    "the_other_clip_split_and_half_of_it_moved_behind": lambda rows: moved(halved(rows, 0), 1, 2),
}


@pytest.mark.parametrize("edit", SAVES.values(), ids=SAVES)
def test_20_a_clip_in_two_moments_split_or_moved_stays_on_the_song(monkeypatch, edit):
    with lipsync_world(monkeypatch, **TWICE) as world:
        rows = edit(own.opened(world))
        names = own.named(rows)
        starts, shown = [], []
        for _ in range(4):  # the edit, then three Saves that change nothing
            answer = own.send(world, timeline_slots=rows)
            assert answer.status_code == 200, answer.text
            rows = own.opened(world)
            assert own.named(rows) == names
            starts.append(song_starts_at(world, TWICE_AT))
            shown.append(windows(world))
        assert starts[0] == pytest.approx(SONG_START, abs=FRAME)
        assert starts == starts[:1] * 4
        assert shown == shown[:1] * 4


@pytest.mark.parametrize("edit", REFUSED.values(), ids=REFUSED)
def test_21_a_clip_in_two_moments_moved_before_its_footage_is_refused(monkeypatch, edit):
    with lipsync_world(monkeypatch, **TWICE) as world:
        before = (phone.variant(world), phone.read(world))
        rows = own.opened(world)
        answer = own.send(world, timeline_slots=edit(rows))
        trim.refused(answer, 422, "before it was filmed")
        assert (phone.variant(world), phone.read(world)) == before
        assert own.opened(world) == rows
