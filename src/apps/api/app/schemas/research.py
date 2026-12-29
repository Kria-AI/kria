"""Shared provider-owned public research evidence; never model-authored links."""

import ipaddress
import re
from enum import StrEnum
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ResearchSource(BaseModel):
    title: str = Field(max_length=300)
    url: str = Field(max_length=2048)

    @field_validator("url")
    @classmethod
    def public_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username
            or parsed.password
            or not host
            or "." not in host
            or host.endswith((".local", ".internal", ".localhost"))
        ):
            raise ValueError("A public source link is required")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            # Provider links are displayed, never fetched by our backend. Numeric
            # browser aliases (127.1 / decimal IPs) are not public citations either.
            if all(part.isdigit() for part in host.split(".")):
                raise ValueError("Numeric source address") from None
        else:
            if not address.is_global:
                raise ValueError("Private source address")
        return value


def _claim_words(text) -> set[str]:
    return set(re.findall(r"\w{3,}", str(text).casefold()))


def same_claim(a, b, threshold: float = 0.5) -> bool:
    """True when two fact sentences say the same thing in different words.

    Fact ids are positional (fact-N) and Gemini rewords the same fact on every grounded
    search, so exact wording cannot identify a fact across runs. Jaccard overlap of 3+
    letter words is the same lexical baseline used for taste retrieval. Failure modes:
    a paraphrase with new vocabulary escapes; two facts about the same noun can match.
    """
    left, right = _claim_words(a), _claim_words(b)
    if not left or not right:
        return False
    if " ".join(str(a).casefold().split()) == " ".join(str(b).casefold().split()):
        return True
    return len(left & right) / len(left | right) >= threshold


def stable_source_url(url) -> bool:
    """False for Google grounding redirects: the token in the path changes every search."""
    parsed = urlsplit(str(url))
    return not (
        (parsed.hostname or "").lower() == "vertexaisearch.cloud.google.com"
        and parsed.path.startswith("/grounding-api-redirect/")
    )


# One search's cited facts, and what a story part's own search adds: at most two parts are searched
# on their own, each keeping its first eight facts (KRI-1857).
MAX_SEARCH_FACTS = 30
MAX_PART_SEARCHES = 2
MAX_PART_FACTS = 8
MAX_EVIDENCE_FACTS = MAX_SEARCH_FACTS + MAX_PART_SEARCHES * MAX_PART_FACTS


class ResearchFact(BaseModel):
    id: str
    text: str = Field(min_length=1, max_length=3000)
    sources: list[ResearchSource] = Field(min_length=1, max_length=8)
    # The story part this fact was searched for (KRI-1857); None for the creator's own topic.
    part_id: str | None = Field(default=None, max_length=24, exclude_if=lambda value: value is None)


class ResearchEvidence(BaseModel):
    facts: list[ResearchFact] = Field(min_length=1, max_length=MAX_EVIDENCE_FACTS)
    retrieved_at: str
    search_entry_html: str = Field(max_length=100000)


class StoryResearch(BaseModel):
    topic: str = Field(min_length=3, max_length=200)
    basis: Literal["background_context"] = "background_context"
    evidence: ResearchEvidence
    reviewed_content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    review_current: bool = True


class ResearchDesignTag(BaseModel):
    """Which level of an informative text design a researched row is (KRI-1580).

    ``hook`` opens the video; ``heading`` and ``detail`` are one Mode A fact, linked by
    ``pair``; ``line`` is one Mode B (running guide) line. The renderer draws the levels.
    """

    model_config = ConfigDict(extra="forbid")
    id: Literal["A1", "A2", "A3", "B1"]
    level: Literal["hook", "heading", "detail", "line"]
    pair: int | None = Field(default=None, exclude_if=lambda value: value is None)


