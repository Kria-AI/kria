"""KRI-1816: her answer to the story question is context, never a request.

The answer is a user message ("Part 1: Christmas market with Deniz") carrying
`choice_selection.rows`. Her words reach the plan only as facts on each part's media. The
answer turn itself never reaches the brief reader (`answers_intro_look_card`), but other paths
read earlier creator lines. Ways it can go wrong:

1. No brief recorded yet (KRI-814): a later message is read together with every earlier line, so
   her story words become requirements ("show Deniz").
2. Steer now: her answer's turn is stopped for a newer message, and the stopped message's words
   are read with the newer one.
3. Over-filtering: an earlier typed request (not a story answer) is dropped as well.
4. The answer names a row the question never had, or sends rows to a question without any, and
   is stored anyway (the fold would then label parts from a made-up key).
5. Every-message readers (the clip-intent planner's raw request, the choice gate's request, the
   research and suggestion pins) read her words, and the numbered "Part 1: ..." lines are taken
   as an order or a quote to place.
6. On the answer turn itself, the Main Creator reads her words as the message (or in its history)
   instead of as facts, or the facts never reach its media at all.

Real planner and runtime on real Postgres; only the model calls are stubbed.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.agents._schemas.brief_extractor import BriefExtractionOutput
from app.agents._schemas.creator_agent import AskUser
from app.config import settings
from app.database import sync_session
from app.kria import planner
from app.kria.api_schemas import SubmitTurnBody
from app.kria.planner import _load_raw_creator_request
from app.kria.request_budget import creator_request_text_sync
from app.kria.runtime import RuntimeFailure, submit_turn
from app.models import CreationThread
from app.tasks.kria_runtime import _append_sync_event, _model_message
from tests.kria.test_choice_selection_turns_postgres import CQ, _stored, _submit
from tests.kria.test_creative_brief import _ASK, _MANIFEST
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project
from tests.kria.test_steer_now_postgres import (
    PRIOR_BRIEF,
    _runtime_enabled,  # noqa: F401 - the autouse runtime switches
    _send,
    _user_message,
    _what_the_brief_reader_sees,
)

TYPED = "Make a video of my trip"
LATER = "Make it shorter"
STORY_WORDS = "Christmas market with Deniz"
MEDIA_ID = "asset-salzburg-1"


STORY_Q = {
    "version": 1,
    "question_id": str(uuid.uuid4()),
    "conflict": "story_context",
    "kind": "story_context",
    "allow_free_text": False,
    "options": [
        {"key": "told", "label": "Use my answers", "recommended": False},
        {"key": "kria", "label": "You decide", "recommended": True},
    ],
    "rows": [
        {"key": "p1", "title": "Part 1", "detail": "7 photos", "placeholder": ""},
        {"key": "p2", "title": "Part 2", "detail": "3 videos", "placeholder": ""},
    ],
}


@pytest.fixture(autouse=True)
def _choice_questions_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "kria_choice_questions_enabled", True)


def _append(thread_id: uuid.UUID, **fields: object) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id, with_for_update=True)
        _append_sync_event(db, thread, **fields)
        db.commit()


def _asked(thread_id: uuid.UUID, question: dict) -> None:
    _append(
        thread_id,
        role="assistant",
        event_type="assistant_response",
        content="What was happening in each?",
        payload={"turn_value": "question", "choice_question": question},
    )


def _story_answered(thread_id: uuid.UUID, turn_id: str) -> None:
    _asked(thread_id, STORY_Q)
    _append(
        thread_id,
        role="user",
        event_type="user_message",
        content=f"Part 1: {STORY_WORDS}",
        payload={
            "turn_id": turn_id,
            "choice_selection": {
                "question_id": STORY_Q["question_id"],
                "option_key": "told",
                "rows": {"p1": STORY_WORDS},
            },
        },
    )


@pytest.mark.asyncio
async def test_no_brief_yet_a_later_message_does_not_read_her_story_words(monkeypatch) -> None:  # noqa: ANN001
    """F1 and F3: the KRI-814 read of earlier lines keeps her typed request, not her story words."""
    user_id, thread_id, _ = _seed_runtime_project()
    await _send(user_id, thread_id, TYPED)
    _story_answered(thread_id, turn_id=str(uuid.uuid4()))
    later = await _send(user_id, thread_id, LATER)

    seen = await _what_the_brief_reader_sees(
        monkeypatch,
        user_id=user_id,
        thread_id=thread_id,
        message=LATER,
        turn_id=later.turn_id,
        prior=None,
    )

    assert TYPED in seen
    assert LATER in seen
    assert STORY_WORDS not in seen


@pytest.mark.asyncio
async def test_a_stopped_story_answer_is_not_read_with_the_newer_message(monkeypatch) -> None:  # noqa: ANN001
    """F2: Steer now reads a stopped message with the newer one, but not a story answer."""
    user_id, thread_id, _ = _seed_runtime_project()
    answer_turn = str(uuid.uuid4())
    _story_answered(thread_id, turn_id=answer_turn)
    later = await _send(user_id, thread_id, LATER)
    _append(
        thread_id,
        role="system",
        event_type="turn_cancelled",
        content=None,
        payload={"turn_id": answer_turn, "steered_to_turn_id": later.turn_id},
    )

    seen = await _what_the_brief_reader_sees(
        monkeypatch,
        user_id=user_id,
        thread_id=thread_id,
        message=LATER,
        turn_id=later.turn_id,
        prior=PRIOR_BRIEF,
    )

    assert LATER in seen
    assert STORY_WORDS not in seen


@pytest.mark.asyncio
async def test_every_message_readers_read_her_story_answer_as_a_neutral_line() -> None:
    """F5 and F3: her typed lines stay word for word; the story answer is one neutral line."""
    user_id, thread_id, _ = _seed_runtime_project()
    await _send(user_id, thread_id, TYPED)
    _story_answered(thread_id, turn_id=str(uuid.uuid4()))
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            raw = await _load_raw_creator_request(db, thread_id=thread_id, user_message=LATER)
    finally:
        await engine.dispose()
    with sync_session() as db:
        pinned = creator_request_text_sync(db, thread_id=thread_id, through_sequence=None)

    for read in (raw, pinned):
        assert TYPED in read
        assert STORY_WORDS not in read
        assert "Part 1" not in read
    assert LATER in raw


def _rows(question: dict, rows: dict[str, str]) -> dict:
    return {"question_id": question["question_id"], "option_key": "told", "rows": rows}


@pytest.mark.asyncio
async def test_row_answers_are_stored_only_for_the_rows_asked() -> None:
    """F4: an asked row is stored; a made-up row, or rows on a plain question, is a 422."""
    user_id, thread_id, _ = _seed_runtime_project()
    _asked(thread_id, STORY_Q)
    with pytest.raises(RuntimeFailure) as made_up:
        await _submit(user_id, thread_id, _rows(STORY_Q, {"p9": STORY_WORDS}))
    assert made_up.value.status_code == 422
    assert made_up.value.code == "choice_selection_invalid"
    await _submit(user_id, thread_id, _rows(STORY_Q, {"p1": STORY_WORDS}))
    assert _stored(thread_id) == [_rows(STORY_Q, {"p1": STORY_WORDS})]

    user_id, thread_id, _ = _seed_runtime_project()
    _asked(thread_id, CQ)
    with pytest.raises(RuntimeFailure) as plain:
        await _submit(
            user_id, thread_id, {**_rows(CQ, {"p1": STORY_WORDS}), "option_key": "group_first"}
        )
    assert plain.value.code == "choice_selection_invalid"


async def _answer_story(user_id: uuid.UUID, thread_id: uuid.UUID) -> str:
    """The app sends her row as the card does: her words as the bubble, the rows as the answer."""
    rows = {**STORY_Q, "rows": [{**STORY_Q["rows"][0], "media_ids": [MEDIA_ID]}]}
    _asked(thread_id, rows)
    with sync_session() as db:
        revision = db.get(CreationThread, thread_id).revision
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            accepted, _ = await submit_turn(
                db,
                thread_id=thread_id,
                creator_id=user_id,
                body=SubmitTurnBody(
                    message=f"Part 1: {STORY_WORDS}",
                    client_event_id=f"story-{uuid.uuid4().hex}",
                    expected_thread_revision=revision,
                    choice_selection=_rows(rows, {"p1": STORY_WORDS}),
                ),
            )
    finally:
        await engine.dispose()
    return accepted.turn_id


async def _what_the_main_creator_gets(monkeypatch, user_id, thread_id, turn_id):  # noqa: ANN001, ANN202
    """The model input the real planner builds for ``turn_id``."""
    with sync_session() as db:
        item_id = db.get(CreationThread, thread_id).active_plan_item_id
    source = _user_message(thread_id, turn_id)
    message = _model_message(source)  # what the worker hands the planner
    monkeypatch.setattr(settings, "kria_creative_brief_enabled", True)
    monkeypatch.setattr(settings, "kria_creative_brief_user_ids", [])
    manifest = _MANIFEST.model_copy(update={"item_id": str(item_id)})
    media = [{"media_id": MEDIA_ID, "kind": "photo", "facts": []}]
    monkeypatch.setattr(
        planner, "resolve_item_creator_context", AsyncMock(return_value=(manifest, media))
    )
    monkeypatch.setattr(planner, "load_latest_brief", AsyncMock(return_value=PRIOR_BRIEF))
    given = []

    async def _creator(inputs, **_kw):  # noqa: ANN001, ANN202
        given.append(inputs.agent_input)
        return SimpleNamespace(action=AskUser(**_ASK), brief_updates=[])

    async def _extractor(_inputs, **_kw):  # noqa: ANN001, ANN202
        return BriefExtractionOutput(brief_updates=[])

    monkeypatch.setattr(planner, "_call_main_creator", _creator)
    monkeypatch.setattr(planner, "_call_brief_extractor", _extractor)
    token = planner.answering_through_sequence.set(source.sequence)
    engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            await planner.plan_live_turn(
                db, thread_id=thread_id, item_id=item_id, creator_id=user_id, user_message=message
            )
    finally:
        planner.answering_through_sequence.reset(token)
        await engine.dispose()

    assert given, "the Main Creator never ran"
    return given[-1]


@pytest.mark.asyncio
async def test_on_the_answer_turn_her_words_are_facts_not_the_message(monkeypatch) -> None:  # noqa: ANN001
    """F6: the turn her answer starts gives the Main Creator her words only on the part's media."""
    user_id, thread_id, _ = _seed_runtime_project()
    await _send(user_id, thread_id, TYPED)
    turn_id = await _answer_story(user_id, thread_id)
    agent_input = await _what_the_main_creator_gets(monkeypatch, user_id, thread_id, turn_id)
    assert STORY_WORDS not in agent_input.user_message
    assert all(STORY_WORDS not in str(row.get("content")) for row in agent_input.conversation)
    assert STORY_WORDS not in str(agent_input.creator_request or "")
    facts = next(row for row in agent_input.media_context if row["media_id"] == MEDIA_ID)["facts"]
    assert {"kind": "creator", "value": STORY_WORDS, "provenance": "creator"} in facts
    assert any(TYPED in str(row.get("content")) for row in agent_input.conversation)


@pytest.mark.asyncio
@pytest.mark.parametrize("tapped", [True, False], ids=["tap", "typed_label"])
async def test_only_a_tap_on_a_title_look_is_marked_for_the_main_creator(
    monkeypatch, tapped
) -> None:  # noqa: ANN001
    """KRI-1912: the model read the label "Serif + script" as a font it could only half give."""
    user_id, thread_id, _ = _seed_runtime_project()
    await _send(user_id, thread_id, TYPED)
    question = {
        "version": 1,
        "question_id": str(uuid.uuid4()),
        "conflict": "intro_look",
        "kind": "intro_look",
        "allow_free_text": True,
        "options": [
            {"key": "script_serif", "label": "Serif + script", "recommended": False},
            {"key": "plain", "label": "Just the title", "recommended": False},
        ],
    }
    if tapped:
        _asked(thread_id, question)
        answer = {"question_id": question["question_id"], "option_key": "script_serif"}
        turn_id = (await _submit(user_id, thread_id, answer)).turn_id
    else:
        turn_id = (await _send(user_id, thread_id, "Serif + script")).turn_id
    agent_input = await _what_the_main_creator_gets(monkeypatch, user_id, thread_id, turn_id)
    assert agent_input.picked_intro_look is tapped
