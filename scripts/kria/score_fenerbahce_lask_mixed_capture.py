#!/usr/bin/env python3
"""Prod thread b165db1a: a trip where only some items know when they were filmed plays in filming
order, every photo inside the part it belongs to.

The creator reused the Salzburg/Linz trip from the library: 4 videos and 15 photos. 13 items carry
their phone capture (time, mostly place); 6 photos have none (IMG_7349, IMG_7350 and one jpg are
the three library orphans whose first post was deleted; IMG_7332, IMG_7357 and one more jpg never
sat in a post holding a reading). Her first message: "... Fast switch between images I first landed
in Salzburg and took some of these pictures before going to Linz for the game". What happened
(recorded in the fixture):

* the clip-order base split the 13 dated items into Salzburg / Linz streets / stadium correctly,
  then spread the 6 undated photos evenly over the whole list (``story_parts.scatter``): two
  stadium photos landed among the Salzburg market photos and the arrival photo (IMG_7332, "snowy
  parking lot and terminal") between the stadium shots;
* the clip-intent planner read her story sentence as ``order first "Salzburg pictures"``; seated on
  that base it pulled the Salzburg photos and the terminal photo to the front, the terminal after
  the market, and left the two stadium photos ahead of the Linz street videos. The card showed
  that order and the creator confirmed it.

Failure modes, written before the fix (each is a check below):

 FM1  undated items spread over unrelated parts (a stadium photo among the market photos).
 FM2  an undated item whose camera number says it opens the trip (IMG_7332 before IMG_7333) does
      not open it; one whose number sits between two dated neighbours plays elsewhere.
 FM3  camera numbers used when they cannot be trusted (not increasing with the dated items'
      times, another device, a wrap): they must be ignored, never guessed from.
 FM4  an undated photo with no camera number (a saved jpg) lands among the market photos instead
      of the part it looks like.
 FM5  card, approval pin and render disagree (19 items, every one listed and played).
 FM6  the story sentence, seated as an order row, still moves items away from filming order.
      (It is still a ``creator_text`` entry, so that draft carries its order as the creator's:
      the plan records ``attachment``, not the parts. The order is the same; see KRI-1872.)
 FM7  an explicit creator order or a drag after confirm no longer wins over the filming order.
 FM8  edge captures break the order: a timezone-naive time, a gap of exactly two hours, two items
      filmed in the same second, everything dated, nothing dated, one item dated, the first
      upload undated.
 FM9  nothing records why an order was chosen (the card's basis, each undated item's placement).
 FM10 with ``STORY_PARTS_ORDER_ENABLED`` off anything changes.
 FM11 under an explicit filming-order ask the card leaves the montage's own capture order (which
      the render contract pins and which still spreads undated photos).

Answer key (hand-written, never from the server's order): the iPhone numbers its files in the
order it takes them, so the IMG-named items play IMG_7332, IMG_7333 ... IMG_7357; the dated
Konditorei jpg (11:24) plays after the last market photo and before the Linz streets; the dated
stadium-in-snow jpg (19:30) after the street videos and before the stadium videos; the two undated
jpgs show supporters in the stadium, so they play after the street videos. The recorded card is
the red control: the checker must reject it.

Offline: no network, no model, no database. The card is ``clip_order_card.card_for`` over
``story_parts.ledger_base`` (the card block's own composition) with the ledger entry the planner
seats for the draft's order row (``clip_order_ledger.seated_entry``); the montage is
``phone_montage_preflight.preflight_montage_plan``.
Run: ``make kria-replay FIXTURE=fenerbahce-lask-mixed-capture``.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import re
import socket
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
FIXTURE = (
    API / "tests" / "fixtures" / "kria_replay" / "fenerbahce-lask-mixed-capture" / "fixture.json"
)
TEMPLATE = API / "tests" / "kria" / "lev_m1_run2_filming_order.json"
CREATOR = uuid.UUID("00000000-0000-4000-8000-00000000b165")

_SAFE_ENV = {
    "DATABASE_URL": "postgresql+asyncpg://offline:offline@127.0.0.1:9/offline",
    "REDIS_URL": "redis://127.0.0.1:9/0",
    "STORAGE_BUCKET": "offline-scorecard",
    "STORAGE_PROVIDER": "gcs",
    "GEMINI_API_KEY": "",
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
}

FILMED = [
    "7332",
    "7333",
    "7334",
    "7335",
    "7336",
    "7337",
    "7338",
    "v7344",
    "v7345",
    "7349",
    "7350",
    "v7351",
    "7355",
    "v7356",
    "7357",
]
SALZBURG = {"7332", "7333", "7334", "7335", "7336", "7337", "7338", "baabdc96"}
KONDITOREI = "baabdc96"
SNOW_STADIUM = "40374e8e"
UNDATED_JPGS = ("2102e122", "5289c63b")
NUMBERED_UNDATED = ("7332", "7349", "7350", "7357")
STADIUM_PART = "Froschberg, Linz"
SALZBURG_PART = "Altstadt, Salzburgo"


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
        from app.config import settings

        for flag in ("kria_clip_order_ledger_enabled", "clip_facts_enabled"):
            monkeypatch.setattr(settings, flag, True)
        yield monkeypatch


def short_names(fixture: dict) -> dict[str, str]:
    """media id -> a short, stable name: its IMG number (``v`` for a video), else its uuid head."""
    out = {}
    for row in [*fixture["clip_assignments"], *fixture["visuals"]]:
        found = re.search(r"IMG_(\d{4})", row["source_filename"])
        head = row["media_id"].removeprefix("asset-").removeprefix("analysis-proxy-")[:8]
        prefix = "v" if row["kind"] == "video" else ""
        out[row["media_id"]] = f"{prefix}{found.group(1)}" if found else head
        # The worker's plan names a Visual by its bare row id.
        out[row["media_id"].removeprefix("asset-")] = out[row["media_id"]]
    return out


# ── the item, as the card and the worker read it ────────────────────────────────────────────


def _clip_rows(fixture: dict) -> list[dict]:
    """The clip assignments, on a real phone-proxy row (upload contract, original receipt)."""
    template = json.loads(TEMPLATE.read_text())["media_snapshot"]["clip_assignments"][0]
    rows = []
    for index, clip in enumerate(fixture["clip_assignments"]):
        row = copy.deepcopy(template)
        media_id = clip["media_id"]
        duration = float(clip["duration_s"])
        analysis = {
            key: value
            for key, value in row["analysis"].items()
            if key not in ("transcript", "best_moments", "on_screen_text", "understanding")
        }
        analysis.update(copy.deepcopy(clip["analysis"]), duration_s=duration)
        row.update(
            media_id=media_id,
            gcs_path=f"users/u/creation-threads/t/{media_id}",
            manifest_identity=media_id,
            source_filename=clip["source_filename"],
            storage_generation=str(1765000000000000 + index),
            library_asset_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"b165-asset-{index}")),
            library_source_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"b165-source-{index}")),
            duration_s=duration,
            analysis=analysis,
            capture=copy.deepcopy(clip["capture"]),
        )
        proxy = row["upload_contract"]["proxy"]
        proxy["duration_s"] = proxy["original"]["duration_s"] = duration
        proxy["original"]["sha256"] = f"{index:02x}" * 32
        rows.append(row)
    return rows


def _pool(fixture: dict) -> list[SimpleNamespace]:
    """The item's ready Visuals rows (``PlanItemAsset``), in upload order."""
    return [
        SimpleNamespace(
            id=uuid.UUID(row["media_id"].removeprefix("asset-")),
            kind=row["kind"],
            status="ready",
            gcs_path=f"users/u/plan/i/pool/{row['media_id'][6:14]}.jpg",
            gcs_generation="1",
            duration_s=None,
            analysis=copy.deepcopy(row["analysis"]),
            aspect=3 / 4,
            source_filename=row["source_filename"],
            user_context="",
            content_hash=None,
            capture=copy.deepcopy(row["capture"]),
        )
        for row in fixture["visuals"]
    ]


