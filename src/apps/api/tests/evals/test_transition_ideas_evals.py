"""Replay gate for nova.compose.transition_ideas (KRI-1830, KRI-1831): no network, no paid call.

The replies are hand-written, NOT recorded: replay proves the reply contract and what reaches the
video model, not that a model sees a good bridge. That needs an approved live run
(tests/evals/README.md, hard cap $2). The service around the agent is covered by
`tests/kria/test_transition_ideas_postgres.py`.

What a reply can get wrong, one fixture each:
1. An idea for a cut that the same reply says does not connect.
2. A cut is skipped, or judged twice.
3. An idea asks the video model for writing.
4. More than one idea for a cut when the whole video was asked about.
5. The answer is off schema, or cut short.
"""

from __future__ import annotations

import pytest

from app.agents._runtime import SchemaError
from app.agents.transition_ideas import (
    TransitionIdeasAgent,
    TransitionIdeasInput,
    paid_prompt,
    render_ideas_prompt,
)

from .runners.eval_runner import discover_fixtures, load_fixture, run_eval

FIXTURES = discover_fixtures("transition_ideas")
GOLDEN = [path for path in FIXTURES if path.parent.name == "golden"]
HOSTILE = [path for path in FIXTURES if path.parent.name == "hostile"]


def _name(path) -> str:  # noqa: ANN001
    return path.stem


def _parsed(path):  # noqa: ANN001, ANN202
    fixture = load_fixture(path)
    agent = TransitionIdeasAgent.__new__(TransitionIdeasAgent)
    given = TransitionIdeasInput.model_validate(fixture.input)
    return fixture, given, agent.parse(fixture.raw_text, given)


@pytest.mark.parametrize("path", GOLDEN, ids=_name)
def test_transition_ideas_eval(path, eval_mode):  # noqa: ANN001
    result = run_eval(
        path,
        mode=eval_mode,
        with_judge=False,
    )
    assert result.passed, result.format_failures()


@pytest.mark.parametrize("path", GOLDEN, ids=_name)
def test_the_kept_ideas_are_the_expected_ones(path) -> None:  # noqa: ANN001
    fixture, given, reply = _parsed(path)
    assert [idea.title for idea in reply.ideas] == fixture.meta["kept"]
    for idea in reply.ideas:
        bought = paid_prompt(idea.prompt)
        assert bought.count("No cuts") == 1
        assert bought.endswith("titles or graphics.")
    assert given.wish in render_ideas_prompt(given)


@pytest.mark.parametrize("path", HOSTILE, ids=_name)
def test_a_reply_that_cannot_be_trusted_is_refused(path) -> None:  # noqa: ANN001
    with pytest.raises(SchemaError):
        _parsed(path)


def test_the_failure_list_has_its_fixtures() -> None:
    assert {path.stem for path in GOLDEN} >= {"idea_without_a_link", "one_each", "creators_wish"}
    assert {path.stem for path in HOSTILE} >= {
        "cut_skipped",
        "cut_judged_twice",
        "only_lettering",
        "cut_short",
    }