class PreparedResearchText(BaseModel):
    """One sourced explanation the creator saw before approving (KRI-881)."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=180)
    media_ids: list[str] = Field(min_length=1, max_length=50)
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)
    sources: list[ResearchSource] = Field(max_length=16)
    facts: list[ResearchFact] = Field(max_length=5)
    design: ResearchDesignTag | None = Field(default=None, exclude_if=lambda value: value is None)
    # The copy's language, so a design's text_case follows its rules (KRI-1585).
    text_language: str | None = Field(
        default=None,
        max_length=16,
        pattern=r"^[A-Za-z-]+$",
        exclude_if=lambda value: value is None,
    )
    # Her own words over a part the facts are not about (``researched_text.with_creator_words``):
    # no source and no fact behind them, and not hers to keep or drop as a fact. Omitted otherwise.
    origin: Literal["creator"] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _sourced(self) -> "PreparedResearchText":
        if self.origin is None and not (self.sources and self.facts):
            raise ValueError("A sourced explanation needs its sources and facts")
        return self


class ReviewedClip(BaseModel):
    """One clip under a reviewed layer: which footage, and exactly which cut of it, was pictured."""

    model_config = ConfigDict(extra="forbid")
    media_id: str = Field(min_length=1, max_length=300)
    source_start_s: float | None = None
    source_end_s: float | None = None
    output_start_s: float
    output_end_s: float


class PreparedResearchLayer(BaseModel):
    """One reviewed text layer the creator saw before approving: words shown a piece at a time,
    or a translation shown with them. Replayed at render without search or rewrite."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=180)
    language: str = Field(min_length=2, max_length=16)
    position: Literal["top", "middle", "bottom"]
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)
    translation_of: int | None = Field(default=None, ge=0)
    # The footage cuts under the reviewed window; a render whose cuts differ cannot replay it.
    clips: list[ReviewedClip] = Field(min_length=1, max_length=50)
    sources: list[ResearchSource] = Field(min_length=1, max_length=16)
    facts: list[ResearchFact] = Field(min_length=1, max_length=5)


# The most sourced texts one approval holds: legacy's 12 explanations, and the rows a design
# writes (its hook, then one row per guide line or two per heading and detail).
MAX_PREPARED_TEXTS = 12
# The most dropped lines one result records: one per line an answer may hold.
MAX_DROPPED_LINES = 12


class ResearchFailure(StrEnum):
    """Why research before approval produced no sourced text (prod thread b165db1a).

    The creator is told this, in her language (`app.kria.research_failure`), never the English
    check text in ``reason``, which stays for logs and support."""

    NO_SOURCES = "no_sources"  # the search cited no fact for the topic
    SEARCH_FAILED = "search_failed"  # the search answer could not be read
    WRITER_FAILED = "writer_failed"  # sources found; the writer's answer was malformed
    REVIEW_REJECTED = "review_rejected"  # the reviewer found a line its facts do not support
    UNSOURCED_NUMBER = "unsourced_number"  # a line states a number its facts do not
    CHECK_FAILED = "check_failed"  # another server check on the written text
    UNMET = "unmet"  # the facts found do not cover what she asked
    NO_MATCH = "no_match"  # no sourced line fits what the clips show
    FORMAT = "format"  # this edit format cannot show sourced text before approval
    STALE = "stale"  # the draft changed while its sources were checked
    TIMED_OUT = "timed_out"  # the search, writer or reviewer did not answer in time
    SERVICE_ERROR = "service_error"  # the model service refused or failed the call
    NO_ROOM = "no_room"  # no free spot for the text without covering other text (KRI-1847)
    NO_PAUSE = "no_pause"  # a Talking edit has no pause long enough to read the text
    LEFT_OUT = "left_out"  # she chose the version without the sourced facts


class PartSearchOutcome(StrEnum):
    """What became of one story part's own search (KRI-1859). Only ``found`` gives the part text;
    every other outcome leaves that part bare and nothing else."""

    FOUND = "found"  # the search cited facts for the part
    NO_SOURCES = "no_sources"  # the search cited no fact for it
    # KRI-1901: facts found, but none about what its footage shows long enough to read
    NO_FIT = "no_fit"
    SEARCH_FAILED = "search_failed"  # the answer could not be read
    TIMED_OUT = "timed_out"  # no answer within its own time limit or the turn's
    REFUSED = "refused"  # the cost guard refused it before the provider was called
    SERVICE_ERROR = "service_error"  # the model service refused or failed the call
    NO_QUERY = "no_query"  # no city, or nothing it shows is a public setting: not searched
    NO_WINDOW = "no_window"  # no window would carry its line: not searched
    SAME_QUERY = "same_query"  # a bigger part was searched for the same words: not searched
    OVER_CAP = "over_cap"  # MAX_PART_SEARCHES bigger parts were searched: not searched


