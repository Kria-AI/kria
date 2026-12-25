#!/usr/bin/env python3
"""Prod thread b165db1a: researched match text stranded the creator for eight minutes.

    make kria-replay FIXTURE=fenerbahce-lask-research

The recorded research agents' answers, latencies and errors (``tests/fixtures/kria_replay/
fenerbahce-lask-research/fixture.json``) replay through the real ``research_preview``
(``with_research``, ``run_task_body``, ``prepare``), ``researched_text`` and the agent runtime's
retry and deadline handling, on a virtual clock. The footage is the trip fixture's (the same match
day); the recorded copy is laid over its windows in order. No model call, no network.

Failure modes (written before the fix; each is a check below or a red control):

1. search ok, writer answer malformed (prod 05:31:18, ``visual_quote: "TO"``): the reply said "no
   usable cited facts" although the search returned 9.
2. search ok, writer ok, reviewer rejects late in the turn: the correction round starts with no
   time left, dies at the deadline, and the whole search restarts in the background.
3. a background task with no deadline of its own is killed by Celery's soft limit mid-call;
   the timeout is never cached, so the next run starts over (8 minutes in all).
4. deadline hit mid-stage, retries exhausting (504s): no cap on how often research restarts.
5. reviewer rejects x N for a qualifier the creator never asked for (a recap is not a record).
6. the correction writes a running score ("1-0 up") no cited fact states: the final round fails
   on a number.
7. any research failure holds the draft back: no approvable draft, only a "simpler version" card.
8. the creator says "Make it without these": research runs again anyway.
9. an edit request while an approval is pending cancels it; the next hold says "Your current
   draft is unchanged" though nothing is left to approve.
10. two concurrent candidates: a steered-away turn's research keeps going and its background
    task approves copy after the newer turn already replied.
11. zero facts / one fact: a search that cites nothing is a true "no sources" limit.
12. a non-English creator: every failure line is localized copy, never the English internals.

Red controls feed the recorded prod replies and timings to the same checkers and expect them to
fail there.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import importlib.util
import json
import sys
import uuid
from dataclasses import field, make_dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
FIXTURE = (
    API
    / "tests"
    / "fixtures"
    / "kria_replay"
    / "fenerbahce-lask-research"
    / "fixture.json"
)
TRIP = REPO / "scripts" / "kria" / "score_fenerbahce_lask_trip.py"

# The turn bounds the fix promises: one inline run when research finishes or fails, and
# inline + one background retry + the turn that drafts it when the provider stalls.
_TURN_BOUND_S = 180.0
_STALL_BOUND_S = 400.0
_INTERNALS = (
    "no usable cited facts",
    "Research needs correction",
    "states numbers its cited facts do not",
    "not well formed",
    "max_attempts",
    "deadline exhausted",
)
_SPEC_TIMEOUT = {"search": 55.0, "writer": 60.0, "review": 45.0}


def _trip() -> Any:
    spec = importlib.util.spec_from_file_location("score_fenerbahce_lask_trip", TRIP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _at(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


# -- the virtual clock and the Redis it gates ----------------------------------------------------


class Clock:
    """``time`` for the agent runtime and research: sleeping advances it."""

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


class TimedRedis:
    """The research cache, in-flight markers and anchors, each value valid over a span of the
    virtual clock: the background task writes "in the future" of the turn reading it."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.spans: dict[str, list[list]] = {}

    def _value(self, key: str) -> Any:
        now = self.clock.now
        for start, end, value in self.spans.get(key, []):
            if start <= now < end:
                return value
        return None

    def get(self, key: str) -> Any:
        return self._value(key)

    def exists(self, key: str) -> int:
        return int(self._value(key) is not None)

    def set(
        self, key: str, value: Any, ex: int | None = None, nx: bool = False
    ) -> bool | None:
        if nx and self._value(key) is not None:
            return None
        self._close(key)
        raw = value.encode() if isinstance(value, str) else value
        self.spans.setdefault(key, []).append([self.clock.now, float("inf"), raw])
        return True

    def delete(self, key: str) -> int:
        return int(self._close(key))

    def incr(self, key: str) -> int:
        value = int(self._value(key) or 0) + 1
        self.set(key, str(value))
        return value

    def expire(self, key: str, seconds: int) -> bool:
        return True

    def _close(self, key: str) -> bool:
        closed = False
        for span in self.spans.get(key, []):
            if span[0] <= self.clock.now < span[1]:
                span[1] = self.clock.now
                closed = True
        return closed


