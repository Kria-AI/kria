""" "Yes, just the clips" is recorded by the answer path, not left to the brief extractor.

A phone montage whose pick holds Visuals media the phone cannot draw is refused with "Should I
make it with just this project's clips?". The creator's yes used to be a new message the brief
extractor had to turn into a typed ``only_media_kind: video`` ask; when it did not, the next plan
picked the same media and was refused again. Failure modes written first:

* the refusal offers no answer the server can read (buttons / typed yes);
* a tap or a typed yes is not recorded as the typed "video clips only" ask;
* the other button, a plain message, or another question's tap records it anyway;
* the consent is recorded but the strategy still picks the media, so the refusal comes back;
* the ask is recorded twice, or over a clips-only ask the brief already holds.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.agents._schemas.creator_agent import CreativeStrategy
from app.kria import planner
from app.kria.brief import BriefUpdate, apply_updates
from app.kria.clip_scope import apply_clips_only
from app.kria.select_asks import only_video_ask
from app.kria.strategy_policy import RefusedStrategy, check_strategy_for_runtime_v2
from app.services import creator_capabilities as capabilities
from app.services.choice_questions import (
    PHONE_MEDIA_REASON,
    match_open_choice,
    phone_media_clips_accepted,
    phone_media_clips_question,
    simpler_version_question,
)

pytestmark = pytest.mark.journey("kri-598-voiceover-planner")

DB = SimpleNamespace()


def _manifest(monkeypatch):
    monkeypatch.setattr(capabilities.settings, "phone_render_verified_features", [])
    monkeypatch.setattr(capabilities.settings, "media_overlays_enabled", True)
    return capabilities.resolve_creator_manifest(
        item_id="item-phone",
        edit_format="montage",
        media=[
            {"media_id": "phone-a", "kind": "video"},
            {"media_id": "phone-b", "kind": "video"},
            {"media_id": "asset-photo", "kind": "image"},
            {"media_id": "asset-clip", "kind": "video"},
        ],
        phone_source_media_ids=["phone-a", "phone-b"],
        phone_rendering_allowed=True,
    )


def _picks_the_photo() -> CreativeStrategy:
    return CreativeStrategy(
        media_scope="selected", selected_media_ids=["phone-a", "phone-b", "asset-photo"]
    )


def _asked(question: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return "assistant", {"turn_value": "question", "choice_question": question}


def _tap(question: dict[str, Any], option: str) -> tuple[str, dict[str, Any]]:
    return "user", {
        "choice_selection": {"question_id": question["question_id"], "option_key": option}
    }


def _thread(monkeypatch, events) -> None:
    monkeypatch.setattr(planner, "AsyncSession", object)  # DB is a bare namespace
    monkeypatch.setattr(planner, "_load_thread_events", AsyncMock(return_value=events))
    monkeypatch.setattr(planner.settings, "kria_choice_questions_enabled", True)


def test_the_question_names_two_answers_and_reads_a_typed_yes() -> None:
    question = phone_media_clips_question()

    assert question["conflict"] == PHONE_MEDIA_REASON
    assert {o["key"] for o in question["options"]} == {"just_clips", "change_request"}
    for typed in ("yes", "evet", "Yes please", "just the clips"):
        assert match_open_choice(question, typed) == "just_clips", typed
    assert match_open_choice(question, "make it spicier") is None


def test_acceptance_is_this_turns_tap_on_this_question_only() -> None:
    question = phone_media_clips_question()

    assert phone_media_clips_accepted([_asked(question), _tap(question, "just_clips")])
    assert not phone_media_clips_accepted([_asked(question), _tap(question, "change_request")])
    assert not phone_media_clips_accepted([_asked(question), ("user", {})])
    assert not phone_media_clips_accepted([_asked(question)])
    other = simpler_version_question(("target_duration_s",))
    assert not phone_media_clips_accepted([_asked(other), _tap(other, "simpler_version")])
    # An older tap is not this turn's: a message came after it.
    assert not phone_media_clips_accepted(
        [_asked(question), _tap(question, "just_clips"), ("user", {})]
    )


def test_the_refusal_is_the_one_the_buttons_answer(monkeypatch) -> None:
    refused = check_strategy_for_runtime_v2(_manifest(monkeypatch), _picks_the_photo())

    assert isinstance(refused, RefusedStrategy)
    assert refused.code == PHONE_MEDIA_REASON
    monkeypatch.setattr(planner.settings, "kria_choice_questions_enabled", True)
    assert planner._refusal_choice_question(refused)["conflict"] == PHONE_MEDIA_REASON
    monkeypatch.setattr(planner.settings, "kria_choice_questions_enabled", False)
    assert planner._refusal_choice_question(refused) is None


async def test_a_tap_records_the_typed_clips_only_ask(monkeypatch) -> None:
    question = phone_media_clips_question()
    _thread(monkeypatch, [_asked(question), _tap(question, "just_clips")])

    updates = await planner._with_just_clips_consent(DB, uuid.uuid4(), None, ())

    assert len(updates) == 1
    recorded = apply_updates(None, updates, source_turn_id=None).live()
    assert [only_video_ask(req) for req in recorded] == [True]
    assert recorded[0].scope == "global"


async def test_the_other_button_a_plain_message_and_a_repeat_record_nothing(monkeypatch) -> None:
    question = phone_media_clips_question()
    held = apply_updates(
        None,
        [
            BriefUpdate(
                operation="add",
                kind="select",
                scope="global",
                description="Only video clips",
                facts={"only_media_kind": "video"},
            )
        ],
        source_turn_id=None,
    )

    _thread(monkeypatch, [_asked(question), _tap(question, "change_request")])
    assert await planner._with_just_clips_consent(DB, uuid.uuid4(), None, ()) == ()
    _thread(monkeypatch, [_asked(question), ("user", {})])
    assert await planner._with_just_clips_consent(DB, uuid.uuid4(), None, ()) == ()
    _thread(monkeypatch, [_asked(question), _tap(question, "just_clips")])
    assert await planner._with_just_clips_consent(DB, uuid.uuid4(), held, ()) == ()
    monkeypatch.setattr(planner.settings, "kria_choice_questions_enabled", False)
    assert await planner._with_just_clips_consent(DB, uuid.uuid4(), None, ()) == ()


def _clips_only_brief():
    return apply_updates(
        None,
        [
            BriefUpdate(
                operation="add",
                kind="select",
                scope="global",
                description="Only video clips",
                facts={"only_media_kind": "video"},
            )
        ],
        source_turn_id=None,
    )


def test_the_recorded_ask_leaves_the_pick_nothing_to_be_refused_again(monkeypatch) -> None:
    manifest = _manifest(monkeypatch)
    strategy = _picks_the_photo()

    scoped = apply_clips_only(manifest, strategy, _clips_only_brief().live())

    assert scoped.selected_media_ids == ["phone-a", "phone-b"]
    # (Whatever else this bare manifest lacks, the media refusal is the one being tested.)
    after = check_strategy_for_runtime_v2(manifest, scoped)
    assert getattr(after, "code", None) != PHONE_MEDIA_REASON


def test_consent_also_leaves_out_visuals_videos_and_the_ask_alone_keeps_them(monkeypatch) -> None:
    manifest = _manifest(monkeypatch)
    picks = CreativeStrategy(
        media_scope="selected",
        selected_media_ids=["phone-a", "asset-photo", "asset-clip"],
    )
    live = _clips_only_brief().live()

    assert apply_clips_only(manifest, picks, live).selected_media_ids == ["phone-a", "asset-clip"]
    assert apply_clips_only(manifest, picks, live, drop_visual_videos=True).selected_media_ids == [
        "phone-a"
    ]


def test_an_all_scope_becomes_the_clips_that_stay_and_nothing_else_changes(monkeypatch) -> None:
    manifest = _manifest(monkeypatch)
    live = _clips_only_brief().live()

    everything = apply_clips_only(
        manifest, CreativeStrategy(media_scope="all"), live, drop_visual_videos=True
    )
    assert everything.media_scope == "selected"
    assert everything.selected_media_ids == ["phone-a", "phone-b"]

    picked = CreativeStrategy(media_scope="selected", selected_media_ids=["phone-a"])
    assert apply_clips_only(manifest, picked, live) is picked
    # No ask, no change: the strategy is the model's own.
    strategy = _picks_the_photo()
    assert apply_clips_only(manifest, strategy, []) is strategy
