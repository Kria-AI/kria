"""KRI-1864 part 1: the word Kria teaches for a fresh version ("redo", "yeniden yap") works.

Production (TestFlight 2240, 2026-12-18), read with ``scripts/admin.py --prod GET``:
* thread 0e1ae5b5 (Talk to Camera): a finished video, a chat edit that added the title (its
  receipt "Yapıldı: 'Kamp Feneri' eklendi." is a ``draft_applied`` event), then "Yeniden yap.".
  That thread had never shown the offer. The brief extractor read ``clarify`` and asked a
  three-way "what do you mean?" question that named no phrase that works.
* thread d4b205f9 (Montage): "Yeniden yap" right after the offer went straight to a plan.

Real submit -> worker -> planner -> draft commit on PostgreSQL, on the KRI-1843 saved Talking edit.
Only the model answers are scripted: the brief extractor, the edit copilot and the Main Creator.

Ways this goes wrong, written before the fix:
1. An assistant answer after the offer (a question, a "nothing changed" reply) hides it: the
   acceptance check reads only the newest ``assistant_response``, so the taught word goes to the
   extractor, which may ask "what do you mean?".
2. A chat edit's receipt (``draft_applied``) after the offer hides it (it does not today; kept).
3. The fix lets an old offer win forever: after an undo (the chat's "undo that" receipt, or the
   card's Undo), "redo" can mean the undone change, so the word goes back to the model.
4. A thread that never showed the offer: the word is read as unclear (the incident). It remakes
   the video (``test_kri1864_redo_never_offered_postgres``).
5. The phrase that question names does not work: replying with it must start the remake.
6. Every "what do you mean?" question gets the offer: only a redo word's question may carry it.
7. Turkish, the incident's language: the offer must be in the chat's language.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.database import sync_session
from app.kria import planner
from app.models import CreationThread, CreationThreadEvent
from app.services import kria_editor_undo
from app.tasks.kria_runtime import _append_sync_event
from tests.kria.test_kri1843_remake_after_chat_edits_postgres import (  # noqa: F401
    LOGO,
    REDO,
    REDO_STRATEGY,
    TITLE,
    _dispose_async_engine,  # autouse
    _flags,  # autouse: the KRI-1843 remake flags
    _scripted,
)

POP = "Make it pop more"
WHICH = "Which part should pop more: the title or the captions?"
# The incident's question, as the extractor wrote it (English and the Turkish original).
WHAT_DO_YOU_MEAN = (
    "I'm not sure what you'd like me to redo. Should I redo the title, undo the last change, "
    "or rebuild the whole video?"
)
WHAT_DO_YOU_MEAN_TR = (
    "Neyi yeniden yapmamı istediğini tam anlayamadım. Başlığı yeniden mi yapayım, son "
    "değişikliği geri mi alayım, yoksa videonun tamamını mı yeniden düzenleyeyim?"
)


def _reads(monkeypatch, questions: dict[str, str]) -> None:  # noqa: ANN001
    """The extractor asks ``questions[message]`` for those messages, as production's did."""
    scripted = planner._call_brief_extractor

    async def extractor(inputs, *, creator_request, **kwargs):  # noqa: ANN001, ANN202
        question = questions.get(inputs.agent_input.user_message.strip())
        if question is not None:
            return SimpleNamespace(
                brief_updates=[], request_scope="clarify", clarification=question
            )
        return await scripted(inputs, creator_request=creator_request, **kwargs)

    monkeypatch.setattr(planner, "_call_brief_extractor", extractor)


def _redo(**strategy: object) -> dict:
    """The Main Creator's fresh version (KRI-1843's), with ``strategy`` fields added."""
    answer = copy.deepcopy(REDO)
    answer["main_creator"]["action"]["strategy"].update(strategy)
    return answer


def _assert_remade(chat, reply) -> None:  # noqa: ANN001
    assert reply.event_type == "draft_applied", reply.content
    assert chat.strategy["rationale"] == REDO_STRATEGY["rationale"], chat.strategy


def _assert_asked(chat, reply, question: str) -> None:  # noqa: ANN001
    assert reply.event_type == "assistant_response", reply.content
    assert reply.payload["turn_value"] == "question"
    assert not chat.planned.plan.intents, "a question starts nothing"
    assert reply.content == question, reply.content