# -- the recorded provider ---------------------------------------------------------------------


class Recorded:
    """Answers each research call with the next recorded run of that agent, after its recorded
    latency on the virtual clock. A call the shared deadline or Celery's soft limit cuts off
    ends there, as it did in prod."""

    def __init__(self, clock: Clock, queues: dict[str, list[dict]]) -> None:
        self.clock = clock
        self.queues = queues
        self.hard_stop = float("inf")
        self.calls: list[tuple[str, float, str]] = []
        self._sticky: tuple[str, str] | None = None

    def client(self, role: str) -> Any:
        from app.agents._runtime import ModelClient, ModelInvocation

        recorded = self

        class _Client(ModelClient):
            def invoke(self, *, model: str, prompt: str, **kwargs: Any) -> Any:
                actual = role
                if role == "copy":
                    actual = (
                        "review"
                        if "Review proposed on-screen captions" in prompt
                        else "writer"
                    )
                raw = recorded.answer(
                    actual, prompt, float(kwargs.get("timeout_s") or 0)
                )
                return ModelInvocation(raw_text=raw)

        return _Client()

    def answer(self, role: str, prompt: str, timeout_s: float) -> str:
        from app.agents._runtime import (
            ProviderDeadlineExceededError,
            ProviderOutcomeUnknownError,
            TransientError,
        )

        if self._sticky is not None and self._sticky[0] == role:
            raise TransientError(self._sticky[1])
        self._sticky = None
        if not self.queues.get(role):
            raise AssertionError(f"no recorded {role} answer left")
        row = self.queues[role][0]
        latency = row["latency_ms"] / 1000.0
        if row["outcome"] == "terminal_schema":
            # The runtime asks again on a malformed answer: the recorded run's attempts share
            # its latency, and each gets the same answer.
            left = row.setdefault("_left", row.get("attempts", 1))
            latency /= row.get("attempts", 1)
            row["_left"] = left - 1
            if row["_left"] <= 0:
                self.queues[role].pop(0)
        else:
            self.queues[role].pop(0)
        start = self.clock.now
        bound_by_turn = timeout_s and timeout_s < _SPEC_TIMEOUT[role] - 1e-6
        if bound_by_turn and latency > timeout_s:
            self.clock.now = start + timeout_s
            self.calls.append((role, self.clock.now, "deadline"))
            raise ProviderDeadlineExceededError(f"{role}: shared deadline")
        if start + latency > self.hard_stop:
            self.clock.now = self.hard_stop
            self.calls.append((role, self.clock.now, "soft_time_limit"))
            raise ProviderOutcomeUnknownError(f"{role}: SoftTimeLimitExceeded")
        self.clock.now = start + latency
        self.calls.append((role, self.clock.now, row["outcome"]))
        if row["outcome"] == "terminal_transient":
            self._sticky = (role, f"{role}: 504 Gateway Timeout")
            raise TransientError(f"{role}: 504 Gateway Timeout")
        if row["outcome"] == "terminal_unknown":
            raise ProviderOutcomeUnknownError(f"{role}: outcome unknown")
        if role == "search":
            return json.dumps({**row["evidence"], "search_entry_html": ""})
        if role == "review":
            return json.dumps(row["verdict"])
        if row["outcome"] == "terminal_schema":
            return row["raw_text"]
        return json.dumps(row["answer"])


# -- the turn, on the virtual clock --------------------------------------------------------------


# The fields `research_preview.with_research` reads and writes on a planned draft (a dataclass:
# it `replace`s them). Built at run time: a scorecard loaded by path has no module to annotate in.
_Planned = make_dataclass(
    "_Planned",
    [
        ("plan", object),
        ("continuable", bool, field(default=False)),
        ("continue_reason", str, field(default="")),
        ("prepared_research", object, field(default=None)),
        ("prepared_research_terms", object, field(default=None)),
        ("research_enqueue", object, field(default=None)),
    ],
)


