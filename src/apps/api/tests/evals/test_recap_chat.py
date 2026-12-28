"""Synthetic live responses captured using the version 2 recap prompt.

A changed prompt invalidates the replay. An omitted request, swapped action,
wrong month, invented location, or unsupported partial edit fails the journey.
"""

import hashlib
import json
from pathlib import Path

import pytest

from app.agents._runtime import ModelInvocation
from app.kria.recap_chat import RecapAgent, RecapInput, checked_plan

pytestmark = pytest.mark.journey("kri-1952-year-recap")

CASES = json.loads(Path(__file__).with_name("recap_chat_replies.json").read_text())
EXPECTED = [
    [
        ("Kyoto", None, False),
        ("brother's graduation", None, False),
        ("Madrid", None, True),
        ("Central High School", None, False),
        ("Arsenal–Chelsea", None, False),
        ("Milan–Roma", 3, False),
        ("Alps", 7, False),
        ("Vancouver", None, False),
    ],
    [("İzmir", 5, False), ("Berlin", None, True)],
    [("Konzert", 4, False), ("Bremen", None, True)],
    [],
    None,
]


@pytest.mark.parametrize("index", range(len(EXPECTED)))
def test_creator_request_to_reviewable_instructions(index, monkeypatch):
    # Recorded transport does not incur a charge. Capture its reservation intent.
    reservations = []
    monkeypatch.setattr("app.services.ai_cost_control.reserve_paid_call", reservations.append)
    record = CASES[index]

    class Recorded:
        def invoke(self, **kw):
            assert hashlib.sha256(kw["prompt"].encode()).hexdigest() == record["prompt_sha256"]
            return ModelInvocation(raw_text=json.dumps({"steps": record["steps"]}))

    data = RecapInput.model_validate(record["input"])
    context = {"year": data.year}
    if data.editing:
        context.update(draft="5fc01fbc-5096-437b-8739-dc9e49e432b4", revision=1000)
    result = RecapAgent(Recorded()).run(data)
    assert len(reservations) == 1 and reservations[0].feature == "nova.chat.recap"
    if EXPECTED[index] is None:
        with pytest.raises(ValueError):
            checked_plan(data.message, context, result)
        return
    plan = checked_plan(data.message, context, result)
    assert plan["middle"]
    assert [(c["target"], c["month"], c["remove"]) for c in plan["changes"]] == EXPECTED[index]
