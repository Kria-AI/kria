#!/usr/bin/env python3
"""Prod thread b165db1a: a vlog of an away trip, with sourced details over every part of it.

    make kria-replay FIXTURE=fenerbahce-lask-part-research

The creator asked for a vlog of Fenerbahçe's away match at LASK with "details from the match",
over photos of her Salzburg arrival, the Christmas market, the Konditorei, the Linz streets and
the stadium. The match facts landed, and the trip before it stayed bare: "not giving any details
about the pregame visits doesn't follow my instructions". KRI-1857 searched a part of the day on
its own (dark, ``STORY_PART_RESEARCH_ENABLED``), and KRI-1859 lists why it could not be switched
on: an unbounded wait on a part's search, and searches paid before anyone knew a line could go
over the part. This draft adds a third: her own order played, so the plan had no story parts and
no part was ever searched.

The real worker plan (``preflight_montage_plan``, the footage and strategy of
``fenerbahce-lask-mixed-capture``) runs through the real ``research_preview.prepare`` and
``researched_text``. The topic search answers with its recorded prod answer and latency
(``fenerbahce-lask-research``); a part's search answers from hand-written stand-ins keyed by the
exact query it must send (``fenerbahce-lask-part-research``); the writer and the reviewer are
stubs that write one line per window offered, from that window's own facts. So this proves what is
searched, when, where its facts may go and how long it may wait; it does not prove the live writer
picks a good fact. No model call, no network.

Failure modes (written before the fix; each is a check below):

1. Her own order plays (a carried ledger order): the plan has no story parts, so no part is ever
   searched and the match facts may sit over Salzburg.
2. A part's search hangs: the turn waits on it with no bound and the match text never comes.
3. A part's search fails, finds nothing or is refused by the cost guard: more than that part is
   lost, or the reason is not recorded.
4. A part is searched although no window would carry its line (A designs hold 5
   captions; legacy windows join Linz to the stadium): a paid search for nothing.
5. The query is the phone's neighbourhood label, or a model's words (a shop's name, a person):
   facts about another place than the footage, or private detail sent to search.
6. Her words for a part come from an earlier turn's answer, not this request.
7. A part with no city or no public setting is searched for something the footage does not show.
8. Two parts ask the same words: one search paid twice.
9. A part's fact lands on another part, or the score lands before the match.
10. The hook over the opening part uses a part's fact its clips do not show (KRI-1901: her
    arrival, a parking lot, under the market's name): it names the occasion instead. With
    ``CREATOR_WORDS_TEXT_ENABLED`` a failed part search leaves that opening bare.
11. The cache key misses a part's query, so a result researched for other words is replayed.
12. With the switch off anything changes.

``--live`` (PAID, KRI-1859 rollout evidence): one ``prepare`` of the same plan with the switch on
and the real search, writer and reviewer, every call reserved under one test run id on the
development cost ledger (a scratch database whose name ends in ``_test``):

    cd src/apps/api && AI_COST_CONTROL_ENABLED=true AI_USAGE_ENVIRONMENT=development \
      AI_OPENAI_MONTHLY_BUDGET_USD=2 AI_OPENAI_EVALUATION_BUDGET_USD=2 \
      DATABASE_URL=postgresql://<you>@localhost:5432/<scratch>_test \
      .venv/bin/python ../../../scripts/kria/score_fenerbahce_lask_part_research.py --live \
      --test-run-id kri-1859-part-research-<date> --max-cost-usd 2 --approve-reservation

``--dry-run`` checks the same refusals and prints the searches the run would send, at no cost.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import sys
import threading
import time as real_time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
_REPLAY = API / "tests" / "fixtures" / "kria_replay"
FIXTURE = _REPLAY / "fenerbahce-lask-part-research" / "fixture.json"
RESEARCH = _REPLAY / "fenerbahce-lask-research" / "fixture.json"
TRIP = _REPLAY / "fenerbahce-lask-trip" / "fixture.json"
MIXED = REPO / "scripts" / "kria" / "score_fenerbahce_lask_mixed_capture.py"

DESIGNS = ("A2", "A3", "B1")
# Every run's research deadline is prod's background task's, `research_preview._TASK_BUDGET_S`
# (150 s, under its 170 s soft limit). A turn that researches inline gets its 200 s soft limit
# less `_COMPLETION_RESERVE_S` and planning, and starts only with `INLINE_MIN_S` left: 80 to
# 180 s. Live run kri-1901-part-fit-2026-12-23 ran on 130 s (150 s less the reserve, which the
# background task does not keep); at its 91.7 s, 150 s still leaves under `_CORRECTION_MIN_S`.
# Real seconds a run may take before it counts as stuck on a part's search.
_HANG_LIMIT_S = 15.0
# Real seconds a stub part search that answers at once may take to finish on a loaded machine;
# the wait counts in virtual time, so only a search that hangs is ever left late.
_REAL_PATIENCE_S = 10.0
_STADIUM = (
    "40374e8e",
    "7349",
    "7350",
    "v7351",
    "7355",
    "v7356",
    "7357",
    "2102e122",
    "5289c63b",
)
# What the stub writer puts over a part's window, from the part's own fact (by its words).
_PART_LINES = {
    "p1": {
        "A": [("Christkindlmarkt", "Salzburg's market since 1974", "1974")],
        "B": [
            ("", "Christkindlmarkt since 1974", "1974"),
            ("", "Around 100 market stands", "100 market"),
        ],
    },
    # KRI-1901: the Linz streets show red flares, so only the flares fact may go over them.
    "p2": {
        "A": [("Bengal flares", "Glare and dense smoke", "Bengal flares")],
        "B": [("", "Bengal flares glare and smoke", "Bengal flares")],
    },
}
_GOAL_LINES = [
    ("Guendouzi", "opened the scoring"),
    ("Adeniran", "equalised"),
    ("Greenwood", "restored the lead"),
    ("Lang", "secured the draw"),
]


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class Clock:
    """``time`` for research: the topic's search advances it by its recorded latency."""

    def __init__(self, now: float) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))

    def perf_counter(self) -> float:
        return self.now


