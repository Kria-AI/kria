"""The scenes a creator picked before her first Talking video, as cards of that video (KRI-1716).

The first render takes every planned scene (``scene_set.planned_records``) whose operation is
``ready`` when the worker compiles, and never waits for one that is not: the phone's make places
that one in the draft after the video (``scene_set_open.settle_planned``). A scene plays full
screen and muted over her words, as a placed scene does (``scene_placement.place``), so the
make that follows the video finds it there by its file and writes nothing. A ``segment`` idea
plays as a cover in the first video.

Times are on the original take, the clock of the worker's words and of every overlay card before
a cleanup cut moves them. The window was chosen before the render, on words timed by their share
of a sentence; the quote is found again in the real words and the scene starts where she says it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings

CARD_PREFIX = "scene-"


@dataclass(frozen=True)
class ReadyScene:
    scene_id: str
    operation_id: str
    asset_id: str
    gcs_path: str
    generation: str
    quote: str
    own: bool
    # The window the scene was designed for, on the take clock.
    start_s: float
    length_s: float


def ready_for_job(
    open_session: Callable[[], AbstractContextManager[Session]], *, job_id: str
) -> list[ReadyScene]:
    """The planned scenes ready for ``job_id``'s render, in the order they were offered. Empty
    unless the job is a planned video's (its thread's planned sets are bound to no video yet)."""
    if not settings.generated_scenes_enabled:
        return []
    from app.kria import scene_set  # noqa: PLC0415
    from app.models import (  # noqa: PLC0415
        CreationThread,
        GeneratedMediaOperation,
        Job,
        PlanItemAsset,
    )
    from app.services.generated_scenes import generated_scenes_available  # noqa: PLC0415
    from app.services.phone_rollout import phone_subtitled_editor_lanes_supported  # noqa: PLC0415

    # Without the editor's card lanes the make after the video cannot see a card this render
    # placed, and would place the scene a second time.
    if not phone_subtitled_editor_lanes_supported():
        return []
    with open_session() as db:
        job = db.get(Job, uuid.UUID(str(job_id)))
        if job is None or job.content_plan_item_id is None:
            return []
        if not generated_scenes_available(job.user_id):
            return []
        thread = db.scalar(
            select(CreationThread)
            .where(
                CreationThread.creator_id == job.user_id,
                CreationThread.active_plan_item_id == job.content_plan_item_id,
                CreationThread.runtime_version == 2,
            )
            .order_by(CreationThread.updated_at.desc())
            .limit(1)
        )
        sets = ((thread.state or {}).get(scene_set.STATE_KEY) or {}) if thread else {}
        ready: list[ReadyScene] = []
        # The stored object's key order is not kept: the named set first, as it was offered.
        for set_id, rec in sorted(sets.items(), key=lambda kv: kv[1].get("planned") != "named"):
            if not rec.get("planned") or rec.get("video") is not None:
                continue
            for row in rec["scenes"]:
                if row["state"] != "making" or row.get("start_s") is None:
                    continue
                # The row names the operation its make follows once one answered; before that,
                # the attempt's own event id finds the one the make recorded.
                event_id = scene_set.attempt_event_id(set_id, row["id"], row["attempt"])
                found = (
                    GeneratedMediaOperation.id == uuid.UUID(row["operation_id"])
                    if row.get("operation_id")
                    else GeneratedMediaOperation.client_event_id == str(event_id)
                )
                operation = db.scalar(
                    select(GeneratedMediaOperation).where(
                        GeneratedMediaOperation.user_id == job.user_id,
                        GeneratedMediaOperation.plan_item_id == job.content_plan_item_id,
                        found,
                    )
                )
                if operation is None or operation.state != "ready" or operation.asset_id is None:
                    continue
                asset = db.get(PlanItemAsset, operation.asset_id)
                if asset is None or asset.status != "ready" or not asset.gcs_generation:
                    continue
                ready.append(
                    ReadyScene(
                        scene_id=row["id"],
                        operation_id=str(operation.id),
                        asset_id=str(asset.id),
                        gcs_path=asset.gcs_path,
                        generation=str(asset.gcs_generation),
                        quote=row["quote"],
                        own=row["own"],
                        start_s=float(row["start_s"]),
                        length_s=float(row["length_s"]),
                    )
                )
        return ready


def _overlaps(start: float, end: float, windows: Sequence[tuple[float, float]]) -> bool:
    return any(a < end and start < b for a, b in windows)


def scene_cards(
    scenes: Sequence[ReadyScene],
    *,
    words: Sequence[Any],
    take_s: float,
    taken: Sequence[tuple[float, float]],
) -> tuple[list[Any], dict[str, Any]]:
    """``(cards, receipt)``: one full-screen card per scene, in the window where the real words
    say its quote (else the window it was designed for). ``taken`` are the windows of the cards
    placed before it; a scene that would overlap one is left out (a Save refuses a full-screen
    card over another card), and so is a window past the take."""
    from app.pipeline.phone_subtitled_lanes import SubtitledOverlayCard  # noqa: PLC0415
    from app.services.scene_ideas import scene_window  # noqa: PLC0415

    claimed = [(float(a), float(b)) for a, b in taken]
    cards: list[Any] = []
    placed: list[dict[str, Any]] = []
    left_out: list[dict[str, str]] = []
    for scene in scenes:
        found = (
            scene_window(
                scene.quote,
                words,
                take_s=take_s,
                length_s=scene.length_s,
                occupied=claimed,
                designed=True,
            )
            if not scene.own
            else "own"
        )
        regrounded = not isinstance(found, str)
        start, length = found if regrounded else (scene.start_s, scene.length_s)
        end = min(start + length, take_s)
        if end <= start:
            left_out.append({"scene_id": scene.scene_id, "reason": "past_the_take"})
            continue
        if _overlaps(start, end, claimed):
            left_out.append({"scene_id": scene.scene_id, "reason": "overlaps_card"})
            continue
        card_id = f"{CARD_PREFIX}{scene.operation_id}"
        cards.append(
            SubtitledOverlayCard(
                id=card_id,
                media_id=scene.asset_id,
                gcs_path=scene.gcs_path,
                generation=scene.generation,
                start_s=round(start, 3),
                end_s=round(end, 3),
                kind="video",
                display_mode="fullscreen",
            )
        )
        claimed.append((start, end))
        placed.append(
            {
                "scene_id": scene.scene_id,
                "card_id": card_id,
                "start_s": round(start, 3),
                "end_s": round(end, 3),
                "regrounded": regrounded,
            }
        )
    return cards, {"placed": placed, "left_out": left_out}
