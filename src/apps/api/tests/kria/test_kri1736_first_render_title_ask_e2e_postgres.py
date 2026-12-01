"""KRI-1736: "Suggest an edit." on a Talking take offers an opening title, then its look, before
the first render.

Production thread 216ffc4a (job c5647733, 2026-12-01): the creator tapped the "Suggest an edit."
chip on one Talking take. The Main Creator answered with a strategy carrying an `intro_hook`
description and no `opening_title`; the draft went straight to its approval card and rendered
with no title ("title: Not used"). She then had to ask for a title on the saved edit.

Real submit -> worker -> planner -> approval -> dispatch on PostgreSQL, then the real Talking
worker over the dispatched job's pins (the KRI-1660 seam: the worker runs on its harness job, as
the footage is not here). Only the model answers are scripted.

Ways this goes wrong, each pinned below:
1. the first render happens with no question (the incident);
2. a title reaches the video in words she never approved, or the look she picked is not the one
   drawn;
3. "Skip it", a typed Turkish skip, or ignoring the offer changes the video, or asks again;
4. a request that declines a title is offered one;
5. with the switch off anything differs from today.
"""

from __future__ import annotations

import asyncio
import copy
import json
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.kria.api_schemas import ApprovalDecisionBody
from app.kria.runtime import approval_fingerprint, decide_approval
from app.models import CreationThread, CreationThreadEvent, CreatorAgentApproval, Job, PlanItem
from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_scene as scene_mod
from app.pipeline import intro_scene_pick as pick
from app.services.choice_questions import CONFLICT_INTRO_LOOK
from app.services.client_protocol import (
    INTRO_STYLES_PROTOCOL,
    bind_sending_build,
    unbind_sending_build,
)
from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD
from app.tasks import generative_build as gb
from app.tasks import kria_runtime
from tests.kria.test_kri945_global_text_journey import Chat, _dismiss_card, _wire
from tests.kria.test_kri1660_intro_look_e2e_postgres import EN, MEDIA_ID, _seed

CHIP = "Suggest an edit."
# The production strategy's shape: a hook described in prose, no opening title.
STRATEGY = {
    "direction": "native",
    "edit_format": "subtitled",
    "audio_strategy": "original_audio",
    "caption_style": "clean",
    "pacing": "balanced",
    "render_program": "native",
    "intro_hook": "The speaker's own question about the biggest design trend",
    "story_structure": ["Open with her question.", "Keep her whole explanation."],
    "rationale": "Her take with clean captions, opening on her own question.",
    "target_duration_s": 12.0,
    "selected_media_ids": [MEDIA_ID],
    "video_reuse_policy": "once",
    "optional_treatments": [],
}
SEED = "seed-3"


def _proposed(
    *,
    delegates: bool = True,
    updates: list | None = None,
    decision: str | None = None,
    said: str | None = None,
) -> dict:
    """The Main Creator's strategy; ``decision``: the title status it also states, quoting
    ``said`` (models do write ``unresolved`` or ``cancelled`` beside a proposal)."""
    answer = {
        "action": {
            "kind": "propose_strategy",
            "strategy": copy.deepcopy(STRATEGY),
            "summary": "A talking video that opens on your question.",
        },
        "brief_updates": list(updates or []),
        "delegates_all_choices": delegates,
        "starts_fresh": False,
    }
    if decision is not None:
        answer["creative_decision"] = {
            "target": "opening_title",
            "status": decision,
            "proposed_text": None,
            "source_evidence": said,
        }
    return {"main_creator": answer}


