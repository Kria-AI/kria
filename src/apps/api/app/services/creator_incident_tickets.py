"""Which Linear ticket owns a failure code, kept by hand in the repo (KRI-1809 D10).

Reviewed like code; nothing here calls Linear. Whoever fixes a blocker adds its code (or the code
family's prefix) in the same PR. An unmapped code shows `related_ticket: null` and is counted in
the incident list's `unmapped_groups`, so a growing gap is visible.

Keys are exact group codes (see `creator_incidents.group_code`); a key ending in `*` matches by
prefix. The first match wins, so list exact codes before families.
"""

from __future__ import annotations

TICKETS: tuple[tuple[str, str], ...] = (
    # A render refused before a Job existed: the phone could not clean up speech.
    ("speech_cleanup_unavailable_on_phone", "KRI-1692"),
    # The editor's chat could not find the video it was asked to change.
    ("editor_target_*", "KRI-1776"),
    # Research that found no usable source failed the approved video.
    ("creation_text_research_unavailable", "KRI-1797"),
)


def related_ticket(code: str) -> str | None:
    for key, ticket in TICKETS:
        if code == key or (key.endswith("*") and code.startswith(key[:-1])):
            return ticket
    return None
