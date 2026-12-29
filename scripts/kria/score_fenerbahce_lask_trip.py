#!/usr/bin/env python3
"""Scorecard for prod thread b44103a6 (2026-12-15): a day trip played out of order.

An away-match day: 10 photos (a Salzburg Christmas market in the morning, the stadium at night,
one more the next evening) and 6 videos (Linz streets before the match, the stands during it).
The creator said nothing about the order. The phone montage played the clips in upload order with
the photos spread evenly between them, so the market sat between the goals. Every item had its
capture time, and most a geocoded place. The clip-order card listed the 6 videos only.

This runs the REAL planner boundary on the recorded, scrubbed job: `story_parts.ledger_base` (what
the card and the ledger start from), `clip_order_card.build_card`, `build_render_contract`, and the
worker's own montage plan (`_plan_phone_unified_montage` over `_unified_montage_clips` and
`unified_visual`). No model call. Offline: a socket guard fails any network attempt.

    cd src/apps/api && .venv/bin/python ../../../scripts/kria/score_fenerbahce_lask_trip.py
    make kria-replay FIXTURE=fenerbahce-lask-trip

The answer key is the capture times and places of the originals (``ANSWER_PARTS``), written by
hand from the fixture, never the planner's output.

Checks (VERIFIED / NOT VERIFIED):

1. parts_follow_the_day: the story parts are Salzburg (morning photos), Linz city (the videos
   before the match), the stadium (photos and videos at night), then the next evening's photo.
2. montage_plays_the_parts: the worker's plan orders by ``story_parts``, every played item in
   filming order, photos inside their parts (none spread by count).
3. card_lists_every_item: the card over everything lists all 16 items, 10 of them photos, each
   with its part's name; over the draft's selection (14 items) it lists exactly the order the
   montage plays.
4. nothing_pinned: the render contract pins no order for this draft, so the KRI-503 verifier holds
   the render to nothing the plan does not do.
5. switch_off_replays_prod: with ``STORY_PARTS_ORDER_ENABLED=false`` the plan is the recorded prod
   plan, id for id (upload order, photos spread).
6. creator_order_wins: an order ask ("the order I added them") keeps upload order, and a carried
   ledger order that moves the next-day photo first plays it first.
7. checker_rejects_prod_order: negative control, the recorded prod order fails check 2's test.

Text follows the part (KRI-1816 PR 2). Prod also laid the researched match facts (8 sourced rows,
design B1) evenly over the whole video: goal lines over the Salzburg market photos and the Linz
streets before kickoff. Checks 8 to 14 run the REAL pre-approval research step
(`research_preview.prepare` -> `creation_model_snapshot` -> `with_story_parts` ->
`run_researched_revision` -> `designed_operations`) over the worker's plan, with the search
replaying the 10 recorded facts, a stub writer and an approving reviewer. A stub proves the
server's fence, not the model's obedience. Text designs and phone text styling are on, as the
recorded rows (design B1) show they were for this job. The preflight is stubbed with the
worker's own plan (the real one declines offline at its route gate), and the render's
`compose(candidate)` passing the plan's parts is not exercised here.

Failure modes, from the task's list:
a. No parts (the switch off, one part, a topic no part shows or every part shows) still changes
   the windows, the prompts or the ops.
b. A window that joins a Linz street clip to the first stadium photo is offered for a match line.
c. B1's "a line on every window" still covers the city, or the bare city clips are counted in
   the "No sourced line" note.
d. A short stadium clip at a part's edge is left bare, though its neighbours are on the topic.
e. Over the row budget, two match runs are joined across a city clip.
f. The hook over the morning market gives the score away.
g. The writer names a window that is not offered (a city window) and it is placed.
h. A place word decides: the topic says "Linz", the city walk's place and the stadium's.
i. The word-by-word or translated layers path never hears about the parts.
j. Nothing left to offer after the parts (all the match footage under the hook): a crash or no
   text, instead of the windows as before.
k. An approved row whose clips moved replays anyway (unchanged: the pinned replay checks each
   row's clips, `pinned_research_operations`).
l. The legacy explanation path (no text design) still offers windows over the city.
m. Research with zero facts, or text bars on the clips: unchanged (the search's own refusal; text
   bars only add candidate windows, which the same filter reads). Not exercised here.

8. facts_follow_the_parts (b, c, d, h): every line sits over the stadium or the next evening's
   photo (``MATCH_ITEMS``, from the answer key), every one of those clips carries a line, and the
   note counts no bare clip.
9. hook_names_the_occasion (f): with ``CREATOR_WORDS_TEXT_ENABLED`` on, the writer is
   asked no hook over the market, a part off the topic, and no row is placed over it. With it
   off, the hook is tagged with the market part; a hook with the score is sent back once with the
   reason, and the corrected hook carries no score. With no correction round left, such a hook
   still renders, as it did before the parts.
10. writer_cannot_reach_pre_match (g): an answer for the five windows the guide had before the
    parts is refused ("no valid output window").
11. layers_told_the_parts (i): the layers writer's slots carry their parts, on the topic exactly
    for ``MATCH_ITEMS``, and its prompt puts an unplaced layer over those slots.
12. legacy_windows_follow_the_parts (l): with text designs off, every window offered to the
    legacy explanation writer sits over ``MATCH_ITEMS``.
13. nothing_narrows_without_a_split (a): with ``STORY_PARTS_TEXT_ENABLED=false`` the writer is
    offered the windows over the whole video, untagged; one part, or a topic no part shows,
    leaves the snapshot as it was. (j, nothing left to offer, is not exercised.)
14. checker_rejects_prod_rows: negative control, the recorded prod rows fail check 8's test.

The story question (PR 3 of KRI-1816), replayed through the real choice gate (``resolve_choices``
over the capability ``story_context_ask.capability_fields`` gives it) on the turn prod asked the
text look instead (her request and "December 9 2026", from a build that names ``storyContext``):

15. story_question_once: it is asked, with at most 3 rows (Salzburg, Linz city, the stadium; the
   stray next-day photo is left out), and never again: not on the answer turn, not on the turn
   after, not by the approval backstop, and not after a "you decide".
16. story_question_needs_a_thin_request: not asked when her words name the parts, nor of a build
   without the card; naming one part leaves only the others as rows. Not asked after a draft, for
   a talking video, over one part, with a per-clip text literal, at minimum protocol 999, or with
   STORY_PARTS_ORDER_ENABLED off.
17. story_answer_is_context: her answer records as a valid ``choice_answers`` row, adds nothing
   to the brief (its tap is never read as a request), puts ``creator`` facts on each part's
   media for the Main Creator, and names the worker's parts (``StoryPart.creator_label``), the
   Salzburg part too, though two of its photos are not played. The plan plays the same order, by
   the same basis, with the same clip labels (her words never replace a place label).
18. checker_sees_a_label_leak: negative control, the same answer put on the clips as facts
   changes the clip labels, and check 17's comparison catches it.

The date the planner asked for (prod thread 88edb12f, 2026-12-18, the same away match): "Last week
I went to fenerbahce away against lask in champions league. Add details from the match and create
a vlog." named the teams, the competition and the week, and the planner asked "What was the match
date?". The Main Creator rule no longer asks (its prompt is checked by the eval fixture
``main_creator/kri_event_research_last_week_no_date_question.json``); here the REAL pre-approval
research step (`research_preview.prepare` -> `run_researched_revision` -> `dated`) runs over the
worker's plan with her wording, a brief whose topic keeps "last week", the day she asked, and the
search stubbed to record what it was sent. The answer key is the match day the recorded search
found (``MATCH_DAY``, its first fact), not the resolver's output.

19. search_reads_last_week: the search is told today (2026-12-18) and a window that holds the match
    day, both in its prompt, and the topic the story parts read is unchanged.
20. words_date_it_without_footage: with no capture dates (reused library media), her words alone
    give a window that holds the match day, and the prompt says which words.
21. footage_dates_a_typo: the earlier thread's "Last eeek" gives no window from words; the story
    parts' capture dates date the search instead.
22. a_later_turn_keeps_the_footage_date: the same thread planned again on 2026-12-30, when "last
    week" alone points at 20-30 December: the footage's capture dates still date the search.
22b. a_later_turn_reads_last_week_on_its_day (KRI-1860): the same, with media that lost its capture
    time (KRI-1853) and one more edit sent on 2026-12-30: "last week" is read on 2026-12-18, the day
    its message was sent, so the window holds the match day; the search is still told 2026-12-30.
    Control: the joined request read on the later day misses the match.
22c. one_day_threads_search_and_key_as_before (KRI-1860): messages all sent on the day asked give
    the same search and the basis computed before message days (``TRIP_BASIS``); a payload queued
    before them loads as it did; days that spell another request are refused.
23. basis_reads_the_day_asked: research done for one day is never served for another, and the draft
    commit (from the persisted terms) and the background task (from the payload) recompute the
    same basis.
24. checker_rejects_a_wrong_week: negative control, "Yesterday" with no capture dates gives a window
    without the match day, and check 19's test rejects it.

Sourced text for the parts before the match (KRI-1857, from KRI-1839). The switch
(``STORY_PART_RESEARCH_ENABLED``) is off by default, so checks 8 to 14 run as before; checks 25
to 35 turn it on. Checks 25 to 35 answer a part's search from
the fixture's ``part_searches``: hand-written stand-ins, one claim per line from the public page
each cites, never a recorded provider answer. The stub writer puts the part's first fact over a
part's window, so these prove the server's fence and plumbing, not what a model would write.

Failure modes, from the task's list:
n. A part's facts land on another part's window, or the match facts on the market.
o. A window joins clips of two parts, or of a searched part and a bare one.
p. A part search that finds nothing, is refused by the cost guard, or has no topic fails the
   topic's research, or still moves a byte of the prompts or the output.
q. A part's search finds the result ("2-2") and the score lands over the morning.
r. Her words for a part (Turkish, or with an @) are dropped, or become an unsafe search topic.
s. A part with neither her words nor a place is searched from what a model saw in the clips.
t. A line over a part, rejected by the reviewer, costs her the match lines.
u. A cached result researched for the parts' old topics stays current after she names them.
v. Dropping the market fact on the card keeps it, or keeping it loses its own source.
w. An approved market row replays after its photos moved.
x. The hook over the market, off the topic, still gives the score away (check 9, unchanged).
y. Conflicting facts between parts: not exercised (each window takes one part's facts only, so
   a part's fact never sits beside the topic's in one line).
z. Over the rows a design holds, a part searched on its own gets no window, or the match none
   (KRI-1859: a part is searched only where its line can go, so it keeps one window).
aa. An A design or the legacy writer places a part's fact off its part.
bb. Two parts asking the same words are searched twice (one ledger key, paid twice).

25. trip_parts_get_their_own_facts (n, o, q): the market and the city walk are searched for
    what they show, their city and month beside the topic (KRI-1859); the Salzburg window's
    line cites only
    the Salzburg facts (salzburg.info), the city's only Linz's, the match lines sit exactly over
    ``MATCH_ITEMS``; no window mixes parts, no part fact carries a score, the writer is told
    which facts a part's window takes, and the preview lists each row's own sources.
26. her_words_lead_the_search (r, s): her words for a part lead its search only when she typed
    them in this request (KRI-1859: an earlier turn's story answer alone does not); a Turkish
    label is searched as she wrote it, a label with an @ falls back to the place, and a part
    with no label and no city is never searched.
27. a_part_search_finding_nothing_stays_bare (p): Salzburg's search finds nothing; the market is
    neither offered nor written, Linz and the match keep their lines, the research is ready.
28. wrong_part_facts_never_placed (n): match lines written over the market and the city are sent
    back once with the reason; with no correction round left they are dropped, never placed, and
    the match lines stay.
29. a_rejected_part_line_keeps_the_topic (t): the reviewer rejects the lines over the parts
    twice; the match lines alone are reviewed again and render, with no "No sourced line" note.
    The reviewer is told a part's facts over its part are context.
30. part_research_inert_without_facts (p, s): every part search empty, the cost guard refusing
    them, and parts with no words and no city each give the switch-off output and prompts,
    byte for byte but for the receipt of each part's search (``STORY_PART_RESEARCH_ENABLED=
    false`` searches the topic only).
31. part_topics_in_the_basis (u): the analysis basis names each part's search topic; her
    words typed for a part change the digest; with the switch off the basis is the one before
    KRI-1857.
32. kept_sources_follow_the_part (v, w): the hook over Salzburg and the market line are the
    market's facts on the card; dropping them keeps the others, keeping them alone keeps their
    salzburg.info source, the approved rows replay at render, and a moved market photo refuses
    its row.
33. parts_keep_a_window_beside_the_match (z): with 2 to 5 rows held the match always keeps a
    window, each part searched on its own keeps one while there is room for it, and with room
    the match's windows are the switch-off run's.
34. every_design_keeps_part_facts_on_their_part (aa): A2 and the legacy writer, with the part
    answers, place each part's fact only over its part and the match facts only over the match.
    Legacy offers no Linz window (its clips are too short alone, and longer windows join the
    stadium), so only the market gets a part row there.
35. one_search_per_topic (bb): two parts asking the same words: only the bigger is searched,
    and the other's receipt says why.

Exits 1 unless every check is VERIFIED.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import dataclasses
import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
FIXTURE = (
    API / "tests" / "fixtures" / "kria_replay" / "fenerbahce-lask-trip" / "fixture.json"
)

_SAFE_ENV = {
    "STORAGE_BUCKET": "offline-scorecard",
    "STORAGE_PROVIDER": "gcs",
    "DATABASE_URL": "postgresql://localhost:5432/offline",
    "REDIS_URL": "redis://localhost:6379",
    "OPENAI_API_KEY": "offline",
    "GEMINI_API_KEY": "offline-scorecard",
    "TOKEN_ENCRYPTION_KEY": "offline",
    "INTERNAL_API_KEY": "offline",
    "ALLOWED_ORIGINS": '["http://localhost:3000"]',
}

# The day as the originals were filmed: (part, the items in it by name). Hand-written from the
# fixture's capture times and places; the scorecard compares the planner against it.
ANSWER_PARTS = [
    (
        "Altstadt, Salzburgo",
        {
            "b56dbc19",
            "ee60dcf5",
            "6e35cb57",
            "f18e5e8e",
            "93c66898",
            "71070337",
            "ed19e9e6",
        },
    ),
    ("Innere Stadt, Linz", {"E9A8FC8B", "66174A33", "767481F5"}),
    ("Froschberg, Linz", {"cfeb1931", "67F3EF5C", "4A3BB6F0", "5d09e9f9", "22110F68"}),
    (None, {"c249115f"}),
]
# What the match facts may sit over: the stadium at night and the next evening's photo of the
# stands. Everything before is the day before the match.
MATCH_ITEMS = ANSWER_PARTS[2][1] | ANSWER_PARTS[3][1]
PRE_MATCH_ITEMS = ANSWER_PARTS[0][1] | ANSWER_PARTS[1][1]
_FACT_LEVELS = {"line", "heading", "detail"}
# The recorded goal lines, in match order (fact-4 to fact-8).
_GOAL_LINES = [
    ("Mattéo Guendouzi scored first.", "fact-4"),
    ("Adeniran equalised.", "fact-5"),
    ("Mason Greenwood restored our lead.", "fact-6"),
    ("Christoph Lang equalised.", "fact-7"),
    ("The match ended 2–2.", "fact-8"),
]


class OfflineViolation(RuntimeError):
    pass


def _bootstrap() -> None:
    for key, value in _SAFE_ENV.items():
        os.environ[key] = value
    if str(API) not in sys.path:
        sys.path.insert(0, str(API))

    def _blocked(*_args: Any, **_kwargs: Any):  # noqa: ANN202
        raise OfflineViolation("network access is blocked in the offline scorecard")

    socket.socket.connect = _blocked  # type: ignore[method-assign]
    socket.create_connection = _blocked  # type: ignore[assignment]


@contextlib.contextmanager
def _prod_settings():  # noqa: ANN202
    import pytest

    from tests._prod_profile import apply_prod_profile

    with pytest.MonkeyPatch.context() as monkeypatch:
        apply_prod_profile(monkeypatch)
        yield monkeypatch


def name(media_id: str) -> str:
    """A short, stable name: a clip's device-id tail, a photo's first uuid block."""
    text = str(media_id).removeprefix("asset-").removeprefix("visual-")
    if text.startswith("analysis-proxy-ios-"):
        return text.rsplit("-", 1)[-1].split(".")[0][-8:]
    return text[:8]


def _visual_rows(fixture: dict, strategy: dict, brief: Any) -> list[SimpleNamespace]:
    """The Visuals the worker loads for this draft (``_load_unified_montage_visuals``)."""
    import uuid

    from app.kria.turn_visuals import turn_visuals

    kept = turn_visuals(
        ((row["media_id"], row["kind"]) for row in fixture["visuals"]),
        strategy=strategy,
        brief=brief,
    )
    return [
        SimpleNamespace(
            id=uuid.UUID(row["media_id"].removeprefix("asset-")),
            kind=row["kind"],
            gcs_path=f"users/u/plan/i/pool/{row['media_id'][6:]}.jpg",
            gcs_generation="1",
            duration_s=None,
            analysis=row.get("analysis") or {},
            aspect=3 / 4,
            source_filename=row["source_filename"],
            user_context="",
            content_hash=None,
            capture=row.get("capture"),
        )
        for row in fixture["visuals"]
        if row["media_id"] in kept
    ]


def _plan(
    fixture: dict,
    *,
    brief: Any = None,
    carried: list[str] | None = None,
    strategy: dict | None = None,
) -> Any:
    """The worker's own plan of the approved job (``_run_phone_unified_montage_job``)."""
    from app.kria.brief import CreativeBrief
    from app.pipeline.unified_montage import brief_view
    from app.services.clip_order_ledger import ordered_by_ids
    from app.tasks.generative_build import (
        _plan_phone_unified_montage,
        _unified_montage_clips,
        story_default_for,
        unified_visual,
    )

    brief = brief or CreativeBrief.model_validate(fixture["brief"])
    strategy = copy.deepcopy(strategy or fixture["creator_strategy"])
    by_path = {row["gcs_path"]: row for row in fixture["clip_assignments"]}
    paths = list(fixture["clip_paths"])
    if carried:
        # The worker sorts the clips by the carried ledger order first (`_ledger_ordered_paths`).
        paths = ordered_by_ids(
            paths, carried, key=lambda path: by_path[path]["media_id"]
        )
    bindings = {
        row["gcs_path"]: SimpleNamespace(
            media_id=row["media_id"],
            proxy_path=row["gcs_path"],
            generation="1",
            original=SimpleNamespace(**row["original"]),
        )
        for row in fixture["clip_assignments"]
    }
    clips = _unified_montage_clips(
        paths, [copy.deepcopy(by_path[path]) for path in paths], bindings, facts_on=True
    )
    plan = _plan_phone_unified_montage(
        clips,
        brief_view(brief),
        strategy=strategy,
        visuals=[unified_visual(row) for row in _visual_rows(fixture, strategy, brief)],
        all_candidates={"creator_strategy": strategy},
        creator_duration_proven=False,
        approved_length_plan=None,
        contract=None,
        assignments=[by_path[path] for path in paths],
        carried_order=carried or (),
    )
    assert story_default_for(None, carried or ()) is (not carried and _story_on())
    return plan


