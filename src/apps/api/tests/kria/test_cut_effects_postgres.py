"""An effect on a cut of a Montage, through the real routes, Save and take worker (KRI-1827).

The provider is the fake one. Everything between the creator's tap and the recipe her phone renders
is real: the draft, the paid operation with its stored copy, both Saves and the recipe compiler.

Failure list, written before the code. Each number is a test below.

 1. The video gets longer or shorter, a cut leaves its beat, or a sound changes.
 2. The picture is replaced one frame early or late, a boundary frame shows twice, or the last frame
    is held because the take is a whole number of seconds.
 3. An effect without a take changes the video, or a video without effects is stored differently.
 4. It lands on a transition, scene clip, full-screen visual, card, captioned line or other effect.
 5. A clip shorter than its share is covered whole, or its neighbour's frames are taken.
 6. After a reorder, split or deletion the effect plays on another cut, or is lost for good.
 7. A trim or a new source leaves a take that no longer meets the picture around it.
 8. The first timeline Save re-clocks the plan and every take goes stale for nothing.
 9. A Save that fails halfway, Undo or reopening loses the effect or leaves half of it.
10. An app that cannot show the effect exports it, or its Save deletes it.
11. A Save of the effect alone makes no new video.
12. A chat Save forgets what a phone Save plays.
13. A refusal has no code, or no wording in EN, TR or DE.
14. A storage path of the take reaches the phone.
"""

from __future__ import annotations

import copy
import json
import uuid
from typing import Any

import pytest

from app import storage
from app.agents._runtime import RunContext
from app.config import settings
from app.database import sync_session
from app.kria.recipes import Transition
from app.kria.spoken_text_ask import SPOKEN_TEXT_ELEMENT_PREFIX
from app.models import CreationThread, Job, PlanItem, PlanItemAsset
from app.pipeline.phone_cut_effects import TRACK_ID, CutBlocked, resolve_cut
from app.routes.generative_jobs import TimelineSlotEdit
from app.services import cut_effects, effect_groups
from app.services import effect_group_takes as takes
from app.services.client_protocol import APPROVAL_CLIENT_FEATURES_FIELD
from app.services.device_render import device_status
from app.services.fal_video_jobs import HAPPY_WAN_PRIME_T2V, quote_video_job, submit_video_job
from app.services.kria_editor_ops import project_editor_draft
from app.services.phone_sources import PHONE_VISUALS_FIELD
from tests.kria import cutaway_chain
from tests.kria import effect_group_chain as phone
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()

FRAME = 1 / 30
SCENE_VISUAL = "scene-" + "0" * 8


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
        "phone_timed_cards_enabled",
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
    phone.switch_on(built, monkeypatch)
    store = phone.bucket(monkeypatch)

    def metadata(path: str) -> Any:
        """The creator's own clips are the ones the approved plan names."""
        if "analysis-proxy" in path:
            return storage.ObjectMetadata(path, "123", None, 1000, "video/mp4")
        return store.metadata(path)

    monkeypatch.setattr(storage, "object_metadata", metadata)
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    pin(built)
    yield built
    cutaway_chain.finish(built)


def pin(world: Any, durations: tuple[float, ...] = (4.0, 4.0, 4.0), **options: Any) -> None:
    montage._pin(world.edit, durations=durations, **options)
    with sync_session() as db:
        guided = db.get(Job, world.edit.job_id).assembly_plan["guided_edit"]
        item = db.get(PlanItem, world.edit.item_id)
        item.clip_assignments = [
            {"media_id": row["media_id"], "gcs_path": row["gcs_path"], "kind": "video"}
            for row in guided["media_identities"]
        ]
        db.commit()


def timeline(world: Any) -> dict[str, Any]:
    """The clips as the phone's editor opens them."""
    path = f"/plan-items/{world.edit.item_id}/variants/{montage.VARIANT}/timeline"
    answer = world.http("GET", path)
    assert answer.status_code == 200, answer.text
    return answer.json()


def slots(world: Any) -> list[dict[str, Any]]:
    known = TimelineSlotEdit.model_fields
    return [
        {key: value for key, value in row.items() if key in known and value is not None}
        for row in timeline(world)["slots"]
    ]


