"""KRI-1893: a story part whose only window is blocked is not searched; a free one still is.

Two changes meet in one request. KRI-1859 (#2838) searches a story part off the research topic
only when the layout would give that part a window (`_chosen_part_searches`). KRI-1847 (#2836)
offers only windows placement would accept, so a window over text the creator keeps (her clip
label, in ``copy_constraints``) is no longer offered (`_free_windows`). Each is tested alone;
this drives both through the real entry point, ``run_researched_revision``, in one request: a
trip vlog whose match clip is the topic, and two parts off it, a Christmas market (A) whose only
window is covered by her own label, and a cathedral (B) whose window is free.

Failure modes (written before the test):

1. A part whose only window is blocked is searched anyway: a paid search for a line that can
   never be shown (silent cost and a longer wait).
2. The blocked part gets a line placed over her protected label.
3. Blocking one part stops the other parts from being searched or written.
4. Part A lands on ``no_window`` for another reason than the block (it has no query, or the
   layout never had a window over it), so the test proves nothing about the block.
5. The layout falls back to windows without parts, so every part reads ``no_window`` and B is
   not searched either.

Pass-by-construction guards: A carries a query of its own and its receipt says exactly
``no_window`` (4); A's window exists in the unfiltered layout and only the free layout drops it
(4); B's window reaches the writer tagged with B's ``part_id`` (5); B's query does reach the
search, so "A never searched" cannot pass because nothing was searched (1); searches run in a
thread pool, so every comparison is over sets and counts, never call order.

The search, the writer and the reviewer are stubs and the network is blocked: this proves what
is searched and where lines go, not live search or writing quality.
"""

from __future__ import annotations

import socket
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime

import pytest

from app.schemas.research import (
    PartSearch,
    PartSearchOutcome,
    ResearchEvidence,
    ResearchFact,
    ResearchSource,
)
from app.services import researched_text
from app.services.researched_text import (
    DesignedCopyOutput,
    ResearchRequest,
    ResearchReviewOutput,
    design_windows,
    run_researched_revision,
    with_story_parts,
)
from app.services.story_parts import StoryPart

DESIGN = "A2"
TOPIC = "Fenerbahçe away match at LASK in Linz"
QUOTE = "with details about the match"
UTTERANCE = f"Make a vlog of our day in Austria {QUOTE}"
MATCH, MARKET, CATHEDRAL = "p-match", "p-market", "p-cathedral"
# Her own label over the market clip: text the creator keeps, so no line may cover it.
LABEL_ID = "clip-label-cut-market"
# The market clip's span, which the label sits inside, and the cathedral's.
MARKET_SPAN = (8.0, 14.0)
CATHEDRAL_SPAN = (14.0, 20.0)
_DAY = datetime(2026, 12, 6, 10, tzinfo=UTC)


def _source(slug: str) -> list[ResearchSource]:
    return [ResearchSource(title=slug, url=f"https://www.{slug}.example.org/")]


TOPIC_FACTS = [
    ResearchFact(
        id="fact-0",
        text="LASK play their home matches at the Raiffeisen Arena in Linz.",
        sources=_source("lask"),
    )
]
PART_FACTS = {
    # A's answer exists so that a search for A, if it happened, would find something and show.
    MARKET: [
        ResearchFact(
            id="fact-0",
            text="The Salzburg Christkindlmarkt fills the square below the fortress.",
            sources=_source("christkindlmarkt"),
        )
    ],
    CATHEDRAL: [
        ResearchFact(
            id="fact-0",
            text="The New Cathedral in Linz is the largest church in Austria by capacity.",
            sources=_source("dioezese-linz"),
        )
    ],
}


def _slot(media_id: str, start: float, end: float, seen: str) -> dict:
    return {
        "media_id": media_id,
        "output_start_s": start,
        "output_end_s": end,
        "seen": {"text": seen},
        "visible_text": "",
    }


def _part(part_id: str, media_id: str, city: str, place: str) -> StoryPart:
    return StoryPart(
        part_id=part_id,
        media_ids=[media_id],
        start_at=_DAY,
        place=place,
        basis="place_change",
        city=city,
    )


