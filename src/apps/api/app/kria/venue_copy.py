"""Route venue details anchored after an opening title as on-screen text."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.kria.brief import BriefRequirement


def after_opening_venue(req: BriefRequirement) -> tuple[str, str] | None:
    if req.kind != "text" or req.scope != "global" or req.facts.get("after") != "opening_title":
        return None
    name = req.facts.get("venue_name")
    location = req.facts.get("location")
    if not isinstance(name, str) or not isinstance(location, str):
        return None
    return (name.strip(), location.strip()) if name.strip() and location.strip() else None