class Trip:
    """The b165db1a item with the research ask, under one strategy, and its worker plan."""

    def __init__(
        self, mixed: Any, fixtures: dict, *, strategy: dict | None = None
    ) -> None:
        self.mixed = mixed
        self.fixtures = fixtures
        fx = fixtures["part"]
        trip_research = copy.deepcopy(fixtures["trip"]["brief"]["requirements"][0])
        trip_research.update(
            id="r3",
            description=fx["research"]["request_quote"],
            source_turn_id=fixtures["mixed"]["brief"]["requirements"][0][
                "source_turn_id"
            ],
        )
        trip_research["facts"]["research"] = dict(fx["research"])
        self.brief = mixed._brief(fixtures["mixed"], trip_research)
        self.case = mixed.Case(fixtures["mixed"], strategy=strategy, brief=self.brief)
        self.plan = self.case.render()
        self.short = self.case.short
        self.utterance = fixtures["mixed"]["creator_request"]

    def parts(self, plan: Any = None) -> list:
        plan = plan or self.plan
        return list(getattr(plan, "text_parts", None) or plan.story_parts)


class Run:
    """One ``research_preview.prepare`` of the draft, offline, on a virtual clock."""

    def __init__(self) -> None:
        self.prepared: Any = None
        self.error: str | None = None
        self.hung = False
        self.calls: list = []
        self.searched: list[tuple[str, float | None]] = []
        self.waits: list[float] = []
        self.hanging: list[str] = []
        # (topic, the exact prompt the search provider would be sent)
        self.prompts: list[tuple[str, str]] = []
        self.elapsed_s = 0.0
        self.search_phase_s = 0.0


def _topic_evidence(fixtures: dict) -> tuple[Any, float]:
    from app.schemas.research import ResearchEvidence

    row = next(
        run
        for run in fixtures["research"]["agent_runs"]
        if run["agent"] == "public_facts" and run.get("execution") == "3f215137#1"
    )
    evidence = ResearchEvidence.model_validate(
        {**row["evidence"], "search_entry_html": ""}
    )
    return evidence, row["latency_ms"] / 1000.0


def _fact_with(facts: list, words: str) -> str:
    return next(fact.id for fact in facts if words in fact.text)


def _writer(calls: list, design: str | None) -> Any:
    """One line per window offered (a design's ``max_captions``), each from its own facts: a
    part's window from that part's, every other window from the match's. The hook is the opening
    part's own line from the facts its clips show (``hook_window.fits``, KRI-1901), else it names
    the occasion."""
    from app.services.researched_text import DesignedCopyOutput

    def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
        calls.append(copy_input)
        facts = list(copy_input.evidence.facts)
        windows = copy_input.snapshot["research_windows"]
        if design is not None:
            windows = sorted(
                windows,
                key=lambda w: (w.get("part") or {}).get("topic_relevant", True),
            )[: copy_input.snapshot["max_captions"]]
        guide = design == "B1"
        used = {"p1": 0, "p2": 0}
        goal = 0
        captions = []
        for window in windows:
            part = window.get("part") or {}
            quote = next(
                (
                    row["text"][:24]
                    for row in window["seen"]
                    if len(row.get("text", "")) >= 4
                ),
                "stadium",
            )
            if part and not part["topic_relevant"]:
                own = [fact for fact in facts if fact.part_id == part["part_id"]]
                lines = _PART_LINES[part["part_id"]][
                    "B" if guide or design is None else "A"
                ]
                heading, text, words = lines[used[part["part_id"]] % len(lines)]
                used[part["part_id"]] += 1
                fact_id = _fact_with(own, words)
            else:
                heading, text = _GOAL_LINES[goal % len(_GOAL_LINES)]
                goal += 1
                fact_id = _fact_with(
                    facts, heading if heading != "Lang" else "Christoph Lang"
                )
                if guide or design is None:
                    heading, text = "", f"{heading} {text}"
            caption = {
                "heading": heading,
                "text": text,
                "window_id": window["id"],
                "evidence_ids": [fact_id],
                "visual_quote": quote,
                "scope": "context",
            }
            captions.append(caption)
        if design is None:
            return _legacy(captions, windows, facts)
        fits = (copy_input.snapshot.get("hook_window") or {}).get("fits") or []
        hook = (
            {"text": "Salzburg before kick-off", "evidence_ids": [fits[0]]}
            if fits
            else {"text": "Fenerbahçe away at LASK", "evidence_ids": [facts[0].id]}
        )
        return DesignedCopyOutput.model_validate({"hook": hook, "captions": captions})

    return write


def _legacy(captions: list[dict], windows: list[dict], facts: list) -> Any:
    """The legacy explanations: one per stretch of footage, labelled with a word of its fact."""
    import re

    from app.services.researched_text import ResearchCopyOutput

    by_id = {fact.id: fact for fact in facts}
    by_window = {window["id"]: window for window in windows}
    out: list[dict] = []
    spans: list[tuple[float, float]] = []
    for caption in captions:
        window = by_window[caption["window_id"]]
        if any(
            window["start_s"] < end and window["end_s"] > start for start, end in spans
        ):
            continue
        spans.append((window["start_s"], window["end_s"]))
        fact = by_id[caption["evidence_ids"][0]]
        label = min(re.findall(r"[A-ZÇ][\w’'-]{3,}", fact.text), key=len)
        line = caption["text"]
        while len(f"{label}: {line}") > window["max_characters"] and " " in line:
            line = line.split(" ", 1)[1]
        out.append(
            {
                "text": f"{label}: {line}",
                "window_id": window["id"],
                "media_ids": window["media_ids"],
                "evidence_ids": caption["evidence_ids"],
                "visual_quote": caption["visual_quote"],
                "scope": "context",
                "context_label": label,
            }
        )
    return ResearchCopyOutput.model_validate({"captions": out[:12]})


def _approve(*_a: Any, **_k: Any) -> Any:
    from app.services.researched_text import ResearchReviewOutput

    return ResearchReviewOutput(approved=True, reason="ok")


