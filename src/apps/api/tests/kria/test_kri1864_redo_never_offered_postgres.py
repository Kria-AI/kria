"""KRI-1864 recheck: a bare "Yeniden yap" plans a fresh version in a chat that never offered it.

Production thread f952536f (Montage, TestFlight 2273, 2026-12-26, events 23-37), read with
``scripts/admin.py --prod GET``: the creator corrected a chat edit ("not that, only make the title
red": one receipt that undid the edit and then changed the colour), then "Başlığı sarı yap" was
applied, then "Yeniden yap" got "Başlık zaten sarı ... Neyi yeniden yapmamı istersin?". The chat
had never shown the fresh-version offer, so ``_accepts_redo_offer`` was false; the brief extractor
read the word as an edit of the title and the edit copilot asked. Nothing told her which words
start a remake, and her next guess ("Videoyu baştan yeniden yap") worked.

Real submit -> worker -> planner -> compiler -> draft commit on PostgreSQL. Only the model answers
are scripted: the brief extractor's reading, the edit copilot's JSON (through its real parser, on
the real snapshot, so the undo is the real undo) and the Main Creator's JSON.

Ways this goes wrong, written before the fix:
1. No offer was ever shown, so the word is not ours and the copilot asks "redo what?" (the
   incident).
2. An undo further back still blocks the word although edits were applied after it (the
   incident's chat too). A later change replaces the undone one, so "redo" cannot mean it.
3. The fix takes the word right after an undo as a remake: there "redo" can mean the undone
   change. It stays the model's (KRI-1864's own rule, also pinned in
   ``test_kri1864_redo_word_postgres.py``).
4. In that case the COPILOT asks, and its question names no phrase that works: only the
   extractor's question carried the offer.
5. The phrase that question names does not work when she sends it.
6. A question asked about anything else gets the offer.
7. With no video in the chat yet the word changes meaning: there is nothing to redo.
8. While a wording question is open ("How about this title?"), "redo" asks for other words, not
   for a new video.
9. The offer pushes a long question over the reply limit, or is written twice.
10. The Main Creator reads the bare word and asks what to redo, as the copilot did. Its prompt says
    what the word means, and a question is looked at once more; one it still needs reaches her.
11. The chat has a scene Kria made (thread 275f9d57). A new version is made without it and nothing
    says so yet, so there the word is read as before this change, offered or not.
12. The new version drops something she asked for on the way ("Başlığı sarı yap").

The phone check of that fix (KRI-1960, 2026-12-29): she made the title red, sent "Geri al", then
"Yeniden yap". The red came back, which is a fair reading, but the reply was only "Yapıldı: başlık
için renk → kırmızı." and never said which words start a fresh version. More ways, written before
that fix:
13. After an undo the model puts the undone change back and the receipt names no words for a fresh
    version (the check). With receipt rows the phone shows the lead instead of the reply, so
    the words must be on both.
14. The words on that receipt do not work when she sends them.
15. The fix asks first, or calls one more model, instead of putting her change back.
16. She undoes the change again: "yeniden yap" must mean that undo, not the older receipt's offer.
17. The receipt of any other edit gets the words too, and so does one in a chat with a Kria scene.
18. The edit made for the word is refused, so nothing changed, and the reply is a dead end.
19. The word brings back a title and the reply is a wording question. There "yeniden yap" asks for
    other words, so a reply that offers a new video for it would be false.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.agents.edit_copilot import EditCopilotAgent
from app.config import settings
from app.database import sync_session
from app.kria import planner
from app.kria.brief import BriefUpdate, load_latest_brief_sync
from app.kria.contracts import MAX_PLAN_RESPONSE_CHARS
from app.models import (
    CreationThread,
    CreativeBriefVersion,
    CreatorAgentApproval,
    CreatorAgentSession,
    CreatorEditDraft,
    Job,
)
from app.services import kria_editor_undo
from app.services.client_protocol import bind_sending_build, unbind_sending_build
from app.tasks import kria_runtime
from tests.kria.test_editor_state_turns_postgres import _seed_job
from tests.kria.test_kri945_global_text_journey import (  # noqa: F401
    CASE,
    T1,
    T2,
    Chat,
    _dispose_async_engine,  # autouse
    _flags,  # autouse: the production profile
    _propose,
    _seed,
    _wire,
)

PHONE = 50
MORE_FUN = "Daha eğlenceli yap"
ONLY_RED = "Hayır onu demedim. sadece başlığı kırmızı yap"
YELLOW = "Başlığı sarı yap"
UNDO_THAT = "Bunu geri al"
SLOWER = "Şu kısmı yavaşlat"
REDO_WORD = "Yeniden yap"
NEW_TITLE = "Videoyu baştan kur, açılış yazısını da sen yaz"
# The copilot's own question on the incident's turn, and one that has nothing to do with a redo.
WHAT_AGAIN = "Başlık zaten sarı. Neyi yeniden yapmamı istersin?"
WHICH_PART = "Hangi kısmı yavaşlatayım?"

FONT = {
    "op": "patch_text_style",
    "bar_index": 0,
    "patch": {"font_family": "Bebas Neue", "shadow_enabled": True},
}
UNDO = {"op": "undo_last_edit"}
PHRASE = planner._REDO_OFFER_TR.strip()
RED_AGAIN = "Başlığı kırmızı yap"
ADD_TITLE = 'Başlık olarak "Sarı günler" yaz'


def _colour(value: str) -> dict[str, Any]:
    return {"op": "patch_text_style", "bar_index": 0, "patch": {"color": value}}


COPILOT: dict[str, list[dict[str, Any]] | str] = {
    MORE_FUN: [FONT],
    ONLY_RED: [UNDO, _colour("#FF0000")],
    YELLOW: [_colour("#FFD600")],
    RED_AGAIN: [_colour("#FF0000")],
    ADD_TITLE: [{"op": "add_text", "text": "Sarı günler", "start_s": 0, "end_s": 2}],
    UNDO_THAT: [UNDO],
    SLOWER: WHICH_PART,
    REDO_WORD: WHAT_AGAIN,
}


def _montage(monkeypatch: pytest.MonkeyPatch, *, with_video: bool = True) -> Chat:
    """A Turkish Montage chat with a finished video, its brief on, as production runs it."""
    monkeypatch.setattr(settings, "kria_editor_state_turns_enabled", True)
    monkeypatch.setattr(
        "app.tasks.kria_runtime.enqueue_editor_commit_render", lambda *_a, **_k: None
    )
    monkeypatch.setattr("app.tasks.kria_runtime.extract_kria_brief.apply_async", lambda **_: None)
    user_id, thread_id = _seed()
    chat = Chat(user_id, thread_id, _wire(monkeypatch))
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id, with_for_update=True)
        thread.state = {**(thread.state or {}), "reply_language": "tr"}
        session_id = thread.active_creator_agent_session_id
        db.commit()
    if with_video:
        job_id = _seed_job(user_id, session_id)
        with sync_session() as db:
            db.get(CreationThread, thread_id, with_for_update=True).active_job_id = job_id
            assert db.get(CreatorAgentSession, session_id).target_job_id == job_id
            # A finished video was approved, so its request was read into a brief.
            db.add(CreativeBriefVersion(thread_id=thread_id, version=1, requirements=[]))
            db.commit()

    async def extractor(inputs, **_kwargs):  # noqa: ANN001, ANN202
        # Production's reading: every message here, the bare word included, edits this video.
        message = inputs.agent_input.user_message
        kind = "style" if message in (MORE_FUN, ONLY_RED, YELLOW, RED_AGAIN) else None
        updates = [BriefUpdate(kind=kind, scope="title", description=message)] if kind else []
        scope = "rebuild" if message == NEW_TITLE else "edit"
        return SimpleNamespace(brief_updates=updates, request_scope=scope, clarification=None)

    monkeypatch.setattr(planner, "_call_brief_extractor", extractor)

    def copilot(agent, input, **_kwargs):  # noqa: ANN001, ANN202
        message = input.utterance.strip().rsplit("\n", 1)[-1].strip()
        answer = COPILOT[REDO_WORD if planner._is_redo_word(message) else message]
        asks = isinstance(answer, str)
        return agent.parse(
            json.dumps(
                {
                    "intent": "edit",
                    "confidence": 0.95,
                    "needs_clarification": asks,
                    "reply": answer if asks else "Tamam.",
                    "ops": [] if asks else answer,
                }
            ),
            input,
        )

    monkeypatch.setattr("app.routes._copilot.default_client", lambda: object())
    monkeypatch.setattr(EditCopilotAgent, "run", copilot)
    return chat


def _head(thread_id: uuid.UUID) -> CreatorEditDraft | None:
    with sync_session() as db:
        return db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.thread_id == thread_id, CreatorEditDraft.is_head.is_(True)
            )
        )


async def _say(chat: Chat, message: str, answers: dict[str, Any] | None = None):  # noqa: ANN202
    """One message as the phone sends it: its editor holds the chat's newest draft."""
    head = _head(chat.thread_id)
    state = {"base_generation": "generation-1", "client_state_id": uuid.uuid4().hex, "lanes": {}}
    payload = (head.snapshot_json or {}).get("editor_payload") if head is not None else None
    if payload:
        state["draft_revision"] = head.draft_revision
        state["lanes"] = {"text_elements": payload["text_elements"]}
    token = bind_sending_build(PHONE)
    try:
        return await chat.send(message, answers or {}, editor_state=state)
    finally:
        unbind_sending_build(token)


