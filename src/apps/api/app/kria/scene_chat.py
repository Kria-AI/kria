"""Add or change a scene from chat (KRI-1730; the chat path of KRI-1713).

The copilot reads the creator's message, as for any edit of a ready video. Where chat scenes are
open (``view``), it may answer with ``request_scenes {request}`` ("add a scene about the
formation") or ``change_scene {card_id, kind, prompt?, words?}`` ("try that scene again", "make the
scene show the 4-4-2 instead", "make the scene's title say 3 wins"). The model decides what she
asked for, in any language; nothing here reads her words.

Neither ask is a draft edit, and both end in paid work that runs after the turn (a proposer call;
a design and a render), so a turn only starts them:

1. ``check`` reads the thread's scene sets as they are now and keeps the asks it can start, each
   with an id derived from the turn, and writes one sentence per ask in the chat's language (the
   model's reply never describes them). The planner puts the asks and the sentences on the plan
   the turn ends as, whatever it is (``SceneTurn.carry``: ``KriaTurnPlan.scene_actions`` and
   ``scene_reply``), so a turn starts an ask only when its reply names it.
2. After the commit, the runtime enqueues ``tasks.run_chat_scene_actions`` with the turn's id
   (enqueue-only, never raises; no turn status, lease or promotion changes). ``run`` reads the asks
   from the plan the turn committed, so a turn that ended as another reply starts none:

   * ``open``: one proposer call (text only) on her words, with origin ``chat``. The ideas it
     marks ``asked`` (the scene she named) are made at once, as before the first video
     (KRI-1716, ``scene_set.asked_records``): their set is written already answered, rows
     ``making``, and the phone's make loop makes and places them through the make route (the
     daily limit, the budget and the frame check of any make). The rest is the one ask, for her
     pick. A proposer that fails still writes the ask with no ideas, so she can write her own.
   * ``change``: records the change ``making`` with no lease (``scene_change.record_change``),
     fenced on the scene ``check`` saw. The phone's resume (``SceneSetCoordinator.reconcile``
     polls every ``making`` change with ``{}``) claims it on its next thread read, and the
     scene-set machinery designs, renders and swaps it; a turn in flight holds the swap (C9).

   The enqueue can be lost (a publish that failed, a worker that died after the commit), so
   ``tasks.redrive_chat_scene_actions`` republishes the turns whose asks ``unstarted`` finds
   missing; the task retries what fails on the database, and every id derives from the turn, so
   any delivery, retry or republish repeats nothing. A turn that committed its asks can no longer
   be cancelled (``cancel_turn`` takes back only a turn that has not committed work).

Gate (``view``): the account's scene switch and the full-screen video card gate
(``generated_scenes_available``), a registered scene backend, an edit a scene can land on
(``scene_host``) and a sending build that shows scene sets (the turn's message names
``sceneSets`` at ``scene_set_min_client_protocol``). Closed: no ``scene`` family and no
``scenes`` section, so the copilot's prompt and tools are what they were.

Failure list and guard: ``tests/kria/test_scene_chat_postgres.py`` (S1 to S24).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import structlog
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.editor_ops_v2.scene_chat import made_scenes
from app.kria import scene_backend, scene_change, scene_set
from app.kria.brief import BriefUpdate, CreativeBrief, removed_target_ids
from app.kria.contracts import MAX_PLAN_RESPONSE_CHARS, KriaTurnPlan
from app.kria.reply_language import current_reply_language, say
from app.kria.scene_change import SceneChangeBody
from app.kria.text_trim import trim_at_word
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreativeBriefVersion,
    CreatorAgentTurn,
)
from app.services.generated_scenes import generated_scenes_available

log = structlog.get_logger()

# The scenes of the current video a re-plan is told about.
MAX_REMAKE_SCENES = 12
CHAT_NAMESPACE = uuid.UUID("4f9c2e61-8a3d-5b17-9e40-6d1f8b2c7a95")


class OpenScenes(BaseModel):
    """Scenes built on her words: the ones she names made at once, the rest for her to pick."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["open"] = "open"
    set_id: uuid.UUID
    request: str = Field(min_length=1, max_length=scene_set.MAX_REQUEST_CHARS)

    def set_ids(self) -> dict[scene_set.Planned, uuid.UUID]:
        """The ask keeps the turn's set id; the scenes she names get one derived from it."""
        return {"named": uuid.uuid5(CHAT_NAMESPACE, f"{self.set_id}:named"), "ideas": self.set_id}


