"""Prod thread b165db1a: only words she typed may become on-screen text (failure mode F15).

``request_budget.creator_words_sync`` is the one reader of her messages whose result can be
shown on screen word for word (``researched_text.with_creator_words``). The thread below is the
recorded one: her story (seq 7), three taps (a text look, "None of these", "Make it without
these"), a clip-order confirmation, and her two later messages (seq 17 and 23). Ways it can go
wrong:

1. A tap's label or Kria's stand-in for it ("Centred display serif", "Make it without these")
   is read as her words and shown as a caption.
2. Her story answer (``choice_selection.rows``) is read twice: as a typed message here and as
   the part's answer, so the typed reader shows the "Part 1: ..." line.
3. A duplicate send is read twice, or an assistant line is read at all.
4. A later message leaks into research pinned for an earlier turn (``through_sequence``).
5. The words do not survive the stored research inputs, so the render's research reads none.

Real Postgres; nothing is stubbed.
"""

from __future__ import annotations

import uuid

from app.database import sync_session
from app.kria.request_budget import creator_words_sync
from app.kria.research_preview import ResearchInputs
from app.models import CreationThread
from app.tasks.kria_runtime import _append_sync_event
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project

STORY = (
    "Last week I went to fenerbahce away against lask in champions league. Add details from "
    "the match and create a vlog. Fast switch between images I first landed in Salzburg and "
    "took some of these pictures before going to Linz for the game"
)
LATER = (
    "Update the information on the video to match the content. I first landed in Salzburg and "
    "took some of these pictures before going to Linz for the game"
)
TAPS = ("Centred display serif", "None of these for On top of a video", "Make it without these")
ANSWER = "Part 1: Christmas market with Deniz"


def _event(thread_id: uuid.UUID, role: str, content: str, **payload: object) -> int:
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id, with_for_update=True)
        event = _append_sync_event(
            db,
            thread,
            role=role,
            event_type="user_message" if role == "user" else "assistant_response",
            content=content,
            payload={"turn_id": str(uuid.uuid4()), **payload},
        )
        db.commit()
        return int(event.sequence)


def _recorded_thread() -> tuple[uuid.UUID, int]:
    _user_id, thread_id, _item_id = _seed_runtime_project()
    first = _event(thread_id, "user", STORY, client_protocol=77)
    _event(thread_id, "assistant", "Which look should the text have?")
    question = str(uuid.uuid4())
    _event(
        thread_id, "user", TAPS[0], choice_selection={"option_key": "A3", "question_id": question}
    )
    _event(
        thread_id,
        "user",
        TAPS[1],
        clip_selection={"answers": [], "skipped": False, "none_keys": ["photo_overlay:x"]},
    )
    _event(
        thread_id,
        "user",
        TAPS[2],
        choice_selection={"option_key": "simpler_version", "question_id": question},
    )
    _event(thread_id, "user", LATER, queued_behind_turn_id=str(uuid.uuid4()))
    _event(thread_id, "user", "", inert=True, clip_order_ops={"confirm": True})
    _event(
        thread_id,
        "user",
        ANSWER,
        choice_selection={"option_key": "told", "question_id": question, "rows": {"p1": "x"}},
    )
    _event(thread_id, "user", LATER, duplicate_of=str(uuid.uuid4()))
    _event(thread_id, "user", LATER, queued_behind_turn_id=str(uuid.uuid4()))
    return thread_id, first


def test_only_her_typed_messages_are_read() -> None:
    """F1 to F4."""
    thread_id, first = _recorded_thread()
    with sync_session() as db:
        words = creator_words_sync(db, thread_id=thread_id, through_sequence=None)
        earlier = creator_words_sync(db, thread_id=thread_id, through_sequence=first)

    assert words == (STORY, LATER, LATER)
    assert earlier == (STORY,)
    read = "\n".join(words)
    assert not any(tap in read for tap in TAPS)
    assert ANSWER not in read and "Which look" not in read


def test_her_words_survive_the_stored_inputs() -> None:
    """F5: the research inputs a render reloads keep her words; none are added when empty."""
    from app.kria.brief import CreativeBrief

    inputs = ResearchInputs(
        creator_id="creator-1",
        thread_id="thread-1",
        item_id="item-1",
        edit_format="montage",
        brief=CreativeBrief(),
        strategy={},
        media_snapshot={},
        creator_request=STORY,
        creator_words=(STORY, LATER),
    )
    assert ResearchInputs.from_payload(inputs.payload()).creator_words == (STORY, LATER)
    bare = ResearchInputs.from_payload({**inputs.payload(), "creator_words": []})
    assert "creator_words" not in bare.payload()
