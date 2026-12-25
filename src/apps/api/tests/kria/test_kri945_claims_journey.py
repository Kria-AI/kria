"""KRI-945: what the approved hook, the render repair and the research may claim.

Same replay as ``test_kri945_global_text_journey.py``: ``submit_turn`` + ``run_kria_turn`` over
scratch Postgres with the recorded provider transport, approval readiness on. Each test pins
one way the fixes could tell the creator something the video will not show:

1. An approval answers only the hook ask it was given: after "Start fresh", a new hook ask
   never inherits the old words.
2. A hook literal the server copied from an approval follows the approval: skipping the
   wording withdraws it, approving new wording replaces it.
3. Typed words that wait for a spoken word are not promised by the opening repair, which
   puts whole-video text at the start.
4. Research done for one ask never proves another; a research limit leaves the sourced text out
   of the draft with its reason; with research preview switched off a researched ask stays held
   as before.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.agents._runtime import ModelInvocation
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.kria import research_preview
from app.kria.drafts import KriaDraftDocument
from app.models import CreatorAgentApproval, CreatorEditDraft
from app.services.creative_copy_decisions import APPROVED_COPY_FACT
from tests._prod_profile import apply_prod_profile
from tests.kria import test_kri945_global_text_journey as journey
from tests.kria.test_kri945_global_text_journey import (
    APPROVED,
    CASE,
    FACTS_TEXT,
    LITERAL_MISS,
    MESSAGES,
    T1,
    T2,
    T3_ALIGNED,
    Chat,
    _ask,
    _dismiss_card,
    _propose,
    _seed,
    _wire,
)

NEW_HOOK = "Cunda after dark: sunsets over the Aegean"
NOT_RENDERED = "I can't confirm this draft does it yet."
CHECK_AFTER_RENDER = "I can't check this before the video is made; I'll point it out after."


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    apply_prod_profile(monkeypatch)
    monkeypatch.setattr(settings, "kria_brief_binding_enabled", True)
    monkeypatch.setattr(settings, "kria_approval_readiness_enabled", True)
    monkeypatch.setattr(settings, "kria_choice_questions_enabled", True)
    monkeypatch.setattr(settings, "kria_clip_selection_questions_enabled", True)
    monkeypatch.setattr(settings, "kria_research_preview_enabled", True)
    # Held off for the same reason as the global-text journey (recorded answers, KRI-1879).
    monkeypatch.setattr(settings, "informative_text_designs_enabled", False)
    memory = journey._MemoryRedis()
    monkeypatch.setattr(research_preview, "_redis", lambda: memory)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


async def _approved(monkeypatch: pytest.MonkeyPatch, t1: dict[str, Any] = T1) -> Chat:
    user_id, thread_id = _seed()
    chat = Chat(user_id, thread_id, _wire(monkeypatch))
    await chat.send(MESSAGES["t1"], t1)
    await chat.send(MESSAGES["t2"], T2, option="revise")
    await chat.send(MESSAGES["t3"], T3_ALIGNED, option="approve")
    return chat


def _title(chat: Chat) -> Any:
    return next(req for req in chat.brief().live() if req.kind == "text" and req.scope == "title")


def _plain_draft(**kwargs: Any) -> dict[str, Any]:
    return {"main_creator": _propose(intents=[], **kwargs), "clip_intent_planner": []}


async def test_start_fresh_never_hands_the_old_hook_to_a_new_hook_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = await _approved(monkeypatch)
    assert _title(chat).literal == APPROVED
    fresh = _plain_draft(
        updates=[
            {
                "operation": "add",
                "kind": "text",
                "scope": "title",
                "literal": None,
                "description": "a hook about the evening light",
            }
        ]
    )
    fresh["main_creator"]["starts_fresh"] = True
    await _dismiss_card(chat)
    await chat.send("Start fresh: only the sunsets, with a hook about the evening light", fresh)
    await _dismiss_card(chat)
    await chat.send("Make it about 20 seconds", _plain_draft())
    title = _title(chat)
    assert (title.description, title.literal) == ("a hook about the evening light", None)
    # Still no inherited words; on the phone unified montage the ask is approvable and named for
    # a look after render (route disclosure: it used to hold the draft as NOT_RENDERED).
    assert chat.unready().get(title.id) == ("unverified", CHECK_AFTER_RENDER)


@pytest.mark.parametrize(
    ("option", "draft", "literal"),
    [
        pytest.param("approve", {"opening_title": NEW_HOOK}, NEW_HOOK, id="new-wording-approved"),
        pytest.param("cancel", {"opening_title": None}, None, id="wording-skipped"),
    ],
)
async def test_the_copied_hook_follows_the_approval(
    monkeypatch: pytest.MonkeyPatch, option: str, draft: dict[str, Any], literal: str | None
) -> None:
    chat = await _approved(monkeypatch)
    await _dismiss_card(chat)
    asked = await chat.send(
        "Change the hook to something about the sunsets",
        {"main_creator": _ask(NEW_HOOK, f"How about “{NEW_HOOK}”?", [])},
    )
    assert (asked.payload or {})["choice_question"]["candidate"] == NEW_HOOK
    await chat.send("ok", _plain_draft(**draft), option=option)
    title = _title(chat)
    assert (title.literal, (title.facts.get(APPROVED_COPY_FACT) or {}).get("text")) == (
        literal,
        literal,
    )


async def test_typed_words_waiting_for_a_spoken_word_are_not_promised_by_the_opening_repair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = await _approved(monkeypatch)
    await _dismiss_card(chat)
    cued = {**CASE["brief_updates"]["t5"][0], "facts": {"triggers": ["Cunda"]}}
    await chat.send(
        f"{FACTS_TEXT}. Show it when I say Cunda",
        _plain_draft(updates=[cued], opening_title=APPROVED),
    )
    assert chat.unready().get("r1") == ("needs_choice", LITERAL_MISS)


def _review_rejects(reason: str):  # noqa: ANN202
    invoke = journey._Models.invoke

    def rejecting(self, *, model: str, prompt: str, **kwargs: Any) -> ModelInvocation:  # noqa: ANN001
        if prompt.startswith("Review proposed on-screen captions"):
            self.calls["review"] += 1
            return ModelInvocation(raw_text=json.dumps({"approved": False, "reason": reason}))
        return invoke(self, model=model, prompt=prompt, **kwargs)

    return rejecting


async def test_research_for_one_ask_never_proves_another(monkeypatch: pytest.MonkeyPatch) -> None:
    second = {
        "operation": "add",
        "kind": "text",
        "scope": "global",
        "literal": None,
        "description": "Where to eat in Cunda, with sources",
        "facts": {"research": {"topic": "Where to eat in Cunda", "request_quote": "great food"}},
    }
    t1 = {**T1, "main_creator": {**T1["main_creator"]}}
    t1["main_creator"]["brief_updates"] = [*CASE["brief_updates"]["t1"], second]
    chat = await _approved(monkeypatch, t1)
    assert chat.models.calls["search"] == 1
    assert chat.unready() == {"r3": ("evidence_missing", NOT_RENDERED)}


async def test_a_research_limit_leaves_the_sourced_text_out_with_its_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rejected sourced text is never shown, and never holds the draft back: the draft goes
    ahead without it and names why in the creator's words, not the reviewer's (b165db1a)."""
    reason = "The causeway claim is not on the cited page."
    monkeypatch.setattr(journey._Models, "invoke", _review_rejects(reason))
    chat = await _approved(monkeypatch)
    assert (chat.models.calls["search"], chat.readiness().get("ready")) == (1, True)
    assert "r1" not in {req.id for req in chat.brief().live()}
    content = str(chat.replies[-1].content)
    assert "The source check found a line its cited facts don't fully support." in content
    assert reason not in content