def _snapshot(rows: list[dict]) -> dict:
    return {
        "clip_paths": [row["gcs_path"] for row in rows],
        "clip_assignments": rows,
        "visuals": [],
    }


def _brief(fixture: dict, *extra: dict) -> Any:
    from app.kria.brief import CreativeBrief

    raw = copy.deepcopy(fixture["brief"])
    raw["requirements"].extend(copy.deepcopy(list(extra)))
    return CreativeBrief.model_validate(raw)


def _strategy(fixture: dict, **changes: Any) -> dict:
    return {**copy.deepcopy(fixture["creator_strategy"]), **changes}


def variant(fixture: dict, captures: dict[str, Any], names: dict[str, str] | None = None) -> dict:
    """``fixture`` with the capture of the items named in ``captures`` (short name -> capture or
    None) and the file names in ``names`` (short name -> the short name whose file it takes)."""
    out = copy.deepcopy(fixture)
    short = short_names(fixture)
    files = {short[row["media_id"]]: row["source_filename"] for row in _rows(fixture)}
    for row in _rows(out):
        key = short[row["media_id"]]
        if key in captures:
            row["capture"] = copy.deepcopy(captures[key])
        if names and key in names:
            row["source_filename"] = files[names[key]]
    return out


def _rows(fixture: dict) -> list[dict]:
    return [*fixture["clip_assignments"], *fixture["visuals"]]