class Replay:
    """One recorded turn through ``with_research`` and the background task, offline."""

    def __init__(
        self, monkeypatch: Any, fixture: dict, trip: Any, trip_fixture: dict
    ) -> None:
        self.monkeypatch = monkeypatch
        self.fixture = fixture
        self.trip = trip
        self.trip_fixture = trip_fixture

    def run(
        self,
        *,
        turn: str,
        rows: list[dict],
        footage_of: str,
        started_at: float,
        planning_s: list[float],
        cancelled_at: float | None = None,
        language: str | None = None,
    ) -> dict:
        from app.agents import _runtime
        from app.kria import research_preview
        from app.kria.brief import CreativeBrief
        from app.services import (
            creation_text_composition,
            phone_montage_preflight,
            researched_text,
        )
        from app.tasks import kria_runtime

        mp = self.monkeypatch
        clock = Clock(started_at)
        redis = TimedRedis(clock)
        brief = CreativeBrief.model_validate(self._brief(turn))
        strategy = self._strategy()
        plan = self.trip._plan(self.trip_fixture, brief=brief, strategy=strategy)
        found = research_preview.research_requirement(brief)
        recorded = Recorded(
            clock=clock, queues={"search": [], "writer": [], "review": []}
        )
        for row in rows:
            role = {
                "public_facts": "search",
                "caption_binding": "writer",
                "claim_review": "review",
            }[row["agent"]]
            recorded.queues[role].append(copy.deepcopy(row))
        footage = self.fixture["footage"][footage_of]
        found_facts = next(
            (len(row["evidence"]["facts"]) for row in rows if row.get("evidence")), 0
        )
        mp.setattr(_runtime, "time", clock)
        mp.setattr(research_preview, "time", clock)
        if hasattr(researched_text, "time"):
            mp.setattr(researched_text, "time", clock)
        mp.setattr("app.config.settings.ai_cost_control_enabled", False)
        mp.setattr("app.config.settings.kria_research_preview_enabled", True)
        mp.setattr("app.config.settings.story_parts_order_enabled", False)
        # Prod wrote design copy (A3, the centred display serif the creator picked).
        mp.setattr("app.config.settings.informative_text_designs_enabled", True)
        mp.setattr("app.config.settings.phone_text_styling_enabled", True)
        mp.setattr(researched_text, "research_text_design", lambda *_a: "A3")
        mp.setattr(research_preview, "_redis", lambda: redis)
        mp.setattr(
            phone_montage_preflight, "preflight_montage_plan", lambda **_: (plan, {})
        )
        mp.setattr(
            researched_text, "ResearchSearchClient", lambda: recorded.client("search")
        )
        mp.setattr(researched_text, "default_client", lambda: recorded.client("copy"))
        # The footage the writer read in prod (its windows and on-screen text), as research sees it.
        mp.setattr(
            creation_text_composition,
            "creation_model_snapshot",
            lambda *_a, **_k: copy.deepcopy(footage),
        )
        mp.setattr(researched_text, "with_story_parts", lambda snapshot, *_a: snapshot)
        mp.setattr(research_preview, "visuals_for_task", lambda _inputs: [])
        mp.setattr(research_preview, "_with_arguments", lambda planned, _args: planned)
        request = self.fixture["requests"][self.fixture["turn_requests"][turn]]
        inputs = research_preview.ResearchInputs(
            creator_id=str(uuid.uuid4()),
            thread_id="b165db1a",
            item_id=str(uuid.uuid4()),
            edit_format="montage",
            brief=brief,
            strategy=strategy,
            media_snapshot={},
            creator_request=request,
            language=language,
            asked_on="2026-12-19",
        ).with_visuals([])
        mp.setattr(research_preview, "load_inputs_sync", lambda *_a, **_k: (inputs, []))
        mp.setattr(
            research_preview,
            "_creator_left_out",
            lambda *_a, **_k: False,
            raising=False,
        )
        enqueued: list[tuple[float, dict]] = []
        mp.setattr(
            kria_runtime.prepare_kria_research,
            "apply_async",
            lambda args, **_k: enqueued.append((clock.now, args[0])),
        )
        turn_id = uuid.uuid4()
        planned = _Planned(
            plan=SimpleNamespace(
                mode="act",
                intents=[
                    SimpleNamespace(tool_name="draft.apply_strategy", arguments={}),
                    SimpleNamespace(tool_name="approval.request", arguments={}),
                ],
            )
        )
        max_runs = int(self.fixture["limits"]["auto_continue_max_runs"])
        soft = float(self.fixture["limits"]["run_kria_turn_soft_s"])
        tasks: list[dict] = []
        epoch = 0
        outcome = "drafted"
        result = None
        while True:
            epoch += 1
            turn_started = clock.now
            clock.now += planning_s[min(epoch, len(planning_s)) - 1]
            recorded.hard_stop = turn_started + soft
            kwargs = {"turn_id": turn_id, "deadline": turn_started + soft}
            try:
                got = research_preview.with_research(
                    planned, {}, **kwargs, last_run=epoch >= max_runs
                )
            except TypeError:
                got = research_preview.with_research(planned, {}, **kwargs)
            self._run_tasks(enqueued, tasks, recorded, clock)
            lost = cancelled_at is not None and clock.now >= cancelled_at
            if got.continuable:
                if lost:
                    outcome = "lost"
                    break
                if epoch >= max_runs:
                    outcome = "exhausted"
                    break
                if got.research_enqueue is not None:
                    research_preview.enqueue(got.research_enqueue)
                    self._run_tasks(enqueued, tasks, recorded, clock)
                clock.now += float(self.fixture["limits"]["continue_countdown_s"])
                continue
            result = got.prepared_research
            if lost:
                outcome = "lost"
            break
        approved_after_cancel = False
        if cancelled_at is not None:
            for task in tasks:
                if task["status"] == "ready" and task["finished_at"] > cancelled_at:
                    approved_after_cancel = True
        return {
            "turn": turn,
            "outcome": outcome,
            "epochs": epoch,
            "wall_s": round(clock.now - started_at, 1),
            "prepared": result,
            "tasks": tasks,
            "calls": [
                (role, round(at - started_at, 1), how)
                for role, at, how in recorded.calls
            ],
            "approved_after_cancel": approved_after_cancel,
            "requirement": found[0],
            "brief": brief,
            "strategy": strategy,
            "evidence_facts": found_facts,
        }

    def _run_tasks(
        self, enqueued: list, tasks: list, recorded: Recorded, clock: Clock
    ) -> None:
        from app.kria import research_preview

        while enqueued:
            at, payload = enqueued.pop(0)
            turn_now, turn_stop = clock.now, recorded.hard_stop
            clock.now = at
            recorded.hard_stop = at + float(
                self.fixture["limits"]["prepare_kria_research_soft_s"]
            )
            status = research_preview.run_task_body(payload)
            tasks.append(
                {"enqueued_at": at, "finished_at": clock.now, "status": status}
            )
            clock.now, recorded.hard_stop = turn_now, turn_stop

    def _brief(self, turn: str) -> dict:
        """The trip brief with the research ask worded as b165db1a's (r1 there, r3 here)."""
        brief = copy.deepcopy(self.trip_fixture["brief"])
        research = brief["requirements"][0]["facts"]["research"]
        research["request_quote"] = "Add details from the match"
        research["topic"] = (
            "LASK vs Fenerbahçe UEFA Champions League match in Linz, December 2026: "
            "result, scorers and key moments"
        )
        brief["requirements"][0]["description"] = "Add details from the match"
        # The running guide (r4) was the trip's choice; b165db1a chose a centred display serif.
        brief["requirements"] = [r for r in brief["requirements"] if r["id"] != "r4"]
        return brief

    def _strategy(self) -> dict:
        strategy = copy.deepcopy(self.trip_fixture["creator_strategy"])
        for answer in strategy.get("choice_answers") or []:
            if answer.get("kind") == "text_design":
                answer["option"] = "A3"
        return strategy