def add(world: Any, left: int = 0, **options: Any) -> dict[str, Any]:
    ids = [row["slot_id"] for row in slots(world)]
    asked = {"left_slot_id": ids[left], "right_slot_id": ids[left + 1], "duration_s": 2.0}
    return move(world, cut_effects.add_cut_effect, **{**asked, **options})


def move(world: Any, action: Any, **options: Any) -> Any:
    options.setdefault("supported", True)
    with sync_session() as db:
        return action(db, world.edit.user_id, world.edit.item_id, **options)


def views(world: Any, **options: Any) -> list[dict[str, Any]]:
    return move(world, cut_effects.cut_effect_views, **options)


def refusal(world: Any, action: Any = add, **options: Any) -> str:
    with pytest.raises(cut_effects.CutEffectRefused) as refused:
        action(world, **options) if action is add else move(world, action, **options)
    return refused.value.code


def order_take(world: Any, group_id: str, **note: Any) -> str:
    """Pay for a take of this cut (the fake provider) and let the workers store it."""
    ordered = move(world, cut_effects.boundary_frames, group_id=group_id)
    payload = {
        "prompt": "melt from one picture into the next",
        "duration": ordered.seconds,
        "resolution": "720p",
        "aspect_ratio": "9:16",
        "audio": False,
    }
    with sync_session() as db:
        operation = submit_video_job(
            db,
            owner_id=world.edit.user_id,
            item_id=world.edit.item_id,
            take_key=uuid.uuid4().hex,
            model=HAPPY_WAN_PRIME_T2V,
            payload=payload,
            approved_digest=quote_video_job(HAPPY_WAN_PRIME_T2V, payload).approved_digest,
            ctx=RunContext(creator_id=str(world.edit.user_id)),
            metadata={"effect_group": {**ordered.metadata, **note}},
        )
        take_id = str(operation.id)
    world.work()
    phone.posters(world)
    return take_id


def accept(world: Any, group_id: str, take_id: str) -> None:
    with sync_session() as db:
        assert (
            takes.accept_take(
                db, world.edit.user_id, world.edit.item_id, group_id=group_id, take_id=take_id
            )
            is None
        )


def playing(world: Any, **options: Any) -> str:
    group_id = add(world, **options)["group_id"]
    accept(world, group_id, order_take(world, group_id))
    return group_id


def save(world: Any, **lanes: Any) -> Any:
    """The phone's Save: the lanes it changed, and the groups of the draft it read."""
    drafted = phone.sections(world)
    if world.features == phone.NEW_BUILD:
        lanes["effect_groups"] = drafted.get(effect_groups.KEY) or []
    answer = send(world, **lanes)
    assert answer.status_code == 200, answer.text
    return recipe(world)


def send(world: Any, **lanes: Any) -> Any:
    """The app names the clip revision it opened in every Save of a Montage."""
    revision = timeline(world)["revision_number"]
    named = {} if revision is None else {"guided_revision_number": revision}
    return phone.save(world, **{"editor_state_version": 2, **named, **lanes})


def save_timeline(world: Any, rows: list[dict[str, Any]]) -> Any:
    return save(world, timeline_slots=rows)


def recipe(world: Any) -> Any:
    with sync_session() as db:
        return device_status(db.get(Job, world.edit.job_id), montage.VARIANT).request.recipe


def overlay(made: Any) -> list[Any]:
    return [clip for track in made.tracks if track.id == TRACK_ID for clip in track.clips]


def rest(made: Any) -> dict[str, Any]:
    """All of a recipe but the effect: every clip, sound, text and the length."""
    dumped = made.model_dump(mode="json")
    dumped["tracks"] = [track for track in dumped["tracks"] if track["id"] != TRACK_ID]
    used = {clip["source_asset_id"] for track in dumped["tracks"] for clip in track["clips"]}
    used |= {dumped["audio"].get("music_asset_id"), dumped["audio"].get("narration_asset_id")}
    dumped["assets"] = [asset for asset in dumped["assets"] if asset["id"] in used]
    dumped["asset_manifest"]["assets"] = [
        asset for asset in dumped["asset_manifest"]["assets"] if asset["id"] in used
    ]
    dumped.pop("required_capabilities")
    return {**dumped, "duration": made.duration}


