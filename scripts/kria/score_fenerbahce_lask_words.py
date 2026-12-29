#!/usr/bin/env python3
"""Scorecard for prod thread b165db1a (2026-12-19): on-screen text that does not match the footage.

The same away-match trip as b44103a6 (Salzburg Christmas market, Linz streets, the stadium), plus
an airport photo and five undated stadium photos. Her first message told the story: "Last week I
went to fenerbahce away against lask in champions league. Add details from the match and create a
vlog. Fast switch between images I first landed in Salzburg and took some of these pictures before
going to Linz for the game". The draft she saw opened on "Champions League in Linz" over Salzburg,
said nothing about Salzburg ("Not covered: Include details about landing and taking pictures in
Salzburg"), and proved two goal lines with a misread sign ("işlrımıelırvıeş", "LANDFRASSLER").

Why: her message wrote a clip-order ledger entry ("first|salzburg pictures"), so the worker's plan
carried an order, ``story_default_for`` was False and ``plan.story_parts`` empty. Research never
saw the parts (#2774 and #2775 never engaged), and the visual-quote check accepted any substring
of what the camera read.

This replays the REAL boundaries offline, no model call: the worker's montage plan over the
recorded ledger order, ``research_preview.prepare`` (search answered with the 8 recorded facts,
the writer a stub, the reviewer approving), and the recorded writer answer through
``designed_operations`` on the recorded writer slots (prod's exact windows).

Her words reach a part only as her answer to the story question (KRI-1816, ``choice_answers``
kind ``story_context``, read into ``StoryPart.creator_label``). Her typed message is never parsed
for them: the language policy (agents/DECISIONS.md 2026-10-21, guard
``test_kri667_no_new_intent_regexes``) leaves meaning to a model's structured field. So the
answered checks replay an answer for the parts (``HER_ANSWERS``) through the real planner, and
the unanswered ones replay her thread as recorded (no answer).

    cd src/apps/api && .venv/bin/python ../../../scripts/kria/score_fenerbahce_lask_words.py
    make kria-replay FIXTURE=fenerbahce-lask-words

The answer key (``SALZBURG`` ... ``FLAG``) is written by hand from the fixture: where each item was
filmed and what it shows. Never the planner's output.

Failure modes, written before the fix (each names the checks that cover it):

F1  Her own order hides the parts: a carried ledger order leaves research without parts, so facts
    and the hook land over Salzburg (main_hides_the_parts, parts_reach_the_text).
F2  Loose footage: undated photos in no part go bare even when they show the match, or match text
    lands on the airport (match_facts_stay_on_match_footage, unnamed_footage_stays_bare).
F3  An answer on the wrong part: Linz words over Salzburg, Salzburg words over Linz
    (salzburg_shows_her_words, linz_city_shows_her_words).
F4  Her typed message parsed for words: an instruction or a result in it shown as her story
    (only_her_answer: typed words alone make no row).
F5  A tap's echo or an AI paraphrase shown as her words ("Centred display serif", the brief's
    "Include details about landing") (only_her_answer).
F6  A part she said nothing about is guessed (unnamed_footage_stays_bare, only_her_answer).
F7  Two parts in one place (Innere Stadt and Froschberg are both Linz): her Linz words cover the
    stadium and push the facts off (linz_city_shows_her_words, match_facts_stay_on_match_footage).
F8  TR/EN: a Turkish answer shown translated (tr_answer_stays_turkish).
F9  No answer: the writer still hooks over Salzburg with match text (hook_is_not_match_text).
F10 Only the stadium answered: her words displace the facts there (only_the_stadium_named).
F11 Words too long for the window, or an answer the 80-character clean cut: shown cut
    (too_long_is_never_cut).
F12 A hook-only video or one part: rows appear anyway (one_part_changes_nothing).
F13 Switch off is not main: any byte of the writer input or the rows moves (main_* checks run with
    CREATOR_WORDS_TEXT_ENABLED=false).
F14 A misread sign proves a goal line, or a real sign ("DomQuartier Salzburg", "EUROPE" on two
    banners) is refused (misread_signs_refused, a_repeated_misread_loses_only_its_line).
F17 A running guide (B1) drops a misread line with fewer than 70 s left, then fails the whole
    research because that window has no line (b1_misread_without_time_loses_only_its_line).
F15 Approval breaks: her rows become selectable facts, vanish on a kept selection, or the render
    refuses to replay a row with no source (approval_keeps_her_words).
F16 Her words replace text or cover speech (never_covers_text_or_speech).

Checks (VERIFIED / NOT VERIFIED):

1.  main_hides_the_parts (red control): switch off, the capture stand-in still forms the day's
    parts, and the carried order leaves the plan with no story parts. The recorded ``before_ids``
    are the incident's card order; KRI-1871 now seats the undated photos inside those parts, so
    the card follows current main rather than that recording.
2.  main_writer_input_matches_prod (red control): switch off, the writer is offered prod's 8
    windows (same items), none tagged with a part, the hook over the 3 Salzburg photos with no part,
    at most 5 captions.
3.  main_rows_match_prod (red control): switch off, prod's writer answer on prod's writer slots
    places exactly the recorded rows, misread signs included.
4.  parts_reach_the_text: switch on, her thread as recorded: the footage parts reach research under
    the carried order and every window offered for facts is over match footage.
5.  match_facts_stay_on_match_footage: answered or not, every sourced row is over the stadium or
    the fans in the stands, both carry facts.
6.  hook_is_not_match_text: nothing sourced is over Salzburg and the writer is asked no hook,
    answered or not: the opening plays over a part the facts are not about.
7.  unnamed_footage_stays_bare: the airport, the stadium fence and the rest of Salzburg carry no
    row; unanswered, Salzburg after the hook and the Linz streets carry none either.
8.  salzburg_shows_her_words: answered, the hook over the 3 Salzburg photos is her Salzburg
    answer, hers (``origin: creator``).
9.  linz_city_shows_her_words: answered, her Linz answer sits over the two Linz street clips only.
10. approval_keeps_her_words: her rows are no fact to select, ride with a kept selection and go
    with a waiver. They are listed in the reply ("From your message"), never on the sources card
    (a row without a source turns the iPhone's fact pick off). The render's text replay puts
    them on the timeline where they were approved. Her thread as recorded (no hook, no row of
    hers), approved whole, replays every row where it was approved.
11. misread_signs_refused: the rule refuses "işlrımıelırvıeş", "LANDFRASSLER" and "116", keeps
    "EUROPE", "FENERBAHÇE LONDON", "LANDSTRASSLER" and "DomQuartier Salzburg"; prod's answer on
    prod's slots is refused naming the flag's misread.
12. a_repeated_misread_loses_only_its_line: a writer that repeats prod's answer loses the two
    misread lines and keeps the hook and the other three.
13. only_her_answer: her rows are her answers verbatim; her typed messages alone (her thread as
    recorded) make none.
14. tr_answer_stays_turkish: Turkish answers show word for word over the same parts.
15. only_the_stadium_named: an answer for the stadium alone makes no row; the facts stay.
16. too_long_is_never_cut: an answer longer than the hook is not cut and is not the hook; an
    answer as long as the clean cut is never shown.
17. one_part_changes_nothing: one part, or a video no longer than its hook: no part rows and
    no row of hers after the hook.
18. never_covers_text_or_speech: her Linz row is placed over a clear window, and skipped over
    a text bar already there (generated or hers) and over spoken words.
19. mixed_opening_stays_bare: a 3-clip opening that mixes Salzburg with the stadium asks no
    match hook, and her Salzburg words are not placed over the stadium.
20. misread_without_time_loses_only_its_line: with fewer than 70 s left, a misread quote drops
    only its line; the research stays ready.
21. b1_misread_without_time_loses_only_its_line: the same drop on a running guide (B1) leaves
    that window bare and the research ready, with the note that some clips have no sourced line.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
FIXTURE = API / "tests" / "fixtures" / "kria_replay" / "fenerbahce-lask-words" / "fixture.json"


def _trip_module() -> Any:
    path = REPO / "scripts" / "kria" / "score_fenerbahce_lask_trip.py"
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_trip", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The worker plan, the offline guard and the prod flag profile are the trip scorecard's.
_TRIP = _trip_module()
OfflineViolation = _TRIP.OfflineViolation
_bootstrap = _TRIP._bootstrap
_prod_settings = _TRIP._prod_settings


def name(media_id: str) -> str:
    """A short, stable name: the first uuid block of a photo or a clip's proxy."""
    text = str(media_id).removeprefix("asset-").removeprefix("visual-")
    return text.removeprefix("analysis-proxy-")[:8]


