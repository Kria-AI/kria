"""Prod thread b165db1a: researched match text stranded the creator for eight minutes.

Thin wrapper over the scorecard (`scripts/kria/score_fenerbahce_lask_research.py`,
`make kria-replay FIXTURE=fenerbahce-lask-research`), which replays the recorded research agents'
answers, latencies and errors through the real research preview, writer checks and agent runtime
on a virtual clock, offline. The failure modes are in the scorecard's docstring.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
CHECKS = (
    "true_reason_when_the_reviewer_rejects",
    "turn_time_is_bounded",
    "true_reason_when_the_writer_is_malformed",
    "true_reason_when_a_number_is_unsourced",
    "non_english_creator_reads_her_language",
    "an_approvable_draft_follows_every_failure",
    "a_stalled_provider_is_bounded",
    "a_cancelled_turn_starts_no_research",
    "unchanged_only_when_the_card_is_live",
    "writer_told_scores_need_a_fact",
    "reviewer_qualifier_rule_is_for_records",
    "checker_rejects_prod_reason",
    "checker_rejects_prod_number_reason",
    "checker_rejects_prod_wall_time",
    "checker_rejects_prod_hold",
    "checker_rejects_prod_post_block_approval",
    "checker_rejects_prod_unchanged",
)


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_research.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_research", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report():
    card = _scorecard()
    patcher = pytest.MonkeyPatch()

    def blocked(*_a, **_k):
        raise RuntimeError("network access is blocked in the research replay")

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