def _request_snapshot() -> dict:
    """The draft: the match (the topic), then the market under her label, then the cathedral,
    with its story parts and their queries as the real ``with_story_parts`` writes them."""
    snapshot = {
        "slots": [
            _slot("match", 0.0, 8.0, "Fans in the stands at the LASK match"),
            _slot("market", *MARKET_SPAN, "Christmas market stalls with mulled wine"),
            _slot("cathedral", *CATHEDRAL_SPAN, "Cathedral towers above the rooftops"),
        ],
        "text_bars": [
            {"id": LABEL_ID, "text": "Christkindlmarkt with Mum", "start_s": 8.5, "end_s": 13.5}
        ],
        "copy_constraints": {LABEL_ID: "Christkindlmarkt with Mum"},
    }
    parts = [
        _part(MATCH, "match", "Linz", "Raiffeisen Arena, Linz, Austria"),
        _part(MARKET, "market", "Salzburg", "Altstadt, Salzburg, Austria"),
        _part(CATHEDRAL, "cathedral", "Linz", "Domviertel, Linz, Austria"),
    ]
    return with_story_parts(snapshot, parts, TOPIC, UTTERANCE)


def _over(window: dict, span: tuple[float, float]) -> bool:
    return window["start_s"] < span[1] and window["end_s"] > span[0]


