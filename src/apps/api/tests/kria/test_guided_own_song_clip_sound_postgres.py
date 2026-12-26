"""Clip volume and fades on a Montage that plays the creator's own song, through the real Save.

The clips of such an edit stay in the guided revision. The video is compiled from that revision;
the editor reopens the draft. So every sound setting has to reach both.

What can go wrong, each a test below:

 1. The editor shows the volume and fades she saved, and the video plays other ones.
 2. A later Save that leaves the clips alone, or moves them, loses them.
 3. Undo after a Save sends the clips as they were, without the keys, and the video keeps the edit.
 4. The second half of a split forgets the volume of the clip it came from.
 5. Turning a clip off and on again loses its volume, or a silenced clip is heard.
 6. A cloud-rendered edit, which cannot play them, accepts them in silence.
 7. An edit that never touched them stores something new.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import HTTPException

from app.config import settings
from app.database import sync_session
from app.models import Job
from app.routes import generative_jobs as gj
from app.services.device_render import device_status
from tests.kria import effect_group_chain as phone
from tests.kria.test_guided_own_song_save_postgres import (
    montage,
    opened,
    picture,
    rendered,
    send,
    split,
    world,  # noqa: F401 - the fixture
)
from tests.routes import test_editor_commit as editor_commit

QUIET = {"source_audio_volume": 0.4, "audio_fade_in": 0.5, "audio_fade_out": 0.75}
HEARD = {"original_level": 1}
SOUND = ("source_audio_volume", "audio_fade_in", "audio_fade_out")


def sound(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [
        (0.0 if row.get("muted") else row.get(SOUND[0], 1.0), row.get(SOUND[1]), row.get(SOUND[2]))
        for row in rows
    ]


def played(world: Any) -> list[tuple[Any, ...]]:  # noqa: F811
    with sync_session() as db:
        recipe = device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe
    assert recipe.audio.original_volume == 1, "the clips' own sound is turned up"
    [story] = [track for track in recipe.tracks if track.kind == "video"]
    return [(clip.volume, clip.audio_fade_in, clip.audio_fade_out) for clip in story.clips]


def save(world: Any, **lanes: Any) -> None:  # noqa: F811
    answer = send(world, **lanes)
    assert answer.status_code == 200, answer.text


def check(world: Any, expected: list[tuple[Any, ...]]) -> None:  # noqa: F811
    drafted = [
        {key: value for key, value in row.items() if value is not None}
        for row in phone.sections(world)["timeline_slots"]
    ]
    assert played(world) == sound(opened(world)) == sound(drafted) == expected


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("volume", [0.0, 0.4, 2.0])
def test_1_the_video_plays_the_volume_and_fades_she_saved(world, version, volume):  # noqa: F811
    first, *rest = opened(world)
    rows = [{**first, **QUIET, "source_audio_volume": volume}, *rest]
    answer = phone.save(
        world,
        editor_state_version=version,
        guided_revision_number=1,
        timeline_slots=rows,
        mix=HEARD,
    )
    assert answer.status_code == 200, answer.text
    assert played(world) == [(volume, 0.5, 0.75)] + [(1.0, None, None)] * len(rest)
    assert sound(opened(world)) == played(world)
    assert rendered(world) == picture(rows)


def test_2_later_saves_that_leave_the_sound_alone_keep_it(world):  # noqa: F811
    first, *rest = opened(world)
    save(world, timeline_slots=[{**first, **QUIET}, *rest], mix=HEARD)
    kept = [(0.4, 0.5, 0.75)] + [(1.0, None, None)] * len(rest)
    save(world, text_elements=[])
    check(world, kept)
    # The clips again, from what the editor reopened, in another order.
    rows = opened(world)
    save(world, timeline_slots=[*rows[1:], rows[0]])
    check(world, [*kept[1:], kept[0]])


@pytest.mark.parametrize("cleared", [{}, dict.fromkeys(SOUND)], ids=["phone_undo", "null"])
def test_3_undo_takes_the_sound_edit_back(world, cleared):  # noqa: F811
    before = opened(world)
    first, *rest = before
    save(world, timeline_slots=[{**first, **QUIET}, *rest], mix=HEARD)
    assert played(world)[0] == (0.4, 0.5, 0.75)
    save(world, timeline_slots=[{**first, **cleared}, *rest])
    check(world, [(1.0, None, None)] * len(before))


def test_4_a_split_half_keeps_the_volume(world):  # noqa: F811
    first, *rest = opened(world)
    save(world, timeline_slots=[{**first, "source_audio_volume": 0.4}, *rest], mix=HEARD)
    save(world, timeline_slots=split(opened(world)))
    check(world, [(0.4, None, None)] * 2 + [(1.0, None, None)] * len(rest))


def test_5_a_clip_turned_off_and_on_keeps_its_volume(world):  # noqa: F811
    first, *rest = opened(world)
    others = [(1.0, None, None)] * len(rest)
    save(world, timeline_slots=[{**first, "source_audio_volume": 0.4}, *rest], mix=HEARD)
    first, *rest = opened(world)
    save(world, timeline_slots=[{**first, "muted": True}, *rest])
    check(world, [(0.0, None, None), *others])
    first, *rest = opened(world)
    assert first["source_audio_volume"] == 0.4
    save(world, timeline_slots=[{**first, "muted": False}, *rest])
    check(world, [(0.4, None, None), *others])


@pytest.mark.parametrize("edit", [{"source_audio_volume": 0.4}, {"audio_fade_in": 0.5}])
def test_6_a_cloud_edit_refuses_what_it_cannot_play(monkeypatch, edit):
    editor_commit._arm(monkeypatch)
    monkeypatch.setattr(settings, "guided_story_editor_v2_enabled", True)
    job = editor_commit._narrated_guided_job()
    variant = job.assembly_plan["variants"][0]
    variant["render_destination"] = "cloud"
    rows = [
        {key: value for key, value in row.items() if key in gj.TimelineSlotEdit.model_fields}
        for row in gj.editor_deletion_timeline(job, variant)
    ]

    def body(change: dict[str, Any]) -> gj.EditorCommitRequest:
        return gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant),
            guided_revision_number=1,
            timeline_slots=[{**rows[0], **change}, *rows[1:]],
        )

    with pytest.raises(HTTPException) as refused:
        gj.require_guided_story_editor_commit(job, variant["variant_id"], body(edit))
    assert refused.value.detail == "original_audio_phone_only"
    unchanged = body({"source_audio_volume": 1.0, "audio_fade_in": 0})
    gj.require_guided_story_editor_commit(job, variant["variant_id"], unchanged)


def test_7_a_save_without_sound_edits_stores_no_sound(world):  # noqa: F811
    save(world, timeline_slots=opened(world))
    segments = phone.variant(world)["guided_edit_revision"]["segments"]
    assert segments and not any(key in segment for segment in segments for key in SOUND)
