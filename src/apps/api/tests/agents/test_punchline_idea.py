"""The joke idea writer, from hand-written answers only (KRI-1826). No model is called.

I1 the Turkish and English answers replay to one object and one action.
I2 an answer that names a person or a brand is refused, and so is one with a field missing.
I3 the bought prompt holds the approved fields and says it is a metaphor with no people.
I4 a model failure gives no idea; nothing is invented in its place.
"""

from __future__ import annotations

import json

import pytest

from app.agents._runtime import SchemaError
from app.agents.punchline_idea import (
    PROMPT_VERSION,
    PunchlineIdeaAgent,
    PunchlineIdeaInput,
    allowed,
    joke_prompt,
    write_idea,
)
from app.services.cutaways import JOKE_PROMPT_VERSION
from tests.evals.runners.eval_runner import discover_fixtures, load_fixture, run_eval

QUOTE = "beyninin içinde ot olması"
ANSWER = {
    "object": "çimle kaplı minik bir beyin heykeli",
    "action": "çimler hızla uzuyor",
    "object_en": "a little brain sculpture covered in grass",
    "action_en": "the grass sprouts quickly",
}


def _parse(**changes):  # noqa: ANN003, ANN202
    raw = json.dumps({**ANSWER, **changes}, ensure_ascii=False)
    return PunchlineIdeaAgent(None).parse(raw, PunchlineIdeaInput(quote=QUOTE, language="tr"))


def test_i1_the_hand_written_answers_replay():
    paths = discover_fixtures("punchline_idea")
    assert {p.stem for p in paths} == {"punchline_idea_en", "punchline_idea_tr"}
    for path in paths:
        fixture = load_fixture(path)
        assert fixture.meta["source"] == "hand_written_not_recorded"
        result = run_eval(fixture)
        assert result.error is None, result.error
        assert result.output["object"] and result.output["action"]


@pytest.mark.parametrize(
    "wrong",
    [
        {"object_en": "a Messi statue"},
        {"object": "Lionel Messi heykeli"},
        {"action_en": "a Nike logo spins"},
        {"action": ""},
        {"action_en": None},
    ],
)
def test_i2_an_idea_that_cannot_be_drawn_is_refused(wrong):
    with pytest.raises(SchemaError):
        _parse(**wrong)


def test_i2_a_name_the_creator_said_is_a_person():
    assert not allowed("Zidane told me to keep going", "a tiny Zidane", "it spins")
    assert allowed("Zidane told me to keep going", "a tiny trophy", "it spins")


def test_i3_the_prompt_is_the_approved_fields_and_never_a_person():
    prompt = joke_prompt(ANSWER["object_en"], ANSWER["action_en"])
    assert ANSWER["object_en"] in prompt and ANSWER["action_en"] in prompt
    for rule in ("not a real event", "no people", "no faces", "no words", "no logos"):
        assert rule in prompt
    assert JOKE_PROMPT_VERSION == PROMPT_VERSION


def test_i3_the_writer_reads_the_words_the_wish_and_the_ideas_already_shown():
    asked = PunchlineIdeaInput(
        quote=QUOTE, context="around", earlier=["bir top"], wish="bir makine", language="tr"
    )
    prompt = PunchlineIdeaAgent(None).render_prompt(asked)
    assert all(part in prompt for part in (QUOTE, "around", "bir top", "bir makine", "tr"))


def test_i4_a_failure_gives_no_idea(monkeypatch):
    def broken(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("no model")

    monkeypatch.setattr(PunchlineIdeaAgent, "run", broken)
    assert write_idea(quote=QUOTE, client=object()) is None
