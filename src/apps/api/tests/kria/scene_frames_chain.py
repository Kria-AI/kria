"""KRI-1732 on real Postgres: a made scene's frames are looked at before it reaches the creator.

The chain of ``tests/fixtures/kria_replay/kri1732_scene_frames/fixture.json`` on the KRI-1723
world (``scene_set_chain``): the real routes, designer (provider replayed), scene operation,
render task, frame check and draft. ``tests/routes/test_scene_frames_make.py`` and
``scripts/kria/score_kri1732_scene_frames.py`` (``make kria-replay FIXTURE=kri1732_scene_frames``)
drive it.
"""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import settings
from app.database import sync_session
from app.models import Job, PlanItemAsset
from app.services.generated_scenes import scenes_started_today
from tests.kria import scene_set_chain as chain

FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "kria_replay" / "kri1732_scene_frames"
FIXTURE: dict[str, Any] = json.loads((FIXTURE_PATH / "fixture.json").read_text())


def late_panel(answer: dict[str, Any]) -> dict[str, Any]:
    """The answer with a light panel behind its text that fades in after the frame the renderer
    reads the text at (the KRI-1718 ``late_panel`` case)."""
    first, last = FIXTURE["late_panel"]["fade_in"]
    broken = copy.deepcopy(answer)
    texts = [n for n in broken["scene"]["nodes"] if n["type"] == "text"]
    top = min(n["y"] for n in texts) - 120
    bottom = max(n["y"] for n in texts) + 120
    panel = {
        "id": "panel",
        "type": "rect",
        "x": 540,
        "y": (top + bottom) / 2,
        "width": 980,
        "height": bottom - top,
        "radius": 36,
        "fill": FIXTURE["late_panel"]["fill"],
        "keyframes": {
            "opacity": [
                {"frame": first, "value": 0.0, "easing": "ease-in-out-cubic"},
                {"frame": last, "value": 1.0, "easing": "ease-in-out-cubic"},
            ]
        },
    }
    broken["scene"]["nodes"].insert(0, panel)
    return broken


def install(world: chain.World) -> None:
    """The designer answers each picked idea as the fixture says: first, then when remaking."""
    for prompt, plan in FIXTURE["designs"].items():
        clean = chain.DESIGNS[prompt]
        world.replay.designs[prompt] = late_panel(clean) if plan["first"] == "late_panel" else clean
        clean_remake = {
            **clean,
            "scene": {**clean["scene"], "background": {"type": "solid", "color": "#101820"}},
        }
        world.replay.remakes[prompt] = (
            late_panel(clean_remake) if plan["remake"] == "late_panel" else clean_remake
        )


def _trace(world: chain.World) -> list[list[Any]]:
    with sync_session() as db:
        events = db.get(Job, world.job_id).pipeline_trace or []
    return [
        [e["event"], e["data"].get("stage"), e["data"].get("codes")]
        for e in events
        if e["stage"] == "scene_frame_check"
    ]


def _assets(world: chain.World) -> set[uuid.UUID]:
    with sync_session() as db:
        return set(
            db.scalars(
                select(PlanItemAsset.id).where(
                    PlanItemAsset.plan_item_id == world.item_id,
                    PlanItemAsset.analysis["source"].astext == "generated_scene",
                )
            ).all()
        )


async def run_done_when(world: chain.World, render: Any = None) -> dict[str, Any]:
    """The ticket's done-when, from ``fixture.json``: every check with its evidence. ``render``
    replaces the renderer (``render_scene`` itself where Deno runs); the ink stand-in otherwise."""
    from app.kria import scene_set
    from app.services.scene_set_open import open_server_set

    expect = FIXTURE["expect"]
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, evidence: Any) -> None:
        checks.append({"check": name, "ok": bool(ok), "evidence": evidence})

    install(world)
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    view = await chain.pick(
        world, set_id, picks=[(uuid.UUID(ideas[i].id), None) for i in FIXTURE["picks"]]
    )
    picked = [s for s in view.scenes if s.state == "making"]
    rows: dict[str, Any] = {}
    for _ in range(6):
        for scene in picked:
            view = await chain.make(world, set_id, scene.id)
            rows[scene.prompt] = next(s for s in view.scenes if s.id == scene.id)
        if all(r.state != "making" for r in rows.values()):
            break
        chain.render_pending(world, render=render)

    ops = chain.operations(world)
    firsts = [op for op in ops if op.request_metadata["frame_check"]["stage"] == "first"]
    looks = {str(op.id): op.request_metadata.get("frames") or {} for op in ops}
    check(
        "each first render fails its look and never becomes a Visual",
        len(firsts) == 2
        and all(op.failure_code == "scene_frames_failed" and op.asset_id is None for op in firsts)
        and all(looks[str(op.id)]["codes"] == expect["first_look_codes"] for op in firsts),
        [[op.state, op.failure_code, looks[str(op.id)].get("codes")] for op in firsts],
    )
    frames = {prompt: row.frames for prompt, row in rows.items()}
    check(
        "the scenes are placed remade and as her own words",
        frames == expect["frames"] and all(r.state == "ready" for r in rows.values()),
        {prompt: [row.state, row.frames, row.frames_codes] for prompt, row in rows.items()},
    )
    repairs = [p["repair"] for p in world.replay.designer_payloads if "repair" in p]
    told = [sorted({issue["code"] for issue in r["issues"]}) for r in repairs]
    check(
        "a remake is told what failed",
        len(repairs) == 2 and all(codes == expect["first_look_codes"] for codes in told),
        told,
    )
    fallback = next(op for op in ops if op.request_metadata["frame_check"]["stage"] == "fallback")
    shown = " ".join(n["text"] for n in fallback.scene_doc["nodes"] if n["type"] == "text")
    check("the fallback shows her own words", shown == expect["fallback_shows"], shown)
    paid = sorted(
        {looks[str(op.id)].get("reason") for op in ops if looks[str(op.id)]["status"] != "fail"}
    )
    check(
        "two designs and no paid look per scene at the shipped budget",
        len(world.replay.designer_payloads) == 4
        and settings.ai_openai_scene_frame_check_budget_usd == 0
        and paid == ["budget_off", "pixels_only"],
        {"designs": len(world.replay.designer_payloads), "unpaid_reasons": paid},
    )
    placed = {op.asset_id for op in ops if op.state == "ready"}
    cards = sorted(card["src_gcs_path"] for card in chain.scene_cards(world))
    check(
        "only the placed scenes are Visuals, and the draft shows them",
        _assets(world) == placed
        and cards == sorted(op.output_path for op in ops if op.state == "ready"),
        {"visuals": len(_assets(world)), "cards": len(cards)},
    )
    with sync_session() as db:
        counted = scenes_started_today(db, world.user_id)
    check(
        "the daily count is the two scenes she started, not their five renders",
        counted == 2 and len(ops) == 5,
        {"renders": len(ops), "counted": counted},
    )
    trace = _trace(world)
    check(
        "admin job-debug has each look and follow-up",
        [t[0] for t in trace].count("fail") == 3
        and {"remake", "fallback"} <= {t[0] for t in trace},
        trace,
    )
    return {
        "fixture_id": FIXTURE["fixture_id"],
        "verdict": "VERIFIED" if all(c["ok"] for c in checks) else "NOT VERIFIED",
        "checks": checks,
        "operations": [
            {
                "id": str(op.id),
                "stage": op.request_metadata["frame_check"]["stage"],
                "state": op.state,
                "failure_code": op.failure_code,
                "frames": looks[str(op.id)],
            }
            for op in ops
        ],
    }
