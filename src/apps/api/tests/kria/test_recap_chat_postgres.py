"""Real submit, claim, run the registered agent, persist reply and replay a retry.

Only the model transport is recorded. Catch lost context, false success, duplicate
requests, accidental montage dispatch and wrong-language handling at the event boundary.
"""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import select

from app.agents._runtime import ModelInvocation
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.kria import recap_chat
from app.kria.api_schemas import SubmitTurnBody
from app.kria.runtime import submit_turn
from app.models import CreationThreadEvent
from app.tasks.kria_runtime import run_kria_turn
from tests.kria.test_recap_chat import clause
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps",
    [
        [clause("Put the video between two photos.", action="middle")],
        [clause("Mehr von Bremen.", "Bremen", place="Bremen", kind="place")],
        [clause("İzmir bölümünü kaldır.", "İzmir", "remove")],
        [clause("More from Valencia.", "Fake venue")],
    ],
)
async def test_real_recap_turn(monkeypatch, steps):
    # Recorded transport does not incur a charge. Capture its reservation intent.
    reservations = []
    monkeypatch.setattr("app.services.ai_cost_control.reserve_paid_call", reservations.append)
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "kria_recap_chat_enabled", True)
    user_id, thread_id, _ = _seed_runtime_project()
    ref = {"year": 2023, "draft": str(uuid.uuid4()), "revision": 1234}
    message = steps[0]["quote"]
    calls = []

    class Recorded:
        def invoke(self, **kwargs):
            calls.append(kwargs["prompt"])
            return ModelInvocation(
                raw_text=json.dumps({"steps": steps}), tokens_in=370, tokens_out=49
            )

    monkeypatch.setattr(recap_chat, "default_client", Recorded)
    body = SubmitTurnBody(
        message=message, client_event_id=str(uuid.uuid4()), expected_thread_revision=2, recap=ref
    )
    async with AsyncSessionLocal() as db:
        accepted, publish = await submit_turn(
            db, thread_id=thread_id, creator_id=user_id, body=body
        )
        assert publish
        again, publish = await submit_turn(db, thread_id=thread_id, creator_id=user_id, body=body)
        assert again.replayed and again.turn_id == accepted.turn_id
    result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
    assert result["status"] == "completed"
    await asyncio.to_thread(run_kria_turn.run, again.turn_id)
    assert len(reservations) == 1
    assert len(calls) == 1 and message in calls[0] and ref["draft"] not in calls[0]
    with sync_session() as db:
        event = db.scalars(
            select(CreationThreadEvent)
            .filter_by(thread_id=thread_id, event_type="assistant_response")
            .order_by(CreationThreadEvent.sequence.desc())
        ).first()
        assert event and event.payload["turn_id"] == accepted.turn_id
        if steps[0]["target"] == "Fake venue":
            assert "recap_plan" not in event.payload
            return
        assert event.payload["recap_plan"]["context"] == ref
        assert event.payload["recap_plan"]["middle"] == (steps[0]["action"] == "middle")


@pytest.mark.asyncio
async def test_edit_reaches_the_current_thread_once_without_a_cloud_job(monkeypatch):
    from app.routes import _copilot

    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "kria_recap_chat_enabled", True)
    owner, thread_id, _ = _seed_runtime_project()
    ref = {"year": 2024, "draft": str(uuid.uuid4()), "revision": 42}
    timeline = dict(
        clips=[dict(start=0, length=3, offset=0, kind="image")],
        titles=[dict(text="July", start=0, end=2)],
    )
    calls = []

    async def copilot(body, **kwargs):
        calls.append((body, kwargs))
        return _copilot.CopilotTurnResponse(
            intent="edit",
            confidence=1,
            reply="Review",
            ops=[dict(op="edit_text", bar_index=0, text="Summer")],
        )

    monkeypatch.setattr(_copilot, "run_copilot_turn", copilot)
    body = SubmitTurnBody(
        message="Change July to Summer.",
        client_event_id=str(uuid.uuid4()),
        expected_thread_revision=2,
        recap={**ref, "timeline": timeline},
    )
    async with AsyncSessionLocal() as db:
        accepted, publish = await submit_turn(db, thread_id=thread_id, creator_id=owner, body=body)
        assert publish
    await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
    await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
    assert len(calls) == 1
    request, kwargs = calls[0]
    assert kwargs["job_id"] is None and kwargs["creator_id"] == str(owner)
    assert request.message == body.message
    assert ref["draft"] not in request.model_dump_json()
    with sync_session() as db:
        event = db.scalars(
            select(CreationThreadEvent)
            .filter_by(thread_id=thread_id, event_type="assistant_response")
            .order_by(CreationThreadEvent.sequence.desc())
        ).first()
        assert event.payload["turn_id"] == accepted.turn_id
        plan = event.payload["recap_plan"]
        assert plan["context"] == ref
        assert plan["middle"] is False and not plan["changes"]
        assert plan["edit"]["titles"][0]["text"] == "Summer"
