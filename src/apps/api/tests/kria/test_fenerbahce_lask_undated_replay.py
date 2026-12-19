"""Prod thread 88edb12f: the clip-order card shows the order that renders, every photo in it.

Thin wrapper over the scorecard (`scripts/kria/score_fenerbahce_lask_undated.py`,
`make kria-replay FIXTURE=fenerbahce-lask-undated`), which replays the scrubbed undated trip
through the real card composition, the approval pin and the worker's montage plan
(`preflight_montage_plan`), offline. The failure modes and the answer key are in the scorecard's
docstring.
"""

from __future__ import annotations

import importlib.util
import socket
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
CHECKS = (
    "card_lists_every_played_item",
    "card_order_is_render_order",
    "planner_story_when_undated",
    "basis_and_source_say_planner",
    "every_draft_shape_agrees",
    "dated_and_mixed_agree",
    "welcome_leads_on_card_and_render",
    "creator_drag_wins",
    "pin_is_not_identity_or_a_creator_order",
    "editorial_plan_shows_no_card",
    "switch_off_replays_prod",
)


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_undated.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_undated", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report():
    card = _scorecard()
    patcher = pytest.MonkeyPatch()

    def blocked(*_a, **_k):
        raise card.OfflineViolation("network access is blocked in the undated trip replay")

    patcher.setattr(socket.socket, "connect", blocked)
    patcher.setattr(socket, "create_connection", blocked)
    try:
        yield card.run()
    finally:
        patcher.undo()


@pytest.mark.parametrize("name", CHECKS)
def test_check_is_verified(report, name: str) -> None:
    check = next(c for c in report["checks"] if c["name"] == name)
    assert check["verdict"] == "VERIFIED", check


def test_every_check_is_listed(report) -> None:
    assert [c["name"] for c in report["checks"]] == list(CHECKS)


def test_the_answer_key_rejects_the_recorded_orders() -> None:
    card = _scorecard()
    import json

    recorded = json.loads(card.FIXTURE.read_text())["recorded"]
    assert card.story_violations(recorded["played"])
    assert set(recorded["card"]) != set(recorded["played"])