def _story_on() -> bool:
    from app.services.story_parts import story_parts_order_on

    return story_parts_order_on()


def _played(plan: Any) -> list[str]:
    return [name(media_id) for media_id in plan.clip_ids]


def _filming_order(fixture: dict, names: list[str]) -> list[str]:
    """``names`` sorted by when each original was taken (the answer key's clock)."""
    times = {
        name(row["media_id"]): (row.get("capture") or {}).get("capture_time") or ""
        for row in [*fixture["clip_assignments"], *fixture["visuals"]]
    }
    return sorted(names, key=lambda item: times[item])


def _in_filming_order(fixture: dict, order: list[str]) -> bool:
    return order == _filming_order(fixture, order)


def _evidence(fixture: dict) -> Any:
    """The search answer prod's writer saw: the 10 recorded facts with their sources."""
    from app.schemas.research import ResearchEvidence

    recorded = fixture["recorded"]["research"]
    return ResearchEvidence.model_validate(
        {
            "facts": recorded["evidence_facts"],
            "retrieved_at": recorded["retrieved_at"],
            "search_entry_html": "",
        }
    )


def _first_seen(window: dict) -> str:
    """A quote of what the window shows, as the writer must give one (``visual_quote``)."""
    return next(
        (row["text"][:24] for row in window["seen"] if len(row.get("text", "")) >= 4),
        "",
    )


# What the stub writer puts over a part searched on its own, from that part's first fact its
# window shows (``fits``, KRI-1901): the Linz videos show a street, so Landstraße's.
_PART_LINES = {
    "p1": "Christkindlmarkt since 1974",
    "p2": "Landstraße, a shopping street",
}


def _own_fact(window: dict, first: dict, part_id: str) -> str:
    """The fact a writer following the prompt puts over ``window`` of a part searched on its
    own: the first its clips show (KRI-1901), else the part's first."""
    return (window.get("fits") or [first[part_id]])[0]


def _guide_writer(  # noqa: ANN202
    calls: list,
    *,
    hooks: tuple[tuple[str, str], ...] = (),
    windows=None,
    part_lines: bool = True,
):
    """A B1 writer: a hook, then one goal line for every window it is given (or ``windows``).

    ``hooks`` are its hooks, one per attempt (the last repeats); the default names the occasion.
    A window over a part searched on its own gets that part's line and first fact
    (``part_lines``); with ``part_lines=False`` it gets a goal line, the wrong facts.
    """
    from app.services.researched_text import DesignedCopyOutput

    def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        offered = copy_input.snapshot["research_windows"]
        ids = windows or [row["id"] for row in offered]
        by_id = {row["id"]: row for row in offered}
        text, fact = (hooks or (("Fenerbahçe away at LASK.", "fact-0"),))[
            min(len(calls), len(hooks or (None,))) - 1
        ]
        captions = []
        part_facts = {}
        for known in copy_input.evidence.facts:
            part_facts.setdefault(known.part_id, known.id)
        if not hooks:
            text, fact = _hook(copy_input, part_facts, (text, fact))
        for index, window_id in enumerate(ids):
            line, fact_id = _GOAL_LINES[index % len(_GOAL_LINES)]
            part = (by_id.get(window_id) or {}).get("part") or {}
            if part_lines and part and not part["topic_relevant"]:
                line, fact_id = (
                    _PART_LINES[part["part_id"]],
                    _own_fact(by_id[window_id], part_facts, part["part_id"]),
                )
            quote = _first_seen(by_id[window_id]) if window_id in by_id else "stadium"
            captions.append(
                {
                    "heading": "",
                    "text": line,
                    "window_id": window_id,
                    "evidence_ids": [fact_id],
                    "visual_quote": quote,
                    "scope": "context",
                }
            )
        return DesignedCopyOutput.model_validate(
            {
                "hook": {"text": text, "evidence_ids": [fact]},
                "captions": captions,
                "limitations": "",
                "unmet_requests": [],
            }
        )

    return write


def _hook(copy_input: Any, own: dict, occasion: tuple[str, str]) -> tuple[str, str]:
    """The hook a writer following the prompt writes: over a part searched on its own, that
    part's own opening line from a fact every opening clip shows (``fits``, KRI-1901); else
    the occasion."""
    if fits := (copy_input.snapshot.get("hook_window") or {}).get("fits"):
        return "Salzburg before kick-off.", fits[0]
    return occasion


def _topic(fixture: dict) -> str:
    return fixture["brief"]["requirements"][0]["facts"]["research"]["topic"]


def _no_part_facts(topic: str) -> Any:
    from app.agents._runtime import TerminalSchemaError

    raise TerminalSchemaError(f"Search produced no usable cited evidence for {topic!r}")


