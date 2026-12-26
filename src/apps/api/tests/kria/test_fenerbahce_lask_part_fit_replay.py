"""Prod thread b165db1a: a part's sourced line only over footage that shows it (KRI-1901).

Thin wrapper over the scorecard (`scripts/kria/score_fenerbahce_lask_part_fit.py`,
`make kria-replay FIXTURE=fenerbahce-lask-part-fit`), which runs the real worker plan through the
real research preview with the facts the capped live run recorded, offline. The failure modes
are in the scorecard's docstring. Its red control (`--red-control`) runs on origin/main.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[5]
CHECKS = (
    "the_live_run_fails_this_scorecard",
    "arrival_opens_without_a_part_hook",
    "market_photos_carry_a_market_fact",
    "every_part_line_sits_on_what_it_is_about",
    "konditorei_photo_gets_a_konditorei_fact",
    "fan_march_never_carries_linz_lights",
    "no_part_line_speaks_for_her",
    "no_row_repeats_the_one_before",
    "match_facts_stay_on_the_stadium",
    "linz_is_searched_for_what_it_shows",
    "nothing_fits_leaves_every_part_bare",
    "a_clip_with_no_record_stays_bare",
    "a_rejected_part_line_costs_only_that_part",
    "switch_off_unchanged",
    "a_late_bad_hook_costs_only_the_hook",
    "late_defects_cost_only_themselves",
    "a_review_past_the_floor_keeps_the_topic",
    "a_late_score_hook_leaves_the_opening_bare",
    "a_repeated_bad_hook_costs_only_the_hook",
    "a_dropped_line_is_never_pinned_to_the_approval",
    "a_late_match_line_defect_still_fails",
    "nothing_usable_still_fails",
    "time_for_a_correction_still_corrects",
    "switch_off_late_hook_fails_as_before",
)
# Not met, and why: the Konditorei photo plays too briefly for a line of its own. It stays bare
# rather than share the market's line; a fix flips this to VERIFIED.
NOT_MET = {"konditorei_photo_gets_a_konditorei_fact": "1.2 s"}


def _scorecard():
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_part_fit.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_part_fit", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def report():
    card = _scorecard()
    patcher = pytest.MonkeyPatch()

    def blocked(*_a, **_k):
        raise RuntimeError("network access is blocked in the part fit replay")

    patcher.setattr(socket.socket, "connect", blocked)
    patcher.setattr(socket, "create_connection", blocked)
    try:
        yield card.run()
    finally:
        patcher.undo()


@pytest.mark.parametrize("name", CHECKS)
def test_check_is_verified(report, name: str) -> None:
    check = next(c for c in report["checks"] if c["name"] == name)
    if name in NOT_MET:
        assert check["verdict"] == "NOT_MET" and NOT_MET[name] in check["why"], check
    else:
        assert check["verdict"] == "VERIFIED", check


def test_every_check_is_listed(report) -> None:
    assert [c["name"] for c in report["checks"]] == list(CHECKS)
