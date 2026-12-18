#!/usr/bin/env python3
"""Prod thread 88edb12f: the clip-order card shows the order that renders, every photo in it.

The creator reused the trip of b44103a6 from the library: 6 videos and 9 photos with NO capture
time, so story parts cannot form. The planner wrote an ordered pick (`selected_media_ids`, author
"model": daytime street and market photos, the night walk, red smoke, fireworks, the stadium) and
a five-beat story. What happened (recorded in the fixture):

* the card listed 12 items: it filtered by the model's pick, which left out three photos, while
  the montage (``turn_visuals``) plays every photo nobody ruled out: 15 items played;
* neither the card nor the montage followed the planner's story: both spread the photos evenly
  between the clips in upload order, so the trip opened on the night walk and the Christmas
  market played between the stadium shots;
* nothing pinned the order the card showed, so any later change of the inputs (capture times,
  analysis, a flag) could play another one.

Failure modes, written before the fix (each is a check below):

 FM1  the card lists a different set than plays: a photo ``turn_visuals`` keeps but the model's
      pick omits is missing; a photo a videos-only ask, an exclusion, or a creator's own pick
      rules out, a photo shown on top of a video, or a clip outside the selection is listed.
 FM2  same set, other order: the card spreads photos over every clip while the montage spreads
      them over the selected clips; a welcome clip the montage seats first is not first on the
      card; a later change of inputs replans the default after the card was shown.
 FM3  the planner's story is ignored for undated media, or used where it must not be: a creator
      pick, a creator order, dated parts, a non-story direction, an ordering choice.
 FM4  a photo the planner did not list lands after the closing shot instead of beside what it
      looks like (or, sharing no words with anything, beside its upload neighbour).
 FM5  the pin outlives a creator: after a drag the shown order still plays.
 FM6  the pin is read as the creator's order: approval identity changes, the render contract
      pins it (phone verifier, spoken-welcome order off) or readiness calls it confirmed.
 FM7  an editorial plan owns the order but the card still shows another one.
 FM8  with ``STORY_PARTS_ORDER_ENABLED`` off anything changes.

Answer key (hand-written from what each item shows and the planner's five beats, never from the
model's list): the daytime street, shop and market photos come before the night walk; the walk,
the red smoke and the fireworks play in that order and before every stadium item; the two fans
smiling close the video. The recorded montage order and the recorded 12-item card are the red
controls: the checker must reject both.

Offline: no network, no model, no database. The card is ``clip_order_card.card_for`` over
``story_parts.ledger_base`` (the card block's own composition), the montage is
``phone_montage_preflight.preflight_montage_plan`` (dispatch's clip choice + the worker planner).
Run: ``make kria-replay FIXTURE=fenerbahce-lask-undated``.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import socket
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
API = REPO / "src" / "apps" / "api"
FIXTURE = API / "tests" / "fixtures" / "kria_replay" / "fenerbahce-lask-undated" / "fixture.json"
TEMPLATE = API / "tests" / "kria" / "lev_m1_run2_filming_order.json"
CREATOR = uuid.UUID("00000000-0000-4000-8000-0000000088ed")

_SAFE_ENV = {
    "DATABASE_URL": "postgresql+asyncpg://offline:offline@127.0.0.1:9/offline",
    "REDIS_URL": "redis://127.0.0.1:9/0",
    "STORAGE_BUCKET": "offline-scorecard",
    "STORAGE_PROVIDER": "gcs",
    "GEMINI_API_KEY": "",
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
}

DAY = {"84a0b9e4", "165f400b", "0c03b6a4", "8dbe8b5b"}
NIGHT_STREET = ["A68B274D", "9F23657B", "7CD4FF45"]
STADIUM = {"2cfba351", "7fdbe569", "34dcd3ea", "f2720b20", "fbce77f5", "8B5EDDF2", "0A8FCE8E"}
STADIUM |= {"2EC04176"}
CLOSING = "fbce77f5"
WELCOME = "8B5EDDF2"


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


def name(media_id: str) -> str:
    """A short, stable name: a clip's device-id head, a photo's first uuid block."""
    return str(media_id).removeprefix("asset-").removeprefix("analysis-proxy-")[:8]


# ── the item, as the card and the worker read it ────────────────────────────────────────────


def _times(dated: dict[str, str] | None, media_id: str) -> dict | None:
    when = (dated or {}).get(name(media_id))
    return {"capture_time": when} if when else None


def _clip_rows(fixture: dict, dated: dict[str, str] | None = None) -> list[dict]:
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
            source_filename=f"clip-{index:02d}.mov",
            storage_generation=str(1765000000000000 + index),
            library_asset_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"asset-{index}")),
            library_source_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"source-{index}")),
            duration_s=duration,
            analysis=analysis,
            capture=_times(dated, media_id),
        )
        proxy = row["upload_contract"]["proxy"]
        proxy["duration_s"] = proxy["original"]["duration_s"] = duration
        proxy["original"]["sha256"] = f"{index:02x}" * 32
        rows.append(row)
    return rows


def _pool(fixture: dict, dated: dict[str, str] | None = None) -> list[SimpleNamespace]:
    """The item's ready Visuals rows (``PlanItemAsset``), in upload order."""
    return [
        SimpleNamespace(
            id=uuid.UUID(row["media_id"].removeprefix("asset-")),
            kind=row["kind"],
            status="ready",
            gcs_path=f"users/u/plan/i/pool/{name(row['media_id'])}.jpg",
            gcs_generation="1",
            duration_s=None,
            analysis=copy.deepcopy(row["analysis"]),
            aspect=3 / 4,
            source_filename=f"photo-{name(row['media_id'])}.jpg",
            user_context="",
            content_hash=None,
            capture=_times(dated, row["media_id"]),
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


def _requirement(rid: str, kind: str, facts: dict, scope: str = "global") -> dict:
    return {
        "id": rid,
        "kind": kind,
        "facts": facts,
        "scope": scope,
        "status": "open",
        "literal": None,
        "description": f"{kind} {rid}",
        "source_turn_id": "00000000-0000-4000-8000-00000000f00d",
    }


def _strategy(fixture: dict, **changes: Any) -> dict:
    return {**copy.deepcopy(fixture["creator_strategy"]), **changes}


class Case:
    """One draft of the item: what the card shows, what the snapshot pins, what the worker plays."""

    def __init__(
        self,
        fixture: dict,
        *,
        strategy: dict | None = None,
        brief: Any = None,
        dated: dict[str, str] | None = None,
        roles: dict[str, str] | None = None,
        entries: tuple = (),
    ) -> None:
        from app.services import clip_order_card as card_mod
        from app.services import clip_order_ledger as ledger
        from app.services.story_parts import ledger_base, story_parts_order_on

        self.strategy = strategy or _strategy(fixture)
        self.brief = brief or _brief(fixture)
        self.rows = _clip_rows(fixture, dated)
        self.pool = _pool(fixture, dated)
        snapshot = _snapshot(self.rows)
        self.base = ledger_base(
            self.rows,
            self.pool,
            facts_on=True,
            enabled=story_parts_order_on(),
            strategy=self.strategy,
            brief=self.brief,
        )
        self.state = ledger.current_clip_order(
            attachment_ids=list(self.base.ids), entries=list(entries)
        )
        # What approval binds: a creator's order (`with_clip_order_ids`), else the shown one.
        snapshot = ledger.with_clip_order_ids(snapshot, self.state)
        planned = (
            {**snapshot, "length_plan": {"spoken_order": {"roles": roles}}} if roles else snapshot
        )
        self.pin = card_mod.shown_pin(self.state, self.strategy, self.brief, planned)
        self.snapshot = ledger.with_shown(snapshot, self.pin) if self.pin else snapshot
        self.card = card_mod.card_for(
            self.state,
            self.base,
            events=[],
            brief_version=1,
            strategy=self.strategy,
            media_snapshot=self.snapshot,
        )

    @property
    def card_ids(self) -> list[str]:
        return [name(card["media_id"]) for card in self.card["cards"]]

    def render(self, snapshot: dict | None = None) -> Any:
        """The worker's montage plan for the approved snapshot (``preflight_montage_plan``)."""
        from app.kria.turn_visuals import edit_pool_rows
        from app.services.phone_montage_preflight import preflight_montage_plan
        from app.tasks.generative_build import unified_visual

        snap = snapshot if snapshot is not None else self.snapshot
        planned = preflight_montage_plan(
            creator_id=CREATOR,
            edit_format="montage",
            brief=self.brief,
            strategy=self.strategy,
            media_snapshot=snap,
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
        return [name(media_id) for media_id in self.render(snapshot).clip_ids]


# ── checks ───────────────────────────────────────────────────────────────────────────────────


def story_violations(order: list[str]) -> list[str]:
    """Where ``order`` breaks the answer key (empty: it tells the trip)."""
    where = {item: index for index, item in enumerate(order)}
    out = []
    first_night = min(where[item] for item in NIGHT_STREET)
    out += [f"{item} after the night walk" for item in DAY if where[item] > first_night]
    if [where[item] for item in NIGHT_STREET] != sorted(where[item] for item in NIGHT_STREET):
        out.append("walk, red smoke and fireworks out of order")
    last_night = max(where[item] for item in NIGHT_STREET)
    out += [f"{item} before the street at night" for item in STADIUM if where[item] < last_night]
    if order[-1] != CLOSING:
        out.append(f"closes on {order[-1]}, not the fans smiling")
    return out


def _check(name_: str, failure: str | None, detail: dict | None = None) -> dict:
    return {
        "name": name_,
        "verdict": "VERIFIED" if failure is None else "FAILED",
        "why": failure,
        **({"detail": detail} if detail else {}),
    }


def _same(label: str, card: list[str], played: list[str]) -> str | None:
    return None if card == played else f"{label}: card {card} != played {played}"


def run() -> dict:
    _bootstrap()
    fixture = json.loads(FIXTURE.read_text())
    recorded = fixture["recorded"]
    checks: list[dict] = []
    with _prod_settings() as monkeypatch:
        from app.config import settings
        from app.kria.brief_binding import media_identity
        from app.services import clip_order_card as card_mod
        from app.services import clip_order_ledger as ledger
        from app.services.creative_copy_decisions import media_digest
        from app.services.creator_render_contract import build_render_contract

        incident = Case(fixture)
        played = incident.played()
        every = set(recorded["played"])
        checks.append(
            _check(
                "card_lists_every_played_item",
                None
                if set(incident.card_ids) == set(played) == every and set(recorded["card"]) != every
                else f"card {sorted(incident.card_ids)} played {sorted(played)}",
                {"card": len(incident.card_ids), "played": len(played)},
            )
        )
        checks.append(
            _check("card_order_is_render_order", _same("incident", incident.card_ids, played))
        )
        broken = story_violations(incident.card_ids)
        checks.append(
            _check(
                "planner_story_when_undated",
                None
                if not broken and story_violations(recorded["played"])
                else f"order {incident.card_ids}: {broken or 'red control passed'}",
                {"order": incident.card_ids},
            )
        )
        unpinned = incident.render(_snapshot(incident.rows))
        checks.append(
            _check(
                "basis_and_source_say_planner",
                None
                if unpinned.ordering_basis == "planner_order"
                and [name(m) for m in unpinned.clip_ids] == played
                and {card["source"] for card in incident.card["cards"]} == {ledger.AI_STORY}
                else f"basis {unpinned.ordering_basis}, sources "
                f"{sorted({c['source'] for c in incident.card['cards']})}",
            )
        )

        # FM1 / FM3: other drafts of the same item.
        subset = _strategy(
            fixture,
            selected_media_ids=[
                m for m in fixture["creator_strategy"]["selected_media_ids"] if "2EC04176" not in m
            ],
        )
        creator_pick = _strategy(fixture, selection_author="creator")
        fast = _strategy(fixture, direction="fast_montage")
        only_videos = _requirement("r9", "select", {"only_media_kind": "video"})
        videos_only = Case(fixture, brief=_brief(fixture, only_videos))
        overlay = Case(
            fixture,
            brief=_brief(
                fixture,
                _requirement(
                    "r9",
                    "style",
                    {"photo_placement": "overlay"},
                    scope="clip:asset-0c03b6a4-8a91-473e-b673-a8a379a26f3b",
                ),
            ),
        )
        failures = []
        for label, case in (
            ("clip subset", Case(fixture, strategy=subset)),
            ("creator pick", Case(fixture, strategy=creator_pick)),
            ("fast montage", Case(fixture, strategy=fast)),
            ("videos only", videos_only),
            ("photo on top", overlay),
        ):
            failures.append(_same(label, case.card_ids, case.played()))
        if any(m.startswith("asset-") for m in (c["media_id"] for c in videos_only.card["cards"])):
            failures.append("videos only: a photo is on the card")
        if "0c03b6a4" in overlay.card_ids:
            failures.append("photo on top: listed as a cut")
        if "2EC04176" in Case(fixture, strategy=subset).card_ids:
            failures.append("clip subset: an unselected clip is listed")
        for label, case in (
            ("creator pick", Case(fixture, strategy=creator_pick)),
            ("fast montage", Case(fixture, strategy=fast)),
        ):
            if case.render(_snapshot(case.rows)).ordering_basis == "planner_order":
                failures.append(f"{label}: the planner's list ordered it")
        failure = "; ".join(f for f in failures if f) or None
        checks.append(_check("every_draft_shape_agrees", failure))

        # Dated and mixed media: story parts order it, the card and the worker agree.
        all_dated = {
            **{key: "2026-12-09T11:00:00Z" for key in DAY},
            "A68B274D": "2026-12-09T18:00:00Z",
            "9F23657B": "2026-12-09T18:20:00Z",
            "7CD4FF45": "2026-12-09T18:40:00Z",
            **{key: "2026-12-09T20:30:00Z" for key in STADIUM},
        }
        mixed = {key: when for key, when in all_dated.items() if key not in DAY}
        failures = []
        for label, dated in (("dated", all_dated), ("mixed", mixed)):
            case = Case(fixture, dated=dated)
            failures.append(_same(label, case.card_ids, case.played()))
            if case.render(_snapshot(case.rows)).ordering_basis != "story_parts":
                failures.append(f"{label}: not ordered by story parts")
        checks.append(_check("dated_and_mixed_agree", "; ".join(f for f in failures if f) or None))

        # FM2: a welcome the clips' words seat first is first on the card too.
        clip_ids = [clip["media_id"] for clip in fixture["clip_assignments"]]
        welcome_id = next(media_id for media_id in clip_ids if WELCOME in media_id)
        welcome = Case(fixture, roles={welcome_id: "opening"})
        checks.append(
            _check(
                "welcome_leads_on_card_and_render",
                None if welcome.card_ids[0] == WELCOME else f"card opens on {welcome.card_ids[0]}",
                {"card": welcome.card_ids},
            )
            if welcome.card_ids == welcome.played()
            else _check("welcome_leads_on_card_and_render", "card != played")
        )

        # FM5: a drag after the card was shown plays the drag.
        moved = list(incident.state.order)
        moved.insert(0, moved.pop(moved.index(next(m for m in moved if CLOSING in m))))
        drag = card_mod.drag_entry(incident.state.order, moved, None, coalesce=False)
        dragged = Case(fixture, entries=(drag,))
        checks.append(
            _check(
                "creator_drag_wins",
                _same("drag", dragged.card_ids, dragged.played())
                or (None if dragged.card_ids[0] == CLOSING and dragged.pin is None else "pin kept"),
            )
        )

        # FM6: the pin is not the creator's order and not part of approval identity.
        contract = build_render_contract(
            incident.strategy,
            generation_id="g",
            brief=incident.brief,
            media_snapshot=incident.snapshot,
        )
        bare = _snapshot(incident.rows)
        checks.append(
            _check(
                "pin_is_not_identity_or_a_creator_order",
                None
                if incident.pin
                and media_identity(incident.snapshot) == media_identity(bare)
                and media_digest(incident.snapshot) == media_digest(bare)
                and not ledger.snapshot_order(incident.snapshot)
                and contract is not None
                and not contract.order_required
                else "the shown order changed identity or became a creator order",
            )
        )

        # FM7: an editorial plan owns its order: no card, nothing pinned.
        editorial = Case(fixture, strategy=_strategy(fixture, editorial_plan={"beats": []}))
        checks.append(
            _check(
                "editorial_plan_shows_no_card",
                None
                if not card_mod.card_applies(editorial.strategy) and editorial.pin is None
                else "an editorial draft shows a card the beats replace",
            )
        )

        # FM8: the switch off is the order production had, card and montage.
        monkeypatch.setattr(settings, "story_parts_order_enabled", False)
        off = Case(fixture)
        clips_only = [name(row["media_id"]) for row in fixture["clip_assignments"]]
        checks.append(
            _check(
                "switch_off_replays_prod",
                None
                if off.pin is None
                and off.card_ids == clips_only
                and off.played() == recorded["played"]
                and card_mod.card_applies(editorial.strategy)
                and ledger.snapshot_shown(incident.snapshot) == []
                else f"card {off.card_ids} played {off.played()}",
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
