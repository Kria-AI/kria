"""A Save of a Montage that plays the creator's own song, through the real routes on real Postgres.

The iPhone sends every Save as ``editor_state_version`` 2. With her own song the clips stay in the
guided revision, so the draft that Save pins has to take them from there.

What can go wrong, each a test below:

 1. The Save crashes, because the draft finds no clips to pin.
 2. The Save answers 200 but the draft, the video or the reopened editor holds other clips.
 3. The next Save, made from what the editor reopened, fails or loses the edit before it.
 4. A Save that leaves the clips alone pins a draft without them.
 5. Her song is lost from the video.
 6. Deleting every clip crashes the Save or changes what was saved. It is refused.
 7. The other edit a Save keeps guided, one with a narration, pins a draft without its clips.
 8. A removed clip is refused, or treated differently depending on how the Save says it (KRI-1933):
    the Delete button names a deletion, a chat edit only marks the row removed, an Undo leaves the
    row out.
 9. Her song moves, changes level or outlives the shorter video when a clip goes.
10. A removed clip comes back with the next Save.
11. A deletion that names a clip the video does not hold removes something, or saves the rest.
12. Every saved clip is deleted but a new one stays (half of a split clip), and the Save is refused
    as if the video were empty.
13. A reset of another clip's speed in the same Save is lost or refused, because a clip was deleted.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm.attributes import flag_modified

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import Job, PlanItem
from app.routes import generative_jobs as gj
from app.routes.generative_jobs import TimelineSlotEdit
from app.services import editor_empty_drafts
from app.services.device_render import device_status
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.routes import test_editor_commit as editor_commit
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    with own_song_world(monkeypatch) as built:
        yield built


DURATIONS = montage._beat_durations(0.0, (4.0, 8.0, 12.0))


@contextmanager
def own_song_world(
    monkeypatch: Any,
    *,
    song_mode: str = "background",
    song_start: float = 0.0,
    durations: tuple[float, ...] = DURATIONS,
    broll: tuple[int, ...] = (),
    **cuts: Any,
) -> Iterator[Any]:
    """A Montage with her own song, saved from the phone; ``song_mode="lipsync"`` pins each clip
    as a take filmed to the song. ``cuts`` goes to the plan builder (``montage._montage``)."""
    built = cutaway_chain.start(monkeypatch, keep=None)
    for name in (
        "phone_rendering_enabled",
        "guided_story_editor_v2_enabled",
        "kria_guided_timeline_ops",
        "edit_transitions_enabled",
        "phone_editor_media_enabled",
        "visual_blocks_enabled",
    ):
        monkeypatch.setattr(settings, name, True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted(
            {*settings.phone_render_verified_features}
            | {"musicBed", "crossfade", "authoredText", "positionedText", "animatedText"}
        ),
    )
    monkeypatch.setattr(phone, "VARIANT", montage.VARIANT)
    phone.allow_editing(monkeypatch)
    store = phone.bucket(monkeypatch)

    def metadata(path: str) -> Any:
        if "analysis-proxy" in path:
            return storage.ObjectMetadata(path, "123", None, 1000, "video/mp4")
        return store.metadata(path)

    monkeypatch.setattr(storage, "object_metadata", metadata)
    montage._pin(
        built.edit,
        durations=durations,
        song_start=song_start,
        song_mode=song_mode,
        broll=broll,
        **cuts,
    )
    with sync_session() as db:
        job = db.get(Job, built.edit.job_id)
        guided = job.assembly_plan["guided_edit"]
        # The server writes this on guided variants of current plans, and on a Save.
        for variant in job.assembly_plan["variants"]:
            variant["music_playback_mode"] = "reference_only"
        flag_modified(job, "assembly_plan")
        db.get(PlanItem, built.edit.item_id).clip_assignments = [
            {"media_id": row["media_id"], "gcs_path": row["gcs_path"], "kind": "video"}
            for row in guided["media_identities"]
        ]
        db.commit()
    try:
        yield built
    finally:
        cutaway_chain.finish(built)


def timeline(world: Any) -> dict[str, Any]:
    """The clips as the phone's editor opens them."""
    path = f"/plan-items/{world.edit.item_id}/variants/{montage.VARIANT}/timeline"
    answer = world.http("GET", path)
    assert answer.status_code == 200, answer.text
    return answer.json()


def opened(world: Any) -> list[dict[str, Any]]:
    known = TimelineSlotEdit.model_fields
    return [
        {key: value for key, value in row.items() if key in known and value is not None}
        for row in timeline(world)["slots"]
    ]


def send(world: Any, **lanes: Any) -> Any:
    """The phone's Save, which names the clip revision its editor opened."""
    revision = timeline(world)["revision_number"]
    return phone.save(world, editor_state_version=2, guided_revision_number=revision, **lanes)


