"""KRI-1783: an editor chat turn never says "I couldn't" over the change its own draft made.

Production (2026-11-24..2026-12-08, admin trace): 6 of 25 applied editor drafts led with "I couldn't
do that." while the same draft held the change: two pictures placed for "Place overlays", a title
restyled for "Turn the title into an intro style", a text added for "Add a text there". The receipt
binder judged each ask only by the dimension its words named ("place" read as moving a text), found
nothing there, wrote "Nothing changed for this" and listed the real change under "Also changed".

Real compiler, real diff, real checkers, real ask ledger, real reply and lead: only the model's
outputs (the requirements and the copilot's ops and declines) are given. The rows live in
``tests/fixtures/kria_replay/kri1783_applied_edit_outcome/fixture.json``; the Postgres journey
(same request id and draft revision on the event) is
``tests/kria/test_kri1783_applied_edit_outcome_postgres.py``.

Failure modes, written before the code:

1. A change the turn made for the ask (pictures added for "Place overlays") is not credited to
   it because the ask's verb named another dimension, so the line says "Couldn't ... Nothing
   changed for this" over a change that is in the draft.
2. The opening text chat wrote earlier is classified as a plain text, not a title, so a title
   ask's restyle of it is judged off target and the line says nothing changed.
3. A copilot decline of one sub-part ("the player image isn't available") turns the whole ask
   into "Couldn't" although the other pictures landed: the line must say what landed AND what
   did not ("Partly").
4. A decline the binder cannot match to the ask by its words is dropped, so a partial success
   reads as a full one (or as nothing): the declined sub-request is named on the line.
5. The lead says "I couldn't do that." while the draft changed: it must say what changed.
6. Red control (wrong content): a change to an object the ask never named (a font for "make
   the music louder") must not be credited to it; the ask stays "Couldn't".
7. Red control (named dimension): "make the title bigger" whose turn only moved the title did
   not do the size; it stays "Couldn't", never "Have a look".
8. The recorded asks pass under each kind the brief extractor plausibly gives them (the brief
   rows are not in the admin trace): a picture ask as style or select, a title ask as style or
   text. Under a kind naming another object (a picture ask typed "text") nothing structured
   says the pictures were the ask's, and KRI-667 forbids reading it from the words: that ask
   keeps "Couldn't" with the pictures under "Also changed", but the lead no longer says
   "I couldn't do that." over a draft that changed.
9. The Turkish reply keeps the English structure.
10. Red control (review): a text ask naming no title ("add a welcome text") whose turn
    only restyled a text did not add one: it stays "Couldn't", never "Have a look".
11. Red control (review): an ask naming a place ("move it to the top") judged on texts by
    assumption is never answered by a change that has no place (a caption entrance).
12. Mixed turn (two asks, one applied, one declined; the ``mixed-*`` rows): the declined ask's
    line borrows the applied change ("Have a look" over the other ask's restyle or pictures),
    or the applied ask's line borrows the decline ("Couldn't" over its own change).
13. Mixed turn: the applied change is named twice (on its line and under "Also changed") or
    under the declined ask.
14. Mixed turn: the lead claims all ("Here's what changed.") or nothing ("I couldn't do
    those."). The retry half (no second draft or line) is the Postgres journey's
    ``test_a_mixed_turn_names_each_outcome_and_a_retry_applies_nothing_twice``.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from tests.kria.kri1563_ledger_cases import check_case, load_cases, run_case

FIXTURE = (
    Path(__file__).parents[1]
    / "fixtures"
    / "kria_replay"
    / "kri1783_applied_edit_outcome"
    / "fixture.json"
)
CASES = load_cases(FIXTURE)
_BY_ID = {case["id"]: case for case in CASES}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_each_recorded_turn_says_what_its_draft_did(case, monkeypatch) -> None:
    problems = check_case(case, run_case(case, monkeypatch))
    assert problems == [], problems


@pytest.mark.parametrize(
    ("case_id", "kind"),
    [
        ("place-overlays-en", "style"),
        ("place-overlays-en", "select"),
        ("place-generated-overlays-en", "style"),
        ("place-generated-overlays-en", "select"),
        ("title-intro-style-en", "style"),
        ("title-intro-style-en", "text"),
    ],
)
def test_a_recorded_ask_never_reads_couldnt_under_its_kinds(case_id, kind, monkeypatch) -> None:
    case = copy.deepcopy(_BY_ID[case_id])
    for row in case["requirements"]:
        row["kind"] = kind
    result = run_case(case, monkeypatch)
    assert "Couldn't" not in result.reply, result.reply
    assert "Nothing changed for this" not in result.reply, result.reply
    assert "couldn" not in result.lead.casefold(), result.lead
    owners = {change.key: change.owners for change in result.ledger.changes}
    assert all(owners.values()), owners  # every change is named under the ask, none as extra


def test_a_mistyped_kind_keeps_couldnt_but_never_leads_with_it(monkeypatch) -> None:
    case = copy.deepcopy(_BY_ID["place-overlays-en"])
    case["requirements"][0]["kind"] = "text"  # pictures asked, typed as an ask about words
    result = run_case(case, monkeypatch)
    (receipt,) = result.receipts.values()
    assert receipt.status == "not_possible", result.reply
    assert "Also changed: Added 2 pictures" in result.reply, result.reply
    assert result.lead == "Here’s what changed and what I couldn’t do.", result.lead


def test_red_controls_still_read_couldnt(monkeypatch) -> None:
    for case_id in ("music-louder-font-only-en", "title-bigger-moved-only-en"):
        result = run_case(_BY_ID[case_id], monkeypatch)
        (receipt,) = result.receipts.values()
        assert receipt.status == "not_possible", (case_id, result.reply)
        assert "Couldn't" in result.reply, result.reply


def test_a_title_ask_on_two_untitled_texts_never_credits_the_other_one(monkeypatch) -> None:
    # Red control for the title relaxation: with two chat-written texts, "the title" is not
    # whichever one changed.
    case = copy.deepcopy(_BY_ID["title-intro-style-en"])
    rows = case["variant"]["text_elements"]
    rows.append({**rows[0], "id": "kria-mid", "text": "Second synthetic line", "start_s": 5.0})
    case["requirements"][0]["description"] = "make the title bigger"
    case["ops"] = [
        {
            "op": "patch_text",
            "selector": {"ids": ["kria-mid"]},
            "target_ids": ["kria-mid"],
            "expected_count": 1,
            "patch": {"size_px": 160.0},
        }
    ]
    result = run_case(case, monkeypatch)
    (receipt,) = result.receipts.values()
    assert receipt.status == "not_possible", result.reply
    assert "Couldn't: make the title bigger" in result.reply, result.reply


def test_a_text_ask_naming_no_title_is_never_answered_by_a_restyle(monkeypatch) -> None:
    case = copy.deepcopy(_BY_ID["title-intro-style-tr"])
    case["language"] = "en"
    case["requirements"][0].update(kind="text", description="add a welcome text")
    result = run_case(case, monkeypatch)
    (receipt,) = result.receipts.values()
    assert receipt.status == "not_possible", result.reply
    assert "Couldn't: add a welcome text" in result.reply, result.reply


def test_a_named_place_is_never_answered_by_a_change_with_no_place(monkeypatch) -> None:
    case = copy.deepcopy(_BY_ID["place-overlays-en"])
    case["requirements"][0].update(kind="style", description="move it to the top")
    case["ops"] = [{"op": "set_caption_meta", "patch": {"animation_phases": {"entrance": "pop"}}}]
    case["unmet_requests"] = []
    result = run_case(case, monkeypatch)
    (receipt,) = result.receipts.values()
    assert receipt.status == "not_possible", result.reply
    assert "Couldn't: move it to the top" in result.reply, result.reply