def prepare(
    monkeypatch: Any,
    trip: Trip,
    design: str | None,
    *,
    plan: Any = None,
    overrides: dict[str, Any] | None = None,
    utterance: str | None = None,
    deadline_s: float | None = None,
) -> Run:
    """``prepare`` for the draft in ``design`` (None: legacy explanations). A part's search is
    answered from the fixture by its exact query; ``overrides`` (query or ``"*"`` -> "hang", an
    exception) replace an answer. ``deadline_s``: the research deadline (default prod's
    background task's)."""
    from app.agents._runtime import RunContext, TerminalSchemaError
    from app.kria import research_preview
    from app.schemas.research import ResearchEvidence
    from app.services import phone_montage_preflight, researched_text

    fixtures = trip.fixtures
    answers = fixtures["part"]["part_searches"]
    overrides = overrides or {}
    topic = fixtures["part"]["research"]["topic"]
    evidence, topic_latency = _topic_evidence(fixtures)
    clock = Clock(1000.0)
    release = threading.Event()
    run = Run()

    def search(_self: Any, request: Any, ctx: Any = None) -> Any:
        run.searched.append((request.topic, getattr(ctx, "timeout_override_s", None)))
        run.prompts.append((request.topic, _self.render_prompt(request)))
        if request.topic == topic:
            clock.now += topic_latency
            run.search_phase_s = clock.now - 1000.0
            return evidence
        behaviour = overrides.get(request.topic, overrides.get("*"))
        if behaviour == "hang":
            run.hanging.append(request.topic)
            release.wait(_HANG_LIMIT_S * 2)
            raise TerminalSchemaError("released after the run")
        if isinstance(behaviour, BaseException):
            raise behaviour
        answer = answers["answers"].get(request.topic)
        if answer is None:
            raise TerminalSchemaError(f"no usable cited evidence for {request.topic!r}")
        return ResearchEvidence(
            facts=answer["facts"],
            retrieved_at=answers["retrieved_at"],
            search_entry_html="",
        )

    # The function itself, not an earlier run's wrapper (one check runs prepare many times).
    real_wait = getattr(researched_text, "_wait_for_parts", None)
    real_wait = getattr(real_wait, "real", real_wait)
    if real_wait is not None:

        def wait_for_parts(futures: list, timeout_s: float) -> tuple[set, set]:
            # Every search but a hanging one answers at once in virtual time: let it finish in
            # real time however slow the machine, then the hanging ones are late.
            run.waits.append(timeout_s)
            patience = real_time.monotonic() + _REAL_PATIENCE_S
            while True:
                done, late = real_wait(futures, 0.02)
                if len(late) <= len(run.hanging) or real_time.monotonic() > patience:
                    break
            if late:
                clock.now += timeout_s
            run.search_phase_s = clock.now - 1000.0
            return done, late

        wait_for_parts.real = real_wait  # type: ignore[attr-defined]
        monkeypatch.setattr(researched_text, "_wait_for_parts", wait_for_parts)
    monkeypatch.setattr(researched_text, "time", clock)
    monkeypatch.setattr(research_preview, "time", clock)
    monkeypatch.setattr(
        phone_montage_preflight,
        "preflight_montage_plan",
        lambda **_: (plan or trip.plan, {}),
    )
    monkeypatch.setattr(researched_text.GroundedResearchAgent, "run", search)
    monkeypatch.setattr(
        researched_text.ResearchCopyAgent, "run", _writer(run.calls, design)
    )
    monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", _approve)
    monkeypatch.setattr(
        "app.config.settings.informative_text_designs_enabled", design is not None
    )
    monkeypatch.setattr(researched_text, "research_text_design", lambda *_a: design)
    inputs = research_preview.ResearchInputs(
        creator_id=str(trip.mixed.CREATOR),
        thread_id="b165db1a",
        item_id="c91f28ce",
        edit_format="montage",
        brief=trip.brief,
        strategy=trip.case.strategy,
        media_snapshot={},
        creator_request=utterance if utterance is not None else trip.utterance,
        asked_on=fixtures["part"]["asked_on"],
    )
    ctx = RunContext(
        job_id="b165db1a",
        deadline_monotonic=clock.now + (deadline_s or research_preview._TASK_BUDGET_S),
    )
    out: dict[str, Any] = {}

    def body() -> None:
        try:
            out["prepared"] = research_preview.prepare(inputs, visuals=[], ctx=ctx)
        except Exception as exc:  # noqa: BLE001 - every failure is a check's finding
            out["error"] = f"{type(exc).__name__}: {exc}"

    worker = threading.Thread(target=body, daemon=True)
    started = real_time.monotonic()
    worker.start()
    worker.join(_HANG_LIMIT_S)
    run.hung = worker.is_alive()
    release.set()
    worker.join(5)
    run.prepared = out.get("prepared")
    run.error = out.get("error") or (
        f"still waiting on a part's search after {_HANG_LIMIT_S:.0f} s"
        if run.hung
        else None
    )
    run.elapsed_s = clock.now - 1000.0
    run.real_s = real_time.monotonic() - started
    return run


# -- reading a result -------------------------------------------------------------------------


def rows(trip: Trip, run: Run) -> list[dict]:
    prepared = run.prepared
    out = []
    for text in getattr(prepared, "texts", None) or []:
        owners = {fact.part_id or "topic" for fact in text.facts}
        out.append(
            {
                "text": text.text,
                "level": text.design.level if text.design else "explanation",
                "start_s": text.start_s,
                "end_s": text.end_s,
                "items": [trip.short.get(m, m[:8]) for m in text.media_ids],
                "source": owners.pop() if len(owners) == 1 else sorted(owners),
                "sources": [s.url for s in text.sources],
            }
        )
    return out


