"""KRI-1923: Undo of a saved clip mute, on a Montage with the creator's own song.

Through the real Save route on real Postgres. The phone sends each clip row back as the server
gave it: a muted clip carries ``muted: true``, a heard one has no ``muted`` key. Undo restores
the row as it was before the mute, so the key is gone. Failure modes (see
``docs/reviews/kri-1923-own-song-mute-undo.md``):

 1. After mute, Save, Undo, Save, the clip is still silent.
 2. A text-only Save after the mute brings the clip's sound back.
 3. A clip Save of something else, made from the reopened rows, loses the mute.
 4. A split of a muted clip loses the mute on either half.
 6. An explicit ``muted: false`` stops unmuting.
 7. Undo of raising one clip's sound while the video's own sound is off leaves the other clips
    muted.
 8. Rows of heard clips change in the stored revision.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app.config import settings
from app.database import sync_session
from app.models import Job
from app.routes import generative_jobs as gj
from app.services.device_render import device_status
from tests.kria import effect_group_chain as phone
from tests.kria import test_guided_own_song_save_postgres as own_song
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()

world = own_song.world  # the same Montage with her song, through the real routes
opened, send, split = own_song.opened, own_song.send, own_song.split


@pytest.fixture(autouse=True)
def _phone_plays_original_sound(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted({*settings.phone_render_verified_features, "audioMix"}),
    )


def recipe(world: Any) -> Any:
    with sync_session() as db:
        return device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe


def heard(world: Any) -> list[float]:
    """Each clip's own sound in the phone's recipe: 0 is silent."""
    [story] = [t for t in recipe(world).tracks if t.kind == "video"]
    return [float(clip.volume) for clip in story.clips]


def saved(world: Any, **lanes: Any) -> None:
    answer = send(world, **lanes)
    assert answer.status_code == 200, answer.text


def muted(rows: list[dict[str, Any]], *indexes: int) -> list[dict[str, Any]]:
    """The phone's clip sound button: it writes ``muted`` on the row."""
    rows = copy.deepcopy(rows)
    for index in indexes:
        rows[index]["muted"] = True
    return rows


def stored_segments(world: Any) -> list[dict[str, Any]]:
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        variant = next(
            v for v in job.assembly_plan["variants"] if v["variant_id"] == montage.VARIANT
        )
        return copy.deepcopy(gj._guided_v2_revision(job, variant)["segments"])


@pytest.fixture
def sound_on(world):  # noqa: ANN001, ANN201
    """The video's own sound turned on (a song video starts with it off)."""
    saved(world, mix={"original_level": 1.0})
    assert heard(world) == [1.0, 1.0, 1.0]
    return world


def test_1_undo_of_a_saved_mute_brings_the_clip_sound_back(sound_on):
    world = sound_on
    before = opened(world)
    saved(world, timeline_slots=muted(before, 1))
    assert heard(world) == [1.0, 0.0, 1.0]
    # Undo: the phone sends the rows as they were before the mute, without the key.
    saved(world, timeline_slots=before)
    assert heard(world) == [1.0, 1.0, 1.0]


def test_2_a_mute_survives_a_text_only_save(sound_on):
    world = sound_on
    saved(world, timeline_slots=muted(opened(world), 1))
    saved(world, text_elements=[])
    assert heard(world) == [1.0, 0.0, 1.0]


def test_3_a_mute_survives_a_clip_save_of_something_else(sound_on):
    world = sound_on
    saved(world, timeline_slots=muted(opened(world), 1))
    reopened = opened(world)
    assert reopened[1].get("muted") is True, "the phone reopens the clip muted"
    trimmed = copy.deepcopy(reopened)
    trimmed[0]["duration_s"] = round(trimmed[0]["duration_s"] - 1.0, 6)
    saved(world, timeline_slots=[trimmed[2], trimmed[0], trimmed[1]])
    assert heard(world) == [1.0, 1.0, 0.0]


def test_4_both_halves_of_a_split_muted_clip_stay_muted(sound_on):
    world = sound_on
    saved(world, timeline_slots=muted(opened(world), 0))
    saved(world, timeline_slots=split(opened(world)))
    assert heard(world) == [0.0, 0.0, 1.0, 1.0]
    # Undo of the split: the phone sends the muted row it had before.
    saved(world, timeline_slots=muted(opened(world)[:1], 0) + opened(world)[2:])
    assert heard(world) == [0.0, 1.0, 1.0]


def test_6_an_explicit_unmute_still_works(sound_on):
    world = sound_on
    saved(world, timeline_slots=muted(opened(world), 1))
    rows = opened(world)
    rows[1]["muted"] = False
    saved(world, timeline_slots=rows)
    assert heard(world) == [1.0, 1.0, 1.0]


def test_8_heard_clips_are_stored_as_before(sound_on):
    world = sound_on
    before = opened(world)
    saved(world, timeline_slots=before)
    plain = stored_segments(world)
    saved(world, timeline_slots=muted(before, 1))
    saved(world, timeline_slots=before)
    assert stored_segments(world) == plain


