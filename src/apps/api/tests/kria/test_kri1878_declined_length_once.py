"""KRI-1878: under approval readiness the approval card named a length the route cannot make twice.

```
Have a look at these in the video:
- about 30 seconds
Heads-up for this video:
- I can't make this video the length you asked for yet: its length follows your voiceover
```

The length ask's receipt is unchecked at draft (no draft knows its rendered length), so the
receipts reply listed it under "Have a look"; the route's own length line declined it under
"Heads-up". Found offline on four routes (`voiceover_montage`, `lipsync_song`, `slide_post`,
`narrated`) once readiness is on, which it is in production for every account.

Ways the fix could fail (written before the tests):
1. The bug stays: a length the route does not render is still named twice, in English, Turkish
   or German (the card has German copy).
2. Over-suppression: a length the route does render but cannot confirm yet (`target_duration_s`
   applied: no heads-up line) leaves "Have a look".
3. Over-suppression: the length leaves "Have a look" while no heads-up line says it (the
   disclosure switch off), so the ask vanishes from the card.
4. The wrong asks go: another unchecked ask on the same card (the lip-sync, the hook typing in)
   or seconds that are not the video's length (a freeze) leave the card with the length.
5. The planner's summary comes back: with the length gone and nothing else open, the reply keeps
   the model's summary, which can promise the very length the heads-up declines.
6. The lead lies: the one-line lead says "Have a look" or "Done" while the length is declined,
   or counts no ask ("I couldn't do those.") when the length was the only one.
7. Readiness off changes: a card outside readiness reads differently from before the fix.
8. Only the replay is fixed: the draft turn builds the card without the new step, so production
   still doubles the line (`test_kri1878_declined_length_journey.py`, real runtime).

Evidence: the route scorecard (`scripts/kria/score_route.py`) assembles each card from the pure
functions the draft turn runs, over the recorded route fixtures, with the production flag
snapshot. No model, network or database.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import socket
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

REPO = Path(__file__).resolve().parents[5]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "kria_replay"
READINESS_OFF = json.loads(
    (Path(__file__).parent / "kri1878_readiness_off_cards.json").read_text(encoding="utf-8")
)["cards"]
ROUTES = ("voiceover_montage", "lipsync_song", "slide_post", "narrated")
# The route's length line (`route_capabilities._lines.stated_length`) and the reply headers.
DECLINE = {
    "en": "I can't make this video the length you asked for yet",
    "tr": "Bu videoyu henüz istediğin uzunlukta yapamıyorum",
    "de": "Ich kann dieses Video noch nicht in der gewünschten Länge machen",
}
LOOK = {
    "en": "Have a look at these in the video:",
    "tr": "Bunlara videoda bir göz at:",
    "de": "Schau dir diese Stellen im Video an:",
}
HEADS_UP = {
    "en": "Heads-up for this video:",
    "tr": "Bu video için not:",
    "de": "Hinweis zu diesem Video:",
}


def _scorecard():
    spec = importlib.util.spec_from_file_location(
        "score_route", REPO / "scripts" / "kria" / "score_route.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCORE = _scorecard()


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise SCORE._BASE.OfflineViolation("network access is blocked in this replay")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name / "fixture.json").read_text(encoding="utf-8"))


def _card(fx: dict[str, Any], *, readiness: bool, lang: str = "en", **flags: Any) -> dict:
    """The draft reply as the draft turn builds it, under the production flag snapshot."""
    from app.config import settings

    with ExitStack() as stack:
        stack.enter_context(SCORE._prod_flags())
        stack.enter_context(patch.object(settings, "kria_approval_readiness_enabled", readiness))
        if lang == "de":
            stack.enter_context(patch.object(settings, "kria_german_replies_enabled", True))
        for name, value in flags.items():
            stack.enter_context(patch.object(settings, name, value))
        stack.enter_context(SCORE._language(lang))
        return SCORE.approval_card(fx)


def _length_asks(fx: dict[str, Any]) -> list[str]:
    return [
        req["description"]
        for req in fx["brief"]["requirements"]
        if req["kind"] == "timing" and (req.get("facts") or {}).get("duration_s") is not None
    ]


def _look(reply: str, lang: str) -> list[str]:
    """The lines under "Have a look", up to the next header."""
    lines = reply.split("\n")
    if LOOK[lang] not in lines:
        return []
    out = []
    for line in lines[lines.index(LOOK[lang]) + 1 :]:
        if not line.startswith("- "):
            break
        out.append(line[2:])
    return out


def _with_ask(fx: dict[str, Any], req: dict[str, Any], **strategy: Any) -> dict[str, Any]:
    fx = copy.deepcopy(fx)
    fx["brief"]["requirements"].append(req)
    fx["strategy"].update(strategy)
    return fx


@pytest.mark.parametrize("lang", ["en", "tr", "de"])
@pytest.mark.parametrize("route", ROUTES)
def test_a_length_the_route_declines_is_named_once(route: str, lang: str) -> None:
    """1: the four routes the issue lists, readiness on, every reply language."""
    fx = _fixture(route)
    reply = _card(fx, readiness=True, lang=lang)["reply"]

    assert reply.count(DECLINE[lang]) == 1, reply
    look = _look(reply, lang)
    for ask in _length_asks(fx):
        assert not any(line.startswith(ask) for line in look), reply
        assert f"- {ask}" not in reply.split("\n"), reply


@pytest.mark.parametrize("route", ["lipsync_song", "narrated"])
def test_the_other_open_asks_stay_under_have_a_look(route: str) -> None:
    """4: the lip-sync and the hook typing in are still for the creator to look at."""
    expected = {
        "lipsync_song": "lip sync to the uploaded song",
        "narrated": "make the hook type in",
    }
    reply = _card(_fixture(route), readiness=True)["reply"]

    assert _look(reply, "en") == [expected[route]], reply


def test_seconds_that_are_not_the_videos_length_stay_on_the_card() -> None:
    """4: a freeze's seconds are not the video's length; its ask is not the length line's."""
    freeze = "freeze the frame for 2 seconds on the sunset"
    fx = _with_ask(
        _fixture("voiceover_montage"),
        {
            "id": "r9",
            "kind": "timing",
            "scope": "global",
            "status": "open",
            "description": freeze,
            "facts": {"duration_s": 2},
        },
    )
    reply = _card(fx, readiness=True)["reply"]

    assert freeze in reply, reply
    assert reply.count(DECLINE["en"]) == 1, reply