# -- checkers (shared by the replay and the red controls) ----------------------------------------


def reason_problem(text: str, failure: Any, facts_found: int) -> str | None:
    if facts_found and "no usable cited facts" in text:
        return f"says no usable cited facts although the search returned {facts_found}"
    leaked = [phrase for phrase in _INTERNALS if phrase in text]
    if leaked:
        return f"the creator reads internal check text: {leaked}"
    if failure in (None, ""):
        return "the failure has no typed reason"
    return None


def approvable_problem(approvable: bool, detail: str = "") -> str | None:
    return (
        None
        if approvable
        else f"no approvable draft after the research failed {detail}".strip()
    )


def wall_problem(wall_s: float, bound: float) -> str | None:
    return (
        None if wall_s <= bound else f"the turn took {wall_s:.0f}s (bound {bound:.0f}s)"
    )


def post_block_problem(
    enqueued_after_cancel: int, approved_after_cancel: bool
) -> str | None:
    if approved_after_cancel:
        return (
            "research for a cancelled turn approved copy after the newer turn replied"
        )
    if enqueued_after_cancel:
        return f"a cancelled turn started {enqueued_after_cancel} background research run(s)"
    return None


def unchanged_problem(line: str, head_offered: bool) -> str | None:
    if "unchanged" in line and not head_offered:
        return "says the draft is unchanged although its approval card is gone"
    return None


