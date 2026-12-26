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
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.kria.api_schemas import SubmitTurnBody
from app.kria.runtime import RuntimeFailure, undo_plan_hide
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
