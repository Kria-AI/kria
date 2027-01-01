"""Prod thread b165db1a: no match text over the parts the facts are not about (her story answer
there, or nothing), and no misread sign as proof of what a photo shows.

Thin wrapper over the scorecard (`scripts/kria/score_fenerbahce_lask_words.py`,
`make kria-replay FIXTURE=fenerbahce-lask-words`), which replays the recorded, scrubbed draft
through the worker's montage plan and the pre-approval research, offline. The failure modes and the
answer key are in the scorecard's docstring.
"""

from __future__ import annotations

import importlib.util
import socket
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
CHECKS = (
    "main_hides_the_parts",
    "main_writer_input_matches_prod",
    "main_rows_match_prod",
    "parts_reach_the_text",
    "match_facts_stay_on_match_footage",
    "hook_is_not_match_text",
    "unnamed_footage_stays_bare",
    "salzburg_shows_her_words",
    "linz_city_shows_her_words",
    "approval_keeps_her_words",
    "misread_signs_refused",
    "a_repeated_misread_loses_only_its_line",
    "only_her_answer",
    "tr_answer_stays_turkish",
    "only_the_stadium_named",
    "too_long_is_never_cut",
    "one_part_changes_nothing",
    "never_covers_text_or_speech",
    "mixed_opening_stays_bare",
    "misread_without_time_loses_only_its_line",
    "b1_misread_without_time_loses_only_its_line",
)


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_words.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_words", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report():
    card = _scorecard()
    patcher = pytest.MonkeyPatch()

    def blocked(*_a, **_k):
        raise card.OfflineViolation("network access is blocked in the words replay")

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
