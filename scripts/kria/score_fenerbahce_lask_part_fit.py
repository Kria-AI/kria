#!/usr/bin/env python3
"""Prod thread b165db1a: a part's sourced line only over footage that shows what it is about.

    make kria-replay FIXTURE=fenerbahce-lask-part-fit

The capped live run of per-part research (KRI-1859, run kri-1859-part-research-2026-12-20,
$0.358) put 3 of its 6 lines on the wrong footage though every fact was real and approved: the
Christkindlmarkt hook over her arrival (a parking lot, a shopping street, a Spar), the same
heading again over the market, "We started in the Old Town at Domplatz." (her route, which no
fact says), and "Lit by 400,000 LEDs." over the night street of red flares before the match. The
Konditorei Fürst photo sat under the market's line. KRI-1901 places a part's fact only over clips
whose own record shows what the fact is about.

The real worker plan and ``research_preview.prepare`` run as in
``score_fenerbahce_lask_part_research`` (its helpers are reused). Every search answers with the
facts the live run recorded (``fenerbahce-lask-part-fit``): the topic's, Salzburg's and Linz's, by
part, so a part's search for other words gets the same recorded facts (a counterfactual: the new
Linz query was never sent live). The writer is one of three stubs, the reviewer approves:

- ``recorded``: the live writer's answer verbatim (texts, windows, facts; the visual quotes are
  reconstructed). On origin/main it reproduces the live placements exactly.
- ``repeat``: the live answer's hook and part lines wherever their footage is offered again, the
  match lines written to fit: what a writer that keeps those lines meets.
- ``follow``: one line per window offered, from the facts it is offered (``fits`` when the code
  offers them, else the part's own facts in order, as the prompt on main asks).

Each placement is judged against hand labels of what each clip shows and what each fact is
about (the fixture's ``labels``), never against the code's own setting table. Proves where facts
may go and what the server refuses; it does not prove the live writer picks a good fact. No
model call, no network.

Failure modes (written before the fix; each is a check below):

1. A part's fact has no setting the table knows ("Linz's Christmas lighting uses 400,000 LEDs"):
   it is about nothing the footage shows, and must stay unused, never land anywhere.
2. A clip has no record, or one naming no setting (the parking lot): no fact of its part fits it.
3. Two facts fit one window (the market's dates and its squares): one line, each fact once.
4. No fact fits any window of a part (the night street): the part stays bare, the receipt says
   why (``no_fit``), and its facts never reach the writer.
5. The hook plays over clips a part's fact is not about: the hook names the occasion instead.
6. The copy is Turkish, or English with "I": a part line in her voice is still refused.
7. The reviewer rejects a part line: the topic's lines still render.
8. Every part bare: the topic's lines still render. With creator words on the opening stays
   bare; with it off the hook is the occasion.
9. Two adjacent rows read the same (the hook and the first heading), or a part fact is placed
   twice.
10. The narrow window: a fitting fact's clips are too short to read (the Konditorei photo,
    1.2 s): it stays bare rather than borrowing the market's line or the market borrowing it.
11. A search reveals more than city, country, month and fixed public settings.
12. With the switch off anything changes.

Late refusals. The capped live run ``kri-1901-part-fit-2026-12-23`` ($0.3843, the fixture's
``late_reject``) failed whole: the writer answered with 38.3 s of its 130 s deadline left
(searches 29.6 s, writer 60.8 s, 9,150 thinking tokens), its hook joined a label and a claim with
a colon, a correction needs 70 s, and the result was ``failed`` with no text, the match's too.
Each late run below answers with a stated time left (the live 38.3 s, or 58.3 s under prod's
150 s background budget) and each review takes the slowest recorded prod review (8.6 s). Failure
modes (written before the fix):

13. One refused hook and no time to correct it: every line is lost (the live run), or the hook
    stays.
14. Prod's 150 s budget leaves 58.3 s: still no correction, so the same loss.
15. A colon hook, a part line in her voice and a heading repeating the one before it at once:
    more than those three go, or one of them stays.
16. Turkish copy: a Turkish colon hook and "Biz Domplatz'ta başladık." cost more than themselves.
17. A match line is refused with no time left: it must still fail, with that line's own reason,
    never render without it.
18. Every line refused, or no match line and the rest refused: it fails with a refusal's own
    reason, never ``ready`` and empty.
19. Exactly 70 s left, or 100 s: the writer is still asked again and its corrected hook renders.
20. The review runs the turn past the floor and rejects a part line: the match's lines are lost.
21. A dropped line leaves no trace: the receipt must name it, where it played and why. It lives
    on the result (cache, logs), never in the approval's pin.
22. Switch off: a late colon hook must still fail exactly as before, at once and after a
    correction (topic-only stays as it was).
23. A late hook gives the 2-2 away over Salzburg with no time to ask again: it renders over
    footage it is not about, or it costs the other lines.
24. The corrected answer repeats the colon hook: every line is lost, or the hook stays.
25. The receipt is pinned to the approval: the previous release's ``PreparedResearch`` (extra
    fields forbidden) cannot read an approved job during a rolling deploy or a rollback.

``--red-control`` runs the same checks and exits 0 only when the recorded answer reproduces the
live placements and the checks that encode the live run's wrong placements fail: run it on
origin/main (KRI-1901's red control) with this file and its fixture copied in.
``--red-control late`` exits 0 only when the live run's failed result is reproduced exactly
(``failed``, no text, ``check_failed``, its reason) and the late checks fail while the guards
(17, 18, 19, 22) hold: run it on origin/main before the late-refusal fix.

``--live`` (PAID, needs approval) is ``score_fenerbahce_lask_part_research.py --live``: the same
plan with the real search, writer and reviewer. ``--judge REPORT`` (free) judges its report
against the same hand labels; a fact the labels do not know is listed to be labelled by hand
(exit 3: not judged for fit until it is), a wrong placement exits 1, and a report with no placed
row or no part receipt exits 2 (nothing to judge, as a failed run's).
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import itertools
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
FIXTURE = (
    API
    / "tests"
    / "fixtures"
    / "kria_replay"
    / "fenerbahce-lask-part-fit"
    / "fixture.json"
)
PART_RESEARCH = REPO / "scripts" / "kria" / "score_fenerbahce_lask_part_research.py"

# The live run was design A2; B1 (a line on every window) reads the same facts another way.
RUNS = (
    ("recorded", "A2"),
    ("repeat", "A2"),
    ("follow", "A2"),
    ("follow", "B1"),
    ("follow", None),  # legacy: no design, one explanation per offered window
)
# The checks that encode the live run's wrong placements: on origin/main they must fail.
RED = (
    "arrival_opens_without_a_part_hook",
    "every_part_line_sits_on_what_it_is_about",
    "fan_march_never_carries_linz_lights",
    "no_part_line_speaks_for_her",
    "no_row_repeats_the_one_before",
)
# A stub's line for each fact it may write from (heading, detail). Stub words, not recorded.
STUB_LINES = {
    "p1-fact-0": ("Christkindlmarkt", "Open November 19 to January 1."),
    "p1-fact-1": ("Domplatz", "The market fills Domplatz and Residenzplatz."),
    "p1-fact-4": ("Getreidegasse", "Known for its wrought-iron signs."),
    "p1-fact-5": ("Linzer Gasse", "A shopping street across the Old Town."),
    "p1-fact-6": ("Konditorei Fürst", "Paul Fürst opened it in 1884."),
    "p1-fact-7": ("Mozartkugel", "Invented here around 1890."),
    "p1-fact-8": ("Café Tomaselli", "Cakes, tortes and strudels."),
    "p1-fact-9": ("Café Tomaselli", "Bought by Carl Tomaselli in 1852."),
    "p2-fact-1": ("Linz", "Lit by 400,000 LEDs."),
    "p2-fact-2": ("Linz markets", "Opened on November 21."),
    "p2-fact-3": ("Hauptplatz", "Stalls around a Christmas tree."),
    "p2-fact-4": ("Volksgarten", "Its 70th market."),
    "p2-fact-5": ("Hauptplatz", "A children's carousel."),
    "p2-fact-6": ("Market train", "Free rides between markets."),
    "p2-fact-8": ("Linz markets", "Open until December 23."),
    "fact-0": ("Matchday 6", "LASK hosted Fenerbahçe."),
    "fact-3": ("Guendouzi", "Opened the scoring."),
    "fact-5": ("Greenwood", "Restored the lead."),
    "fact-6": ("Lang", "Secured the draw."),
    "fact-4": ("Adeniran", "Equalized."),
    "fact-8": ("LASK", "Play-off hopes alive."),
}
_TOPIC_ORDER = ("fact-0", "fact-3", "fact-5", "fact-6", "fact-4", "fact-8")
# The same stub lines in Turkish (failure mode 16); a number is one its fact states.
TR_LINES = {
    **STUB_LINES,
    "p1-fact-0": ("Christkindlmarkt", "19 Kasım'dan 1 Ocak'a kadar açık."),
    "p1-fact-1": ("Domplatz", "Pazar Domplatz ve Residenzplatz'ı dolduruyor."),
    "p1-fact-4": ("Getreidegasse", "Ferforje tabelalarıyla bilinir."),
    "p1-fact-5": ("Linzer Gasse", "Eski şehrin alışveriş caddesi."),
    "p1-fact-6": ("Konditorei Fürst", "Paul Fürst 1884'te açtı."),
    "p1-fact-7": ("Mozartkugel", "1890 civarında burada icat edildi."),
    "p1-fact-8": ("Café Tomaselli", "Pastalar, tartlar ve strudel."),
    "p1-fact-9": ("Café Tomaselli", "Carl Tomaselli 1852'de satın aldı."),
    "fact-0": ("Fenerbahçe deplasmanda", "LASK, Fenerbahçe'yi ağırladı."),
    "fact-3": ("Guendouzi", "İlk golü attı."),
    "fact-5": ("Greenwood", "Yeniden öne geçirdi."),
    "fact-6": ("Lang", "Beraberliği getirdi."),
    "fact-4": ("Adeniran", "Eşitliği sağladı."),
    "fact-8": ("LASK", "Play-off umudu sürüyor."),
}
# Late refusals (failure modes 13-22): the checks that fail on main before the fix, and the
# guards that hold on both sides of it.
LATE_RED = (
    "a_late_bad_hook_costs_only_the_hook",
    "late_defects_cost_only_themselves",
    "a_review_past_the_floor_keeps_the_topic",
    "a_late_score_hook_leaves_the_opening_bare",
    "a_repeated_bad_hook_costs_only_the_hook",
    "a_dropped_line_is_never_pinned_to_the_approval",
)
LATE_GUARDS = (
    "a_late_match_line_defect_still_fails",
    "nothing_usable_still_fails",
    "time_for_a_correction_still_corrects",
    "switch_off_late_hook_fails_as_before",
)
_COLON = "joins a label and a claim with a colon"
_OCCASION = {"text": "Fenerbahçe away at LASK", "evidence_ids": ["fact-0"]}
# The scorer's own reading of a line in her voice (EN, TR): a test's list, not the app's.
_HER_VOICE = re.compile(
    r"\b(I|we|us|our|my|me|biz|bizim|ben|benim)\b|\w+(dık|dik|duk|dük|tık|tik|tuk|tük)\b",
    re.IGNORECASE,
)


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class ByPart(dict):
    """A part's search answers with its recorded facts whatever words it asks (``get``)."""

    def __init__(self, by_part: dict[str, list]) -> None:
        super().__init__()
        self.by_part = by_part

    def get(self, key: str, default: Any = None) -> Any:
        part = "p1" if "Salzburg" in key else "p2" if "Linz" in key else None
        facts = self.by_part.get(part)
        return {"facts": facts} if facts is not None else default