class ChangeScene(BaseModel):
    """A made scene made again, in its card, as the phone's Edit prompt / Try again / Edit words."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["change"] = "change"
    card_id: str = Field(min_length=1, max_length=120)
    change_id: uuid.UUID
    body: SceneChangeBody


SceneAction = Annotated[OpenScenes | ChangeScene, Field(discriminator="kind")]
_ACTIONS = TypeAdapter(list[SceneAction])


@dataclass(frozen=True)
class SceneTurn:
    """What a turn starts and what it says about it."""

    actions: tuple[OpenScenes | ChangeScene, ...]
    sentences: tuple[str, ...]

    @property
    def reply(self) -> str:
        return " ".join(self.sentences)

    def payload(self) -> list[dict[str, Any]] | None:
        return [action.model_dump(mode="json") for action in self.actions] or None

    def plan(self) -> KriaTurnPlan:
        """The turn when the scene asks are all it does. Nothing started is a coded refusal."""
        from app.kria.turn_outcome import refusal_diagnostics  # noqa: PLC0415

        return KriaTurnPlan(
            mode="respond",
            turn_value="progress" if self.actions else "recovery",
            response=self.reply,
            scene_actions=self.payload(),
            diagnostics=None if self.actions else refusal_diagnostics("scene_chat_not_started"),
        )

    def carry(self, plan: KriaTurnPlan) -> KriaTurnPlan:
        """Whatever else the turn ends as, it starts these asks and says so: a respond plan ends
        with the sentences, an act plan has no response, so the runtime adds ``scene_reply`` to
        the reply it writes."""
        update: dict[str, Any] = {"scene_actions": self.payload(), "scene_reply": self.reply}
        if plan.mode == "respond":
            room = MAX_PLAN_RESPONSE_CHARS - len(self.reply) - 1
            update["response"] = f"{trim_at_word(plan.response or '', room)} {self.reply}"
        return plan.model_copy(update=update)


# -- the gate and what the copilot sees ----------------------------------------------------------


async def _sending_build_ok(db: AsyncSession) -> bool:
    """The message this turn answers came from a build that shows scene sets (its stamp)."""
    from app.services.client_protocol import parse_client_features  # noqa: PLC0415
    from app.services.phone_rollout import stamped_client_protocol  # noqa: PLC0415
    from app.services.turn_checkpoint import turn_run_id  # noqa: PLC0415

    turn_id = turn_run_id.get()
    turn = await db.get(CreatorAgentTurn, uuid.UUID(str(turn_id))) if turn_id else None
    source = (
        await db.get(CreationThreadEvent, turn.source_event_id)
        if turn is not None and turn.source_event_id is not None
        else None
    )
    stamp = source.payload if source is not None and isinstance(source.payload, dict) else {}
    return scene_set.build_ok(
        stamped_client_protocol(stamp.get("client_protocol")),
        parse_client_features(stamp.get("client_features")),
    )


def _open_for(owner_id: uuid.UUID, variant: dict[str, Any]) -> bool:
    """A Talking or Voiceover edit. ``scene_host`` is asked without the job on purpose, so a
    Montage (KRI-1717) stays closed: its scenes are clips of the sequence, not cards a change can
    swap, and every build is gated off them."""
    from app.services.scene_host import scene_host  # noqa: PLC0415

    return bool(
        generated_scenes_available(owner_id)
        and scene_backend.backend() is not None
        and scene_host(variant) is not None
    )


def _scene_words(owner_id: uuid.UUID, item_id: uuid.UUID, operation_id: str) -> list | None:
    """``[{key, text, max_chars}]`` of a made scene; None when an older schema made it."""
    from app.pipeline.scene_words import parse_stored, scene_words  # noqa: PLC0415

    backend = scene_backend.backend()
    try:
        doc = backend.scene_doc(
            owner_id=owner_id, item_id=item_id, operation_id=uuid.UUID(operation_id)
        )
    except LookupError:
        return None
    parsed = parse_stored(doc)
    return [vars(word) for word in scene_words(parsed)] if parsed is not None else None


def _shown_rows(sets: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The ready row whose scene each card shows (``scene_change._card_row``'s choice)."""
    rows: dict[str, dict[str, Any]] = {}
    for rec in sets.values():
        for row in rec["scenes"]:
            card = row.get("placement_id")
            if card and row["state"] == "ready" and row.get("operation_id"):
                rows.setdefault(card, row)
    return rows