def test_a_length_the_route_renders_stays_under_have_a_look() -> None:
    """2: the speech-excerpt route renders a stated length (`target_duration_s` applied), so
    nothing declines it and the length is still for the creator to check."""
    ask = "keep it 30 seconds"
    fx = _with_ask(
        _fixture("speech_excerpt"),
        {
            "id": "r9",
            "kind": "timing",
            "scope": "global",
            "status": "open",
            "description": ask,
            "facts": {"duration_s": 30},
        },
        creator_duration_s=30,
        target_duration_s=30,
        target_duration_requested=True,
    )
    reply = _card(fx, readiness=True)["reply"]

    assert DECLINE["en"] not in reply, reply
    assert ask in _look(reply, "en"), reply


def test_with_no_heads_up_line_the_length_stays_under_have_a_look() -> None:
    """3: the disclosure switch off builds no length line, so the length is not left out."""
    fx = _fixture("voiceover_montage")
    reply = _card(fx, readiness=True, kria_route_disclosure_enabled=False)["reply"]

    assert DECLINE["en"] not in reply, reply
    assert set(_length_asks(fx)) <= set(_look(reply, "en")), reply


def test_the_planners_summary_does_not_come_back_to_promise_the_length() -> None:
    """5: the length is the only ask. The planner's summary says "for about 30 seconds"; the
    card says once that the video follows the voiceover, and nothing promises 30 seconds."""
    fx = _fixture("voiceover_montage")
    fx["brief"]["requirements"] = [r for r in fx["brief"]["requirements"] if r["id"] == "r1"]
    reply = _card(fx, readiness=True)["reply"]

    assert fx["planner_summary"] not in reply, reply
    assert "30 seconds" not in reply, reply
    assert reply.count(DECLINE["en"]) == 1, reply
    assert not reply.startswith("\n"), reply


@pytest.mark.parametrize(
    ("route", "only_length", "lead"),
    [
        ("voiceover_montage", True, "I couldn't do that."),
        ("narrated", False, "I did 1 of your 2 asks."),
    ],
)
def test_the_lead_counts_the_declined_length_as_not_done(
    route: str, only_length: bool, lead: str
) -> None:
    """6: the one-line lead the chat shows above the rows (KRI-1262), from the same receipts
    and the same declined asks the card above used."""
    from app.config import settings
    from app.kria.brief import CreativeBrief
    from app.kria.brief_checks import reply_and_lead_from_receipts
    from app.kria.contracts import RequirementReceipt
    from app.kria.route_disclosure import asks_declined_on_card

    fx = _fixture(route)
    if only_length:
        fx["brief"]["requirements"] = [r for r in fx["brief"]["requirements"] if r["id"] == "r1"]
    card = _card(fx, readiness=True)
    brief = CreativeBrief.model_validate(fx["brief"])
    receipts = [RequirementReceipt.model_validate(r) for r in card["receipts"]]
    with SCORE._prod_flags(), patch.object(settings, "kria_approval_readiness_enabled", True):
        declined = asks_declined_on_card(
            brief.live(),
            fx["strategy"],
            route=card["route"],
            media={"clip_assignments": SCORE.media_rows(fx)},
        )
        text, got = reply_and_lead_from_receipts(
            brief, receipts, summary=fx["planner_summary"], declined_on_card=declined
        )

    assert set(declined) == {"r1"}
    assert declined["r1"].subject == "target_duration_s"
    assert card["reply"].startswith(text), (text, card["reply"])
    assert got == lead


@pytest.mark.parametrize("lang", ["en", "tr"])
@pytest.mark.parametrize("route", [*ROUTES, "speech_excerpt"])
def test_readiness_off_reads_exactly_as_before(route: str, lang: str) -> None:
    """7: outside readiness every card is the one recorded before the fix."""
    reply = _card(_fixture(route), readiness=False, lang=lang)["reply"]

    assert reply == READINESS_OFF[route][lang]


def test_speech_excerpt_with_readiness_still_opens_with_its_lead_line() -> None:
    """The comparison card of the issue: no length asked, nothing changes."""
    reply = _card(_fixture("speech_excerpt"), readiness=True)["reply"]

    assert reply.startswith("Not everything you asked for made it in:\n- Couldn't: "), reply
