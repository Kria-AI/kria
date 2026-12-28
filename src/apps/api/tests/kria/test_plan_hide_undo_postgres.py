"""KRI-1862 follow-up: after "I don't want this plan", "Plan hidden" with Undo.

Failure modes, written before the code (real Postgres, real submit / worker / decide):

- U1 Undo after a hide -> the same create card comes back (same turn, draft, render, words, a
  fresh expiry) and approving it renders once.
- U2 Undo makes no model call and publishes no worker.
- U3 Two Undo taps at once -> one pending card; both taps answer with it, neither is an error.
- U4 A new message sent after the hide, still running or queued -> Undo is refused with
  ``plan_undo_unavailable`` and nothing changes.
- U5 A new message sent after the hide that already finished -> refused the same way: the plan
  the creator asked past does not come back.
- U6 The card timed out instead of being hidden -> refused (not included in this ticket).
- U7 A card that was never hidden (still pending, or approved) -> refused.
- U8 Another creator's card -> 404, nothing changes.
- U9 Switch off (``KRIA_ORDER_CONFIRM_REISSUES_APPROVAL_ENABLED=false``) -> refused before any
  row is read; the capability says false.

Review follow-up (Tadic, #prs 2026-12-26), written before the client change:

- U10 Leaving and reopening the chat (or relaunching the app) loses the screen's "Plan hidden"
  line. The thread's own events must still say the plan can come back: the deny of a create card
  (not a retry card) is the newest card event and nothing the creator sent follows it. Undo from
  the reopened chat brings the same card back.
- U11 Undo's answer is lost after the server applied it, and the creator taps Undo again: the
  retry answers with the card the first tap brought back, makes no model call, starts no turn
  and publishes no worker. A reopened chat sees that card in the events.

Self-review (2026-12-27), written before the server change:

- U12 The message was sent while the card was still up, so it waited behind the card and its event
  comes before the hide. It is answered after the hide -> refused, still waiting or finished: the
  creator has asked past the plan.
- U13 That waiting message was taken back before the hide -> nothing was asked, Undo still works.
- U14 The card Undo brought back ran out of time and the sweep has not closed it yet -> refused, not
  answered as if a working card were back.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.kria.api_schemas import SubmitTurnBody
from app.kria.runtime import RuntimeFailure, cancel_turn, undo_plan_hide
from app.models import CreatorAgentApproval, CreatorAgentExecution, CreatorAgentTurn
from app.services.client_protocol import CLIP_ORDER_CARD_PROTOCOL
from tests.kria.test_clip_order_card_turns_postgres import (
    _approvals,
    _capture_dispatch,
    _decide,
    _draft,
    _events,
    _flags,  # noqa: F401 - autouse fixture
    _no_model,
    _pending_on,
    _render_approval,
    _revision,
    _seed,
    _submit,
    _turn_status,
)


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """The draft carries a brief binding, as in production (the reissue tests' fixture)."""
    monkeypatch.setattr(settings, "kria_brief_binding_enabled", True)


async def _undo(user_id: uuid.UUID, thread_id: uuid.UUID, approval_id: uuid.UUID):  # noqa: ANN202
    async with AsyncSessionLocal() as db:
        return await undo_plan_hide(
            db, thread_id=thread_id, approval_id=approval_id, creator_id=user_id
        )


async def _hidden(user_id, thread_id, monkeypatch) -> CreatorAgentApproval:  # noqa: ANN001
    await _draft(user_id, thread_id, monkeypatch, protocol=CLIP_ORDER_CARD_PROTOCOL)
    closed = _pending_on(thread_id)
    denied, _ = await _decide(user_id, thread_id, closed.id, "deny")
    assert denied.status == "denied"
    return closed


_SAME = (
    "turn_id",
    "session_id",
    "draft_id",
    "draft_revision",
    "target_job_id",
    "target_variant_id",
    "target_generation_id",
    "target_manifest_hash",
    "target_ownership_epoch",
    "execution_ids",
    "consequence_summary",
    "cost_summary",
)


def _assert_back(thread_id: uuid.UUID, closed: CreatorAgentApproval) -> CreatorAgentApproval:
    """The same card, fresh expiry, announced right after the deny by the event clients draw."""
    again = _pending_on(thread_id)
    assert again.id != closed.id
    assert {k: getattr(again, k) for k in _SAME} == {k: getattr(closed, k) for k in _SAME}
    assert again.expires_at > closed.expires_at
    tail = _events(thread_id)[-2:]
    assert [e.event_type for e in tail] == ["approval_denied", "approval_requested"]
    assert tail[-1].payload["approval_id"] == str(again.id)
    assert tail[-1].payload["reissued_from_approval_id"] == str(closed.id)
    assert _turn_status(str(closed.turn_id)) == "awaiting_approval"
    with sync_session() as db:
        execution = db.get(CreatorAgentExecution, uuid.UUID(again.execution_ids[0]))
        assert execution.status == "awaiting_approval"
        assert execution.result["approval_id"] == str(again.id)
    return again


def _state(thread_id: uuid.UUID) -> tuple:
    return (
        [(a.id, a.status) for a in _approvals(thread_id)],
        [e.event_type for e in _events(thread_id)],
        _revision(thread_id),
    )


async def _refused(user_id, thread_id, approval_id, code="plan_undo_unavailable") -> None:  # noqa: ANN001
    before = _state(thread_id)
    with pytest.raises(RuntimeFailure) as refused:
        await _undo(user_id, thread_id, approval_id)
    assert refused.value.code == code
    assert _state(thread_id) == before


@pytest.mark.asyncio
async def test_u1_u2_undo_brings_the_same_card_back_without_a_model_call(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        _no_model(monkeypatch)
        out = await _undo(user_id, thread_id, closed.id)
        again = _assert_back(thread_id, closed)
        assert out.approval_id == str(again.id) and out.turn_id == str(closed.turn_id)
        assert out.thread_revision == _revision(thread_id) and out.replayed is False
        seen = _capture_dispatch(monkeypatch, user_id, thread_id)
        decision, _ = await _decide(user_id, thread_id, again.id, "approve")
        assert decision.status == "approved"
        await _render_approval(again.id)
        assert len(seen) == 1
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u3_two_undo_taps_leave_one_pending_card(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        both = await asyncio.wait_for(
            asyncio.gather(
                _undo(user_id, thread_id, closed.id),
                _undo(user_id, thread_id, closed.id),
                return_exceptions=True,
            ),
            timeout=30,
        )
        for result in both:
            assert not isinstance(result, BaseException), result
        assert [a.status for a in _approvals(thread_id)] == ["denied", "pending"]
        pending = _pending_on(thread_id)
        assert {r.approval_id for r in both} == {str(pending.id)}
        assert sorted(r.replayed for r in both) == [False, True]
        again = await _undo(user_id, thread_id, closed.id)
        assert again.approval_id == str(pending.id) and again.replayed is True
        requested = [e for e in _events(thread_id) if e.event_type == "approval_requested"]
        assert len(requested) == 2
    finally:
        await async_engine.dispose()


async def _send(user_id: uuid.UUID, thread_id: uuid.UUID, message: str):  # noqa: ANN202
    async with AsyncSessionLocal() as db:
        accepted, _ = await _submit(
            db,
            user_id,
            thread_id,
            SubmitTurnBody(
                message=message,
                client_event_id=f"msg-{uuid.uuid4().hex}",
                expected_thread_revision=_revision(thread_id),
            ),
        )
    return accepted


@pytest.mark.asyncio
async def test_u4_a_message_sent_after_the_hide_and_still_waiting_refuses_undo(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        accepted = await _send(user_id, thread_id, "Actually make it slower")
        assert _turn_status(accepted.turn_id) in ("pending", "queued")
        await _refused(user_id, thread_id, closed.id)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u5_a_message_answered_after_the_hide_refuses_undo(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        accepted = await _send(user_id, thread_id, "Actually make it slower")
        with sync_session() as db:
            turn = db.get(CreatorAgentTurn, uuid.UUID(accepted.turn_id))
            turn.status = "completed"
            turn.completed_at = datetime.now(UTC)
            db.commit()
        await _refused(user_id, thread_id, closed.id)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u6_a_timed_out_card_is_not_undone(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        await _draft(user_id, thread_id, monkeypatch, protocol=CLIP_ORDER_CARD_PROTOCOL)
        closed = _pending_on(thread_id)
        with sync_session() as db:
            db.get(CreatorAgentApproval, closed.id).expires_at = datetime.now(UTC) - timedelta(
                minutes=1
            )
            db.commit()
        with pytest.raises(RuntimeFailure):
            await _decide(user_id, thread_id, closed.id, "approve")
        await _refused(user_id, thread_id, closed.id)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u7_a_card_that_was_never_hidden_is_not_undone(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        await _draft(user_id, thread_id, monkeypatch, protocol=CLIP_ORDER_CARD_PROTOCOL)
        pending = _pending_on(thread_id)
        await _refused(user_id, thread_id, pending.id)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u8_another_creators_card_is_not_found(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        await _refused(uuid.uuid4(), thread_id, closed.id, code="approval_not_found")
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u9_switch_off_refuses_and_the_capability_says_so(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    from app.routes.creation_threads import plan_hide_undo_capability  # noqa: PLC0415

    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        monkeypatch.setattr(settings, "kria_order_confirm_reissues_approval_enabled", False)
        await _refused(user_id, thread_id, closed.id, code="plan_undo_disabled")
        assert plan_hide_undo_capability() is False
        monkeypatch.setattr(settings, "kria_order_confirm_reissues_approval_enabled", True)
        assert plan_hide_undo_capability() is True
    finally:
        await async_engine.dispose()


def _turn_count(thread_id: uuid.UUID) -> int:
    with sync_session() as db:
        return db.execute(
            select(func.count())
            .select_from(CreatorAgentTurn)
            .where(CreatorAgentTurn.thread_id == thread_id)
        ).scalar_one()


def _reopenable(thread_id: uuid.UUID) -> str | None:
    """What a reopened chat reads from the events (`HiddenPlanLine.reopenable` on iOS)."""
    events = _events(thread_id)
    cards = (
        "approval_requested",
        "approval_approved",
        "approval_denied",
        "approval_cancelled",
        "approval_expired",
    )
    last_card = next((e for e in reversed(events) if e.event_type in cards), None)
    if last_card is None or last_card.event_type != "approval_denied":
        return None
    if any(e.sequence > last_card.sequence and e.role == "user" for e in events):
        return None
    hidden = last_card.payload["approval_id"]
    request = next(
        e
        for e in reversed(events)
        if e.event_type == "approval_requested" and e.payload.get("approval_id") == hidden
    )
    return None if request.payload.get("retry_of_execution_id") else hidden


@pytest.mark.asyncio
async def test_u10_a_reopened_chat_can_still_bring_the_hidden_plan_back(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        assert _reopenable(thread_id) == str(closed.id), "the events alone name the hidden card"
        _no_model(monkeypatch)
        await _undo(user_id, thread_id, closed.id)
        _assert_back(thread_id, closed)
        assert _reopenable(thread_id) is None, "once it is back the card shows, not the line"
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u11_a_lost_undo_answer_retried_brings_the_same_card_back_without_a_new_turn(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        turns = _turn_count(thread_id)
        _no_model(monkeypatch)
        await _undo(user_id, thread_id, closed.id)  # applied; the phone never hears the answer
        again = _assert_back(thread_id, closed)
        retry = await _undo(user_id, thread_id, closed.id)
        assert retry.approval_id == str(again.id) and retry.replayed is True
        assert retry.turn_id == str(closed.turn_id)
        assert _turn_count(thread_id) == turns, "no new turn"
        assert [a.status for a in _approvals(thread_id)] == ["denied", "pending"]
        requested = [e for e in _events(thread_id) if e.event_type == "approval_requested"]
        assert requested[-1].payload["approval_id"] == str(again.id)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [False, True], ids=["still_waiting", "answered"])
async def test_u12_a_message_that_waited_behind_the_card_refuses_undo(
    monkeypatch: pytest.MonkeyPatch, bound: None, finished: bool
) -> None:
    user_id, thread_id = _seed()
    try:
        await _draft(user_id, thread_id, monkeypatch, protocol=CLIP_ORDER_CARD_PROTOCOL)
        closed = _pending_on(thread_id)
        accepted = await _send(user_id, thread_id, "Actually make it slower")
        assert _turn_status(accepted.turn_id) == "queued", "it waits behind the open card"
        await _decide(user_id, thread_id, closed.id, "deny")
        if finished:
            with sync_session() as db:
                turn = db.get(CreatorAgentTurn, uuid.UUID(accepted.turn_id))
                turn.status = "completed"
                turn.completed_at = datetime.now(UTC)
                db.commit()
        await _refused(user_id, thread_id, closed.id)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u13_a_waiting_message_taken_back_before_the_hide_leaves_undo(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    monkeypatch.setattr(settings, "kria_steer_now_enabled", True)  # what gives the bar its trash
    user_id, thread_id = _seed()
    try:
        await _draft(user_id, thread_id, monkeypatch, protocol=CLIP_ORDER_CARD_PROTOCOL)
        closed = _pending_on(thread_id)
        accepted = await _send(user_id, thread_id, "Actually make it slower")
        async with AsyncSessionLocal() as db:
            await cancel_turn(
                db,
                thread_id=thread_id,
                turn_id=uuid.UUID(accepted.turn_id),
                creator_id=user_id,
                expected_thread_revision=_revision(thread_id),
            )
        await _decide(user_id, thread_id, closed.id, "deny")
        await _undo(user_id, thread_id, closed.id)
        _assert_back(thread_id, closed)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_u14_a_returned_card_that_ran_out_of_time_is_not_answered_as_back(
    monkeypatch: pytest.MonkeyPatch, bound: None
) -> None:
    user_id, thread_id = _seed()
    try:
        closed = await _hidden(user_id, thread_id, monkeypatch)
        again = await _undo(user_id, thread_id, closed.id)
        with sync_session() as db:
            db.get(CreatorAgentApproval, uuid.UUID(again.approval_id)).expires_at = datetime.now(
                UTC
            ) - timedelta(minutes=1)
            db.commit()
        await _refused(user_id, thread_id, closed.id)
    finally:
        await async_engine.dispose()
