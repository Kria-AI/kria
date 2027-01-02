"""A chat turn adds or changes a scene, on real Postgres (KRI-1730; the chat path of KRI-1713).

From the KRI-1723 chain's two placed scenes on a phone Talking edit: a real chat turn
(``submit_turn`` -> ``run_kria_turn``) with the real planner, copilot parser, gate and commit. The
copilot's answers are HAND-WRITTEN in ``fixture.json`` (never recorded model output), so this
proves what runs behind the ops, not that a live model picks them. The proposer and designer are
replayed from the KRI-1723 fixture. The post-commit task runs when the chain says so; the phone's
resume poll is the real change route with ``{}``. Driven by
``tests/kria/test_scene_chat_postgres.py`` and ``scripts/kria/score_kri1730_scene_chat.py``
(``make kria-replay FIXTURE=kri1730_scene_chat``).
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from sqlalchemy import select, text

import app.routes.scene_sets as routes
from app.agents._runtime import ModelClient, ModelInvocation
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.kria import planner, scene_set
from app.kria.api_schemas import SubmitTurnBody
from app.kria.runtime import submit_turn
from app.kria.scene_change import SceneChangeBody
from app.models import CreationThread, CreationThreadEvent, CreatorAgentTurn, Job
from app.services.client_protocol import bind_sending_build, unbind_sending_build

# Imported before any world registers its backend: the task module installs the live one.
from app.tasks import scene_sets as scene_set_tasks
from tests.kria import scene_change_chain
from tests.kria import scene_set_chain as chain

FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "kria_replay" / "kri1730_scene_chat"
FIXTURE: dict[str, Any] = json.loads((FIXTURE_PATH / "fixture.json").read_text())


class CopilotAnswers(ModelClient):
    """The copilot's hand-written answers, one per chat turn, and every prompt it was sent."""

    def __init__(self) -> None:
        self.answers: list[dict[str, Any]] = []
        self.prompts: list[str] = []

    def invoke(self, *, model: str, prompt: str, **_: Any) -> ModelInvocation:
        self.prompts.append(prompt)
        return ModelInvocation(raw_text=json.dumps(self.answers.pop(0), ensure_ascii=False))


def install(world: chain.World, monkeypatch) -> SimpleNamespace:  # noqa: ANN001
    """Chat turns on the world's Talking edit: the runtime on, the creator's manifest fixed, the
    copilot answering from ``CopilotAnswers``, and every broker call recorded."""
    from app.tasks.kria_runtime import extract_kria_brief, run_kria_turn
    from tests.kria.test_creative_brief import _MANIFEST

    for name, value in {
        "kria_runtime_v2_enabled": True,
        "kria_creative_brief_enabled": False,
        "kria_clip_understanding_enabled": False,
        "clip_intents_enabled": False,
        "main_creator_agent_enabled": True,
    }.items():
        monkeypatch.setattr(settings, name, value)
    manifest = _MANIFEST.model_copy(update={"item_id": str(world.item_id)})
    resolver = AsyncMock(return_value=(manifest, []))
    monkeypatch.setattr(planner, "resolve_item_creator_context", resolver)
    monkeypatch.setattr("app.services.creator_sessions.resolve_item_creator_context", resolver)
    copilot = CopilotAnswers()
    monkeypatch.setattr("app.routes._copilot.default_client", lambda: copilot)
    rig = SimpleNamespace(copilot=copilot, published=[], enqueued=[], extracted=[])
    monkeypatch.setattr(
        run_kria_turn, "apply_async", lambda *a, **k: rig.published.append((a, k)), raising=False
    )
    monkeypatch.setattr(
        extract_kria_brief,
        "apply_async",
        lambda *a, **k: rig.extracted.append((a, k)),
        raising=False,
    )
    monkeypatch.setattr(
        scene_set_tasks.run_chat_scene_actions,
        "apply_async",
        lambda *a, **k: rig.enqueued.append(k["kwargs"]),
        raising=False,
    )
    monkeypatch.setattr("app.tasks.kria_runtime.nudge_kria_observer", lambda *a: None)
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        for variant in plan["variants"]:
            variant["render_status"] = "ready"
        job.assembly_plan = plan
        db.commit()
    return rig


