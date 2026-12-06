"""Changing a made scene on real Postgres, from the KRI-1723 chain's two placed scenes (KRI-1713).

The real routes, the real designer behind the replayed provider, the real scene operation and
render task (the renderer is the FFmpeg stand-in) and the real draft. Driven by
``tests/routes/test_scene_change.py`` and ``scripts/kria/score_kri1713_scene_change.py``
(``make kria-replay FIXTURE=kri1713_scene_change``).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException

import app.routes.scene_sets as routes
from app.database import sync_session
from app.kria import scene_set
from app.kria.scene_change import SceneChangeBody
from app.models import CreationThread, GeneratedMediaOperation
from app.services.phone_sources import PHONE_VISUALS_FIELD
from tests.kria import scene_set_chain as chain

FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "kria_replay" / "kri1713_scene_change"
FIXTURE: dict[str, Any] = json.loads((FIXTURE_PATH / "fixture.json").read_text())


def answer(spec: dict[str, Any]) -> dict[str, Any]:
    return chain.scene_answer(*spec["lines"], facts=[chain.cite(*fact) for fact in spec["facts"]])


async def placed(
    world: chain.World, picks: list[tuple[int, str | None]] | None = None
) -> tuple[uuid.UUID, list[Any]]:
    """The KRI-1723 chain up to its placed scenes, as the set's rows (picked order). ``picks``
    is (idea index, edited prompt); the fixture's two picks by default."""
    from app.services.scene_set_open import open_server_set

    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    chosen = picks or [(p["idea"], p.get("prompt")) for p in chain.FIXTURE["picks"]]
    view = await chain.pick(
        world, set_id, picks=[(uuid.UUID(ideas[i].id), prompt) for i, prompt in chosen]
    )
    ids = [s.id for s in view.scenes if s.state == "making"]
    for scene_id in ids:
        await chain.make(world, set_id, scene_id)
    chain.render_pending(world)
    for scene_id in ids:
        view = await chain.make(world, set_id, scene_id)
    return set_id, [row(view, scene_id) for scene_id in ids]


def row(view: Any, scene_id: str) -> Any:
    return next(s for s in view.scenes if s.id == str(scene_id))


def by_card(view: Any, card_id: str) -> Any:
    return next(s for s in view.scenes if s.placement_id == card_id)


async def words(world: chain.World, card_id: str) -> Any:
    return await chain.call(world, routes.scene_words, card_id)


async def change(world: chain.World, card_id: str, change_id: uuid.UUID, **body: Any) -> Any:
    return await chain.call(world, routes.change_scene, card_id, change_id, SceneChangeBody(**body))


async def refused(world: chain.World, card_id: str, **body: Any) -> HTTPException:
    try:
        await change(world, card_id, uuid.uuid4(), **body)
    except HTTPException as exc:
        return exc
    raise AssertionError("the change was not refused")


async def changed(world: chain.World, card_id: str, change_id: uuid.UUID, **body: Any) -> Any:
    """Send a change, let the worker render, then the phone's poll that swaps the card."""
    await change(world, card_id, change_id, **body)
    chain.render_pending(world)
    return await change(world, card_id, change_id)


async def undo_change(world: chain.World, card_id: str, change_id: uuid.UUID | str) -> Any:
    return await chain.call(world, routes.undo_scene_change, card_id, uuid.UUID(str(change_id)))


def card(world: chain.World, card_id: str) -> dict[str, Any] | None:
    return next((c for c in chain.scene_cards(world) if c["id"] == card_id), None)


def operation(operation_id: str | uuid.UUID) -> GeneratedMediaOperation:
    with sync_session() as db:
        row = db.get(GeneratedMediaOperation, uuid.UUID(str(operation_id)))
        db.expunge(row)
        return row


def shown(operation_id: str | uuid.UUID) -> list[str]:
    return [node.get("text") for node in operation(operation_id).scene_doc["nodes"]]


def set_language(world: chain.World, language: str) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        thread.state = {**(thread.state or {}), "reply_language": language}
        db.commit()


