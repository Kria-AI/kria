"""Prod thread b165db1a: a trip where only some items know when they were filmed plays in filming
order, every photo inside the part it belongs to.

Thin wrapper over the scorecard (`scripts/kria/score_fenerbahce_lask_mixed_capture.py`,
`make kria-replay FIXTURE=fenerbahce-lask-mixed-capture`), which replays the scrubbed trip through
the real card composition, the ledger entry the planner seats, the approval pin and the worker's
montage plan (`preflight_montage_plan`), offline. The failure modes and the answer key are in the
scorecard's docstring.
"""

from __future__ import annotations

import importlib.util
import json
import socket
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
CHECKS = (
    "card_lists_every_item",
    "card_is_render_order",
    "filming_order",
    "undated_items_join_their_part",
    "story_sentence_moves_nothing",
    "why_is_recorded",
    "creator_order_wins",
    "capture_ask_card_is_render",
    "untrusted_numbers_ignored",
    "edge_captures_agree",
    "switch_off_is_byte_identical",
)


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_mixed_capture.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_mixed_capture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report():
    card = _scorecard()
    patcher = pytest.MonkeyPatch()

    def blocked(*_a, **_k):
        raise card.OfflineViolation("network access is blocked in the mixed-capture replay")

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


def test_the_answer_key_rejects_the_recorded_card() -> None:
    card = _scorecard()
    fixture = json.loads(card.FIXTURE.read_text())
    short = card.short_names(fixture)
    assert card.filming_violations([short[m] for m in fixture["recorded"]["card"]])