class Case:
    """One draft of the item: what the card shows, what the snapshot pins, what the worker plays.

    The ledger holds what the planner writes for the draft: the entry seating its order rows on
    the base (``seated_entry``, actor ``creator_text``), then ``after`` (a drag on its card). After
    a drag the draft is carried to the dragged order (``clip_order_card.rebound``), as approval
    does.
    """

    def __init__(
        self,
        fixture: dict,
        *,
        strategy: dict | None = None,
        brief: Any = None,
        after: tuple = (),
    ) -> None:
        from app.services import clip_order_card as card_mod
        from app.services import clip_order_ledger as ledger
        from app.services.story_parts import ledger_base, story_parts_order_on

        self.short = short_names(fixture)
        self.strategy = strategy or _strategy(fixture)
        self.brief = brief or _brief(fixture)
        self.rows = _clip_rows(fixture)
        self.pool = _pool(fixture)
        snapshot = _snapshot(self.rows)
        self.base = ledger_base(
            self.rows,
            self.pool,
            facts_on=True,
            enabled=story_parts_order_on(),
            strategy=self.strategy,
            brief=self.brief,
        )
        self.seated = ledger.seated_entry(
            self.base.ids,
            self.strategy.get("resolved_clip_intents"),
            actor=ledger.CREATOR_TEXT,
            turn_id=None,
        )
        written = (*([self.seated] if self.seated else []), *after)
        self.state = ledger.current_clip_order(attachment_ids=list(self.base.ids), entries=written)
        if after:
            self.strategy, snapshot, self.state = card_mod.rebound(
                self.strategy, snapshot, written, self.base.ids
            )
        else:
            snapshot = ledger.with_clip_order_ids(snapshot, self.state)
        self.pin = card_mod.shown_pin(self.state, self.strategy, self.brief, snapshot)
        self.snapshot = ledger.with_shown(snapshot, self.pin) if self.pin else snapshot
        self.card = card_mod.card_for(
            self.state,
            self.base,
            events=[],
            brief_version=self.brief.version,
            strategy=self.strategy,
            media_snapshot=self.snapshot,
        )

    def names(self, ids: Any) -> list[str]:
        return [self.short[media_id] for media_id in ids]

    @property
    def card_ids(self) -> list[str]:
        return self.names(card["media_id"] for card in self.card["cards"])

    def card_field(self, key: str) -> dict[str, Any]:
        return {
            self.short[card["media_id"]]: card.get(key)
            for card in self.card["cards"]
            if card.get(key) is not None
        }

    def render(self, snapshot: dict | None = None) -> Any:
        """The worker's montage plan for the approved snapshot (``preflight_montage_plan``)."""
        from app.kria.turn_visuals import edit_pool_rows
        from app.services.phone_montage_preflight import preflight_montage_plan
        from app.tasks.generative_build import unified_visual

        planned = preflight_montage_plan(
            creator_id=CREATOR,
            edit_format="montage",
            brief=self.brief,
            strategy=self.strategy,
            media_snapshot=snapshot if snapshot is not None else self.snapshot,
            visuals=[
                unified_visual(row)
                for row in edit_pool_rows(
                    self.pool,
                    clip_assignments=self.rows,
                    strategy=self.strategy,
                    brief=self.brief,
                )
            ],
        )
        if not isinstance(planned, tuple):
            raise AssertionError(f"the worker would not plan this draft: {planned!r}")
        return planned[0]

    def played(self, snapshot: dict | None = None) -> list[str]:
        return self.names(self.render(snapshot).clip_ids)


