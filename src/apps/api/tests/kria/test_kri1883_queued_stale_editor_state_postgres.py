"""KRI-1883: a message sent while Kria works is planned on the video its predecessor left.

Prod, 2026-12-19 (TestFlight 2244, thread ac5b7d2a): the title was yellow (chat draft 61). The
creator sent "make the title white" (turn f2c89061) and, 3 s later, "make the title yellow"
(turn d42c9b2d, queued). Both carried the phone's editor state: the yellow text lane, staged
from draft 61. f2c89061 wrote draft 63 (white). d42c9b2d then planned on its stored state, the
head ignored, and answered "the title is already yellow" (editor_no_effect). The video stayed
white.

Failure modes, written before the code. Each is pinned here or in ``test_editor_state_turns.py``
(rows named ``kri1883_*``) or ``test_steer_now_postgres.py``:

F1  A queued turn plans on the head its predecessor wrote (the incident): white, then yellow.
F2  A queued edit silently reverts its predecessor's change, in the same lane ("make it white",
    then "make it bigger" would end yellow and bigger) or through another lane's turn.
F3  A lane the creator hand-edited between the sends, that the predecessor did not touch, survives.
F4  A lane the creator hand-edited AND the predecessor changed (true conflict): the hand edit wins.
F5  The draft the phone last saw cannot be loaded (pruned body, or a build that sends no revision):
    a queued turn cannot tell a hand edit from its predecessor's change. Its unsaved lanes all
    match the head: it builds on the head. Any lane differs (the creator changed a caption by hand
    after the first send, #2872 review): it pauses and asks the creator to save first, applying
    nothing and dropping nothing (never "reopen the editor": that can discard the unsaved edits).
    A turn that did not wait keeps the phone's state.
F6  Steer now cancelled the predecessor before it wrote anything: the successor builds on the
    committed head, never on anything from the cancelled turn.
F7  Talk to Camera: a rebased state is still the phone's state, so the speech-cut guard
    (``EditorStateSpeechCutError``) still fires for it.
F8  A state that staged the head's revision: output byte-identical to before this change.
F9  The planner snapshot and the compile under the row locks resolve different bases.
F10 The phone re-encodes an untouched lane (``role: null`` on a text row): still untouched.
F11 Keys the phone keeps as one value (timeline + split sections + photo cards; music track +
    window) are rebased together, never half from each side.
F12 A head from an older render is not rebased onto (the phone's state stays authoritative).

The only fakes are the copilot model (its JSON answers go through the real parser on the real
snapshot) and the render queue; submit, promotion, planner, compiler, drafts and locks run for real.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.agents.edit_copilot import EditCopilotAgent
from app.database import engine as async_engine
from app.database import sync_session
from app.models import (
    CreationThreadEvent,
    CreatorAgentExecution,
    CreatorAgentTurn,
    CreatorEditDraft,
)
from app.tasks.kria_runtime import run_kria_turn
from tests.kria.test_chat_undo_postgres import (  # noqa: F401 - _flags is an autouse fixture
    PHONE,
    _build,
    _flags,
    _head,
    _hook,
    _staged,
)
from tests.kria.test_editor_state_turns_postgres import HOOK, _seed_job, _submit
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project

WHITE, YELLOW = "#FFFFFF", "#FFD60A"


def _color(value: str) -> dict[str, Any]:
    return {"op": "patch_text_style", "bar_index": 0, "patch": {"color": value}}


class SeeingCopilot:
    """The model's answer per message, judged on the snapshot it is shown, like the prod model:
    a colour every bar it sees already has is answered "already that colour" with no change (the
    copilot's ``no_effect`` outcome, the incident's ``editor_no_effect`` reply)."""

    def __init__(self) -> None:
        self.answers: dict[str, list[dict[str, Any]]] = {}
        self.snapshots: dict[str, dict[str, Any]] = {}

    def run(self, agent: EditCopilotAgent, input: Any) -> Any:  # noqa: ANN401
        self.snapshots[input.utterance] = input.variant_snapshot
        ops = self.answers[input.utterance]
        colours = {op["patch"].get("color") for op in ops if op.get("op") == "patch_text_style"}
        bars = input.variant_snapshot.get("text_bars") or []
        already = len(colours) == 1 and all(
            bar.get("color") in colours for bar in bars if isinstance(bar, dict)
        )
        reply = "The title is already that colour, so I changed nothing." if already else "Done."
        answer = {
            "intent": "edit",
            "confidence": 0.95,
            "needs_clarification": False,
            "reply": reply,
            "ops": [] if already else ops,
        }
        return agent.parse(json.dumps(answer), input)


@pytest.fixture
def copilot(monkeypatch: pytest.MonkeyPatch) -> SeeingCopilot:
    model = SeeingCopilot()
    monkeypatch.setattr("app.kria.planner.default_client", lambda: object())
    monkeypatch.setattr("app.routes._copilot.default_client", lambda: object())
    monkeypatch.setattr(
        "app.kria.planner._call_main_creator",
        AsyncMock(side_effect=AssertionError("an edit turn never re-plans")),
    )
    monkeypatch.setattr(EditCopilotAgent, "run", lambda agent, input, **kw: model.run(agent, input))
    return model


async def _send(user_id, thread_id, message, state):  # noqa: ANN001, ANN202
    with _build(PHONE):
        return await _submit(user_id, thread_id, message, state)


async def _run(turn_id) -> dict[str, Any]:  # noqa: ANN001
    with _build(PHONE):
        result = await asyncio.to_thread(run_kria_turn.run, turn_id)
    assert result["status"] == "completed", result
    return result


def _turn(turn_id) -> CreatorAgentTurn:  # noqa: ANN001
    with sync_session() as db:
        return db.get(CreatorAgentTurn, uuid.UUID(str(turn_id)))


def _replies(thread_id, turn_id) -> list[CreationThreadEvent]:  # noqa: ANN001
    with sync_session() as db:
        rows = (
            db.execute(
                select(CreationThreadEvent)
                .where(
                    CreationThreadEvent.thread_id == thread_id,
                    CreationThreadEvent.role == "assistant",
                )
                .order_by(CreationThreadEvent.sequence)
            )
            .scalars()
            .all()
        )
        return [r for r in rows if (r.payload or {}).get("turn_id") == str(turn_id)]


def _execution(turn_id) -> dict[str, Any]:  # noqa: ANN001
    with sync_session() as db:
        row = (
            db.execute(
                select(CreatorAgentExecution).where(
                    CreatorAgentExecution.turn_id == uuid.UUID(str(turn_id))
                )
            )
            .scalars()
            .one()
        )
        return dict(row.result or {})


def _seen_hook(copilot: SeeingCopilot, message: str) -> dict[str, Any]:
    """The title bar as the model saw it when it planned ``message``."""
    snapshot = copilot.snapshots[message]
    bars = snapshot.get("text_bars") or snapshot.get("text_elements") or []
    return next(b for b in bars if b.get("id") == "hook" or b.get("text") == HOOK["text"])


async def _yellow_then_queued_pair(copilot, first, second, *, hand_edit=None):  # noqa: ANN001, ANN202
    """A title made yellow by chat and staged on the phone; then two quick sends on that state
    (``hand_edit``: lanes the creator changed by hand, unsaved, between the two sends)."""
    user_id, thread_id, session_id = _seed_runtime_project()
    _seed_job(user_id, session_id)
    clean = {"base_generation": "generation-1", "client_state_id": "s0", "lanes": {}}
    accepted = await _send(user_id, thread_id, "Make the hook yellow", clean)
    await _run(accepted.turn_id)
    yellow = _head(thread_id)
    assert _hook(yellow)["color"] == YELLOW
    a = await _send(user_id, thread_id, first, _staged(yellow, sid="s1"))
    b = await _send(user_id, thread_id, second, _staged(yellow, sid="s2", edit=hand_edit))
    assert _turn(b.turn_id).status == "queued", "the second send waits behind the first"
    await _run(a.turn_id)
    assert _turn(b.turn_id).status == "pending", "the first turn's commit promoted the second"
    return thread_id, yellow, a, b


@pytest.mark.asyncio
async def test_f1_the_queued_turn_plans_on_what_its_predecessor_wrote(copilot) -> None:
    copilot.answers = {
        "Make the hook yellow": [_color(YELLOW)],
        "Make the hook white": [_color(WHITE)],
    }
    try:
        # The incident's two messages: white, then (queued) yellow, both on the yellow state.
        thread_id, yellow, a, b = await _yellow_then_queued_pair(
            copilot, "Make the hook white", "Make the hook yellow again"
        )
        copilot.answers["Make the hook yellow again"] = [_color(YELLOW)]
        white = _head(thread_id)
        assert _hook(white)["color"] == WHITE and white["rev"] > yellow["rev"]

        await _run(b.turn_id)
        reply = _replies(thread_id, b.turn_id)[-1]
        assert reply.event_type == "draft_applied", (
            f"F1: the queued edit was refused as a no-op: {reply.content!r}"
        )
        assert _seen_hook(copilot, "Make the hook yellow again")["color"] == WHITE, (
            "F1: the model must see the title the first message left, not the phone's old picture"
        )
        final = _head(thread_id)
        assert final["rev"] > white["rev"]
        assert _hook(final)["color"] == YELLOW, "the video ends in the colour asked for last"
        # F9: the compile under the locks resolved the same base the planner showed the model.
        result = _execution(b.turn_id)
        assert result["editor_state_source"] == "client_state"
        assert result["editor_state_fallback"] == "client_state_rebased_on_head"
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_f2_a_queued_edit_of_the_same_lane_keeps_its_predecessors_change(copilot) -> None:
    bigger = {"op": "patch_text_style", "bar_index": 0, "patch": {"size_px": 96}}
    copilot.answers = {
        "Make the hook yellow": [_color(YELLOW)],
        "Make the hook white": [_color(WHITE)],
        "Make the hook bigger": [bigger],
    }
    try:
        thread_id, _yellow, _a, b = await _yellow_then_queued_pair(
            copilot, "Make the hook white", "Make the hook bigger"
        )
        await _run(b.turn_id)
        hook = _hook(_head(thread_id))
        assert hook["size_px"] == 96
        assert hook["color"] == WHITE, "F2: the queued edit silently put the old yellow back"
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_f2_a_queued_edit_of_another_lane_keeps_its_predecessors_change(copilot) -> None:
    copilot.answers = {
        "Make the hook yellow": [_color(YELLOW)],
        "Make the hook white": [_color(WHITE)],
        "Call it Matcha morning": [{"op": "set_title", "title": "Matcha morning"}],
    }
    try:
        thread_id, _yellow, _a, b = await _yellow_then_queued_pair(
            copilot, "Make the hook white", "Call it Matcha morning"
        )
        await _run(b.turn_id)
        head = _head(thread_id)
        assert head["snap"]["editor_payload"].get("title") == "Matcha morning"
        assert _hook(head)["color"] == WHITE, "F2: a title change put the old yellow back"
    finally:
        await async_engine.dispose()


def _prune(draft_id) -> None:  # noqa: ANN001
    """Retention drops a superseded body but keeps the row (``CreatorEditDraft.snapshot_json``)."""
    with sync_session() as db:
        row = db.get(CreatorEditDraft, draft_id, with_for_update=True)
        assert not row.is_head
        row.snapshot_json = None
        db.commit()


CAPTION = {"caption_cues": [{"text": "Matcha, my way.", "start_s": 0.0, "end_s": 1.5}]}


@pytest.mark.asyncio
async def test_f5_a_queued_turn_with_a_hand_edit_and_no_seen_draft_pauses_and_asks(copilot) -> None:
    """#2872 review (D1): the creator changes a caption by hand without saving, then queues a
    title-colour change; the draft the phone last saw is gone. Kria cannot tell that caption
    from the earlier turn's change, so it applies nothing and asks; it never drops the caption."""
    copilot.answers = {
        "Make the hook yellow": [_color(YELLOW)],
        "Make the hook white": [_color(WHITE)],
        "Make the hook yellow again": [_color(YELLOW)],
    }
    try:
        thread_id, yellow, _a, b = await _yellow_then_queued_pair(
            copilot, "Make the hook white", "Make the hook yellow again", hand_edit=CAPTION
        )
        white = _head(thread_id)
        _prune(yellow["id"])
        await _run(b.turn_id)
        head = _head(thread_id)
        assert head["id"] == white["id"], (
            "F5: the queued colour change was applied on a base without the unsaved caption"
        )
        assert _hook(head)["color"] == WHITE
        assert "Make the hook yellow again" not in copilot.snapshots, (
            "F5: the model planned on a base that silently dropped the creator's caption"
        )
        reply = _replies(thread_id, b.turn_id)[-1]
        assert "Save your edits first" in reply.content, reply.content
        assert "reopen" not in reply.content.lower(), (
            "reopening the editor can discard the unsaved caption: Save is the only way offered"
        )
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_f5_a_turn_that_did_not_wait_keeps_the_phones_state(copilot) -> None:
    """D1, other half: the same stale state on a message that did not queue is unchanged."""
    copilot.answers = {
        "Make the hook yellow": [_color(YELLOW)],
        "Make the hook white": [_color(WHITE)],
        "Make the hook yellow again": [_color(YELLOW)],
    }
    try:
        user_id, thread_id, session_id = _seed_runtime_project()
        _seed_job(user_id, session_id)
        clean = {"base_generation": "generation-1", "client_state_id": "s0", "lanes": {}}
        await _run((await _send(user_id, thread_id, "Make the hook yellow", clean)).turn_id)
        yellow = _head(thread_id)
        white = await _send(user_id, thread_id, "Make the hook white", _staged(yellow, sid="s1"))
        await _run(white.turn_id)
        _prune(yellow["id"])
        late = await _send(
            user_id, thread_id, "Make the hook yellow again", _staged(yellow, sid="s2")
        )
        assert _turn(late.turn_id).queued_replaces_turn_id is None
        await _run(late.turn_id)
        assert _seen_hook(copilot, "Make the hook yellow again")["color"] == YELLOW
    finally:
        await async_engine.dispose()
