"""Route venue details anchored after an opening title as on-screen text."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.text_fold import loose_words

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


_LOCATION_WORDS = frozenset({"location", "city", "where"})
_OPENING_WORDS = frozenset({"hook", "opener", "intro", "opening", "title"})
_CLIP_WORDS = frozenset({"clip", "clips", "footage", "shot", "shots", "per"})
_ORDER_WORDS = frozenset({"after", "following", "follow", "next", "then"})
_SHOW_WORDS = frozenset({"show", "display", "add", "put", "include", "reveal"})
_NEGATION_WORDS = frozenset({"not", "no", "never", "don", "dont", "without", "unless"})


def requests_venue_card(source: str) -> bool:
    for line in source.splitlines():
        for clause in line.replace(";", ".").split("."):
            words = set(loose_words(clause))
            if (
                "name" in words
                and words & _LOCATION_WORDS
                and words & _SHOW_WORDS
                and words & _ORDER_WORDS
                and not words & (_CLIP_WORDS | _NEGATION_WORDS)
            ):
                return True
    return False


def venue_brief_guidance(source: str) -> str:
    if not requests_venue_card(source):
        return ""
    return (
        "\nKeep the opening hook as a title. For the next venue card, use one global text "
        'requirement with facts {"after":"opening_title","venue_name":"<exact name>",'
        '"location":"<exact place>"}. Do not split it into clip captions or a closing title.'
    )


def _component_role(req: BriefRequirement) -> str | None:
    if req.kind != "text" or req.scope != "per_clip" or req.facts or not req.literal:
        return None
    words = loose_words(req.description or "")
    terms = set(words)
    if (
        not terms & _OPENING_WORDS
        or not terms & _ORDER_WORDS
        or terms & (_CLIP_WORDS | _NEGATION_WORDS)
    ):
        return None
    # "Show the city after the hook alongside the name" supplies the city, not a second name.
    first_role = next((word for word in words if word == "name" or word in _LOCATION_WORDS), None)
    if first_role == "name":
        return "name"
    return "location" if first_role is not None else None


def venue_copy_source_turn(brief: CreativeBrief | None) -> str | None:
    """Find the existing source turn worth checking, without fetching unrelated history."""
    if brief is None:
        return None
    live = brief.live()
    opening = [row for row in live if row.kind == "text" and row.scope == "title" and row.literal]
    if len(opening) != 1 or any(after_opening_venue(row) is not None for row in live):
        return None
    source = opening[0].source_turn_id
    roles = {_component_role(row) for row in live if row.source_turn_id == source}
    if source and {"name", "location"} <= roles:
        return source
    return None


def normalize_venue_copy(brief: CreativeBrief | None, creator_text: str) -> CreativeBrief | None:
    """Join mis-scoped place components only for an explicit, anchored place-card request."""
    if brief is None:
        return brief
    if not requests_venue_card(creator_text):
        return brief
    live = brief.live()
    if any(after_opening_venue(row) is not None for row in live):
        return brief
    opening = [row for row in live if row.kind == "text" and row.scope == "title" and row.literal]
    if len(opening) != 1 or not _source_has(creator_text, opening[0].literal):
        return brief
    parts = {"name": [], "location": []}
    for row in live:
        role = _component_role(row)
        if (
            role is not None
            and row.source_turn_id == opening[0].source_turn_id
            and row.literal
            and _source_has(creator_text, row.literal)
        ):
            parts[role].append(row)
    if len(parts["name"]) != 1 or len(parts["location"]) != 1:
        return brief
    name, location = parts["name"][0], parts["location"][0]
    if name.literal == location.literal:
        return brief
    card = name.model_copy(
        update={
            "scope": "global",
            "literal": None,
            "description": "Show the venue name and location after the opening title.",
            "facts": {
                "after": "opening_title",
                "venue_name": name.literal,
                "location": location.literal,
            },
        }
    )
    return brief.model_copy(
        update={
            "requirements": [
                card
                if row.id == name.id
                else row.model_copy(update={"status": "superseded"})
                if row.id == location.id
                else row
                for row in brief.requirements
            ]
        }
    )


def bind_venue_copy(
    brief: CreativeBrief | None, bound_request: str
) -> tuple[CreativeBrief | None, tuple[BriefRequirement, ...]]:
    """Keep the exact place names from the creator's frozen words, never the brief's rewrite."""
    if brief is None or not bound_request:
        return brief, ()
    prefix = "Full creator request (chronological):\n"
    if bound_request.startswith(prefix):
        source = bound_request[len(prefix) :].partition("\n\nCreative brief v")[0]
    elif bound_request.startswith("Creative brief v"):
        return brief, ()
    else:
        source = bound_request
    source = source.partition("\n\nSuperseded requirements (historical only; do not reintroduce).")[
        0
    ]
    brief = normalize_venue_copy(brief, source)
    assert brief is not None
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
