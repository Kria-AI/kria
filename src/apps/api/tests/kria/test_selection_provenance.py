"""Who wrote the pick decides whether the photos follow it (a typed strategy stamp).

`turn_visuals` used to re-derive "the creator picked a subset" from the live brief on every read:
`_worded_selection` looks for a `select` ask with no typed fact. The brief changes between the
plan and the render (an ask withdrawn, a later ask added), so the same pick could place a photo on
one read and drop it on the next. The plan now stamps `selection_author` on the strategy and every
reader trusts the stamp. Failure modes written first:

* a pick the creator wrote loses its photos once the worded ask leaves the brief;
* a pick the model wrote loses its photos because the creator later added a worded ask;
* a strategy with no stamp (every stored one) must read exactly as before (legacy);
* the stamp is writable by the model or the client (it is server-owned);
* the planner stamps "creator" without a worded ask, or "model" with one.
"""

from __future__ import annotations

import pytest

from app.agents._schemas.creator_agent import CreativeStrategy
from app.kria.brief import BriefRequirement, CreativeBrief
from app.kria.select_asks import selection_author
from app.kria.turn_visuals import turn_visuals

PHOTO = "asset-photo"
OTHER = "asset-other"
VISUALS = ((PHOTO, "image"), (OTHER, "image"))


def _brief(*, worded: bool) -> CreativeBrief:
    return CreativeBrief(
        version=1,
        requirements=(
            [
                BriefRequirement(
                    id="skip",
                    kind="select",
                    scope="global",
                    description="skip the other photo",
                    facts={},
                )
            ]
            if worded
            else []
        ),
    )


def _strategy(author: str | None) -> dict:
    return {
        "media_scope": "selected",
        "selected_media_ids": ["clip-0", PHOTO],
        **({"selection_author": author} if author else {}),
    }


def _kept(author: str | None, *, worded: bool) -> set[str]:
    return set(turn_visuals(VISUALS, strategy=_strategy(author), brief=_brief(worded=worded)))


def test_a_creator_pick_keeps_following_after_the_worded_ask_leaves_the_brief() -> None:
    assert _kept("creator", worded=False) == {PHOTO}


def test_a_model_pick_does_not_start_following_because_a_worded_ask_arrived() -> None:
    assert _kept("model", worded=True) == {PHOTO, OTHER}
    assert _kept("server", worded=True) == {PHOTO, OTHER}


@pytest.mark.parametrize(("worded", "expected"), [(True, {PHOTO}), (False, {PHOTO, OTHER})])
def test_an_unstamped_strategy_reads_as_before(worded, expected) -> None:
    assert _kept(None, worded=worded) == expected


def test_the_stamp_is_server_owned() -> None:
    from app.agents._creator_wire import SERVER_FIELDS

    assert "selection_author" in SERVER_FIELDS
    assert CreativeStrategy().selection_author is None
    assert "selection_author" not in CreativeStrategy().model_dump(mode="json", exclude_none=True)
    stamped = CreativeStrategy(selection_author="creator")
    assert stamped.model_dump(mode="json", exclude_none=True)["selection_author"] == "creator"
    schema = CreativeStrategy.model_json_schema()
    assert "selection_author" not in schema["properties"]


@pytest.mark.parametrize(
    ("worded", "narrowed", "author"),
    [
        (True, False, "creator"),
        (True, True, "creator"),
        (False, True, "server"),
        (False, False, "model"),
    ],
)
def test_the_planner_stamps_who_wrote_the_pick(worded, narrowed, author) -> None:
    assert selection_author(_brief(worded=worded), server_narrowed=narrowed) == author


def _saved(client: dict, head: dict | None) -> dict:
    from app.kria.drafts import _sanitize_strategy_duration_provenance

    return _sanitize_strategy_duration_provenance(client, head_strategy=head)


def test_a_client_save_cannot_claim_who_wrote_the_pick() -> None:
    pick = {"media_scope": "selected", "selected_media_ids": ["clip-0"]}

    assert "selection_author" not in _saved({**pick, "selection_author": "creator"}, pick)
    assert "selection_author" not in _saved({**pick, "selection_author": "creator"}, None)


def test_the_heads_stamp_survives_a_save_only_while_the_pick_is_the_heads() -> None:
    head = {
        "media_scope": "selected",
        "selected_media_ids": ["clip-0", PHOTO],
        "selection_author": "creator",
    }

    assert _saved(dict(head), head)["selection_author"] == "creator"
    changed = {**head, "selected_media_ids": ["clip-0"]}
    assert "selection_author" not in _saved(changed, head)
