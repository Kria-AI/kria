"""The brief extractor on OpenAI, with Gemini behind it.

Ways this can fail, each pinned below:
1. an unset budget, a missing API key or a ledger refusal ends the turn instead of using Gemini;
2. an OpenAI outage, a deadline or an unknown outcome ends the turn;
3. an answer that stays invalid, truncated or refused never reaches Gemini, or Gemini inherits the
   spent repair attempts and gets no repair of its own;
4. a hanging first call eats the whole turn, so Gemini has no time left;
5. Gemini no longer runs as before: another level, a shorter timeout, or a fallback to Pro after an
   unknown Flash outcome;
6. the calls spend another budget, or skip the ledger while AI_COST_CONTROL_ENABLED is off;
7. agents that did not opt in start falling back on an invalid answer.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import replace

import pytest
from sqlalchemy import text

from app.agents._runtime import (
    AiBudgetExceededError,
    CostControlUnavailableError,
    ModelInvocation,
    ProviderDeadlineExceededError,
    ProviderOutcomeUnknownError,
    ProviderQuotaExceededError,
    ProviderRequestRejectedError,
    RunContext,
    TerminalError,
    TerminalSchemaError,
    TransientError,
)
from app.agents.brief_extractor import BriefExtractionInput, BriefExtractorAgent
from app.config import settings
from app.database import sync_engine
from app.services import ai_cost_control as costs
from tests.agents.conftest import MockModelClient, SampleAgent, SampleInput
from tests.services.test_ai_cost_control import ledger  # noqa: F401 - shared fixture

LUNA, FLASH, PRO = "gpt-6-luna", "gemini-3.6-flash", "gemini-3.1-pro-preview"
GOOD = {"brief_updates": []}
BAD = {"brief_updates": [{"kind": "not-a-kind"}]}


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr("app.agents._runtime.time.sleep", lambda _s: None)


@pytest.fixture
def unmetered(monkeypatch):
    monkeypatch.setattr(costs, "reserve_paid_call", lambda _request: None)


def _run(client: MockModelClient, **ctx):
    return BriefExtractorAgent(client).run(
        BriefExtractionInput(user_message="Add a title Lisbon", creator_request="A Lisbon trip"),
        ctx=RunContext(**ctx),
    )


def _models(client: MockModelClient) -> list[str]:
    return [call["model"] for call in client.invocations]


def test_luna_answers_alone_when_it_can(unmetered):
    client = MockModelClient()
    client.queue(LUNA, GOOD)
    assert _run(client).brief_updates == []
    assert _models(client) == [LUNA]
    assert client.invocations[0]["thinking_level"] == "medium"


@pytest.mark.parametrize(
    "failure",
    [
        ProviderQuotaExceededError(provider="openai"),
        ProviderRequestRejectedError("text provider rejected request (HTTP 401)"),
        ProviderDeadlineExceededError("deadline"),
        ProviderOutcomeUnknownError("unknown"),
    ],
)
def test_a_provider_failure_moves_to_gemini_after_one_call(unmetered, failure):
    client = MockModelClient()
    client.queue(LUNA, failure)
    client.queue(FLASH, GOOD)
    assert _run(client).brief_updates == []
    assert _models(client) == [LUNA, FLASH]


def test_an_outage_retries_then_moves_to_gemini(unmetered):
    client = MockModelClient()
    client.queue(LUNA, *[TransientError("text provider unavailable (HTTP 503)")] * 3)
    client.queue(FLASH, GOOD)
    assert _run(client).brief_updates == []
    assert _models(client) == [LUNA] * 3 + [FLASH]


def test_an_answer_luna_cannot_repair_moves_to_gemini_with_its_own_repairs(unmetered):
    client = MockModelClient()
    client.queue(LUNA, BAD, BAD, BAD)
    client.queue(FLASH, BAD, GOOD)
    assert _run(client).brief_updates == []
    assert _models(client) == [LUNA] * 3 + [FLASH] * 2


@pytest.mark.parametrize("status", ["refused", "truncated", "incomplete"])
def test_an_unusable_finish_moves_to_gemini(unmetered, status):
    client = MockModelClient()
    client.queue(LUNA, *[ModelInvocation(raw_text="", finish_status=status)] * 3)
    client.queue(FLASH, GOOD)
    assert _run(client).brief_updates == []
    assert _models(client)[-1] == FLASH


def test_when_both_providers_fail_the_error_is_the_same_kind_as_before(unmetered):
    client = MockModelClient()
    client.queue(LUNA, BAD, BAD, BAD)
    client.queue(FLASH, BAD, BAD, BAD)
    with pytest.raises(TerminalSchemaError):
        _run(client)
    assert PRO not in _models(client)


def test_an_unknown_gemini_outcome_still_never_overlaps_with_pro(unmetered):
    client = MockModelClient()
    client.queue(LUNA, ProviderOutcomeUnknownError("unknown"))
    client.queue(FLASH, ProviderOutcomeUnknownError("unknown"))
    with pytest.raises(ProviderOutcomeUnknownError):
        _run(client)
    assert _models(client) == [LUNA, FLASH]


@pytest.mark.parametrize(("turn_s", "luna_s"), [(None, 20), (150, 20), (30, 15)])
def test_a_hanging_first_call_leaves_gemini_time(unmetered, turn_s, luna_s):
    client = MockModelClient()
    client.queue(LUNA, ProviderDeadlineExceededError("deadline"))
    client.queue(FLASH, GOOD)
    deadline = None if turn_s is None else time.monotonic() + turn_s
    _run(client, deadline_monotonic=deadline)
    first, second = client.invocations
    assert first["timeout_s"] == pytest.approx(luna_s, abs=0.5)
    # Flash keeps the timeout and level it had as the first model.
    assert second["timeout_s"] == pytest.approx(min(60, turn_s or 60), abs=0.5)
    assert second["thinking_level"] == "medium"


@pytest.mark.parametrize(
    "refusal",
    [
        AiBudgetExceededError(scope="s", reset_at="r", cached_behavior_available=False),
        CostControlUnavailableError("ledger unavailable"),
    ],
)
def test_a_ledger_refusal_never_contacts_openai(monkeypatch, refusal):
    def reserve(request):
        if request.provider == "openai":
            raise refusal

    monkeypatch.setattr(costs, "reserve_paid_call", reserve)
    client = MockModelClient()
    client.queue(FLASH, GOOD)
    assert _run(client).brief_updates == []
    assert _models(client) == [FLASH]


def test_with_no_budget_pro_still_answers_when_flash_is_down(monkeypatch):
    """Day one: the chain is Flash then Pro, exactly as before Luna."""

    def reserve(request):
        if request.provider == "openai":
            raise AiBudgetExceededError(scope="s", reset_at="r", cached_behavior_available=False)

    monkeypatch.setattr(costs, "reserve_paid_call", reserve)
    client = MockModelClient()
    client.queue(FLASH, *[TransientError("unavailable (HTTP 503)")] * 3)
    client.queue(PRO, GOOD)
    assert _run(client).brief_updates == []
    assert _models(client) == [FLASH] * 3 + [PRO]


@pytest.mark.parametrize(("budget", "answered_by"), [(0, FLASH), (1, LUNA)])
@pytest.mark.parametrize("cost_control", [True, False])
def test_the_real_ledger_decides_by_the_small_agents_budget(
    ledger,  # noqa: F811
    monkeypatch,
    budget,
    answered_by,
    cost_control,
):
    monkeypatch.setattr(settings, "ai_cost_control_enabled", cost_control)
    monkeypatch.setattr(settings, "ai_usage_environment", "production")
    monkeypatch.setattr(settings, "ai_openai_small_agents_budget_usd", budget)
    monkeypatch.setattr(settings, "ai_openai_planning_budget_usd", 0)
    creator = uuid.uuid4()
    with sync_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO users (id, email) VALUES (:id, :email)"),
            {"id": str(creator), "email": f"{ledger}:luna@example.test"},
        )
    real_id = costs.logical_call_id
    monkeypatch.setattr(costs, "logical_call_id", lambda **kw: f"{ledger}:{real_id(**kw)}")
    client = MockModelClient()
    client.queue(LUNA, GOOD)
    client.queue(FLASH, GOOD)
    _run(client, creator_id=str(creator), extra={"skip_agent_run_persist": True})
    assert _models(client) == [answered_by]
    with sync_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT requested_model, usage_json->>'_budget_capability' "
                "FROM ai_cost_reservations WHERE idempotency_key LIKE :prefix"
            ),
            {"prefix": f"{ledger}%"},
        ).all()
    luna_rows = [tuple(row) for row in rows if row[0] == LUNA]
    assert luna_rows == ([(LUNA, "small_agents")] if budget else [])


def test_other_agents_still_stop_on_an_invalid_answer(unmetered):
    client = MockModelClient()
    client.queue(LUNA, *["not json"] * 5)
    client.queue(FLASH, {"answer": "ok", "score": 1})
    agent = SampleAgent(client)
    agent.spec = replace(agent.spec, model=LUNA, fallback_models=(FLASH,))
    with pytest.raises(TerminalError):
        agent.run(SampleInput(topic="t"), ctx=RunContext())
    assert FLASH not in _models(client)
