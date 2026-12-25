"""A Save of a Montage that plays the creator's own song, through the real routes on real Postgres.

The iPhone sends every Save as ``editor_state_version`` 2. With her own song the clips stay in the
guided revision, so the draft that Save pins has to take them from there.

What can go wrong, each a test below:

 1. The Save crashes, because the draft finds no clips to pin.
 2. The Save answers 200 but the draft, the video or the reopened editor holds other clips.
 3. The next Save, made from what the editor reopened, fails or loses the edit before it.
 4. A Save that leaves the clips alone pins a draft without them.
 5. Her song is lost from the video.
 6. A deleted clip, which this kind of edit refuses, crashes the Save or changes what was saved.
 7. The other edit a Save keeps guided, one with a narration, pins a draft without its clips.
"""

from __future__ import annotations

from typing import Any

import pytest

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import Job, PlanItem
from app.routes import generative_jobs as gj
from app.routes.generative_jobs import TimelineSlotEdit
from app.services.device_render import device_status
from app.services.editor_empty_drafts import editor_sections
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.routes import test_editor_commit as editor_commit
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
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
        built.edit, durations=montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0
    )
    with sync_session() as db:
        guided = db.get(Job, built.edit.job_id).assembly_plan["guided_edit"]
        db.get(PlanItem, built.edit.item_id).clip_assignments = [
            {"media_id": row["media_id"], "gcs_path": row["gcs_path"], "kind": "video"}
            for row in guided["media_identities"]
        ]
        db.commit()
    yield built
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


def check(world: Any, wanted: list[tuple[Any, ...]]) -> None:
    """The draft, the editor she reopens and the video all hold ``wanted``."""
    assert picture(phone.sections(world)["timeline_slots"]) == wanted
    assert picture(opened(world)) == wanted
    assert rendered(world) == wanted


@pytest.mark.parametrize("edit", EDITS, ids=["unchanged", "reorder", "split", "new_half_deleted"])
def test_1_2_5_the_clips_she_saved_are_the_draft_the_editor_and_the_video(world, edit):
    rows = edit(opened(world))
    answer = send(world, timeline_slots=rows)
    assert answer.status_code == 200, answer.text
    check(world, picture(rows))


def test_3_each_save_builds_on_what_the_editor_reopened(world):
    wanted = opened(world)
    for edit in (reordered, split, reordered, list):
        rows = edit(opened(world))
        assert picture(rows) == picture(edit(wanted))
        answer = send(world, timeline_slots=rows)
        assert answer.status_code == 200, answer.text
        check(world, picture(rows))
        wanted = rows


def test_4_a_save_that_leaves_the_clips_alone_keeps_them(world):
    rows = reordered(opened(world))
    assert send(world, timeline_slots=rows).status_code == 200
    answer = send(world, text_elements=[])
    assert answer.status_code == 200, answer.text
    check(world, picture(rows))


def test_6_a_deleted_clip_is_refused_and_nothing_changes(world):
    """The phone names the clip and sends its tombstone; the song cannot follow it yet."""
    rows = reordered(opened(world))
    assert send(world, timeline_slots=rows).status_code == 200
    before = (phone.variant(world), phone.read(world))
    gone, *left = opened(world)
    answer = send(
        world,
        timeline_slots=[*left, {**gone, "removed": True}],
        deletions=[{"kind": "clip", "id": gone["slot_id"]}],
    )
    assert answer.status_code == 422 and "your own song" in answer.json()["detail"]
    assert (phone.variant(world), phone.read(world)) == before
    check(world, picture(rows))


def test_7_a_narrated_guided_edit_pins_its_clips_too(monkeypatch):
    editor_commit._arm(monkeypatch)
    monkeypatch.setattr(settings, "guided_story_editor_v2_enabled", True)
    job = editor_commit._narrated_guided_job()
    variant = job.assembly_plan["variants"][0]
    shown = gj.editor_deletion_timeline(job, variant)
    rows = [{k: v for k, v in row.items() if k in TimelineSlotEdit.model_fields} for row in shown]
    rows[0]["duration_s"] = round(rows[0]["duration_s"] - 0.5, 3)
    revision = gj._guided_v2_revision(job, variant)
    gj.prepare_editor_commit(
        job,
        variant["variant_id"],
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant),
            guided_revision_number=revision["revision_number"],
            editor_state_version=2,
            timeline_slots=rows,
        ),
    )
    pinned = editor_sections(job, variant["variant_id"])["timeline_slots"]
    assert picture(pinned) == picture(rows)