GENERATED = {
    "main_creator": {
        "action": {"kind": "ask_user", "question": "Use this title?", "reason_code": "title"},
        "creative_decision": {
            "target": "opening_title",
            "status": "candidate",
            "proposed_text": EN,
            "source_evidence": "Generate one",
        },
        "brief_updates": [],
        "delegates_all_choices": False,
        "starts_fresh": False,
    }
}
REQUEST_NO_TITLE = "Make a talking video from my take, no title."
NO_TITLE = [
    {"kind": "text", "scope": "title", "description": "no title", "facts": {"title": "off"}}
]


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    from app.services import phone_text_styling
    from tests._prod_profile import PROD_VERIFIED_FEATURES

    monkeypatch.setattr(phone_text_styling, "select_fonts", lambda *_a, **_k: {})
    for key, value in {
        "intro_scene_enabled": True,
        "intro_scene_user_ids": ["*"],
        "intro_scene_model_enabled": False,
        "title_look_enabled": True,
        "informative_text_designs_enabled": True,
        "phone_text_styling_enabled": True,
        "kria_choice_questions_enabled": True,
        "phone_subtitled_rendering_enabled": True,
        "subtitled_archetype_enabled": True,
        "phone_rendering_enabled": True,
        "phone_render_user_ids": [],
        "speech_cleanup_mode": "opt_in",
        "guided_edit_capability_enabled": True,
        "kria_runtime_v2_enabled": True,
        "kria_runtime_v2_phone_enabled": True,
        "kria_runtime_v2_phone_user_ids": [],
        "kria_plan_authority_enabled": True,
        "main_creator_agent_enabled": True,
        "kria_creative_brief_enabled": True,
        "kria_brief_binding_enabled": True,
        "kria_approval_readiness_enabled": True,
        "kria_clip_understanding_enabled": False,
        # Production's value. The take here carries no talk, so the offer is the older
        # "do you have an idea?" question (with talk it is the titles card, marked the same way).
        "kria_opening_title_options_enabled": True,
        "clip_intents_enabled": False,
        "phone_render_verified_features": [*PROD_VERIFIED_FEATURES, "textDesigns"],
        "kria_first_render_title_ask_enabled": True,
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(fit, "look_seed", lambda *_: SEED)
    monkeypatch.setattr(kria_runtime.execute_kria_approval, "apply_async", lambda **_kw: None)
    monkeypatch.setattr(kria_runtime, "nudge_kria_observer", lambda *_: None)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


@pytest.fixture
def build():
    token = bind_sending_build(INTRO_STYLES_PROTOCOL)
    yield
    unbind_sending_build(token)


def _chat(monkeypatch) -> Chat:
    user_id, thread_id, _item_id, _item = _seed(EN)
    return Chat(user_id, thread_id, _wire(monkeypatch))


def _event_types(chat: Chat) -> list[str]:
    with sync_session() as db:
        return list(
            db.scalars(
                select(CreationThreadEvent.event_type)
                .where(CreationThreadEvent.thread_id == chat.thread_id)
                .order_by(CreationThreadEvent.sequence)
            )
        )


def _question(reply) -> dict:
    return (reply.payload or {}).get("choice_question") or {}


def _assert_drafted(chat: Chat, reply) -> None:
    assert reply.event_type == "draft_applied", (reply.content, _question(reply))
    assert "approval_requested" in _event_types(chat)


async def _approve_and_dispatch(chat: Chat) -> Job:
    """Her tap on the approval card, then the real approval task's dispatch."""
    from unittest.mock import patch

    with sync_session() as db:
        approval = db.execute(
            select(CreatorAgentApproval).where(CreatorAgentApproval.turn_id == chat.turn_ids[-1])
        ).scalar_one()
        approval_id = approval.id
        body = ApprovalDecisionBody(
            expected_thread_revision=int(db.get(CreationThread, chat.thread_id).revision),
            expected_draft_revision=approval.draft_revision,
            expected_approval_fingerprint=approval_fingerprint(approval),
        )
    async with AsyncSessionLocal() as db:
        decision, _successor = await decide_approval(
            db,
            thread_id=chat.thread_id,
            approval_id=approval_id,
            creator_id=chat.user_id,
            decision="approve",
            body=body,
        )
    assert decision.status == "approved"
    with (
        patch("app.services.smart_captions.resolve_smart_captions_context_sync", return_value=None),
        patch(
            "app.services.edit_proposals.validate_approved_proposal_media_sync",
            return_value=(None, None),
        ),
        patch("app.services.job_dispatch.enqueue_orchestrator_sync"),
    ):
        dispatched = await asyncio.to_thread(
            kria_runtime.execute_kria_approval.run, str(approval_id)
        )
    assert dispatched["status"] == "dispatched", dispatched
    assert "render_queued" in _event_types(chat)
    with sync_session() as db:
        job = db.get(Job, uuid.UUID(str(dispatched["job_id"])))
        db.expunge(job)
        return job


def _drawn(monkeypatch, dispatched: Job) -> list[dict]:
    """The real Talking worker over the dispatched job's pins: its opening-title rows."""
    from tests.tasks.test_phone_subtitled_narrated_dispatch import _setup_subtitled
    from tests.tasks.test_phone_subtitled_title_worker import _faces

    _faces(monkeypatch, ())
    job, *_ = _setup_subtitled(monkeypatch)
    job.all_candidates["language"] = "en"
    job.all_candidates["creator_strategy"] = copy.deepcopy(
        dispatched.all_candidates["creator_strategy"]
    )
    pins = {
        key: copy.deepcopy(dispatched.assembly_plan[key])
        for key in (PHONE_TEXT_STYLE_FIELD, pick.INTRO_SCENE_ASK_FIELD)
        if key in dispatched.assembly_plan
    }
    job.assembly_plan = {**job.assembly_plan, **pins}
    gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device", job.error_detail
    rows = job.assembly_plan["variants"][0].get("text_elements") or []
    return [row for row in rows if row["id"].startswith("opening-title")]


async def _today(monkeypatch) -> tuple[dict, Job]:
    """The control: the switch off, the same chip, the same model answer."""
    monkeypatch.setattr(settings, "kria_first_render_title_ask_enabled", False)
    chat = _chat(monkeypatch)
    reply = await chat.send(CHIP, _proposed())
    _assert_drafted(chat, reply)
    strategy = chat.strategy
    job = await _approve_and_dispatch(chat)
    monkeypatch.setattr(settings, "kria_first_render_title_ask_enabled", True)
    return strategy, job


# -- 1 and 2: offered before the first render, drawn as she approved and picked -----------------


@pytest.mark.asyncio
@pytest.mark.parametrize("look", [0, 1])
async def test_the_chip_offers_a_title_then_its_look_before_the_first_render(
    monkeypatch, build, look
):
    chat = _chat(monkeypatch)

    offer = await chat.send(CHIP, _proposed())
    assert _question(offer).get("kind") == "creative_copy_authorship", offer.content
    assert offer.event_type == "assistant_response"
    assert not {"approval_requested", "render_queued"} & set(_event_types(chat))

    wording = await chat.send("Generate one", GENERATED, option="generate")
    assert _question(wording).get("candidate") == EN, wording.content

    asked = await chat.send("Use this wording", _proposed(delegates=False), option="approve")
    question = _question(asked)
    assert question.get("kind") == CONFLICT_INTRO_LOOK, asked.content
    assert not {"approval_requested", "render_queued"} & set(_event_types(chat))

    looks = [option for option in question["options"] if option["key"] != fit.PLAIN]
    picked = looks[look]
    drafted = await chat.send(picked["label"], _proposed(delegates=False), option=picked["key"])
    _assert_drafted(chat, drafted)
    assert chat.strategy["opening_title"] == EN
    assert chat.readiness()["ready"], chat.readiness()

    job = await _approve_and_dispatch(chat)
    stamp = job.assembly_plan[pick.INTRO_SCENE_ASK_FIELD]
    assert stamp["source"] == "creator" and stamp["look"] == picked["key"]
    rows = _drawn(monkeypatch, job)
    pair = scene_mod.FONT_PAIRS[picked["key"]]
    assert len(rows) >= 2, "her look was drawn, not today's single row"
    assert {row["font_family"] for row in rows} <= {pair.solid.family, pair.accent.family}
    assert " ".join(row["text"] for row in rows) == EN


# The KRI-1560 fixture's English take: what production offers when her talk gives titles.
TALK = json.loads(
    (
        Path(__file__).parents[1] / "fixtures/kria_replay/kri1560_opening_titles/fixture.json"
    ).read_text(encoding="utf-8")
)["en"]


def _with_talk(monkeypatch, chat: Chat) -> None:
    """Her take says the fixture's sentences to camera; the titles model answers as recorded."""
    from app.agents.opening_title import OpeningTitleAgent

    with sync_session() as db:
        item = db.get(PlanItem, db.get(CreationThread, chat.thread_id).active_plan_item_id)
        rows = copy.deepcopy(item.clip_assignments)
        rows[0]["analysis"]["understanding"] = {
            "speech": {
                "has_speech": True,
                "to_camera": True,
                "transcript": " ".join(text for _s, _e, text in TALK["talk"]),
                "segments": [
                    {"start_s": start, "end_s": end, "text": text}
                    for start, end, text in TALK["talk"]
                ],
                "language": "en",
            }
        }
        item.clip_assignments = rows
        db.commit()

    def run(self, request, *, ctx=None):  # noqa: ANN001, ANN202, ARG001
        return self.parse(json.dumps(TALK["model_answer"]), request)

    monkeypatch.setattr(OpeningTitleAgent, "run", run)
    monkeypatch.setattr("app.agents._model_client.default_client", lambda: object())


@pytest.mark.asyncio
@pytest.mark.parametrize("taps_a_title", [True, False], ids=["a-title", "no-title"])
async def test_with_her_talk_the_offer_is_the_titles_card(monkeypatch, build, taps_a_title):
    chat = _chat(monkeypatch)
    _with_talk(monkeypatch, chat)

    offer = await chat.send(CHIP, _proposed())
    card = _question(offer)
    assert card.get("kind") == "creative_copy_candidates", offer.content
    assert card.get("title_offer") is True
    titles = [option for option in card["options"] if option["key"].startswith("title_")]
    assert [option["label"] for option in titles] == [
        row["label"] for row in TALK["expected_titles"]
    ]
    if not taps_a_title:
        skip = next(option for option in card["options"] if option["key"] == "cancel")
        drafted = await chat.send(skip["label"], _proposed(delegates=False), option="cancel")
        _assert_drafted(chat, drafted)
        assert not {"opening_title", "omitted_copy_targets"} & set(chat.strategy)
        return

    picked = titles[0]
    asked = await chat.send(picked["label"], _proposed(delegates=False), option=picked["key"])
    question = _question(asked)
    assert question.get("kind") == CONFLICT_INTRO_LOOK, asked.content
    look = next(option for option in question["options"] if option["key"] != fit.PLAIN)
    drafted = await chat.send(look["label"], _proposed(delegates=False), option=look["key"])
    _assert_drafted(chat, drafted)
    assert chat.strategy["opening_title"] == picked["label"]
    assert [
        answer["option"]
        for answer in chat.strategy["choice_answers"]
        if answer["kind"] == CONFLICT_INTRO_LOOK
    ] == [look["key"]]


@pytest.mark.asyncio
async def test_her_own_words_typed_back_from_the_card_open_the_look(monkeypatch, build):
    """The card's pencil puts a title in the composer, quoted; she edits it and sends it."""
    chat = _chat(monkeypatch)
    _with_talk(monkeypatch, chat)
    offer = await chat.send(CHIP, _proposed())
    assert _question(offer).get("title_offer") is True, offer.content

    own = "Black never suited me"
    answer = _proposed(delegates=False)
    answer["main_creator"]["action"]["strategy"]["opening_title"] = own
    asked = await chat.send(f"\u201c{own}\u201d", answer)
    assert _question(asked).get("kind") == CONFLICT_INTRO_LOOK, asked.content


# -- 3: skipped, typed away or ignored, the video is today's and the offer is not repeated -------


def _stored_selection(chat: Chat, words: str) -> str | None:
    with sync_session() as db:
        payload = db.scalars(
            select(CreationThreadEvent.payload)
            .where(
                CreationThreadEvent.thread_id == chat.thread_id,
                CreationThreadEvent.event_type == "user_message",
                CreationThreadEvent.content == words,
            )
            .order_by(CreationThreadEvent.sequence.desc())
        ).first()
    return ((payload or {}).get("choice_selection") or {}).get("option_key")


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", [None, "unresolved", "cancelled"])
@pytest.mark.parametrize(
    "answer",
    [
        ("Skip it", "cancel", "cancel"),
        ("başlık istemiyorum", None, "cancel"),
        ("just make it", None, None),
    ],
    ids=["skip-tap", "typed-turkish-skip", "ignored"],
)
async def test_without_a_title_the_first_render_is_today_s_and_never_asked_again(
    monkeypatch, build, answer, decision
):
    today_strategy, today_job = await _today(monkeypatch)
    chat = _chat(monkeypatch)
    offer = await chat.send(CHIP, _proposed())
    assert _question(offer).get("kind") == "creative_copy_authorship", offer.content

    words, option, stored = answer
    reply = _proposed(delegates=False, decision=decision, said=words)
    drafted = await chat.send(words, reply, option=option)
    assert _stored_selection(chat, words) == stored
    _assert_drafted(chat, drafted)
    assert chat.strategy == today_strategy

    await _dismiss_card(chat)
    again = await chat.send(CHIP, _proposed())
    _assert_drafted(chat, again)
    assert chat.strategy == today_strategy

    job = await _approve_and_dispatch(chat)
    assert pick.INTRO_SCENE_ASK_FIELD not in job.assembly_plan
    assert job.assembly_plan.get(PHONE_TEXT_STYLE_FIELD) == today_job.assembly_plan.get(
        PHONE_TEXT_STYLE_FIELD
    )
    assert job.all_candidates["creator_strategy"] == today_job.all_candidates["creator_strategy"]
    assert _drawn(monkeypatch, job) == _drawn(monkeypatch, today_job) == []


# -- 4: a request that declines a title is never offered one ------------------------------------


@pytest.mark.asyncio
async def test_a_request_that_declines_a_title_is_never_offered_one(monkeypatch, build):
    chat = _chat(monkeypatch)
    reply = await chat.send(f"{CHIP} No title.", _proposed(delegates=False, updates=NO_TITLE))
    _assert_drafted(chat, reply)
    assert "opening_title" not in chat.strategy


@pytest.mark.asyncio
async def test_an_earlier_no_title_is_never_offered_one_by_a_later_chip(monkeypatch, build):
    chat = _chat(monkeypatch)
    first = await chat.send(REQUEST_NO_TITLE, _proposed(delegates=False, updates=NO_TITLE))
    _assert_drafted(chat, first)
    await _dismiss_card(chat)
    again = await chat.send(CHIP, _proposed())
    _assert_drafted(chat, again)
    assert "opening_title" not in chat.strategy


# -- 5: switch off, today ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_switch_off_the_chip_drafts_at_once_as_today(monkeypatch, build):
    monkeypatch.setattr(settings, "kria_first_render_title_ask_enabled", False)
    chat = _chat(monkeypatch)
    reply = await chat.send(CHIP, _proposed())
    _assert_drafted(chat, reply)
    assert "opening_title" not in chat.strategy