def by_source(view: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in view:
        out.setdefault(str(row["source"]), []).append(row)
    return out


def items(view: list[dict]) -> set[str]:
    return {item for row in view for item in row["items"]}


def receipts(run: Run) -> dict[str, dict]:
    return {
        r.part_id: r.model_dump(mode="json")
        for r in getattr(run.prepared, "part_searches", None) or []
    }


def part_queries(run: Run, topic: str) -> list[str]:
    return [query for query, _cap in run.searched if query != topic]


def offered_parts(run: Run) -> set[str]:
    """The parts off the topic the writer was offered a window over (a part's facts reach the
    writer only with a window of its own; the hook alone carries none)."""
    if not run.calls:
        return set()
    return {
        window["part"]["part_id"]
        for window in run.calls[0].snapshot["research_windows"]
        if window.get("part") and not window["part"]["topic_relevant"]
    }


def _check(name: str, why: str | None, detail: dict | None = None) -> dict:
    return {
        "name": name,
        "verdict": "VERIFIED" if why is None else "FAILED",
        "why": why,
        **({"detail": detail} if detail else {}),
    }


def _guarded(name: str, fn: Any) -> dict:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - a check that cannot run is a failed check
        return _check(name, f"could not run: {type(exc).__name__}: {exc}")


# -- the checks -------------------------------------------------------------------------------


def _part_lines_problem(
    trip: Trip, run: Run, expected: dict, design: str
) -> str | None:
    view = rows(trip, run)
    split = by_source(view)
    salzburg, linz = set(expected["parts"]["p1"]), set(expected["parts"]["p2"])
    if run.error or getattr(run.prepared, "status", None) != "ready":
        return (
            f"{design}: research {getattr(run.prepared, 'status', None)}: {run.error}"
        )
    if set(split) - {"topic", "p1", "p2"}:
        return f"{design}: a row cites facts of two sources: {sorted(split)}"
    hook = [row for row in view if row["level"] == "hook"]
    # KRI-1901: the opening is her arrival (a parking lot, a street, a Spar), not the market.
    if (
        not hook
        or hook[0]["source"] != "topic"
        or not set(hook[0]["items"]) <= salzburg
    ):
        return (
            f"{design}: the video does not open on the occasion over Salzburg: {hook}"
        )
    lines = [row for row in split.get("p1", []) if row["level"] != "hook"]
    if not lines or not items(lines) <= salzburg:
        return f"{design}: no Salzburg line after the hook, or one off the Salzburg footage"
    # The market's facts over the market photos only: never the Konditorei (1.2 s, too short
    # for a line of its own).
    if "7335" not in items(lines) or "baabdc96" in items(lines):
        return f"{design}: the market's line is not over the market photos alone"
    if not split.get("p2") or items(split["p2"]) != linz:
        return f"{design}: no line over the Linz streets, or one off them"
    topic = [row for row in split.get("topic", []) if row["level"] != "hook"]
    if not topic or not items(topic) <= set(_STADIUM):
        return f"{design}: the match facts are not exactly over the stadium"
    if any(not row["sources"] for row in view):
        return f"{design}: a row has no source"
    return None


def run_checks(monkeypatch: Any, mixed: Any, fixtures: dict) -> list[dict]:
    from app.config import settings
    from app.services import researched_text

    fx = fixtures["part"]
    expected = fx["expected"]
    topic = fx["research"]["topic"]
    recorded_strategy = copy.deepcopy(fixtures["mixed"]["creator_strategy"])
    stripped = {
        k: v for k, v in recorded_strategy.items() if k != "resolved_clip_intents"
    }
    monkeypatch.setattr(settings, "phone_text_styling_enabled", True)
    monkeypatch.setattr(settings, "story_parts_text_enabled", True)
    monkeypatch.setattr(settings, "story_part_research_enabled", False)
    off = Trip(mixed, fixtures)
    monkeypatch.setattr(settings, "story_part_research_enabled", True)
    trip = Trip(mixed, fixtures)
    strategies = {
        "recorded": trip,
        "order_row_removed": Trip(mixed, fixtures, strategy=stripped),
    }
    # The market photos read again as something else (every plan is built before any run: a run
    # stands in for the worker's planner).
    reread_fixture = copy.deepcopy(fixtures["mixed"])
    for row in reread_fixture["visuals"]:
        if trip.short.get(row["media_id"]) in ("7335", "7336", "7337", "7338"):
            row["analysis"]["subject"] = "castle courtyard in winter"
            row["analysis"]["description"] = (
                "A castle courtyard with stone walls in winter."
            )
    reread = Trip(mixed, {**fixtures, "mixed": reread_fixture})
    checks: list[dict] = []

    def parts_under_her_order() -> dict:
        parts = trip.parts()
        found = {part.part_id: trip.case.names(part.media_ids) for part in parts}
        why = None
        if trip.plan.ordering_basis != "attachment" or trip.plan.story_parts:
            why = f"her order no longer plays: {trip.plan.ordering_basis}"
        elif found != expected["parts"]:
            why = f"the footage's parts are not Salzburg, the Linz streets and the stadium: {found}"
        elif trip.plan.clip_ids != off.plan.clip_ids:
            why = "the footage's parts moved a clip"
        elif trip.plan.record() != off.plan.record():
            why = "the plan's record changed"
        return _check(
            "parts_found_under_her_order",
            why,
            {
                "basis": trip.plan.ordering_basis,
                "parts": found,
                "cities": {part.part_id: getattr(part, "city", None) for part in parts},
            },
        )

    checks.append(_guarded("parts_found_under_her_order", parts_under_her_order))

    def searches_name_the_footage() -> dict:
        from datetime import date

        ResearchRequest = researched_text.ResearchRequest

        run = prepare(monkeypatch, trip, "A2")
        queries = part_queries(run, topic)
        caps = [cap for query, cap in run.searched if query != topic]
        # What leaves the server for a part: the whole prompt, not only its query. It must be
        # the fixed instructions, today's date and the query, nothing else (no event window, no
        # quote of her request, no clip record).
        sent = [prompt for query, prompt in run.prompts if query != topic]
        fixed = researched_text.GroundedResearchAgent.render_prompt(
            None,
            ResearchRequest(
                topic="topic",
                request_quote="quote",
                today=date.fromisoformat(fx["asked_on"]),
            ),
        ).removesuffix('"topic"')
        extra = [
            prompt
            for prompt in sent
            if prompt
            not in {fixed + json.dumps(q, ensure_ascii=False) for q in queries}
        ]
        leaked = [w for w in expected["never_searched"] for p in sent if w in p]
        got = receipts(run)
        why = None
        if sorted(queries) != sorted(expected["queries"].values()):
            why = f"searched {queries}"
        elif len(sent) != len(queries) or extra:
            why = f"a part's search is sent more than its query and today: {extra}"
        elif leaked:
            why = f"a neighbourhood or a model's word reached the search: {leaked}"
        elif any(cap is None or cap > 55 for cap in caps):
            why = f"a part's search has no time limit of its own: {caps}"
        elif {k: (v["outcome"], v.get("facts")) for k, v in got.items()} != {
            "p1": ("found", 4),
            "p2": ("found", 5),
        }:
            why = f"the receipt is not both parts found (Linz's score dropped): {got}"
        return _check(
            "searches_name_what_the_footage_shows",
            why,
            {
                "queries": queries,
                "own_limit_s": caps,
                "receipt": got,
                "sent": [prompt.split("(UTC). ")[-1] for prompt in sent],
            },
        )

    checks.append(
        _guarded("searches_name_what_the_footage_shows", searches_name_the_footage)
    )

    def every_part_line() -> dict:
        seen = {}
        problems = []
        for design in DESIGNS:
            run = prepare(monkeypatch, trip, design)
            seen[design] = rows(trip, run)
            problems.append(_part_lines_problem(trip, run, expected, design))
        why = "; ".join(p for p in problems if p) or None
        return _check("every_part_carries_its_own_sourced_line", why, {"rows": seen})

    checks.append(_guarded("every_part_carries_its_own_sourced_line", every_part_line))

    def match_cost() -> dict:
        lost = {}
        for design in ("A2", "B1"):
            with_parts = prepare(monkeypatch, trip, design)
            without = prepare(monkeypatch, trip, design, overrides={"*": _refused()})
            lost[design] = (
                len(by_source(rows(trip, without)).get("topic", [])),
                len(by_source(rows(trip, with_parts)).get("topic", [])),
            )
        why = None
        if lost.get("A2", (0, 0))[1] < 1 or lost.get("B1", (0, 0))[1] < 1:
            why = f"the match lost every row to the parts: {lost}"
        return _check(
            "the_match_keeps_its_rows_beside_the_parts",
            why,
            {"topic_rows_without_and_with_parts": lost},
        )

    checks.append(_guarded("the_match_keeps_its_rows_beside_the_parts", match_cost))

    def searched_only_with_a_window() -> dict:
        found = {}
        problems = []
        for label, variant in strategies.items():
            for design in (*DESIGNS, None):
                run = prepare(monkeypatch, variant, design)
                queries = part_queries(run, topic)
                offered = offered_parts(run)
                searched_parts = {_part_of(query, expected) for query in queries}
                found[f"{label}/{design}"] = {
                    "searched": sorted(searched_parts),
                    "offered": sorted(offered),
                    "receipt": receipts(run),
                }
                if run.error:
                    problems.append(f"{label}/{design}: {run.error}")
                elif not queries and label == "recorded":
                    problems.append(f"{label}/{design}: no part was searched")
                elif unplaced := sorted(searched_parts - offered):
                    problems.append(
                        f"{label}/{design}: searched without a line: {unplaced}"
                    )
        legacy = found.get("recorded/None", {}).get("receipt", {}).get("p2", {})
        if not problems and legacy.get("outcome") != "no_window":
            problems.append(
                f"legacy: Linz's receipt does not say why it is bare: {legacy}"
            )
        return _check(
            "searched_only_where_a_line_can_go", "; ".join(problems) or None, found
        )

    checks.append(
        _guarded("searched_only_where_a_line_can_go", searched_only_with_a_window)
    )

    def hanging_part() -> dict:
        found = {}
        problems = []
        for label, variant in strategies.items():
            linz = expected["queries"]["p2"]
            overrides = {linz: "hang"} if label == "recorded" else {"*": "hang"}
            run = prepare(monkeypatch, variant, "A2", overrides=overrides)
            split = by_source(rows(variant, run))
            got = receipts(run)
            found[label] = {
                "real_s": round(run.real_s, 2),
                "search_phase_s": round(run.search_phase_s, 1),
                "waits_s": run.waits,
                "receipt": got,
                "sources": sorted(split),
            }
            if run.hung or run.error:
                problems.append(f"{label}: {run.error}")
            elif not split.get("topic"):
                problems.append(f"{label}: the match text was lost")
            elif label == "recorded" and ("p2" in split or "p1" not in split):
                problems.append(
                    f"{label}: more than Linz went bare, or Linz was written"
                )
            elif (
                label == "recorded" and got.get("p2", {}).get("outcome") != "timed_out"
            ):
                problems.append(f"{label}: Linz's receipt is not timed_out: {got}")
            elif run.search_phase_s > _topic_evidence(fixtures)[1] + 10.0 + 1e-6:
                problems.append(
                    f"{label}: waited {run.search_phase_s:.1f} s on the searches"
                )
        return _check(
            "a_hanging_part_search_never_holds_the_turn",
            "; ".join(problems) or None,
            found,
        )

    checks.append(_guarded("a_hanging_part_search_never_holds_the_turn", hanging_part))

    def one_part_fails() -> dict:
        from app.agents._runtime import TerminalSchemaError, TransientError

        salzburg = expected["queries"]["p1"]
        cases = {
            "service_error": TransientError("504 Gateway Timeout"),
            "refused": _refused(),
            "no_sources": TerminalSchemaError("no usable cited evidence"),
        }
        found = {}
        problems = []
        for outcome, exc in cases.items():
            if outcome == "no_sources":
                exc.__cause__ = researched_text.NoUsableSources("nothing cited")
            run = prepare(monkeypatch, trip, "A2", overrides={salzburg: exc})
            view = rows(trip, run)
            split = by_source(view)
            got = receipts(run)
            hook = [row for row in view if row["level"] == "hook"]
            found[outcome] = {"receipt": got, "sources": sorted(split), "hook": hook}
            if run.error or getattr(run.prepared, "status", None) != "ready":
                problems.append(f"{outcome}: research {run.error}")
            elif "p1" in split or set(split) != {"topic", "p2"}:
                problems.append(
                    f"{outcome}: not exactly Salzburg bare: {sorted(split)}"
                )
            elif got.get("p1", {}).get("outcome") != outcome:
                problems.append(f"{outcome}: the receipt says {got.get('p1')}")
            elif settings.creator_words_text_enabled:
                if hook:
                    problems.append(
                        f"{outcome}: with creator words on, a hook is placed over Salzburg: {hook}"
                    )
            elif not hook or researched_text._SCORE_IN_COPY.search(hook[0]["text"]):
                problems.append(
                    f"{outcome}: the hook over Salzburg is not the occasion: {hook}"
                )
            elif not items([r for r in split["topic"] if r["level"] != "hook"]) <= set(
                _STADIUM
            ):
                problems.append(f"{outcome}: the match facts left the stadium")
        return _check(
            "one_failed_part_leaves_only_that_part_bare",
            "; ".join(problems) or None,
            found,
        )

    checks.append(
        _guarded("one_failed_part_leaves_only_that_part_bare", one_part_fails)
    )

    def switch_off() -> dict:
        monkeypatch.setattr(settings, "story_part_research_enabled", False)
        try:
            run = prepare(monkeypatch, off, "A2", plan=off.plan)
        finally:
            monkeypatch.setattr(settings, "story_part_research_enabled", True)
        queries = part_queries(run, topic)
        dumped = run.prepared.model_dump(mode="json") if run.prepared else {}
        why = None
        if getattr(off.plan, "footage_parts", []) and not settings.creator_words_text_enabled:
            why = "switch off still finds the footage's parts"
        elif queries:
            why = f"switch off still searches parts: {queries}"
        elif "part_searches" in dumped:
            why = "switch off still writes a part receipt"
        return _check(
            "switch_off_unchanged", why, {"searched": [q for q, _ in run.searched]}
        )

    checks.append(_guarded("switch_off_unchanged", switch_off))

    def basis_keys_queries() -> dict:
        from app.kria.research_preview import analysis_basis

        def basis(plan: Any, request: str = trip.utterance) -> dict:
            from app.services import phone_montage_preflight

            monkeypatch.setattr(
                phone_montage_preflight,
                "preflight_montage_plan",
                lambda **_: (plan, {}),
            )
            return analysis_basis(
                creator_id="creator-1",
                edit_format="montage",
                brief=trip.brief,
                strategy=trip.case.strategy,
                media_snapshot={},
                visuals=[],
                creator_request=request,
            )

        plain = basis(trip.plan)
        moved = basis(reread.plan)
        monkeypatch.setattr(settings, "story_part_research_enabled", False)
        try:
            off_basis = basis(off.plan)
        finally:
            monkeypatch.setattr(settings, "story_part_research_enabled", True)
        topics = plain.get("part_topics")
        why = None
        if topics != [*expected["queries"].values(), expected["stadium_query"]]:
            why = f"the basis does not name every part's query: {topics}"
        elif moved.get("part_topics") == topics:
            why = "a new reading of the market photos leaves the cached search current"
        elif "part_topics" in off_basis:
            why = "switch off still moves the basis"
        return _check(
            "the_basis_keys_every_part_query",
            why,
            {"part_topics": topics, "after_reanalysis": moved.get("part_topics")},
        )

    checks.append(_guarded("the_basis_keys_every_part_query", basis_keys_queries))

    def her_words() -> dict:
        p1 = next(part for part in trip.parts() if part.part_id == "p1")
        slots = _part_slots(trip, p1)
        query = researched_text.part_search_query
        label = "Christmas market in Salzburg with Deniz"
        earlier = query(
            p1.model_copy(update={"creator_label": label}), slots, trip.utterance
        )
        typed = query(
            p1.model_copy(update={"creator_label": label}),
            slots,
            f"{trip.utterance}. {label}",
        )
        turkish_label = "Salzburg'da Noel pazarı"
        turkish = query(
            p1.model_copy(update={"creator_label": turkish_label}),
            slots,
            f"Maçtan önce {turkish_label} gezdim",
        )
        addressed = query(
            p1.model_copy(update={"creator_label": "market with @deniz"}),
            slots,
            "market with @deniz",
        )
        bare = expected["queries"]["p1"]
        why = None
        if earlier != bare:
            why = f"an earlier turn's words led the search: {earlier}"
        elif typed != f"{label}, {bare}":
            why = f"her words typed now did not lead the search: {typed}"
        elif turkish != f"{turkish_label}, {bare}":
            why = f"Turkish words typed now are not searched as written: {turkish}"
        elif addressed != bare:
            why = f"words with an address reached the search: {addressed}"
        return _check(
            "her_words_only_when_typed_in_this_request",
            why,
            {
                "earlier": earlier,
                "typed": typed,
                "turkish": turkish,
                "addressed": addressed,
            },
        )

    checks.append(_guarded("her_words_only_when_typed_in_this_request", her_words))

    def nothing_to_search() -> dict:
        p1 = next(part for part in trip.parts() if part.part_id == "p1")
        slots = _part_slots(trip, p1)
        query = researched_text.part_search_query
        no_city = query(p1.model_copy(update={"city": None}), slots, "")
        plain = [{**slot, "seen": {"text": "close-up of a hand"}} for slot in slots]
        no_setting = query(p1, plain, "")
        undated = query(
            p1.model_copy(update={"start_at": None, "end_at": None}), slots, ""
        )
        twins = _twins(researched_text, trip, topic)
        why = None
        if no_city is not None:
            why = f"a part with no city is searched: {no_city}"
        elif no_setting is not None:
            why = f"a part showing no public setting is searched: {no_setting}"
        elif undated != expected["queries"]["p1"].removesuffix(", December 2026"):
            why = f"an undated part is not searched without its month: {undated}"
        elif twins != {"p1": "searched", "p2": "same_query"}:
            why = f"two parts with the same words are searched twice: {twins}"
        return _check(
            "nothing_searched_the_footage_does_not_show",
            why,
            {
                "no_city": no_city,
                "no_setting": no_setting,
                "undated": undated,
                "twins": twins,
            },
        )

    checks.append(
        _guarded("nothing_searched_the_footage_does_not_show", nothing_to_search)
    )
    return checks


def _part_of(query: str, expected: dict) -> str:
    """The part a search was for: by its exact query, else by the city it names."""
    for part_id, wanted in expected["queries"].items():
        if query == wanted:
            return part_id
    return (
        "p1" if "Salzburg" in query else "p2" if "Linz" in query else f"other:{query}"
    )


def _twins(researched_text: Any, trip: Trip, topic: str) -> dict:
    """What becomes of the Linz streets' search when it asks Salzburg's words (B1)."""
    tagged = researched_text.with_story_parts(_model(trip), trip.parts(), topic)
    asked = {row["part_id"]: row.get("query") for row in tagged["story_parts"]}
    twins = {
        **tagged,
        "story_parts": [
            {**row, "query": asked["p1"]} if row["part_id"] == "p2" else row
            for row in tagged["story_parts"]
        ],
    }
    chosen, skipped = researched_text._chosen_part_searches(twins, "B1")
    out = {
        row["part_id"]: "searched" for row in chosen["story_parts"] if row.get("search")
    }
    out.update({r.part_id: r.outcome.value for r in skipped})
    return out


def _model(trip: Trip) -> dict:
    """The snapshot research reads for the trip's plan, before its parts are tagged."""
    from app.pipeline.guided_story import compile_proposal_execution_plan
    from app.services.creation_text_composition import (
        _lanes,
        creation_model_snapshot,
        snapshot_copy_constraints,
    )

    execution = compile_proposal_execution_plan(trip.plan.snapshot)
    texts, slots = _lanes(execution)
    return creation_model_snapshot(
        trip.plan.snapshot,
        texts=texts,
        slots=slots,
        constraints=snapshot_copy_constraints(trip.plan.snapshot, execution),
        text_requirements=None,
    )


def _part_slots(trip: Trip, part: Any) -> list[dict]:
    from app.services.researched_text import _part_members

    return _part_members(_model(trip), [part]).get(part.part_id, [])


def _refused() -> Any:
    from app.agents._runtime import AiBudgetExceededError

    return AiBudgetExceededError(
        scope="production",
        reset_at="2027-01-01T00:00:00Z",
        cached_behavior_available=False,
    )


def run() -> dict:
    mixed = _load("score_fenerbahce_lask_mixed_capture", MIXED)
    fixtures = {
        "part": json.loads(FIXTURE.read_text()),
        "mixed": json.loads(mixed.FIXTURE.read_text()),
        "research": json.loads(RESEARCH.read_text()),
        "trip": json.loads(TRIP.read_text()),
    }
    with mixed._prod_settings() as monkeypatch:
        checks = run_checks(monkeypatch, mixed, fixtures)
    summary = {"VERIFIED": 0, "FAILED": 0}
    for check in checks:
        summary[check["verdict"]] += 1
    return {"fixture": fixtures["part"]["source"], "checks": checks, "summary": summary}


# The live run's hard ceiling (tests/evals/README.md "Live-mode cost cap").
_LIVE_CAP_USD = 2.0
_LIVE_OUT = REPO / ".dev" / "part-research-live"


class _DryRun(Exception):
    pass


def _live_refusal(args: argparse.Namespace) -> str | None:
    import os

    if not args.dry_run and not args.approve_reservation:
        return "a paid run needs --approve-reservation"
    if not args.test_run_id:
        return "a paid run needs --test-run-id"
    if not 0 < args.max_cost_usd <= _LIVE_CAP_USD:
        return f"--max-cost-usd must be above 0 and at most {_LIVE_CAP_USD:.2f}"
    if os.environ.get("AI_COST_CONTROL_ENABLED", "").lower() != "true":
        return (
            "set AI_COST_CONTROL_ENABLED=true so every call is reserved on the ledger"
        )
    if os.environ.get("AI_USAGE_ENVIRONMENT") != "development":
        return "set AI_USAGE_ENVIRONMENT=development"
    database = os.environ.get("DATABASE_URL", "").split("?")[0]
    if not database.endswith("_test"):
        return "DATABASE_URL must name a scratch database ending in _test"
    if not args.dry_run and not os.environ.get("OPENAI_API_KEY"):
        return "the search needs OPENAI_API_KEY"
    for budget in ("AI_OPENAI_MONTHLY_BUDGET_USD", "AI_OPENAI_EVALUATION_BUDGET_USD"):
        # OpenAI is a credit provider: at the default of 0 the ledger refuses every search.
        if not args.dry_run and float(os.environ.get(budget) or 0) < args.max_cost_usd:
            return f"set {budget} to at least --max-cost-usd (OpenAI's credit budget)"
    if not args.dry_run and not os.environ.get("GEMINI_API_KEY"):
        return "the writer and the reviewer need GEMINI_API_KEY"
    return None


def _fact_row(fact: Any) -> dict:
    from urllib.parse import urlsplit

    return {
        "id": fact.id,
        "text": fact.text,
        "domains": sorted({urlsplit(s.url).hostname or s.url for s in fact.sources}),
    }


class _LiveTrace:
    """What a live run's calls were given and answered, kept whatever the result: each search's
    facts and source domains, the facts the writer was given by part, the writer's raw answers,
    each call's time taken and deadline left, and the part searches' receipts."""

    def __init__(self, researched_text: Any) -> None:
        self.rt = researched_text
        self.started = 0.0
        self.calls: list[dict] = []
        self.raw_answers: list[str] = []
        self.given: list | None = None
        self.part_searches: list | None = None

    def install(self, monkeypatch: Any) -> None:
        rt = self.rt
        for name, agent in (
            ("search", rt.GroundedResearchAgent),
            ("writer", rt.ResearchCopyAgent),
            ("review", rt.ResearchReviewAgent),
        ):
            monkeypatch.setattr(agent, "run", self._timed(name, agent.run))
        real_parse = rt.ResearchCopyAgent.parse
        real_revision = rt.run_researched_revision

        def parse(agent: Any, raw_text: str, copy_input: Any) -> Any:
            self.raw_answers.append(raw_text)
            return real_parse(agent, raw_text, copy_input)

        def revision(*args: Any, **kwargs: Any) -> Any:
            self.part_searches = kwargs.get("part_searches")
            return real_revision(*args, **kwargs)

        monkeypatch.setattr(rt.ResearchCopyAgent, "parse", parse)
        monkeypatch.setattr(rt, "run_researched_revision", revision)

    def _timed(self, name: str, real: Any) -> Any:
        def run(agent: Any, request: Any, ctx: Any = None) -> Any:
            began = real_time.monotonic()
            row: dict[str, Any] = {
                "call": name,
                "started_s": round(began - self.started, 1),
            }
            if name == "search":
                row["topic"] = request.topic
            elif name == "writer":
                row["correction"] = request.correction
                self.given = self.given or list(request.evidence.facts)
            self.calls.append(row)
            try:
                out = real(agent, request, ctx=ctx)
            except BaseException as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"[:500]
                raise
            finally:
                ended = real_time.monotonic()
                row["took_s"] = round(ended - began, 1)
                deadline = getattr(ctx, "deadline_monotonic", None)
                if deadline is not None:
                    row["left_s"] = round(deadline - ended, 1)
                    row["no_correction_time"] = (
                        deadline - ended < self.rt._CORRECTION_MIN_S
                    )
            if name == "search":
                row["facts"] = [_fact_row(fact) for fact in out.facts]
            elif name == "writer":
                row["answer"] = out.model_dump(mode="json")
            else:
                row.update(approved=out.approved, reason=out.reason)
            return out

        return run

    def report(self) -> dict:
        by_part: dict[str, list[dict]] = {}
        for fact in self.given or []:
            by_part.setdefault(fact.part_id or "topic", []).append(_fact_row(fact))
        writers = [row for row in self.calls if row["call"] == "writer"]
        return {
            "part_searches": [
                receipt.model_dump(mode="json") for receipt in self.part_searches or []
            ],
            "writer_facts": by_part,
            "writer_answers_raw": self.raw_answers,
            # The writer's first answer came with less than a correction needs: whatever its
            # checks refuse can no longer be asked again.
            "no_correction_time": bool(
                writers and writers[0].get("no_correction_time")
            ),
            "calls": self.calls,
        }


def live(args: argparse.Namespace) -> int:
    """One ``prepare`` of b165db1a's recorded plan with the switch on and the real agents (paid),
    or with every agent refused before any call (``--dry-run``)."""
    import os
    import time

    if refusal := _live_refusal(args):
        print(f"refused: {refusal}", file=sys.stderr)
        return 2
    for key, value in {
        "STORAGE_BUCKET": "offline-scorecard",
        "STORAGE_PROVIDER": "gcs",
    }.items():
        os.environ.setdefault(key, value)
    if str(API) not in sys.path:
        sys.path.insert(0, str(API))
    mixed = _load("score_fenerbahce_lask_mixed_capture", MIXED)
    fixtures = {
        "part": json.loads(FIXTURE.read_text()),
        "mixed": json.loads(mixed.FIXTURE.read_text()),
        "trip": json.loads(TRIP.read_text()),
        "research": json.loads(RESEARCH.read_text()),
    }
    with mixed._prod_settings() as monkeypatch:
        from app.agents._runtime import RunContext
        from app.config import settings
        from app.kria import research_preview
        from app.services import phone_montage_preflight, researched_text

        # As the replay above: the draft as the iPhone build that asked it would be stamped.
        monkeypatch.setattr(settings, "phone_text_styling_enabled", True)
        monkeypatch.setattr(settings, "story_parts_text_enabled", True)
        monkeypatch.setattr(settings, "story_part_research_enabled", True)
        monkeypatch.setattr(settings, "informative_text_designs_enabled", True)
        monkeypatch.setattr(
            researched_text, "research_text_design", lambda *_a: args.design
        )
        trip = Trip(mixed, fixtures)
        monkeypatch.setattr(
            phone_montage_preflight,
            "preflight_montage_plan",
            lambda **_: (trip.plan, {}),
        )
        searched: list[str] = []
        real_search = researched_text.GroundedResearchAgent.run

        topic = fixtures["part"]["research"]["topic"]

        def search(agent: Any, request: Any, ctx: Any = None) -> Any:
            searched.append(request.topic)
            if not args.dry_run:
                return real_search(agent, request, ctx=ctx)
            if request.topic == topic:  # recorded, so the part searches are all sent
                return _topic_evidence(fixtures)[0]
            raise _DryRun(request.topic)

        monkeypatch.setattr(researched_text.GroundedResearchAgent, "run", search)
        if args.dry_run:

            def refuse(*_a: Any, **_k: Any) -> Any:
                raise _DryRun("no model call in a dry run")

            monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", refuse)
            monkeypatch.setattr(researched_text.ResearchReviewAgent, "run", refuse)
        trace = _LiveTrace(researched_text)
        trace.install(monkeypatch)
        inputs = research_preview.ResearchInputs(
            creator_id=str(mixed.CREATOR),
            thread_id="b165db1a",
            item_id="c91f28ce",
            edit_format="montage",
            brief=trip.brief,
            strategy=trip.case.strategy,
            media_snapshot={},
            creator_request=trip.utterance,
            asked_on=fixtures["part"]["asked_on"],
        )
        ctx = RunContext(
            job_id=f"live:{args.test_run_id}",
            request_id=f"live:{args.test_run_id}",
            deadline_monotonic=time.monotonic() + research_preview._TASK_BUDGET_S,
            usage_purpose="live_eval",
            test_run_id=args.test_run_id,
            estimated_max_cost_usd=args.max_cost_usd,
            reservation_approved=not args.dry_run,
            # As the live evals (`eval_runner`): nothing leaves for a trace service.
            extra={"skip_langfuse_trace": True, "skip_agent_run_persist": True},
        )
        started = trace.started = time.monotonic()
        try:
            prepared = research_preview.prepare(inputs, visuals=[], ctx=ctx)
            error = None
        except Exception as exc:  # noqa: BLE001 - the report names it
            prepared, error = None, f"{type(exc).__name__}: {exc}"
        elapsed = time.monotonic() - started
    report = {
        "test_run_id": args.test_run_id,
        "dry_run": args.dry_run,
        "design": args.design,
        "searched": searched,
        "deadline_s": research_preview._TASK_BUDGET_S,
        "correction_min_s": researched_text._CORRECTION_MIN_S,
        "elapsed_s": round(elapsed, 1),
        "error": error,
        "prepared": prepared.model_dump(mode="json") if prepared is not None else None,
        # Kept whatever the result: a failed result carries none of this (live run
        # kri-1901-part-fit-2026-12-23 kept no fact, answer or receipt).
        **trace.report(),
    }
    if args.dry_run:
        print(
            json.dumps(
                {
                    k: report[k]
                    for k in ("design", "searched", "error", "part_searches")
                },
                ensure_ascii=False,
            )
        )
        return 0
    _LIVE_OUT.mkdir(parents=True, exist_ok=True)
    out = _LIVE_OUT / f"{args.test_run_id}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n")
    print(f"wrote {out}")
    refused = [
        row["part_id"] for row in report["part_searches"] if row["outcome"] == "refused"
    ]
    if refused:
        # The ledger refused a part's search: the run measured nothing for that part.
        print(f"the cost ledger refused the search of {refused}", file=sys.stderr)
        return 1
    return 0 if prepared is not None and prepared.status == "ready" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--json", action="store_true", help="print the full report as JSON"
    )
    parser.add_argument(
        "--live", action="store_true", help="PAID: the real agents, once"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="--live's checks, no call"
    )
    parser.add_argument("--test-run-id", default="")
    parser.add_argument("--max-cost-usd", type=float, default=0.0)
    parser.add_argument("--approve-reservation", action="store_true")
    parser.add_argument("--design", default="A2", choices=DESIGNS)
    args = parser.parse_args(argv)
    if args.live or args.dry_run:
        return live(args)
    # Offline env and blocked sockets for this process only: under pytest the wrapper blocks
    # sockets itself, and the test run's environment (DATABASE_URL) stays as it is.
    _load("score_fenerbahce_lask_mixed_capture", MIXED)._bootstrap()
    report = run()
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        for check in report["checks"]:
            line = f"{check['verdict']:9} {check['name']}"
            print(line + (f": {check['why']}" if check["why"] else ""))
    return 0 if report["summary"]["VERIFIED"] == len(report["checks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
