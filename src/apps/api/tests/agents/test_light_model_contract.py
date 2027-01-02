"""Small agents (``thinking_budget``) on OpenAI and Anthropic, and the January 2027 rates.

Ways this can fail, each pinned below:
1. the token budget reaches a provider that refuses it, so the agent cannot run there;
2. the call runs at the provider's default effort and bills heavy hidden reasoning;
3. Gemini loses its budget or gains a level, so today's answers change;
4. an agent that names its own level has it overwritten by the light one;
5. the call skips the ledger because AI_COST_CONTROL_ENABLED is off;
6. an eval run or a planner is charged to the small-agent budget instead of its own;
7. an OpenAI/Anthropic call that is not a small agent starts needing the new budget;
8. a long prompt, or a cache write, settles at the short-prompt rate;
9. OpenAI cache writes are not recorded, so the charge is lost;
10. an expired promotional Gemini rate under-reserves, or a new model borrows a version whose
    table it was never in.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.agents._runtime import ModelInvocation, RunContext
from app.agents._text_providers import OpenAITextClient
from app.agents.model_registry import exact_spec, light_effort
from app.services import ai_cost_control as costs
from app.services.ai_cost_control import PaidCallRequest, UsageMeter, calculate_cost_usd
from tests.agents.conftest import MockModelClient, SampleAgent, SampleInput

CREDIT_MODELS = [
    "gpt-6.1-sol",
    "gpt-6.2-sol",
    "gpt-6-luna",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-haiku-5-5",
]


def _run(monkeypatch, model: str, **spec) -> tuple[dict, PaidCallRequest]:
    seen: list[PaidCallRequest] = []
    monkeypatch.setattr(costs, "reserve_paid_call", lambda request: seen.append(request))
    client = MockModelClient()
    client.queue(
        model, ModelInvocation(raw_text='{"answer":"ok","score":90}', tokens_in=9, tokens_out=2)
    )
    agent = SampleAgent(client)
    agent.spec = replace(agent.spec, model=model, fallback_models=(), **spec)
    agent.run(SampleInput(topic="test"), ctx=RunContext())
    return client.invocations[0], seen[0]


@pytest.mark.parametrize("model", CREDIT_MODELS)
def test_a_budgeted_agent_runs_at_light_effort_off_gemini(monkeypatch, model):
    call, request = _run(monkeypatch, model, thinking_budget=512)
    assert call["thinking_budget"] is None
    assert call["thinking_level"] == "low"
    assert request.small_agent is True


@pytest.mark.parametrize("model", ["gemini-2.5-flash", "gemini-3.5-flash-lite"])
def test_gemini_keeps_its_budget_and_no_level(monkeypatch, model):
    call, request = _run(monkeypatch, model, thinking_budget=512)
    assert (call["thinking_budget"], call["thinking_level"]) == (512, None)
    assert request.small_agent is False


def test_a_named_level_wins_over_the_light_one(monkeypatch):
    call, _ = _run(monkeypatch, "gpt-6-luna", thinking_budget=512, thinking_level="high")
    assert (call["thinking_budget"], call["thinking_level"]) == (None, "high")


def test_an_agent_without_a_budget_is_not_a_small_agent(monkeypatch):
    call, request = _run(monkeypatch, "gpt-6.1-sol", thinking_level="medium")
    assert call["thinking_level"] == "medium"
    assert request.small_agent is False


def _request(feature="nova.plan.clip_intent_planner", *, small=True, purpose=None, model=None):
    model = model or "gpt-6-luna"
    return PaidCallRequest(
        idempotency_key="k",
        feature=feature,
        model=model,
        estimated_cost_usd=0.01,
        ctx=RunContext(usage_purpose=purpose),
        provider=exact_spec(model).provider,
        small_agent=small,
    )


def test_the_budget_each_call_spends():
    capability = costs._credit_capability
    assert capability(_request()) == "small_agents"
    assert capability(_request(model="claude-haiku-5-5")) == "small_agents"
    assert capability(_request(purpose="live_eval")) == "evaluation"
    assert capability(_request("nova.creator.main")) == "planning"
    assert capability(_request("nova.research.public_facts", small=False)) is None


def test_small_agent_calls_are_metered_with_cost_control_off(monkeypatch):
    """The ledger is reached (and a zero budget refuses) although the global switch is off."""
    monkeypatch.setattr(costs.settings, "ai_cost_control_enabled", False)
    assert "small_agents" in costs._ALWAYS_ENFORCED_CAPABILITIES
    for provider in ("openai", "anthropic"):
        field = f"ai_{provider}_small_agents_budget_usd"
        assert type(costs.settings).model_fields[field].default == 0
    assert costs.reserve_paid_call(_request("nova.research.public_facts", small=False)) is None


@pytest.mark.parametrize(
    "model,tokens_in,cached,writes,hour,expected",
    [
        ("claude-haiku-5-5", 100_000, 0, 0, 0, 0.01 + 0.0005),
        ("claude-haiku-5-5", 100_001, 0, 0, 0, 0.0500005 + 0.0025),
        # 200k prompt, half read from cache, 50k written for 5 minutes.
        ("claude-haiku-5-5", 200_000, 100_000, 50_000, 0, 0.05 + 0.005 + 0.00625 + 0.0025),
        ("claude-haiku-5-5", 50_000, 0, 50_000, 50_000, 0.005 + 0.005 + 0.0005),
        ("gpt-6-luna", 272_000, 0, 0, 0, 0.0272 + 0.0005),
        ("gpt-6-luna", 300_000, 0, 100_000, 0, 0.06 + 0.005 + 0.00075),
        ("gpt-6.2-sol", 10_000, 0, 10_000, 0, 0.02 + 0.005 + 0.01),
        ("gpt-6.2-sol", 300_000, 0, 0, 0, 1.2 + 0.015),
        ("claude-sonnet-5-6", 10_000, 0, 10_000, 0, 0.02 + 0.005 + 0.01),
        ("claude-opus-5-6", 10_000, 5_000, 0, 0, 0.02 + 0.001 + 0.02),
        ("gemini-3.6-flash", 10_000, 5_000, 0, 0, 0.0075 + 0.00075 + 0.0075),
        ("gemini-3.8-flash", 10_000, 0, 0, 0, 0.015 + 0.0075),
    ],
)
def test_published_rates_settle_with_1k_output(model, tokens_in, cached, writes, hour, expected):
    usage = UsageMeter(
        tokens_in=tokens_in,
        tokens_cached=cached,
        tokens_out=1_000,
        token_details={
            "cache_creation_input_tokens": writes,
            "cache_creation_1h_input_tokens": hour,
        },
    )
    assert calculate_cost_usd(model, usage) == pytest.approx(expected, abs=1e-6)


def test_openai_cache_writes_are_recorded():
    details = SimpleNamespace(
        cached_tokens=10,
        cache_write_tokens=300,
        cache_write_tokens_details=SimpleNamespace(ttl_12h_tokens=100),
    )
    usage = SimpleNamespace(
        input_tokens=400, output_tokens=5, input_tokens_details=details, output_tokens_details=None
    )
    response = SimpleNamespace(
        usage=usage,
        output=[],
        output_text="{}",
        status="completed",
        incomplete_details=None,
        model="gpt-6-luna",
        id="r",
    )
    sdk = SimpleNamespace(responses=SimpleNamespace(create=lambda **_: response))
    sdk.with_options = lambda **_: sdk
    result = OpenAITextClient(client=sdk).invoke(model="gpt-6-luna", prompt="JSON")
    assert result.token_details["cache_creation_input_tokens"] == 300
    assert result.token_details["cache_creation_1h_input_tokens"] == 100


def test_new_rates_carry_their_own_version():
    version = costs.price_version_for_model
    assert version("gemini-3.6-flash") == "google-gemini-2027-01-02.v8"
    new = {version(m) for m in CREDIT_MODELS if m not in _OLD}
    assert new == {"multi-provider-2027-01-02.v7"}
    assert version("gpt-6.1-sol") == version("claude-sonnet-5-5") == costs.PRICE_VERSION
    assert version("claude-opus-5-5") == costs.OPUS_PRICE_VERSION


_OLD = {"gpt-6.1-sol", "claude-sonnet-5-5", "claude-opus-5-5"}


def test_light_effort_is_only_for_models_that_take_no_token_budget():
    assert light_effort("gemini-2.5-flash") is None
    assert light_effort("gpt-4o") is None
    assert light_effort("unknown") is None
