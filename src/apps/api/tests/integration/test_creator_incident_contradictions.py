"""KRI-1809 PR 2: a reply that contradicts its own draft is a `contradiction` incident.

Source: the stored `draft_applied` event of each chat turn the refresh reads (no event cursor of
its own). Checked with the reviewed `reply_consistency.contradictions` plus one shape it does not
cover, KRI-1783: the lead says "I couldn't do that." while the same draft changed something.

Failure modes, written before the code:

1. Text leak: the reply (`content`), a receipt's `reason`, a heads-up's `text`, `also_changed`
   or `reply_lead` reaches a stored column. Only kind, stage, a code and times are stored.
2. Double count: the same event is read on every refresh (its turn is re-read in the overlap).
   One row per (event, code).
3. KRI-1783 not caught: `contradictions()` has no "couldn't beside a change" check (R4).
4. Red control: the fixed KRI-1783 reply ("Here's what changed and what I couldn't do.") is not a
   contradiction; neither is a "couldn't" when the draft changed nothing else.
5. Turkish: the same lead in Turkish is caught (the lead is the server's own copy, never the
   creator's words, KRI-667).
6. A `draft_self` contradiction (Done beside a heads-up that overlays won't be applied) is stored
   under its kind and capability.
7. Wrong brief version: receipts bound to brief v1 are read against v1, not a later v2 whose `r1`
   is another ask.
8. An old or odd payload (no receipts, receipts not a list, no brief) breaks nothing and stores
   nothing it cannot back.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import func, select

from app.config import settings
from app.database import sync_session
from app.kria.editor_receipts import outcome_lead
from app.kria.reply_language import reply_language_for
from app.models import CreationThreadEvent, CreativeBriefVersion
from app.services.creator_incident_tickets import related_ticket
from tests.integration import test_creator_incidents_refresh as seeds
from tests.integration.test_creator_incidents_refresh import (
    NOW,
    SECRET,
    account,
    incidents,
    mine,
    project,
    run,
    run_until_caught_up,
    turn,
)

# The refresh tests' autouse fixture: a cursor that starts at the test, owners cleaned up.
fresh_cursor = seeds.fresh_cursor

OVERLAYS = {"id": "r2", "kind": "style", "scope": "global", "description": "Place overlays"}
PIP = {**OVERLAYS, "facts": {"display_mode": "pip"}}


def brief(thread_id, version: int, requirements: list[dict]) -> None:
    with sync_session() as db:
        db.add(
            CreativeBriefVersion(thread_id=thread_id, version=version, requirements=requirements)
        )
        db.commit()


def draft_applied(thread_id, turn_id, **payload) -> uuid.UUID:
    event_id = uuid.uuid4()
    with sync_session() as db:
        n = db.scalar(select(func.count()).where(CreationThreadEvent.thread_id == thread_id))
        db.add(
            CreationThreadEvent(
                id=event_id,
                thread_id=thread_id,
                sequence=n,
                revision=n,
                role="assistant",
                event_type="draft_applied",
                content=SECRET,
                payload={"turn_id": str(turn_id), "draft_revision": 4, **payload},
            )
        )
        db.commit()
    return event_id


def lead(*, changed: bool, language: str | None = None, total: int = 1) -> str:
    with reply_language_for(language):
        return outcome_lead(
            total=total, failed=total, completed=0, partial=False, unchecked=False, changed=changed
        )


def couldnt(requirement_id="r2", reason=f"Nothing changed for this {SECRET}"):
    return {"requirement_id": requirement_id, "status": "not_possible", "reason": reason}


def chat_turn(owner):
    thread_id, _ = project(owner)
    return thread_id, turn(thread_id, "awaiting_approval", at=NOW - timedelta(minutes=2))


def contradictions(rows):
    return sorted(
        (i.kind, i.stage, i.code, i.source_kind) for i in rows if i.kind == "contradiction"
    )


# ── R4: KRI-1783 ─────────────────────────────────────────────────────────────


async def test_r4_kri1783_couldnt_over_a_change_the_draft_made(fresh_cursor):
    """Prod bd3d9b49 turn 7f662df9: two pictures placed for "Place overlays", one declined; the
    reply led with "I couldn't do that." and listed the pictures under "Also changed"."""
    owner = mine(fresh_cursor, account())
    thread_id, turn_id = chat_turn(owner)
    brief(thread_id, 1, [OVERLAYS])
    event_id = draft_applied(
        thread_id,
        turn_id,
        reply_lead=lead(changed=False),
        requirement_receipts=[{**couldnt(), "brief_version": 1}],
        also_changed=[f"Added 2 pictures {SECRET}"],
    )
    await run_until_caught_up()
    [row] = [i for i in await incidents(owner) if i.kind == "contradiction"]
    assert (row.stage, row.code, row.source_kind, row.source_id) == (
        "chat",
        "couldnt_over_change",
        "event",
        event_id,
    )
    assert row.project_key == str(thread_id)
    assert related_ticket(row.code) == "KRI-1783"


async def test_r4_the_same_lead_in_turkish_is_caught(fresh_cursor, monkeypatch):
    monkeypatch.setattr(settings, "kria_reply_language_enabled", True)
    assert lead(changed=False, language="tr") != lead(changed=False)
    owner = mine(fresh_cursor, account())
    thread_id, turn_id = chat_turn(owner)
    draft_applied(
        thread_id,
        turn_id,
        reply_lead=lead(changed=False, language="tr"),
        requirement_receipts=[couldnt()],
        also_changed=["2 resim eklendi"],
    )
    await run_until_caught_up()
    assert contradictions(await incidents(owner)) == [
        ("contradiction", "chat", "couldnt_over_change", "event")
    ]


async def test_red_controls_the_fixed_reply_and_a_plain_couldnt_are_not_contradictions(
    fresh_cursor,
):
    owner = mine(fresh_cursor, account())
    thread_id, turn_id = chat_turn(owner)
    # The fixed KRI-1783 reply names what changed and what did not.
    draft_applied(
        thread_id,
        turn_id,
        reply_lead=lead(changed=True),
        requirement_receipts=[couldnt()],
        also_changed=["Added 2 pictures"],
    )
    # A "couldn't" when the draft changed nothing else is honest.
    other_thread, other_turn = chat_turn(owner)
    draft_applied(
        other_thread, other_turn, reply_lead=lead(changed=False), requirement_receipts=[couldnt()]
    )
    await run_until_caught_up()
    assert contradictions(await incidents(owner)) == []


# ── the reviewed checker ─────────────────────────────────────────────────────


async def test_done_beside_a_heads_up_that_overlays_wont_apply_is_a_draft_self_contradiction(
    fresh_cursor,
):
    owner = mine(fresh_cursor, account())
    thread_id, turn_id = chat_turn(owner)
    brief(thread_id, 1, [PIP])
    draft_applied(
        thread_id,
        turn_id,
        reply_lead="Done.",
        requirement_receipts=[{"requirement_id": "r2", "status": "met", "brief_version": 1}],
        not_applied=[{"subject": "overlay_display", "text": f"I can't show {SECRET}"}],
    )
    await run_until_caught_up()
    assert contradictions(await incidents(owner)) == [
        ("contradiction", "chat", "draft_self:visuals", "event")
    ]


async def test_receipts_are_read_against_the_brief_version_they_were_bound_to(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, turn_id = chat_turn(owner)
    brief(thread_id, 1, [PIP])
    # A later brief reuses r2 for an ask about something else.
    brief(thread_id, 2, [{**OVERLAYS, "description": "Make the music louder"}])
    draft_applied(
        thread_id,
        turn_id,
        reply_lead="Done.",
        requirement_receipts=[{"requirement_id": "r2", "status": "met", "brief_version": 1}],
        not_applied=[{"subject": "overlay_display", "text": "won't be applied"}],
    )
    await run_until_caught_up()
    assert [c for *_, c, _ in contradictions(await incidents(owner))] == ["draft_self:visuals"]


# ── idempotence, text, odd payloads ──────────────────────────────────────────


async def test_rereading_the_event_never_counts_it_twice_and_no_text_is_stored(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, turn_id = chat_turn(owner)
    draft_applied(
        thread_id,
        turn_id,
        reply_lead=lead(changed=False),
        requirement_receipts=[couldnt()],
        also_changed=[SECRET],
        not_applied=[{"subject": "overlay_display", "text": SECRET}],
    )
    await run_until_caught_up()
    first = await incidents(owner)
    await run()
    await run()
    assert [i.id for i in await incidents(owner)] == [i.id for i in first]
    for row in first:
        stored = " ".join(str(v) for v in vars(row).values())
        assert SECRET not in stored


async def test_odd_payloads_store_nothing_and_break_nothing(fresh_cursor):
    owner = mine(fresh_cursor, account())
    thread_id, turn_id = chat_turn(owner)
    draft_applied(thread_id, turn_id)  # an old event: no receipts at all
    draft_applied(thread_id, turn_id, requirement_receipts="not a list", also_changed=["x"])
    draft_applied(
        thread_id,
        turn_id,
        reply_lead=None,
        requirement_receipts=[{"status": "met"}, 7],
        not_applied=[None, {"subject": 3}],
    )
    summary = await run_until_caught_up()
    assert summary["errors"] == 0
    assert contradictions(await incidents(owner)) == []