def _fixture_parts(fixture: dict) -> Any:
    """A part's own search, answered from the fixture's hand-written stand-ins by the place in
    its topic ("Salzburgo" and her "Salzburg" alike); any other topic finds nothing."""
    from app.schemas.research import ResearchEvidence

    searches = fixture["part_searches"]

    def search(topic: str) -> Any:
        for place, facts in searches["answers"].items():
            if place in topic:
                return ResearchEvidence(
                    facts=facts,
                    retrieved_at=searches["retrieved_at"],
                    search_entry_html="",
                )
        return _no_part_facts(topic)

    return search


def _approve(*_a: Any, **_k: Any) -> Any:
    from app.services.researched_text import ResearchReviewOutput

    return ResearchReviewOutput(approved=True, reason="ok")


def _prepare(
    monkeypatch: Any,
    fixture: dict,
    plan: Any,
    writer: Any,
    *,
    brief: Any = None,
    creator_request: str | None = None,
    asked_on: str | None = None,
    dated_messages: tuple[tuple[str, str], ...] | None = None,
    parts: Any = _no_part_facts,
    searched: list | None = None,
    reviewer: Any = _approve,
) -> Any:
    """The pre-approval research for the approved job (`research_preview.prepare`), offline: the
    preflight returns the worker's own plan, the search the recorded facts, the reviewer approves.
    A story part's own search is answered by ``parts`` (topic -> evidence); by default it finds
    nothing, the parts stay bare and the run is the one before KRI-1857. ``searched`` collects
    every request the search was sent (the topic's and each part's).
    """
    from app.kria import research_preview
    from app.kria.brief import CreativeBrief
    from app.services import phone_montage_preflight, researched_text

    evidence = _evidence(fixture)
    brief = brief or CreativeBrief.model_validate(fixture["brief"])
    topic = research_preview.research_requirement(brief)[1].topic

    def search(_self: Any, request: Any, ctx: Any = None) -> Any:
        if searched is not None:
            searched.append(request)
        return evidence if request.topic == topic else parts(request.topic)

    monkeypatch.setattr(
        phone_montage_preflight, "preflight_montage_plan", lambda **_: (plan, {})
    )
    monkeypatch.setattr(researched_text.GroundedResearchAgent, "run", search)
    monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", writer)
    monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", reviewer)
    return research_preview.prepare(
        research_preview.ResearchInputs(
            creator_id="creator-1",
            thread_id="thread-1",
            item_id="item-1",
            edit_format="montage",
            brief=brief,
            strategy=fixture["creator_strategy"],
            media_snapshot={},
            creator_request=creator_request or fixture["creator_request"],
            asked_on=asked_on,
            dated_messages=dated_messages,
        ),
        visuals=[],
    )


def _fact_rows_over(rows: list[dict]) -> set[str]:
    """The items the fact rows (not the hook title) sit over, by name."""
    return {
        name(m)
        for row in rows
        if row["level"] in _FACT_LEVELS
        for m in row["media_ids"]
    }


def _rows(prepared: Any) -> list[dict]:
    return [
        {
            "text": text.text,
            "level": text.design.level if text.design else "line",
            "start_s": text.start_s,
            "end_s": text.end_s,
            "media_ids": list(text.media_ids),
        }
        for text in prepared.texts
    ]


def _offered(copy_input: Any) -> list[dict]:
    return [
        {
            "id": row["id"],
            "span": [row["start_s"], row["end_s"]],
            "items": [name(m) for m in row["media_ids"]],
            **({"part": row["part"]["part_id"]} if row.get("part") else {}),
        }
        for row in copy_input.snapshot["research_windows"]
    ]


def _model_snapshot(fixture: dict, plan: Any) -> dict:
    """What research reads of the plan (`creation_model_snapshot`, as `prepare` builds it)."""
    from app.kria.brief import CreativeBrief
    from app.pipeline.guided_story import compile_proposal_execution_plan
    from app.services.creation_text_composition import (
        _lanes,
        creation_model_snapshot,
        snapshot_copy_constraints,
    )

    execution = compile_proposal_execution_plan(plan.snapshot)
    texts, slots = _lanes(execution)
    return creation_model_snapshot(
        plan.snapshot,
        texts=texts,
        slots=slots,
        constraints=snapshot_copy_constraints(plan.snapshot, execution),
        text_requirements=CreativeBrief.model_validate(fixture["brief"]).live(),
        beat_windows=execution["beat_windows"],
    )


# Her words up to the turn prod asked the text look (seq 13): the request, then the date.
REQUEST = (
    "Last eeek went to fenerbahce away against lask in champions league. Add details from the "
    "match and create a vlog. Fast switch between images"
)
DATE_REPLY = "December 9 2026"
NAMED_REQUEST = (
    "Morning at the Christmas market in Salzburg, a walk around Linz, then Fenerbahce at the "
    "stadium. Create a vlog."
)
ONE_PART_REQUEST = "We spent the morning in Salzburg. Create a vlog of the trip."
# What she would type on the card, by the place each row names.
ANSWERS = {
    "Altstadt, Salzburgo": "Christmas market in Salzburg with Deniz",
    "Innere Stadt, Linz": "Walking to the stadium with the fans",
}


def _user(
    text: str,
    *,
    protocol: int | None = None,
    features: tuple[str, ...] = (),
    **more: Any,
):
    from app.services.choice_questions import CONTENT_KEY  # noqa: PLC0415

    payload: dict[str, Any] = {CONTENT_KEY: text, **more}
    if protocol is not None:
        payload["client_protocol"] = protocol
    if features:
        payload["client_features"] = list(features)
    return ("user", payload)


def _asked(question: dict) -> tuple[str, dict]:
    from app.services.choice_questions import EVENT_TYPE_KEY  # noqa: PLC0415

    return (
        "assistant",
        {"choice_question": question, EVENT_TYPE_KEY: "assistant_response"},
    )


def _gate(
    fixture: dict,
    brief: Any,
    events: list,
    request: str,
    *,
    strategy: dict | None = None,
    snapshot: dict | None = None,
) -> Any:
    """The choice gate's pass for one turn, with the capability the planner builds."""
    from app.kria.story_context_ask import capability_fields
    from app.services.choice_questions import (
        ChoiceCapability,
        answered_brief,
        resolve_choices,
    )

    snapshot = snapshot or _snapshot(fixture)
    protocol = next(
        (p.get("client_protocol") for role, p in reversed(events) if role == "user"),
        None,
    )
    capability = ChoiceCapability(
        creator_id="creator",
        client_protocol=protocol,
        creator_request=request,
        thread_id="thread",
        **capability_fields(events, snapshot, facts_on=True),
    )
    strategy = strategy or fixture["creator_strategy"]
    return resolve_choices(
        strategy, answered_brief(brief, strategy), snapshot, events, capability
    )


def _as_read(events: list) -> str:
    """Her request as the planner hands it to the gate: every user line through ``model_text``,
    so a story answer reads as its neutral line, never her words."""
    from app.services.choice_questions import CONTENT_KEY
    from app.services.song_order import model_text

    return "\n".join(
        model_text(p, p.get(CONTENT_KEY)) for role, p in events if role == "user"
    )


def _snapshot(fixture: dict) -> dict:
    return {
        "clip_assignments": fixture["clip_assignments"],
        "visuals": fixture["visuals"],
        "clip_paths": fixture["clip_paths"],
    }


def _kind(resolution: Any) -> str | None:
    return resolution.question.kind if resolution.question is not None else None


