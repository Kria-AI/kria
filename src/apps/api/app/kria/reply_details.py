"""A long reply told as its one-line lead, with the rest as structured sections.

The chat used to draw a draft or finished-render reply as one block of prose: every brief item,
every sourced line, every left-out line. A build at `reply_details_min_client_protocol` draws
`reply_lead` and puts the receipt rows and these sections behind "Details". `content` stays the
complete prose, so the web and older builds (which show a lead INSTEAD of the prose, so they must
never get one here) read it unchanged. `reply_rows` names the asks whose receipt rows the reply
lists (one per sentence the creator wrote), so a client never draws a receipt the reply folded away.

Failure modes this module closes:
- an older build getting a lead: below the gate it adds no key, so the event is byte-identical;
- a lead over a reply that carries lines in no receipt (the plan's group / label outcomes), or
  one a later step rewrote (readiness hold, simpler version): the caller sends it only while the
  reply is still exactly the receipt reply plus the pieces it recorded here;
- the model's own summary vanishing: it is the lead when it fits one line, else it is the first
  line of Details;
- a "Have a look" item cut by the 1,500-character reply cap: the section holds every line whole;
- a plan the render carries out drawn as a "Partly done" row (KRI-1845): its asks are not in
  `reply_rows`, they are a `planned` section ("Will do at render:").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.config import settings
from app.kria.brief_checks import ReplyParts, look_header, outcome_lead, planned_header

# Longer than this is not "one line": the summary moves into Details and the lead is the outcome.
LEAD_MAX_CHARS = 200

LOOK = "look"
PLANNED = "planned"  # KRI-1845: what the render carries out, never a "Partly done" row
LEFT_OUT = "left_out"
SOURCED = "sourced"
HEADS_UP = "heads_up"
NOTE = "note"

# What the creator was told is missing or not done stays visible under the lead (a section sent
# with `visible: true` is drawn outside the disclosure); every other kind is behind "Details".
VISIBLE_KINDS = (LEFT_OUT, HEADS_UP)


@dataclass(frozen=True)
class ReplySection:
    kind: str
    lines: tuple[str, ...]
    title: str | None = None

    def as_payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "lines": list(self.lines),
            **({"title": self.title} if self.title else {}),
            **({"visible": True} if self.kind in VISIBLE_KINDS else {}),
        }


def section(kind: str, text: str | None, *, titled: bool = False) -> ReplySection | None:
    """``text`` (one or more lines, "- " bullets allowed) as a section; None when it is empty.
    ``titled``: its first line is the heading of the lines under it."""
    lines = [line.strip() for line in (text or "").split("\n") if line.strip()]
    title = lines.pop(0) if titled and lines else None
    lines = [line[2:].strip() if line.startswith("- ") else line for line in lines]
    lines = [line for line in lines if line]
    if not lines:
        return None
    return ReplySection(kind=kind, lines=tuple(lines), title=title)


def reply_details_gate(client_protocol: int | None) -> bool:
    """Only a build that draws "Details" gets the lead and the sections; an unknown build is old."""
    return client_protocol is not None and client_protocol >= (
        settings.reply_details_min_client_protocol
    )


def collapsed_reply_fields(
    parts: ReplyParts,
    sections: Sequence[ReplySection | None] = (),
    *,
    lead_suffix: str = "",
) -> dict[str, Any]:
    """The payload keys of a collapsed reply: ``reply_lead`` and ``reply_details``.

    ``sections`` are what the caller appended to the receipt reply, in order. Empty when the
    reply cannot be told as a lead over its receipt rows."""
    if parts.has_outcomes:
        return {}
    lead = parts.lead
    shown = [item for item in sections if item is not None]
    if parts.planned:
        shown.insert(0, ReplySection(kind=PLANNED, lines=parts.planned, title=planned_header()))
    if parts.look:
        shown.insert(0, ReplySection(kind=LOOK, lines=parts.look, title=look_header()))
    if not lead:
        summary = parts.kept_summary
        if summary and len(summary) <= LEAD_MAX_CHARS and "\n" not in summary:
            lead = summary
        else:
            lead = outcome_lead(total=1, failed=0, completed=1, partial=False, unchecked=False)
            if summary:
                shown.insert(0, ReplySection(kind=NOTE, lines=(summary,)))
    return {
        "reply_lead": f"{lead} {lead_suffix}".strip(),
        "reply_rows": list(parts.row_ids),
        "reply_details": [item.as_payload() for item in shown],
    }


class ReplyTail:
    """What a draft reply added after its receipt reply, line by line, each with the section
    that tells it apart. The lead rides only while ``reply_text`` is still exactly the receipt
    reply plus these lines: a hold, a simpler version or any other rewrite carries words the
    lead lacks."""

    def __init__(self) -> None:
        self._pieces: list[tuple[str, ReplySection | None]] = []

    def add(self, text: str, shown: ReplySection | None = None) -> None:
        """``text`` was appended to the reply on a line of its own."""
        self._pieces.append((f"\n{text}", shown))

    def collapsed(
        self,
        parts: ReplyParts | None,
        reply_text: str,
        *,
        receipts: Sequence[Any],
        client_protocol: int | None,
        lead_suffix: str = "",
    ) -> dict[str, Any]:
        if (
            parts is None
            or not receipts
            or not reply_details_gate(client_protocol)
            or reply_text != parts.text + "".join(text for text, _ in self._pieces)
        ):
            return {}
        return collapsed_reply_fields(
            parts, [shown for _, shown in self._pieces], lead_suffix=lead_suffix
        )
