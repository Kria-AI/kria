"""Replay gate for nova.compose.intro_ideas (KRI-1828): no network, no paid call.

The replies are hand-written, NOT recorded: replay proves the reply contract and what reaches the
video model, not that a model finds a good object. That needs an approved live run
(tests/evals/README.md, hard cap $2). The service around the agent is covered by
`tests/kria/test_intro_ideas_postgres.py`.

What a reply can get wrong, one fixture each:
1. It starts on a picture that was never sent, or asks the video model for writing.
2. Nothing in it can be used.
3. The answer is cut short.
"""

from __future__ import annotations

import pytest

from app.agents._runtime import SchemaError
from app.agents.intro_ideas import IntroIdeasAgent, IntroIdeasInput
from app.agents.transition_ideas import paid_prompt

from .runners.eval_runner import discover_fixtures, load_fixture, run_eval

FIXTURES = discover_fixtures("intro_ideas")
GOLDEN = [path for path in FIXTURES if path.parent.name == "golden"]
HOSTILE = [path for path in FIXTURES if path.parent.name == "hostile"]


def _name(path) -> str:  # noqa: ANN001
    return path.stem


def _parsed(path):  # noqa: ANN001, ANN202
    fixture = load_fixture(path)
    agent = IntroIdeasAgent.__new__(IntroIdeasAgent)
    return fixture, agent.parse(fixture.raw_text, IntroIdeasInput.model_validate(fixture.input))


@pytest.mark.parametrize("path", GOLDEN, ids=_name)
def test_intro_ideas_eval(path) -> None:  # noqa: ANN001
    result = run_eval(load_fixture(path))
    assert result.passed, result
    fixture, reply = _parsed(path)
    assert [idea.name for idea in reply.ideas] == fixture.meta["kept"]
    assert all(paid_prompt(idea.prompt).count("No cuts") == 1 for idea in reply.ideas)


@pytest.mark.parametrize("path", HOSTILE, ids=_name)
def test_a_reply_that_cannot_be_trusted_is_refused(path) -> None:  # noqa: ANN001
    with pytest.raises(SchemaError):
        _parsed(path)


def test_the_failure_list_has_its_fixtures() -> None:
    assert {path.stem for path in GOLDEN} >= {"unusable_ideas_dropped", "creators_wish"}
    assert {path.stem for path in HOSTILE} >= {"nothing_usable", "cut_short"}