def _check(name_: str, why: str | None, detail: dict | None = None) -> dict:
    return {
        "name": name_,
        "verdict": "NOT VERIFIED" if why else "VERIFIED",
        "why": why,
        **({"detail": detail} if detail else {}),
    }


def _rejects(name_: str, problem: str | None, detail: dict | None = None) -> dict:
    """A red control: the checker must reject what prod did."""
    return _check(
        name_,
        None if problem else "the checker accepts the recorded prod outcome",
        detail,
    )


# -- the checks ---------------------------------------------------------------------------------


def _rows(fixture: dict, *executions: str) -> list[dict]:
    """The recorded runs of these research executions (``<turn>#<n>``), in order."""
    return [r for r in fixture["agent_runs"] if r["execution"] in executions]


def _failure_view(prepared: dict | None, requirement: Any) -> tuple[str, Any]:
    from app.kria import research_preview
    from app.schemas.research import PreparedResearch

    if prepared is None:
        return "", None
    model = PreparedResearch.model_validate(prepared)
    if model.status == "ready":
        return "", "ready"
    receipt = research_preview.blocker_receipt(model, requirement)
    return str(receipt.reason or ""), getattr(model, "failure", None)


def _approvable(replay: dict) -> tuple[bool, str]:
    """Does the draft commit turn this result into an approvable draft (`_complete_draft_turn`)?"""
    from app.kria import research_preview
    from app.schemas.research import PreparedResearch
    from app.tasks import kria_runtime

    prepared = replay["prepared"]
    if prepared is None:
        return False, "(no research result)"
    model = PreparedResearch.model_validate(prepared)
    if model.status == "ready":
        return True, "ready"
    requirement, brief, strategy = (
        replay["requirement"],
        replay["brief"],
        replay["strategy"],
    )
    receipts = [
        research_preview.blocker_receipt(model, requirement).model_dump(mode="json")
    ]
    readiness = {
        "requirements": [
            {
                "requirement_id": requirement.id,
                "disposition": "unsupported",
                "reason": receipts[0]["reason"],
            }
        ]
    }
    try:
        ids = kria_runtime._automatic_omission_ids(
            brief, receipts, readiness, strategy=strategy, research=prepared
        )
    except TypeError as exc:
        return False, f"({exc})"
    return requirement.id in ids, f"automatic omission ids {list(ids)}"


