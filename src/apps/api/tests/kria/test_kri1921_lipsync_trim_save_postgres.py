"""KRI-1921: a lip-sync song trim that drops a clip saves, through the real routes on real Postgres.

The phone's trim (``applyLipsyncSongTrim``) keeps the cuts that play the chosen song range. It
sends the kept rows, a ``removed`` tombstone for each dropped row, and a ``clip`` deletion for
each dropped row the server knew. It sends no song change: the song start follows the cuts.

Failure modes, numbered as in ``docs/reviews/kri-1921-lipsync-trim-save.md``:

 1. The Save is refused with "Removing clips from a video with your own song isn't supported yet."
 2. The song drifts: a remaining take is off the song in the video, or the start did not move.
 3. The dropped clip comes back in the draft, the reopened editor or the video.
 4. The song does not stop with the shorter video.
 5. A tail trim moves the song start.
 6. A trim that also shortens the new first cut leaves the song on the old start.
 7. A deletion from the middle is let through.
 8. A background own-song deletion is let through.
 9. Deleting every clip is let through.
10. The next Save from the reopened editor fails or brings the clip back.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.database import sync_session
from app.models import Job
from app.pipeline.lipsync_montage import lipsync_sync_error_s
from app.services.device_render import device_status
from tests.kria import effect_group_chain as phone
from tests.kria import test_guided_own_song_save_postgres as own
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()

SONG_START = 20.0
# Whole frames, so the pinned cuts sit exactly on their takes.
DURATIONS = (4.0, 3.5, 4.5)
# Where each clip's take sits in the song: every clip plays from 1 s into its take.
STARTS = [sum(DURATIONS[:i]) for i in range(len(DURATIONS))]
DELTAS = {i: SONG_START + start - 1.0 for i, start in enumerate(STARTS)}
REFUSED = "your own song"


@pytest.fixture
def lipsync(monkeypatch):  # noqa: ANN001, ANN201
    with own.own_song_world(
        monkeypatch, song_mode="lipsync", song_start=SONG_START, durations=DURATIONS
    ) as built:
        yield built


@pytest.fixture
def background(monkeypatch):  # noqa: ANN001, ANN201
    with own.own_song_world(monkeypatch) as built:
        yield built


def trimmed(rows: list[dict[str, Any]], *, drop: list[int]) -> dict[str, Any]:
    """The phone's Save after its song trim dropped the rows at ``drop``."""
    kept = [row for i, row in enumerate(rows) if i not in drop]
    gone = [rows[i] for i in drop]
    return {
        "timeline_slots": [*kept, *({**row, "removed": True} for row in gone)],
        "deletions": [{"kind": "clip", "id": row["slot_id"]} for row in gone],
    }


def song_clip_start(world: Any) -> float:
    with sync_session() as db:
        recipe = device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe
    [song] = [t for t in recipe.tracks if t.kind == "audio"]
    [clip] = song.clips
    return clip.source_start


def sync_errors(world: Any) -> list[float]:
    """How far each take in the video is off the song it was filmed to."""
    with sync_session() as db:
        recipe = device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe
    window = song_clip_start(world)
    [story] = [t for t in recipe.tracks if t.kind == "video"]
    return [
        lipsync_sync_error_s(
            output_start_s=c.timeline_start,
            source_start_s=c.source_start,
            delta_s=DELTAS[int(c.source_asset_id.rsplit("-", 1)[1])],
            window_start_s=window,
        )
        for c in story.clips
    ]


def saved_and_in_sync(world: Any, kept: list[dict[str, Any]], *, start: float) -> None:
    own.check(world, kept)
    errors = sync_errors(world)
    assert len(errors) == len(kept) and max(errors) <= 0.002, errors
    assert song_clip_start(world) == pytest.approx(start, abs=0.01)
    song = own.status(world)["user_song"]
    length = sum(duration for _, _, duration in own.picture(kept))
    assert song["window_start_s"] == pytest.approx(start, abs=0.01)
    assert song["window_end_s"] - song["window_start_s"] == pytest.approx(length, abs=0.01)


def test_1_2_3_4_trimming_the_song_start_drops_the_opening_clip_and_keeps_her_in_sync(lipsync):
    rows = own.opened(lipsync)
    answer = own.send(lipsync, **trimmed(rows, drop=[0]))
    assert answer.status_code == 200, answer.text
    # The song now starts where the new first take sits in it.
    saved_and_in_sync(lipsync, rows[1:], start=DELTAS[1] + rows[1]["in_s"])


def test_5_trimming_the_song_end_drops_the_last_clip_and_keeps_the_start(lipsync):
    rows = own.opened(lipsync)
    answer = own.send(lipsync, **trimmed(rows, drop=[2]))
    assert answer.status_code == 200, answer.text
    saved_and_in_sync(lipsync, rows[:2], start=SONG_START)


def test_6_a_trim_inside_the_next_clip_moves_the_song_with_its_head(lipsync):
    rows = own.opened(lipsync)
    edge = {**rows[1], "in_s": rows[1]["in_s"] + 0.5, "duration_s": rows[1]["duration_s"] - 0.5}
    answer = own.send(lipsync, **trimmed([rows[0], edge, rows[2]], drop=[0]))
    assert answer.status_code == 200, answer.text
    saved_and_in_sync(lipsync, [edge, rows[2]], start=DELTAS[1] + edge["in_s"])


def test_7_a_clip_deleted_from_the_middle_is_still_refused(lipsync):
    before = (phone.variant(lipsync), phone.read(lipsync))
    rows = own.opened(lipsync)
    answer = own.send(lipsync, **trimmed(rows, drop=[1]))
    assert answer.status_code == 422 and REFUSED in answer.json()["detail"]
    assert (phone.variant(lipsync), phone.read(lipsync)) == before


def test_8_a_background_song_edit_that_deletes_a_clip_is_still_refused(background):
    before = (phone.variant(background), phone.read(background))
    answer = own.send(background, **trimmed(own.opened(background), drop=[0]))
    assert answer.status_code == 422 and REFUSED in answer.json()["detail"]
    assert (phone.variant(background), phone.read(background)) == before


def test_9_deleting_every_clip_is_refused(lipsync):
    before = (phone.variant(lipsync), phone.read(lipsync))
    answer = own.send(lipsync, **trimmed(own.opened(lipsync), drop=[0, 1, 2]))
    assert answer.status_code in (409, 422), answer.text
    assert (phone.variant(lipsync), phone.read(lipsync)) == before


def test_10_the_next_save_builds_on_the_trim(lipsync):
    rows = own.opened(lipsync)
    assert own.send(lipsync, **trimmed(rows, drop=[0])).status_code == 200
    reopened = own.opened(lipsync)
    assert own.named(reopened) == own.named(rows[1:])
    answer = own.send(lipsync, **trimmed(reopened, drop=[1]))
    assert answer.status_code == 200, answer.text
    saved_and_in_sync(lipsync, reopened[:1], start=DELTAS[1] + rows[1]["in_s"])
