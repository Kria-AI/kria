"""KRI-1715: the clocks and the compile of a scene that pauses a phone Talking take.

Rows of the failure list in docs/pipelines/generated-scenes.md that need no editor: a cleaned-up
take, a scene after the last word, a scene beside one of her own inserted clips, and the Save's
round trip through the pinned recipe.
"""

from __future__ import annotations

import pytest

from app.pipeline.phone_scene_segments import (
    Pause,
    SegmentRefused,
    cut_time,
    original_time,
    rows_from_recipe,
    segment_inserts,
    take_time,
    video_time,
)
from app.pipeline.phone_subtitled_plan import PhoneInsert, compile_phone_subtitled_plan
from app.pipeline.phone_talking_inserts import insert_rows, inserts_from_recipe
from app.services.phone_sources import PhoneVisualBinding
from tests.pipeline.test_phone_subtitled_plan import _binding

TAKE_S = 12.0
SCENE_S = 3.0


def _scene(media_id: str = "scene-1") -> PhoneVisualBinding:
    return PhoneVisualBinding(
        media_id=media_id,
        gcs_path=f"users/owner/plan/item/pool/{media_id}/abc.mp4",
        generation="5",
        sha256="c" * 64,
        byte_count=4096,
        kind="video",
        duration_s=SCENE_S,
        width=1080,
        height=1920,
    )


def _main(recipe):
    track = next(t for t in recipe.tracks if t.id == "subtitled")
    return [
        (c.source_asset_id, round(c.timeline_start, 3), round(c.source_start, 3))
        for c in sorted(track.clips, key=lambda c: c.timeline_start)
    ]


def test_a_second_inside_a_cleanup_cut_pauses_at_the_seam_and_maps_back():
    keep = [(0.0, 4.0), (5.0, 12.0)]
    assert cut_time(4.6, keep) == pytest.approx(4.0)
    assert cut_time(7.0, keep) == pytest.approx(6.0)
    assert original_time(6.0, keep) == pytest.approx(7.0)
    pauses = [Pause("scene-1", 4.0, SCENE_S, True)]
    # Her seconds after the pause play later by the scene; inside the scene is its point.
    assert video_time(6.0, pauses) == pytest.approx(9.0)
    assert take_time(9.0, pauses) == pytest.approx(6.0)
    assert take_time(5.5, pauses) == pytest.approx(4.0)


def test_a_scene_on_a_cleaned_up_take_plays_at_the_seam_with_no_sliver_of_speech():
    speaker, scene = _binding(duration_s=TAKE_S), _scene()
    recipe = compile_phone_subtitled_plan(
        (speaker,),
        caption_cues=[],
        visuals=(scene,),
        keep_segments=[(0.0, 4.0), (5.0, 12.0)],
        inserts=(
            PhoneInsert(
                binding=scene, at_take_s=cut_time(4.6, [(0.0, 4.0), (5.0, 12.0)]), keep_audio=False
            ),
        ),
    )
    assert _main(recipe) == [
        ("clip-0", 0.0, 0.0),
        ("visual-scene-1", 4.0, 0.0),
        ("clip-0", 7.0, 5.0),
    ]


def test_a_scene_after_the_last_word_plays_after_the_talk_and_before_the_ending():
    speaker, scene = _binding(duration_s=TAKE_S), _scene()
    recipe = compile_phone_subtitled_plan(
        (speaker,),
        caption_cues=[],
        visuals=(scene,),
        inserts=(PhoneInsert(binding=scene, at_take_s=TAKE_S, keep_audio=False),),
    )
    assert _main(recipe)[-1] == ("visual-scene-1", TAKE_S, 0.0)
    assert recipe.duration == pytest.approx(TAKE_S + SCENE_S)


def test_a_scene_beside_her_own_inserted_clip_keeps_both_in_play_order_through_a_save():
    speaker, talk, scene = _binding(duration_s=TAKE_S), _binding("talk", duration_s=4.0), _scene()
    footage = (PhoneInsert(binding=talk, at_take_s=6.0),)
    # The scene row: at video second 2 (before the clip), so the clip moves later by the scene.
    rows = [
        {
            "display_mode": "segment",
            "src_gcs_path": scene.gcs_path,
            "start_s": 2.0,
            "end_s": 2.0 + SCENE_S,
        }
    ]
    inserts = segment_inserts(rows, visuals=(scene,), footage=footage)
    assert [(i.media_id, i.at_take_s) for i in inserts] == [("scene-1", 2.0), ("talk", 6.0)]
    recipe = compile_phone_subtitled_plan(
        (speaker,), caption_cues=[], visuals=(scene,), inserts=inserts
    )
    assert [r["start_s"] for r in insert_rows(inserts)] == [2.0, 9.0]
    # The pinned recipe gives the same rows and inserts back.
    assert [(r["start_s"], r["end_s"]) for r in rows_from_recipe(recipe, (scene,))] == [
        (2.0, 2.0 + SCENE_S)
    ]
    again = inserts_from_recipe(recipe, (speaker, talk), (scene,))
    assert [(i.media_id, i.at_take_s, i.keep_audio) for i in again] == [
        ("scene-1", 2.0, False),
        ("talk", 6.0, True),
    ]