def _fixtures(
    sc: Any, mixed: Any, fit: dict, by_part: dict[str, list] | None = None
) -> dict:
    """The part-research scorecard's fixtures, with the recorded searches of the live run."""
    recorded = {key: row["facts"] for key, row in fit["part_searches"].items()}
    part = {
        "source": fit["source"],
        "asked_on": fit["asked_on"],
        "research": fit["research"],
        "part_searches": {
            "retrieved_at": fit["retrieved_at"],
            "answers": ByPart(recorded if by_part is None else by_part),
        },
        "expected": fit["expected"],
    }
    return {
        "part": part,
        "mixed": json.loads(mixed.FIXTURE.read_text()),
        "research": json.loads(sc.RESEARCH.read_text()),
        "trip": json.loads(sc.TRIP.read_text()),
    }


def _topic_evidence(fit: dict) -> Any:
    from app.schemas.research import ResearchEvidence

    evidence = ResearchEvidence.model_validate(
        {
            "facts": fit["topic_facts"],
            "retrieved_at": fit["retrieved_at"],
            "search_entry_html": "",
        }
    )
    # The live report keeps no latency; the recorded topic searches took 15.7 to 18.1 s.
    return lambda _fixtures: (evidence, 17.0)


# -- the writers ------------------------------------------------------------------------------


def _quote(window: dict) -> str:
    return next(
        (row["text"][:24] for row in window["seen"] if len(row.get("text", "")) >= 4),
        "stadium",
    )


def _line(
    fact_id: str, guide: bool, room: int, lines: dict = STUB_LINES
) -> tuple[str, str] | None:
    """The stub's heading and detail for ``fact_id``; a guide line (B1) is one spoken line,
    the detail alone when heading and detail do not fit together."""
    heading, text = lines[fact_id]
    shapes = [("", f"{heading}, {text}"), ("", text)] if guide else [(heading, text)]
    return next(
        (shape for shape in shapes if len(shape[0]) + len(shape[1]) <= room), None
    )


def _follow(
    copy_input: Any,
    guide: bool,
    *,
    voice: str | None = None,
    lines: dict = STUB_LINES,
) -> dict:
    """One line per window offered, from the facts it is offered; ``voice`` replaces the first
    part line's detail (a line in her voice); ``lines`` are the stub's words (EN or TR)."""
    facts = {fact.id: fact for fact in copy_input.evidence.facts}
    snapshot = copy_input.snapshot
    windows = sorted(
        sorted(
            snapshot["research_windows"],
            key=lambda w: (w.get("part") or {}).get("topic_relevant", True),
        )[: snapshot.get("max_captions")],  # legacy: no cap, every window offered
        key=lambda w: w["start_s"],
    )
    used: set[str] = set()
    captions = []
    for window in windows:
        part = window.get("part") or {}
        if part and not part["topic_relevant"]:
            offered = window.get("fits") or [
                key for key, fact in facts.items() if fact.part_id == part["part_id"]
            ]
        else:
            offered = [key for key in _TOPIC_ORDER if key in facts]
        for fact_id in offered:
            if fact_id in used or fact_id not in lines:
                continue
            line = _line(fact_id, guide, window["max_characters"], lines)
            if line is None:
                continue
            heading, text = line
            if voice is not None and facts[fact_id].part_id:
                text, voice = voice, None
            used.add(fact_id)
            captions.append(
                {
                    "heading": heading,
                    "text": text,
                    "window_id": window["id"],
                    "evidence_ids": [fact_id],
                    "visual_quote": _quote(window),
                    "scope": "context",
                }
            )
            break
    hook_window = snapshot.get("hook_window") or {}
    fits = hook_window.get("fits")
    hook_part = (hook_window.get("part") or {}).get("part_id")
    own = [
        key for key, fact in facts.items() if fact.part_id and fact.part_id == hook_part
    ]
    if fits is not None:
        # The code says which of the opening part's facts fit (KRI-1901): only those.
        hook = (
            {"text": lines[fits[0]][0], "evidence_ids": [fits[0]]}
            if fits
            else _OCCASION
        )
    elif own:
        # On main: "the hook is that part's own opening line, written only from those facts".
        hook = {"text": lines[own[0]][0], "evidence_ids": [own[0]]}
    else:
        hook = _OCCASION
    return {"hook": hook, "captions": captions}


