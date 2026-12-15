"""``set_photo_placement``: chat moves photos on top of a video and back, one or many.

Failure modes written first (each is a test below):

* "put all photos on top" moves every full-screen photo; naming one moves only that one, and
  the others stay full-screen cuts in the same order;
* "make photo 2 full screen" after the move restores exactly that cut, drops exactly its card,
  leaves the other card over the same video (its time moves by the restored cut's length);
* a card the plan drew with no cut behind it cannot be brought back, and says so instead of
  being dropped or turned into a cut that never existed;
* a photo that is already where it is asked to be changes nothing and says so;
* an id that is not a photo of this edit is refused (a stale target), nothing compiles;
* the shipped name (`convert_sequential_photos_to_overlays`) still compiles a stored proposal;
* the model only sees the op and the per-photo list where the edit offers the lane;
* in a scoped plan-review turn a photo moves with its card or not at all: clips flagged applies
  both lanes, any other scope applies neither (never a removed cut with no card, nor a card
  over a restored cut), whether the op is filtered (layer 2) or slips past to the repair
  (layer 3).
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.kria import plan_review
from app.services.kria_editor_ops import (
    KriaEditorOpError,
    build_editor_snapshot,
    compile_editor_ops,
)
from tests.services._guided_timeline_fixtures import arm_guided
from tests.services.test_photo_timeline_duration import (  # noqa: F401  (fixture)
    _photo_chat_turn,
    mixed_guided_photos,
)

ON_TOP = {"op": "set_photo_placement", "placement": "overlay"}


@pytest.fixture
def native(monkeypatch, mixed_guided_photos):  # noqa: F811
    job, variant, revision = mixed_guided_photos
    variant.update(render_destination="device")
    import app.services.phone_rollout as rollout

    monkeypatch.setattr(rollout, "phone_timed_cards_supported", lambda: True)
    arm_guided(
        monkeypatch,
        revision,
        caps={
            "text_elements": True,
            "timeline": True,
            "clips": {"transitions": {"editable": True}},
            "visual_blocks": True,
        },
    )
    return job, variant, revision


def _removed(compiled) -> list[bool]:
    return [slot.removed for slot in compiled.payload.timeline_slots]


def _cards(compiled) -> list[tuple[str, float, float]]:
    return [
        (card["media_id"], card["start_s"], card["end_s"])
        for card in compiled.payload.phone_timed_cards
    ]


def _saved(job, variant, compiled):
    """The edit once the move is saved: the draft slots and cards the editor then reopens."""
    from app.services.kria_editor_ops import _variant_slots

    saved = copy.deepcopy(variant)
    rows = _variant_slots(saved, job)
    for row, slot in zip(rows, compiled.payload.timeline_slots, strict=True):
        row["removed"] = slot.removed
    saved["guided_draft_slots"] = rows
    saved["phone_timed_cards"] = [dict(card) for card in compiled.payload.phone_timed_cards]
    return saved


def test_all_photos_go_on_top_then_photo_two_comes_back_full_screen(native, monkeypatch):
    job, variant, _ = native
    first = compile_editor_ops(job, variant, [ON_TOP])
    assert _removed(first) == [False, True, False, True]
    assert _cards(first) == [("m1", 2.0, 4.0), ("m3", 0.0, 2.0)]

    # Save the move, as the editor does, then ask for the second photo back.
    saved = _saved(job, variant, first)
    snapshot = build_editor_snapshot(job, saved)
    assert snapshot["timed_overlay_repair"]["photos"] == [
        {"media_id": "m1", "placement": "overlay"},
        {"media_id": "m3", "placement": "overlay"},
    ]
    back = compile_editor_ops(
        job, saved, [{"op": "set_photo_placement", "placement": "full_screen", "media_ids": ["m3"]}]
    )
    assert _removed(back) == [False, True, False, False]
    # Photo 1's card still sits over the same video; the restored cut is 2 s long (m3's hold).
    assert [card[0] for card in _cards(back)] == ["m1"]
    assert back.payload.timeline_slots[3].duration_s == 2.0


def test_a_stored_full_screen_op_without_photo_ids_brings_every_card_back(native):
    """An op stored before the parser always named photos means every photo that can move."""
    job, variant, _ = native
    saved = _saved(job, variant, compile_editor_ops(job, variant, [ON_TOP]))
    back = compile_editor_ops(
        job, saved, [{"op": "set_photo_placement", "placement": "full_screen"}]
    )
    assert _removed(back) == [False, False, False, False]
    assert _cards(back) == []


def test_naming_one_photo_moves_only_that_photo(native):
    job, variant, _ = native
    one = compile_editor_ops(job, variant, [{**ON_TOP, "media_ids": ["m3"]}])
    assert _removed(one) == [False, False, False, True]
    assert [card[0] for card in _cards(one)] == ["m3"]


@pytest.mark.parametrize(
    "ops, reason",
    [
        ([{**ON_TOP, "media_ids": ["not-a-photo"]}], "stale_target"),
        ([{"op": "set_photo_placement", "placement": "full_screen"}], "capability_unavailable"),
        ([{"op": "set_photo_placement", "placement": "sideways"}], "invalid_value"),
        ([{**ON_TOP, "media_ids": []}], "invalid_value"),
        ([{**ON_TOP, "media_ids": ["m1", "m1"]}], "invalid_value"),
    ],
)
async def test_the_parser_refuses_what_cannot_apply_and_says_why(monkeypatch, native, ops, reason):
    response = await _photo_chat_turn(monkeypatch, native, "move the photos", ops)
    assert not response.ops
    assert response.outcome != "proposed"


async def test_a_card_the_plan_drew_has_no_cut_to_come_back_to(monkeypatch, native):
    job, variant, _ = native
    variant["phone_timed_cards"] = [
        {"id": "plan-card", "media_id": "plan-photo", "start_s": 0.0, "end_s": 1.0}
    ]
    snapshot = build_editor_snapshot(job, variant)
    assert {"media_id": "plan-photo", "placement": "fixed_overlay"} in snapshot[
        "timed_overlay_repair"
    ]["photos"]
    response = await _photo_chat_turn(
        monkeypatch,
        native,
        "make that photo full screen",
        [{"op": "set_photo_placement", "placement": "full_screen", "media_ids": ["plan-photo"]}],
        snapshot=snapshot,
    )
    assert not response.ops
    assert "full-screen" in response.reply or "full screen" in response.reply


def test_moving_a_photo_full_screen_never_splits_a_card_over_the_restore_point(native):
    job, variant, _ = native
    first = compile_editor_ops(job, variant, [ON_TOP])
    saved = _saved(job, variant, first)
    # A card that starts before the restored cut's place and ends after it.
    saved["phone_timed_cards"] = [
        {**card, "start_s": 0.5, "end_s": 3.0} for card in saved["phone_timed_cards"]
    ]
    with pytest.raises(KriaEditorOpError, match="split an overlay"):
        compile_editor_ops(
            job,
            saved,
            [{"op": "set_photo_placement", "placement": "full_screen", "media_ids": ["m1"]}],
        )


def test_a_stored_proposal_under_the_shipped_name_still_compiles(native):
    job, variant, _ = native
    old = compile_editor_ops(job, variant, [{"op": "convert_sequential_photos_to_overlays"}])
    new = compile_editor_ops(job, variant, [ON_TOP])
    assert _removed(old) == _removed(new)
    assert _cards(old) == _cards(new)


def test_the_model_sees_the_op_and_the_photo_list_only_where_the_lane_is_offered():
    snapshot = {
        "editor_ops_version": 2,
        "allowed_op_families": ["timed_overlay"],
        "timed_overlay_repair": {
            "convertible_images": 1,
            "existing_cards": 1,
            "photos": [
                {"media_id": "m1", "placement": "full_screen"},
                {"media_id": "m2", "placement": "overlay"},
            ],
        },
    }
    agent = EditCopilotAgent(None)
    prompt = agent.render_prompt(EditCopilotInput(utterance="Edit", variant_snapshot=snapshot))
    assert "set_photo_placement" in prompt
    assert "timed_overlay_photos: m1=full_screen, m2=overlay" in prompt
    closed = agent.render_prompt(
        EditCopilotInput(utterance="Edit", variant_snapshot={**snapshot, "allowed_op_families": []})
    )
    assert "set_photo_placement" not in closed and "timed_overlay_photos" not in closed


def test_a_card_after_the_restored_cut_moves_later_by_its_length_to_stay_over_the_same_video(
    native,
):
    job, variant, _ = native
    saved = _saved(job, variant, compile_editor_ops(job, variant, [ON_TOP]))
    kept = {"id": "late", "media_id": "m3", "start_s": 2.5, "end_s": 3.0}
    saved["phone_timed_cards"] = [
        *(c for c in saved["phone_timed_cards"] if c["media_id"] == "m1"),
        kept,
    ]
    back = compile_editor_ops(
        job,
        saved,
        [{"op": "set_photo_placement", "placement": "full_screen", "media_ids": ["m1"]}],
    )
    restored = back.payload.timeline_slots[1].duration_s
    assert _cards(back) == [("m3", round(2.5 + restored, 3), round(3.0 + restored, 3))]


def _bundle_state(compiled):
    return _removed(compiled), sorted(card[0] for card in _cards(compiled))


def test_two_ops_in_one_bundle_build_on_each_other_in_either_order(native):
    job, variant, _ = native
    one_then_other = compile_editor_ops(
        job, variant, [{**ON_TOP, "media_ids": ["m1"]}, {**ON_TOP, "media_ids": ["m3"]}]
    )
    assert _bundle_state(one_then_other) == ([False, True, False, True], ["m1", "m3"])

    # Back and on top again in one bundle: the photo is a card once, not a cut and a card.
    round_trip = compile_editor_ops(
        job,
        variant,
        [
            ON_TOP,
            {"op": "set_photo_placement", "placement": "full_screen", "media_ids": ["m3"]},
            {**ON_TOP, "media_ids": ["m3"]},
        ],
    )
    assert _bundle_state(round_trip) == ([False, True, False, True], ["m1", "m3"])

    full_then_top = compile_editor_ops(
        job,
        variant,
        [
            ON_TOP,
            {"op": "set_photo_placement", "placement": "full_screen", "media_ids": ["m1"]},
        ],
    )
    assert _bundle_state(full_then_top) == ([False, False, False, True], ["m3"])


def _device_job(monkeypatch):
    """The real phone job the shared-chat test saves through: one video, one admitted photo."""
    from app.config import settings
    from app.routes import generative_jobs as gj
    from app.services.phone_sources import PHONE_SOURCES_FIELD
    from tests.routes.test_phone_editor_media import admit_photo, media_job

    job, variant = media_job(monkeypatch)
    job.all_candidates = {"clip_paths": [job.assembly_plan[PHONE_SOURCES_FIELD][0]["proxy_path"]]}
    monkeypatch.setattr(settings, "kria_guided_timeline_ops", True)
    monkeypatch.setattr(settings, "phone_timed_cards_enabled", True)
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [
            *settings.phone_render_verified_features,
            "stillImages",
            "visualBlocks",
            "alphaOverlay",
            "audioMix",
        ],
    )
    admit_photo(variant)
    revision = gj._guided_v2_revision(job, variant)
    gj.prepare_editor_commit(
        job,
        "guided_story",
        gj.EditorCommitRequest(
            base_generation="first",
            guided_revision_number=revision["revision_number"],
            timeline_slots=[
                gj.TimelineSlotEdit(
                    slot_id=revision["segments"][0]["segment_id"],
                    clip_index=0,
                    in_s=0,
                    duration_s=3,
                ),
                gj.TimelineSlotEdit(clip_index=1, in_s=0, duration_s=1),
            ],
        ),
    )
    return job


def test_a_saved_move_reopens_with_the_photo_able_to_come_back_through_the_real_save(
    monkeypatch,
):
    from app.routes import generative_jobs as gj
    from app.services.device_render import device_status

    job = _device_job(monkeypatch)
    variant = job.assembly_plan["variants"][0]
    [photo] = [
        row["media_id"]
        for row in build_editor_snapshot(job, variant)["timed_overlay_repair"]["photos"]
    ]
    moved = compile_editor_ops(job, variant, [{**ON_TOP, "media_ids": [photo]}])
    gj.prepare_editor_commit(job, "guided_story", moved.payload)
    on_top = device_status(job, "guided_story").request.recipe
    assert any(track.id == "subtitled-overlays" and track.clips for track in on_top.tracks)

    # Reopen: the saved edit still lists the photo, as a card with a cut behind it.
    reopened = job.assembly_plan["variants"][0]
    snapshot = build_editor_snapshot(job, reopened)
    assert snapshot["timed_overlay_repair"]["photos"] == [
        {"media_id": photo, "placement": "overlay"}
    ]

    back = compile_editor_ops(
        job,
        reopened,
        [{"op": "set_photo_placement", "placement": "full_screen", "media_ids": [photo]}],
    )
    gj.prepare_editor_commit(job, "guided_story", back.payload)
    full = device_status(job, "guided_story").request.recipe
    assert not any(track.id == "subtitled-overlays" and track.clips for track in full.tracks)
    story = next(track for track in full.tracks if track.kind == "video")
    assert len(story.clips) == 2


FULL_SCREEN = {"op": "set_photo_placement", "placement": "full_screen"}
PHOTOS = ("m1", "m3")


def _where_each_photo_plays(job, variant, payload) -> dict[str, list[str]]:
    """The lanes each photo plays in once ``payload`` lands on ``variant``."""
    from app.services.kria_editor_ops import _variant_slots

    rows = _variant_slots(variant, job)
    removed = (
        [slot.removed for slot in payload.timeline_slots]
        if payload.timeline_slots is not None
        else [bool(row.get("removed")) for row in rows]
    )
    slots = [(row.get("media_id"), flag) for row, flag in zip(rows, removed, strict=True)]
    cards = (
        [card["media_id"] for card in payload.phone_timed_cards]
        if payload.phone_timed_cards is not None
        else [card["media_id"] for card in variant.get("phone_timed_cards") or []]
    )
    return {
        photo: [
            *(["cut"] if any(m == photo and not removed for m, removed in slots) else []),
            *(["card"] if photo in cards else []),
        ]
        for photo in PHOTOS
    }


@pytest.mark.parametrize("scope", [["clips"], ["clips", "overlays"], ["overlays"], ["look"]])
@pytest.mark.parametrize("direction", ["on_top", "full_screen"])
def test_a_scoped_turn_moves_a_photo_with_its_card_or_not_at_all(native, scope, direction):
    job, variant, _ = native
    if direction == "full_screen":
        variant = _saved(job, variant, compile_editor_ops(job, variant, [ON_TOP]))
    op = ON_TOP if direction == "on_top" else FULL_SCREEN
    owned = "clips" in scope

    kept, dropped = plan_review.filter_ops_to_scope([op], {}, scope)
    assert (kept, dropped) == (
        ([op], []) if owned else ([], [{"op": op["op"], "section": "clips"}])
    )

    compiled = compile_editor_ops(job, variant, [op])
    repaired, report = plan_review.repair_compiled(compiled, scope)
    moved = _where_each_photo_plays(job, variant, repaired.payload)
    assert all(len(lanes) == 1 for lanes in moved.values()), moved
    assert bool(report) is not owned
    untouched = SimpleNamespace(timeline_slots=None, phone_timed_cards=None)
    expected = compiled.payload if owned else untouched
    assert moved == _where_each_photo_plays(job, variant, expected)