def _off_topic_parts(windows: Iterable[dict]) -> set[str]:
    return {
        window["part"]["part_id"]
        for window in windows
        if window.get("part") and not window["part"]["topic_relevant"]
    }


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*_a, **_k):
        raise RuntimeError("network access is blocked in this test")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def test_part_with_only_a_blocked_window_is_not_searched_while_a_free_part_is(
    monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    monkeypatch.setattr("app.config.settings.story_parts_text_enabled", True)
    monkeypatch.setattr("app.config.settings.story_part_research_enabled", True)
    snapshot = _request_snapshot()

    rows = {row["part_id"]: row for row in snapshot.get("story_parts") or []}
    assert set(rows) == {MATCH, MARKET, CATHEDRAL}, "the draft must carry its story parts"
    assert rows[MATCH]["topic_relevant"]
    assert not rows[MARKET]["topic_relevant"] and not rows[CATHEDRAL]["topic_relevant"]
    market_query, cathedral_query = rows[MARKET].get("query"), rows[CATHEDRAL].get("query")
    # Guard (4): A has a query of its own, so ``no_window`` cannot stand in for ``no_query``.
    assert market_query and cathedral_query and market_query != cathedral_query

    # Guard (4): the layout as if both parts were found has a window over A (so ``no_window``
    # cannot mean the layout never had one); the free layout is checked after the run.
    trial = {
        **snapshot,
        "story_parts": [
            {**row, "researched": True} if not row["topic_relevant"] else row
            for row in snapshot["story_parts"]
        ],
    }
    every = design_windows(trial, DESIGN, only_free=False)
    free = design_windows(trial, DESIGN)
    assert MARKET in _off_topic_parts(w for w in every if _over(w, MARKET_SPAN))
    # Her keeping the label is what blocks it: the same label, not kept, is replaceable text.
    unkept = design_windows({**trial, "copy_constraints": {}}, DESIGN)
    assert MARKET in _off_topic_parts(w for w in unkept if _over(w, MARKET_SPAN))

    searched: list[str] = []
    offered: list[list[dict]] = []

    def search(_self, request, ctx=None):
        searched.append(request.topic)
        if request.topic == TOPIC:
            facts = TOPIC_FACTS
        else:
            part_id = next(pid for pid, row in rows.items() if row.get("query") == request.topic)
            facts = PART_FACTS[part_id]
        return ResearchEvidence(
            facts=facts, retrieved_at="2026-12-06T10:00:00Z", search_entry_html=""
        )

    def write(_self, copy_input, ctx=None):
        """One heading and detail per window offered, from that window's own facts."""
        windows = copy_input.snapshot["research_windows"]
        offered.append(windows)
        facts = list(copy_input.evidence.facts)
        captions = []
        for window in windows[: copy_input.snapshot["max_captions"]]:
            part = window.get("part") or {}
            owner = None if part.get("topic_relevant", True) else part["part_id"]
            fact = next(fact for fact in facts if fact.part_id == owner)
            heading, text = (
                ("LASK at home", "The club plays its home games in Linz")
                if owner is None
                else ("Here and now", "A sourced line about this stop of the day")
            )
            captions.append(
                {
                    "window_id": window["id"],
                    "heading": heading,
                    "text": text,
                    "evidence_ids": [fact.id],
                    "visual_quote": window["seen"][0]["text"][:20],
                }
            )
        hook = {"text": "Fenerbahçe away at LASK", "evidence_ids": [TOPIC_FACTS[0].id]}
        return DesignedCopyOutput.model_validate({"hook": hook, "captions": captions})

    def approve(_self, review_input, ctx=None):
        return ResearchReviewOutput(approved=True, reason="ok")

    monkeypatch.setattr(researched_text.GroundedResearchAgent, "run", search)
    monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", write)
    monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", approve)

    part_searches: list[PartSearch] = []
    failure: Exception | None = None
    out = None
    try:
        out = run_researched_revision(
            ResearchRequest(topic=TOPIC, request_quote=QUOTE),
            utterance=UTTERANCE,
            snapshot=snapshot,
            text_design=DESIGN,
            asked_on=_DAY.date(),
            part_searches=part_searches,
        )
    except researched_text.ResearchUnavailable as exc:
        failure = exc  # what was searched is the finding; the failure is asserted after it

    # (1, 3) What reached the search: the topic and B, once each, and never A.
    calls = Counter(searched)
    assert market_query not in calls, f"the blocked part was searched: {dict(calls)}"
    assert calls[cathedral_query] == 1, f"the free part was not searched once: {dict(calls)}"
    assert calls[TOPIC] == 1, f"the topic search did not run once: {dict(calls)}"
    assert set(calls) == {TOPIC, cathedral_query}

    # (4, 5) The receipts: A not searched for want of a free window, B found.
    receipts = {receipt.part_id: receipt for receipt in part_searches}
    assert set(receipts) == {MARKET, CATHEDRAL}
    assert receipts[MARKET].outcome == PartSearchOutcome.NO_WINDOW
    assert receipts[MARKET].query == market_query and receipts[MARKET].facts == 0
    assert receipts[CATHEDRAL].outcome == PartSearchOutcome.FOUND
    assert receipts[CATHEDRAL].query == cathedral_query
    assert receipts[CATHEDRAL].facts == len(PART_FACTS[CATHEDRAL])

    assert failure is None, f"the revision failed: {failure}"
    assert out is not None

    # (5) The writer was offered B's window, tagged with B's part, and never one over A.
    assert offered, "the writer was never asked"
    assert {_part for windows in offered for _part in _off_topic_parts(windows)} == {CATHEDRAL}
    assert not [w for windows in offered for w in windows if _over(w, MARKET_SPAN)]

    # (2, 3) What was placed: B's line over the cathedral from B's own facts, nothing over A,
    # and her label kept.
    added = [op for op in out.ops if op["op"] == "add_text"]
    over_market = [op for op in added if _over(op, MARKET_SPAN)]
    assert not over_market, f"a line was placed over her protected label: {over_market}"
    owners = [{fact.get("part_id") for fact in op["research"]["facts"]} for op in added]
    assert all(MARKET not in owner for owner in owners)
    label_index = next(i for i, bar in enumerate(snapshot["text_bars"]) if bar["id"] == LABEL_ID)
    assert label_index not in {op["bar_index"] for op in out.ops if op["op"] == "remove_text"}
    cathedral_lines = [op for op, owner in zip(added, owners, strict=True) if owner == {CATHEDRAL}]
    assert cathedral_lines, f"no line from the cathedral's facts was placed: {added}"
    assert all(
        CATHEDRAL_SPAN[0] <= op["start_s"] and op["end_s"] <= CATHEDRAL_SPAN[1]
        for op in cathedral_lines
    )
    assert {fact["text"] for op in cathedral_lines for fact in op["research"]["facts"]} == {
        fact.text for fact in PART_FACTS[CATHEDRAL]
    }

    # Guard (4), last so a break reports what it changes first: her kept label takes A's window
    # out of the free layout, and B's window stays in it.
    assert not [w for w in free if _over(w, MARKET_SPAN)]
    assert CATHEDRAL in _off_topic_parts(w for w in free if _over(w, CATHEDRAL_SPAN))
