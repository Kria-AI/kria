"""Prod threads b44103a6 and 88edb12f: a day trip plays part by part, and "last week" dates it.

Thin wrapper over the scorecard (`scripts/kria/score_fenerbahce_lask_trip.py`,
`make kria-replay FIXTURE=fenerbahce-lask-trip`), which replays the recorded, scrubbed job through
the real card base, clip-order card, render contract and the worker's montage plan, offline. The
failure modes and the answer key are in the scorecard's docstring.
"""

from __future__ import annotations

import importlib.util
import socket
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
CHECKS = (
    "parts_follow_the_day",
    "montage_plays_the_parts",
    "card_lists_every_item",
    "nothing_pinned",
    "switch_off_replays_prod",
    "creator_order_wins",
    "checker_rejects_prod_order",
    "facts_follow_the_parts",
    "hook_names_the_occasion",
    "writer_cannot_reach_pre_match",
    "layers_told_the_parts",
    "legacy_windows_follow_the_parts",
    "nothing_narrows_without_a_split",
    "checker_rejects_prod_rows",
    "story_question_once",
    "story_question_needs_a_thin_request",
    "story_answer_is_context",
    "checker_sees_a_label_leak",
    "search_reads_last_week",
    "words_date_it_without_footage",
    "footage_dates_a_typo",
    "a_later_turn_keeps_the_footage_date",
    "a_later_turn_reads_last_week_on_its_day",
    "one_day_threads_search_and_key_as_before",
    "basis_reads_the_day_asked",
    "checker_rejects_a_wrong_week",
    "trip_parts_get_their_own_facts",
    "her_words_lead_the_search",
    "a_part_search_finding_nothing_stays_bare",
    "wrong_part_facts_never_placed",
    "a_rejected_part_line_keeps_the_topic",
    "part_research_inert_without_facts",
    "part_topics_in_the_basis",
    "kept_sources_follow_the_part",
    "parts_keep_a_window_beside_the_match",
    "every_design_keeps_part_facts_on_their_part",
    "one_search_per_topic",
)


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_trip.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_trip", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report():
    card = _scorecard()
    patcher = pytest.MonkeyPatch()

    def blocked(*_a, **_k):
        raise card.OfflineViolation("network access is blocked in the trip replay")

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