def run() -> dict:
    trip = _trip()
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    trip_fixture = json.loads(trip.FIXTURE.read_text(encoding="utf-8"))
    turns = fixture["turns"]
    checks: list[dict] = []
    replays: dict[str, dict] = {}

    def replay(key: str, **kwargs: Any) -> dict:
        from app.kria.reply_language import reply_language_for

        with trip._prod_settings() as monkeypatch:
            got = Replay(monkeypatch, fixture, trip, trip_fixture).run(**kwargs)
            # The draft commit writes its reply in the chat's language (`_bind_thread_language`).
            with reply_language_for(kwargs.get("language")):
                got["reply"], got["failure"] = _failure_view(
                    got["prepared"], got["requirement"]
                )
            got["approvable"], got["approvable_detail"] = _approvable(got)
        replays[key] = got
        return got

    # 1. Turn 93e2b741, its three epochs as recorded (05:23:17 to 05:31:20).
    t93 = turns["93e2b741"]
    planning = [
        sum(c["ms"] for c in run_["calls"] if c["name"] != "research") / 1000
        for run_ in t93["planning_runs"]
    ]
    first = replay(
        "93e2b741",
        turn="93e2b741",
        rows=_rows(fixture, "93e2b741#1", "93e2b741#2", "93e2b741#3"),
        footage_of="93e2b741",
        started_at=_at(t93["created_at"]),
        planning_s=planning,
    )
    checks.append(
        _check(
            "true_reason_when_the_reviewer_rejects",
            reason_problem(first["reply"], first["failure"], first["evidence_facts"]),
            {
                "reply": first["reply"],
                "failure": first["failure"],
                "calls": first["calls"],
            },
        )
    )
    checks.append(
        _check(
            "turn_time_is_bounded",
            wall_problem(first["wall_s"], _TURN_BOUND_S),
            {
                "wall_s": first["wall_s"],
                "epochs": first["epochs"],
                "tasks": first["tasks"],
            },
        )
    )

    # 2. Its last execution alone: the search answers, the writer's answer is malformed twice.
    schema = replay(
        "writer_malformed",
        turn="93e2b741",
        rows=_rows(fixture, "93e2b741#3"),
        footage_of="93e2b741",
        started_at=_at("2026-12-19T05:29:07+00:00"),
        planning_s=[0.1],
    )
    checks.append(
        _check(
            "true_reason_when_the_writer_is_malformed",
            reason_problem(
                schema["reply"], schema["failure"], schema["evidence_facts"]
            ),
            {
                "reply": schema["reply"],
                "failure": schema["failure"],
                "calls": schema["calls"],
            },
        )
    )

    # 3. Turn 967f7eae: reviewer rejects, the correction writes "1-0 up".
    t967 = turns["967f7eae"]
    number = replay(
        "967f7eae",
        turn="967f7eae",
        rows=_rows(fixture, "967f7eae#1"),
        footage_of="967f7eae",
        started_at=_at("2026-12-19T05:35:46.700000+00:00"),
        planning_s=[25.0],
    )
    checks.append(
        _check(
            "true_reason_when_a_number_is_unsourced",
            reason_problem(
                number["reply"], number["failure"], number["evidence_facts"]
            ),
            {
                "reply": number["reply"],
                "failure": number["failure"],
                "calls": number["calls"],
            },
        )
    )
    del t967

    # 4. A Turkish creator: the same malformed answer, the reply in her language.
    turkish = replay(
        "writer_malformed_tr",
        turn="93e2b741",
        rows=_rows(fixture, "93e2b741#3"),
        footage_of="93e2b741",
        started_at=_at("2026-12-19T05:29:07+00:00"),
        planning_s=[0.1],
        language="tr",
    )
    why = reason_problem(
        turkish["reply"], turkish["failure"], turkish["evidence_facts"]
    )
    english = [
        w for w in ("Sources", "source", "facts", "text") if w in turkish["reply"]
    ]
    if why is None and english:
        why = f"the Turkish reply has English in it: {english}"
    checks.append(
        _check(
            "non_english_creator_reads_her_language", why, {"reply": turkish["reply"]}
        )
    )

    # 5. Every failure above still ends in an approvable draft.
    missing = {
        key: got["approvable_detail"]
        for key, got in replays.items()
        if not got["approvable"]
    }
    checks.append(
        _check(
            "an_approvable_draft_follows_every_failure",
            approvable_problem(not missing, json.dumps(missing)),
            {key: got["approvable_detail"] for key, got in replays.items()},
        )
    )

    # 6. A provider that stalls on every call: inline, one background retry, then a true limit.
    stall_rows = [
        {
            "agent": "public_facts",
            "outcome": "terminal_unknown",
            "latency_ms": 400000,
            "attempts": 1,
        }
        for _ in range(4)
    ]
    stall = replay(
        "stall",
        turn="93e2b741",
        rows=stall_rows,
        footage_of="93e2b741",
        started_at=_at(t93["created_at"]),
        planning_s=planning,
    )
    # The same stall when planning leaves too little of the first run to research inline.
    stall_late = replay(
        "stall_late",
        turn="93e2b741",
        rows=stall_rows,
        footage_of="93e2b741",
        started_at=_at(t93["created_at"]),
        planning_s=[110.0],
    )
    why = None
    for run_ in (stall, stall_late):
        why = why or wall_problem(run_["wall_s"], _STALL_BOUND_S)
        why = why or (
            None
            if run_["outcome"] == "drafted" and run_["prepared"]
            else f"ended {run_['outcome']}"
        )
        why = why or reason_problem(run_["reply"], run_["failure"], 0)
        why = why or approvable_problem(run_["approvable"], run_["approvable_detail"])
    checks.append(
        _check(
            "a_stalled_provider_is_bounded",
            why,
            {
                key: {
                    "wall_s": run_["wall_s"],
                    "outcome": run_["outcome"],
                    "tasks": run_["tasks"],
                    "reply": run_["reply"],
                }
                for key, run_ in (
                    ("inline_first", stall),
                    ("planning_110s", stall_late),
                )
            },
        )
    )

    # 7. Turn 8d0ef40e, steered away at 05:35:46 while its correction writer got 504s.
    t8d = turns["8d0ef40e"]
    cancelled_at = _at(t8d["completed_at"])
    orphan = replay(
        "8d0ef40e",
        turn="8d0ef40e",
        rows=_rows(fixture, "8d0ef40e#1", "8d0ef40e#2"),
        footage_of="8d0ef40e",
        started_at=_at(t8d["created_at"]),
        planning_s=[29.0],
        cancelled_at=cancelled_at,
    )
    late = sum(1 for task in orphan["tasks"] if task["enqueued_at"] >= cancelled_at)
    checks.append(
        _check(
            "a_cancelled_turn_starts_no_research",
            post_block_problem(late, orphan["approved_after_cancel"]),
            {
                "outcome": orphan["outcome"],
                "tasks": orphan["tasks"],
                "calls": orphan["calls"],
            },
        )
    )

    # 8. The hold after a steer: the head's approval was cancelled at 05:33:47.
    from app.tasks import kria_runtime

    held = getattr(kria_runtime, "held_draft_state", None)
    line = (
        held(has_head=True, head_offered=False)
        if held
        else "Your current draft is unchanged."
    )
    checks.append(
        _check(
            "unchanged_only_when_the_card_is_live",
            unchanged_problem(line, head_offered=False)
            or (
                None
                if held and "unchanged" in held(has_head=True, head_offered=True)
                else "a live card no longer says the draft is unchanged"
            ),
            {"line": line},
        )
    )

    # 9. The writer and the reviewer read the rules prod broke.
    checks.extend(_prompt_checks(fixture))

    # -- red controls: the recorded prod outcomes, through the same checkers --
    timeline = fixture["timeline"]
    hold = next(
        e
        for e in timeline
        if e["turn"] == "93e2b741" and e["kind"] == "assistant_response"
    )
    checks.append(
        _rejects(
            "checker_rejects_prod_reason",
            reason_problem(hold["content"], None, 9),
            {"reply": hold["content"]},
        )
    )
    number_hold = next(
        e
        for e in timeline
        if e["turn"] == "967f7eae" and e["kind"] == "assistant_response"
    )
    checks.append(
        _rejects(
            "checker_rejects_prod_number_reason",
            reason_problem(number_hold["content"], None, 9),
            {"reply": number_hold["content"]},
        )
    )
    checks.append(
        _rejects(
            "checker_rejects_prod_wall_time",
            wall_problem(
                _at(t93["completed_at"]) - _at(t93["created_at"]), _TURN_BOUND_S
            ),
        )
    )
    offered_93 = any(
        e["turn"] == "93e2b741" and e["kind"] == "approval_requested" for e in timeline
    )
    checks.append(_rejects("checker_rejects_prod_hold", approvable_problem(offered_93)))
    approvals_after = [
        r
        for r in fixture["agent_runs"]
        if r["agent"] == "claim_review"
        and (r.get("verdict") or {}).get("approved")
        and r.get("request_hash") == fixture["turn_requests"]["8d0ef40e"]
        and _at(r["ended_at"]) > cancelled_at
    ]
    checks.append(
        _rejects(
            "checker_rejects_prod_post_block_approval",
            post_block_problem(0, bool(approvals_after)),
            {"approved_at": [r["ended_at"] for r in approvals_after]},
        )
    )
    cancelled_card = any(e["kind"] == "approval_cancelled" for e in timeline)
    checks.append(
        _rejects(
            "checker_rejects_prod_unchanged",
            unchanged_problem(number_hold["content"], head_offered=not cancelled_card),
        )
    )
    summary = {
        "VERIFIED": sum(c["verdict"] == "VERIFIED" for c in checks),
        "NOT VERIFIED": sum(c["verdict"] != "VERIFIED" for c in checks),
    }
    return {
        "checks": checks,
        "summary": summary,
        "replays": {
            key: {
                k: v
                for k, v in got.items()
                if k not in {"requirement", "brief", "strategy"}
            }
            for key, got in replays.items()
        },
    }


