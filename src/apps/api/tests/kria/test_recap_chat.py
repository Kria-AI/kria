"""Provider replay for a creator who has never used the prototype."""

import json
import uuid

import pytest
from pydantic import ValidationError

from app.kria.api_schemas import SubmitTurnBody
from app.kria.recap_chat import RecapInstructions, checked_plan
from app.kria.runtime import request_digest

pytestmark = pytest.mark.journey("kri-1952-year-recap")

BASE = dict(message="Add Kyoto.", client_event_id="r1", expected_thread_revision=1)
REF = dict(year=2024, draft=str(uuid.uuid4()), revision=1777777777777)


def clause(text, target="", action="add", month=0, place="", kind="event"):
    return dict(quote=text, target=target, action=action, month=month, place=place, kind=kind)


def test_scope_is_frozen_and_cannot_mix_or_upload_private_fields():
    old = SubmitTurnBody(**BASE)
    tagged = SubmitTurnBody(**BASE, recap=REF)
    assert request_digest(old) != request_digest(tagged)
    assert request_digest(tagged) != request_digest(
        SubmitTurnBody(**BASE, recap={**REF, "revision": 1})
    )
    for bad in [
        dict(recap={**REF, "photos": ["secret"]}),
        dict(recap={"year": 2021, "draft": REF["draft"]}),
        dict(recap=REF, scope=["intro"]),
    ]:
        with pytest.raises(ValidationError):
            SubmitTurnBody(**BASE, **bad)


@pytest.mark.parametrize(
    "clauses",
    [
        [
            clause("More from Kyoto in May,", "Kyoto", month=5, place="Kyoto", kind="place"),
            clause("drop Porto.", "Porto", "remove"),
            clause("Put the video between photos.", action="middle"),
        ],
        [
            clause(
                "Haziran ayında Ankara gezisini ekle.",
                "Ankara",
                month=6,
                place="Ankara",
                kind="place",
            ),
            clause("Bursa bölümünü kaldır.", "Bursa", "remove"),
        ],
        [clause("Mehr vom Konzert.", "Konzert"), clause("Entferne Hamburg.", "Hamburg", "remove")],
    ],
)
def test_plan_replays_literal_scopes(clauses):
    message = " ".join(c["quote"] for c in clauses)
    result = checked_plan(message, REF, RecapInstructions(steps=clauses))
    assert result["context"] == REF
    assert [v["target"] for v in result["changes"]] == [c["target"] for c in clauses if c["target"]]
    assert result["middle"] == (len(clauses) == 3)
    assert "quote" not in json.dumps(result)


@pytest.mark.parametrize(
    "steps",
    [
        [clause("Add Lima.", "Lima")],
        [clause("Add Lima. Remove the concert.", "Tokyo")],
        [clause("Add Lima. Remove the concert.", "Lima", place="Tokyo")],
        [clause("Add Lima.", "Lima"), clause("Remove the concert.", action="unsupported")],
        [],
        [clause("Add Lima. Remove the concert.", action="create")],
    ],
)
def test_no_partial_or_invented_targets(steps):
    with pytest.raises(ValueError):
        checked_plan("Add Lima. Remove the concert.", REF, RecapInstructions(steps=steps))


def test_new_year_only():
    ctx = {"year": 2023}
    assert (
        checked_plan(
            "Mein Jahresrückblick",
            ctx,
            RecapInstructions(steps=[clause("Mein Jahresrückblick", action="create")]),
        )["context"]
        == ctx
    )
    with pytest.raises(ValueError):
        checked_plan("Add Lima.", ctx, RecapInstructions(steps=[clause("Add Lima.", "Lima")]))