def test_7_undo_of_raising_one_clip_while_the_sound_is_off_unmutes_the_others(world):
    """Raising a clip's sound while the video's own sound is off turns it on and mutes every
    other clip, in one Undo step (`NativeEditorSession.writeClipSound`)."""
    assert recipe(world).audio.original_volume == 0.0
    before = opened(world)
    raised = copy.deepcopy(before)
    for index, row in enumerate(raised):
        row["muted"] = index != 1
    saved(world, timeline_slots=raised, mix={"original_level": 1.0})
    assert heard(world) == [0.0, 1.0, 0.0]
    # Undo: rows without the key, and a mix with no level (it had none before).
    saved(world, timeline_slots=before, mix={})
    assert heard(world) == [1.0, 1.0, 1.0]


def raise_one_clip(world: Any, target: int = 1) -> list[dict[str, Any]]:
    """The phone raises one clip's sound while the video's own sound is off; returns the rows
    as they were before, which is what its Undo sends."""
    before = opened(world)
    raised = copy.deepcopy(before)
    for index, row in enumerate(raised):
        row["muted"] = index != target
    saved(world, timeline_slots=raised, mix={"original_level": 1.0})
    assert recipe(world).audio.original_volume == 1.0
    return before


def saved_level(world: Any) -> tuple[Any, Any]:
    """The level the guided revision and the variant hold (the reopened editor reads the
    variant's)."""
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        variant = next(
            v for v in job.assembly_plan["variants"] if v["variant_id"] == montage.VARIANT
        )
        revision = gj._guided_v2_revision(job, variant) or {}
        return (revision.get("audio") or {}).get("original_level"), variant.get(
            "original_audio_level"
        )


def test_7b_undo_of_raising_one_clip_turns_the_video_sound_back_off(world):
    before = raise_one_clip(world)
    # Undo: the phone's document had no level, so its mix carries none.
    saved(world, timeline_slots=before, mix={})
    assert recipe(world).audio.original_volume == 0.0
    assert saved_level(world) == (None, None)


def test_7c_a_save_that_sends_no_mix_keeps_the_level(world):
    raise_one_clip(world)
    saved(world, text_elements=[])
    assert recipe(world).audio.original_volume == 1.0
    saved(world, timeline_slots=opened(world))
    assert recipe(world).audio.original_volume == 1.0


def test_7d_an_explicit_level_from_the_phone_is_kept(world):
    raise_one_clip(world)
    saved(world, mix={"original_level": 0.5})
    assert recipe(world).audio.original_volume == pytest.approx(0.5)
    saved(world, mix={"original_level": 0.5}, text_elements=[])
    assert recipe(world).audio.original_volume == pytest.approx(0.5)


def test_7e_the_shared_save_code_keeps_the_level_for_server_callers(world):
    """Chat and other server callers reach `prepare_editor_commit` without the phone's route,
    and build a mix without a level when they change something else."""
    raise_one_clip(world)
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id)
        variant = next(
            v for v in job.assembly_plan["variants"] if v["variant_id"] == montage.VARIANT
        )
        revision = gj._guided_v2_revision(job, variant)
        body = gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant),
            guided_revision_number=revision["revision_number"],
            editor_state_version=2,
            mix=gj.EditorCommitMix(),
        )
        gj.prepare_editor_commit(job, montage.VARIANT, body)
        variant = next(
            v for v in job.assembly_plan["variants"] if v["variant_id"] == montage.VARIANT
        )
        revision = gj._guided_v2_revision(job, variant)
        assert (revision.get("audio") or {}).get("original_level") == 1.0
        assert variant.get("original_audio_level") == 1.0
        db.rollback()


def test_the_draft_the_phone_reopens_shows_the_undo(sound_on):
    world = sound_on
    before = opened(world)
    saved(world, timeline_slots=muted(before, 1))
    saved(world, timeline_slots=before)
    assert not any(row.get("muted") for row in phone.sections(world)["timeline_slots"])
    assert not any(row.get("muted") for row in opened(world))


@pytest.fixture
def without_her_song(monkeypatch):  # noqa: ANN001, ANN202
    """A Montage with no song of her own: its first clip Save turns it into an authored
    timeline, which is not a guided revision."""
    pin = montage._pin
    monkeypatch.setattr(montage, "_pin", lambda edit, **kw: pin(edit, **{**kw, "song_start": None}))


def variant_level(world: Any) -> tuple[Any, Any]:
    with sync_session() as db:
        variant = next(
            v
            for v in db.get(Job, world.edit.job_id).assembly_plan["variants"]
            if v["variant_id"] == montage.VARIANT
        )
        return variant.get("editor_timeline_mode"), variant.get("original_audio_level")


def test_7f_an_authored_timeline_keeps_its_level(without_her_song, world):
    saved(world, timeline_slots=opened(world))
    saved(world, mix={"original_level": 0.6})
    assert variant_level(world) == ("authored", 0.6)
    assert recipe(world).audio.original_volume == pytest.approx(0.6)
    send(world, mix={})
    saved(world, text_elements=[])
    assert variant_level(world) == ("authored", 0.6)
    assert recipe(world).audio.original_volume == pytest.approx(0.6)
