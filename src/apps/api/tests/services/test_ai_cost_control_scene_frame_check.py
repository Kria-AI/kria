"""KRI-1718: the scene frame check spends only its own capability, on the real PostgreSQL ledger.

Ways the ledger could get it wrong: the check books as intent review (so it eats that budget and
that per-creator day limit), it runs unmetered while AI_COST_CONTROL_ENABLED is off, or a zero
budget lets a call through.
"""

import uuid

import pytest
from sqlalchemy import text

from app.agents._runtime import AiBudgetExceededError, RunContext
from app.config import settings
from app.database import sync_engine
from app.services.ai_cost_control import PaidCallRequest, reserve_paid_call
from tests.services.test_ai_cost_control import _create_creator, ledger  # noqa: F401


@pytest.fixture
def check_ledger(ledger, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "ai_usage_environment", "production")
    monkeypatch.setattr(settings, "ai_openai_scene_frame_check_budget_usd", 0.20)
    monkeypatch.setattr(settings, "ai_openai_intent_review_budget_usd", 0)
    monkeypatch.setattr(settings, "kria_intent_review_daily_limit_per_user", 0)
    return ledger


def _request(prefix: str, suffix: str, *, estimate: float = 0.05) -> PaidCallRequest:
    key = f"{prefix}:{suffix}"
    return PaidCallRequest(
        idempotency_key=key,
        feature="scene_frame_check",
        model="gpt-6.1-sol",
        estimated_cost_usd=estimate,
        provider="openai",
        capability="scene_frame_check",
        ctx=RunContext(
            request_id=key,
            request_id_authoritative=True,
            creator_id=str(_create_creator(prefix, suffix)),
        ),
    )


def _row(receipt_id: uuid.UUID) -> dict:
    with sync_engine.connect() as db:
        return dict(
            db.execute(
                text(
                    "SELECT feature, usage_json->>'_budget_capability' AS capability "
                    "FROM ai_cost_reservations WHERE id = :id"
                ),
                {"id": str(receipt_id)},
            )
            .mappings()
            .one()
        )


def test_the_check_books_its_own_capability_not_intent_review(check_ledger):
    # Intent review's budget and day limit are both 0: a check booked as review would fail.
    receipt = reserve_paid_call(_request(check_ledger, "own"))
    assert receipt is not None
    assert _row(receipt.id) == {"feature": "scene_frame_check", "capability": "scene_frame_check"}


def test_a_zero_budget_rejects_every_check(check_ledger, monkeypatch):
    monkeypatch.setattr(settings, "ai_openai_scene_frame_check_budget_usd", 0)
    with pytest.raises(AiBudgetExceededError) as caught:
        reserve_paid_call(_request(check_ledger, "zero"))
    assert caught.value.scope == "provider:openai:capability:scene_frame_check"


def test_the_check_is_metered_with_cost_control_off(check_ledger, monkeypatch):
    monkeypatch.setattr(settings, "ai_cost_control_enabled", False)
    monkeypatch.setattr(settings, "ai_openai_scene_frame_check_budget_usd", 0)
    with pytest.raises(AiBudgetExceededError):
        reserve_paid_call(_request(check_ledger, "unmetered"))
