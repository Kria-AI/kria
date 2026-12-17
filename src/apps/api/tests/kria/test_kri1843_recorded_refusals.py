"""A chat "I can't" a later full re-plan must not turn back into "have a look" (KRI-1843 D).

The in-place editor answers an ask it has no operation for with a checked ``not_possible``
receipt (the ask ledger's `no_op_ledger`). A remake re-plans from the whole brief, has no checker
for that ask, and wrote an unchecked "can't verify" receipt: the reply listed the refused ask under
"Have a look at these". `with_recorded_refusals` reports it with the recorded verdict instead.
The journey is `test_kri1843_remake_after_chat_edits_postgres.py`; these pin the edges it can't.

Ways it can go wrong (written before the code):

1. A newer checked verdict is ignored: an ask a later draft met (or judged anew) still reads
   "I can't", so a done ask is reported as not done.
2. An ask restated or changed after the refusal (its source turn is newer) takes the old "no".
3. A "can't" that was not the chat's answer is reused: a render's (it has a generation) or a
   draft's verdict, or an intent review's reply. A remake may well do those.
4. A receipt the re-plan judged itself (checked) is overwritten by the old refusal.
5. The remake's own echo of the refusal counts as a newer verdict, so the review of the remade
   video drops back to "have a look".
6. A superseded ask, or one with no source turn, is touched.
7. The recorded line holds the remake behind "make a simpler version?" or is filtered out of the
   reply as unjudged, in any reply language.
8. A malformed stored payload raises mid-turn instead of being skipped.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.kria.brief import BriefRequirement
from app.kria.brief_checks import (
    is_judged,
    is_said_cant_before_reason,
    needs_creator_choice,
    reason_in_every_language,
)
from app.kria.contracts import RequirementReceipt
from app.kria.intent_review_copy import INTENT_REVIEW_TURN_VALUE
from app.kria.recorded_refusals import SAID_CANT_BEFORE, with_recorded_refusals

ASKED, REFUSED, LATER = "turn-asked", "turn-refused", "turn-later"


def _logo(source: str | None = ASKED, status: str = "open") -> BriefRequirement:
    return BriefRequirement(
        id="r6",
        kind="style",
        scope="global",
        description="a 3D logo that flies and spins",
        source_turn_id=source,
        status=status,  # type: ignore[arg-type]
    )


def _said(turn_id: str) -> tuple[str, dict[str, Any]]:
    return "user_message", {"turn_id": turn_id}


def _refusal(turn_id: str = ASKED, **extra: Any) -> tuple[str, dict[str, Any]]:
    receipt = {
        "requirement_id": "r6",
        "status": "not_possible",
        "verification": "checked",
        "stage": "understood",
        "reason": "There's no chat operation for a 3D animated logo.",
        "generation_id": None,
        **extra,
    }
    return "assistant_response", {"turn_id": turn_id, "requirement_receipts": [receipt]}


def _unchecked() -> RequirementReceipt:
    return RequirementReceipt(
        requirement_id="r6", status="partial", verification="unchecked"
    ).with_reason("I can't verify this one automatically yet.")


def _remade(events: list[tuple[str, Any]], req: BriefRequirement | None = None):
    req = req or _logo()
    (receipt,) = with_recorded_refusals([_unchecked()], [req], events)
    return receipt


def _is_recorded(receipt: RequirementReceipt) -> bool:
    return (receipt.status, receipt.verification) == ("not_possible", "checked") and (
        is_said_cant_before_reason(receipt.reason)
    )


def test_the_chat_refusal_is_reported_as_not_done():
    receipt = _remade([_said(ASKED), _refusal()])
    assert _is_recorded(receipt)
    assert receipt.reason == SAID_CANT_BEFORE


def test_a_refusal_in_a_later_turn_answers_the_ask_stated_before_it():
    assert _is_recorded(_remade([_said(ASKED), _said(REFUSED), _refusal(REFUSED)]))


# -- 1: a newer checked verdict wins ------------------------------------------------------------


@pytest.mark.parametrize("status", ["met", "partial", "not_possible"])
def test_a_newer_checked_verdict_replaces_the_refusal(status):
    newer = {
        "requirement_id": "r6",
        "status": status,
        "verification": "checked",
        "stage": "checked",
        "reason": "judged by the draft",
    }
    events = [
        _said(ASKED),
        _refusal(),
        _said(LATER),
        ("draft_applied", {"turn_id": LATER, "requirement_receipts": [newer]}),
    ]
    assert _remade(events) == _unchecked()


def test_a_newer_unchecked_receipt_does_not_replace_the_refusal():
    unchecked = _unchecked().model_dump(mode="json")
    events = [
        _said(ASKED),
        _refusal(),
        ("draft_applied", {"turn_id": LATER, "requirement_receipts": [unchecked]}),
    ]
    assert _is_recorded(_remade(events))


# -- 2: restated or changed after the refusal ---------------------------------------------------


def test_an_ask_restated_after_the_refusal_is_left_alone():
    events = [_said(ASKED), _refusal(), _said(LATER)]
    assert _remade(events, _logo(source=LATER)) == _unchecked()


# -- 3: only the chat's own answer counts -------------------------------------------------------


@pytest.mark.parametrize(
    "event",
    [
        _refusal(generation_id="gen-1"),
        ("draft_applied", _refusal()[1]),
        ("assistant_review", _refusal()[1]),
        ("assistant_response", {**_refusal()[1], "turn_value": INTENT_REVIEW_TURN_VALUE}),
        _refusal(stage="checked"),
    ],
    ids=["render-generation", "draft", "review", "intent-review", "not-the-ledger"],
)
def test_a_cant_that_was_not_the_chat_answer_is_not_reused(event):
    assert _remade([_said(ASKED), event]) == _unchecked()


# -- 4: the re-plan's own checked verdict stands -------------------------------------------------


def test_a_receipt_the_replan_judged_is_kept():
    judged = RequirementReceipt(
        requirement_id="r6", status="met", verification="checked", stage="checked"
    )
    assert with_recorded_refusals([judged], [_logo()], [_said(ASKED), _refusal()]) == [judged]


# -- 5: the remake's echo is not a newer verdict ------------------------------------------------


def test_the_remakes_own_echo_keeps_the_refusal_for_its_review():
    echo = _remade([_said(ASKED), _refusal()]).model_dump(mode="json")
    events = [
        _said(ASKED),
        _refusal(),
        _said(LATER),
        ("draft_applied", {"turn_id": LATER, "requirement_receipts": [echo]}),
    ]
    assert _is_recorded(_remade(events))


# -- 6: superseded asks and asks with no source turn --------------------------------------------


@pytest.mark.parametrize(
    "req", [_logo(status="superseded"), _logo(source=None)], ids=["superseded", "no-source"]
)
def test_only_a_live_ask_with_a_known_source_is_touched(req):
    assert _remade([_said(ASKED), _refusal()], req) == _unchecked()


# -- 7: never a simpler-version hold, always a shown line, in every language --------------------


@pytest.mark.parametrize("reason", reason_in_every_language(SAID_CANT_BEFORE))
def test_the_recorded_line_is_a_limit_said_before_in_every_language(reason):
    receipt = RequirementReceipt(
        requirement_id="r6", status="not_possible", verification="checked", stage="understood"
    ).with_reason(reason)
    assert is_said_cant_before_reason(reason)
    assert not needs_creator_choice(receipt)
    assert is_judged(_logo(), receipt)


def test_every_reply_language_has_its_own_line():
    assert len(set(reason_in_every_language(SAID_CANT_BEFORE))) >= 3


# -- 8: malformed stored payloads ---------------------------------------------------------------


def test_malformed_payloads_are_skipped():
    events = [
        ("user_message", None),
        ("assistant_response", {"requirement_receipts": "oops"}),
        ("assistant_response", {"requirement_receipts": [None, 3, {"status": "not_possible"}]}),
        _said(ASKED),
        _refusal(),
    ]
    assert _is_recorded(_remade(events))