def _story_checks(fixture: dict, monkeypatch: Any) -> list[dict]:
    from app.agents._schemas.creator_agent import ChoiceAnswer
    from app.config import settings
    from app.kria.brief import CreativeBrief
    from app.kria.story_context_ask import (
        creator_labels,
        story_context_answer,
        with_creator_facts,
    )
    from app.services.choice_questions import (
        CONFLICT_STORY_CONTEXT,
        EVENT_TYPE_KEY,
        ChoiceCapability,
        answered_brief,
        answers_intro_look_card,
        build_choice_question,
        delegated_choice,
        open_conflicts,
    )
    from app.services.client_protocol import (
        STORY_CONTEXT_FEATURE,
        STORY_CONTEXT_PROTOCOL,
    )

    raw = copy.deepcopy(fixture["brief"])
    # The brief as it stood on that turn: the photo-placement answers (r6+) came after it.
    raw["requirements"] = raw["requirements"][:4]
    brief = CreativeBrief.model_validate(raw)
    card = {"protocol": STORY_CONTEXT_PROTOCOL, "features": (STORY_CONTEXT_FEATURE,)}
    request = f"{REQUEST}\n{DATE_REPLY}"
    opened = [_user(REQUEST, **card), _user(DATE_REPLY, **card)]
    checks: list[dict] = []

    first = _gate(fixture, brief, opened, request)
    question = (
        build_choice_question(first.question.candidate()) if first.question else {}
    )
    rows = question.get("rows") or []
    by_place = {row["placeholder"]: row for row in rows}
    told = {
        by_place[place]["key"]: words
        for place, words in ANSWERS.items()
        if place in by_place
    }
    answered = [
        *opened,
        _asked(question),
        _user(
            "\n".join(
                f"{by_place[p]['title']}: {w}"
                for p, w in ANSWERS.items()
                if p in by_place
            ),
            choice_selection={
                "question_id": question.get("question_id"),
                "option_key": "told",
                "rows": told,
            },
            **card,
        ),
    ]
    later = [*answered, _user("Make it faster", **card)]
    second = _gate(fixture, brief, answered, _as_read(answered))
    third = _gate(fixture, brief, later, _as_read(later))
    answer = story_context_answer(answered)
    chosen = {
        **fixture["creator_strategy"],
        "choice_answers": [answer] if answer else [],
    }
    backstop = open_conflicts(chosen, brief, _snapshot(fixture), ChoiceCapability())
    delegated = [
        *opened,
        _asked(question),
        _user(
            "you decide",
            choice_selection={
                "question_id": question.get("question_id"),
                "option_key": delegated_choice(question, "you decide"),
                "delegated": True,
            },
            **card,
        ),
    ]
    delegated_answer = story_context_answer(delegated)
    why = None
    if _kind(first) != CONFLICT_STORY_CONTEXT:
        why = f"the thin request was asked {_kind(first)!r} first"
    elif not 1 <= len(rows) <= 3 or set(by_place) != {
        "Altstadt, Salzburgo",
        "Innere Stadt, Linz",
        "Froschberg, Linz",
    }:
        why = f"rows are {[row['placeholder'] for row in rows]}"
    elif CONFLICT_STORY_CONTEXT in {_kind(second), _kind(third)}:
        why = "the story question was asked again"
    elif any(w in _as_read(later) for w in ANSWERS.values()):
        why = "her story words are in the request the gate reads"
    elif any(c.kind == CONFLICT_STORY_CONTEXT for c in backstop):
        why = "the approval backstop asks the story question"
    elif (
        delegated_answer is None
        or delegated_answer["option"] != "kria"
        or delegated_answer["source"] != "creator_delegated"
        or delegated_answer.get("detail")
        or _kind(_gate(fixture, brief, delegated, request)) == CONFLICT_STORY_CONTEXT
    ):
        why = "a delegation did not leave the parts as they were"
    checks.append(
        _check(
            "story_question_once",
            why,
            {
                "first": _kind(first),
                "rows": [f"{row['title']} · {row['detail']}" for row in rows],
                "second": _kind(second),
                "third": _kind(third),
            },
        )
    )

    named = _gate(fixture, brief, [_user(NAMED_REQUEST, **card)], NAMED_REQUEST)
    old_build = _gate(
        fixture,
        brief,
        [
            _user(
                REQUEST, protocol=STORY_CONTEXT_PROTOCOL - 1, features=card["features"]
            )
        ],
        REQUEST,
    )
    no_card = _gate(
        fixture, brief, [_user(REQUEST, protocol=STORY_CONTEXT_PROTOCOL)], REQUEST
    )
    one = _gate(fixture, brief, [_user(ONE_PART_REQUEST, **card)], ONE_PART_REQUEST)
    one_rows = (
        [
            row["placeholder"]
            for row in build_choice_question(one.question.candidate())["rows"]
        ]
        if _kind(one) == CONFLICT_STORY_CONTEXT
        else []
    )
    thin = [_user(REQUEST, **card)]
    after_draft = _gate(
        fixture,
        brief,
        [*thin, ("assistant", {EVENT_TYPE_KEY: "draft_applied"})],
        REQUEST,
    )
    talking = _gate(
        fixture,
        brief,
        thin,
        REQUEST,
        strategy={**fixture["creator_strategy"], "edit_format": "talking_head"},
    )
    salzburg_only = {
        **_snapshot(fixture),
        "clip_assignments": [],
        "visuals": [
            v
            for v in fixture["visuals"]
            if any(short in v["media_id"] for short in ANSWER_PARTS[0][1])
        ],
    }
    one_part = _gate(fixture, brief, thin, REQUEST, snapshot=salzburg_only)
    per_clip = CreativeBrief.model_validate(
        {
            **raw,
            "requirements": [
                *raw["requirements"],
                {
                    "id": "r98",
                    "kind": "text",
                    "facts": {},
                    "scope": "per_clip",
                    "status": "open",
                    "literal": "Day one",
                    "description": "Write Day one on each clip",
                },
            ],
        }
    )
    with_literal = _gate(fixture, per_clip, thin, REQUEST)
    with monkeypatch.context() as switch:
        switch.setattr(settings, "story_context_min_client_protocol", 999)
        killed = _gate(fixture, brief, thin, REQUEST)
    with monkeypatch.context() as switch:
        switch.setattr(settings, "story_parts_order_enabled", False)
        parts_off = _gate(fixture, brief, thin, REQUEST)
    silent = {
        "after_draft": _kind(after_draft),
        "talking": _kind(talking),
        "one_part": _kind(one_part),
        "per_clip_literal": _kind(with_literal),
        "min_protocol_999": _kind(killed),
        "story_parts_order_off": _kind(parts_off),
    }
    why = None
    if _kind(named) == CONFLICT_STORY_CONTEXT:
        why = "asked though her words name every part"
    elif CONFLICT_STORY_CONTEXT in {_kind(old_build), _kind(no_card)}:
        why = "asked of a build without the card"
    elif not one_rows or "Altstadt, Salzburgo" in one_rows:
        why = f"naming Salzburg left the rows {one_rows}"
    elif asked := [
        name for name, kind in silent.items() if kind == CONFLICT_STORY_CONTEXT
    ]:
        why = f"asked where it must not: {asked}"
    checks.append(
        _check(
            "story_question_needs_a_thin_request",
            why,
            {
                "named": _kind(named),
                "old_build": _kind(old_build),
                "no_feature": _kind(no_card),
                "one_named_rows": one_rows,
                **silent,
            },
        )
    )

    labels = creator_labels([answer] if answer else [])
    media_context = with_creator_facts(
        [{"media_id": row["media_id"]} for row in fixture["visuals"]], labels
    )
    salzburg = by_place.get("Altstadt, Salzburgo", {}).get("media_ids") or []
    faced = {
        entry["media_id"]
        for entry in media_context
        if any(f.get("kind") == "creator" for f in entry.get("facts") or [])
    }
    labelled_brief = copy.deepcopy(fixture["brief"])
    labelled_brief["requirements"].append(
        {
            "id": "r97",
            "kind": "text",
            "facts": {},
            "scope": "per_clip",
            "status": "open",
            "literal": None,
            "description": "Show where each clip was filmed.",
        }
    )
    label_brief = CreativeBrief.model_validate(labelled_brief)
    plain = _plan(fixture, brief=label_brief)
    told_plan = _plan(fixture, brief=label_brief, strategy=chosen)
    part_names = {
        part.label: part.creator_label
        for part in told_plan.story_parts
        if part.creator_label
    }
    played_salzburg = [m for m in salzburg if name(m) in set(_played(told_plan))]
    why = None
    try:
        ChoiceAnswer.model_validate(answer)
    except Exception as exc:  # noqa: BLE001 - the verdict names it
        why = f"the answer is not a valid choice answer: {exc}"
    if why is None and answered_brief(brief, chosen).requirements != brief.requirements:
        why = "the answer changed the brief"
    elif why is None and not answers_intro_look_card(answered):
        why = "the answer tap would be read as a request"
    elif why is None and faced != set(salzburg):
        why = "the Main Creator does not get her words on the Salzburg photos"
    elif why is None and part_names != {
        "Christmas market in Salzburg with Deniz": "Christmas market in Salzburg with Deniz",
        "Walking to the stadium with the fans": "Walking to the stadium with the fans",
    }:
        why = f"the worker's parts are named {part_names}"
    elif why is None and not 0 < len(played_salzburg) < len(salzburg):
        why = "the played Salzburg photos do not exercise the match by membership"
    elif why is None and (
        told_plan.ordering_basis != "story_parts"
        or told_plan.clip_ids != plain.clip_ids
        or told_plan.record() != plain.record()
    ):
        why = "the answer changed what the plan plays or labels"
    checks.append(
        _check(
            "story_answer_is_context",
            why,
            {
                "answer": answer,
                "parts": [(part.label, part.basis) for part in told_plan.story_parts],
                "salzburg_played": f"{len(played_salzburg)} of {len(salzburg)}",
            },
        )
    )

    import dataclasses

    from app.tasks import generative_build

    real = generative_build._unified_montage_clips

    def leaky(*args: Any, **kwargs: Any) -> Any:
        return [
            dataclasses.replace(
                clip,
                facts=[
                    *clip.facts,
                    *(
                        [
                            {
                                "kind": "creator",
                                "value": labels[clip.ref_id],
                                "provenance": "creator",
                            }
                        ]
                        if clip.ref_id in labels
                        else []
                    ),
                ],
            )
            for clip in real(*args, **kwargs)
        ]

    monkeypatch.setattr(generative_build, "_unified_montage_clips", leaky)
    leaked = _plan(fixture, brief=label_brief, strategy=chosen)
    monkeypatch.setattr(generative_build, "_unified_montage_clips", real)
    checks.append(
        _check(
            "checker_sees_a_label_leak",
            "her words on the clips leave the labels unchanged"
            if leaked.record() == plain.record()
            else None,
        )
    )
    return checks


def _check(name_: str, why: str | None, detail: dict | None = None) -> dict:
    return {
        "name": name_,
        "verdict": "NOT VERIFIED" if why else "VERIFIED",
        "why": why,
        **({"detail": detail} if detail else {}),
    }


def run() -> dict:
    from app.kria.brief import CreativeBrief
    from app.services import clip_order_card as card_mod
    from app.services import clip_order_ledger as ledger
    from app.services.creator_render_contract import build_render_contract
    from app.services.story_parts import ledger_base

    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    strategy = fixture["creator_strategy"]
    brief = CreativeBrief.model_validate(fixture["brief"])
    checks: list[dict] = []
    with _prod_settings() as monkeypatch:
        monkeypatch.setattr("app.config.settings.story_parts_order_enabled", True)
        # The card reads the Visuals as the media snapshot lists them (`asset-` ids).
        base = ledger_base(
            fixture["clip_assignments"], fixture["visuals"], facts_on=True, enabled=True
        )
        got_parts = [
            (part.label, {name(m) for m in part.media_ids}) for part in base.parts
        ]
        checks.append(
            _check(
                "parts_follow_the_day",
                None
                if got_parts == ANSWER_PARTS
                else "parts differ from the answer key",
                {"parts": [(label, sorted(ids)) for label, ids in got_parts]},
            )
        )

        plan = _plan(fixture)
        played = _played(plan)
        visual_names = {name(row["media_id"]) for row in fixture["visuals"]}
        why = None
        if plan.ordering_basis != "story_parts":
            why = f"ordering_basis is {plan.ordering_basis!r}"
        elif not _in_filming_order(fixture, played):
            why = "the montage does not play the items in filming order"
        elif not visual_names & set(played):
            why = "no photo plays"
        checks.append(
            _check(
                "montage_plays_the_parts",
                why,
                {
                    "order": played,
                    "parts": len(plan.story_parts),
                    "recorded_parts": [
                        part.get("label") or part.get("place")
                        for part in plan.record().get("story_parts", [])
                    ]
                    if hasattr(plan, "record")
                    else None,
                },
            )
        )

        state = ledger.current_clip_order(attachment_ids=base.ids)
        rows = [dict(row) for row in base.rows]
        everything = card_mod.build_card(
            state, rows, events=[], brief_version=1, parts=base.labels, story=base.story
        )
        # The draft's card: the base over what the draft plays (prod thread 88edb12f).
        played_base = ledger_base(
            fixture["clip_assignments"],
            fixture["visuals"],
            facts_on=True,
            enabled=True,
            strategy=strategy,
            brief=brief,
        )
        selected = card_mod.card_for(
            ledger.current_clip_order(attachment_ids=played_base.ids),
            played_base,
            events=[],
            brief_version=1,
            strategy=strategy,
        )
        photos = [card for card in everything["cards"] if card["kind"] == "image"]
        named = all(
            card.get("part")
            for card in everything["cards"]
            if name(card["media_id"]) not in {"c249115f"}
        )
        selected_order = [name(card["media_id"]) for card in selected["cards"]]
        why = None
        if everything["total"] != 16 or len(photos) != 10:
            why = f"card lists {everything['total']} items, {len(photos)} photos"
        elif not named:
            why = "an item in a named part has no part on its card"
        elif not everything.get("story") or {
            c["source"] for c in everything["cards"]
        } != {ledger.AI_STORY}:
            # The app badges a `server_default` place "Upload order": these are not.
            why = "a place the story parts chose does not read as the AI's"
        elif selected["total"] != 14 or selected_order != played:
            why = "the selection's card is not the order the montage plays"
        checks.append(
            _check(
                "card_lists_every_item",
                why,
                {
                    "total": everything["total"],
                    "photos": len(photos),
                    "selected_total": selected["total"],
                    "selected_order": selected_order,
                    "groups": sorted(
                        {c["group"] for c in everything["cards"] if c.get("group")}
                    ),
                },
            )
        )

        media_snapshot = {
            "clip_assignments": fixture["clip_assignments"],
            "visuals": [
                {k: row[k] for k in ("media_id", "kind", "capture") if row.get(k)}
                for row in fixture["visuals"]
            ],
        }
        contract = build_render_contract(
            strategy,
            generation_id="story-parts",
            brief=brief,
            media_snapshot=media_snapshot,
        )
        pinned = contract is not None and contract.order_required
        checks.append(
            _check(
                "nothing_pinned",
                "the contract pins an order this draft does not play"
                if pinned
                else None,
                {"order_basis": getattr(contract, "order_basis", None)},
            )
        )

        monkeypatch.setattr("app.config.settings.story_parts_order_enabled", False)
        off = _plan(fixture)
        recorded = [name(media_id) for media_id in fixture["recorded"]["clip_ids"]]
        why = None
        if off.ordering_basis != fixture["recorded"]["ordering_basis"]:
            why = f"off: ordering_basis {off.ordering_basis!r}"
        elif _played(off) != recorded:
            why = "off: the plan is not the recorded prod plan"
        checks.append(_check("switch_off_replays_prod", why, {"order": _played(off)}))
        monkeypatch.setattr("app.config.settings.story_parts_order_enabled", True)

        raw = copy.deepcopy(fixture["brief"])
        raw["requirements"].append(
            {
                "id": "r99",
                "kind": "order",
                "facts": {"key": "attachment"},
                "scope": "global",
                "status": "open",
                "literal": None,
                "description": "Keep them in the order I added them.",
            }
        )
        asked = _plan(fixture, brief=CreativeBrief.model_validate(raw))
        first_photo = "asset-" + next(
            row["media_id"][6:]
            for row in fixture["visuals"]
            if row["media_id"][6:14] == "c249115f"
        )
        carried = [first_photo, *[m for m in state.order if m != first_photo]]
        dragged = _plan(fixture, carried=carried)
        why = None
        if asked.ordering_basis == "story_parts":
            why = "an upload-order ask was replaced by story parts"
        elif (
            _played(dragged)[0] != "c249115f" or dragged.ordering_basis == "story_parts"
        ):
            why = "a carried order that moves the photo first did not play it first"
        checks.append(
            _check(
                "creator_order_wins",
                why,
                {"asked_basis": asked.ordering_basis, "dragged": _played(dragged)},
            )
        )

        checks.append(
            _check(
                "checker_rejects_prod_order",
                "the recorded prod order passes as filming order"
                if _in_filming_order(fixture, recorded)
                else None,
            )
        )
        checks.extend(_text_checks(monkeypatch, fixture, plan))

        checks.extend(_story_checks(fixture, monkeypatch))
        checks.extend(_window_checks(monkeypatch, fixture, plan))
        checks.extend(_part_research_checks(monkeypatch, fixture, plan))
    summary = {
        verdict: sum(c["verdict"] == verdict for c in checks)
        for verdict in ("VERIFIED", "NOT VERIFIED")
    }
    return {"fixture": "fenerbahce-lask-trip", "checks": checks, "summary": summary}