def speak(world: chain.World, language: str | None) -> None:
    """The chat's language so far, as an earlier turn would have stored it."""
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        state = dict(thread.state or {})
        if language is None:
            state.pop("reply_language", None)
        else:
            state["reply_language"] = language
        thread.state = state
        db.commit()


def answer_for(spec: dict[str, Any], card: str | None = None) -> dict[str, Any]:
    raw = json.dumps(spec["copilot"], ensure_ascii=False)
    return json.loads(raw.replace("{card}", card or ""))


def proposer_answer(asked: list[int]) -> dict[str, Any]:
    """The KRI-1723 proposer answer with the ideas on ``asked`` sentences marked as the scene her
    request asks for (hand-written, as the rest of the answer)."""
    answer = copy.deepcopy(chain.IDEAS)
    for idea in answer["ideas"]:
        idea["asked"] = idea["sentence"] in asked
    return answer


async def submit(world: chain.World, message: str, *, protocol: int | None) -> str:
    """The creator's message from a build at ``protocol`` naming the features the world set."""
    with sync_session() as db:
        revision = int(db.get(CreationThread, world.thread_id).revision)
    token = bind_sending_build(protocol)
    try:
        async with AsyncSessionLocal() as db:
            accepted, _published = await submit_turn(
                db,
                thread_id=world.thread_id,
                creator_id=world.user_id,
                body=SubmitTurnBody(
                    message=message,
                    client_event_id=f"chat-{uuid.uuid4().hex}",
                    expected_thread_revision=revision,
                ),
            )
    finally:
        unbind_sending_build(token)
    return str(accepted.turn_id)


async def run_turn(turn_id: str) -> dict[str, str]:
    """The worker's run, in a context of its own: no request's protocol or features."""
    from app.tasks.kria_runtime import run_kria_turn

    return await asyncio.to_thread(contextvars.Context().run, run_kria_turn.run, turn_id)


async def run_enqueued(rig: SimpleNamespace) -> list[list[str]]:
    """The post-commit task, for everything the turns enqueued so far."""
    jobs, rig.enqueued[:] = list(rig.enqueued), []
    return [
        await asyncio.to_thread(
            contextvars.Context().run, scene_set_tasks.run_chat_scene_actions.run, **kwargs
        )
        for kwargs in jobs
    ]


async def deliver_with_retries(rig: SimpleNamespace) -> list[list[str]]:
    """The post-commit task as the worker runs it: the task's own retries, an error it retries
    included (``apply`` runs the retry in place)."""
    jobs, rig.enqueued[:] = list(rig.enqueued), []
    return [
        await asyncio.to_thread(
            contextvars.Context().run,
            lambda kwargs=kwargs: scene_set_tasks.run_chat_scene_actions.apply(kwargs=kwargs).get(),
        )
        for kwargs in jobs
    ]


def redrive() -> int:
    """The beat sweep that republishes the asks whose enqueue was lost."""
    return contextvars.Context().run(scene_set_tasks.redrive_chat_scene_actions.run)


def age_turn(turn_id: str, *, seconds: int, status: str | None = None) -> None:
    """The turn as it was ``seconds`` ago (the sweep reads the clock of the database)."""
    with sync_session() as db:
        db.execute(
            text(
                "update creator_agent_turns set created_at = now() - make_interval(secs => :s), "
                "updated_at = now() - make_interval(secs => :s), "
                "status = coalesce(:status, status) where id = :id"
            ),
            {"s": seconds, "status": status, "id": turn_id},
        )
        db.commit()


async def chat(
    world: chain.World,
    rig: SimpleNamespace,
    spec: dict[str, Any],
    *,
    card: str | None = None,
    protocol: int | None = chain.PROTOCOL,
) -> dict[str, Any]:
    """One chat turn with the copilot's hand-written answer: the reply and what it carried."""
    rig.copilot.answers.append(answer_for(spec, card))
    if "asked" in spec:
        world.replay.ideas = proposer_answer(spec["asked"])
    speak(world, spec.get("language"))
    turn_id = await submit(world, spec["message"], protocol=protocol)
    status = await run_turn(turn_id)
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
            "scene_actions": (turn.plan_json or {}).get("scene_actions"),
            "enqueued": len(rig.enqueued),
        }


async def resume(world: chain.World, card_id: str, change_id: str) -> Any:
    """The phone's resume poll of a change it did not start (``{}``)."""
    return await chain.call(
        world, routes.change_scene, card_id, uuid.UUID(change_id), SceneChangeBody()
    )