def _set_language(thread_id, language: str) -> None:  # noqa: ANN001
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        thread.state = {**(thread.state or {}), "reply_language": language}
        db.commit()


def _append(thread_id, event_type: str, content: str) -> None:  # noqa: ANN001
    with sync_session() as db:
        thread = db.execute(
            select(CreationThread).where(CreationThread.id == thread_id).with_for_update()
        ).scalar_one()
        _append_sync_event(
            db, thread, role="assistant", event_type=event_type, content=content, payload={}
        )
        db.commit()


def _offer_replies(thread_id) -> list[str]:  # noqa: ANN001
    with sync_session() as db:
        return [
            content
            for content in db.scalars(
                select(CreationThreadEvent.content).where(
                    CreationThreadEvent.thread_id == thread_id,
                    CreationThreadEvent.role == "assistant",
                )
            )
            if content and any(offer in content for offer in planner._redo_offer_words())
        ]


@pytest.mark.asyncio
async def test_the_offered_word_still_works_after_a_chat_edit(monkeypatch):
    """Failure modes 1, 2 and 6: the offer, a chat edit, a question, then the word."""
    saved = _scripted(monkeypatch)
    _reads(monkeypatch, {POP: WHICH, "redo": WHAT_DO_YOU_MEAN})
    chat = saved.chat

    refused = await chat.send(LOGO, {})
    assert refused.event_type == "assistant_response", refused.content
    assert refused.content.endswith(planner._REDO_OFFER), refused.content
    edited = await chat.send(f'Actually, add the "{TITLE}" title instead.', {})
    assert edited.event_type == "draft_applied", edited.content
    asked = await chat.send(POP, {})
    _assert_asked(chat, asked, WHICH)  # 6: not a redo word, so the model's question alone

    copilot_calls = planner.run_copilot_turn.await_count
    # Production's Main Creator keeps the title her chat edit added.
    redone = await chat.send("redo", _redo(opening_title=TITLE))
    _assert_remade(chat, redone)
    assert planner.run_copilot_turn.await_count == copilot_calls


def _chat_undo_receipt() -> str:
    compiled = SimpleNamespace(diff=SimpleNamespace(unavailable=True), changes=["Undid: title"])
    return kria_editor_undo.undo_reply(compiled)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "receipt"),
    [
        # `test_chat_undo_postgres` pins that a chat "undo that" turn writes this receipt.
        ("draft_applied", _chat_undo_receipt()),
        # The card's Undo (`drafts.undo_draft`).
        ("draft_undone", "I put your previous draft back. No video was made."),
    ],
    ids=["chat_undo", "card_undo"],
)
async def test_an_undo_after_the_offer_hands_the_word_back_to_the_model(
    monkeypatch, event_type, receipt
):
    """Failure modes 3 and 5: after an undo the word is the model's; its question names the
    phrase, and the phrase then works."""
    saved = _scripted(monkeypatch)
    _reads(monkeypatch, {"redo": WHAT_DO_YOU_MEAN})
    chat = saved.chat
    refused = await chat.send(LOGO, {})
    assert refused.content.endswith(planner._REDO_OFFER), refused.content
    _append(chat.thread_id, event_type, receipt)

    asked = await chat.send("redo", {})
    _assert_asked(chat, asked, WHAT_DO_YOU_MEAN + planner._REDO_OFFER)

    redone = await chat.send("redo", _redo())
    _assert_remade(chat, redone)


@pytest.mark.asyncio
async def test_the_word_remakes_in_a_chat_that_never_offered_it(monkeypatch):
    """Failure modes 4 and 7: thread 0e1ae5b5 in its own language; the offer was never shown. The
    recheck on a phone (2026-12-26) made a plan without a question the rule."""
    saved = _scripted(monkeypatch)
    _reads(monkeypatch, {"Yeniden yap.": WHAT_DO_YOU_MEAN_TR})
    chat = saved.chat
    _set_language(chat.thread_id, "tr")

    edited = await chat.send("Başa 'Camp lantern' başlığını ekle", {})
    assert edited.event_type == "draft_applied", edited.content
    assert _offer_replies(chat.thread_id) == []
    redone = await chat.send("Yeniden yap.", _redo(opening_title=TITLE))
    _assert_remade(chat, redone)
