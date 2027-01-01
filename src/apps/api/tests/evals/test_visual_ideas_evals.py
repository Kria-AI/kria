"""Replay gate for nova.compose.visual_ideas: no network, no paid call.

The replies are hand-written, NOT recorded: replay proves the reply contract and what reaches the
video model, not that a model has good taste. That needs an approved live run
(tests/evals/README.md, hard cap $2). The service around the agent is covered by
`tests/kria/test_visual_ideas_postgres.py`.

What a reply can get wrong, one fixture each:
1. It is for a shot that was never sent, a change that shot cannot take, a second idea for one shot,
   or it asks the video model for writing.
2. Nothing in it can be used.
3. The answer is cut short.
"""

from __future__ import annotations

import pytest

from app.agents._runtime import SchemaError
from app.agents.visual_ideas import VisualIdeasAgent, VisualIdeasInput, paid_prompt

from .runners.eval_runner import discover_fixtures, load_fixture, run_eval

FIXTURES = discover_fixtures("visual_ideas")
GOLDEN = [path for path in FIXTURES if path.parent.name == "golden"]
HOSTILE = [path for path in FIXTURES if path.parent.name == "hostile"]


def _name(path) -> str:  # noqa: ANN001
    return path.stem


def _parsed(path):  # noqa: ANN001, ANN202
    fixture = load_fixture(path)
    agent = VisualIdeasAgent.__new__(VisualIdeasAgent)
    return fixture, agent.parse(fixture.raw_text, VisualIdeasInput.model_validate(fixture.input))


@pytest.mark.parametrize("path", GOLDEN, ids=_name)
def test_visual_ideas_eval(path) -> None:  # noqa: ANN001
    result = run_eval(load_fixture(path))
    assert result.passed, result
    fixture, reply = _parsed(path)
    assert [idea.title for idea in reply.ideas] == fixture.meta["kept"]
    for idea in reply.ideas:
        assert " No " not in idea.prompt
        assert paid_prompt(idea.kind, idea.prompt).lower().count("no added text") == 1


@pytest.mark.parametrize("path", HOSTILE, ids=_name)
def test_a_reply_that_cannot_be_trusted_is_refused(path) -> None:  # noqa: ANN001
    with pytest.raises(SchemaError):
        _parsed(path)


def test_the_failure_list_has_its_fixtures() -> None:
    assert {path.stem for path in GOLDEN} >= {"unusable_ideas_dropped", "creators_wish"}
    assert {path.stem for path in HOSTILE} >= {"nothing_usable", "cut_short"}