def stored(world: Any) -> dict[str, Any]:
    return {group["id"]: group for group in phone.variant(world).get(effect_groups.KEY) or []}


# ── 1, 2, 3, 11: the picture and nothing else ───────────────────────────────────


@pytest.mark.parametrize("song", [True, False])
def test_1_length_beats_and_sound_are_the_same_on_bypassed_and_removed(world, song):
    if song:
        pin(world, montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    never = save(world, text_elements=[])
    group_id = playing(world)
    on = save(world)
    assert [clip.volume for clip in overlay(on)] == [0]
    assert bool([t for t in on.tracks if t.kind == "audio"]) is song
    assert rest(on) == rest(never)

    move(world, cut_effects.change_cut_effect, group_id=group_id, bypassed=True)
    assert whole(save(world)) == whole(never) and views(world)[0]["state"] == "bypassed"

    move(world, cut_effects.change_cut_effect, group_id=group_id, bypassed=False)
    assert whole(save(world)) == whole(on)

    move(world, cut_effects.remove_cut_effect, group_id=group_id)
    assert whole(save(world)) == whole(never)
    assert stored(world) == {}


def whole(made: Any) -> dict[str, Any]:
    return made.model_dump(mode="json")


def test_2_the_effect_covers_exactly_its_frames_and_shows_no_boundary_frame_twice(world):
    added = add(world)
    assert (added["start_s"], added["cut_s"], added["end_s"]) == (3.0, 4.0, 5.0)
    ordered = move(world, cut_effects.boundary_frames, group_id=added["group_id"])
    # The clips start at 1 s of their footage: the frame before 3 s, and the one at 5 s.
    assert ordered.start.source_s == pytest.approx(1.0 + 89 * FRAME, abs=1e-5)
    assert ordered.end.source_s == pytest.approx(1.0 + 30 * FRAME, abs=1e-5)
    assert (ordered.start.media_id, ordered.end.media_id) == ("clip-0", "clip-1")
    assert ordered.seconds == 2 and ordered.metadata["frames"] == 62

    accept(world, added["group_id"], order_take(world, added["group_id"]))
    [clip] = overlay(save(world))
    first = round(clip.timeline_start * 30)
    shown = [round((clip.source_start + n * FRAME) * 30) for n in range(60)]
    assert (first, first + round(clip.source_duration * 30)) == (90, 150)
    assert (shown[0], shown[-1]) == (1, 60)  # of 0 to 61: the two anchors are not played
    [operation] = world.operations()
    assert round(operation.duration_s * 30) == 62


def test_2_balance_moves_the_effect_and_keeps_the_cut(world):
    for balance, window in {0.0: (4.0, 6.0), 0.25: (3.5, 5.5), 1.0: (2.0, 4.0)}.items():
        added = add(world, balance=balance)
        assert (added["start_s"], added["cut_s"], added["end_s"]) == (window[0], 4.0, window[1])
        move(world, cut_effects.remove_cut_effect, group_id=added["group_id"])


def test_2_a_take_of_another_length_is_never_held_or_cut_short(world):
    group_id = add(world)["group_id"]
    accept(world, group_id, order_take(world, group_id, frames=60))
    [view] = views(world)
    assert (view["state"], view["code"], view["needs_review"]) == ("off", "take_length", True)
    assert overlay(save(world)) == []


def test_3_without_a_take_the_plain_cut_plays(world):
    before = save(world, text_elements=[])
    added = add(world)
    assert (added["state"], added["code"], added["needs_review"]) == ("placeholder", None, False)
    after = save(world, text_elements=[])
    for name in type(before).model_fields:
        assert getattr(after, name) == getattr(before, name), name
    assert list(stored(world)) == [added["group_id"]]


def test_3_a_video_without_effects_is_stored_as_before(world):
    save(world, text_elements=phone.sections(world)["text_elements"])
    assert not {effect_groups.KEY, cut_effects.STATE_FIELD} & set(phone.variant(world))


def drafted(world: Any) -> dict[str, dict[str, Any]]:
    return {g["id"]: g for g in phone.sections(world).get(effect_groups.KEY) or []}


# ── 4, 5: where it cannot play ──────────────────────────────────────────────────


def test_4_a_transition_on_the_cut_is_refused_and_a_neighbouring_one_is_kept_clear(world):
    rows = slots(world)
    rows[0].update(transition_after="crossfade", transition_duration_s=0.3)
    save_timeline(world, rows)
    assert refusal(world) == "transition"
    assert refusal(world, left=1, balance=1.0, duration_s=3.7) == "transition"
    assert add(world, left=1)["state"] == "placeholder"


def test_4_a_transition_added_later_turns_the_effect_off_and_the_video_still_saves(world):
    playing(world)
    save(world)
    rows = slots(world)
    rows[0].update(transition_after="crossfade", transition_duration_s=0.3)
    assert overlay(save_timeline(world, rows)) == []
    assert views(world)[0]["code"] == "transition"
    rows = slots(world)
    rows[0]["transition_after"] = "cut"
    assert len(overlay(save_timeline(world, rows))) == 1


def test_4_two_effects_never_meet(world):
    add(world, duration_s=5.0)
    assert refusal(world, left=1, duration_s=5.0) == "other_cut_effect"
    second = add(world, left=1, duration_s=1.0)
    ask = {"group_id": second["group_id"], "duration_s": 4.0}
    assert refusal(world, cut_effects.change_cut_effect, **ask) == "other_cut_effect"
    assert refusal(world) == "other_cut_effect"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("scene", "scene_clip"),
        ("landscape", "landscape"),
        ("full_screen", "full_screen_visual"),
        ("card", "timed_card"),
        ("fade_out", "transition"),
    ],
)
def test_4_what_already_lies_there_is_refused(world, change, code):
    """Each on the compiled recipe, which is where every one of them ends up."""
    playing(world)
    made = save(world)
    placement = next(iter(stored(world).values()))["placement"]
    plain = made.model_copy(update={"tracks": [t for t in made.tracks if t.id != TRACK_ID]})
    assert resolve_cut(plain, placement).start == 90
    story = plain.tracks[0]
    if change == "scene":
        clips = [c.model_copy() for c in story.clips]
        clips[1].id, placement = SCENE_VISUAL, {**placement, "right_slot_id": SCENE_VISUAL}
        changed = with_track(plain, story.model_copy(update={"clips": clips}), replace=True)
    elif change == "landscape":
        canvas = plain.canvas.model_copy(update={"width": 1920, "height": 1080})
        changed = plain.model_copy(update={"canvas": canvas})
    elif change == "fade_out":
        clips = [c.model_copy() for c in story.clips]
        clips[2].transition = Transition(kind="crossfade", duration=0.3)
        clips[2].timeline_start = 5.0
        changed = with_track(plain, story.model_copy(update={"clips": clips}), replace=True)
    else:
        [effect] = [t for t in made.tracks if t.id == TRACK_ID]
        covering = effect.clips[0].model_copy(update={"id": "x"})
        if change == "card":
            covering.visual_placement = None
        changed = with_track(plain, effect.model_copy(update={"clips": [covering]}))
    with pytest.raises(CutBlocked) as blocked:
        resolve_cut(changed, placement)
    assert blocked.value.code == code