def _title(chat: Chat) -> dict[str, Any]:
    rows = _head(chat.thread_id).snapshot_json["editor_payload"]["text_elements"]
    return next(row for row in rows if row["id"] == "hook")


def _title_words(chat: Chat) -> list[str]:
    rows = _head(chat.thread_id).snapshot_json["editor_payload"].get("text_elements")
    return [row["text"] for row in rows or []]


def _fresh_version() -> dict[str, Any]:
    return {"main_creator": _propose(intents=[], opening_title=None), "clip_intent_planner": []}


class _Answers(dict):
    """The Main Creator's answers in turn, one per call; the last one repeats."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        super().__init__(_fresh_version())
        self.left = list(answers)

    def __getitem__(self, key: str) -> Any:
        if key != "main_creator":
            return super().__getitem__(key)
        return self.left.pop(0) if len(self.left) > 1 else self.left[0]


def _assert_plan_card(chat: Chat, reply) -> None:  # noqa: ANN001
    """The word became a fresh plan with its approval card, and asked nothing."""
    assert reply.event_type == "draft_applied", reply.content
    assert chat.strategy["rationale"] == CASE["strategy"]["rationale"], chat.strategy
    with sync_session() as db:
        assert db.scalar(
            select(CreatorAgentApproval.id).where(CreatorAgentApproval.turn_id == chat.turn_ids[-1])
        ), "no approval card"


def _assert_asked(chat: Chat, reply, question: str) -> None:  # noqa: ANN001
    assert reply.event_type == "assistant_response", reply.content
    assert reply.payload["turn_value"] == "question", reply.payload
    assert not chat.planned.plan.intents, "a question starts nothing"
    assert reply.content == question, reply.content


@pytest.mark.asyncio
async def test_the_word_plans_a_fresh_version_after_an_older_undo(monkeypatch) -> None:
    """Failure modes 1 and 2: thread f952536f, events 23-34."""
    chat = _montage(monkeypatch)
    assert (await _say(chat, MORE_FUN)).event_type == "draft_applied"
    corrected = await _say(chat, ONLY_RED)
    assert corrected.content.startswith("Son değişikliğimi geri aldım"), corrected.content
    assert "Ardından" in corrected.content, corrected.content
    yellow = await _say(chat, YELLOW)
    assert yellow.event_type == "draft_applied", yellow.content
    assert _title(chat)["color"] == "#FFD600"

    _assert_plan_card(chat, await _say(chat, REDO_WORD, _fresh_version()))


@pytest.mark.asyncio
async def test_the_word_plans_right_after_the_video(monkeypatch) -> None:
    """Failure mode 1 with nothing else in the chat: the finished video, then the word."""
    chat = _montage(monkeypatch)
    _assert_plan_card(chat, await _say(chat, "yeniden yap.", _fresh_version()))


@pytest.mark.asyncio
async def test_the_new_version_keeps_every_saved_ask(monkeypatch) -> None:
    """Failure mode 12: the asks of the first request and of a chat edit, word for word."""
    chat = _montage(monkeypatch)

    def asks() -> list[dict[str, Any]]:
        with sync_session() as db:
            return [r.model_dump() for r in load_latest_brief_sync(db, chat.thread_id).live()]

    await _say(chat, YELLOW)
    before = asks()
    assert [ask["description"] for ask in before] == [YELLOW]
    _assert_plan_card(chat, await _say(chat, REDO_WORD, _fresh_version()))
    assert asks() == before


@pytest.mark.asyncio
async def test_right_after_an_undo_the_copilots_question_names_the_phrase(monkeypatch) -> None:
    """Failure modes 3, 4 and 5."""
    chat = _montage(monkeypatch)
    assert (await _say(chat, YELLOW)).event_type == "draft_applied"
    undone = await _say(chat, UNDO_THAT)
    assert undone.content.startswith("Son değişikliğimi geri aldım"), undone.content

    asked = await _say(chat, REDO_WORD)
    _assert_asked(chat, asked, WHAT_AGAIN + planner._REDO_OFFER_TR)
    _assert_plan_card(chat, await _say(chat, REDO_WORD, _fresh_version()))


@pytest.mark.asyncio
async def test_a_question_about_something_else_stays_alone(monkeypatch) -> None:
    """Failure mode 6."""
    chat = _montage(monkeypatch)
    _assert_asked(chat, await _say(chat, SLOWER), WHICH_PART)


@pytest.mark.asyncio
async def test_a_long_question_keeps_the_phrase_within_the_limit(monkeypatch) -> None:
    """Failure mode 9."""
    chat = _montage(monkeypatch)
    monkeypatch.setitem(COPILOT, REDO_WORD, "Neyi yeniden yapayım? " + "Başlığı mı? " * 120)
    assert (await _say(chat, YELLOW)).event_type == "draft_applied"
    await _say(chat, UNDO_THAT)

    asked = await _say(chat, REDO_WORD)
    assert asked.payload["turn_value"] == "question", asked.content
    assert len(asked.content) <= MAX_PLAN_RESPONSE_CHARS
    assert asked.content.endswith(planner._REDO_OFFER_TR), asked.content[-200:]
    assert asked.content.count(planner._REDO_OFFER_TR) == 1


@pytest.mark.asyncio
async def test_the_word_does_not_count_as_ours_before_a_video(monkeypatch) -> None:
    """Failure mode 7: with no video the message is an ordinary first request."""
    chat = _montage(monkeypatch, with_video=False)
    seen: list[bool] = []
    accepts = planner._accepts_redo_offer

    async def recorded(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        seen.append(await accepts(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(planner, "_accepts_redo_offer", recorded)
    await _say(chat, REDO_WORD, _fresh_version())
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_word_answers_an_open_wording_question(monkeypatch) -> None:
    """Failure mode 8: "How about this title?" -> "redo" asks for other words. The Main Creator
    reads it with the open question, and is not told she wants a new video."""
    chat = _montage(monkeypatch)
    asked = await _say(chat, NEW_TITLE, T1)
    assert (asked.payload.get("choice_question") or {}).get("candidate"), asked.content
    again = await _say(chat, REDO_WORD, T2)
    assert (again.payload.get("choice_question") or {}).get("candidate"), again.content
    assert "FRESH VERSION" not in chat.models.main_prompts[-1]


ASKS_WHAT = {
    "action": {
        "kind": "ask_user",
        "question": "Neyi yeniden yapmamı istersin?",
        "reason_code": "ambiguous_request",
    },
    "brief_updates": [],
    "delegates_all_choices": False,
    "starts_fresh": False,
}


@pytest.mark.asyncio
async def test_the_main_creator_is_told_what_the_word_means(monkeypatch) -> None:
    """Failure mode 10."""
    chat = _montage(monkeypatch)
    answers = _Answers(ASKS_WHAT, _fresh_version()["main_creator"])
    _assert_plan_card(chat, await _say(chat, REDO_WORD, answers))
    asked, again = chat.models.main_prompts
    assert "FRESH VERSION" in asked and "SERVER CHECK" not in asked
    assert "FRESH VERSION" in again and "SERVER CHECK" in again


@pytest.mark.asyncio
async def test_a_question_the_main_creator_repeats_reaches_her(monkeypatch) -> None:
    """Failure mode 10: asked twice, no more. She is not sent round the same word again."""
    chat = _montage(monkeypatch)
    asked = await _say(chat, REDO_WORD, _Answers(ASKS_WHAT))
    _assert_asked(chat, asked, "Neyi yeniden yapmamı istersin?")
    assert chat.models.calls["main_creator"] == 2


@pytest.mark.asyncio
async def test_a_chat_with_a_kria_scene_reads_the_word_as_before(monkeypatch) -> None:
    """Failure mode 11: no plan without an offer, and after one no new reading of the word."""
    chat = _montage(monkeypatch)
    with sync_session() as db:
        thread = db.get(CreationThread, chat.thread_id, with_for_update=True)
        thread.state = {**thread.state, "scene_sets": {str(uuid.uuid4()): {"scenes": []}}}
        db.commit()

    _assert_asked(chat, await _say(chat, REDO_WORD), WHAT_AGAIN)

    monkeypatch.setitem(COPILOT, SLOWER, WHICH_PART + planner._REDO_OFFER_TR)
    await _say(chat, SLOWER)
    asked = await _say(chat, REDO_WORD, _Answers(ASKS_WHAT))
    _assert_asked(chat, asked, "Neyi yeniden yapmamı istersin?")
    assert chat.models.calls["main_creator"] == 1
    assert "FRESH VERSION" not in chat.models.main_prompts[-1]


def _puts_red_back(monkeypatch: pytest.MonkeyPatch, *, stated: bool = False) -> None:
    """The models read the word as the undone change. ``stated``: the extractor also writes it down
    as an ask, so the receipt has a row."""
    monkeypatch.setitem(COPILOT, REDO_WORD, COPILOT[RED_AGAIN])
    if not stated:
        return
    read = planner._call_brief_extractor

    async def extractor(inputs, **kwargs):  # noqa: ANN001, ANN003, ANN202
        output = await read(inputs, **kwargs)
        if planner._is_redo_word(inputs.agent_input.user_message):
            output.brief_updates = [BriefUpdate(kind="style", scope="title", description=RED_AGAIN)]
        return output

    monkeypatch.setattr(planner, "_call_brief_extractor", extractor)


async def _undone_red(chat: Chat) -> str:
    """The title is made red, then the red is undone. Returns the colour it went back to."""
    assert (await _say(chat, YELLOW)).event_type == "draft_applied"
    red = await _say(chat, RED_AGAIN)
    assert red.event_type == "draft_applied", red.content
    assert PHRASE not in red.content, "an ordinary edit offers nothing"
    assert PHRASE not in str(red.payload.get("reply_lead"))
    undone = await _say(chat, UNDO_THAT)
    assert undone.content.startswith("Son değişikliğimi geri aldım"), undone.content
    assert PHRASE not in undone.content
    assert _title(chat)["color"] == "#FFD600"
    return "#FFD600"


@pytest.mark.asyncio
@pytest.mark.parametrize("stated", [False, True], ids=["reply", "receipt_rows"])
async def test_the_change_put_back_after_an_undo_names_the_phrase(monkeypatch, stated) -> None:
    """Failure modes 13, 14 and 15: the phone check of 2026-12-29."""
    chat = _montage(monkeypatch)
    _puts_red_back(monkeypatch, stated=stated)
    await _undone_red(chat)

    again = await _say(chat, REDO_WORD)
    assert again.event_type == "draft_applied", again.content
    assert _title(chat)["color"] == "#FF0000", "her change is back, with no question first"
    assert not chat.models.calls.get("main_creator"), "no model is asked beyond an ordinary edit's"
    assert again.content.startswith("Yapıldı"), again.content
    assert again.content.endswith(f"\n{PHRASE}"), again.content
    assert again.content.count(PHRASE) == 1, again.content
    lead = again.payload.get("reply_lead")
    assert bool(lead) is stated, again.payload
    if stated:
        assert lead.endswith(f" {PHRASE}") and lead.count(PHRASE) == 1, lead

    _assert_plan_card(chat, await _say(chat, REDO_WORD, _fresh_version()))


@pytest.mark.asyncio
async def test_an_undo_after_that_receipt_beats_its_offer(monkeypatch) -> None:
    """Failure mode 16."""
    chat = _montage(monkeypatch)
    _puts_red_back(monkeypatch)
    before = await _undone_red(chat)
    await _say(chat, REDO_WORD)
    await _say(chat, UNDO_THAT)
    assert _title(chat)["color"] == before

    again = await _say(chat, REDO_WORD)
    assert _title(chat)["color"] == "#FF0000", again.content
    assert again.content.endswith(PHRASE), again.content


@pytest.mark.asyncio
async def test_a_chat_with_a_kria_scene_gets_no_phrase_on_the_receipt(monkeypatch) -> None:
    """Failure mode 17: there the word starts nothing new (failure mode 11)."""
    chat = _montage(monkeypatch)
    _puts_red_back(monkeypatch)
    await _undone_red(chat)
    with sync_session() as db:
        thread = db.get(CreationThread, chat.thread_id, with_for_update=True)
        thread.state = {**thread.state, "scene_sets": {str(uuid.uuid4()): {"scenes": []}}}
        db.commit()

    again = await _say(chat, REDO_WORD)
    assert _title(chat)["color"] == "#FF0000", again.content
    assert PHRASE not in again.content, again.content


@pytest.mark.asyncio
@pytest.mark.parametrize("refused_by", ["copilot", "op", "editor_state"])
async def test_a_refused_edit_after_an_undo_names_the_phrase(monkeypatch, refused_by) -> None:
    """Failure mode 18: refused by the copilot's own check (an undo cannot be undone from chat), or
    later, by the commit."""
    chat = _montage(monkeypatch)
    _puts_red_back(monkeypatch)
    before = await _undone_red(chat)
    if refused_by == "copilot":
        monkeypatch.setitem(COPILOT, REDO_WORD, [UNDO])
    else:
        error = {
            "op": kria_runtime.KriaEditorOpError("bu başlık artık yok"),
            "editor_state": kria_editor_undo.ChatUndoUnavailable(
                kria_editor_undo.unavailable_reply()
            ),
        }[refused_by]

        def refuse(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
            raise error

        monkeypatch.setattr(kria_runtime, "compile_editor_ops", refuse)

    refused = await _say(chat, REDO_WORD)
    assert refused.event_type == "assistant_response", refused.content
    assert _title(chat)["color"] == before
    assert refused.content.endswith(f" {PHRASE}"), refused.content
    assert refused.content.count(PHRASE) == 1
    _assert_plan_card(chat, await _say(chat, REDO_WORD, _fresh_version()))


@pytest.mark.asyncio
async def test_a_wording_question_after_an_undo_offers_no_new_video(monkeypatch) -> None:
    """Failure mode 19."""
    chat = _montage(monkeypatch)
    monkeypatch.setitem(COPILOT, REDO_WORD, COPILOT[ADD_TITLE])

    async def nothing_said(**_kwargs) -> None:  # noqa: ANN003
        return None

    monkeypatch.setattr(planner, "_title_options_plan", nothing_said)
    with sync_session() as db:
        job = db.get(
            Job, db.get(CreationThread, chat.thread_id).active_job_id, with_for_update=True
        )
        variant = {**job.assembly_plan["variants"][0], "text_elements": []}
        job.assembly_plan = {**job.assembly_plan, "variants": [variant]}
        db.commit()
    added = await _say(chat, ADD_TITLE)
    assert added.event_type == "draft_applied", added.content
    assert _title_words(chat) == ["Sarı günler"]
    await _say(chat, UNDO_THAT)
    assert _title_words(chat) == []

    asked = await _say(chat, REDO_WORD)
    assert (asked.payload.get("choice_question") or {}).get("creative_target") == "opening_title"
    assert PHRASE not in asked.content, asked.content
