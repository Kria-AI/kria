"""A chat turn offers a generated clip, on real Postgres (KRI-1822).

The copilot's answers are HAND-WRITTEN. The prompt writer is stubbed. fal is never called.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from app.database import sync_session
from app.kria import cutaway_chat
from app.models import CreationThread, CreationThreadEvent, CreatorAgentTurn
from app.tasks import scene_sets as scene_set_tasks
from tests.kria import cutaway_chain
from tests.kria import scene_chat_chain as sc

WRITTEN = (
    "Close tracking shot of anonymous football boots striking a ball on wet grass at dusk. "
    "One continuous vertical shot, no faces, no text."
)


def install(world: cutaway_chain.Cutaways, monkeypatch) -> SimpleNamespace:  # noqa: ANN001
    from app.services.client_protocol import set_client_features

    set_client_features(world.features)
    rig = sc.install(world.edit, monkeypatch)
    monkeypatch.setattr(
        scene_set_tasks.run_chat_cutaway_actions,
        "apply_async",
        lambda *a, **k: rig.enqueued.append(k["kwargs"]),
        raising=False,
    )
    monkeypatch.setattr(cutaway_chat, "write_prompt", lambda **_k: WRITTEN)
    return rig


async def chat(
    world: cutaway_chain.Cutaways,
    rig: SimpleNamespace,
    spec: dict[str, Any],
    *,
    protocol: int | None = 99,
) -> dict[str, Any]:
    rig.copilot.answers.append(spec["copilot"])
    sc.speak(world.edit, spec.get("language"))
    turn_id = await sc.submit(world.edit, spec["message"], protocol=protocol)
    status = await sc.run_turn(turn_id)
    with sync_session() as db:
        turn = db.get(CreatorAgentTurn, uuid.UUID(turn_id))
        reply = db.scalar(
            select(CreationThreadEvent)
            .where(CreationThreadEvent.id == turn.observed_event_id)
            .limit(1)
        )
        return {
            "turn_id": turn_id,
            "status": status["status"],
            "reply": reply.content if reply is not None else None,
            "cutaway_actions": (turn.plan_json or {}).get("cutaway_actions"),
            "enqueued": len(rig.enqueued),
        }


async def run_enqueued(rig: SimpleNamespace) -> list[list[str]]:
    import asyncio
    import contextvars

    jobs, rig.enqueued[:] = list(rig.enqueued), []
    return [
        await asyncio.to_thread(
            contextvars.Context().run, scene_set_tasks.run_chat_cutaway_actions.run, **kwargs
        )
        for kwargs in jobs
    ]


def offers(world: cutaway_chain.Cutaways) -> dict[str, Any]:
    with sync_session() as db:
        return dict(
            (db.get(CreationThread, world.edit.thread_id).state or {}).get(cutaway_chat.STATE_KEY)
            or {}
        )


def redrive() -> int:
    import contextvars

    return contextvars.Context().run(scene_set_tasks.redrive_chat_cutaway_actions.run)


def age_turn(turn_id: str, *, seconds: int) -> None:
    from sqlalchemy import text

    with sync_session() as db:
        db.execute(
            text(
                "update creator_agent_turns set created_at = now() - make_interval(secs => :s), "
                "updated_at = now() - make_interval(secs => :s) where id = :id"
            ),
            {"s": seconds, "id": turn_id},
        )
        db.commit()


def events(
    world: cutaway_chain.Cutaways, event_type: str = cutaway_chat.EVENT_TYPE
) -> list[CreationThreadEvent]:
    with sync_session() as db:
        rows = db.scalars(
            select(CreationThreadEvent)
            .where(
                CreationThreadEvent.thread_id == world.edit.thread_id,
                CreationThreadEvent.event_type == event_type,
            )
            .order_by(CreationThreadEvent.sequence)
        ).all()
        db.expunge_all()
        return list(rows)