class PartSearch(BaseModel):
    """One story part off the topic, what it was searched for, and what became of it."""

    model_config = ConfigDict(extra="forbid")
    part_id: str = Field(min_length=1, max_length=24)
    query: str | None = Field(default=None, max_length=200, exclude_if=lambda value: value is None)
    outcome: PartSearchOutcome
    facts: int = Field(default=0, ge=0, le=MAX_PART_FACTS, exclude_if=lambda value: not value)


class DroppedLine(BaseModel):
    """A line the writer wrote that a server check refused when no round was left to correct it:
    dropped alone, never placed, and never costing the other lines. ``failure`` names the check's
    kind, for the creator in her language; ``reason`` is its English text, for logs and support."""

    model_config = ConfigDict(extra="forbid")
    level: Literal["hook", "line"]
    # The part off the topic it would have played over; omitted over the topic.
    part_id: str | None = Field(default=None, max_length=24, exclude_if=lambda value: value is None)
    heading: str = Field(default="", max_length=40, exclude_if=lambda value: not value)
    text: str = Field(min_length=1, max_length=180)
    failure: ResearchFailure
    reason: str = Field(min_length=1, max_length=500)


class PreparedResearch(BaseModel):
    """Research done before approval and pinned to it (KRI-881).

    Server-owned: written by the planning step from provider-owned grounding, carried in
    the approved brief binding (so its digest covers it) and replayed by the render,
    which never searches or writes it again. ``failed`` carries the precise reason the
    creator was told before approval; it is never pinned to an approval.
    """

    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    status: Literal["ready", "failed"]
    requirement_id: str = Field(min_length=1, max_length=24)
    topic: str = Field(min_length=3, max_length=500)
    request_quote: str = Field(min_length=4, max_length=400)
    basis_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    texts: list[PreparedResearchText] = Field(default_factory=list, max_length=MAX_PREPARED_TEXTS)
    retrieved_at: str = ""
    # One copy of the provider's search attribution for every explanation (F12).
    search_entry_html: str = Field(default="", max_length=100000)
    limitations: str = Field(default="", max_length=1000)
    reason: str = Field(default="", max_length=500)
    # Reviewed text layers (instead of footage explanations) for a word-sequence or translated
    # ask. Empty is omitted, so every earlier approved binding keeps its digest.
    layers: list[PreparedResearchLayer] = Field(
        default_factory=list, max_length=6, exclude_if=lambda value: not value
    )
    # KRI-1580: every fact the writer was given, not only the cited ones, so a review can audit
    # the wording. Written only for an informative text design; omitted otherwise.
    evidence_facts: list[ResearchFact] = Field(
        default_factory=list, max_length=MAX_EVIDENCE_FACTS, exclude_if=lambda value: not value
    )
    # CA-5: the creator kept none of the facts. Still pinned (``ready``, no texts), so the render
    # shows no sourced text and never researches again. Omitted when false.
    waived: bool = Field(default=False, exclude_if=lambda value: not value)
    # Why a ``failed`` result failed. Omitted when unset, so every earlier result keeps its digest.
    failure: ResearchFailure | None = Field(default=None, exclude_if=lambda value: value is None)
    # KRI-1859: each story part off the topic, its own search and what became of it. Omitted
    # when empty (switch off, or no such part), so every earlier result keeps its digest.
    part_searches: list[PartSearch] = Field(
        default_factory=list, max_length=12, exclude_if=lambda value: not value
    )
    # The lines dropped because no round was left to correct them. Kept on the cached result and
    # in logs only, never pinned to an approval (`research_preview._NOT_PINNED`): the previous
    # release's model forbids the field. Omitted when empty, so every earlier result keeps its
    # digest.
    dropped_lines: list[DroppedLine] = Field(
        default_factory=list, max_length=MAX_DROPPED_LINES, exclude_if=lambda value: not value
    )
