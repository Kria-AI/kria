"""Asks the chat already answered "I can't", as a later full re-plan reports them (KRI-1843 D).

The in-place editor answers an ask it has no operation for in chat: the ask ledger
(`ask_ledger.no_op_ledger`) stores a checked ``not_possible`` receipt on that turn's
``assistant_response``. A remake ("redo") re-plans from the whole brief, has no checker for such
an ask, and wrote an unchecked receipt, so its reply listed the refused ask under "Have a look at
these" as if it had been tried. Here the recorded verdict is reused instead: the ask reads
"Couldn't" with `brief_checks.SAID_CANT_BEFORE`, a limit already said, so it never holds the remake
behind a simpler-version offer. The refused ask stays in the brief, as the creator's own words.

Only the chat's own answer counts, and only while it is the newest verdict on an ask stated at or
before it. A render's, a draft's or an intent review's "can't" is not reused (a remake may do
those), and a receipt the re-plan judged itself is never overwritten.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from app.kria.brief import BriefRequirement
from app.kria.brief_checks import (
    SAID_CANT_BEFORE,
    is_said_cant_before_reason,
    said_cant_before_receipt,
)
from app.kria.contracts import RequirementReceipt
from app.kria.intent_review_copy import INTENT_REVIEW_TURN_VALUE

# One stored thread event: its type and payload, in sequence order.
VerdictEvent = tuple[str | None, Mapping[str, Any] | None]

_CHAT_REPLY = "assistant_response"
_CREATOR_MESSAGE = "user_message"


def _is_chat_refusal(row: Mapping[str, Any]) -> bool:
    """The ask ledger's decline: the only writer of a not-possible verdict at "understood"."""
    return (
        row.get("status") == "not_possible"
        and row.get("stage") == "understood"
        and row.get("generation_id") is None
    )


def _refused_at(events: Sequence[VerdictEvent]) -> dict[str, int]:
    """Per requirement id, the index of the chat refusal that is still its newest verdict."""
    newest: dict[str, tuple[int, bool]] = {}
    for index, (event_type, payload) in enumerate(events):
        if not isinstance(payload, Mapping) or payload.get("turn_value") == (
            INTENT_REVIEW_TURN_VALUE
        ):
            continue
        rows = payload.get("requirement_receipts")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping) or row.get("verification") != "checked":
                continue
            requirement_id = row.get("requirement_id")
            # A re-plan's echo of the refusal is the same verdict, never a newer one.
            if not requirement_id or is_said_cant_before_reason(row.get("reason")):
                continue
            refused = event_type == _CHAT_REPLY and _is_chat_refusal(row)
            newest[str(requirement_id)] = (index, refused)
    return {rid: index for rid, (index, refused) in newest.items() if refused}


def with_recorded_refusals(
    receipts: Sequence[RequirementReceipt],
    requirements: Iterable[BriefRequirement],
    events: Sequence[VerdictEvent],
) -> list[RequirementReceipt]:
    """``receipts`` with each unchecked one the chat already refused reported as not done.

    ``events`` are the thread's stored events in order (``user_message`` ones carry their turn id).
    A requirement counts as refused when its source turn's message comes before the refusal: an
    ask restated or changed since then is a new ask, and keeps its receipt.
    """
    refused_at = _refused_at(events)
    if not refused_at:
        return list(receipts)
    said_at: dict[str, int] = {}
    for index, (event_type, payload) in enumerate(events):
        if event_type == _CREATOR_MESSAGE and isinstance(payload, Mapping):
            turn_id = payload.get("turn_id")
            if turn_id:
                said_at.setdefault(str(turn_id), index)
    live = {req.id: req for req in requirements if req.live}
    out: list[RequirementReceipt] = []
    for receipt in receipts:
        req = live.get(receipt.requirement_id)
        refusal = refused_at.get(receipt.requirement_id)
        stated = said_at.get(str(req.source_turn_id)) if req and req.source_turn_id else None
        if (
            req is not None
            and refusal is not None
            and receipt.verification == "unchecked"
            and stated is not None
            and stated < refusal
        ):
            receipt = said_cant_before_receipt(req)
        out.append(receipt)
    return out


__all__ = ["SAID_CANT_BEFORE", "VerdictEvent", "with_recorded_refusals"]