def test_4_a_full_screen_visual_and_a_captioned_line_of_a_real_save_are_kept(world):
    group_id = playing(world)
    take, path = stored_asset(world)
    block = {
        "id": "photo",
        "kind": "media",
        "start_s": 4.5,
        "end_s": 6.0,
        "asset_id": take,
        "src_gcs_path": path,
        "media_kind": "video",
        "source_duration_s": 62 / 30,
        "display_mode": "fullscreen",
    }
    effect_needs = save(world).required_capabilities
    card = save(world, visual_blocks=[block])
    assert overlay(card) == []
    assert card.required_capabilities <= effect_needs and "visualVideos" in effect_needs
    assert views(world)[0]["code"] == "full_screen_visual"
    assert len(overlay(save(world, visual_blocks=[{**block, "start_s": 7.0, "end_s": 8.5}]))) == 1
    line = {
        "id": f"{SPOKEN_TEXT_ELEMENT_PREFIX}line",
        "text": "we almost won",
        "role": "generative_intro",
        "start_s": 4.5,
        "end_s": 6.0,
    }
    assert overlay(save(world, text_elements=[line])) == []
    assert views(world)[0]["code"] == "protected_dialogue"
    assert len(overlay(save(world, text_elements=[{**line, "id": "a-title"}]))) == 1
    assert list(stored(world)) == [group_id]