async def test_research_preview_off_keeps_the_researched_ask_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "kria_research_preview_enabled", False)
    chat = await _approved(monkeypatch)
    assert chat.models.calls["search"] == 0
    assert chat.unready() == {"r1": ("evidence_missing", NOT_RENDERED)}


async def test_speaking_clip_research_is_a_precise_limit_not_missing_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = await journey._approve_hook(
        monkeypatch,
        {
            "main_creator": _propose(intents=[], montage_audio=journey._CAMERA_VOICE),
            "clip_intent_planner": [],
        },
        speaking=True,
    )
    disposition, reason = chat.unready()["r1"]
    assert disposition == "unsupported"
    assert "research" in reason.casefold() and "montage" in reason.casefold()
    assert chat.models.calls["search"] == 0
    assert chat.readiness()["ready"] is False


async def test_a_researched_montage_can_recover_after_a_writer_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = await journey._approve_hook(
        monkeypatch,
        {
            "main_creator": _propose(intents=[], montage_audio=journey._CAMERA_VOICE),
            "clip_intent_planner": [],
        },
        speaking=True,
    )
    assert chat.unready()["r1"][0] == "unsupported"
    await _dismiss_card(chat)
    await chat.send(
        "Use a montage instead. Keep the approved hook and the sourced Cunda introduction.",
        {"main_creator": _propose(intents=[]), "clip_intent_planner": []},
    )
    assert chat.models.calls["search"] == 1
    assert chat.readiness()["ready"] is True
    assert chat.unready() == {}
    assert journey.SOURCED_TEXT in str(chat.replies[-1].content)