# Where each item was filmed and what it shows. Hand-written from the fixture.
SALZBURG = {"cc4fee11", "a3f081f3", "d76f1a73", "e071c4f0", "75c0d852", "30993567", "baabdc96"}
SALZBURG_OPENING = {"cc4fee11", "a3f081f3", "d76f1a73"}
LINZ_CITY = {"7E33F5C4", "F0E3BAE1"}  # red smoke and fireworks in the streets before the match
STADIUM = {"40374e8e", "999AAB05", "6d9827d4", "6019C841"}  # the stands at night
FANS = {"12a7713d", "7718d4f1", "2102e122", "5289c63b"}  # Fenerbahçe supporters, no capture time
AIRPORT = {"7b7ac30f"}  # a snowy terminal, no capture time
FLAG = {"2a49424a"}  # the stadium fence with a Turkish flag, no capture time
MATCH_ITEMS = STADIUM | FANS
HER_SALZBURG = "I first landed in Salzburg"
HER_LINZ = "Going to Linz for the game"
# Her answer to the story question, by the footage of the part it is for.
HER_ANSWERS = {frozenset(SALZBURG_OPENING): HER_SALZBURG, frozenset(LINZ_CITY): HER_LINZ}
# The lines the stub writer writes, in window order: prod's own (heading, detail, facts).
_PROD_LINES = [
    ("LASK", "Drew 2–2 with Fenerbahçe.", ["fact-0"]),
    ("Visitors", "Guendouzi scored.", ["fact-0", "fact-2"]),
    ("LASK", "Adeniran and Lang equalised.", ["fact-0", "fact-3", "fact-6"]),
    ("100th goal", "For Austrian clubs.", ["fact-4"]),
    ("Seven points", "LASK kept hopes alive.", ["fact-7"]),
]


def _check(name_: str, why: str | None, detail: dict | None = None) -> dict:
    return {
        "name": name_,
        "verdict": "NOT VERIFIED" if why else "VERIFIED",
        "why": why,
        **({"detail": detail} if detail else {}),
    }


def _switches(monkeypatch: Any, *, on: bool) -> None:
    monkeypatch.setattr("app.config.settings.creator_words_text_enabled", on)
    monkeypatch.setattr("app.config.settings.story_parts_order_enabled", True)
    monkeypatch.setattr("app.config.settings.story_parts_text_enabled", True)
    monkeypatch.setattr("app.config.settings.informative_text_designs_enabled", True)
    monkeypatch.setattr("app.config.settings.phone_text_styling_enabled", True)