def scene_sets(world: chain.World) -> dict[str, Any]:
    with sync_session() as db:
        return copy.deepcopy(
            (db.get(CreationThread, world.thread_id).state or {}).get(scene_set.STATE_KEY) or {}
        )


def chat_sets(world: chain.World) -> list[dict[str, Any]]:
    return [rec for rec in scene_sets(world).values() if rec["origin"] == "chat"]


def offers(world: chain.World) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The chat's scene sets as the phone reads them, each set's newest ``scene_set`` event:
    ``(answered, asks)``. An answered set no one picked holds the scenes she named."""
    with sync_session() as db:
        rows = db.scalars(
            select(CreationThreadEvent)
            .where(
                CreationThreadEvent.thread_id == world.thread_id,
                CreationThreadEvent.event_type == scene_set.EVENT_TYPE,
            )
            .order_by(CreationThreadEvent.sequence)
        ).all()
        newest = {row.payload["set_id"]: row.payload for row in rows}
    chat = [payload for payload in newest.values() if payload["origin"] == "chat"]
    return (
        [payload for payload in chat if payload["phase"] != "ideas"],
        [payload for payload in chat if payload["phase"] == "ideas"],
    )


async def phone_makes(world: chain.World, rounds: int = 3) -> None:
    """The phone's make loop (``SceneSetCoordinator.reconcile``): the make route for every scene
    still ``making`` in any set, one it never picked included, and the render worker between
    polls, until none is ``making``."""
    for _ in range(rounds):
        making = [
            (key, row["id"])
            for key, rec in scene_sets(world).items()
            for row in rec["scenes"]
            if row["state"] == "making"
        ]
        if not making:
            return
        for key, scene_id in making:
            await chain.make(world, uuid.UUID(key), scene_id)
        chain.render_pending(world)


def shown(world: chain.World, operation_id: str) -> list[str]:
    op = next(op for op in chain.operations(world) if str(op.id) == operation_id)
    return [node.get("text") for node in op.scene_doc["nodes"]]


async def placed(world: chain.World) -> list[Any]:
    """The KRI-1723 chain's two placed scenes, as their rows (picked order)."""
    _set_id, rows = await scene_change_chain.placed(world)
    return rows


def card_window(card: dict[str, Any]) -> list[float]:
    return [round(card["start_s"], 3), round(card["end_s"], 3)]


def row_of(world: chain.World, card_id: str) -> dict[str, Any]:
    """The ready row whose scene ``card_id`` shows."""
    return next(
        row
        for rec in scene_sets(world).values()
        for row in rec["scenes"]
        if row.get("placement_id") == card_id and row["state"] == "ready"
    )


def changes(world: chain.World, card_id: str) -> list[dict[str, Any]]:
    return row_of(world, card_id).get("changes") or []


def copilot_saw(rig: SimpleNamespace) -> str:
    """The prompt of the newest copilot call."""
    return rig.copilot.prompts[-1]


async def make_change(world: chain.World, rig: SimpleNamespace, card_id: str) -> dict[str, Any]:
    """Run what a chat turn enqueued, then the phone's resume poll until the render, the render,
    and the poll that swaps the card: the change as the row ends up."""
    await run_enqueued(rig)
    (change,) = [c for c in changes(world, card_id) if c["state"] == "making"]
    await resume(world, card_id, change["id"])
    chain.render_pending(world)
    await resume(world, card_id, change["id"])
    return next(c for c in changes(world, card_id) if c["id"] == change["id"])


