"""KRI-1843 C + D: "redo" rebuilds the video from the brief without undoing what the chat settled.

Production thread 2ca58f36 (TestFlight build 2236, Talk to Camera, 2026-12-16): the creator asked
for an opening title, skipped it ("Başlıktan vazgeçtim"), later asked for the "Kamp feneri" title,
which an in-place edit added, then asked for a 3D logo, which Kria answered as not possible. Her
"Yeniden yap" (redo) rebuilt the video without the title she asked for, and listed the refused
logo under "take a look at these".

Real submit -> worker -> planner -> draft commit on PostgreSQL, on a saved Talking edit (the
KRI-1660 seam). Only the model answers are scripted: the brief extractor, the edit copilot, and
the Main Creator.

Ways this goes wrong, written before the fix:

C. The title she asked for after skipping one.
1. The redo's strategy carries ``omitted_copy_targets=["opening_title"]`` and no title, and the
   brief it binds supersedes her later title ask (the incident).
2. The fix lets a title ask stated BEFORE the skip come back (the skip must still win over it;
   covered by `tests/kria/test_kri1843_title_after_skip.py`).
3. The redo keeps the title in its strategy while the draft-commit consent gate still reads the
   old skip and refuses the draft ("You asked to leave that text out").
4. Words she did not type in quotes are drawn with no question (covered by
   `tests/kria/test_kri1843_title_after_skip.py`: an unquoted later title is reopened, never hers).

D. An ask Kria already answered "not possible".
5. The redo lists it under "take a look at these" as if it might be in the video (the incident).
6. Reporting it as a shortfall holds the redo behind a "simpler version?" question: it must stay
   approvable, as the refusal already told her.
7. The ask restated after the refusal, or judged again by a checker, still reads the old refusal
   (covered by `tests/kria/test_kri1843_recorded_refusals.py`).

D under approval readiness (on in production: every account), written before its fix.
8. Readiness judges the redo with its own receipts, which have no checker for the refused ask:
   it is ``evidence_missing`` and holds the redo ("I can't confirm this draft does it yet"), or
   ``unverified`` and approvable while the card lists it under "Have a look at these".
9. The card and readiness disagree: one says "Couldn't" while the other holds or hides the ask.
10. The approval's re-check does not know about the refusal: it re-assesses the ask on its own,
    its report no longer matches the saved one, and the tap fails ("Something this saved edit
    depends on has changed").
11. The re-checks read the thread again instead of what the draft was judged on: a chat message
    after the draft changes the answer, so an unchanged draft stops being approvable, or a later
    refusal makes an older draft approvable (the ids are pinned on the brief binding).
12. A pinned id overrides a checker's own verdict (words found missing, an ask proven met), or
    an ask no longer live (covered by `tests/kria/test_kri1843_readiness_refusals.py`).
13. A binding with no refusals changes its digest or wire shape (every stored binding must still
    verify, `test_kri881_reader_tolerance.py`), or a rebuilt binding (dragged clip order, research
    narrowed) drops the pinned ids (`test_kri1843_readiness_refusals.py`).
"""

from __future__ import annotations

import copy
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.agents._model_client import ModelClient
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.kria import planner
from app.kria.brief import BriefUpdate, load_latest_brief_sync
from app.kria.brief_binding import BriefBinding
from app.kria.recorded_refusals import SAID_CANT_BEFORE
from app.models import (
    CreationThread,
    CreativeBriefVersion,
    CreatorAgentApproval,
    CreatorEditDraft,
)
from app.tasks import kria_runtime
from tests.kria.test_kri945_global_text_journey import _dismiss_card
from tests.kria.test_kri1660_intro_look_e2e_postgres import MEDIA_ID, _saved_talking_edit
from tests.kria.test_kri1736_first_render_title_ask_e2e_postgres import (
    _approve_and_dispatch,
    _drawn,
)