def _plan(fixture: dict, answers: dict | None = None) -> Any:
    """The worker's plan of the draft, over the order her message wrote to the ledger, with her
    ``answers`` to the story question (``_answer``) in the strategy as the worker reads them."""
    strategy = copy.deepcopy(fixture["creator_strategy"])
    if answers:
        strategy["choice_answers"] = [_answer(fixture, answers)]
    return _TRIP._plan(
        fixture, carried=list(fixture["ledger_entry"]["after_ids"]), strategy=strategy
    )


def _answer(fixture: dict, answers: dict) -> dict:
    """The ``choice_answers`` row her answer records (``story_context_answer``): her words for each
    part of the day the question lists, keyed with that part's media."""
    from app.kria.brief import CreativeBrief
    from app.services.choice_questions import CONFLICT_STORY_CONTEXT
    from app.services.story_parts import ledger_base

    base = ledger_base(
        fixture["clip_assignments"],
        fixture["visuals"],
        facts_on=True,
        enabled=True,
        strategy=fixture["creator_strategy"],
        brief=CreativeBrief.model_validate(fixture["brief"]),
    )
    detail = {}
    for part in base.parts:
        names = {name(media_id) for media_id in part.media_ids}
        for items, words in answers.items():
            if names & items:
                detail[part.part_id] = words
                detail[f"{part.part_id}_media"] = " ".join(part.media_ids)
    return {"kind": CONFLICT_STORY_CONTEXT, "detail": detail}


def _evidence(fixture: dict) -> Any:
    from app.schemas.research import ResearchEvidence

    return ResearchEvidence.model_validate(
        {**fixture["recorded"]["evidence"], "search_entry_html": ""}
    )


def _writer(calls: list, fixture: dict):  # noqa: ANN202
    """A design writer: prod's hook when it is asked one, then prod's lines in order over the
    windows it is offered (one that does not fit its window is skipped). Each quotes prod's sign
    where the window shows it, else the window's description, as a writer told it misread a sign
    would."""
    from app.services.researched_text import DesignedCopyOutput

    recorded = fixture["recorded"]["written"]
    quotes = [caption["visual_quote"] for caption in recorded["captions"]]

    def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        snapshot = copy_input.snapshot
        offered = snapshot["research_windows"][: snapshot.get("max_captions") or None]
        captions = []
        for window, (heading, text, facts) in zip(offered, _PROD_LINES, strict=False):
            if len(heading) + len(text) > window["max_characters"]:
                continue
            seen = "\n".join(str(row.get("text", "")) for row in window["seen"])
            sign = next((quote for quote in quotes if quote in seen), None)
            quote = sign if sign and "misread" not in copy_input.correction else seen[:20]
            captions.append(
                {
                    "window_id": window["id"],
                    "heading": heading,
                    "text": text,
                    "evidence_ids": facts,
                    "visual_quote": quote,
                    "scope": "context",
                }
            )
        return DesignedCopyOutput.model_validate(
            {
                "hook": recorded["hook"] if snapshot.get("hook_window") else None,
                "captions": captions,
                "limitations": "",
                "unmet_requests": [],
            }
        )

    return write


def _prepare(monkeypatch: Any, fixture: dict, plan: Any, writer: Any) -> Any:
    """The pre-approval research (`research_preview.prepare`) over ``plan``."""
    from app.kria import research_preview
    from app.kria.brief import CreativeBrief
    from app.services import phone_montage_preflight, researched_text

    evidence = _evidence(fixture)
    monkeypatch.setattr(phone_montage_preflight, "preflight_montage_plan", lambda **_: (plan, {}))
    monkeypatch.setattr(
        researched_text.GroundedResearchAgent, "run", lambda _s, _r, ctx=None: evidence
    )
    monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", writer)
    monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", _TRIP._approve)
    return research_preview.prepare(
        research_preview.ResearchInputs(
            creator_id="creator-1",
            thread_id="thread-1",
            item_id="item-1",
            edit_format="montage",
            brief=CreativeBrief.model_validate(fixture["brief"]),
            strategy=fixture["creator_strategy"],
            media_snapshot={},
            creator_request=fixture["creator_request"],
        ),
        visuals=[],
    )


def _rows(prepared: Any) -> list[dict]:
    return [
        {
            "text": text.text,
            "origin": text.origin,
            "level": text.design.level if text.design else "line",
            "span": [text.start_s, text.end_s],
            "items": sorted(name(m) for m in text.media_ids),
        }
        for text in prepared.texts
    ]


def _hers(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["origin"] == "creator"]


def _sourced(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row["origin"] is None]


def _offered(copy_input: Any) -> list[dict]:
    return [
        {
            "id": row["id"],
            "items": [name(m) for m in row["media_ids"]],
            **({"part": row["part"]["part_id"]} if row.get("part") else {}),
        }
        for row in copy_input.snapshot["research_windows"]
    ]


def _recorded_snapshot(fixture: dict) -> dict:
    """What prod's writer read: its slots, windows and opening (no text bars, 24 s)."""
    slots = [
        {**slot, "duration_s": round(slot["output_end_s"] - slot["output_start_s"], 3)}
        for slot in fixture["recorded"]["writer_snapshot"]["slots"]
    ]
    return {"slots": slots, "text_bars": [], "total_duration_s": 24.0}