def stored_asset(world: Any) -> tuple[str, str]:
    """A video Visual the creator added to this edit: the take's own file, reused as a card."""
    [group] = drafted(world).values()
    asset_id = group["takes"][0]["asset_id"]
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        added = cut_effects._binding(db.get(PlanItemAsset, uuid.UUID(asset_id)))
        job.assembly_plan = {
            **job.assembly_plan,
            PHONE_VISUALS_FIELD: [added.model_dump(mode="json")],
        }
        db.commit()
        return asset_id, added.gcs_path


def with_track(made: Any, track: Any, *, replace: bool = False) -> Any:
    kept = made.tracks[1:] if replace else made.tracks
    return made.model_copy(update={"tracks": [track, *kept]})


def test_5_a_clip_keeps_at_least_one_frame_of_its_own(world):
    # 4 s are 120 frames. One each side stays, so 238 frames fit and 239 do not.
    assert refusal(world, duration_s=8.0) == "clip_too_short"
    assert refusal(world, duration_s=239 / 30) == "clip_too_short"
    assert add(world, duration_s=238 / 30)["state"] == "placeholder"


# ── 6, 7, 8: the clips change ───────────────────────────────────────────────────


def test_6_a_reorder_turns_it_off_and_back_on_and_it_never_moves(world):
    group_id = playing(world)
    save(world)
    a, b, c = slots(world)
    assert overlay(save_timeline(world, [b, a, c])) == []
    [view] = views(world)
    assert (view["state"], view["code"], view["needs_review"]) == ("off", "not_neighbours", False)
    assert "next to each other" in view["message"]
    # The pair moves together: the effect goes with its own cut.
    assert overlay(save_timeline(world, [c, a, b]))[0].timeline_start == pytest.approx(7.0)
    assert list(stored(world)) == [group_id]


def test_6_an_unsaved_reorder_is_judged_before_any_save(world):
    group_id = playing(world)
    save(world)
    a, b, c = slots(world)
    phone.write(world, timeline_slots=[b, a, c])
    assert views(world)[0]["code"] == "not_neighbours"
    ask = {"group_id": group_id, "duration_s": 1.0}
    assert refusal(world, cut_effects.change_cut_effect, **ask) == "not_neighbours"
    # The cut that is there now can hold another one.
    ids = {"left_slot_id": b["slot_id"], "right_slot_id": a["slot_id"]}
    assert move(world, cut_effects.add_cut_effect, duration_s=2.0, **ids)["cut_s"] == 4.0
    assert len(overlay(recipe(world))) == 1  # nothing was saved


def test_6_a_deleted_clip_keeps_the_record(world):
    group_id = playing(world)
    save(world)
    rows = slots(world)
    gone = rows[1]["slot_id"]
    answer = send(
        world,
        timeline_slots=[rows[0], {**rows[1], "removed": True}, rows[2]],
        deletions=[{"kind": "clip", "id": gone}],
        effect_groups=list(drafted(world).values()),
    )
    assert answer.status_code == 200, answer.text
    assert overlay(recipe(world)) == []
    assert list(stored(world)) == [group_id]
    assert views(world)[0]["code"] == "clip_missing"