# ── checks ───────────────────────────────────────────────────────────────────────────────────


def filming_violations(order: list[str]) -> list[str]:
    """Where ``order`` breaks the answer key (empty: it plays in filming order)."""
    where = {item: index for index, item in enumerate(order)}
    out = []
    numbered = [item for item in order if item in FILMED]
    if numbered != [item for item in FILMED if item in where]:
        out.append(f"camera order broken: {numbered}")
    if not where["7338"] < where[KONDITOREI] < where["v7344"]:
        out.append("the Konditorei photo is not between the market and the Linz streets")
    if not where["v7345"] < where[SNOW_STADIUM] < where["v7351"]:
        out.append("the stadium-in-snow photo is not between the streets and the stands")
    out += [f"{jpg} before the Linz streets" for jpg in UNDATED_JPGS if where[jpg] < where["v7345"]]
    return out


def _check(name: str, failure: str | None, detail: dict | None = None) -> dict:
    return {
        "name": name,
        "verdict": "VERIFIED" if failure is None else "FAILED",
        "why": failure,
        **({"detail": detail} if detail else {}),
    }


def _same(label: str, card: list[str], played: list[str]) -> str | None:
    return None if card == played else f"{label}: card {card} != played {played}"


def _joined(failures: list[str | None]) -> str | None:
    return "; ".join(f for f in failures if f) or None