def _repeat(copy_input: Any, answer: dict, guide: bool) -> dict:
    """The live answer's hook and part lines over the window of their part that covers most of
    where they were placed live, if one is offered; the match lines by ``_follow``."""
    followed = _follow(copy_input, guide)
    windows = {w["id"]: w for w in copy_input.snapshot["research_windows"]}
    topic = [
        c
        for c in followed["captions"]
        if (windows[c["window_id"]].get("part") or {}).get("topic_relevant", True)
    ]
    taken = {c["window_id"] for c in topic}
    captions = list(topic)
    for caption in answer["captions"]:
        if not any(key.startswith("p") for key in caption["evidence_ids"]):
            continue
        part_id = caption["evidence_ids"][0].split("-", 1)[0]
        start, end = caption["placed_s"]
        overlap = {
            key: min(end, w["end_s"]) - max(start, w["start_s"])
            for key, w in windows.items()
            if key not in taken and (w.get("part") or {}).get("part_id") == part_id
        }
        best = max(overlap, key=overlap.get, default=None)
        if best is None or overlap[best] <= 0:
            continue  # no window of its part is offered: the line has nowhere to go
        taken.add(best)
        captions.append(
            {
                **{k: v for k, v in caption.items() if k != "placed_s"},
                "window_id": best,
                "visual_quote": caption["visual_quote"]
                if caption["visual_quote"]
                in "\n".join(r["text"] for r in windows[best]["seen"])
                else _quote(windows[best]),
            }
        )
    hook = {k: v for k, v in answer["hook"].items() if k != "placed_s"}
    return {"hook": hook, "captions": captions}


def _writer_factory(fit: dict, driver: str, sc: Any = None, **kwargs: Any) -> Any:
    answer = fit["writer_answer"]

    def factory(calls: list, design: str | None) -> Any:
        from app.services.researched_text import DesignedCopyOutput

        guide = design == "B1"

        def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
            calls.append(copy_input)
            if design is None:
                # Legacy: the part-research scorecard's explanations ("Label: line").
                out = _follow(copy_input, False, **kwargs)
                return sc._legacy(
                    out["captions"],
                    copy_input.snapshot["research_windows"],
                    copy_input.evidence.facts,
                )
            if driver == "recorded":
                out = {
                    "hook": {
                        k: v for k, v in answer["hook"].items() if k != "placed_s"
                    },
                    "captions": [
                        {k: v for k, v in c.items() if k != "placed_s"}
                        for c in answer["captions"]
                    ],
                }
            elif driver == "repeat":
                out = _repeat(copy_input, answer, guide)
            else:
                out = _follow(copy_input, guide, **kwargs)
            return DesignedCopyOutput.model_validate(out)

        return write

    return factory


def _reject_part_lines(_self: Any, review_input: Any, ctx: Any = None) -> Any:
    from app.services.researched_text import ResearchReviewOutput

    written = review_input.designed
    cited = [key for c in written.captions for key in c.evidence_ids]
    if written.hook:
        cited += written.hook.evidence_ids
    if any(key.startswith("p") for key in cited):
        return ResearchReviewOutput(
            approved=False, reason="a part line does not fit its clips"
        )
    return ResearchReviewOutput(approved=True, reason="ok")