TITLE = "Camp lantern"
LOGO = "Add a 3D logo that flies and spins on screen"
REFUSAL = "There's no chat edit that makes a spinning 3D logo."
# The Main Creator's redo, as production's: a Talking strategy with no opening title of its own.
REDO_STRATEGY = {
    "direction": "native",
    "edit_format": "subtitled",
    "audio_strategy": "original_audio",
    "caption_style": "clean",
    "pacing": "balanced",
    "render_program": "native",
    "story_structure": ["Her whole take."],
    "rationale": "Her take with clean captions.",
    "target_duration_s": 12.0,
    "selected_media_ids": [MEDIA_ID],
    "video_reuse_policy": "once",
    "optional_treatments": [],
}
REDO = {
    "main_creator": {
        "action": {
            "kind": "propose_strategy",
            "strategy": REDO_STRATEGY,
            "summary": "A fresh talking video from your whole request.",
        },
        "brief_updates": [],
        "delegates_all_choices": False,
        "starts_fresh": False,
    }
}


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    from app.services import phone_text_styling
    from tests._prod_profile import PROD_VERIFIED_FEATURES

    monkeypatch.setattr(phone_text_styling, "select_fonts", lambda *_a, **_k: {})
    for key, value in {
        "intro_scene_enabled": False,
        "title_look_enabled": True,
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
        "kria_ask_ledger_enabled": True,
        "kria_clip_understanding_enabled": False,
        "kria_opening_title_options_enabled": False,
        "clip_intents_enabled": False,
        "phone_render_verified_features": [*PROD_VERIFIED_FEATURES, "textDesigns"],
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(kria_runtime.execute_kria_approval, "apply_async", lambda **_kw: None)
    monkeypatch.setattr(kria_runtime, "nudge_kria_observer", lambda *_: None)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


def _scripted(monkeypatch) -> SimpleNamespace:
    """The saved Talking edit with no title, and the extractor and copilot answering per message."""
    saved = _saved_talking_edit(monkeypatch, needs_title=True, native=False)
    # The skip, the title and the logo each read as an in-place edit of the saved video.
    updates = {
        "Add an opening title": [
            BriefUpdate(kind="text", scope="title", description="Add an opening title")
        ],
        f'Actually, add the "{TITLE}" title instead.': [
            BriefUpdate(
                kind="text",
                scope="title",
                literal=TITLE,
                description=f'Add the "{TITLE}" title',
            )
        ],
        LOGO: [BriefUpdate(kind="style", scope="global", description=LOGO)],
    }

    async def extractor(_inputs, *, creator_request, **_kwargs):  # noqa: ANN001, ANN202
        latest = next((m for m in updates if creator_request.rstrip().endswith(m)), None)
        return SimpleNamespace(
            brief_updates=list(updates.get(latest, [])),
            request_scope="edit",
            clarification=None,
        )

    monkeypatch.setattr(planner, "_call_brief_extractor", extractor)

    async def copilot(body, **_kwargs):  # noqa: ANN001, ANN202
        if body.message.rstrip().endswith(LOGO):
            return SimpleNamespace(
                ops=[],
                outcome="unsupported",
                reply=REFUSAL,
                intent="edit",
                rejection_reasons=[],
                unmet_requests=[],
                reply_notes=None,
                advice=False,
            )
        parsed = EditCopilotAgent(ModelClient()).parse(
            json.dumps(
                {
                    "intent": "edit",
                    "ops": [{"op": "add_text", "text": TITLE, "start_s": 0.0, "end_s": 3.0}],
                    "confidence": 0.9,
                    "reply": "Added.",
                    "suggestions": [],
                    "needs_clarification": False,
                }
            ),
            EditCopilotInput(
                utterance=body.message, prior_turns=[], variant_snapshot=body.snapshot
            ),
        )
        return SimpleNamespace(
            ops=parsed.ops,
            outcome="proposed",
            reply="Added.",
            intent="edit",
            rejection_reasons=[],
            unmet_requests=[],
            reply_notes=None,
            advice=False,
        )

    monkeypatch.setattr(planner, "run_copilot_turn", AsyncMock(side_effect=copilot))
    return saved


def _approval_binding(turn_id) -> BriefBinding:  # noqa: ANN001
    with sync_session() as db:
        approval = db.execute(
            select(CreatorAgentApproval).where(CreatorAgentApproval.turn_id == turn_id)
        ).scalar_one()
        draft = db.get(CreatorEditDraft, approval.draft_id)
        return BriefBinding.model_validate(draft.snapshot_json["brief_binding"])


async def _chat_to_redo(saved: SimpleNamespace) -> SimpleNamespace:
    """Production's order: ask for a title, skip it, ask for hers (an in-place edit), ask for a 3D
    logo (refused, with the redo offer), then "redo"."""
    chat = saved.chat
    asked = await chat.send("Add an opening title", {})
    assert asked.payload["choice_question"]["kind"] == "creative_copy_authorship", asked.content
    # Production: the skip re-planned a draft without a title, which she rendered and then
    # edited in place; here she closes its card and keeps editing the saved video.
    skipped = await chat.send("Skip", copy.deepcopy(REDO), option="cancel")
    assert skipped.event_type == "draft_applied", skipped.content
    assert chat.strategy["omitted_copy_targets"] == ["opening_title"]
    await _dismiss_card(chat)
    titled = await chat.send(f'Actually, add the "{TITLE}" title instead.', {})
    assert titled.event_type == "draft_applied", titled.content
    refused = await chat.send(LOGO, {})
    assert refused.event_type == "assistant_response", refused.content
    assert "redo" in refused.content, refused.content
    receipts = {r["requirement_id"]: r for r in refused.payload["requirement_receipts"]}
    assert [r["status"] for r in receipts.values()] == ["not_possible"]
    redone = await chat.send("redo", copy.deepcopy(REDO))
    return SimpleNamespace(
        chat=chat,
        skipped=skipped,
        titled=titled,
        refused=refused,
        logo_id=next(iter(receipts)),
        redone=redone,
    )


def _title_requirement(brief) -> object:  # noqa: ANN001
    return next(
        req
        for req in brief.requirements
        if req.kind == "text" and req.scope == "title" and req.literal == TITLE
    )


@pytest.mark.asyncio
async def test_redo_keeps_the_title_she_asked_for_after_skipping_one(monkeypatch):
    saved = _scripted(monkeypatch)
    run = await _chat_to_redo(saved)
    chat = run.chat

    assert run.redone.event_type == "draft_applied", run.redone.content
    strategy = chat.strategy
    assert "opening_title" not in (strategy.get("omitted_copy_targets") or [])
    assert strategy.get("opening_title") == TITLE
    # Every later reader agrees: the stored decision is hers, and the brief the approval binds
    # keeps her later title ask live, while the "add a title" she skipped stays skipped.
    assert (run.redone.payload.get("creative_copy_resolution") or {}).get("text") == TITLE
    bound = _approval_binding(chat.turn_ids[-1]).brief
    assert _title_requirement(bound).live
    assert not any(
        req.live and req.kind == "text" and req.scope == "title" and req.literal != TITLE
        for req in bound.requirements
    )
    # Her approval passes the consent gate, and the Talking worker draws her title.
    job = await _approve_and_dispatch(chat)
    assert job.all_candidates["creator_strategy"]["opening_title"] == TITLE
    assert " ".join(row["text"] for row in _drawn(monkeypatch, job)) == TITLE


@pytest.mark.asyncio
async def test_redo_reports_an_ask_it_already_refused_as_not_done(monkeypatch):
    saved = _scripted(monkeypatch)
    run = await _chat_to_redo(saved)

    assert run.redone.event_type == "draft_applied", run.redone.content
    receipts = {r["requirement_id"]: r for r in run.redone.payload["requirement_receipts"]}
    logo = receipts[run.logo_id]
    assert (logo["status"], logo["verification"]) == ("not_possible", "checked"), logo
    looks = [
        line
        for detail in run.redone.payload.get("reply_details") or []
        if detail.get("kind") == "look"
        for line in detail.get("lines") or []
    ]
    assert not any(LOGO in line for line in looks), looks
    assert LOGO in run.redone.content
    # The refusal is not a shortfall to rule on: the redo still reaches its approval card.
    with sync_session() as db:
        assert db.execute(
            select(CreatorAgentApproval).where(
                CreatorAgentApproval.turn_id == run.chat.turn_ids[-1]
            )
        ).scalar_one_or_none()
        # The finished video's review reads the same stored verdict (production said "look").
        thread = db.get(CreationThread, run.chat.thread_id)
        binding = BriefBinding.create(thread.id, load_latest_brief_sync(db, thread.id))
        reply = kria_runtime._approved_generation_requirements_reply(
            db,
            thread,
            SimpleNamespace(id=uuid.uuid4(), assembly_plan={}, all_candidates={}),
            {
                "variant_id": "original_text",
                "render_generation_id": "c0ffee",
                "resolved_archetype": "subtitled",
                "render_destination": "device",
                "caption_language": "en",
            },
            SimpleNamespace(result={"brief_binding": binding.model_dump(mode="json")}),
            "Your video is ready.",
        )
    reviewed = {r["requirement_id"]: r for r in reply.receipts}[run.logo_id]
    assert (reviewed["status"], reviewed["verification"]) == ("not_possible", "checked"), reviewed
    assert reply.parts is not None
    assert not any(LOGO in line for line in reply.parts.look), reply.text


def _saved_readiness(turn_id) -> dict:  # noqa: ANN001
    with sync_session() as db:
        approval = db.execute(
            select(CreatorAgentApproval).where(CreatorAgentApproval.turn_id == turn_id)
        ).scalar_one_or_none()
        assert approval is not None, "the redo has no approval card"
        draft = db.get(CreatorEditDraft, approval.draft_id)
        return draft.snapshot_json["brief_coverage"]["approval_readiness"]


@pytest.mark.asyncio
async def test_redo_under_approval_readiness_says_couldnt_and_approves(monkeypatch):
    monkeypatch.setattr(settings, "kria_approval_readiness_enabled", True)
    saved = _scripted(monkeypatch)
    with sync_session() as db:
        # Her first request, read with nothing to pin (production's thread had a brief before the
        # title ask; readiness holds any draft of a thread with none).
        db.add(CreativeBriefVersion(thread_id=saved.thread_id, version=1, requirements=[]))
        db.commit()
    scripted = planner._call_brief_extractor

    async def newest_message(inputs, *, creator_request, **kwargs):  # noqa: ANN001, ANN202
        # With a brief saved the extractor reads her newest message alone (`brief_context`).
        # Her first "add a title" stays unrecorded, as in the journeys above.
        said = inputs.agent_input.user_message
        if not creator_request and said != "Add an opening title":
            creator_request = said
        return await scripted(inputs, creator_request=creator_request, **kwargs)

    monkeypatch.setattr(planner, "_call_brief_extractor", newest_message)
    run = await _chat_to_redo(saved)

    # The redo is offered, not held behind "I can't confirm this draft does it yet".
    assert run.redone.event_type == "draft_applied", run.redone.content
    readiness = _saved_readiness(run.chat.turn_ids[-1])
    assert readiness["ready"], readiness
    row = {r["requirement_id"]: r for r in readiness["requirements"]}[run.logo_id]
    assert row["disposition"] == "declined", row
    # Decided once: every re-check reads the refusal the draft was judged on, not the thread.
    assert _approval_binding(run.chat.turn_ids[-1]).recorded_refusal_ids == [run.logo_id]
    # Its card says the refusal again, never "have a look", in the words readiness approved.
    receipts = {r["requirement_id"]: r for r in run.redone.payload["requirement_receipts"]}
    logo = receipts[run.logo_id]
    assert (logo["status"], logo["verification"]) == ("not_possible", "checked"), logo
    assert logo["reason"] == row["reason"] == SAID_CANT_BEFORE
    looks = [
        line
        for detail in run.redone.payload.get("reply_details") or []
        if detail.get("kind") == "look"
        for line in detail.get("lines") or []
    ]
    assert not any(LOGO in line for line in looks), looks
    assert LOGO in run.redone.content
    assert SAID_CANT_BEFORE in run.redone.content
    # Her tap re-runs readiness on what the draft pinned, and it still agrees.
    job = await _approve_and_dispatch(run.chat)
    assert job.all_candidates["creator_strategy"]["opening_title"] == TITLE