def _run_prod_answer(monkeypatch: Any, fixture: dict, *, on: bool) -> tuple[list | None, str]:
    from app.config import settings
    from app.services.researched_text import (
        DesignedCopyOutput,
        ResearchUnavailable,
        designed_operations,
    )

    was = settings.creator_words_text_enabled
    monkeypatch.setattr(settings, "creator_words_text_enabled", on)
    written = DesignedCopyOutput.model_validate(fixture["recorded"]["written"])
    try:
        ops, _bare = designed_operations(
            written,
            _evidence(fixture),
            _recorded_snapshot(fixture),
            fixture["creator_request"],
            fixture["recorded"]["text_design"],
        )
    except ResearchUnavailable as exc:
        return None, str(exc)
    finally:
        monkeypatch.setattr(settings, "creator_words_text_enabled", was)
    return [[op["text"], op["start_s"], op["end_s"]] for op in ops if op["op"] == "add_text"], ""


def _prod_rows(fixture: dict) -> list[list]:
    rows = []
    for row in fixture["recorded"]["preview"]["explanations"]:
        for line in row["text"].split("\n"):
            rows.append([line, row["start_s"], row["end_s"]])
    return rows


def run() -> dict:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    checks: list[dict] = []
    with _prod_settings() as monkeypatch:
        _switches(monkeypatch, on=False)
        checks.extend(_red_controls(monkeypatch, fixture))
        _switches(monkeypatch, on=True)
        checks.extend(_fixed_checks(monkeypatch, fixture))
        checks.extend(_quote_checks(monkeypatch, fixture))
        checks.extend(_variant_checks(monkeypatch, fixture))
        checks.append(_mixed_opening_check(fixture))
        checks.append(_misread_without_time_check(monkeypatch, fixture))
        checks.append(_b1_misread_without_time_check(monkeypatch, fixture))
    summary = {
        verdict: sum(c["verdict"] == verdict for c in checks)
        for verdict in ("VERIFIED", "NOT VERIFIED")
    }
    return {"fixture": "fenerbahce-lask-words", "checks": checks, "summary": summary}


def _red_controls(monkeypatch: Any, fixture: dict) -> list[dict]:
    """Checks 1 to 3: with the switch off the replay is the draft prod showed her."""
    from app.kria.brief import CreativeBrief
    from app.services.story_parts import ledger_base

    checks = []
    strategy = fixture["creator_strategy"]
    base = ledger_base(
        fixture["clip_assignments"],
        fixture["visuals"],
        facts_on=True,
        enabled=True,
        strategy=strategy,
        brief=CreativeBrief.model_validate(fixture["brief"]),
    )
    plan = _plan(fixture)
    why = None
    if len(base.parts) < 2:
        why = "the stand-in captures do not form the day's parts"
    elif plan.story_parts or plan.footage_parts:
        why = "the plan carries parts under her order"
    checks.append(
        _check(
            "main_hides_the_parts",
            why,
            {"parts": [p.label for p in base.parts], "basis": plan.ordering_basis},
        )
    )

    calls: list = []
    prepared = _prepare(monkeypatch, fixture, plan, _writer(calls, fixture))
    recorded = fixture["recorded"]["writer_snapshot"]
    why = None
    if not calls:
        why = f"research {prepared.status}: {prepared.reason}"
    else:
        snapshot = calls[0].snapshot
        offered = _offered(calls[0])
        hook = snapshot.get("hook_window") or {}
        if [row["items"] for row in offered] != [
            [name(m) for m in row["media_ids"]] for row in recorded["research_windows"]
        ]:
            why = "the windows differ from prod's"
        elif any("part" in row for row in offered) or "part" in hook:
            why = "a window or the hook carries a part"
        elif hook.get("media_ids") != recorded["hook_window"]["media_ids"]:
            why = "the hook is over other footage than prod's"
        elif snapshot.get("max_captions") != recorded["max_captions"]:
            why = f"max_captions {snapshot.get('max_captions')} != {recorded['max_captions']}"
        elif _hers(_rows(prepared)):
            why = "the switch off writes her words"
    checks.append(
        _check(
            "main_writer_input_matches_prod",
            why,
            {"windows": [row["items"] for row in _offered(calls[0])] if calls else None},
        )
    )

    rows, refused = _run_prod_answer(monkeypatch, fixture, on=False)
    checks.append(
        _check(
            "main_rows_match_prod",
            f"refused: {refused}"
            if rows is None
            else None
            if rows == _prod_rows(fixture)
            else "the rows differ from the recorded preview",
            {"rows": rows},
        )
    )
    return checks


