"""Replay gate for nova.compose.visual_check: no network, no paid call.

The replies are hand-written, NOT recorded: replay proves the reply contract and which new request
is sent, not that a model sees a bad clip. The worker and the second clip are covered by
`tests/kria/test_visual_checks_postgres.py`.
"""

from __future__ import annotations

import pytest

from app.agents._runtime import SchemaError
from app.agents.visual_check import VisualCheckAgent, VisualCheckInput

from .runners.eval_runner import discover_fixtures, load_fixture, run_eval

FIXTURES = discover_fixtures("visual_check")
GOLDEN = [path for path in FIXTURES if path.parent.name == "golden"]
HOSTILE = [path for path in FIXTURES if path.parent.name == "hostile"]


def _parsed(path):  # noqa: ANN001, ANN202
    fixture = load_fixture(path)
    agent = VisualCheckAgent.__new__(VisualCheckAgent)
    return fixture, agent.parse(fixture.raw_text, VisualCheckInput.model_validate(fixture.input))


@pytest.mark.parametrize("path", GOLDEN, ids=lambda path: path.stem)
def test_visual_check_eval(path) -> None:  # noqa: ANN001
    result = run_eval(load_fixture(path))
    assert result.passed, result
    fixture, reply = _parsed(path)
    expected = fixture.meta["expect"]
    assert (reply.faults, bool(reply.again)) == (expected["faults"], expected["again"])
    if reply.again:
        assert reply.again.count("One continuous shot") == 1
        assert reply.again.endswith("One continuous shot, no added text or logos.")


@pytest.mark.parametrize("path", HOSTILE, ids=lambda path: path.stem)
def test_a_reply_off_its_form_is_refused(path) -> None:  # noqa: ANN001
    with pytest.raises(SchemaError):
        _parsed(path)


def test_the_cases_are_there() -> None:
    assert len(GOLDEN) == 5 and len(HOSTILE) == 1