async def run_done_when(world: chain.World, rig: SimpleNamespace) -> dict[str, Any]:
    """The tickets' done-when, from ``fixture.json``: every check with its evidence."""
    turns, expect = FIXTURE["turns"], FIXTURE["expect"]
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, evidence: Any) -> None:
        checks.append({"check": name, "ok": bool(ok), "evidence": evidence})

    def rows(sets: list[dict[str, Any]]) -> list[list[tuple[str, str]]]:
        return [[(row["title"], row["state"]) for row in s["scenes"]] for s in sets]

    def named_card(request: str) -> dict[str, Any]:
        answered, _asks = offers(world)
        (named,) = [s for s in answered if s["request"] == request]
        (row,) = named["scenes"]
        card = next((c for c in chain.scene_cards(world) if c["id"] == row["placement_id"]), {})
        return {"title": row["title"], "state": row["state"], "window": card and card_window(card)}

    first, second = await placed(world)
    operations = len(chain.operations(world))
    designed = len(world.replay.designed_prompts())
    turn = await chat(world, rig, turns["open_en"])
    outcomes = await run_enqueued(rig)
    answered, asks = offers(world)
    title, window = expect["named"]["open_en"]
    check(
        "EN ask: the scene she named is made without a pick, the other idea waits for her pick",
        turn["reply"].startswith("Working on scenes for that.")
        and outcomes == [["opened"]]
        and rows(answered) == [[(title, "making")]]
        and rows(asks) == [[("Training days", "idea")]]
        and [s["max_scenes"] for s in asks] == [48]
        and {s["request"] for s in answered + asks} == {"a scene about the formation"},
        {"reply": turn["reply"], "outcomes": outcomes, "named": rows(answered), "asks": rows(asks)},
    )
    check(
        "nothing designed or rendered before the phone's make",
        len(chain.operations(world)) == operations,
        len(chain.operations(world)) - operations,
    )
    await phone_makes(world)
    made = named_card("a scene about the formation")
    check(
        "the phone's make loop makes the named scene and places it over her words, no tap",
        made == {"title": title, "state": "ready", "window": window},
        made,
    )
    turn = await chat(world, rig, turns["open_tr"])
    outcomes = await run_enqueued(rig)
    await phone_makes(world)
    title, window = expect["named"]["open_tr"]
    made = named_card("antrenman günlerini gösteren bir sahne")
    check(
        "TR ask: a Turkish reply, her Turkish words as the request, the scene she named made",
        turn["reply"].startswith("Bunun için sahneler hazırlıyorum.")
        and outcomes == [["opened"]]
        and made == {"title": title, "state": "ready", "window": window},
        {"reply": turn["reply"], "outcomes": outcomes, "made": made},
    )
    _answered, asks = offers(world)
    check(
        "only the named scenes are designed, each once; an offered idea waits for her pick",
        world.replay.designed_prompts()[designed:]
        == ["The 4-3-3 drawn on a pitch", "The three training days as a list"]
        and all(row["operation_id"] is None for s in asks for row in s["scenes"]),
        world.replay.designed_prompts()[designed:],
    )

    turn = await chat(world, rig, turns["again"], card=second.placement_id)
    check(
        "asking for the same scene again waits for an edited prompt",
        not turn["scene_actions"]
        and not turn["enqueued"]
        and not changes(world, second.placement_id),
        turn["reply"],
    )
    spec = turns["prompt"]
    world.replay.designs[spec["copilot"]["ops"][0]["prompt"]] = scene_change_chain.answer(
        spec["answer"]
    )
    turn = await chat(world, rig, spec, card=first.placement_id)
    change = await make_change(world, rig, first.placement_id)
    row = row_of(world, first.placement_id)
    check(
        "a new idea: her words are the prompt and the new scene shows them",
        change["state"] == "ready"
        and change["prompt_by_creator"] is True
        and shown(world, row["operation_id"]) == expect["prompt_shows"],
        {"reply": turn["reply"], "prompt": change["prompt"]},
    )
    before = len(changes(world, first.placement_id))
    turn = await chat(world, rig, turns["words_too_long_tr"], card=first.placement_id)
    check(
        "a Turkish word too long for its place is refused in Turkish and nothing is recorded",
        "sığmıyor" in (turn["reply"] or "")
        and turn["enqueued"] == 0
        and len(changes(world, first.placement_id)) == before,
        turn["reply"],
    )
    turn = await chat(world, rig, turns["unknown_card"])
    check(
        "a card MADE SCENES does not list is never invented",
        not turn["scene_actions"] and turn["enqueued"] == 0,
        turn["reply"],
    )
    windows = sorted(card_window(card) for card in chain.scene_cards(world))
    check(
        "every changed scene keeps its window beside the named ones",
        windows == expect["windows_with_named"],
        windows,
    )
    return {
        "fixture_id": FIXTURE["fixture_id"],
        "verdict": "VERIFIED" if all(c["ok"] for c in checks) else "NOT VERIFIED",
        "label": "copilot answers are hand-written, not recorded model output",
        "checks": checks,
        "cards": chain.scene_cards(world),
    }