def test_a_scene_row_that_starts_inside_her_inserted_clip_is_refused():
    talk, scene = _binding("talk", duration_s=4.0), _scene()
    rows = [
        {
            "display_mode": "segment",
            "src_gcs_path": scene.gcs_path,
            "start_s": 7.0,
            "end_s": 7.0 + SCENE_S,
        }
    ]
    with pytest.raises(SegmentRefused) as refused:
        segment_inserts(rows, visuals=(scene,), footage=(PhoneInsert(binding=talk, at_take_s=6.0),))
    assert refused.value.code == "inside_pause"


def test_a_scene_never_keeps_audio():
    with pytest.raises(ValueError, match="silent"):
        PhoneInsert(binding=_scene(), at_take_s=1.0)


def test_the_scene_sets_clock_puts_her_words_where_the_video_plays_them():
    from app.services.scene_placement import Clock

    # A cleanup cut took 4.0-5.0 out; a 3 s scene pauses the take at cut second 6 (KRI-1773: the
    # set's clock is the video's, each pause folded to its point).
    clock = Clock(keep=((0.0, 4.0), (5.0, 12.0)), pauses=(Pause("scene-1", 6.0, SCENE_S, True),))
    assert clock.speech(2.0) == pytest.approx(2.0)
    assert clock.speech(4.5) == pytest.approx(4.0), "a removed second is the seam"
    assert clock.speech(9.0) == pytest.approx(8.0), "after the cut"
    assert clock.to_video(8.0) == pytest.approx(11.0), "after the scene"
    assert clock.to_speech(11.0) == pytest.approx(8.0)
    words = [
        {"text": "kept", "start_s": 3.5, "end_s": 4.0},
        {"text": "removed", "start_s": 4.2, "end_s": 4.8},
        {"text": "after", "start_s": 5.0, "end_s": 5.4},
    ]
    assert clock.words(words) == (
        {"text": "kept", "start_s": 3.5, "end_s": 4.0},
        {"text": "after", "start_s": 4.0, "end_s": pytest.approx(4.4)},
    ), "a word the cut removed is never on the clock"
    # A card on the video 10-11 is her 7-8; the scene is a sliver no cover may run across.
    taken = clock.taken([(10.0, 11.0)])
    assert [t for window in taken for t in window] == pytest.approx([5.95, 6.05, 7.0, 8.0])


def test_an_insert_receipt_without_times_is_not_a_pause_and_raises_nothing():
    from app.agents.editor_ops_v2.scene_segments import edit_pauses

    variant = {"phone_insert_clips": {"placed": [{"media_id": "talk"}], "dropped": []}}
    rows = [{"display_mode": "segment", "id": "s", "start_s": 2.0, "end_s": 2.0 + SCENE_S}]
    assert edit_pauses(variant, rows) == [Pause("s", 2.0, SCENE_S, True)]


def test_on_an_edit_with_two_takes_the_scene_sets_clock_keeps_her_seconds():
    import uuid
    from types import SimpleNamespace

    from app.kria.device_render import make_device_request
    from app.services.device_render import pin_device_request
    from app.services.phone_sources import PHONE_SOURCES_FIELD
    from app.services.scene_placement import clock

    speaker, extra = _binding(duration_s=TAKE_S), _binding("extra", duration_s=6.0)
    recipe = compile_phone_subtitled_plan(
        (speaker,),
        caption_cues=[],
        additional_speakers=(extra,),
        keep_segments=[(0.0, 4.0), (5.0, TAKE_S)],
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        assembly_plan={PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in (speaker, extra)]},
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id="subtitled", revision=1, recipe=recipe),
        base_generation="first",
    )
    ed = SimpleNamespace(job=job, variant_key="subtitled", host="talking")
    # The second take's words (past the first take's 11 kept seconds) are not clamped.
    assert clock(ed, {}).speech(14.0) == pytest.approx(14.0)
