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
9. hook_names_the_occasion (f): the hook is tagged with the market part, off the topic; a hook
   with the score is sent back once with the reason, and the corrected hook carries no score.
   With no correction round left, such a hook still renders, as it did before the parts.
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

Exits 1 unless every check is VERIFIED.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
FIXTURE = API / "tests" / "fixtures" / "kria_replay" / "fenerbahce-lask-trip" / "fixture.json"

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
        {"b56dbc19", "ee60dcf5", "6e35cb57", "f18e5e8e", "93c66898", "71070337", "ed19e9e6"},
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


def _plan(fixture: dict, *, brief: Any = None, carried: list[str] | None = None) -> Any:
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
    strategy = copy.deepcopy(fixture["creator_strategy"])
    by_path = {row["gcs_path"]: row for row in fixture["clip_assignments"]}
    paths = list(fixture["clip_paths"])
    if carried:
        # The worker sorts the clips by the carried ledger order first (`_ledger_ordered_paths`).
        paths = ordered_by_ids(paths, carried, key=lambda path: by_path[path]["media_id"])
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
    return next((row["text"][:24] for row in window["seen"] if len(row.get("text", "")) >= 4), "")


def _guide_writer(calls: list, *, hooks: tuple[tuple[str, str], ...] = (), windows=None):  # noqa: ANN202
    """A B1 writer: a hook, then one goal line for every window it is given (or ``windows``).

    ``hooks`` are its hooks, one per attempt (the last repeats); the default names the occasion.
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
        for index, window_id in enumerate(ids):
            line, fact_id = _GOAL_LINES[index % len(_GOAL_LINES)]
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


def _prepare(monkeypatch: Any, fixture: dict, plan: Any, writer: Any, *, brief: Any = None) -> Any:
    """The pre-approval research for the approved job (`research_preview.prepare`), offline: the
    preflight returns the worker's own plan, the search the recorded facts, the reviewer approves.
    """
    from app.kria import research_preview
    from app.kria.brief import CreativeBrief
    from app.services import phone_montage_preflight, researched_text

    evidence = _evidence(fixture)
    monkeypatch.setattr(phone_montage_preflight, "preflight_montage_plan", lambda **_: (plan, {}))
    monkeypatch.setattr(researched_text.GroundedResearchAgent, "run", lambda *_a, **_k: evidence)
    monkeypatch.setattr(researched_text.ResearchCopyAgent, "run", writer)
    monkeypatch.setattr(
        researched_text.ResearchReviewAgent,
        "run",
        lambda *_a, **_k: researched_text.ResearchReviewOutput(approved=True, reason="ok"),
    )
    brief = brief or CreativeBrief.model_validate(fixture["brief"])
    return research_preview.prepare(
        research_preview.ResearchInputs(
            creator_id="creator-1",
            thread_id="thread-1",
            item_id="item-1",
            edit_format="montage",
            brief=brief,
            strategy=fixture["creator_strategy"],
            media_snapshot={},
            creator_request=fixture["creator_request"],
        ),
        visuals=[],
    )


def _fact_rows_over(rows: list[dict]) -> set[str]:
    """The items the fact rows (not the hook title) sit over, by name."""
    return {name(m) for row in rows if row["level"] in _FACT_LEVELS for m in row["media_ids"]}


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
        got_parts = [(part.label, {name(m) for m in part.media_ids}) for part in base.parts]
        checks.append(
            _check(
                "parts_follow_the_day",
                None if got_parts == ANSWER_PARTS else "parts differ from the answer key",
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
        selected = card_mod.build_card(
            state,
            rows,
            events=[],
            brief_version=1,
            only=card_mod.card_ids(strategy, state.order),
            parts=base.labels,
            story=base.story,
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
        elif not everything.get("story") or {c["source"] for c in everything["cards"]} != {
            ledger.AI_STORY
        }:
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
                    "groups": sorted({c["group"] for c in everything["cards"] if c.get("group")}),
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
            strategy, generation_id="story-parts", brief=brief, media_snapshot=media_snapshot
        )
        pinned = contract is not None and contract.order_required
        checks.append(
            _check(
                "nothing_pinned",
                "the contract pins an order this draft does not play" if pinned else None,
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
            row["media_id"][6:] for row in fixture["visuals"] if row["media_id"][6:14] == "c249115f"
        )
        carried = [first_photo, *[m for m in state.order if m != first_photo]]
        dragged = _plan(fixture, carried=carried)
        why = None
        if asked.ordering_basis == "story_parts":
            why = "an upload-order ask was replaced by story parts"
        elif _played(dragged)[0] != "c249115f" or dragged.ordering_basis == "story_parts":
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

    calls = []
    prepared = _prepare(
        monkeypatch,
        fixture,
        plan,
        _guide_writer(
            calls,
            hooks=(("LASK 2–2 Fenerbahçe", "fact-8"), ("Fenerbahçe away at LASK.", "fact-0")),
        ),
    )
    hook = next((row for row in _rows(prepared) if row["level"] == "hook"), None)
    hook_part = (calls[0].snapshot.get("hook_window") or {}).get("part") if calls else None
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
    elif prepared.status != "ready" or hook is None or any(ch.isdigit() for ch in hook["text"]):
        why = f"the corrected hook is not the occasion: {hook}"
    monkeypatch.setattr("app.config.settings.research_correction_round_enabled", False)
    last_round = _prepare(
        monkeypatch,
        fixture,
        plan,
        _guide_writer([], hooks=(("LASK 2–2 Fenerbahçe", "fact-8"),)),
    )
    monkeypatch.setattr("app.config.settings.research_correction_round_enabled", True)
    if why is None and last_round.status != "ready":
        why = f"with no round left, a score hook fails the research: {last_round.reason}"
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
    prepared = _prepare(monkeypatch, fixture, plan, _guide_writer(calls, windows=before))
    why = None
    if prepared.status != "failed" or "no valid output window" not in (prepared.reason or ""):
        why = f"an answer for windows that were not offered was placed: {_rows(prepared)}"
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
        raise research_preview.ResearchNotFinished("stop once the layers writer was asked")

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
        raise research_preview.ResearchNotFinished("stop once the legacy writer was asked")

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
    elif with_story_parts(model, plan.story_parts, "Mozart's birthplace and music") is not model:
        why = "a topic no part shows narrows the windows"
    checks.append(
        _check(
            "nothing_narrows_without_a_split",
            why,
            {"offered_off": _offered(calls[0]) if calls else [], "status_off": prepared.status},
        )
    )

    prod = _fact_rows_over(fixture["recorded"]["research"]["texts"])
    checks.append(
        _check(
            "checker_rejects_prod_rows",
            None if prod - MATCH_ITEMS else "the recorded prod rows pass as sitting over the match",
            {"prod_rows_over_pre_match": sorted(prod - MATCH_ITEMS)},
        )
    )
    return checks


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