def _prompt_checks(fixture: dict) -> list[dict]:
    from app.agents._runtime import ModelClient
    from app.services.researched_text import (
        ResearchCopyAgent,
        ResearchCopyInput,
        ResearchReviewAgent,
        ResearchReviewInput,
    )

    class _Never(ModelClient):
        def invoke(self, **_k: Any) -> Any:
            raise AssertionError("no model call")

    search = next(
        r
        for r in fixture["agent_runs"]
        if r["ended_at"].startswith("2026-12-19T05:36:27")
    )
    evidence = {**search["evidence"], "search_entry_html": ""}
    copy_input = ResearchCopyInput(
        request=fixture["requests"][fixture["turn_requests"]["967f7eae"]],
        snapshot={
            "research_windows": [],
            "event_context": True,
            "slots": [],
            "text_bars": [],
        },
        evidence=evidence,
        text_design="A3",
    )
    writer = ResearchCopyAgent(_Never()).render_prompt(copy_input)
    row = next(
        r
        for r in fixture["agent_runs"]
        if r.get("answer") and r["ended_at"].startswith("2026-12-19T05:37:51")
    )
    review = ResearchReviewAgent(_Never()).render_prompt(
        ResearchReviewInput(context=copy_input, designed=row["answer"])
    )
    checks = []
    why = None
    if "running score" not in writer:
        why = (
            "the writer is never told a running score is a number its facts must state"
        )
    elif "name the competition once" not in writer:
        why = "the writer is never told to name the competition the facts name"
    checks.append(_check("writer_told_scores_need_a_fact", why))
    why = None
    if "Reject a record that drops a qualifier like the competition" in review:
        why = "the reviewer reads the qualifier rule as one for every recap"
    elif "visual_quote" not in review:
        why = "the reviewer is not told the server checks visual_quote"
    elif "supported by its cited fact IDs" not in review:
        why = "the support rule was weakened"
    checks.append(_check("reviewer_qualifier_rule_is_for_records", why))
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--json", action="store_true", help="print the full report as JSON"
    )
    args = parser.parse_args(argv)
    _trip()._bootstrap()
    report = run()
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        for check in report["checks"]:
            line = f"{check['verdict']:13} {check['name']}"
            print(line + (f": {check['why']}" if check["why"] else ""))
    return 0 if report["summary"]["NOT VERIFIED"] == 0 else 1


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        raise SystemExit(main(sys.argv[1:]))