def _fixed_checks(monkeypatch: Any, fixture: dict) -> list[dict]:
    """Checks 4 to 10: the footage parts, her answer and the facts over the right footage."""
    checks = []
    plan = _plan(fixture)
    calls: list = []
    prepared = _prepare(monkeypatch, fixture, plan, _writer(calls, fixture))
    rows = _rows(prepared)
    offered = _offered(calls[0]) if calls else []
    answered_plan = _plan(fixture, HER_ANSWERS)
    answered_calls: list = []
    answered = _prepare(monkeypatch, fixture, answered_plan, _writer(answered_calls, fixture))
    answered_rows = _rows(answered)

    why = None
    if prepared.status != "ready":
        why = f"research {prepared.status}: {prepared.reason}"
    elif len(plan.footage_parts) != 3:
        why = f"{len(plan.footage_parts)} footage parts, not Salzburg, Linz and the stadium"
    elif not all(row.get("part") for row in offered):
        why = "a window is not tagged with its part"
    elif any(set(row["items"]) - MATCH_ITEMS for row in offered):
        why = "a window offered for facts is over footage the match is not in"
    checks.append(_check("parts_reach_the_text", why, {"offered": offered}))

    why = None
    for label, sourced in (("unanswered", _sourced(rows)), ("answered", _sourced(answered_rows))):
        covered = {item for row in sourced for item in row["items"]}
        if not sourced:
            why = f"{label}: no sourced row"
        elif covered - MATCH_ITEMS:
            why = f"{label}: sourced rows over {sorted(covered - MATCH_ITEMS)}"
        elif not (covered & STADIUM and covered & FANS):
            why = f"{label}: the stadium or the fans in the stands carry no fact"
        if why:
            break
    checks.append(
        _check(
            "match_facts_stay_on_match_footage",
            why,
            {"unanswered": _sourced(rows), "answered": _sourced(answered_rows)},
        )
    )

    checks.append(_hook_check(rows, calls, answered_rows, answered_calls))

    bare = SALZBURG - SALZBURG_OPENING | AIRPORT | FLAG
    why = None
    if any(set(row["items"]) & bare for row in answered_rows):
        why = "answered: a row sits over the airport, the fence or Salzburg after the hook"
    elif any(set(row["items"]) & (bare | LINZ_CITY) for row in rows):
        why = "unanswered: a row sits over the Linz streets, the airport, the fence or Salzburg"
    checks.append(_check("unnamed_footage_stays_bare", why, {"unanswered": rows}))

    over_opening = [row for row in answered_rows if set(row["items"]) & SALZBURG_OPENING]
    why = None
    if [(r["text"], r["origin"], r["level"]) for r in over_opening] != [
        (HER_SALZBURG, "creator", "hook")
    ]:
        why = "the opening over Salzburg is not her answer as the hook"
    elif set(over_opening[0]["items"]) != SALZBURG_OPENING:
        why = "her Salzburg words sit over other footage"
    checks.append(_check("salzburg_shows_her_words", why, {"answered": answered_rows}))

    over_city = [row for row in answered_rows if set(row["items"]) & LINZ_CITY]
    why = None
    if [(r["text"], r["origin"]) for r in over_city] != [(HER_LINZ, "creator")]:
        why = "the Linz streets do not carry her Linz answer alone"
    elif set(over_city[0]["items"]) != LINZ_CITY:
        why = "her Linz words reach past the Linz streets"
    checks.append(_check("linz_city_shows_her_words", why, {"over_city": over_city}))

    checks.append(_approval_check(answered_plan, answered, plan, prepared))
    return checks


def _hook_check(rows: list, calls: list, answered_rows: list, answered_calls: list) -> dict:
    """Check 6: no match text over Salzburg, answered or not."""
    why = None
    if any(set(row["items"]) & SALZBURG for row in [*_sourced(rows), *_sourced(answered_rows)]):
        why = "a sourced row is over Salzburg"
    elif not calls or calls[0].snapshot.get("hook_window") is not None:
        why = "unanswered: the writer was asked for a hook over Salzburg"
    elif not answered_calls or answered_calls[0].snapshot.get("hook_window") is not None:
        why = "answered: the writer was asked for a hook over Salzburg"
    return _check(
        "hook_is_not_match_text",
        why,
        {
            "unanswered_opening": [r for r in rows if set(r["items"]) & SALZBURG_OPENING],
            "answered_opening": [r for r in answered_rows if set(r["items"]) & SALZBURG_OPENING],
        },
    )