def save_paths(world: chain.World) -> dict[float, str]:
    """What a Save of the draft would play full screen: each clip's start on the full-screen
    track and the exact file it plays, through the real commit preparation and device recipe
    (nothing persisted)."""
    from app.services.device_render import device_status
    from tests.e2e_suggestions.test_r9_place_generated_image import commit, load_job

    draft = chain.head(world)
    cards = (draft.snapshot_json or {}).get("editor_payload", {}).get("media_overlays") or []
    job = load_job(world)
    commit(job, world, media_overlays=list(cards))
    recipe = device_status(job, "subtitled").request.recipe
    files = {asset.id: asset.relative_path for asset in recipe.assets}
    pinned = {
        f"visual-{v['media_id']}": v["gcs_path"] for v in job.assembly_plan[PHONE_VISUALS_FIELD]
    }
    track = next(t for t in recipe.tracks if t.id == "subtitled-fullscreen")
    return {
        round(c.timeline_start, 3): pinned.get(files[c.source_asset_id], files[c.source_asset_id])
        for c in track.clips
    }


async def run_done_when(world: chain.World) -> dict[str, Any]:
    """The ticket's done-when from ``fixture.json``: every check with its evidence."""
    expect = FIXTURE["expect"]
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, evidence: Any) -> None:
        checks.append({"check": name, "ok": bool(ok), "evidence": evidence})

    set_id, scenes = await placed(world)
    first, second = scenes
    windows = {
        s.placement_id: [card(world, s.placement_id)[k] for k in ("start_s", "end_s")]
        for s in scenes
    }
    check("two scenes placed", sorted(windows.values()) == expect["windows"], windows)

    spec = FIXTURE["edit_prompt"]
    world.replay.designs[spec["prompt"]] = answer(spec["answer"])
    designed = len(world.replay.designer_payloads)
    revisions = chain.drafts(world)
    edit_id = uuid.uuid4()
    view = await changed(
        world,
        first.placement_id,
        edit_id,
        kind="prompt",
        operation_id=first.operation_id,
        prompt=spec["prompt"],
    )
    after = by_card(view, first.placement_id)
    payload = world.replay.designer_payloads[-1]
    check(
        "Edit prompt designs once, for the words under the card",
        len(world.replay.designer_payloads) == designed + 1
        and payload["untrusted"]["prompt"] == spec["prompt"],
        {
            "calls": len(world.replay.designer_payloads) - designed,
            "prompt": payload["untrusted"]["prompt"],
        },
    )
    check(
        "Edit prompt receives the previous brief and drawing separately from Try again",
        "try_again" not in payload
        and payload["untrusted"]["previous_prompt"] == first.prompt
        and bool(payload["untrusted"]["previous_scene"]["nodes"]),
        {"keys": sorted(payload), "untrusted": sorted(payload["untrusted"])},
    )
    now = card(world, first.placement_id)
    check(
        "the new scene replaces the old one in the same card and window",
        after.change.state == "ready"
        and after.operation_id != first.operation_id
        and now["src_gcs_path"] == operation(after.operation_id).output_path
        and [now["start_s"], now["end_s"]] == windows[first.placement_id]
        and chain.drafts(world) == revisions + 1,
        {
            "card": now,
            "operation": after.operation_id,
            "new_revisions": chain.drafts(world) - revisions,
        },
    )
    check(
        "a prompt edit yields a different scene",
        shown(after.operation_id) == expect["edit_prompt_shows"] != shown(first.operation_id),
        {"before": shown(first.operation_id), "after": shown(after.operation_id)},
    )

    read = await words(world, first.placement_id)
    spec = FIXTURE["too_long_tr"]
    set_language(world, spec["language"])
    operations = len(chain.operations(world))
    refusal = await refused(
        world,
        first.placement_id,
        kind="words",
        operation_id=read.operation_id,
        words=[{"key": k, "text": v} for k, v in spec["words"].items()],
    )
    check(
        "a Turkish word too long for its place is refused, in Turkish, before anything is made",
        refusal.status_code == 422
        and refusal.detail["code"] == expect["too_long_code"]
        and refusal.detail["key"] in spec["words"]
        and "sığmıyor" in refusal.detail["message"]
        and len(chain.operations(world)) == operations,
        refusal.detail,
    )
    set_language(world, "en")

    spec = FIXTURE["edit_words"]
    designed = len(world.replay.designer_payloads)
    words_id = uuid.uuid4()
    view = await changed(
        world,
        first.placement_id,
        words_id,
        kind="words",
        operation_id=read.operation_id,
        words=[{"key": k, "text": v} for k, v in spec["words"].items()],
    )
    reworded = by_card(view, first.placement_id)
    now = card(world, first.placement_id)
    before_doc = operation(after.operation_id).scene_doc
    after_doc = operation(reworded.operation_id).scene_doc
    check(
        "Edit words calls no model and changes only those words",
        len(world.replay.designer_payloads) == designed
        and shown(reworded.operation_id) == expect["edit_words_shows"]
        and {**after_doc, "nodes": []} == {**before_doc, "nodes": []}
        and [{k: v for k, v in n.items() if k != "text"} for n in after_doc["nodes"]]
        == [{k: v for k, v in n.items() if k != "text"} for n in before_doc["nodes"]],
        {
            "calls": len(world.replay.designer_payloads) - designed,
            "shows": shown(reworded.operation_id),
        },
    )
    check(
        "the reworded scene plays in the same card and window",
        now["src_gcs_path"] == operation(reworded.operation_id).output_path
        and [now["start_s"], now["end_s"]] == windows[first.placement_id],
        now,
    )

    spec = FIXTURE["try_again"]
    world.replay.designs[second.prompt] = answer(spec["answer"])
    again = await changed(
        world, second.placement_id, uuid.uuid4(), kind="again", operation_id=second.operation_id
    )
    retried = by_card(again, second.placement_id)
    payload = world.replay.designer_payloads[-1]
    check(
        "Try again designs the scene's own prompt again and replaces the scene",
        payload["untrusted"]["prompt"] == second.prompt
        and shown(retried.operation_id) == expect["try_again_shows"]
        and card(world, second.placement_id)["src_gcs_path"]
        == operation(retried.operation_id).output_path,
        {"prompt": payload["untrusted"]["prompt"], "shows": shown(retried.operation_id)},
    )
    told = {
        "earlier": (payload.get("try_again") or {}).get("earlier"),
        "earlier_words": payload["untrusted"].get("earlier_words"),
    }
    check(
        "Try again tells the designer the scene it replaces and asks for a different one",
        told == expect["try_again_told"] and bool(payload.get("try_again", {}).get("ask")),
        told,
    )
    plays = save_paths(world)
    check(
        "a Save of the draft pins both new scenes at their windows",
        {
            start: path
            for start, path in plays.items()
            if start in (windows[first.placement_id][0], windows[second.placement_id][0])
        }
        == {
            windows[first.placement_id][0]: operation(reworded.operation_id).output_path,
            windows[second.placement_id][0]: operation(retried.operation_id).output_path,
        },
        plays,
    )

    revisions = chain.drafts(world)
    view = await undo_change(world, first.placement_id, words_id)
    back = by_card(view, first.placement_id)
    check(
        "Undo of Edit words brings back the scene before it",
        back.operation_id == after.operation_id
        and card(world, first.placement_id)["src_gcs_path"]
        == operation(after.operation_id).output_path
        and back.undo_change_id == str(edit_id),
        {"operation": back.operation_id, "undo_next": back.undo_change_id},
    )
    await undo_change(world, first.placement_id, words_id)
    check(
        "undoing twice changes the draft once",
        chain.drafts(world) == revisions + 1,
        chain.drafts(world) - revisions,
    )
    view = await undo_change(world, first.placement_id, edit_id)
    original = by_card(view, first.placement_id)
    check(
        "Undo again brings back the first scene, and no change is left to undo",
        original.operation_id == first.operation_id
        and card(world, first.placement_id)["src_gcs_path"]
        == operation(first.operation_id).output_path
        and original.undo_change_id is None,
        {"operation": original.operation_id, "undo_next": original.undo_change_id},
    )
    return {
        "fixture_id": FIXTURE["fixture_id"],
        "verdict": "VERIFIED" if all(c["ok"] for c in checks) else "NOT VERIFIED",
        "checks": checks,
        "operations": [
            {"id": str(op.id), "state": op.state, "prompt": op.request_metadata.get("prompt")}
            for op in chain.operations(world)
        ],
        "cards": chain.scene_cards(world),
    }