def _text_checks(monkeypatch: Any, fixture: dict, plan: Any) -> list[dict]:
    """Checks 8 to 14: the researched text follows the story parts (KRI-1816 PR 2)."""
    from app.kria import research_preview
    from app.kria.brief import CreativeBrief
    from app.services import researched_text
    from app.services.researched_text import with_story_parts

    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", True)
    monkeypatch.setattr("app.config.settings.phone_text_styling_enabled", True)
    monkeypatch.setattr("app.config.settings.story_parts_text_enabled", True)
    checks: list[dict] = []

    calls: list = []
    prepared = _prepare(monkeypatch, fixture, plan, _guide_writer(calls))
    rows = _rows(prepared)
    over = _fact_rows_over(rows)
    why = None
    if prepared.status != "ready":
        why = f"research {prepared.status}: {prepared.reason}"
    elif calls[0].text_design != "B1":
        why = f"the writer wrote for {calls[0].text_design!r}, not the recorded B1"
    elif over - MATCH_ITEMS:
        why = f"a match fact sits over the day before the match: {sorted(over - MATCH_ITEMS)}"
    elif over != MATCH_ITEMS:
        why = f"match footage without a line: {sorted(MATCH_ITEMS - over)}"
    elif "No sourced line" in (prepared.limitations or ""):
        why = "the note counts bare clips off the topic"
    checks.append(
        _check(
            "facts_follow_the_parts",
            why,
            {"offered": _offered(calls[0]) if calls else [], "rows": rows},
        )
    )

    # The bare opening is the path with CREATOR_WORDS_TEXT_ENABLED on.
    monkeypatch.setattr("app.config.settings.creator_words_text_enabled", True)
    bare_calls: list = []
    bare = _prepare(monkeypatch, fixture, plan, _guide_writer(bare_calls))
    # The occasion hook below is the path with CREATOR_WORDS_TEXT_ENABLED off.
    monkeypatch.setattr("app.config.settings.creator_words_text_enabled", False)
    calls = []
    prepared = _prepare(
        monkeypatch,
        fixture,
        plan,
        _guide_writer(
            calls,
            hooks=(
                ("LASK 2–2 Fenerbahçe", "fact-8"),
                ("Fenerbahçe away at LASK.", "fact-0"),
            ),
        ),
    )
    hook = next((row for row in _rows(prepared) if row["level"] == "hook"), None)
    hook_part = (
        (calls[0].snapshot.get("hook_window") or {}).get("part") if calls else None
    )
    told = (
        calls
        and "keep plays, scores and results"
        in researched_text.ResearchCopyAgent.render_prompt(None, calls[0])
    )
    why = None
    if not hook_part or hook_part["topic_relevant"] or hook_part["part_id"] != "p1":
        why = f"the hook is not tagged with the market part, off the topic: {hook_part}"
    elif not told:
        why = "the writer is not told to keep the score off a hook before the topic"
    elif len(calls) != 2 or "hook" not in calls[1].correction:
        why = "a hook with the score was not sent back with the reason"
    elif (
        prepared.status != "ready"
        or hook is None
        or any(ch.isdigit() for ch in hook["text"])
    ):
        why = f"the corrected hook is not the occasion: {hook}"
    monkeypatch.setattr("app.config.settings.research_correction_round_enabled", False)
    last_round = _prepare(
        monkeypatch,
        fixture,
        plan,
        _guide_writer([], hooks=(("LASK 2–2 Fenerbahçe", "fact-8"),)),
    )
    monkeypatch.setattr("app.config.settings.research_correction_round_enabled", True)
    monkeypatch.setattr("app.config.settings.creator_words_text_enabled", False)
    if why is None and last_round.status != "ready":
        why = (
            f"with no round left, a score hook fails the research: {last_round.reason}"
        )
    elif why is None and (
        not bare_calls or bare_calls[0].snapshot.get("hook_window") is not None
    ):
        why = "with the switch on, the writer is asked for a hook over the market"
    elif why is None and any(row["level"] == "hook" for row in _rows(bare)):
        why = f"with the switch on, a hook is placed over the market: {_rows(bare)}"
    checks.append(
        _check(
            "hook_names_the_occasion",
            why,
            {
                "hook": hook,
                "correction": calls[1].correction if len(calls) > 1 else None,
                "hook_part": hook_part,
            },
        )
    )

    calls = []
    before = [f"window-{index}" for index in range(5)]
    prepared = _prepare(
        monkeypatch, fixture, plan, _guide_writer(calls, windows=before)
    )
    why = None
    if prepared.status != "failed" or "no valid output window" not in (
        prepared.reason or ""
    ):
        why = (
            f"an answer for windows that were not offered was placed: {_rows(prepared)}"
        )
    checks.append(
        _check(
            "writer_cannot_reach_pre_match",
            why,
            {"status": prepared.status, "reason": prepared.reason},
        )
    )

    seen_layers: list = []

    def layers(_self: Any, layer_input: Any, ctx: Any = None) -> Any:
        seen_layers.append(layer_input)
        raise research_preview.ResearchNotFinished(
            "stop once the layers writer was asked"
        )

    monkeypatch.setattr(researched_text.ResearchLayersAgent, "run", layers)
    raw = copy.deepcopy(fixture["brief"])
    raw["requirements"].append(
        {
            "id": "r98",
            "kind": "text_sequence",
            "facts": {"unit": "word"},
            "scope": "global",
            "status": "open",
            "literal": None,
            "description": "Show the match facts word by word.",
        }
    )
    with contextlib.suppress(research_preview.ResearchNotFinished):
        _prepare(
            monkeypatch,
            fixture,
            plan,
            _guide_writer([]),
            brief=CreativeBrief.model_validate(raw),
        )
    on_topic = {
        name(slot["media_id"])
        for layer_input in seen_layers[:1]
        for slot in layer_input.snapshot["slots"]
        if (slot.get("part") or {}).get("topic_relevant")
    }
    why = None
    if not seen_layers:
        why = "the layers writer was not asked"
    elif on_topic != MATCH_ITEMS:
        why = f"the layers writer's on-topic slots are {sorted(on_topic)}"
    elif "over the slots whose part is topic_relevant" not in (
        researched_text.ResearchLayersAgent.render_prompt(None, seen_layers[0])
    ):
        why = "the layers prompt still puts an unplaced layer over the whole video"
    checks.append(_check("layers_told_the_parts", why, {"on_topic": sorted(on_topic)}))

    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", False)
    legacy_inputs: list = []

    def legacy(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        legacy_inputs.append(copy_input)
        raise research_preview.ResearchNotFinished(
            "stop once the legacy writer was asked"
        )

    with contextlib.suppress(research_preview.ResearchNotFinished):
        _prepare(monkeypatch, fixture, plan, legacy)
    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", True)
    offered = legacy_inputs[0].snapshot["research_windows"] if legacy_inputs else []
    items = {name(m) for row in offered for m in row["media_ids"]}
    why = None
    if not legacy_inputs or legacy_inputs[0].text_design is not None:
        why = "the legacy explanation writer was not asked"
    elif not offered:
        why = "the legacy writer was offered no window"
    elif items - MATCH_ITEMS:
        why = f"a legacy window sits over the day before the match: {sorted(items - MATCH_ITEMS)}"
    checks.append(
        _check(
            "legacy_windows_follow_the_parts",
            why,
            {"offered": _offered(legacy_inputs[0]) if legacy_inputs else []},
        )
    )

    monkeypatch.setattr("app.config.settings.story_parts_text_enabled", False)
    calls = []
    prepared = _prepare(monkeypatch, fixture, plan, _guide_writer(calls))
    monkeypatch.setattr("app.config.settings.story_parts_text_enabled", True)
    offered = calls[0].snapshot["research_windows"] if calls else []
    model = _model_snapshot(fixture, plan)
    topic = fixture["brief"]["requirements"][0]["facts"]["research"]["topic"]
    why = None
    if any("part" in row for row in [*offered, *calls[0].snapshot["slots"]]):
        why = "switch off: the writer still sees the parts"
    elif not {name(m) for row in offered for m in row["media_ids"]} & PRE_MATCH_ITEMS:
        why = "switch off: the city windows are not offered as before"
    elif with_story_parts(model, plan.story_parts[:1], topic) is not model:
        why = "one part narrows the windows"
    elif (
        with_story_parts(model, plan.story_parts, "Mozart's birthplace and music")
        is not model
    ):
        why = "a topic no part shows narrows the windows"
    checks.append(
        _check(
            "nothing_narrows_without_a_split",
            why,
            {
                "offered_off": _offered(calls[0]) if calls else [],
                "status_off": prepared.status,
            },
        )
    )

    prod = _fact_rows_over(fixture["recorded"]["research"]["texts"])
    checks.append(
        _check(
            "checker_rejects_prod_rows",
            None
            if prod - MATCH_ITEMS
            else "the recorded prod rows pass as sitting over the match",
            {"prod_rows_over_pre_match": sorted(prod - MATCH_ITEMS)},
        )
    )
    return checks


# Prod thread 88edb12f (2026-12-18), the same away match: her first message named the teams, the
# competition and the week, and the planner asked "What was the match date?".
LAST_WEEK_REQUEST = (
    "Last week I went to fenerbahce away against lask in champions league. Add details from the "
    "match and create a vlog."
)
ASKED_ON = "2026-12-18"
# The basis of the research for her request on that day, computed on main 75155bd69 before message
# days (KRI-1860). A moved basis turns prepared research stale: a second wait and a paid search.
TRIP_BASIS = "5493a5b0d5d50ed2fe447e14a595211761c071b0077eeb128948675911db6395"
# The answer key: the day of the match, from the recorded search's own first fact.
MATCH_DAY = "2026-12-09"
LAST_WEEK_TOPIC = "Fenerbahçe away at LASK, UEFA Champions League, last week"


def _last_week_brief(fixture: dict) -> Any:
    """Her brief as the rewritten rule records it: the research topic keeps "last week"."""
    from app.kria.brief import CreativeBrief

    raw = copy.deepcopy(fixture["brief"])
    research = next(row for row in raw["requirements"] if row["id"] == "r1")
    research["description"] = "Add details from the match"
    research["facts"] = {
        "research": {
            "topic": LAST_WEEK_TOPIC,
            "request_quote": "Add details from the match",
        }
    }
    return CreativeBrief.model_validate(raw)


def _searched_window(
    monkeypatch: Any,
    fixture: dict,
    plan: Any,
    request: str,
    brief: Any,
    *,
    asked_on: str = ASKED_ON,
    dated_messages: tuple[tuple[str, str], ...] | None = None,
) -> tuple[Any, Any, str]:
    """The pre-approval research for ``request``: its result, the search's request and prompt."""
    from app.services.researched_text import GroundedResearchAgent

    searched: list = []
    prepared = _prepare(
        monkeypatch,
        fixture,
        plan,
        _guide_writer([]),
        brief=brief,
        creator_request=request,
        asked_on=asked_on,
        dated_messages=dated_messages,
        searched=searched,
    )
    sent = searched[0] if searched else None
    prompt = GroundedResearchAgent.render_prompt(None, sent) if sent is not None else ""
    return prepared, sent, prompt


def _holds_the_match(sent: Any) -> bool:
    window = getattr(sent, "window", None)
    return window is not None and str(window.start) <= MATCH_DAY <= str(window.end)


def _window_detail(sent: Any) -> dict:
    window = getattr(sent, "window", None)
    return window.model_dump(mode="json") if window is not None else {}


def _window_checks(monkeypatch: Any, fixture: dict, plan: Any) -> list[dict]:
    """Checks 19 to 24: "last week" reaches the search, so the planner never needs the date."""
    from datetime import date

    from app.kria import research_preview
    from app.services.event_window import resolve_relative_window

    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", True)
    monkeypatch.setattr("app.config.settings.phone_text_styling_enabled", True)
    monkeypatch.setattr("app.config.settings.story_parts_text_enabled", True)
    brief = _last_week_brief(fixture)
    checks: list[dict] = []

    prepared, sent, prompt = _searched_window(
        monkeypatch, fixture, plan, LAST_WEEK_REQUEST, brief
    )
    why = None
    if sent is None:
        why = f"the search never ran: {prepared.status} {prepared.reason}"
    elif str(sent.today) != ASKED_ON:
        why = f"the search was told today is {sent.today}"
    elif not _holds_the_match(sent):
        why = "the search window misses the match day"
    elif f"between {sent.window.start} and {sent.window.end}" not in prompt:
        why = "the search prompt does not name the window"
    elif f"Today is {ASKED_ON}" not in prompt:
        why = "the search prompt does not name today"
    elif sent.topic != LAST_WEEK_TOPIC:
        why = "the window changed the topic the story parts read"
    elif prepared.status != "ready":
        why = f"research {prepared.status}: {prepared.reason}"
    checks.append(_check("search_reads_last_week", why, _window_detail(sent)))

    # Reused library media can arrive without its capture time: her words alone must do.
    undated = dataclasses.replace(plan, story_parts=[])
    _prepared, sent, prompt = _searched_window(
        monkeypatch, fixture, undated, LAST_WEEK_REQUEST, brief
    )
    why = None
    if sent is None or not _holds_the_match(sent):
        why = "without footage dates the search window misses the match day"
    elif sent.window.basis != "relative_phrase":
        why = f"the window came from {sent.window.basis}"
    elif '"last week"' not in prompt:
        why = "the search prompt does not say which words dated it"
    checks.append(_check("words_date_it_without_footage", why, _window_detail(sent)))

    prepared, sent, _prompt = _searched_window(
        monkeypatch, fixture, plan, REQUEST, brief
    )
    why = None
    if resolve_relative_window(REQUEST, date.fromisoformat(ASKED_ON)) is not None:
        why = "the typo request dates itself: this check no longer tests the footage"
    elif sent is None or not _holds_the_match(sent):
        why = "the footage's capture dates did not date the search"
    elif sent.window.basis != "footage_capture":
        why = f"the window came from {sent.window.basis}"
    checks.append(_check("footage_dates_a_typo", why, _window_detail(sent)))

    # The thread resumed days later: "last week" read on 2026-12-30 points at 20-30 December.
    later = "2026-12-30"
    _prepared, sent, prompt = _searched_window(
        monkeypatch, fixture, plan, LAST_WEEK_REQUEST, brief, asked_on=later
    )
    words_alone = resolve_relative_window(LAST_WEEK_REQUEST, date.fromisoformat(later))
    why = None
    if words_alone is None or str(words_alone.start) <= MATCH_DAY:
        why = "her words alone still hold the match on the later day: this check tests nothing"
    elif sent is None or not _holds_the_match(sent):
        why = "a later turn's search lost the match day"
    elif f"Today is {later}" not in prompt:
        why = "the later turn's search was not told its own day"
    checks.append(
        _check("a_later_turn_keeps_the_footage_date", why, _window_detail(sent))
    )

    def inputs(
        asked_on: str,
        dated_messages: tuple[tuple[str, str], ...] | None = None,
        request: str = LAST_WEEK_REQUEST,
    ) -> Any:
        return research_preview.ResearchInputs(
            creator_id="creator-1",
            thread_id="thread-1",
            item_id="item-1",
            edit_format="montage",
            brief=brief,
            strategy=fixture["creator_strategy"],
            media_snapshot={},
            creator_request=request,
            asked_on=asked_on,
            dated_messages=dated_messages,
        )

    # KRI-1860: the same thread with media that lost its capture time (KRI-1853). "Last week"
    # was sent on 2026-12-18 and one more edit on 2026-12-30: her words keep their own day.
    edit = "Make the title bigger"
    resumed = f"{LAST_WEEK_REQUEST}\n{edit}"
    sent_days = ((LAST_WEEK_REQUEST, ASKED_ON), (edit, later))
    _prepared, joined, _prompt = _searched_window(
        monkeypatch, fixture, undated, resumed, brief, asked_on=later
    )
    prepared, sent, prompt = _searched_window(
        monkeypatch,
        fixture,
        undated,
        resumed,
        brief,
        asked_on=later,
        dated_messages=sent_days,
    )
    why = None
    if joined is None or _holds_the_match(joined):
        why = "the joined request read on the later day still holds the match: this tests nothing"
    elif sent is None:
        why = f"the search never ran: {prepared.status} {prepared.reason}"
    elif not _holds_the_match(sent):
        why = "a later turn without capture dates searched the later week"
    elif sent.window.basis != "relative_phrase" or '"last week"' not in prompt:
        why = f"the window came from {sent.window.basis}, not her words"
    elif f"Today is {later}" not in prompt:
        why = "the later turn's search was not told its own day"
    elif inputs(later, sent_days, resumed).basis != inputs(later, None, resumed).basis:
        why = "the message days moved the basis: they follow from the request and its thread"
    checks.append(
        _check("a_later_turn_reads_last_week_on_its_day", why, _window_detail(sent))
    )

    # A thread whose messages were all sent on the day asked searches and keys as before, and a
    # task queued before message days existed (its payload has none) runs as it did then.
    one_day = ((LAST_WEEK_REQUEST, ASKED_ON),)
    _prepared, plain, plain_prompt = _searched_window(
        monkeypatch, fixture, undated, LAST_WEEK_REQUEST, brief
    )
    _prepared, sent, prompt = _searched_window(
        monkeypatch, fixture, undated, LAST_WEEK_REQUEST, brief, dated_messages=one_day
    )
    dated, legacy = inputs(ASKED_ON, one_day), inputs(ASKED_ON)
    queued_before = {k: v for k, v in dated.payload().items() if k != "dated_messages"}
    try:
        inputs(later, sent_days)  # her days, but for a request without the later edit
        foreign_days_refused = False
    except ValueError:
        foreign_days_refused = True
    why = None
    if not foreign_days_refused:
        why = "message days of another request were accepted"
    elif plain is None or sent != plain or prompt != plain_prompt:
        why = "a one-day thread's search moved"
    elif {dated.basis, legacy.basis} != {TRIP_BASIS}:
        why = f"a one-day thread's basis moved ({dated.basis}): its research would be redone"
    elif research_preview.ResearchInputs.from_payload(queued_before) != legacy:
        why = "a payload queued before message days loads differently"
    elif research_preview.ResearchInputs.from_payload(dated.payload()) != dated:
        why = "the background task loses the message days"
    elif "dated_messages" in legacy.payload():
        why = "inputs without message days queue a payload that differs from before"
    checks.append(
        _check(
            "one_day_threads_search_and_key_as_before",
            why,
            {"basis": dated.basis, **_window_detail(sent)},
        )
    )

    today, tomorrow = inputs(ASKED_ON), inputs("2026-12-19")
    terms = today.terms
    recomputed = research_preview.basis_digest(
        today.found[1],
        today.strategy,
        today.media_snapshot,
        creator_request=terms["creator_request"],
        brief=brief,
        language=terms["language"],
        asked_on=terms["asked_on"],
    )
    why = None
    if today.basis == tomorrow.basis:
        why = "research done on one day is served for another"
    elif recomputed != today.basis:
        why = "the draft commit's basis (from the persisted terms) differs from the research's"
    elif (
        research_preview.ResearchInputs.from_payload(today.payload()).basis
        != today.basis
    ):
        why = "the background task's inputs lose the day asked"
    checks.append(_check("basis_reads_the_day_asked", why))

    wrong = LAST_WEEK_REQUEST.replace("Last week", "Yesterday")
    _prepared, sent, _prompt = _searched_window(
        monkeypatch, fixture, undated, wrong, brief
    )
    checks.append(
        _check(
            "checker_rejects_a_wrong_week",
            "a window from the wrong day passes as holding the match"
            if _holds_the_match(sent)
            else None,
            _window_detail(sent),
        )
    )
    return checks


SALZBURG_ITEMS, LINZ_CITY_ITEMS = ANSWER_PARTS[0][1], ANSWER_PARTS[1][1]
# What each part is searched for (KRI-1859): what its footage shows, its city and month.
PLACE_TOPICS = {
    "p1": "Christmas market and shopping streets in Salzburgo, Áustria, December 2026",
    "p2": "city streets in Linz, Áustria, December 2026",
}
LABEL_TOPICS = {
    "p1": f"Christmas market in Salzburg with Deniz, {PLACE_TOPICS['p1']}",
    "p2": f"Walking to the stadium with the fans, {PLACE_TOPICS['p2']}",
}
_PART_DOMAINS = {
    "p1": {"salzburg.info"},
    # KRI-1901: Landstraße, the one Linz fact about what its videos show (a street).
    "p2": {"oberoesterreich.at", "upperaustria.com", "de.wikipedia.org"},
}


def _domains(sources: Any) -> set[str]:
    from app.kria.research_preview import _domain

    return {_domain(source.url) for source in sources}


def _by_source(prepared: Any) -> dict[str, list[Any]]:
    """The fact rows (not the hook) by the facts they cite: a part's own, or the topic's."""
    rows: dict[str, list[Any]] = {}
    for text in prepared.texts:
        if text.design is not None and text.design.level == "hook":
            continue
        owners = {fact.part_id or "topic" for fact in text.facts}
        rows.setdefault(owners.pop() if len(owners) == 1 else "mixed", []).append(text)
    return rows


def _items(rows: list[Any]) -> set[str]:
    return {name(m) for row in rows for m in row.media_ids}


def _row_view(prepared: Any) -> list[dict]:
    return [
        {
            "text": text.text,
            "level": text.design.level if text.design else "line",
            "items": [name(m) for m in text.media_ids],
            "facts": [fact.id for fact in text.facts],
            "sources": sorted(_domains(text.sources)),
        }
        for text in prepared.texts
    ]


def _reviews(seen: list, reject: Any = None) -> Any:
    """A reviewer that records what it was asked and rejects what ``reject`` names."""
    from app.services.researched_text import ResearchReviewOutput

    def review(_self: Any, review_input: Any, ctx: Any = None) -> Any:
        seen.append(review_input)
        why = reject(review_input) if reject else None
        return ResearchReviewOutput(approved=why is None, reason=why or "ok")

    return review


def _print(prepared: Any, calls: list, reviews: list) -> tuple:
    """What must not move when no part gets facts: the output and every prompt, byte for byte."""
    from app.services.researched_text import ResearchCopyAgent, ResearchReviewAgent

    return (
        # The receipt of what became of each part's search (KRI-1859) is the one addition.
        prepared.model_dump_json(exclude={"part_searches"}),
        [ResearchCopyAgent.render_prompt(None, c) for c in calls],
        [ResearchReviewAgent.render_prompt(None, r) for r in reviews],
    )


def _a_writer(calls: list) -> Any:
    """An A2 writer: a hook, then a heading and detail for the first ``max_captions`` windows,
    each from its own part's first fact over a part searched on its own, else a goal fact."""
    from app.services.researched_text import DesignedCopyOutput

    def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        offered = copy_input.snapshot["research_windows"][
            : copy_input.snapshot["max_captions"]
        ]
        first = {}
        for known in copy_input.evidence.facts:
            first.setdefault(known.part_id, known.id)
        captions = []
        for index, window in enumerate(offered):
            line, fact_id = _GOAL_LINES[index % len(_GOAL_LINES)]
            heading = "Goal"
            part = window.get("part") or {}
            if part and not part["topic_relevant"]:
                # Its own heading per part: one repeating the heading before it is refused.
                line, fact_id, heading = (
                    _PART_LINES[part["part_id"]],
                    _own_fact(window, first, part["part_id"]),
                    {"p1": "Before", "p2": "Linz"}[part["part_id"]],
                )
            # A heading and its detail are read together: the design holds 30 characters here.
            while len(heading) + len(line) > 26:
                line = line.split(" ", 1)[1]
            captions.append(
                {
                    "heading": heading,
                    "text": line,
                    "window_id": window["id"],
                    "evidence_ids": [fact_id],
                    "visual_quote": _first_seen(window),
                    "scope": "context",
                }
            )
        text, fact = _hook(copy_input, first, ("Fenerbahçe away at LASK.", "fact-0"))
        return DesignedCopyOutput.model_validate(
            {"hook": {"text": text, "evidence_ids": [fact]}, "captions": captions}
        )

    return write


def _legacy_writer(calls: list) -> Any:
    """A legacy writer: one context explanation per offered window, labelled with a word of the
    fact it cites (the placement's rule), from the part's own first fact over a searched part."""
    import re

    from app.services.researched_text import ResearchCopyOutput

    def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        facts = {fact.id: fact for fact in copy_input.evidence.facts}
        first = {}
        for known in copy_input.evidence.facts:
            first.setdefault(known.part_id, known.id)
        captions = []
        spans: list[tuple[float, float]] = []
        for window in copy_input.snapshot["research_windows"]:
            # One explanation per stretch of footage, as a writer would choose them.
            if len(captions) == 12 or any(
                window["start_s"] < end and window["end_s"] > start
                for start, end in spans
            ):
                continue
            spans.append((window["start_s"], window["end_s"]))
            index = len(captions)
            line, fact_id = _GOAL_LINES[index % len(_GOAL_LINES)]
            part = window.get("part") or {}
            if part and not part["topic_relevant"]:
                line, fact_id = (
                    _PART_LINES[part["part_id"]],
                    _own_fact(window, first, part["part_id"]),
                )
            label = min(re.findall(r"[A-ZÇ][\w’'-]{3,}", facts[fact_id].text), key=len)
            while len(f"{label}: {line}") > window["max_characters"] and " " in line:
                line = line.split(" ", 1)[1]
            captions.append(
                {
                    "text": f"{label}: {line}",
                    "window_id": window["id"],
                    "media_ids": window["media_ids"],
                    "evidence_ids": [fact_id],
                    "visual_quote": _first_seen(window),
                    "scope": "context",
                    "context_label": label,
                }
            )
        return ResearchCopyOutput.model_validate({"captions": captions})

    return write


def _part_research_checks(monkeypatch: Any, fixture: dict, plan: Any) -> list[dict]:
    """Checks 25 to 35: the parts before the match get sourced text of their own (KRI-1857,
    KRI-1859)."""
    import dataclasses

    from app.agents._runtime import AiBudgetExceededError
    from app.kria import research_preview
    from app.kria.brief import CreativeBrief
    from app.services import phone_montage_preflight, researched_text
    from app.services.story_parts import label_parts

    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", True)
    monkeypatch.setattr("app.config.settings.phone_text_styling_enabled", True)
    monkeypatch.setattr("app.config.settings.story_parts_text_enabled", True)
    monkeypatch.setattr("app.config.settings.story_part_research_enabled", True)
    # Part-research checks keep the occasion hook; creator words stay at the code default.
    monkeypatch.setattr("app.config.settings.creator_words_text_enabled", False)
    found = _fixture_parts(fixture)
    topic = _topic(fixture)
    checks: list[dict] = []

    def run(
        plan_: Any = plan,
        *,
        parts: Any = found,
        writer: Any = None,
        reject: Any = None,
        creator_request: str | None = None,
    ):
        calls: list = []
        requests: list = []
        reviews: list = []
        prepared = _prepare(
            monkeypatch,
            fixture,
            plan_,
            writer(calls) if writer else _guide_writer(calls),
            asked_on=ASKED_ON,
            parts=parts,
            searched=requests,
            reviewer=_reviews(reviews, reject),
            creator_request=creator_request,
        )
        run.requests = requests
        return prepared, calls, [request.topic for request in requests], reviews

    prepared, calls, searched, _ = run()
    rows = _by_source(prepared)
    offered = calls[0].snapshot["research_windows"] if calls else []
    part_facts = [f for f in prepared.evidence_facts if f.part_id]
    mixed = [
        window["id"]
        for window in offered
        if not window["part"]["topic_relevant"]
        and not any(
            {name(m) for m in window["media_ids"]} <= items
            for _p, items in ANSWER_PARTS
        )
    ]
    hook_part = (
        (calls[0].snapshot.get("hook_window") or {}).get("part") if calls else None
    )
    why = None
    if sorted(searched) != sorted([topic, *PLACE_TOPICS.values()]):
        why = f"searched {searched}"
    elif any(
        request.today is None or str(request.today) != ASKED_ON
        for request in run.requests
    ):
        why = "a search was not told the day she asked"
    elif any(
        request.window is not None for request in run.requests if request.topic != topic
    ):
        why = "a part's search was given an event window it has no basis for"
    elif prepared.status != "ready":
        why = f"research {prepared.status}: {prepared.reason}"
    elif set(rows) - {"topic", "p1", "p2"}:
        why = f"a row cites facts of two sources: {sorted(rows)}"
    elif not rows.get("p1") or _items(rows["p1"]) - SALZBURG_ITEMS:
        why = "no Salzburg line, or a Salzburg fact off the Salzburg footage"
    elif not rows.get("p2") or _items(rows["p2"]) - LINZ_CITY_ITEMS:
        why = "no Linz line, or a Linz fact off the Linz city footage"
    elif (
        _items(rows.get("topic", [])) - MATCH_ITEMS
        or _items(rows["topic"]) != MATCH_ITEMS
    ):
        why = "the match facts do not sit exactly over the match footage"
    elif any(
        not _domains(row.sources) <= _PART_DOMAINS[part]
        for part in ("p1", "p2")
        for row in rows[part]
    ):
        why = "a part's line carries another source"
    elif mixed:
        why = f"a part's window joins clips of two parts: {mixed}"
    elif any(researched_text._SCORE_IN_COPY.search(f.text) for f in part_facts):
        why = "a score found by a part's search reached the writer"
    elif not hook_part or hook_part["part_id"] != "p1" or hook_part["topic_relevant"]:
        why = f"the hook is no longer the market part's, off the topic: {hook_part}"
    elif "takes only facts with its part.part_id" not in (
        researched_text.ResearchCopyAgent.render_prompt(None, calls[0])
    ):
        why = "the writer is not told which facts a part's window takes"
    preview = research_preview.preview_payload(prepared)["explanations"]
    checks.append(
        _check(
            "trip_parts_get_their_own_facts",
            why,
            {
                "searched": searched,
                "offered": _offered(calls[0]) if calls else [],
                "rows": _row_view(prepared),
                "part_facts": [f.id for f in part_facts],
                "preview": [
                    {"text": e["text"], "sources": [s["url"] for s in e["sources"]]}
                    for e in preview
                ],
            },
        )
    )

    labels = {
        media_id: ANSWERS[part.label]
        for part in plan.story_parts
        if part.label in ANSWERS
        for media_id in part.media_ids
    }
    told = dataclasses.replace(plan, story_parts=label_parts(plan.story_parts, labels))
    # KRI-1859: her words for a part lead its search only when she typed them in this request;
    # the story answer from an earlier turn alone is not this ask.
    _told, _calls, told_searched, _ = run(told)
    typed = f"{fixture['creator_request']} {' '.join(ANSWERS.values())}"
    typed_prepared, _calls, typed_searched, _ = run(told, creator_request=typed)
    salzburg = next(part for part in plan.story_parts if part.part_id == "p1")
    slots = researched_text._part_members(_model_snapshot(fixture, plan), [salzburg])[
        "p1"
    ]
    turkish_label = "Maçtan önce Salzburg'da Noel pazarı"
    turkish = researched_text.part_search_query(
        salzburg.model_copy(update={"creator_label": turkish_label}),
        slots,
        f"{turkish_label} gezdik",
    )
    addressed = researched_text.part_search_query(
        salzburg.model_copy(update={"creator_label": "market with @deniz"}),
        slots,
        "market with @deniz",
    )
    nameless = researched_text.part_search_query(
        salzburg.model_copy(
            update={"creator_label": None, "place": None, "city": None}
        ),
        slots,
    )
    why = None
    if sorted(told_searched) != sorted([topic, *PLACE_TOPICS.values()]):
        why = f"an earlier turn's words led the search: {told_searched}"
    elif sorted(typed_searched) != sorted([topic, *LABEL_TOPICS.values()]):
        why = f"her words typed now did not lead the search: {typed_searched}"
    elif typed_prepared.status != "ready" or not _by_source(typed_prepared).get("p1"):
        why = "the Salzburg line is missing when she named the part"
    elif turkish != f"{turkish_label}, {PLACE_TOPICS['p1']}":
        why = f"a Turkish label is not searched as she wrote it: {turkish}"
    elif addressed != PLACE_TOPICS["p1"]:
        why = f"a label with an address is searched instead of the place: {addressed}"
    elif nameless is not None:
        why = f"a part with no words and no city is searched: {nameless}"
    checks.append(
        _check(
            "her_words_lead_the_search",
            why,
            {
                "earlier_turn": told_searched,
                "typed": typed_searched,
                "turkish": turkish,
                "addressed": addressed,
            },
        )
    )

    def salzburg_empty(topic_: str) -> Any:
        return _no_part_facts(topic_) if "Salzburg" in topic_ else found(topic_)

    empty, empty_calls, _s, _r = run(parts=salzburg_empty)
    empty_rows = _by_source(empty)
    empty_offered = _offered(empty_calls[0]) if empty_calls else []
    why = None
    if empty.status != "ready":
        why = f"a part that found nothing failed the research: {empty.reason}"
    elif "p1" in empty_rows or any(
        window.get("part") == "p1" for window in empty_offered
    ):
        why = "the Salzburg part is offered or written though its search found nothing"
    elif not empty_rows.get("p2") or _items(empty_rows["topic"]) != MATCH_ITEMS:
        why = "the Linz line or the match lines went missing with Salzburg's search"
    checks.append(
        _check(
            "a_part_search_finding_nothing_stays_bare",
            why,
            {"offered": empty_offered, "rows": _row_view(empty)},
        )
    )

    wrong, wrong_calls, _s, _r = run(
        writer=lambda c: _guide_writer(c, part_lines=False)
    )
    wrong_rows = _by_source(wrong)
    monkeypatch.setattr("app.config.settings.research_correction_round_enabled", False)
    last, _c, _s, _r = run(writer=lambda c: _guide_writer(c, part_lines=False))
    monkeypatch.setattr("app.config.settings.research_correction_round_enabled", True)
    why = None
    if (
        len(wrong_calls) != 2
        or "another part of the day" not in wrong_calls[1].correction
    ):
        why = "goal lines over the market were not sent back with the reason"
    elif wrong.status != "ready" or last.status != "ready":
        why = f"a line on the wrong part's facts failed the research: {wrong.reason or last.reason}"
    elif any(
        _items(_by_source(p).get("topic", [])) & PRE_MATCH_ITEMS for p in (wrong, last)
    ):
        why = "a match fact was placed over the day before the match"
    elif set(wrong_rows) != {"topic"} or _items(wrong_rows["topic"]) != MATCH_ITEMS:
        why = f"the match lines did not survive the dropped ones: {sorted(wrong_rows)}"
    checks.append(
        _check(
            "wrong_part_facts_never_placed",
            why,
            {
                "correction": wrong_calls[1].correction
                if len(wrong_calls) > 1
                else None,
                "rows": _row_view(wrong),
                "note": wrong.limitations,
            },
        )
    )

    def market_line(review_input: Any) -> str | None:
        windows = {
            w["id"]: w for w in review_input.context.snapshot["research_windows"]
        }
        over_parts = [
            c.text
            for c in (review_input.designed.captions if review_input.designed else [])
            if not windows[c.window_id]["part"]["topic_relevant"]
        ]
        return f"unsupported over the trip: {over_parts}" if over_parts else None

    rejected, rejected_calls, _s, rejected_reviews = run(reject=market_line)
    why = None
    if rejected.status != "ready":
        why = f"a rejected part line cost the match lines: {rejected.reason}"
    elif set(_by_source(rejected)) != {"topic"}:
        why = "a rejected part line still renders"
    elif _items(_by_source(rejected)["topic"]) != MATCH_ITEMS:
        why = "the match lines changed after the part lines were dropped"
    elif len(rejected_reviews) != 3 or "No sourced line" in (
        rejected.limitations or ""
    ):
        why = (
            f"expected reject, reject, then the topic's lines alone approved: "
            f"{len(rejected_reviews)} reviews, note {rejected.limitations!r}"
        )
    elif "not a wrong event" not in researched_text.ResearchReviewAgent.render_prompt(
        None, rejected_reviews[0]
    ):
        why = "the reviewer is not told a part's facts over its part are context"
    checks.append(
        _check(
            "a_rejected_part_line_keeps_the_topic",
            why,
            {"reviews": len(rejected_reviews), "rows": _row_view(rejected)},
        )
    )

    stripped = dataclasses.replace(
        plan,
        story_parts=[
            part.model_copy(update={"place": None, "creator_label": None, "city": None})
            if part.part_id in PLACE_TOPICS
            else part
            for part in plan.story_parts
        ],
    )

    def refused(topic_: str) -> Any:
        raise AiBudgetExceededError(
            scope="production",
            reset_at="2027-01-01T00:00:00Z",
            cached_behavior_available=False,
        )

    monkeypatch.setattr("app.config.settings.story_part_research_enabled", False)
    off, off_calls, off_searched, off_reviews = run()
    off_stripped = run(stripped)
    monkeypatch.setattr("app.config.settings.story_part_research_enabled", True)
    baseline = _print(off, off_calls, off_reviews)
    # Each against the switch off on the same plan: without places the prompts differ anyway.
    variants = {
        "every_part_search_empty": (run(parts=_no_part_facts), baseline),
        "cost_guard_refuses_parts": (run(parts=refused), baseline),
        "no_words_no_place": (
            run(stripped),
            _print(off_stripped[0], *off_stripped[1:2], off_stripped[3]),
        ),
    }
    why = None
    if off_searched != [topic]:
        why = f"switch off still searches the parts: {off_searched}"
    elif off.status != "ready":
        why = f"switch off: research {off.status}"
    elif moved := [
        label
        for label, ((p, c, _s, r), expected) in variants.items()
        if _print(p, c, r) != expected
    ]:
        why = f"not byte-identical to the switch off: {moved}"
    elif variants["no_words_no_place"][0][2] != [topic]:
        why = "a part with no words and no place was searched"
    checks.append(
        _check(
            "part_research_inert_without_facts",
            why,
            {
                "searched": {label: v[0][2] for label, v in variants.items()},
                "off_prepared_sha256": __import__("hashlib")
                .sha256(baseline[0].encode())
                .hexdigest()[:16],
            },
        )
    )

    from app.kria.research_preview import analysis_basis, basis_digest

    brief = CreativeBrief.model_validate(fixture["brief"])

    def basis(
        plan_: Any, asked_on: str = ASKED_ON, request_text: str | None = None
    ) -> tuple[dict, str]:
        monkeypatch.setattr(
            phone_montage_preflight, "preflight_montage_plan", lambda **_: (plan_, {})
        )
        request_text = request_text or fixture["creator_request"]
        analysis = analysis_basis(
            creator_id="creator-1",
            edit_format="montage",
            brief=brief,
            strategy=fixture["creator_strategy"],
            media_snapshot={},
            visuals=[],
            creator_request=request_text,
        )
        request = research_preview.research_requirement(brief)[1]
        return analysis, basis_digest(
            request,
            fixture["creator_strategy"],
            {},
            creator_request=fixture["creator_request"],
            brief=brief,
            language=None,
            analysis=analysis,
            asked_on=asked_on,
        )

    plain_analysis, plain_digest = basis(plan)
    _told_analysis, told_digest = basis(told, request_text=typed)
    monkeypatch.setattr("app.config.settings.story_part_research_enabled", False)
    off_analysis, _d = basis(plan)
    monkeypatch.setattr("app.config.settings.story_part_research_enabled", True)
    why = None
    if plain_analysis.get("part_topics", [])[:2] != list(PLACE_TOPICS.values()):
        why = f"the basis does not name the parts' searches: {plain_analysis.get('part_topics')}"
    elif told_digest == plain_digest:
        why = "her words typed for a part leave a cached result researched without them current"
    elif "part_topics" in off_analysis:
        why = "switch off still moves the basis"
    elif plain_digest == basis(plan, asked_on="2026-12-19")[1]:
        why = "the day she asked no longer moves the basis beside the parts' topics"
    checks.append(
        _check(
            "part_topics_in_the_basis",
            why,
            {"part_topics": plain_analysis.get("part_topics")},
        )
    )

    shown = research_preview._shown_texts(prepared)
    ids = research_preview.fact_ids(prepared)
    market = [
        fact_id
        for fact_id, fact in zip(ids, shown, strict=True)
        if any(f.part_id == "p1" for f in fact.row.facts)
    ]
    without = research_preview.keep(prepared, [i for i in ids if i not in market])
    only = research_preview.keep(prepared, market)
    snapshot = _model_snapshot(fixture, plan)
    replayed = researched_text.pinned_research_operations(prepared, snapshot)
    moved = copy.deepcopy(snapshot)
    slot_of = {name(slot["media_id"]): slot for slot in moved["slots"]}
    slot_of["93c66898"]["media_id"], slot_of["71070337"]["media_id"] = (
        slot_of["71070337"]["media_id"],
        slot_of["93c66898"]["media_id"],
    )
    try:
        researched_text.pinned_research_operations(prepared, moved)
        refused_move = None
    except researched_text.ResearchUnavailable as exc:
        refused_move = str(exc)
    why = None
    if len(market) != 1:
        # KRI-1901: the opening (a shopping street, then the market) is not all the market, so
        # the hook names the occasion and the market's fact is its line alone.
        why = f"the market line is not the market's one fact on the card: {market}"
    elif "p1" in _by_source(without) or set(_by_source(without)) != {"topic", "p2"}:
        why = "dropping the market fact did not keep exactly the other facts"
    elif set(_by_source(only)) != {"p1"} or _domains(only.texts[0].sources) != {
        "salzburg.info"
    }:
        why = "keeping the market fact alone lost it or its source"
    elif len([op for op in replayed if op["op"] == "add_text"]) != len(prepared.texts):
        why = "the approved part lines do not replay at render"
    elif not refused_move or _PART_LINES["p1"] not in refused_move:
        why = f"a moved market photo still replays its line: {refused_move}"
    checks.append(
        _check(
            "kept_sources_follow_the_part",
            why,
            {"market_fact": market, "moved": refused_move},
        )
    )

    def topic_windows(call: Any) -> list[tuple]:
        return [
            (w["start_s"], w["end_s"], tuple(w["media_ids"]))
            for w in call.snapshot["research_windows"]
            if (w.get("part") or {}).get("topic_relevant", True)
        ]

    squeezed = {}
    for rows_held in (3, 4, 5, 6):
        monkeypatch.setattr(researched_text, "MAX_PREPARED_TEXTS", rows_held)
        with_parts = run()
        before = run(parts=_no_part_facts)
        squeezed[rows_held] = {
            "status": with_parts[0].status,
            "topic_same": topic_windows(with_parts[1][0])
            == topic_windows(before[1][0]),
            "offered": [
                w["part"]["part_id"]
                for w in with_parts[1][0].snapshot["research_windows"]
            ],
            "before": len(before[1][0].snapshot["research_windows"]),
        }
    monkeypatch.setattr(researched_text, "MAX_PREPARED_TEXTS", 12)
    # KRI-1859: a part searched on its own keeps one window before the match gives one up (it
    # was searched because it would get one); the match always keeps at least one, and with room
    # its windows are as before.
    why = None
    if any(v["status"] != "ready" for v in squeezed.values()):
        why = f"a squeezed design failed the research: {squeezed}"
    elif any(len(v["offered"]) > held - 1 for held, v in squeezed.items()):
        why = f"more windows than the rows a design holds: {squeezed}"
    elif any("p3" not in v["offered"] for v in squeezed.values()):
        why = f"the match lost every window to the parts: {squeezed}"
    elif any(not {"p1", "p2"} <= set(squeezed[held]["offered"]) for held in (4, 5, 6)):
        why = f"a part searched on its own got no window with room for it: {squeezed}"
    elif not squeezed[6]["topic_same"]:
        why = f"with room the match's windows changed: {squeezed}"
    checks.append(_check("parts_keep_a_window_beside_the_match", why, squeezed))

    a_calls: list = []
    legacy_calls: list = []
    real_design = researched_text.research_text_design
    monkeypatch.setattr(researched_text, "research_text_design", lambda *_a: "A2")
    a_design, _c, a_searched, _r = run(writer=lambda c: _a_writer(a_calls))
    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", False)
    legacy, _c, _s, _r = run(writer=lambda c: _legacy_writer(legacy_calls))
    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", True)
    monkeypatch.setattr(researched_text, "research_text_design", real_design)
    a_rows, legacy_rows = _by_source(a_design), _by_source(legacy)
    why = None
    if a_design.status != "ready" or not a_calls or a_calls[0].text_design != "A2":
        why = f"A2 with part facts: {a_design.status} {a_design.reason}"
    elif set(a_rows) != {"topic", "p1", "p2"} or _items(a_rows["topic"]) - MATCH_ITEMS:
        why = f"A2 rows do not follow their parts: {sorted(a_rows)}"
    elif (
        _items(a_rows["p1"]) - SALZBURG_ITEMS or _items(a_rows["p2"]) - LINZ_CITY_ITEMS
    ):
        why = "an A2 part row sits off its part"
    elif (
        legacy.status != "ready"
        or not legacy_calls
        or legacy_calls[0].text_design is not None
    ):
        why = f"legacy with part facts: {legacy.status} {legacy.reason}"
    elif (
        not {"topic", "p1"} <= set(legacy_rows) <= {"topic", "p1", "p2"}
        or _items(legacy_rows["topic"]) - MATCH_ITEMS
    ):
        # Legacy offers no Linz window at all: its clips are too short alone, and every
        # longer window joins them to the stadium (two sources), so none is offered.
        why = f"legacy rows do not follow their parts: {sorted(legacy_rows)}"
    elif (
        _items(legacy_rows["p1"]) - SALZBURG_ITEMS
        or _items(legacy_rows.get("p2", [])) - LINZ_CITY_ITEMS
    ):
        why = "a legacy part row sits off its part"
    checks.append(
        _check(
            "every_design_keeps_part_facts_on_their_part",
            why,
            {
                "a2": _row_view(a_design),
                "legacy": _row_view(legacy),
                "searched": a_searched,
            },
        )
    )

    # Two parts asking the same words (KRI-1859: their city, month and what they show).
    tagged = researched_text.with_story_parts(snapshot, plan.story_parts, topic)
    asked = {row["part_id"]: row.get("query") for row in tagged["story_parts"]}
    twins = {
        **tagged,
        "story_parts": [
            {**row, "query": asked["p1"]} if row["part_id"] == "p2" else row
            for row in tagged["story_parts"]
        ],
    }
    chosen, skipped = researched_text._chosen_part_searches(twins, "B1")
    searches = {row["part_id"]: row.get("search") for row in chosen["story_parts"]}
    why = None
    if [topic_ for topic_ in searches.values() if topic_] != [PLACE_TOPICS["p1"]]:
        why = f"two parts asking the same words are searched twice: {searches}"
    elif [(r.part_id, r.outcome.value) for r in skipped] != [("p2", "same_query")]:
        why = f"the part not searched does not say why: {skipped}"
    checks.append(_check("one_search_per_topic", why, {"searches": searches}))
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--json", action="store_true", help="print the full report as JSON"
    )
    args = parser.parse_args(argv)
    _bootstrap()
    report = run()
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        for check in report["checks"]:
            line = f"{check['verdict']:13} {check['name']}"
            print(line + (f": {check['why']}" if check["why"] else ""))
            if check.get("detail"):
                print(
                    "              "
                    + json.dumps(check["detail"], ensure_ascii=False, default=str)
                )
    return 0 if report["summary"]["VERIFIED"] == len(report["checks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
