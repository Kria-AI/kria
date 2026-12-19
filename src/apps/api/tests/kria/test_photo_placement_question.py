"""The "which photos go on top of a video?" card: asked once, answered per photo.

Failure modes written first (each is a test below):

* asked when it cannot be honoured: no photo, no video to cover, a voiceover, overlays not
  drawable (timed-cards capability off), brief binding off, the choice or clip-question flag off;
* asked although the creator already said: a global rule, or any photo's own rule;
* asked twice: after a tap, after "None", after the card was ignored (the thread holds it);
* the card is wrong: a category other than the one `photo_overlay` row, a photo suggested, a
  non-photo offered, helper copy riding the payload;
* the answer is lost or misread: a tap of photo 2 must make photo 2 a card and the others full
  screen; "None" and skip must record every offered photo as full screen (so it is never
  re-asked); an answer for another question, or one older than the creator's latest message,
  must record nothing; a tapped id outside the offer must not become a rule;
* the answer is written twice, or one reply row per photo ("None" on three photos is one row);
* the recorded answer does not reach the render: a recipe with 1 timed card + 2 stills, and the
  plan card showing exactly the 2 stills.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents._schemas.creator_agent import (
    CapabilityAvailability,
    CreatorMediaRef,
    ResolvedCreatorManifest,
)
from app.config import settings
from app.kria import planner
from app.kria.brief import BriefRequirement, CreativeBrief, apply_updates
from app.kria.photo_placement import resolve_photo_uses
from app.kria.photo_placement_ask import (
    PHOTO_OVERLAY_KEY,
    photo_overlay_answer,
    photo_overlay_question,
    photo_placement_updates,
)
from tests.kria.test_photo_per_photo_placement import PHOTOS, ROW, _plan, _stills

STRATEGY = {"edit_format": "montage", "media_scope": "all"}


def _manifest(
    *,
    photos=PHOTOS,
    videos=("clip-a", "clip-b", "clip-c"),
    cards: bool = True,
    voiceover: bool = False,
) -> ResolvedCreatorManifest:
    return ResolvedCreatorManifest(
        item_id="item-1",
        edit_format="montage",
        render_program="guided",
        has_voiceover=voiceover,
        media=[
            *(CreatorMediaRef(media_id=v, kind="video") for v in videos),
            *(CreatorMediaRef(media_id=p, kind="image") for p in photos),
        ],
        capabilities={
            "timed_cards": (
                CapabilityAvailability(available=True)
                if cards
                else CapabilityAvailability(available=False, reason_code="x", reason="x")
            )
        },
        context_hash="b" * 64,
        manifest_hash="a" * 64,
    )


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(settings, "kria_choice_questions_enabled", True)
    monkeypatch.setattr(settings, "kria_clip_selection_questions_enabled", True)


def _ask(*, manifest=None, brief=None, events=(), brief_on=True, strategy=STRATEGY):
    return photo_overlay_question(
        strategy=strategy,
        manifest=manifest or _manifest(),
        brief=brief,
        brief_on=brief_on,
        events=events,
    )


def _rule(scope: str, placement: str) -> BriefRequirement:
    return BriefRequirement(
        id=f"r-{abs(hash(scope))}"[:24],
        kind="style",
        scope=scope,
        description="x",
        facts={"photo_placement": placement},
    )


def _asked(card):
    return ("assistant", {"turn_value": "question", "clip_question": card})


def _tap(card, *media_ids, none: bool = False, skipped: bool = False):
    answers = (
        []
        if none or skipped or not media_ids
        else [{"key": PHOTO_OVERLAY_KEY, "media_ids": list(media_ids)}]
    )
    return (
        "user",
        {
            "clip_selection": {
                "question_id": card["question_id"],
                "answers": answers,
                "none_keys": [PHOTO_OVERLAY_KEY] if none else [],
                "skipped": skipped,
            }
        },
    )


# ----------------------------------------------------------------------- the card


def test_three_videos_and_three_photos_ask_one_card_with_the_photos_and_nothing_picked():
    heading, card = _ask()

    assert heading
    [category] = card["categories"]
    assert category["op"] == "photo_overlay"
    assert category["key"] == PHOTO_OVERLAY_KEY
    assert category["candidate_media_ids"] == PHOTOS
    assert category["suggested_media_ids"] == []
    assert category["label"] == "On top of a video"
    # No helper copy rides the card (the app shows the heading and the label only).
    assert not {"helper", "hint", "subtitle", "description", "footer"} & set(card)
    assert not {"helper", "hint", "subtitle", "description"} & set(category)


@pytest.mark.parametrize(
    "case",
    ["no_photo", "no_video", "voiceover", "cards_off", "brief_off", "choice_off", "clips_off"],
)
def test_the_card_is_not_asked_when_it_cannot_be_honoured(monkeypatch, case):
    kwargs: dict = {}
    if case == "no_photo":
        kwargs["manifest"] = _manifest(photos=())
    elif case == "no_video":
        kwargs["manifest"] = _manifest(videos=())
    elif case == "voiceover":
        kwargs["manifest"] = _manifest(voiceover=True)
        kwargs["strategy"] = {**STRATEGY, "audio_strategy": "voiceover"}
    elif case == "cards_off":
        kwargs["manifest"] = _manifest(cards=False)
    elif case == "brief_off":
        kwargs["brief_on"] = False
    elif case == "choice_off":
        monkeypatch.setattr(settings, "kria_choice_questions_enabled", False)
    elif case == "clips_off":
        monkeypatch.setattr(settings, "kria_clip_selection_questions_enabled", False)

    assert _ask(**kwargs) is None


def test_a_visual_video_is_not_a_base_video_to_put_a_card_over():
    only_visual = _manifest(videos=("asset-vvvv0000-clip",))
    assert _ask(manifest=only_visual) is None


def test_a_prompt_that_said_where_photos_go_is_not_asked_again():
    for rule in (
        _rule("global", "overlay"),
        _rule("global", "sequence"),
        _rule(f"clip:{PHOTOS[1]}", "overlay"),
        _rule(f"clip:{PHOTOS[2]}", "sequence"),
    ):
        brief = CreativeBrief(version=1, requirements=[rule])
        assert _ask(brief=brief) is None, rule.scope


def test_the_card_is_asked_once_whether_it_was_tapped_skipped_or_ignored():
    _, card = _ask()
    for events in (
        [_asked(card)],
        [_asked(card), _tap(card, PHOTOS[1])],
        [_asked(card), _tap(card, none=True)],
        [_asked(card), _tap(card, skipped=True)],
        [_asked(card), ("user", {}), ("assistant", {})],
    ):
        assert _ask(events=events) is None


# ---------------------------------------------------------------------- the answer


def test_a_tap_on_photo_two_puts_photo_two_on_top_and_leaves_the_others_full_screen():
    _, card = _ask()
    answer = photo_overlay_answer([_asked(card), _tap(card, PHOTOS[1])])

    assert answer.overlay_ids == (PHOTOS[1],)
    assert answer.sequence_ids == (PHOTOS[0], PHOTOS[2])
    updates = photo_placement_updates(answer, None)
    brief = apply_updates(None, updates, source_turn_id="t")
    uses = {u.media_id: u.placement for u in resolve_photo_uses(brief, PHOTOS)}
    assert uses == {PHOTOS[0]: "sequence", PHOTOS[1]: "overlay", PHOTOS[2]: "sequence"}


def test_none_and_skip_record_every_photo_full_screen_so_the_card_never_returns():
    _, card = _ask()
    for tap in (_tap(card, none=True), _tap(card, skipped=True), _tap(card)):
        events = [_asked(card), tap]
        answer = photo_overlay_answer(events)
        assert answer.overlay_ids == ()
        brief = apply_updates(None, photo_placement_updates(answer, None), source_turn_id="t")
        assert {u.placement for u in resolve_photo_uses(brief, PHOTOS)} == {"sequence"}
        assert len(brief.live()) == 3
        assert _ask(brief=brief, events=events) is None


def test_the_answer_is_read_only_on_the_turn_that_gives_it():
    _, card = _ask()
    assert (
        photo_overlay_answer([_asked(card), _tap(card, PHOTOS[0]), ("user", {"text": "x"})]) is None
    )
    assert photo_overlay_answer([_asked(card)]) is None
    other = {**card, "question_id": "someone-else"}
    assert photo_overlay_answer([_asked(card), _tap(other, PHOTOS[0])]) is None
    pick = {"clip_selection": {"question_id": "q1", "answers": [], "none_keys": []}}
    assert (
        photo_overlay_answer(
            [
                (
                    "assistant",
                    {
                        "clip_question": {
                            "question_id": "q1",
                            "categories": [
                                {
                                    "key": "include:laundry",
                                    "op": "include",
                                    "candidate_media_ids": ["c1"],
                                }
                            ],
                        }
                    },
                ),
                ("user", pick),
            ]
        )
        is None
    )


def test_a_tapped_id_outside_the_offer_never_becomes_a_rule():
    _, card = _ask()
    answer = photo_overlay_answer([_asked(card), _tap(card, "asset-zzzz9999-photo", PHOTOS[0])])
    assert answer.overlay_ids == (PHOTOS[0],)
    assert "asset-zzzz9999-photo" not in answer.sequence_ids


def test_a_none_answer_is_one_reply_row_not_one_per_photo():
    from app.kria.brief_checks import build_receipts, reply_from_receipts

    _, card = _ask()
    answer = photo_overlay_answer([_asked(card), _tap(card, none=True)])
    brief = apply_updates(None, photo_placement_updates(answer, None), source_turn_id="7")
    receipts = build_receipts(brief.live(), _facts(_plan(brief).record()), include_unchecked=True)
    reply = reply_from_receipts(brief, receipts)

    assert reply.count("Photos full screen") == 1, reply


def test_the_same_answer_twice_writes_nothing_new():
    _, card = _ask()
    answer = photo_overlay_answer([_asked(card), _tap(card, PHOTOS[1])])
    brief = apply_updates(None, photo_placement_updates(answer, None), source_turn_id="t")

    assert photo_placement_updates(answer, brief) == ()


def _facts(record):
    from app.kria.brief_checks import plan_facts_from_unified_montage

    return plan_facts_from_unified_montage(record)


# --------------------------------------------------------------- planner plumbing


async def test_the_planner_records_the_tap_on_the_turn_that_carries_it(monkeypatch):
    _, card = _ask()
    events = [_asked(card), _tap(card, PHOTOS[1])]
    monkeypatch.setattr(planner, "AsyncSession", object)
    monkeypatch.setattr(planner, "_load_thread_events", AsyncMock(return_value=events))

    updates = await planner._with_photo_placement_answer(SimpleNamespace(), uuid.uuid4(), None, ())

    assert {u.scope for u in updates} == {f"clip:{p}" for p in PHOTOS}
    assert [u.facts["photo_placement"] for u in updates].count("overlay") == 1
    monkeypatch.setattr(settings, "kria_clip_selection_questions_enabled", False)
    assert (
        await planner._with_photo_placement_answer(SimpleNamespace(), uuid.uuid4(), None, ()) == ()
    )


async def test_the_gate_asks_the_card_before_approval_and_not_again_after_the_answer(
    monkeypatch,
):
    from tests.kria.test_kri775_merope_m2_replay import (
        CREATOR_ID,
        THREAD_ID,
        planned_turn,
        prod_flags,
    )

    prod_flags(monkeypatch)
    render = {
        "strategy": {"edit_format": "montage", "media_scope": "all"},
        "draft_reply": "Here is the montage.",
        "media_snapshot": {
            "clip_assignments": [
                {"media_id": v, "kind": "video", "duration_s": 20.0, "has_audio": True}
                for v in ("clip-a", "clip-b", "clip-c")
            ]
        },
    }
    planned = planned_turn(render)
    from dataclasses import replace

    planned = replace(planned, brief_manifest=_manifest())
    thread: list = []
    monkeypatch.setattr(planner, "load_latest_brief", AsyncMock(return_value=None))
    monkeypatch.setattr(
        planner, "_load_thread_events", AsyncMock(side_effect=lambda *a, **k: thread)
    )

    async def gate():
        return await planner._gate_unresolved_choices(
            SimpleNamespace(), planned, thread_id=THREAD_ID, creator_id=CREATOR_ID
        )

    first = await gate()
    assert first.plan.mode == "respond"
    card = first.plan.clip_question
    assert card is not None and card["categories"][0]["op"] == "photo_overlay"

    thread.extend([_asked(card), _tap(card, none=True)])
    again = await gate()
    assert again.plan.clip_question is None


# ------------------------------------------------------------ from tap to the render


def test_photo_two_on_top_renders_one_timed_card_and_two_stills_and_the_plan_card_agrees():
    from app.services.creator_render_contract import _edit_visuals

    _, card = _ask()
    answer = photo_overlay_answer([_asked(card), _tap(card, PHOTOS[1])])
    brief = apply_updates(None, photo_placement_updates(answer, None), source_turn_id="t")

    plan = _plan(brief)
    record = plan.record()
    assert [pin["media_id"] for pin in record["photo_overlay_pins"]] == [ROW[1]]
    assert _stills(plan) == [ROW[0], ROW[2]]
    snapshot = {"visuals": [{"media_id": p, "kind": "image"} for p in PHOTOS]}
    shown = [r["media_id"] for r in _edit_visuals(snapshot, STRATEGY, brief=brief)]
    assert shown == [PHOTOS[0], PHOTOS[2]]


def test_a_none_answer_renders_three_stills_and_no_card():
    _, card = _ask()
    answer = photo_overlay_answer([_asked(card), _tap(card, none=True)])
    brief = apply_updates(None, photo_placement_updates(answer, None), source_turn_id="t")

    plan = _plan(brief)
    assert plan.record()["photo_overlay_pins"] == []
    assert sorted(_stills(plan)) == sorted(ROW)


# ------------------------------------------------------------------ rollout flags


@pytest.mark.parametrize(
    "flag",
    ["phone_timed_cards_enabled", "media_overlays_enabled", "verified_features"],
)
def test_the_real_manifest_asks_only_while_every_timed_card_flag_is_on(monkeypatch, flag):
    """The card cannot fire where a card cannot render: the rollout flags are its only gate."""
    from tests.services.test_creator_capabilities import _enable_timed_cards, _timed_manifest

    _enable_timed_cards(monkeypatch)
    manifest = _timed_manifest(monkeypatch)
    # The pool's one photo and the phone video are what the edit holds.
    assert _ask(manifest=manifest) is not None

    if flag == "verified_features":
        monkeypatch.setattr(settings, "phone_render_verified_features", [])
    else:
        monkeypatch.setattr(settings, flag, False)
    assert _ask(manifest=_timed_manifest(monkeypatch)) is None


# ------------------------------------------------------------- the live answer turn


async def test_the_answering_turn_records_the_per_photo_facts_and_the_next_turn_does_not_ask(
    monkeypatch,
):
    """Through `plan_live_turn` (the real answer-turn path): the tap becomes three adds."""
    from tests.kria.test_planner_editor_target_miss import _wire_real

    db, item, creator_id, runs, _copilot = _wire_real(
        monkeypatch, render_status="ready", binding=True
    )
    _, card = _ask()
    events = [_asked(card), _tap(card, PHOTOS[1])]
    monkeypatch.setattr(planner, "AsyncSession", object)
    monkeypatch.setattr(planner, "_load_thread_events", AsyncMock(return_value=events))

    result = await planner.plan_live_turn(
        db,
        thread_id=uuid.uuid4(),
        item_id=item._fields["id"],
        creator_id=creator_id,
        user_message="On top of a video: photo 2",
        answers_clip_question=True,
    )

    ours = [u for u in result.brief_updates if u.facts.get("photo_placement")]
    assert {u.scope for u in ours} == {f"clip:{p}" for p in PHOTOS}
    assert sorted(u.facts["photo_placement"] for u in ours) == ["overlay", "sequence", "sequence"]
    assert len(runs) == 1  # the Main Creator re-planned; nothing refused the answer
    assert "couldn't match" not in (result.plan.response or "")
    brief = apply_updates(None, ours, source_turn_id="t")
    assert _ask(brief=brief, events=events) is None