def picture(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """What plays: which source, from where, for how long."""
    return [
        (row["clip_index"], round(row["in_s"], 3), round(row["duration_s"], 3))
        for row in rows
        if not row.get("removed")
    ]


def rendered(world: Any) -> list[tuple[Any, ...]]:
    with sync_session() as db:
        recipe = device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe
    assert [t for t in recipe.tracks if t.kind == "audio"], "her song still plays"
    [story] = [t for t in recipe.tracks if t.kind == "video"]
    return [
        (
            int(c.source_asset_id.rsplit("-", 1)[1]),
            round(c.source_start, 3),
            round(c.source_duration, 3),
        )
        for c in story.clips
    ]


def reordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [rows[2], rows[0], rows[1]]


def split(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    left = {**rows[0], "duration_s": 2.0}
    right = {
        **rows[0],
        "slot_id": "split-right",
        "parent_segment_id": rows[0]["slot_id"],
        "in_s": rows[0]["in_s"] + 2.0,
        "duration_s": round(rows[0]["duration_s"] - 2.0, 6),
    }
    return [left, right, *rows[1:]]


def new_half_deleted(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A half the server never knew: the phone sends its tombstone and names no deletion."""
    left, right, *rest = split(rows)
    return [left, *rest, {**right, "removed": True}]


EDITS = [list, reordered, split, new_half_deleted]


def named(rows: list[dict[str, Any]]) -> list[str]:
    return [row["slot_id"] for row in rows if not row.get("removed")]


def check(world: Any, saved: list[dict[str, Any]]) -> None:
    """The draft, the editor she reopens and the video all hold the clips she ``saved``."""
    for rows in (phone.sections(world)["timeline_slots"], opened(world)):
        assert (named(rows), picture(rows)) == (named(saved), picture(saved))
    assert rendered(world) == picture(saved)


def status(world: Any) -> dict[str, Any]:
    """The variant as the phone's project read serves it."""
    answer = world.http("GET", f"/creation-threads/{world.edit.thread_id}?projection=full")
    assert answer.status_code == 200, answer.text
    [shown] = answer.json()["job"]["variants"]
    return shown


@pytest.mark.parametrize("edit", EDITS, ids=["unchanged", "reorder", "split", "new_half_deleted"])
def test_1_2_5_the_clips_she_saved_are_the_draft_the_editor_and_the_video(world, edit):
    rows, before = edit(opened(world)), status(world)
    answer = send(world, timeline_slots=rows)
    assert answer.status_code == 200, answer.text
    check(world, rows)
    after = status(world)
    assert picture(after["user_timeline"]["slots"]) == picture(rows)
    assert before["editor_capabilities"] == after["editor_capabilities"] != {}
    # Her song still starts where it did and stops with the video.
    length = sum(duration for _, _, duration in picture(rows))
    song = {**before["user_song"], "window_end_s": pytest.approx(length, abs=0.002)}
    assert after["user_song"] == song


def test_3_each_save_builds_on_what_the_editor_reopened(world):
    wanted = opened(world)
    for edit in (reordered, split, reordered, list):
        rows = edit(opened(world))
        assert picture(rows) == picture(edit(wanted))
        answer = send(world, timeline_slots=rows)
        assert answer.status_code == 200, answer.text
        check(world, rows)
        wanted = rows


def test_4_a_save_that_leaves_the_clips_alone_keeps_them(world):
    rows = reordered(opened(world))
    assert send(world, timeline_slots=rows).status_code == 200
    answer = send(world, text_elements=[])
    assert answer.status_code == 200, answer.text
    check(world, rows)


def named_deletion(rows: list[dict[str, Any]], drop: list[int]) -> dict[str, Any]:
    """The Delete button: a tombstone and a deletion for each clip the server knew."""
    return {
        **marked_removed(rows, drop),
        "deletions": [{"kind": "clip", "id": rows[i]["slot_id"]} for i in drop],
    }


def marked_removed(rows: list[dict[str, Any]], drop: list[int]) -> dict[str, Any]:
    """What the phone sends for a clip a chat edit removed: its tombstone, and no deletion."""
    gone = [{**rows[i], "removed": True} for i in drop]
    return {"timeline_slots": [*without(rows, drop), *gone]}


def left_out(rows: list[dict[str, Any]], drop: list[int]) -> dict[str, Any]:
    return {"timeline_slots": without(rows, drop)}


def without(rows: list[dict[str, Any]], drop: list[int]) -> list[dict[str, Any]]:
    return [row for i, row in enumerate(rows) if i not in drop]


def song_in_the_video(world: Any) -> tuple[float, float, float, float]:
    """Where her song starts in the video and in the file, how long it plays, how loud."""
    with sync_session() as db:
        recipe = device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe
    [song] = [track for track in recipe.tracks if track.kind == "audio"]
    [clip] = song.clips
    return clip.timeline_start, clip.source_start, clip.source_duration, clip.volume


@pytest.mark.parametrize("say", [named_deletion, marked_removed])
def test_6_deleting_every_clip_is_refused_and_nothing_changes(world, say):
    rows = reordered(opened(world))
    assert send(world, timeline_slots=rows).status_code == 200
    before = (phone.variant(world), phone.read(world))
    answer = send(world, **say(opened(world), [0, 1, 2]))
    assert answer.status_code == 422, answer.text
    if say is named_deletion:
        assert "needs at least one clip" in answer.json()["detail"]
    assert (phone.variant(world), phone.read(world)) == before
    check(world, rows)


async def test_7_a_narrated_guided_edit_pins_its_clips_too(monkeypatch):
    """Its draft took the first cut the server made, which holds fewer clips. Only the write to
    the database is replaced."""
    editor_commit._arm(monkeypatch)
    monkeypatch.setattr(settings, "guided_story_editor_v2_enabled", True)
    job = editor_commit._narrated_guided_job()
    variant = job.assembly_plan["variants"][0]
    revision = gj._guided_v2_revision(job, variant)
    rows = reordered(
        [
            {key: value for key, value in row.items() if key in TimelineSlotEdit.model_fields}
            for row in gj.editor_deletion_timeline(job, variant)
        ][:3]
    )
    body = gj.EditorCommitRequest(
        base_generation=gj.variant_render_baseline(variant),
        guided_revision_number=revision["revision_number"],
        editor_state_version=2,
        timeline_slots=rows,
    )
    gj.prepare_editor_commit(job, variant["variant_id"], body)
    stored = []

    async def target(*_args: Any, **_options: Any) -> Any:
        return SimpleNamespace(generation_id="saved")

    async def stage(*_args: Any, document: Any, **_options: Any) -> Any:
        stored.append(document.editor_payload["sections"]["timeline_slots"])
        return SimpleNamespace(draft_id="draft")

    monkeypatch.setattr(editor_empty_drafts, "editor_variant_target", target)
    monkeypatch.setattr(editor_empty_drafts, "stage_editor_variant_draft", stage)
    await editor_empty_drafts.stage_prepared_editor_draft(
        None,
        item=SimpleNamespace(edit_format="montage"),
        job=job,
        variant_id=variant["variant_id"],
        creator_id=None,
        body=body,
    )
    [pinned] = stored
    assert (named(pinned), picture(pinned)) == (named(rows), picture(rows))


@pytest.mark.parametrize("drop", [[0], [1], [2], [0, 2]], ids=["first", "middle", "last", "two"])
@pytest.mark.parametrize("say", [named_deletion, marked_removed, left_out])
def test_8_9_a_removed_clip_goes_and_her_song_stays(world, say, drop):
    rows = opened(world)
    song, (at, start, _, volume) = status(world)["user_song"], song_in_the_video(world)
    answer = send(world, **say(rows, drop))
    assert answer.status_code == 200, answer.text
    kept = without(rows, drop)
    check(world, kept)
    length = sum(duration for _, _, duration in picture(kept))
    assert song_in_the_video(world) == (at, start, pytest.approx(length, abs=0.002), volume)
    end = pytest.approx(song["window_start_s"] + length, abs=0.002)
    assert status(world)["user_song"] == {**song, "window_end_s": end}


def test_10_the_next_save_builds_on_the_deletion(world):
    rows = opened(world)
    assert send(world, **named_deletion(rows, [1])).status_code == 200
    assert send(world, text_elements=[]).status_code == 200
    check(world, without(rows, [1]))
    swapped = opened(world)[::-1]
    assert send(world, timeline_slots=swapped).status_code == 200
    answer = send(world, **named_deletion(opened(world), [0]))
    assert answer.status_code == 200, answer.text
    check(world, swapped[1:])


def test_11_a_deletion_of_a_clip_the_video_does_not_hold_is_refused(world):
    rows = opened(world)
    before = (phone.variant(world), phone.read(world))
    save = named_deletion(rows, [0])
    save["deletions"].append({"kind": "clip", "id": "cut-unknown"})
    answer = send(world, **save)
    assert (answer.status_code, answer.json()["detail"]) == (409, "deletion_target_stale")
    assert (phone.variant(world), phone.read(world)) == before


def test_12_the_new_half_of_the_only_clip_can_stay(world):
    assert send(world, **left_out(opened(world), [1, 2])).status_code == 200
    rows = split(opened(world))
    answer = send(world, **named_deletion(rows, [0]))
    assert answer.status_code == 200, answer.text
    check(world, rows[1:])


@pytest.mark.parametrize("say", [named_deletion, marked_removed])
def test_13_a_speed_reset_with_the_deletion_stays_reset(world, monkeypatch, say):
    """The phone resets a speed with an explicit null; leaving the key out keeps the saved one."""
    verified = [*settings.phone_render_verified_features, "variableSpeed"]
    monkeypatch.setattr(settings, "phone_render_verified_features", verified)
    first, second, third = opened(world)
    length = second["duration_s"]
    end = second["in_s"] + length
    fast = {**second, "playback_rate": 2.0, "source_end_s": end, "duration_s": length / 2}
    answer = send(world, timeline_slots=[first, fast, third])
    assert answer.status_code == 200, answer.text
    first, second, third = opened(world)
    assert second["playback_rate"] == 2.0
    reset = {**second, "playback_rate": None, "source_end_s": end, "duration_s": length}
    answer = send(world, **say([first, reset, third], [0]))
    assert answer.status_code == 200, answer.text
    check(world, [reset, third])
    assert opened(world)[0].get("playback_rate", 1.0) == 1.0