@pytest.mark.parametrize("song", [True, False])
def test_6_an_earlier_edit_never_moves_it_to_another_cut(world, song):
    """Talking names its clips by position, and a cut there would shift them. A Montage does not:
    its clip ids outlive reorder, split and deletion on both clocks a Montage is saved on."""
    if song:
        pin(world, montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    version = None if song else 2
    group_id = playing(world, left=1)
    placement = drafted(world)[group_id]["placement"]
    save(world, text_elements=[])
    a, b, c = slots(world)
    half = a["duration_s"] / 2
    halves = [{**a, "duration_s": half}, {**a, "in_s": a["in_s"] + half, "duration_s": half}]
    halves[1].update(slot_id=None, parent_segment_id=a["slot_id"])
    for row in halves:
        row.pop("source_end_s", None)
    split = save(world, timeline_slots=[*halves, b, c], editor_state_version=version)
    at = overlay(split)[0].timeline_start
    assert len(split.tracks[0].clips) == 4 and at == pytest.approx(recipe_cut(split, c) - 1)

    rows = [row for row in slots(world) if row["slot_id"] in (b["slot_id"], c["slot_id"])]
    without = save(
        world,
        timeline_slots=rows,
        deletions=[] if song else [{"kind": "clip", "id": a["slot_id"]}],
        editor_state_version=version,
    )
    assert overlay(without)[0].timeline_start == pytest.approx(recipe_cut(without, c) - 1)
    assert stored(world)[group_id]["placement"] == placement
    assert drafted(world)[group_id]["placement"] == placement


def test_6_splitting_the_clip_before_the_cut_turns_it_off(world):
    """The part beside the cut is a new clip, so the two named clips are not neighbours."""
    playing(world)
    save(world)
    a, b, c = slots(world)
    halves = [{**a, "duration_s": 2.0}, {**a, "in_s": a["in_s"] + 2.0, "duration_s": 2.0}]
    halves[1].update(slot_id=None, parent_segment_id=a["slot_id"])
    for row in halves:
        row.pop("source_end_s", None)
    assert overlay(save_timeline(world, [*halves, b, c])) == []
    assert views(world)[0]["code"] == "not_neighbours"


def recipe_cut(made: Any, right: dict[str, Any]) -> float:
    return next(c.timeline_start for c in made.tracks[0].clips if c.id == right["slot_id"])


def test_6_a_talking_edit_whose_clip_ids_are_positions_is_refused(monkeypatch):
    talking = cutaway_chain.start(monkeypatch)
    phone.allow_editing(monkeypatch)
    phone.switch_on(talking, monkeypatch)
    try:
        ids = {"left_slot_id": "slot-0", "right_slot_id": "slot-1", "duration_s": 1.0}
        assert refusal(talking, cut_effects.add_cut_effect, **ids) == "not_a_montage"
    finally:
        cutaway_chain.finish(talking)


@pytest.mark.parametrize("song", [True, False])
def test_6_it_goes_when_both_clips_are_gone_and_undo_brings_it_back(world, song):
    if song:
        pin(world, montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    version = None if song else 2
    playing(world)
    save(world)
    before = drafted(world)
    rows = slots(world)
    for kept, left in ((1, 1), (2, 0)):
        gone = [row["slot_id"] for row in slots(world) if row not in rows[kept:]]
        ids = {row["slot_id"] for row in rows[kept:]}
        save(
            world,
            timeline_slots=[row for row in slots(world) if row["slot_id"] in ids],
            deletions=[] if song else [{"kind": "clip", "id": slot_id} for slot_id in gone],
            editor_state_version=version,
        )
        assert len(stored(world)) == left
    if not song:  # only a Save of version 2 is a step that Undo can take back
        assert drafted(world) == {}
        assert phone.undo(world).status_code == 200
        assert drafted(world) == before


@pytest.mark.parametrize("old_timeline", [False, True])
def test_6_a_group_on_a_guided_clip_follows_that_clip(world, old_timeline):
    """A guided Montage keeps its clips in its revision. A timeline from before says nothing."""
    pin(world, montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    if old_timeline:
        montage._set_variant(world.edit, ai_timeline={"slots": [{"slot_id": "long-gone"}]})
    rows = slots(world)
    group = group_on(rows[2]["slot_id"])
    lanes = {"timeline_slots": rows, "effect_groups": [group], "editor_state_version": None}
    answer = send(world, **lanes)
    assert answer.status_code == 200, answer.text
    assert list(stored(world)) == ["title"]
    save(world, timeline_slots=slots(world)[:2], editor_state_version=None)
    assert stored(world) == {}


def test_6_a_chat_turn_reads_the_clips_of_the_unsaved_guided_draft(world):
    """A turn settles the groups against the clips it sees, not those of the last Save."""
    pin(world, montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    save(world, timeline_slots=slots(world), editor_state_version=None)
    rows = slots(world)
    added = {**rows[2], "slot_id": "added", "parent_segment_id": rows[2]["slot_id"]}
    group = {
        **group_on("added"),
        "takes": [
            {
                "id": "take",
                "state": "accepted",
                "asset_id": "clip-2",
                "sha256": "0" * 64,
                "duration_s": 3.0,
                "provider": "fal",
                "model": "m",
            }
        ],
    }
    payload = {"timeline_slots": [*rows[:2], added], "effect_groups": [group]}
    job = montage_job(world)
    seen = project_editor_draft(job.assembly_plan["variants"][0], payload, job=job)
    assert seen["effect_groups"][0]["active_take_id"] == "take"


def montage_job(world: Any) -> Any:
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    return load_job(world.edit)


def group_on(slot_id: str) -> dict[str, Any]:
    return {
        "id": "title",
        "version": 1,
        "kind": "illustrated_title",
        "placement": {"type": "segment"},
        "children": [
            {
                "id": "picture",
                "role": "picture",
                "ref": {"lane": "timeline_slots", "row_id": slot_id},
            }
        ],
    }


def test_7_a_trim_at_the_cut_makes_the_take_stale_and_one_far_away_does_not(world):
    playing(world)
    save(world)
    rows = slots(world)
    # The far end of the right clip: the pictures around the cut are the same.
    far = copy.deepcopy(rows)
    far[1]["duration_s"] = 3.0
    far[1].pop("source_end_s", None)
    assert len(overlay(save_timeline(world, far))) == 1
    near = slots(world)
    near[1]["in_s"] = float(near[1]["in_s"]) + 0.5
    near[1].pop("source_end_s", None)
    near[1]["duration_s"] = 2.5
    assert overlay(save_timeline(world, near)) == []
    [view] = views(world)
    assert (view["code"], view["needs_review"]) == ("take_stale", True)


def test_7_another_source_in_the_same_place_makes_the_take_stale(world):
    playing(world)
    save(world)
    rows = slots(world)
    rows[1]["clip_index"] = rows[2]["clip_index"]
    rows[1].pop("source_gcs_path", None)
    assert overlay(save_timeline(world, rows)) == []
    assert views(world)[0]["code"] == "take_stale"


@pytest.mark.parametrize("start", [0.0, 0.2, None])
def test_8_a_take_ordered_before_the_first_timeline_save_still_plays_after_it(world, start):
    durations = montage._beat_durations(start or 0.0, (4.0, 8.0, 12.0))
    pin(world, durations, song_start=start)
    playing(world, left=1)
    assert len(overlay(save(world))) == 1  # on the approved millisecond clock
    # With the creator's own song the clips keep the guided clock, which version 2 cannot save.
    version = 2 if start is None else None
    after = save(world, timeline_slots=slots(world), editor_state_version=version)
    assert len(overlay(after)) == 1  # on whole frames
    assert views(world)[0]["state"] == "playing"


# ── 9: drafts ───────────────────────────────────────────────────────────────────


def test_9_undo_and_reopen_bring_back_exactly_what_was_there(world):
    group_id = playing(world)
    before = drafted(world)
    move(world, cut_effects.change_cut_effect, group_id=group_id, duration_s=1.0)
    assert views(world)[0]["code"] == "take_stale"
    assert phone.undo(world).status_code == 200
    assert drafted(world) == before and views(world)[0]["state"] == "playing"
    move(world, cut_effects.remove_cut_effect, group_id=group_id)
    assert drafted(world) == {} and views(world) == []
    assert phone.undo(world).status_code == 200
    assert drafted(world) == before


def test_9_a_save_that_fails_halfway_leaves_the_video_and_the_draft(world, monkeypatch):
    playing(world)
    saved, plan = recipe(world), phone.variant(world)
    draft = drafted(world)

    def dies(*_args: Any, **_options: Any) -> None:
        raise RuntimeError("the machine went away")

    with monkeypatch.context() as broken:
        broken.setattr(effect_groups, "put_on_variant", dies)
        with pytest.raises(RuntimeError):
            send(world, effect_groups=list(draft.values()))
    assert (recipe(world), phone.variant(world), drafted(world)) == (saved, plan, draft)
    assert len(overlay(save(world))) == 1


def test_9_a_recipe_the_phone_s_checks_refuse_costs_the_effect_and_not_the_save(world, monkeypatch):
    playing(world)
    from app.services import phone_editor

    check = phone_editor.validate_phone_pilot_recipe

    def strict(made: Any, **options: Any) -> None:
        if overlay(made):
            raise ValueError("this phone draws no overlay")
        check(made, **options)

    monkeypatch.setattr(phone_editor, "validate_phone_pilot_recipe", strict)
    assert overlay(save(world)) == []
    states = phone.variant(world)[cut_effects.STATE_FIELD]["states"]
    assert [row["code"] for row in states] == ["not_supported"]


# ── 10, 12, 14: who saves ───────────────────────────────────────────────────────


def test_10_an_older_app_exports_the_plain_cut_and_keeps_the_effect(world):
    group_id = playing(world)
    assert len(overlay(save(world))) == 1
    world.features = phone.OLD_BUILD
    old = save(world, text_elements=phone.sections(world)["text_elements"])
    assert overlay(old) == [] and list(stored(world)) == [group_id]
    assert refusal(world, supported=False) == "unsupported_client"
    # Nothing but the app changed, and its Save makes the video with the effect again.
    world.features = phone.NEW_BUILD
    assert len(overlay(save(world))) == 1


def test_10_switched_off_the_plain_cut_plays(world, monkeypatch):
    group_id = playing(world)
    save(world)
    monkeypatch.setattr(settings, "effect_groups_enabled", False)
    assert overlay(save(world, text_elements=phone.sections(world)["text_elements"])) == []
    assert list(stored(world)) == [group_id]
    assert refusal(world) == "effect_groups_disabled"


@pytest.mark.parametrize(("named", "plays"), [(["effectGroups"], 1), ([], 0)])
def test_12_a_chat_save_plays_what_the_phone_s_does(world, named, plays):
    """The approving app decides, as the phone's own build does in its Save."""
    group_id = playing(world)
    saved = phone.save_from_chat(world, result={APPROVAL_CLIENT_FEATURES_FIELD: named})
    assert saved is not None
    assert len(overlay(recipe(world))) == plays
    assert list(stored(world)) == [group_id]


def test_14_the_file_s_address_stays_on_the_server(world):
    from app.services.public_assembly_plan import _is_private_key

    playing(world)
    save(world)
    [path] = [v["gcs_path"] for v in phone.variant(world)[cut_effects.STATE_FIELD]["visuals"]]
    assert _is_private_key(cut_effects.STATE_FIELD)
    answer = world.http("GET", f"/plan-items/{world.edit.item_id}/variants")
    assert path not in answer.text
    seen = [recipe(world).model_dump(mode="json"), phone.read(world), timeline(world), views(world)]
    assert path not in json.dumps(seen)


# ── 13: words ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("language", "says"), [("tr", "Klip"), ("de", "Clips"), ("en", "clips")])
def test_13_a_refusal_has_a_code_and_the_chat_s_language(world, language, says):
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        thread.state = {**(thread.state or {}), "reply_language": language}
        db.commit()
    with pytest.raises(cut_effects.CutEffectRefused) as refused:
        add(world, duration_s=20.0)
    assert refused.value.code == "clip_too_short" and says in refused.value.message
    for code in cut_effects._WORDS:
        assert len({cut_effects.words(code, name) for name in ("en", "tr", "de")}) == 3
