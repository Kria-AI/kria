"""Route venue details anchored after an opening title as on-screen text."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.kria.brief import BriefRequirement, CreativeBrief


def after_opening_venue(req: BriefRequirement) -> tuple[str, str] | None:
    if req.kind != "text" or req.scope != "global" or req.facts.get("after") != "opening_title":
        return None
    name = req.facts.get("venue_name")
    location = req.facts.get("location")
    if not isinstance(name, str) or not isinstance(location, str):
        return None
    return (name.strip(), location.strip()) if name.strip() and location.strip() else None


def _source_has(source: str, value: str) -> bool:
    start = 0
    while (index := source.find(value, start)) != -1:
        end = index + len(value)
        if (index == 0 or not source[index - 1].isalnum()) and (
            end == len(source) or not source[end].isalnum()
        ):
            return True
        start = index + 1
    return False


def bind_venue_copy(
    brief: CreativeBrief | None, bound_request: str
) -> tuple[CreativeBrief | None, tuple[BriefRequirement, ...]]:
    """Keep the exact place names from the creator's frozen words, never the brief's rewrite."""
    if brief is None or not bound_request:
        return brief, ()
    from app.kria.brief_binding import creator_words  # noqa: PLC0415

    source = creator_words(bound_request)
    if not source:
        return brief, ()
    rows = []
    anchored = []
    for req in brief.requirements:
        names = after_opening_venue(req) if req.live else None
        if names is not None and all(_source_has(source, name) for name in names):
            if req.literal is None:
                req = req.model_copy(update={"literal": " · ".join(names)})
            if req.literal and all(_source_has(req.literal, name) for name in names):
                anchored.append(req)
        rows.append(req)
    return brief.model_copy(update={"requirements": rows}), tuple(anchored)