def _quote_checks(monkeypatch: Any, fixture: dict) -> list[dict]:
    """Checks 11 and 12: a misread sign is no proof of what the picture shows."""
    from app.services import researched_text
    from app.services.researched_text import _misread_quote, design_windows

    checks = []
    snapshot = _recorded_snapshot(fixture)
    windows = {row["id"]: row for row in design_windows(snapshot, "A2")}
    by_item = {name(slot["media_id"]): slot for slot in snapshot["slots"]}

    def one(item: str) -> dict:
        slot = by_item[item]
        return {"seen": [slot.get("seen") or {}], "visible_text": [slot.get("visible_text")]}

    cases = {
        "işlrımıelırvıeş": (windows["window-5"], True),
        "LANDFRASSLER": (windows["window-7"], True),
        "116": (one("cc4fee11"), True),
        "EUROPE": (windows["window-3"], False),
        "FENERBAHÇE LONDON": (windows["window-4"], False),
        "LANDSTRASSLER": (windows["window-6"], False),
        "DomQuartier Salzburg": (one("75c0d852"), False),
    }
    got = {
        quote: _misread_quote(quote, window, fixture["creator_request"], [], snapshot)
        for quote, (window, _want) in cases.items()
    }
    rows, refused = _run_prod_answer(monkeypatch, fixture, on=True)
    why = None
    if any(got[quote] != want for quote, (_w, want) in cases.items()):
        why = "the rule judged a sign wrong"
    elif rows is not None or "işlrımıelırvıeş" not in refused:
        why = "prod's answer is not refused for the flag's misread"
    checks.append(_check("misread_signs_refused", why, {"misread": got, "refused": refused}))

    calls: list = []

    def repeat(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        return researched_text.DesignedCopyOutput.model_validate(fixture["recorded"]["written"])

    monkeypatch.setattr(
        researched_text.GroundedResearchAgent, "run", lambda *_a, **_k: _evidence(fixture)
    )
    monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", repeat)
    monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", _TRIP._approve)
    output = researched_text.run_researched_revision(
        researched_text.ResearchRequest(
            topic=fixture["recorded"]["research_topic"],
            request_quote=fixture["recorded"]["research_quote"],
        ),
        utterance=fixture["creator_request"],
        snapshot=_recorded_snapshot(fixture),
        text_design=fixture["recorded"]["text_design"],
    )
    texts = [op["text"] for op in output.ops if op["op"] == "add_text"]
    kept = [line for line in _prod_rows(fixture) if line[0] in texts]
    dropped = {"LASK", "Adeniran and Lang equalised.", "Seven points", "LASK kept hopes alive."}
    why = None
    if len(calls) != 2 or "misread" not in calls[1].correction:
        why = "the writer was not told the sign was misread"
    elif "Adeniran and Lang equalised." in texts or "LASK kept hopes alive." in texts:
        why = "a misread line was placed"
    elif len(texts) != 7:
        why = f"{len(texts)} rows kept, not the hook and three headed lines"
    checks.append(
        _check(
            "a_repeated_misread_loses_only_its_line",
            why,
            {"kept": kept, "dropped": sorted(dropped - set(texts))},
        )
    )
    return checks


def _variant_checks(monkeypatch: Any, fixture: dict) -> list[dict]:
    """Checks 13 to 18: what her answer may and may not become."""
    checks = []

    def rows_for(answers: dict | None) -> tuple[list[dict], list]:
        calls: list = []
        plan = _plan(fixture, answers)
        prepared = _prepare(monkeypatch, fixture, plan, _writer(calls, fixture))
        return _rows(prepared), calls

    answered, _ = rows_for(HER_ANSWERS)
    unanswered, _ = rows_for(None)
    hers = sorted(row["text"] for row in _hers(answered))
    why = None
    if hers != sorted(HER_ANSWERS.values()):
        why = "her rows are not her answers word for word"
    elif _hers(unanswered):
        why = "her typed message alone made rows of hers"
    checks.append(
        _check(
            "only_her_answer",
            why,
            {"answered": hers, "typed": fixture["typed_messages"], "unanswered": unanswered},
        )
    )

    salzburg_tr, linz_tr = "Önce Salzburg'a indim", "Maç için Linz'e geçtik"
    rows, _ = rows_for({frozenset(SALZBURG_OPENING): salzburg_tr, frozenset(LINZ_CITY): linz_tr})
    got = {row["text"]: set(row["items"]) for row in _hers(rows)}
    why = None
    if got.get(salzburg_tr) != SALZBURG_OPENING:
        why = "the Turkish Salzburg answer is not the hook over Salzburg"
    elif got.get(linz_tr) != LINZ_CITY:
        why = "the Turkish Linz answer is not over the Linz streets"
    checks.append(_check("tr_answer_stays_turkish", why, {"hers": sorted(got)}))

    rows, _ = rows_for({frozenset(STADIUM): "I watched Fenerbahce at the stadium with my brother"})
    why = None
    if _hers(rows):
        why = "her words about the stadium became a row"
    elif not any(set(row["items"]) & STADIUM for row in _sourced(rows)):
        why = "the stadium lost its facts"
    checks.append(_check("only_the_stadium_named", why, {"rows": rows}))

    from app.kria.story_context_ask import LABEL_CHARS

    # Longer than the 51 characters the hook holds; and one the clean cut at LABEL_CHARS.
    long_answer = "I first landed in Salzburg early on a snowy December morning with Deniz"
    rows, _ = rows_for({frozenset(SALZBURG_OPENING): long_answer})
    cut, _ = rows_for({frozenset(LINZ_CITY): "We walked to Linz " + "and walked " * 10})
    # This cut lands on a space, which the clean strips: 79 characters, still cut.
    on_space, _ = rows_for({frozenset(LINZ_CITY): "Then we walked on " * 5})
    hers = _hers(rows)
    why = None
    if any(row["text"] != long_answer for row in hers):
        why = "her words were cut"
    elif any(row["level"] == "hook" for row in hers):
        why = "an answer longer than the hook became the hook"
    elif _hers(cut) or _hers(on_space):
        why = f"an answer cut at {LABEL_CHARS} characters was shown"
    checks.append(
        _check(
            "too_long_is_never_cut",
            why,
            {"hers": hers, "cut": _hers(cut), "cut_on_space": _hers(on_space)},
        )
    )

    plan = _plan(fixture, HER_ANSWERS)
    checks.append(_one_part_check(monkeypatch, fixture, plan))
    checks.append(_never_covers_check(monkeypatch, fixture, plan))
    return checks


def _slot_id(snapshot: dict, short: str) -> str:
    for slot in snapshot.get("slots") or []:
        if name(slot["media_id"]) == short:
            return str(slot["media_id"])
    raise KeyError(short)


def _mixed_opening_check(fixture: dict) -> dict:
    """Check 19: a mixed opening asks no match hook and does not place her words over the neighbour."""
    from app.services.researched_text import (
        _hook_part,
        creator_hook,
        design_opening,
        off_topic_opening,
    )

    plan = _plan(fixture, HER_ANSWERS)
    snapshot = _tagged(fixture, plan, plan.footage_parts)
    opening = design_opening(snapshot)[0]
    if opening is None:
        return _check("mixed_opening_stays_bare", "the answered plan has no opening")
    salzburg = [_slot_id(snapshot, item) for item in ("a3f081f3", "cc4fee11")]
    stadium = _slot_id(snapshot, "40374e8e")
    mixed = [
        _hook_part(snapshot, {**opening, "media_ids": [*salzburg, stadium]}),
        _hook_part(snapshot, {**opening, "media_ids": [stadium, stadium, salzburg[0]]}),
    ]
    why = None
    detail = []
    for hook in mixed:
        asked = off_topic_opening(snapshot, hook)
        hers = creator_hook(snapshot, hook)
        detail.append(
            {
                "items": [name(media_id) for media_id in hook["media_ids"]],
                "topic_relevant": (hook.get("part") or {}).get("topic_relevant"),
                "off_topic": asked,
                "hers": None if hers is None else hers.get("text"),
            }
        )
        if not asked:
            why = "a mixed opening is still asked a match hook"
            break
        if hers is not None:
            why = "her words open a mixed opening"
            break
    all_salzburg = _hook_part(snapshot, opening)
    if why is None and creator_hook(snapshot, all_salzburg) is None:
        why = "an all-Salzburg opening no longer takes her words"
    return _check("mixed_opening_stays_bare", why, {"openings": detail})


def _misread_without_time_check(monkeypatch: Any, fixture: dict) -> dict:
    """Check 20: with no time for a correction, a misread quote loses only its line."""
    import time

    from app.agents._runtime import RunContext
    from app.services import researched_text

    calls: list = []

    def repeat(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        return researched_text.DesignedCopyOutput.model_validate(fixture["recorded"]["written"])

    monkeypatch.setattr(
        researched_text.GroundedResearchAgent, "run", lambda *_a, **_k: _evidence(fixture)
    )
    monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", repeat)
    monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", _TRIP._approve)
    why = None
    texts: list[str] = []
    try:
        output = researched_text.run_researched_revision(
            researched_text.ResearchRequest(
                topic=fixture["recorded"]["research_topic"],
                request_quote=fixture["recorded"]["research_quote"],
            ),
            utterance=fixture["creator_request"],
            snapshot=_recorded_snapshot(fixture),
            text_design=fixture["recorded"]["text_design"],
            ctx=RunContext(deadline_monotonic=time.monotonic() + 10),
        )
        texts = [op["text"] for op in output.ops if op["op"] == "add_text"]
    except researched_text.ResearchUnavailable as exc:
        why = f"research failed instead of dropping the misread line: {exc}"
    if why is None and len(calls) != 1:
        why = f"the writer was asked {len(calls)} times, not once"
    elif why is None and (
        "Adeniran and Lang equalised." in texts or "LASK kept hopes alive." in texts
    ):
        why = "a misread line was placed"
    elif why is None and "Drew 2–2 with Fenerbahçe." not in texts:
        why = "a confirmed line was lost with the misread one"
    return _check(
        "misread_without_time_loses_only_its_line",
        why,
        {"calls": len(calls), "texts": texts},
    )


def _b1_misread_without_time_check(monkeypatch: Any, fixture: dict) -> dict:
    """Check 21: on B1, a misread drop with no time for a correction leaves that window bare."""
    import time

    from app.agents._runtime import RunContext
    from app.services import researched_text

    recorded = fixture["recorded"]["written"]
    misread = {"işlrımıelırvıeş", "LANDFRASSLER"}
    calls: list = []

    def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        captions = []
        for window in copy_input.snapshot["research_windows"]:
            seen = "\n".join(str(row.get("text", "")) for row in window["seen"])
            quote = next((sign for sign in misread if sign in seen), seen[:20])
            captions.append(
                {
                    "window_id": window["id"],
                    "heading": "",
                    "text": "Fans in the stands.",
                    "evidence_ids": ["fact-0"],
                    "visual_quote": quote,
                    "scope": "context",
                }
            )
        return researched_text.DesignedCopyOutput.model_validate(
            {
                "hook": recorded["hook"] if copy_input.snapshot.get("hook_window") else None,
                "captions": captions,
                "limitations": "",
                "unmet_requests": [],
            }
        )

    monkeypatch.setattr(
        researched_text.GroundedResearchAgent, "run", lambda *_a, **_k: _evidence(fixture)
    )
    monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", write)
    monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", _TRIP._approve)
    why = None
    texts: list[str] = []
    notes = ""
    try:
        output = researched_text.run_researched_revision(
            researched_text.ResearchRequest(
                topic=fixture["recorded"]["research_topic"],
                request_quote=fixture["recorded"]["research_quote"],
            ),
            utterance=fixture["creator_request"],
            snapshot=_recorded_snapshot(fixture),
            text_design="B1",
            ctx=RunContext(deadline_monotonic=time.monotonic() + 10),
        )
        texts = [op["text"] for op in output.ops if op["op"] == "add_text"]
        notes = output.reply_notes
    except researched_text.ResearchUnavailable as exc:
        why = f"research failed instead of leaving the misread window bare: {exc}"
    if why is None and len(calls) != 1:
        why = f"the writer was asked {len(calls)} times, not once"
    elif why is None and texts.count("Fans in the stands.") != 6:
        why = f"expected 6 confirmed guide lines, got {texts.count('Fans in the stands.')}"
    elif why is None and "No sourced line for 2 of the clips." not in notes:
        why = f"the bare windows were not noted: {notes!r}"
    return _check(
        "b1_misread_without_time_loses_only_its_line",
        why,
        {"calls": len(calls), "texts": texts, "notes": notes},
    )


def _replayed(plan: Any, kept: Any) -> list[dict]:
    """The render's replay of the approved rows (the steps `compose_creation_text` runs)."""
    from app.pipeline.guided_story import compile_proposal_execution_plan
    from app.schemas.text_composition import TextCompositionProgram
    from app.services.creation_text_composition import (
        _digest,
        _lanes,
        replay_text_composition,
        snapshot_copy_constraints,
    )
    from app.services.researched_text import pinned_research_operations

    execution = compile_proposal_execution_plan(plan.snapshot)
    texts, slots = _lanes(execution)
    constraints = snapshot_copy_constraints(plan.snapshot, execution)
    ops = pinned_research_operations(
        kept, {"slots": slots, "text_bars": texts, "copy_constraints": constraints}
    )
    return replay_text_composition(
        execution, TextCompositionProgram(base_digest=_digest(texts, slots), operations=ops)
    )["text_elements"]


def _approval_check(plan: Any, prepared: Any, bare_plan: Any, bare: Any) -> dict:
    """Check 10: her rows through the creator's fact selection, the card, the reply and the
    render's replay of the approved rows; and her thread as recorded (no hook, no row of hers)
    approved whole and replayed."""
    from app.kria import research_preview

    hers = [text for text in prepared.texts if text.origin == "creator"]
    ids = research_preview.fact_ids(prepared)
    kept = research_preview.keep(prepared, ids[:1])
    waived = research_preview.keep(prepared, [])
    rendered = [
        (row["text"], row["start_s"], row["end_s"])
        for row in _replayed(plan, kept)
        if ((row.get("source_params") or {}).get("research") or {}).get("origin") == "creator"
    ]
    bare_kept = research_preview.keep(bare, research_preview.fact_ids(bare))
    bare_rendered = [
        (row["text"], row["start_s"], row["end_s"])
        for row in _replayed(bare_plan, bare_kept)
        if (row.get("source_params") or {}).get("research")
    ]
    payload = research_preview.preview_payload(prepared, with_ids=True)
    reply = research_preview.preview_lines(prepared)
    why = None
    if not hers:
        why = "no row of hers to approve"
    elif len(ids) != len(_sourced(_rows(prepared))) // 2:
        why = "her rows are offered as facts to keep or drop"
    elif [t for t in kept.texts if t.origin] != hers:
        why = "a kept selection loses her rows"
    elif not waived.waived or waived.texts:
        why = "keeping no fact does not waive the research"
    elif rendered != [(t.text, t.start_s, t.end_s) for t in hers]:
        why = "the render does not replay her rows where they were approved"
    elif any(not row["sources"] for row in payload["explanations"]):
        # A row without a source turns the iPhone's fact pick off (ResearchSelection.swift).
        why = "the sources card carries a row without a source"
    elif any(f"“{t.text}” · From your message" not in reply for t in hers):
        why = "the reply does not list her rows before she approves"
    elif bare_kept.waived or bare_rendered != [(t.text, t.start_s, t.end_s) for t in bare.texts]:
        why = "her thread as recorded, approved whole, does not replay its rows"
    elif any(t.origin or (t.design and t.design.level == "hook") for t in bare.texts):
        why = "her thread as recorded carries a hook or a row of hers"
    return _check(
        "approval_keeps_her_words",
        why,
        {
            "facts": len(ids),
            "hers": [t.text for t in hers],
            "rendered": rendered,
            "unanswered_rendered": len(bare_rendered),
        },
    )


def _tagged(fixture: dict, plan: Any, parts: list) -> dict:
    """The model snapshot `prepare` builds, tagged with ``parts`` (her answers on them)."""
    from app.services.researched_text import with_story_parts

    snapshot = _TRIP._model_snapshot(fixture, plan)
    return with_story_parts(snapshot, parts, fixture["recorded"]["research_topic"])


def _one_part_check(monkeypatch: Any, fixture: dict, plan: Any) -> dict:
    """Check 18: one part, or a video no longer than its hook, names nothing."""
    from app.services.researched_text import creator_hook, creator_windows, design_opening

    one = _tagged(fixture, plan, plan.footage_parts[:1])
    hook_only = _tagged(fixture, plan, plan.footage_parts)
    hook_only["slots"] = [
        slot for slot in hook_only["slots"] if name(slot["media_id"]) in SALZBURG_OPENING
    ]
    hook = {**design_opening(hook_only)[0], "part": None}
    why = None
    if "story_parts" in one or creator_hook(one, hook) is not None:
        why = "one part still tags the footage"
    elif creator_windows(hook_only, text_design="A2", hook=None):
        why = "a video no longer than its hook gets a row of hers after it"
    return _check("one_part_changes_nothing", why)


def _never_covers_check(monkeypatch: Any, fixture: dict, plan: Any) -> dict:
    """Check 19: her words never replace text, never cover protected text or speech."""
    from app.services.researched_text import creator_windows, with_creator_words

    snapshot = _tagged(fixture, plan, plan.footage_parts)
    found = [
        row
        for row in creator_windows(snapshot, text_design="A2", hook=None)
        if row["text"] == HER_LINZ
    ]
    if not found:
        return _check("never_covers_text_or_speech", "no window of hers over the Linz streets")
    [linz] = found
    bar = {"id": "her-title", "text": "Linz!", "start_s": linz["start_s"], "end_s": linz["end_s"]}

    def placed(**changes: Any) -> list[dict]:
        covered = {**copy.deepcopy(snapshot), **changes}
        return with_creator_words(
            [],
            covered,
            hook=None,
            windows=[linz],
            text_design="A2",
            request=fixture["creator_request"],
        )

    plain = placed()
    generated = placed(text_bars=[bar])
    protected = placed(text_bars=[bar], copy_constraints={"her-title": "Linz!"})
    spoken = placed(
        spoken_edit=True,
        captions={
            "cues": [{"text": "we made it", "start_s": linz["start_s"], "end_s": linz["end_s"]}]
        },
    )
    why = None
    if [op["text"] for op in plain] != [HER_LINZ]:
        why = "her Linz words are not placed over a clear window"
    elif generated or protected:
        why = "her words replace or cover text already over the Linz streets"
    elif spoken:
        why = "her words cover spoken words"
    return _check(
        "never_covers_text_or_speech",
        why,
        {"placed": len(plain), "over_text": len(generated), "over_speech": len(spoken)},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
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
                    "              " + json.dumps(check["detail"], ensure_ascii=False, default=str)
                )
    return 0 if report["summary"]["VERIFIED"] == len(report["checks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