async def _in_edit(
    db: AsyncSession, thread: CreationThread, item_id: uuid.UUID, cards: dict[Any, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The scene each of the edit's ``cards`` shows, by card id."""
    rows = _shown_rows((thread.state or {}).get(scene_set.STATE_KEY) or {})
    rows.update(
        await scene_change.reused_scene_rows(
            db,
            thread.creator_id,
            item_id,
            [card for key, card in cards.items() if key not in rows],
        )
    )
    return {card_id: row for card_id, row in rows.items() if card_id in cards}


async def view(
    db: AsyncSession,
    *,
    thread: CreationThread,
    item_id: uuid.UUID,
    variant: dict[str, Any],
) -> dict[str, Any] | None:
    """The ``scenes`` section of the copilot's snapshot (its family ``scene``), or None while chat
    scenes are closed. ``variant`` is the edit as the turn sees it: a scene whose card the editor
    took out is not listed."""
    from app.pipeline.phone_scene_segments import is_segment_row  # noqa: PLC0415

    owner_id = thread.creator_id
    if not (_open_for(owner_id, variant) and await _sending_build_ok(db)):
        return None
    cards = {
        row.get("id"): row for row in variant.get("media_overlays") or [] if isinstance(row, dict)
    }
    made = []
    for card_id, row in (await _in_edit(db, thread, item_id, cards)).items():
        card = cards[card_id]
        entry: dict[str, Any] = {
            "card_id": card_id,
            "title": row["title"],
            "shows": row["prompt"],
            "start_s": card.get("start_s"),
            "end_s": card.get("end_s"),
            "words": await asyncio.to_thread(_scene_words, owner_id, item_id, row["operation_id"]),
        }
        if any(change["state"] == "making" for change in row.get("changes") or []):
            entry["changing"] = True
        if is_segment_row(card):
            entry["segment"] = True
        made.append(entry)
    return {"made": made}


# -- what a turn starts ---------------------------------------------------------------------------


def _started(kind: str, title: str) -> str:
    if kind == "prompt":
        return say(
            en="Making “{title}” again with your idea. The new version takes its place when it's "
            "ready.",
            tr="“{title}” sahnesini senin fikrinle yeniden yapıyorum. Hazır olunca yeni hali onun "
            "yerini alacak.",
            title=title,
        )
    return say(
        en="Changing the words on “{title}”. The new version takes its place when it's ready.",
        tr="“{title}” sahnesinin yazılarını değiştiriyorum. Hazır olunca yeni hali onun "
        "yerini alacak.",
        title=title,
    )


def _not_now(reason: str, title: str) -> str:
    if reason == "changing":
        return say(
            en="“{title}” is still being changed. Ask again once it's done.",
            tr="“{title}” hâlâ değiştiriliyor. Bitince tekrar iste.",
            title=title,
        )
    if reason == "segment":
        return say(
            en="“{title}” plays as its own part of the video, so it can't be changed in place. "
            "Take it out and ask for a new scene.",
            tr="“{title}” videonun ayrı bir bölümü olarak oynuyor, bu yüzden yerinde "
            "değiştirilemiyor. Onu çıkar ve yeni bir sahne iste.",
            title=title,
        )
    return say(
        en="“{title}” is no longer in your video, so it can't be changed.",
        tr="“{title}” artık videonda değil, bu yüzden değiştirilemiyor.",
        title=title,
    )


def _words_refusal(
    owner_id: uuid.UUID, item_id: uuid.UUID, operation_id: str, edits: dict[str, str]
) -> str | None:
    """Why these words cannot go on the scene, in the chat's language; None when they can. The
    phone's Edit words checks the same before anything is recorded (C4). The change is fenced on
    this scene, so the document checked here is the one the change rewords."""
    from app.pipeline.scene_doc import SceneIssue  # noqa: PLC0415
    from app.pipeline.scene_words import reword  # noqa: PLC0415

    try:
        doc = scene_backend.backend().scene_doc(
            owner_id=owner_id, item_id=item_id, operation_id=uuid.UUID(operation_id)
        )
    except LookupError:
        issue = SceneIssue("scene_gone", "", "")
    else:
        reworded = reword(doc, edits)
        if reworded.doc is not None:
            return None
        issue = reworded.issues[0]
    return str(scene_change.word_refusal(issue, edits, current_reply_language()).detail["message"])


async def check(
    db: AsyncSession,
    *,
    thread_id: uuid.UUID,
    item_id: uuid.UUID,
    asks: list[dict[str, Any]],
    snapshot: dict[str, Any],
    creator_message: str = "",
) -> SceneTurn:
    """The asks this turn starts, from the copilot's parsed ``asks`` and the thread as it is now.
    One open and one change per card at most; a change the scene cannot take now is said, never
    recorded."""
    from app.services.turn_checkpoint import turn_run_id  # noqa: PLC0415

    turn_id = turn_run_id.get()
    thread = await db.get(CreationThread, thread_id, populate_existing=True)
    if thread is None or turn_id is None:
        await db.rollback()
        return SceneTurn((), ())
    owner_id = thread.creator_id
    sets = (thread.state or {}).get(scene_set.STATE_KEY) or {}
    rows = _shown_rows(sets)
    for ask in asks:
        card = ask.get("card_id")
        if card and card not in rows and card in (made_scenes(snapshot) or {}):
            try:
                _, _, rows[card] = await scene_change.editable_card_record(
                    db, thread, dict(sets), card
                )
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
    await db.rollback()
    from app.services.scene_duration import requested_seconds  # noqa: PLC0415

    # The copilot can paraphrase away the duration. For a single, unmixed scene
    # instruction keep the creator's timed request verbatim when this happens.
    duration = requested_seconds(creator_message) if creator_message else None

    def timed(text: str, limit: int) -> str:
        if (
            duration is not None
            and requested_seconds(text) != duration
            and len(creator_message) <= limit
        ):
            return creator_message
        return text

    listed = made_scenes(snapshot) or {}
    actions: list[OpenScenes | ChangeScene] = []
    sentences: list[str] = []
    for ask in asks:
        if ask.get("op") == "request_scenes":
            if any(isinstance(action, OpenScenes) for action in actions):
                continue
            actions.append(
                OpenScenes(
                    set_id=uuid.uuid5(CHAT_NAMESPACE, f"{turn_id}:open"),
                    request=timed(ask["request"], scene_set.MAX_REQUEST_CHARS),
                )
            )
            # Said before the proposer runs, so it holds for every outcome: the scene she named
            # made at once, ideas for her pick, or a set she describes her own scene in.
            sentences.append(
                say(
                    en="Working on scenes for that. They'll show up here.",
                    tr="Bunun için sahneler hazırlıyorum. Burada görünecekler.",
                )
            )
            continue
        card_id = ask["card_id"]
        if card_id not in listed or any(
            isinstance(action, ChangeScene) and action.card_id == card_id for action in actions
        ):
            continue
        row = rows.get(card_id)
        title = (row or listed[card_id])["title"]
        reason = (
            "gone"
            if row is None
            else "segment"
            if listed[card_id].get("segment")
            else "changing"
            if any(change["state"] == "making" for change in row.get("changes") or [])
            else None
        )
        if reason is not None:
            sentences.append(_not_now(reason, title))
            continue
        body = SceneChangeBody(
            kind=ask["kind"],
            operation_id=row["operation_id"],
            prompt=timed(ask["prompt"], scene_set.MAX_PROMPT_CHARS) if ask.get("prompt") else None,
            words=ask.get("words"),
        )
        if body.kind == "again" or (
            body.kind == "prompt" and body.prompt == " ".join(row["prompt"].split())
        ):
            sentences.append(
                say(
                    en="Tell me what you'd like changed and I'll prepare the edit again.",
                    tr="Neyi değiştirmek istediğini söyle, düzenlemeyi yeniden hazırlayayım.",
                )
            )
            continue
        if body.kind == "words":
            refusal = await asyncio.to_thread(
                _words_refusal, owner_id, item_id, row["operation_id"], body.edits()
            )
            if refusal is not None:
                sentences.append(refusal)
                continue
        actions.append(
            ChangeScene(
                card_id=card_id,
                change_id=uuid.uuid5(CHAT_NAMESPACE, f"{turn_id}:change:{card_id}"),
                body=body,
            )
        )
        sentences.append(_started(body.kind, title))
    return SceneTurn(tuple(actions), tuple(sentences))


# -- a new version of the whole video --------------------------------------------------------------


@dataclass(frozen=True)
class SceneRemake:
    """What a re-plan of a chat with scenes needs to know (KRI-1864): a new version is made
    without Kria's scenes (`generated_scenes.not_a_scene`), so their asks are not its work."""

    # The scenes in the video now, as the Main Creator reads them.
    made: tuple[dict[str, str], ...]
    # The scene asks the chat already answered, taken off the new version's request.
    removals: tuple[BriefUpdate, ...]
    # Those asks and the ones an earlier new version already took off.
    answered_ids: frozenset[str] = frozenset()

    @property
    def removed_ids(self) -> frozenset[str]:
        return removed_target_ids(self.removals)

    def off_request(self, updates: Iterable[BriefUpdate]) -> tuple[BriefUpdate, ...]:
        """``updates`` with the scene asks taken off, whatever they say about those asks."""
        kept = (u for u in updates if u.target_requirement_id not in self.removed_ids)
        return (*kept, *self.removals)

    @property
    def reply(self) -> str:
        """What the new version's plan says about her scenes."""
        if not self.made:
            return say(
                en="This new version has no scene in it yet. Ask me for one again once the video "
                "is ready.",
                tr="Bu yeni sürümde henüz sahne yok. Video hazır olunca benden yeniden "
                "isteyebilirsin.",
            )
        if len(self.made) == 1:
            return say(
                en="The scene I made isn't in this new version. It's still in your Visuals, so "
                "you can put it back once the video is ready.",
                tr="Yaptığım sahne bu yeni sürümde yok. Sahne hâlâ görsellerinde, video hazır "
                "olunca yeniden ekleyebilirsin.",
            )
        return say(
            en="The scenes I made aren't in this new version. They're still in your Visuals, so "
            "you can put them back once the video is ready.",
            tr="Yaptığım sahneler bu yeni sürümde yok. Hepsi hâlâ görsellerinde, video hazır "
            "olunca yeniden ekleyebilirsin.",
        )


async def _answered_scene_asks(
    db: AsyncSession, thread_id: uuid.UUID, brief: CreativeBrief
) -> frozenset[str]:
    """The requirements that are scene asks the chat answered: recorded by a turn whose whole
    answer was starting scene asks (`SceneTurn.plan`), and by no other turn. A turn that also did
    or refused something else carries ``scene_reply`` (`SceneTurn.carry`) or a picture request and
    is left out: which of its requirements is the scene is not known. An older ask such a turn
    reworded is hers from before the scene, so it stays too."""
    rows = await db.execute(
        select(CreatorAgentTurn.id, CreatorAgentTurn.plan_json).where(
            CreatorAgentTurn.thread_id == thread_id,
            func.jsonb_typeof(CreatorAgentTurn.plan_json["scene_actions"]) == "array",
        )
    )
    turns = {
        str(turn_id)
        for turn_id, plan in rows
        if not plan.get("scene_reply") and not plan.get("visual_request")
    }
    asks = {req.id for req in brief.requirements if req.source_turn_id in turns}
    if not asks:
        return frozenset()
    versions = await db.scalars(
        select(CreativeBriefVersion.requirements).where(CreativeBriefVersion.thread_id == thread_id)
    )
    older = {
        row.get("id")
        for requirements in versions
        for row in requirements
        if isinstance(row, dict) and row.get("source_turn_id") not in turns
    }
    return frozenset(asks - older)


async def for_remake(
    db: AsyncSession,
    *,
    thread_id: uuid.UUID,
    item_id: uuid.UUID,
    brief: CreativeBrief | None,
    load_variant: Callable[[], Awaitable[dict[str, Any] | None]],
) -> SceneRemake | None:
    """The scenes a new version leaves behind, or None when this chat has none. ``load_variant``
    reads the edit as the turn sees it, and only for a chat with a placed scene. With no edit to
    read its cards from (it cannot be opened, or a Montage plays its scenes as clips) every scene
    placed in this chat counts as in the video."""
    from app.services.scene_host import scene_host  # noqa: PLC0415

    thread = await db.get(CreationThread, thread_id)
    if thread is None or not generated_scenes_available(getattr(thread, "creator_id", None)):
        return None
    rows = _shown_rows((thread.state or {}).get(scene_set.STATE_KEY) or {})
    asks = (
        await _answered_scene_asks(db, thread_id, brief)
        if brief is not None and brief.requirements
        else frozenset()
    )
    removals = tuple(
        BriefUpdate(
            operation="remove", target_requirement_id=req.id, expected_version=brief.version
        )
        for req in (brief.live() if brief is not None else ())
        if req.id in asks
    )
    if rows:
        variant = await load_variant()
        if variant is not None and scene_host(variant) is not None:
            cards = {
                row.get("id"): row
                for row in variant.get("media_overlays") or []
                if isinstance(row, dict)
            }
            rows = await _in_edit(db, thread, item_id, cards)
    if not rows and not removals:
        return None
    made = [
        {"title": str(row["title"])[:120], "shows": str(row["prompt"])[:300]}
        for row in rows.values()
    ]
    return SceneRemake(made=tuple(made[:MAX_REMAKE_SCENES]), removals=removals, answered_ids=asks)


# -- after the commit ------------------------------------------------------------------------------


def started(action: OpenScenes | ChangeScene, sets: dict[str, Any]) -> bool:
    """The ask left its mark in the thread's scene sets: its set (or the scene she named), or its
    change. An ask that records nothing (``off``, ``not_offered``, a refusal) never reads as
    started."""
    if isinstance(action, OpenScenes):
        return any(str(set_id) in sets for set_id in action.set_ids().values())
    return any(
        change["id"] == str(action.change_id)
        for rec in sets.values()
        for row in rec["scenes"]
        for change in row.get("changes") or []
    )


def unstarted(payload: list[dict[str, Any]], sets: dict[str, Any]) -> bool:
    return any(not started(action, sets) for action in _ACTIONS.validate_python(payload))


async def run(db: AsyncSession, *, turn_id: uuid.UUID) -> list[str]:
    """Start each ask the plan this turn committed carries. Each outcome is a code: ``opened``,
    ``exists``, ``not_offered``, ``started``, ``off`` or a refusal (``refused_<status>``).
    Repeating it starts nothing twice."""
    turn = await db.get(CreatorAgentTurn, turn_id)
    thread = await db.get(CreationThread, turn.thread_id) if turn is not None else None
    payload = ((turn.plan_json if turn is not None else None) or {}).get("scene_actions")
    if thread is None or not payload:
        return []
    thread_id, owner_id = thread.id, thread.creator_id
    await db.rollback()
    outcomes = []
    for action in _ACTIONS.validate_python(payload):
        try:
            if scene_backend.backend() is None or not generated_scenes_available(owner_id):
                outcomes.append("off")
            elif isinstance(action, OpenScenes):
                outcomes.append(await _open(db, thread_id, owner_id, action))
            else:
                outcomes.append(await _change(db, thread_id, owner_id, action))
        except HTTPException as exc:
            await db.rollback()
            outcomes.append(f"refused_{exc.status_code}")
    log.info("scene_chat_actions", turn_id=str(turn_id), outcomes=outcomes)
    return outcomes


async def _open(
    db: AsyncSession, thread_id: uuid.UUID, owner_id: uuid.UUID, action: OpenScenes
) -> str:
    from app.services import scene_pictures  # noqa: PLC0415
    from app.services.scene_ideas import SceneIdeas  # noqa: PLC0415

    set_ids = action.set_ids()
    existing, item_id = await scene_set.begin_open(db, str(thread_id), owner_id, *set_ids.values())
    if existing is not None:
        return "exists"
    backend = scene_backend.backend()
    try:
        ideas = await asyncio.to_thread(
            lambda: backend.propose_ideas(
                owner_id=owner_id, item_id=item_id, request=action.request
            )
        )
    except scene_backend.ScenesNotOffered:
        return "not_offered"
    except Exception:
        # She asked: the set still opens, with no ideas, so she can write her own.
        log.warning("scene_chat_propose_failed", thread_id=str(thread_id), exc_info=True)
        ideas = SceneIdeas()
    asked_dropped = [dropped.reason for dropped in ideas.dropped if dropped.asked]
    if asked_dropped:
        log.info("scene_chat_asked_dropped", thread_id=str(thread_id), reasons=asked_dropped)
    records = scene_set.asked_records(
        ideas,
        origin="chat",
        request=action.request,
        max_pictures=scene_pictures.offer(owner_id),
    )
    await scene_set.record_sets(
        db,
        str(thread_id),
        owner_id,
        {str(set_ids[planned]): rec for planned, rec in records.items()},
    )
    return "opened"


async def _change(
    db: AsyncSession, thread_id: uuid.UUID, owner_id: uuid.UUID, action: ChangeScene
) -> str:
    await scene_change.record_change(
        db, str(thread_id), owner_id, action.card_id, action.change_id, action.body
    )
    return "started"
