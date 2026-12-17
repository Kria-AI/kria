"""Which title ask a skip still settles, as a full re-plan reads it (KRI-1843 C).

The journey (`test_kri1843_remake_after_chat_edits_postgres.py`) covers her quoted title asked
after a skip. These pin the cases it does not reach, from the failure list in its docstring, which
was written before the code. The tests themselves were added after `title_asked_after_skip` (a
CLAUDE.md testing-rule exception, named in the PR); each checks a listed failure mode or a review
finding, written failing first, not the helper's internals:

2. A title ask stated BEFORE the skip comes back (the skip must still win over it).
4. Words she did not type in quotes are drawn with no question: they must come back as a reopened
   title (``words`` None), never as her approved words.
A row a later, unrelated message only reworded (its source turn restamped) stays skipped: only
her own later message naming a title or saying its words counts. Also: a "no title" ask is never
a title ask; this turn's own ask (``this_turn``) is the newest
message, so a title asked in the remake's own message counts; a stored ask with no source turn
(a legacy row) is never placed after the skip; with no skip, nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.kria.brief import BriefRequirement
from app.services.choice_questions import CONTENT_KEY
from app.services.creative_copy_decisions import fold_creative_copy, title_asked_after_skip

DIGEST = "media-digest"
SKIP = (
    "assistant",
    {
        "creative_copy_resolution": {
            "target": "opening_title",
            "status": "cancelled",
            "text": None,
            "dependency_digest": DIGEST,
        }
    },
)


def _said(turn_id: str, text: str) -> tuple[str, dict[str, Any]]:
    return "user", {"turn_id": turn_id, CONTENT_KEY: text}


def _title(source: str | None, literal: str | None = "Camp lantern", **facts: Any):
    return BriefRequirement(
        id="r5",
        kind="text",
        scope="title",
        literal=literal,
        description="an opening title",
        facts=facts,
        source_turn_id=source,
    )


THIS_TURN = "this-turn"


def _ask(events: list[tuple[str, Any]], *requirements: BriefRequirement):
    states = fold_creative_copy(events, dependency_digest=DIGEST)
    return title_asked_after_skip(events, states, requirements, this_turn=THIS_TURN)


def test_a_title_asked_before_the_skip_stays_skipped():
    events = [_said("t1", 'Add the title "Camp lantern"'), SKIP, _said("t2", "redo")]
    assert _ask(events, _title("t1")) is None


def test_her_quoted_title_after_the_skip_is_hers():
    events = [_said("t1", "Add a title"), SKIP, _said("t2", 'Add the "Camp lantern" title')]
    ask = _ask(events, _title("t2"))
    assert ask is not None
    assert (ask.literal, ask.words) == ("Camp lantern", "Camp lantern")


@pytest.mark.parametrize(
    "message", ["Add the title Camp lantern", "Make a title about the camp lantern"]
)
def test_unquoted_words_after_the_skip_reopen_the_title_and_are_never_hers(message):
    events = [_said("t1", "Add a title"), SKIP, _said("t2", message)]
    ask = _ask(events, _title("t2"))
    assert ask is not None
    assert ask.words is None


def test_a_wordless_title_ask_after_the_skip_reopens_it():
    events = [SKIP, _said("t2", "Actually add a title")]
    ask = _ask(events, _title("t2", literal=None))
    assert ask is not None
    assert (ask.literal, ask.words) == (None, None)


@pytest.mark.parametrize("off", [False, "off", " OFF "])
def test_a_no_title_ask_is_never_a_title_ask(off):
    events = [SKIP, _said("t2", "No title please")]
    assert _ask(events, _title("t2", literal=None, title=off)) is None


def test_this_turns_own_ask_is_the_newest_message():
    events = [SKIP, _said("t2", 'Redo it with the "Camp lantern" title')]
    ask = _ask(events, _title(THIS_TURN))
    assert ask is not None and ask.words == "Camp lantern"


def test_a_stored_ask_with_no_source_turn_never_undoes_the_skip():
    events = [_said("t1", 'Add the "Camp lantern" title'), SKIP, _said("t2", "redo")]
    assert _ask(events, _title(None)) is None


# Review finding: `apply_updates` restamps a row's source turn on any change, so a later turn
# that only reworded the skipped title row (her message about something else) must not undo
# the skip. Only her own later message naming a title, or saying its words, can.


@pytest.mark.parametrize("literal", ["Camp lantern", None], ids=["words", "wordless"])
def test_a_row_restamped_by_an_unrelated_message_stays_skipped(literal):
    events = [
        _said("t1", 'Add the title "Camp lantern"'),
        SKIP,
        _said("t3", "Make the video a bit shorter"),
    ]
    assert _ask(events, _title("t3", literal=literal)) is None


@pytest.mark.parametrize(
    "message",
    [
        "Put Camp lantern on screen after all",
        "Başlık ekle: Kamp feneri",
        "Füge doch einen Titel hinzu",
    ],
    ids=["her-words", "tr-title-word", "de-title-word"],
)
def test_her_later_message_naming_a_title_or_its_words_counts(message):
    events = [_said("t1", "Add a title"), SKIP, _said("t3", message)]
    assert _ask(events, _title("t3")) is not None


def test_a_superseded_title_ask_is_ignored():
    events = [SKIP, _said("t2", 'Add the "Camp lantern" title')]
    gone = _title("t2").model_copy(update={"status": "superseded"})
    assert _ask(events, gone) is None


def test_with_no_skip_nothing_changes():
    events = [_said("t2", 'Add the "Camp lantern" title')]
    assert _ask(events, _title("t2")) is None
