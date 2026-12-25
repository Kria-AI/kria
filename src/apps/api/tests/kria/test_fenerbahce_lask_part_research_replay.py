"""Prod thread b165db1a: every part of the trip carries its own sourced details (KRI-1859).

Thin wrapper over the scorecard (`scripts/kria/score_fenerbahce_lask_part_research.py`,
`make kria-replay FIXTURE=fenerbahce-lask-part-research`), which runs the real worker plan through
the real research preview with the recorded topic search and stand-in part searches, offline. The
failure modes are in the scorecard's docstring.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
CHECKS = (
    "parts_found_under_her_order",
    "searches_name_what_the_footage_shows",
    "every_part_carries_its_own_sourced_line",
    "the_match_keeps_its_rows_beside_the_parts",
    "searched_only_where_a_line_can_go",
    "a_hanging_part_search_never_holds_the_turn",
    "one_failed_part_leaves_only_that_part_bare",
    "switch_off_unchanged",
    "the_basis_keys_every_part_query",
    "her_words_only_when_typed_in_this_request",
    "nothing_searched_the_footage_does_not_show",
)


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_part_research.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_part_research", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report():
    card = _scorecard()
    patcher = pytest.MonkeyPatch()

    def blocked(*_a, **_k):
        raise RuntimeError("network access is blocked in the part research replay")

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