def run() -> dict:
    fixture = json.loads(FIXTURE.read_text())
    short = short_names(fixture)
    recorded = {key: value for key, value in fixture["recorded"].items()}
    recorded_card = [short[m] for m in recorded["card"]]
    checks: list[dict] = []
    with _prod_settings() as monkeypatch:
        from app.config import settings
        from app.services import clip_order_card as card_mod
        from app.services import clip_order_ledger as ledger
        from app.services.story_parts import scatter

        incident = Case(fixture)
        played = incident.played()
        checks.append(
            _check(
                "card_lists_every_item",
                None
                if len(incident.card_ids) == len(set(played)) == 19
                and set(incident.card_ids) == set(played)
                else f"card {sorted(incident.card_ids)} played {sorted(played)}",
                {"card": len(incident.card_ids), "played": len(played)},
            )
        )
        checks.append(
            _check(
                "card_is_render_order",
                _same("incident", incident.card_ids, played),
                {"card": incident.card_ids},
            )
        )
        broken = filming_violations(incident.card_ids)
        checks.append(
            _check(
                "filming_order",
                None
                if not broken and filming_violations(recorded_card)
                else f"order {incident.card_ids}: {broken or 'the red control passed'}",
                {"order": incident.card_ids, "recorded": recorded_card},
            )
        )
        parts = incident.card_field("part")
        expected_part = {
            "7332": SALZBURG_PART,
            **dict.fromkeys(("7349", "7350", "7357", *UNDATED_JPGS), STADIUM_PART),
        }
        wrong_part = [
            f"{item} in {parts.get(item)}"
            for item, part in expected_part.items()
            if parts.get(item) != part
        ]
        checks.append(
            _check(
                "undated_items_join_their_part",
                _joined(wrong_part),
                {"parts": parts},
            )
        )

        # FM6: the story sentence's row, seated on the filming order, moves nothing.
        seated = incident.seated
        checks.append(
            _check(
                "story_sentence_moves_nothing",
                None
                if seated is not None
                and seated.after_ids == seated.before_ids
                and set(incident.card_field("source").values()) == {ledger.AI_STORY}
                else f"seated {incident.names(seated.after_ids) if seated else None}, sources "
                f"{incident.card_field('source')}",
            )
        )

        # FM9: why each place was chosen is on the card and in the plan record.
        default = Case(fixture, strategy=_strategy(fixture, resolved_clip_intents=None))
        unpinned = default.render(_snapshot(default.rows))
        placed = default.card_field("placed")
        recorded_parts = {
            short[media_id]: basis
            for part in unpinned.story_parts
            for media_id, basis in getattr(part, "placed", {}).items()
        }
        expected = {
            **dict.fromkeys(NUMBERED_UNDATED, "camera_number"),
            **dict.fromkeys(UNDATED_JPGS, "looks_like"),
        }
        checks.append(
            _check(
                "why_is_recorded",
                None
                if unpinned.ordering_basis == "story_parts"
                and placed == expected == recorded_parts
                and default.card.get("ordering_basis") == "story_parts"
                and default.names(unpinned.clip_ids) == default.card_ids == default.played()
                and default.pin is not None
                else f"basis {unpinned.ordering_basis}, card placed {placed}, record "
                f"{recorded_parts}, card basis {default.card.get('ordering_basis')}",
            )
        )

        # FM7: an explicit creator order and a drag after confirm both win.
        stadium_first = {
            "op": "order",
            "intent_id": "c1",
            "attribute": "the stadium photos",
            "position": "first",
            "status": "resolved",
            "ordered_members": False,
            "source_quote": "start with the stadium photos",
            "assignments": [
                {"media_id": media_id, "evidence": "stadium", "confidence": 0.9}
                for media_id, name in short.items()
                if name in {"7349", "7350", "7357"}
            ],
        }
        explicit = Case(fixture, strategy=_strategy(fixture, resolved_clip_intents=[stadium_first]))
        moved = list(incident.state.order)
        last = next(media_id for media_id, name in short.items() if name == "7357")
        moved.insert(0, moved.pop(moved.index(last)))
        drag = card_mod.drag_entry(incident.state.order, moved, None, coalesce=False)
        dragged = Case(fixture, after=(drag,))
        checks.append(
            _check(
                "creator_order_wins",
                _joined(
                    [
                        _same("explicit", explicit.card_ids, explicit.played()),
                        None
                        if set(explicit.card_ids[:3]) == {"7349", "7350", "7357"}
                        else f"explicit order not first: {explicit.card_ids}",
                        _same("drag", dragged.card_ids, dragged.played()),
                        None
                        if dragged.card_ids[0] == "7357" and dragged.pin is None
                        else f"drag lost: {dragged.card_ids}",
                    ]
                ),
            )
        )

        # FM11: "in the order I filmed it" plays the montage's capture order; the card shows it.
        filmed_row = {
            "op": "order",
            "intent_id": "order_capture_time_all",
            "attribute": "everything",
            "order_by": "capture_time",
            "status": "resolved",
            "assignments": [
                {"media_id": row["media_id"], "evidence": "filming order", "confidence": 1.0}
                for row in _rows(fixture)
            ],
        }
        filmed_ask = {
            "id": "r40",
            "kind": "order",
            "facts": {"key": "capture_time"},
            "scope": "global",
            "status": "open",
            "literal": None,
            "description": "Put everything in the order I filmed it",
            "source_turn_id": "00000000-0000-4000-8000-00000000b165",
        }
        filmed = Case(
            fixture,
            strategy=_strategy(fixture, resolved_clip_intents=[filmed_row]),
            brief=_brief(fixture, filmed_ask),
        )
        checks.append(
            _check(
                "capture_ask_card_is_render",
                _joined(
                    [
                        _same("capture ask", filmed.card_ids, filmed.played()),
                        None
                        if filmed.card.get("ordering_basis") == "capture_time"
                        and not filmed.card_field("placed")
                        else f"card basis {filmed.card.get('ordering_basis')}",
                    ]
                ),
            )
        )

        # FM3: numbers that do not follow the dated items' times are never used.
        swapped = variant(fixture, {}, names={"7333": "7355", "7355": "7333"})
        untrusted = Case(swapped)
        checks.append(
            _check(
                "untrusted_numbers_ignored",
                _joined(
                    [
                        _same("untrusted", untrusted.card_ids, untrusted.played()),
                        None
                        if "camera_number" not in untrusted.card_field("placed").values()
                        else f"numbers used: {untrusted.card_field('placed')}",
                    ]
                ),
            )
        )

        # FM8: edge captures.
        trip = {short[row["media_id"]]: row["capture"] for row in _rows(fixture)}
        naive = variant(fixture, {"7338": {"capture_time": "2026-12-09T10:53:33"}})
        threshold = variant(fixture, {SNOW_STADIUM: {"capture_time": "2026-12-09T19:31:34Z"}})
        tie = variant(fixture, {"7337": {**trip["7337"], "capture_time": "2026-12-09T10:48:32Z"}})
        all_dated = variant(
            fixture,
            {
                "7332": {"capture_time": "2026-12-09T09:58:00Z"},
                "7349": {"capture_time": "2026-12-09T19:40:00Z"},
                "7350": {"capture_time": "2026-12-09T19:41:00Z"},
                UNDATED_JPGS[0]: {"capture_time": "2026-12-09T19:45:00Z"},
                UNDATED_JPGS[1]: {"capture_time": "2026-12-09T19:46:00Z"},
                "7357": {"capture_time": "2026-12-09T20:05:00Z"},
            },
        )
        none_dated = variant(fixture, dict.fromkeys(short.values()))
        one_dated = variant(fixture, {k: None for k in short.values() if k != "v7344"})
        first_undated = variant(fixture, {"v7344": None})
        failures: list[str | None] = []
        for label, case_fixture, filmed in (
            ("naive", naive, True),
            ("two hours", threshold, True),
            ("same second", tie, True),
            ("all dated", all_dated, True),
            ("none dated", none_dated, False),
            ("one dated", one_dated, False),
            ("first upload undated", first_undated, True),
        ):
            case = Case(case_fixture, strategy=_strategy(fixture, resolved_clip_intents=None))
            failures.append(_same(label, case.card_ids, case.played()))
            if filmed and filming_violations(case.card_ids):
                failures.append(f"{label}: {filming_violations(case.card_ids)}")
            if not filmed and case.card.get("ordering_basis") == "story_parts":
                failures.append(f"{label}: story parts without two dated items")
        checks.append(_check("edge_captures_agree", _joined(failures)))

        # FM10: the switch off is the order before story parts, card and montage.
        monkeypatch.setattr(settings, "story_parts_order_enabled", False)
        off = Case(fixture)
        clips_only = [short[row["media_id"]] for row in fixture["clip_assignments"]]
        visuals = [short[row["media_id"]] for row in fixture["visuals"]]
        off_played = off.played(_snapshot(off.rows))
        checks.append(
            _check(
                "switch_off_is_byte_identical",
                None
                if off.pin is None
                and off.card_ids == clips_only
                and "ordering_basis" not in off.card
                and not off.card_field("placed")
                and off_played == scatter(clips_only, visuals)
                else f"card {off.card_ids} played {off_played}",
            )
        )
    summary = {"VERIFIED": 0, "FAILED": 0}
    for check in checks:
        summary[check["verdict"]] += 1
    return {"fixture": fixture["source"], "checks": checks, "summary": summary}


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
    return 0 if report["summary"]["VERIFIED"] == len(report["checks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