def _card(chat: Chat) -> Any:
    """The last turn's approval card, or None."""
    with sync_session() as db:
        return db.execute(
            select(CreatorAgentApproval).where(CreatorAgentApproval.turn_id == chat.turn_ids[-1])
        ).scalar_one_or_none()


def _card_binding(chat: Chat) -> Any:
    card = _card(chat)
    with sync_session() as db:
        draft = db.get(CreatorEditDraft, card.draft_id)
        return KriaDraftDocument.model_validate(draft.snapshot_json).brief_binding


async def _held_after_closed_card(monkeypatch: pytest.MonkeyPatch) -> Chat:
    """A sourced montage on its card; the creator closes the card and asks for her talking
    take, whose format cannot show sourced text before approval: the draft is held."""
    montage = {"main_creator": _propose(intents=[]), "clip_intent_planner": []}
    chat = await journey._approve_hook(monkeypatch, montage, speaking=True)
    assert _card(chat) is not None and chat.models.calls["search"] == 1
    await _dismiss_card(chat)
    await chat.send(
        "Use my talking take instead. Keep the approved hook and the sourced Cunda introduction.",
        {
            "main_creator": _propose(intents=[], montage_audio=journey._CAMERA_VOICE),
            "clip_intent_planner": [],
        },
    )
    assert _card(chat) is None and chat.unready()["r1"][0] == "unsupported"
    return chat


async def test_a_hold_never_calls_a_closed_draft_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prod b165db1a, 05:37:51: "Your current draft is unchanged." after the creator's card had
    been closed at 05:33:47. Nothing was left to approve."""
    chat = await _held_after_closed_card(monkeypatch)
    content = str(chat.replies[-1].content)
    assert "unchanged" not in content
    assert "I didn't make a new draft. The last one is no longer waiting for your approval." in (
        content
    )


async def test_make_it_without_these_never_researches_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prod b165db1a turn 3f215137: "Make it without these" named the sourced facts, research ran
    again and the draft carried them anyway. The tap's draft leaves them out, searches nothing,
    and pins them as waived so the render never searches them either."""
    chat = await _held_after_closed_card(monkeypatch)
    searched = chat.models.calls["search"]
    await chat.send(
        "Make it without these",
        {"main_creator": _propose(intents=[]), "clip_intent_planner": []},
        option="simpler_version",
    )
    assert chat.models.calls["search"] == searched
    assert _card(chat) is not None
    pinned = _card_binding(chat).prepared_research
    assert pinned is not None and pinned["waived"] is True
    assert journey.SOURCED_TEXT not in str(chat.replies[-1].content)


async def test_the_writer_limit_follows_the_creators_turkish_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = {
        "main_creator": _propose(intents=[], montage_audio=journey._CAMERA_VOICE),
        "clip_intent_planner": [],
    }
    chat = await journey._approve_hook(monkeypatch, answer, speaking=True)
    # The Main Creator reads the creator's Turkish and reports it (`conversation_language`).
    turkish = {**answer, "main_creator": {**answer["main_creator"], "conversation_language": "tr"}}
    await chat.send(
        "Kaynaklı Cunda bilgilerini de istiyorum. Konuşmaları ve onayladığım başlığı koru.",
        turkish,
    )
    disposition, reason = chat.unready()["r1"]
    assert disposition == "unsupported"
    assert "araştırma" in reason and "montaj" in reason
    assert "This edit format" not in reason
    assert chat.models.calls["search"] == 0