def _late_writer(
    late: dict,
    left_s: float,
    *,
    hook: str | None = None,
    voice: str | None = None,
    lines: dict = STUB_LINES,
    edit: Any = None,
    repeat: bool = False,
) -> Any:
    """``_follow``'s lines answered when ``left_s`` of the research deadline is left (the live
    writer answered with 38.3 s), ``hook`` in place of its hook and ``edit`` applied to its
    captions. A correction answers the live writer's 60.8 s later, with the plain hook unless
    ``repeat`` (then the same answer again)."""

    def factory(calls: list, design: str | None) -> Any:
        def write(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
            from app.services import researched_text
            from app.services.researched_text import DesignedCopyOutput

            calls.append(copy_input)
            clock = researched_text.time  # the run's virtual clock (`prepare`)
            if len(calls) == 1:
                clock.now = ctx.deadline_monotonic - left_s
            else:
                clock.sleep(late["writer"]["latency_s"])
            out = _follow(copy_input, design == "B1", voice=voice, lines=lines)
            if hook is not None and (len(calls) == 1 or repeat):
                out["hook"] = {**out["hook"], "text": hook}
            if edit is not None and (len(calls) == 1 or repeat):
                out = edit(out)
            return DesignedCopyOutput.model_validate(out)

        return write

    return factory


def _timed_review(review: Any, seconds: float) -> Any:
    """``review``, taking ``seconds`` of the run's virtual clock."""

    def run(_self: Any, review_input: Any, ctx: Any = None) -> Any:
        from app.services import researched_text

        researched_text.time.sleep(seconds)
        return review(_self, review_input, ctx)

    return run


def _topic_captions(out: dict) -> list[dict]:
    return [c for c in out["captions"] if not c["evidence_ids"][0].startswith("p")]


def _repeat_heading(out: dict) -> dict:
    """The third match caption's heading in the words of the one before it."""
    topic = _topic_captions(out)
    topic[2]["heading"] = topic[1]["heading"]
    return out


def _colon_line(out: dict, *, every: bool = False) -> dict:
    """The first match caption (or every one) as "Label: claim"."""
    for caption in _topic_captions(out)[: None if every else 1]:
        caption["text"] = f"{caption['heading']}: {caption['text']}"
    return out


def _no_match_lines(out: dict) -> dict:
    out["captions"] = [
        c for c in out["captions"] if c["evidence_ids"][0].startswith("p")
    ]
    return out


def _dropped(run: Any) -> list[dict]:
    """The receipt of the lines a run dropped (none before the late-refusal fix)."""
    return [
        line.model_dump(mode="json")
        for line in getattr(run.prepared, "dropped_lines", None) or []
    ]


def _outcome(run: Any) -> dict:
    prepared = run.prepared
    return {
        "error": run.error,
        "status": getattr(prepared, "status", None),
        "texts": [text.text for text in getattr(prepared, "texts", None) or []],
        "failure": getattr(getattr(prepared, "failure", None), "value", None),
        "reason": getattr(prepared, "reason", None),
    }


# -- reading a result -------------------------------------------------------------------------


def rows(trip: Any, run: Any) -> list[dict]:
    out = []
    for text in getattr(run.prepared, "texts", None) or []:
        out.append(
            {
                "text": text.text,
                "level": text.design.level if text.design else "explanation",
                "start_s": text.start_s,
                "end_s": text.end_s,
                "items": [trip.short.get(m, m[:8]) for m in text.media_ids],
                "facts": [fact.id for fact in text.facts],
            }
        )
    return sorted(
        out, key=lambda r: (r["start_s"], r["level"] != "hook", r["level"] == "detail")
    )


def recorded_rows(trip: Any, fit: dict) -> list[dict]:
    return [
        {
            "text": row["text"],
            "level": row["level"],
            "start_s": row["start_s"],
            "end_s": row["end_s"],
            "items": [trip.short.get(m, m[:8]) for m in row["media_ids"]],
            "facts": row["facts"],
        }
        for row in fit["placed"]
    ]


def _part_facts(row: dict) -> list[str]:
    return [key for key in row["facts"] if key.startswith("p")]


def judge(
    view: list[dict], labels: dict, unlabelled: frozenset[str] = frozenset()
) -> dict[str, list[str]]:
    """What is wrong with ``view`` (placed rows) against the hand labels, by check name. A part
    fact in ``unlabelled`` (found by a later live run) is judged for voice and repeats, not fit."""
    facts = labels["facts"]
    stadium = set(labels["stadium"])
    found: dict[str, list[str]] = {name: [] for name in RED}
    found["match_facts_stay_on_the_stadium"] = []
    for row in view:
        own = _part_facts(row)
        where = set(row["items"])
        for key in own:
            if key in unlabelled:
                continue
            allowed = set(facts.get(key, {}).get("may_sit_over", []))
            if not where <= allowed:
                off = sorted(where - allowed)
                name = (
                    "arrival_opens_without_a_part_hook"
                    if row["level"] == "hook"
                    else "every_part_line_sits_on_what_it_is_about"
                )
                found[name].append(
                    f"“{row['text']}” ({key}: {facts.get(key, {}).get('about')}) over {off}"
                )
            if key.startswith("p2") and where & {"v7344", "v7345"}:
                found["fan_march_never_carries_linz_lights"].append(
                    f"“{row['text']}” ({key}) over {sorted(where)}"
                )
        if own and _HER_VOICE.search(row["text"]):
            found["no_part_line_speaks_for_her"].append(
                f"“{row['text']}” ({', '.join(own)})"
            )
        if not own and row["level"] != "hook" and not where <= stadium:
            found["match_facts_stay_on_the_stadium"].append(
                f"“{row['text']}” over {sorted(where - stadium)}"
            )
    labelled = [row for row in view if row["level"] != "detail"]
    for before, after in itertools.pairwise(labelled):
        if before["text"].casefold().strip() == after["text"].casefold().strip():
            found["no_row_repeats_the_one_before"].append(
                f"“{after['text']}” at {after['start_s']} repeats the row at {before['start_s']}"
            )
    placed = [key for row in labelled for key in _part_facts(row)]
    if again := sorted({key for key in placed if placed.count(key) > 1}):
        found["no_row_repeats_the_one_before"].append(
            f"part facts placed twice: {again}"
        )
    return found


# -- the checks -------------------------------------------------------------------------------


def run_checks(
    monkeypatch: Any, sc: Any, mixed: Any, fit: dict
) -> tuple[list[dict], dict]:
    from app.config import settings
    from app.services import researched_text

    labels = fit["labels"]
    expected = fit["expected"]
    monkeypatch.setattr(sc, "_topic_evidence", _topic_evidence(fit))
    monkeypatch.setattr(settings, "phone_text_styling_enabled", True)
    monkeypatch.setattr(settings, "story_parts_text_enabled", True)
    monkeypatch.setattr(settings, "story_part_research_enabled", False)
    off = sc.Trip(mixed, _fixtures(sc, mixed, fit))
    monkeypatch.setattr(settings, "story_part_research_enabled", True)
    trip = sc.Trip(mixed, _fixtures(sc, mixed, fit))
    # Every plan is built before any run (a run stands in for the worker's planner and leaves
    # the clip records it read behind): the market photos with no record, and searches that
    # find nothing the footage shows.
    market = {"7335", "7336", "7337", "7338"}
    blank_fixtures = copy.deepcopy(_fixtures(sc, mixed, fit))
    for row in blank_fixtures["mixed"]["visuals"]:
        if trip.short.get(row["media_id"]) in market:
            row["analysis"]["subject"] = ""
            row["analysis"]["description"] = ""
    blank = sc.Trip(mixed, blank_fixtures)
    recorded_facts = {key: row["facts"] for key, row in fit["part_searches"].items()}
    unfit_facts = {
        "p1": [f for f in recorded_facts["p1"] if f["id"] in ("fact-4", "fact-8")],
        "p2": [f for f in recorded_facts["p2"] if f["id"] == "fact-1"],
    }
    unfit = sc.Trip(mixed, _fixtures(sc, mixed, fit, unfit_facts))

    # The part-research scorecard's approving reviewer, put back after a rejecting one.
    approve = sc._approve

    def prepare(
        driver: str,
        design: str | None,
        *,
        variant: Any = None,
        reviewer: Any = None,
        **kw,
    ):
        monkeypatch.setattr(sc, "_writer", _writer_factory(fit, driver, sc, **kw))
        monkeypatch.setattr(sc, "_approve", reviewer or approve)
        return sc.prepare(monkeypatch, variant or trip, design)

    runs = {
        f"{driver}/{design or 'legacy'}": prepare(driver, design)
        for driver, design in RUNS
    }
    views = {key: rows(trip, run) for key, run in runs.items()}
    verdicts = {key: judge(view, labels) for key, view in views.items()}
    receipts = {key: sc.receipts(run) for key, run in runs.items()}
    live = recorded_rows(trip, fit)
    recorded = {
        "rows": views["recorded/A2"],
        "matches_live": [
            (r["text"], r["start_s"], r["end_s"], r["items"]) for r in live
        ]
        == [
            (r["text"], r["start_s"], r["end_s"], r["items"])
            for r in views["recorded/A2"]
        ],
        "status": getattr(runs["recorded/A2"].prepared, "status", None),
        "error": runs["recorded/A2"].error,
    }
    checks: list[dict] = []

    def failed_runs(name: str, keys: Any = None) -> str | None:
        problems = []
        for key in keys or views:
            run = runs[key]
            if run.error or getattr(run.prepared, "status", None) != "ready":
                if key == "recorded/A2":
                    continue  # the verbatim answer may be refused whole: nothing wrong is placed
                problems.append(f"{key}: research {run.error}")
            problems += [f"{key}: {p}" for p in verdicts[key].get(name, [])]
        return "; ".join(problems) or None

    def by_runs(name: str) -> dict:
        return sc._check(name, failed_runs(name), {"rows": views})

    def the_live_report_fails() -> dict:
        found = judge(live, labels)
        wrong = sorted(name for name in RED if found[name])
        why = (
            None
            if wrong == sorted(RED)
            else f"the recorded placements fail only {wrong}"
        )
        return sc._check("the_live_run_fails_this_scorecard", why, {"found": found})

    checks.append(
        sc._guarded("the_live_run_fails_this_scorecard", the_live_report_fails)
    )
    checks.append(
        sc._guarded("arrival_opens_without_a_part_hook", lambda: by_runs(RED[0]))
    )

    def market_line() -> dict:
        market = {"7335", "7336", "7337", "7338"}
        problems = []
        for key in ("follow/A2", "follow/B1"):
            lines = [
                row
                for row in views[key]
                if row["level"] != "hook"
                and any(
                    labels["facts"].get(k, {}).get("about")
                    == "Salzburg Christkindlmarkt"
                    for k in _part_facts(row)
                )
            ]
            if not lines:
                problems.append(f"{key}: no market fact over the market photos")
            elif any(not set(row["items"]) <= market for row in lines):
                problems.append(
                    f"{key}: a market line runs off the market photos: {lines}"
                )
        return sc._check(
            "market_photos_carry_a_market_fact",
            "; ".join(problems) or None,
            {"rows": views},
        )

    checks.append(sc._guarded("market_photos_carry_a_market_fact", market_line))
    checks.append(sc._guarded(RED[1], lambda: by_runs(RED[1])))

    def konditorei() -> dict:
        start, end = expected["konditorei_s"]
        fuerst = [
            row
            for view in views.values()
            for row in view
            if row["items"] == ["baabdc96"]
            and any(
                labels["facts"].get(k, {}).get("about") == "Konditorei Fürst"
                for k in _part_facts(row)
            )
        ]
        if fuerst:
            return sc._check(
                "konditorei_photo_gets_a_konditorei_fact", None, {"rows": fuerst}
            )
        floor = researched_text._MIN_WINDOW_S
        return {
            "name": "konditorei_photo_gets_a_konditorei_fact",
            "verdict": "NOT_MET",
            "why": (
                f"the Konditorei photo plays {end - start:.1f} s ({start}-{end} s); a titled "
                f"line needs {floor:.1f} s and a guide line {researched_text._GUIDE_MIN_WINDOW_S}"
                " s to be read, so it stays bare rather than share the market's line"
            ),
        }

    checks.append(sc._guarded("konditorei_photo_gets_a_konditorei_fact", konditorei))

    def fan_march() -> dict:
        why = failed_runs(RED[2])
        problems = [why] if why else []
        for key in ("follow/A2", "follow/B1", "repeat/A2"):
            got = receipts[key].get("p2", {})
            if (got.get("outcome"), got.get("facts")) != ("no_fit", 7):
                problems.append(
                    f"{key}: Linz's receipt does not say why it is bare: {got}"
                )
        return sc._check(RED[2], "; ".join(problems) or None, {"receipts": receipts})

    checks.append(sc._guarded(RED[2], fan_march))

    def her_voice() -> dict:
        why = failed_runs(RED[3])
        problems = [why] if why else []
        found = {}
        for label, voice, design in (
            ("turkish", "Biz Domplatz'ta başladık.", "A2"),
            ("english_i", "I loved the Domplatz market.", "A2"),
            # Legacy has no last-round fence of its own: the line goes, the match stays.
            ("legacy_we", "We started at Domplatz.", None),
        ):
            run = prepare("follow", design, voice=voice)
            view = rows(trip, run)
            found[label] = view
            if run.error or getattr(run.prepared, "status", None) != "ready":
                problems.append(f"{label}: research {run.error}")
            elif any(voice in row["text"] for row in view):
                problems.append(f"{label}: “{voice}” was placed")
            elif not any(not _part_facts(row) for row in view):
                problems.append(f"{label}: the match lost its lines")
        return sc._check(RED[3], "; ".join(problems) or None, {"in_her_voice": found})

    checks.append(sc._guarded(RED[3], her_voice))

    def repeats() -> dict:
        why = failed_runs(RED[4])
        problems = [why] if why else []

        def twin(_self: Any, copy_input: Any, ctx: Any = None) -> Any:
            # The hook in the words of the first match heading.
            from app.services.researched_text import DesignedCopyOutput

            out = _follow(copy_input, False)
            first = next(
                c for c in out["captions"] if not c["evidence_ids"][0].startswith("p")
            )
            out["hook"] = {
                "text": first["heading"],
                "evidence_ids": first["evidence_ids"],
            }
            return DesignedCopyOutput.model_validate(out)

        monkeypatch.setattr(sc, "_writer", lambda calls, design: twin)
        monkeypatch.setattr(sc, "_approve", approve)
        run = sc.prepare(monkeypatch, trip, "A2")
        view = rows(trip, run)
        if run.error or getattr(run.prepared, "status", None) != "ready":
            problems.append(f"twin: research {run.error}")
        elif found := judge(view, labels)[RED[4]]:
            problems.append(f"twin: {found}")
        return sc._check(RED[4], "; ".join(problems) or None, {"twin": view})

    checks.append(sc._guarded(RED[4], repeats))

    def stadium() -> dict:
        why = failed_runs("match_facts_stay_on_the_stadium")
        lost = [
            key
            for key, view in views.items()
            if key != "recorded/A2"
            and not any(not _part_facts(row) and row["level"] != "hook" for row in view)
        ]
        if lost:
            why = "; ".join(filter(None, [why, f"no match line in {lost}"]))
        return sc._check("match_facts_stay_on_the_stadium", why, {"rows": views})

    checks.append(sc._guarded("match_facts_stay_on_the_stadium", stadium))

    def linz_query() -> dict:
        from datetime import date

        run = runs["follow/A2"]
        topic = fit["research"]["topic"]
        queries = sc.part_queries(run, topic)
        sent = [prompt for query, prompt in run.prompts if query != topic]
        fixed = researched_text.GroundedResearchAgent.render_prompt(
            None,
            researched_text.ResearchRequest(
                topic="topic",
                request_quote="quote",
                today=date.fromisoformat(fit["asked_on"]),
            ),
        ).removesuffix('"topic"')
        extra = [
            p
            for p in sent
            if p not in {fixed + json.dumps(q, ensure_ascii=False) for q in queries}
        ]
        leaked = [w for w in expected["never_searched"] for p in sent if w in p]
        why = None
        if sorted(queries) != sorted(expected["queries"].values()):
            why = f"searched {queries}"
        elif extra:
            why = f"a part's search is sent more than its query and today: {extra}"
        elif leaked:
            why = f"a neighbourhood, a name read in a photo or her story reached it: {leaked}"
        return sc._check(
            "linz_is_searched_for_what_it_shows",
            why,
            {"queries": queries, "on_main": expected["queries_on_main"]},
        )

    checks.append(sc._guarded("linz_is_searched_for_what_it_shows", linz_query))

    def nothing_fits() -> dict:
        run = prepare("follow", "A2", variant=unfit)
        view = rows(unfit, run)
        got = sc.receipts(run)
        hook = [row for row in view if row["level"] == "hook"]
        why = None
        if run.error or getattr(run.prepared, "status", None) != "ready":
            why = f"research {run.error}"
        elif any(_part_facts(row) for row in view):
            why = f"a part fact was placed: {view}"
        elif {k: v["outcome"] for k, v in got.items()} != {
            "p1": "no_fit",
            "p2": "no_fit",
        }:
            why = f"the receipts do not say why every part is bare: {got}"
        elif settings.creator_words_text_enabled:
            if hook:
                why = f"with creator words on, a hook is placed over the arrival: {hook}"
        elif not hook or hook[0]["facts"] != _OCCASION["evidence_ids"]:
            why = f"the hook is not the occasion: {hook}"
        elif not any(row["level"] != "hook" for row in view):
            why = "the match lost its lines"
        return sc._check(
            "nothing_fits_leaves_every_part_bare", why, {"rows": view, "receipts": got}
        )

    checks.append(sc._guarded("nothing_fits_leaves_every_part_bare", nothing_fits))

    def blank_records() -> dict:
        run = prepare("follow", "A2", variant=blank)
        view = rows(blank, run)
        why = None
        if run.error or getattr(run.prepared, "status", None) != "ready":
            why = f"research {run.error}"
        elif placed := [r for r in view if _part_facts(r) and set(r["items"]) & market]:
            why = f"a part fact sits over clips with no record: {placed}"
        return sc._check(
            "a_clip_with_no_record_stays_bare",
            why,
            {"rows": view, "receipts": sc.receipts(run)},
        )

    checks.append(sc._guarded("a_clip_with_no_record_stays_bare", blank_records))

    def reviewer_rejects() -> dict:
        run = prepare("follow", "A2", reviewer=_reject_part_lines)
        view = rows(trip, run)
        why = None
        if run.error or getattr(run.prepared, "status", None) != "ready":
            why = f"research {run.error}"
        elif any(_part_facts(row) for row in view):
            why = f"a rejected part line was placed: {view}"
        elif not any(row["level"] != "hook" for row in view):
            why = "the match lost its lines"
        return sc._check(
            "a_rejected_part_line_costs_only_that_part", why, {"rows": view}
        )

    checks.append(
        sc._guarded("a_rejected_part_line_costs_only_that_part", reviewer_rejects)
    )

    def switch_off() -> dict:
        monkeypatch.setattr(settings, "story_part_research_enabled", False)
        try:
            run = prepare("follow", "A2", variant=off)
        finally:
            monkeypatch.setattr(settings, "story_part_research_enabled", True)
        topic = fit["research"]["topic"]
        dumped = run.prepared.model_dump(mode="json") if run.prepared else {}
        why = None
        if queries := sc.part_queries(run, topic):
            why = f"switch off still searches parts: {queries}"
        elif "part_searches" in dumped:
            why = "switch off still writes a part receipt"
        elif any(
            "fits" in w for c in run.calls for w in c.snapshot["research_windows"]
        ):
            why = "switch off still offers fits"
        return sc._check("switch_off_unchanged", why, {"rows": rows(off, run)})

    checks.append(sc._guarded("switch_off_unchanged", switch_off))
    late_state: dict = {}
    checks += _late_checks(monkeypatch, sc, fit, trip, off, views, approve, late_state)
    recorded["late_live"] = late_state.get("live")
    recorded["switch_off_digests"] = late_state.get("digests")
    return checks, recorded


def _late_checks(
    monkeypatch: Any,
    sc: Any,
    fit: dict,
    trip: Any,
    off: Any,
    views: dict,
    approve: Any,
    state: dict,
) -> list[dict]:
    """Failure modes 13-22: a writer answer refused with no time left to correct it."""
    import hashlib

    from app.config import settings
    from app.kria import research_preview
    from app.services import researched_text

    late = fit["late_reject"]
    hooks = late["stub_hooks"]
    live_left = late["deadline_s"] - late["elapsed_s"]
    prod_left = research_preview._TASK_BUDGET_S - late["elapsed_s"]
    evidence = _topic_evidence(fit)(None)[0]
    search_s = max(late["search_latency_s"])
    on_time = views["follow/A2"]
    # The match captions on time, in order: (heading, detail, facts).
    match = [
        (row["text"], detail["text"], row["facts"])
        for row in on_time
        if row["level"] == "heading" and not _part_facts(row)
        for detail in on_time
        if detail["level"] == "detail" and detail["facts"] == row["facts"]
    ]

    def run_late(
        writer: Any,
        *,
        deadline_s: float | None = None,
        reviewer: Any = None,
        variant: Any = None,
    ) -> Any:
        monkeypatch.setattr(sc, "_writer", writer)
        monkeypatch.setattr(
            sc, "_approve", _timed_review(reviewer or approve, late["review_latency_s"])
        )
        monkeypatch.setattr(sc, "_topic_evidence", lambda _fx: (evidence, search_s))
        try:
            return sc.prepare(
                monkeypatch,
                variant or trip,
                "A2",
                deadline_s=deadline_s or late["deadline_s"],
            )
        finally:
            monkeypatch.setattr(sc, "_topic_evidence", _topic_evidence(fit))
            monkeypatch.setattr(sc, "_approve", approve)

    def kept(view: list[dict], *, drop: Any) -> list[dict]:
        return [row for row in view if row["level"] != "hook" and not drop(row)]

    def receipt_problem(run: Any, wanted: list[tuple]) -> str | None:
        """``wanted``: (level, part_id, words in its text, words in its reason, failure)."""
        got = _dropped(run)
        found = [
            (d["level"], d.get("part_id"), d["text"], d["reason"], d["failure"])
            for d in got
        ]
        if len(found) != len(wanted):
            return f"the receipt names {len(found)} dropped lines, not {len(wanted)}: {got}"
        for level, part_id, words, why, failure in wanted:
            if not any(
                f[0] == level
                and f[1] == part_id
                and words in f[2]
                and why in f[3]
                and f[4] == failure
                for f in found
            ):
                return f"the receipt does not name the {level} “{words}” ({why}): {got}"
        return None

    checks: list[dict] = []

    def bad_hook() -> dict:
        found = {}
        problems = []
        for label, deadline_s, left_s in (
            ("live_130s", late["deadline_s"], live_left),
            ("prod_150s", research_preview._TASK_BUDGET_S, prod_left),
        ):
            run = run_late(
                _late_writer(late, left_s, hook=hooks["en"]), deadline_s=deadline_s
            )
            view = rows(trip, run)
            found[label] = {
                "left_s": round(left_s, 1),
                **_outcome(run),
                "rows": view,
                "dropped": _dropped(run),
            }
            if label == "live_130s":
                state["live"] = _outcome(run)
            want = kept(on_time, drop=lambda _row: False)
            if run.error or getattr(run.prepared, "status", None) != "ready":
                problems.append(f"{label}: research {_outcome(run)}")
            elif any(row["level"] == "hook" for row in view):
                problems.append(f"{label}: a hook was placed: {view}")
            elif view != want:
                problems.append(f"{label}: more than the hook went: {view} != {want}")
            elif why := receipt_problem(
                run,
                [
                    (
                        "hook",
                        "p1",
                        hooks["en"],
                        late["prepared"]["reason"],
                        "check_failed",
                    )
                ],
            ):
                problems.append(f"{label}: {why}")
        return sc._check(LATE_RED[0], "; ".join(problems) or None, found)

    checks.append(sc._guarded(LATE_RED[0], bad_hook))

    def three_at_once() -> dict:
        found = {}
        problems = []
        # On time, so the Turkish lines' own placements are known.
        sc_writer = sc._writer
        monkeypatch.setattr(
            sc, "_writer", _writer_factory(fit, "follow", lines=TR_LINES)
        )
        try:
            tr_on_time = rows(trip, sc.prepare(monkeypatch, trip, "A2"))
        finally:
            monkeypatch.setattr(sc, "_writer", sc_writer)
        _heading, repeated_text, repeated = match[2]
        cases = {
            "en": (
                _late_writer(
                    late,
                    live_left,
                    hook=hooks["en"],
                    voice="We started at Domplatz.",
                    edit=_repeat_heading,
                ),
                kept(
                    on_time,
                    drop=lambda row: _part_facts(row) or row["facts"] == repeated,
                ),
                [
                    ("hook", "p1", hooks["en"], _COLON, "check_failed"),
                    (
                        "line",
                        "p1",
                        "We started at Domplatz.",
                        "says what the creator did",
                        "check_failed",
                    ),
                    (
                        "line",
                        None,
                        repeated_text,
                        "repeats the hook or the heading",
                        "check_failed",
                    ),
                ],
            ),
            "tr": (
                _late_writer(
                    late,
                    live_left,
                    hook=hooks["tr"],
                    voice="Biz Domplatz'ta başladık.",
                    lines=TR_LINES,
                ),
                kept(tr_on_time, drop=_part_facts),
                [
                    ("hook", "p1", hooks["tr"], _COLON, "check_failed"),
                    (
                        "line",
                        "p1",
                        "Biz Domplatz'ta başladık.",
                        "says what the creator did",
                        "check_failed",
                    ),
                ],
            ),
        }
        for label, (writer, want, receipt) in cases.items():
            run = run_late(writer)
            view = rows(trip, run)
            found[label] = {**_outcome(run), "rows": view, "dropped": _dropped(run)}
            if run.error or getattr(run.prepared, "status", None) != "ready":
                problems.append(f"{label}: research {_outcome(run)}")
            elif view != want:
                problems.append(
                    f"{label}: not exactly the refused lines went: {view} != {want}"
                )
            elif why := receipt_problem(run, receipt):
                problems.append(f"{label}: {why}")
        return sc._check(LATE_RED[1], "; ".join(problems) or None, found)

    checks.append(sc._guarded(LATE_RED[1], three_at_once))

    def review_past_the_floor() -> dict:
        # Placement passes with 75 s left; the review's 8.6 s leave 66.4 s, under the floor.
        run = run_late(_late_writer(late, 75.0), reviewer=_reject_part_lines)
        view = rows(trip, run)
        want = [row for row in on_time if not _part_facts(row)]
        why = None
        if run.error or getattr(run.prepared, "status", None) != "ready":
            why = f"research {_outcome(run)}"
        elif view != want:
            why = f"not exactly the part lines went: {view} != {want}"
        else:
            market = next(
                row for row in on_time if _part_facts(row) and row["level"] == "detail"
            )
            why = receipt_problem(
                run,
                [
                    (
                        "line",
                        "p1",
                        market["text"],
                        "a part line does not fit",
                        "review_rejected",
                    )
                ],
            )
        return sc._check(
            LATE_RED[2], why, {**_outcome(run), "rows": view, "dropped": _dropped(run)}
        )

    checks.append(sc._guarded(LATE_RED[2], review_past_the_floor))

    def only_the_hook_went(run: Any, hook: str, why: str) -> str | None:
        view = rows(trip, run)
        if run.error or getattr(run.prepared, "status", None) != "ready":
            return f"research {_outcome(run)}"
        if any(row["level"] == "hook" for row in view):
            return f"a hook was placed: {view}"
        if view != kept(on_time, drop=lambda _row: False):
            return f"more than the hook went: {view}"
        return receipt_problem(run, [("hook", "p1", hook, why, "check_failed")])

    def score_hook() -> dict:
        # The occasion hook with the score fact-0 states, over the arrival in Salzburg.
        hook = "Fenerbahçe drew 2–2 at LASK"
        run = run_late(_late_writer(late, live_left, hook=hook))
        why = only_the_hook_went(run, hook, "footage from before the topic")
        return sc._check(
            LATE_RED[3],
            why,
            {**_outcome(run), "rows": rows(trip, run), "dropped": _dropped(run)},
        )

    checks.append(sc._guarded(LATE_RED[3], score_hook))

    def repeated_hook() -> dict:
        # Time to ask again (100 s left), and the corrected answer keeps the colon hook.
        run = run_late(_late_writer(late, 100.0, hook=hooks["en"], repeat=True))
        why = (
            "the writer was not asked again"
            if len(run.calls) != 2
            else only_the_hook_went(run, hooks["en"], _COLON)
        )
        return sc._check(
            LATE_RED[4],
            why,
            {
                **_outcome(run),
                "writer_calls": len(run.calls),
                "rows": rows(trip, run),
                "dropped": _dropped(run),
            },
        )

    checks.append(sc._guarded(LATE_RED[4], repeated_hook))

    def never_pinned() -> dict:
        from dataclasses import field, make_dataclass
        from types import SimpleNamespace
        from uuid import uuid4

        from pydantic import ConfigDict, create_model

        from app.schemas.research import PreparedResearch

        # make_dataclass: a ``@dataclass`` body reads its module from sys.modules, which the
        # replay CLI's by-path import never fills.
        Planned = make_dataclass(
            "Planned",
            [
                ("prepared_research", Any, field(default=None)),
                ("prepared_research_terms", Any, field(default=None)),
            ],
            frozen=True,
        )

        # The previous release's model: this one without the late-refusal field.
        previous = create_model(
            "PreviousPreparedResearch",
            __config__=ConfigDict(extra="forbid"),
            **{
                name: (field.annotation, field)
                for name, field in PreparedResearch.model_fields.items()
                if name != "dropped_lines"
            },
        )
        run = run_late(_late_writer(late, live_left, hook=hooks["en"]))
        prepared = run.prepared
        if not getattr(prepared, "dropped_lines", None):
            return sc._check(
                LATE_RED[5], f"no dropped line to pin: {_outcome(run)}", {"rows": []}
            )
        monkeypatch.setattr(research_preview, "anchor_clear", lambda _turn_id: None)
        attached = research_preview._attached(
            Planned(),
            SimpleNamespace(thread_id=uuid4(), terms=()),
            prepared,
            uuid4(),
        )
        pinned = attached.prepared_research
        problems = []
        if "dropped_lines" in pinned:
            problems.append("the approval's pin carries dropped_lines")
        try:
            previous.model_validate(pinned)
        except ValueError as exc:
            problems.append(f"the previous release cannot read the pin: {exc}")
        if not json.loads(prepared.model_dump_json()).get("dropped_lines"):
            problems.append("the cached result lost its receipt")
        return sc._check(
            LATE_RED[5],
            "; ".join(problems) or None,
            {"pinned_keys": sorted(pinned), "dropped": _dropped(run)},
        )

    checks.append(sc._guarded(LATE_RED[5], never_pinned))

    def match_line_defect() -> dict:
        run = run_late(_late_writer(late, live_left, edit=_colon_line))
        got = _outcome(run)
        heading, text, _facts = match[0]
        line = f"{heading}: {text}"
        want = {
            "error": None,
            "status": "failed",
            "texts": [],
            "failure": "check_failed",
            "reason": f"“{line}” {_COLON}; write one spoken line instead",
        }
        why = None if got == want else f"{got} != {want}"
        return sc._check(LATE_GUARDS[0], why, got)

    checks.append(sc._guarded(LATE_GUARDS[0], match_line_defect))

    def nothing_usable() -> dict:
        found = {}
        problems = []
        cases = {
            "every_line": _late_writer(
                late,
                live_left,
                hook=hooks["en"],
                voice="We started at Domplatz.",
                edit=lambda out: _colon_line(out, every=True),
            ),
            "no_match_line": _late_writer(
                late,
                live_left,
                hook=hooks["en"],
                voice="We started at Domplatz.",
                edit=_no_match_lines,
            ),
        }
        for label, writer in cases.items():
            got = _outcome(run_late(writer))
            found[label] = got
            if (got["status"], got["texts"], got["failure"]) != (
                "failed",
                [],
                "check_failed",
            ):
                problems.append(f"{label}: {got}")
            elif _COLON not in (got["reason"] or ""):
                problems.append(f"{label}: not a refusal's own reason: {got['reason']}")
        return sc._check(LATE_GUARDS[1], "; ".join(problems) or None, found)

    checks.append(sc._guarded(LATE_GUARDS[1], nothing_usable))

    def corrects() -> dict:
        found = {}
        problems = []
        for left_s in (researched_text._CORRECTION_MIN_S, 100.0):
            run = run_late(_late_writer(late, left_s, hook=hooks["en"]))
            view = rows(trip, run)
            hook = [row for row in view if row["level"] == "hook"]
            found[f"{left_s:g}s"] = {
                **_outcome(run),
                "writer_calls": len(run.calls),
                "correction": run.calls[-1].correction if run.calls else None,
                "dropped": _dropped(run),
            }
            if run.error or getattr(run.prepared, "status", None) != "ready":
                problems.append(f"{left_s:g} s: research {_outcome(run)}")
            elif len(run.calls) != 2 or _COLON not in run.calls[1].correction:
                problems.append(
                    f"{left_s:g} s: the writer was not asked again about the colon"
                )
            elif [row["text"] for row in hook] != [_OCCASION["text"]]:
                problems.append(
                    f"{left_s:g} s: the corrected hook is not placed: {hook}"
                )
            elif view != on_time or _dropped(run):
                problems.append(
                    f"{left_s:g} s: the corrected answer lost a line: {view}"
                )
        return sc._check(LATE_GUARDS[2], "; ".join(problems) or None, found)

    checks.append(sc._guarded(LATE_GUARDS[2], corrects))

    def switch_off_late() -> dict:
        found = {}
        digests = {}
        problems = []
        failed = {"error": None, **late["prepared"]}
        monkeypatch.setattr(settings, "story_part_research_enabled", False)
        try:
            for label, left_s, hook in (
                ("at_once", live_left, hooks["en"]),
                ("after_a_correction", 100.0, hooks["en"]),
                ("ready", live_left, None),
            ):
                run = run_late(
                    _late_writer(late, left_s, hook=hook, repeat=True), variant=off
                )
                got = _outcome(run)
                want = failed if hook else {**got, "status": "ready", "error": None}
                found[label] = {**got, "writer_calls": len(run.calls)}
                digests[label] = {
                    "prompts": [
                        hashlib.sha256(
                            researched_text.ResearchCopyAgent.render_prompt(
                                None, call
                            ).encode()
                        ).hexdigest()[:16]
                        for call in run.calls
                    ],
                    "prepared": hashlib.sha256(
                        json.dumps(
                            run.prepared.model_dump(mode="json")
                            if run.prepared
                            else None,
                            sort_keys=True,
                        ).encode()
                    ).hexdigest()[:16],
                }
                if got != want or not (hook or got["texts"]):
                    problems.append(f"{label}: {got} != {want}")
                elif any(
                    "fits" in w
                    for c in run.calls
                    for w in c.snapshot["research_windows"]
                ):
                    problems.append(f"{label}: switch off still offers fits")
        finally:
            monkeypatch.setattr(settings, "story_part_research_enabled", True)
        state["digests"] = digests
        return sc._check(
            LATE_GUARDS[3], "; ".join(problems) or None, {**found, "digests": digests}
        )

    checks.append(sc._guarded(LATE_GUARDS[3], switch_off_late))
    return checks


def run() -> dict:
    sc = _load("score_fenerbahce_lask_part_research", PART_RESEARCH)
    mixed = sc._load("score_fenerbahce_lask_mixed_capture", sc.MIXED)
    fit = json.loads(FIXTURE.read_text())
    with mixed._prod_settings() as monkeypatch:
        checks, recorded = run_checks(monkeypatch, sc, mixed, fit)
    summary: dict[str, int] = {"VERIFIED": 0, "FAILED": 0, "NOT_MET": 0}
    for check in checks:
        summary[check["verdict"]] += 1
    return {
        "fixture": fit["source"],
        "checks": checks,
        "recorded_answer": recorded,
        "summary": summary,
    }


def judge_report(path: Path) -> dict:
    """A live run's placements (``score_fenerbahce_lask_part_research.py --live`` writes the
    report) judged against the hand labels. A part fact is matched to its label by its text, so a
    fact the live run of KRI-1859 did not find is listed to be labelled by hand, never guessed."""
    sc = _load("score_fenerbahce_lask_part_research", PART_RESEARCH)
    mixed = sc._load("score_fenerbahce_lask_mixed_capture", sc.MIXED)
    fit = json.loads(FIXTURE.read_text())
    by_text = {
        fact["text"]: f"{part}-{fact['id']}"
        for part, row in fit["part_searches"].items()
        for fact in row["facts"]
    }
    with mixed._prod_settings():
        trip = sc.Trip(mixed, _fixtures(sc, mixed, fit))
    live = json.loads(path.read_text())
    view, unlabelled = [], {}
    for text in (live.get("prepared") or {}).get("texts") or []:
        keys = []
        for fact in text["facts"]:
            key = fact["id"]
            if fact.get("part_id"):
                key = (
                    by_text.get(fact["text"])
                    or f"{fact['part_id']}-new-{len(unlabelled)}"
                )
                if key not in fit["labels"]["facts"]:
                    unlabelled.setdefault(key, fact["text"])
            keys.append(key)
        design = text.get("design") or {}
        view.append(
            {
                "text": text["text"],
                "level": design.get("level", "explanation"),
                "start_s": text["start_s"],
                "end_s": text["end_s"],
                "items": [trip.short.get(m, m[:8]) for m in text["media_ids"]],
                "facts": keys,
            }
        )
    view.sort(
        key=lambda r: (r["start_s"], r["level"] != "hook", r["level"] == "detail")
    )
    found = judge(view, fit["labels"], frozenset(unlabelled))
    prepared = live.get("prepared") or {}
    receipts = prepared.get("part_searches") or live.get("part_searches")
    return {
        "report": str(path),
        "rows": view,
        "receipts": receipts,
        "wrong": {name: why for name, why in found.items() if why},
        "to_label": unlabelled,
        # Nothing placed, or no part searched: nothing to judge, never a pass.
        "nothing_to_judge": None
        if view and receipts
        else (
            f"{len(view)} rows and {len(receipts or [])} part receipts "
            f"(status {prepared.get('status')}, error {live.get('error')}, "
            f"reason {prepared.get('reason')!r})"
        ),
    }


def red_control(report: dict) -> tuple[bool, str]:
    """Whether this code reproduces the live run's wrong placements: the recorded answer places
    what the live run placed, and every check encoding a wrong placement fails."""
    verdicts = {check["name"]: check["verdict"] for check in report["checks"]}
    still = [name for name in RED if verdicts.get(name) != "FAILED"]
    if not report["recorded_answer"]["matches_live"]:
        return False, "the recorded answer does not reproduce the live placements"
    if still:
        return False, f"checks that should fail here pass: {still}"
    return True, "the recorded answer reproduces the live placements; " + ", ".join(
        RED
    ) + " fail"


def red_control_late(report: dict) -> tuple[bool, str]:
    """Whether this code reproduces the late live run's failure exactly (``failed``, no text,
    ``check_failed``, its reason), every late check fails on its own finding (not a crash), and
    every guard holds: run it on main before the late-refusal fix."""
    want = {"error": None, **json.loads(FIXTURE.read_text())["late_reject"]["prepared"]}
    live = report["recorded_answer"].get("late_live")
    checks = {check["name"]: check for check in report["checks"]}
    if live != want:
        return False, f"the live run's failure is not reproduced: {live} != {want}"
    still = [n for n in LATE_RED if checks.get(n, {}).get("verdict") != "FAILED"]
    crashed = [
        n
        for n in LATE_RED
        if str(checks.get(n, {}).get("why")).startswith("could not run")
    ]
    broken = [n for n in LATE_GUARDS if checks.get(n, {}).get("verdict") != "VERIFIED"]
    if still or crashed or broken:
        return False, f"pass: {still}; crashed: {crashed}; guards failing: {broken}"
    return True, (
        "the live run's failed result is reproduced (failed, no text, check_failed, "
        f"{want['reason']!r}); {', '.join(LATE_RED)} fail; {', '.join(LATE_GUARDS)} hold"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--json", action="store_true", help="print the full report as JSON"
    )
    parser.add_argument(
        "--red-control",
        nargs="?",
        const="kri-1901",
        choices=("kri-1901", "late"),
        help="exit 0 only if a live run's errors recur (kri-1901: the placements; late: the "
        "late refusal)",
    )
    parser.add_argument(
        "--judge",
        type=Path,
        metavar="REPORT",
        help="judge a live run's report against the hand labels (free)",
    )
    args = parser.parse_args(argv)
    _load(
        "score_fenerbahce_lask_mixed_capture",
        REPO / "scripts" / "kria" / "score_fenerbahce_lask_mixed_capture.py",
    )._bootstrap()
    if args.judge:
        verdict = judge_report(args.judge)
        print(json.dumps(verdict, indent=2, ensure_ascii=False))
        if verdict["nothing_to_judge"]:
            return 2
        # 3: nothing wrong among the labelled facts, but some were never judged for fit.
        return 1 if verdict["wrong"] else 3 if verdict["to_label"] else 0
    report = run()
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        for check in report["checks"]:
            line = f"{check['verdict']:9} {check['name']}"
            print(line + (f": {check['why']}" if check["why"] else ""))
        matches = report["recorded_answer"]["matches_live"]
        print(f"recorded answer reproduces the live run: {matches}")
    if args.red_control:
        ok, why = (red_control_late if args.red_control == "late" else red_control)(
            report
        )
        print(("RED CONTROL HOLDS: " if ok else "RED CONTROL BROKEN: ") + why)
        return 0 if ok else 1
    unmet = [c["name"] for c in report["checks"] if c["verdict"] == "FAILED"]
    return 0 if not unmet else 1


if __name__ == "__main__":
    raise SystemExit(main())
