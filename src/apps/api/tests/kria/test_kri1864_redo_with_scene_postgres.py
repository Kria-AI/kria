"""KRI-1864 recheck: "Yeniden yap" on a video that has a scene Kria made.

Production thread 275f9d57 (Talk to Camera, TestFlight 2273, 2026-12-26, events 21-28), read with
``scripts/admin.py --prod GET``: the creator asked for a short scene at a line she says, Kria
answered "Bunun için sahneler hazırlıyorum", she wrote what it shows, the scene was made and saved
in the video. "Yeniden yap" then got "... kısa bir video ya da fotoğraf yükler misin? ... burada
yeni sahne üretemiyorum." The Main Creator reads the live scene ask in the request and is told
nothing about scenes, so it took the ask for missing footage.

The chain is ``scene_planned_chain``'s: a real dispatch and the real Talking worker (transcript,
footage binding and faces replaced), the real scene routes, proposer, designer, operation and
render task (provider replayed, FFmpeg stand-in), then a real chat turn. Only the model answers
are scripted. The Main Creator's stand-in asks production's question until its prompt tells it
about the scene, so it proves what the prompt says, not that a live model obeys it.

Ways this goes wrong, written before the fix:
1. The Main Creator reads the scene ask as missing footage and asks for an upload, or says it
   cannot make scenes (the incident).
2. It proposes, and the approval check holds the draft: nothing in the new version proves the scene
   ask, so she reads "I can't do this yet" about a scene Kria already made.
3. The new version comes back without the scene and nobody says so, or says so twice.
4. The scene ask comes off the request as if SHE had withdrawn it, or takes another ask with it.
5. The Main Creator asks anyway: it looks once more, and no more than once.
6. A question ends the turn, and the scene ask is gone although no new version was made.
7. A turn that asked for a scene and something else: the other ask is taken for the scene.
8. She took the scene out of her video, and the plan says "the scene I made isn't in it" as if
   she had lost something.
9. "Videoyu baştan yeniden yap" (read as a rebuild by the model) goes another way than the word.
10. The reply tells her to put the scene back, and it cannot be put back.
11. Scenes are switched off for the account and the chat still talks about them.
Found in review, after the first version of the fix:
12. "Make it without these" drops every removal the turn carries, the server's own too, and the
    new version is held on the scene ask again.
13. Reading her edit fails (her saved request is too long for the edit copilot) and the turn dies,
    though a new version needs no edit.
14. The clip planner, which reads all her messages, looks for the scene among her clips.
"""

from __future__ import annotations

import copy
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.kria import planner, scene_backend, scene_chat
from app.kria.brief import (
    SERVER_REMOVAL,
    SUPERSEDED_BY_FACT,
    BriefCoverageError,
    BriefRequirement,
    BriefUpdate,
    CreativeBrief,
    load_latest_brief_sync,
)
from app.models import (
    CreationThread,
    CreativeBriefVersion,
    CreatorAgentApproval,
    CreatorAgentSession,
    CreatorAgentTurn,
    Job,
)
from app.services import generated_overlay_pool
from app.services.client_protocol import clear_request_context
from app.tasks import kria_runtime
from tests.kria import scene_chat_chain as sc
from tests.kria import scene_planned_chain as chain
from tests.kria.scene_set_chain import cite, scene_answer
from tests.kria.test_kri945_global_text_journey import Chat, _wire
from tests.services.scene_harness import require_test_database

require_test_database()

FIRST = "Bu videodan konuşmalı bir video yap"
SCENE_ASK = "12 gol attım dediğim yere kısa bir sahne ekle"
SCENE_PROMPT = "A big 12 on a scoreboard"
REDO_WORD = "Yeniden yap"
WHOLE_VIDEO = "Videoyu baştan yeniden yap"
SCENE_LEFT_OUT = "Yaptığım sahne bu yeni sürümde yok."
NO_SCENE_YET = "Bu yeni sürümde henüz sahne yok."
CAPTIONS = {
    "id": "r1",
    "kind": "style",
    "scope": "global",
    "description": "Altyazılar olsun",
}
WHICH_TITLE = {
    "kind": "ask_user",
    "question": "Açılışta hangi başlık olsun?",
    "reason_code": "missing_title",
}
UPLOAD = (
    "“12 gol attım” dediğin anda göstermek için kısa bir video ya da fotoğraf yükler misin? "
    "Şu an yalnızca konuştuğun video var; burada yeni sahne üretemiyorum."
)
STRATEGY = {
    "direction": "native",
    "edit_format": "subtitled",
    "audio_strategy": "original_audio",
    "caption_style": "clean",
    "pacing": "balanced",
    "render_program": "native",
    "story_structure": ["Her whole take."],
    "rationale": "Her take with clean captions.",
    "target_duration_s": chain.TAKE_S,
    "selected_media_ids": [chain.MEDIA_ID],
    "video_reuse_policy": "once",
    "optional_treatments": [],
}


def _answer(action: dict[str, Any]) -> dict[str, Any]:
    return {
        "main_creator": {
            "action": action,
            "brief_updates": [],
            "delegates_all_choices": False,
            "starts_fresh": False,
        }
    }


PROPOSES = _answer(
    {"kind": "propose_strategy", "strategy": STRATEGY, "summary": "Konuşmanı baştan kuracağım."}
)["main_creator"]
ASKS_FOR_AN_UPLOAD = _answer(
    {"kind": "ask_user", "question": UPLOAD, "reason_code": "missing_media"}
)["main_creator"]


class _MainCreator(dict):
    """The Main Creator's stand-in. It asks production's question while its prompt still asks it
    for the scene and does not say who makes scenes."""

    def __init__(self, prompts: list[str], *first: dict[str, Any]) -> None:
        super().__init__(main_creator=None)
        self.prompts, self.first = prompts, list(first)

    def __getitem__(self, key: str) -> Any:
        if self.first:
            return self.first.pop(0)
        prompt = self.prompts[-1]
        request = prompt.split("FULL CREATOR REQUEST CONTRACT")[-1].split("CURRENT USER MESSAGE")[0]
        told = "Kria makes short scenes itself" in prompt and SCENE_ASK not in request
        return PROPOSES if told else ASKS_FOR_AN_UPLOAD


@pytest.fixture(autouse=True)
def _clean():
    yield
    scene_backend.register_backend(None)
    clear_request_context()


@pytest_asyncio.fixture(autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


async def _video_with_a_scene(monkeypatch) -> SimpleNamespace:  # noqa: ANN001
    """Her finished Talking video, the scene ask in chat, and the scene made and placed."""
    world = chain.seed(monkeypatch, request=FIRST)
    world.replay.ideas = {"ideas": []}
    world.replay.designs = {
        SCENE_PROMPT: scene_answer("12 goals", facts=[cite("12", "passage", "I scored 12 goals")])
    }
    for key, value in {
        "kria_runtime_v2_enabled": True,
        "kria_creative_brief_enabled": True,
        "kria_brief_binding_enabled": True,
        "kria_approval_readiness_enabled": True,
        "kria_ask_ledger_enabled": True,
        "kria_plan_authority_enabled": True,
        "main_creator_agent_enabled": True,
        "kria_clip_understanding_enabled": False,
        "kria_opening_title_options_enabled": False,
        "clip_intents_enabled": False,
        # Not under test: on a busy machine a turn of this chain can outlive the 15 s lease.
        "kria_turn_lease_seconds": 120,
    }.items():
        monkeypatch.setattr(settings, key, value)
    job_id = chain.dispatch(world)
    chain.render_first_video(world, job_id)
    with sync_session() as db:
        job = db.get(Job, job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        (variant,) = plan["variants"]
        variant["render_status"] = "ready"
        job.assembly_plan, job.status = plan, "variants_ready"
        generation = variant["render_generation_id"]
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        thread.active_job_id = job_id
        thread.state = {**(thread.state or {}), "reply_language": "tr"}
        session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
        session.target_job_id = job_id
        session.target_variant_id = variant["variant_id"]
        session.target_generation_id = generation
        # What the first video's approval read: one ask that is not about scenes.
        db.add(
            CreativeBriefVersion(
                thread_id=world.thread_id,
                version=1,
                requirements=[BriefRequirement(**CAPTIONS).model_dump(mode="json")],
            )
        )
        db.commit()
    chain.video_made(world, generation)

    models = _wire(monkeypatch)
    chat = Chat(world.user_id, world.thread_id, models)
    copilot = sc.CopilotAnswers()
    monkeypatch.setattr("app.routes._copilot.default_client", lambda: copilot)
    enqueued: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "app.tasks.scene_sets.run_chat_scene_actions.apply_async",
        lambda *a, **k: enqueued.append(k["kwargs"]),
        raising=False,
    )
    monkeypatch.setattr("app.tasks.kria_runtime.extract_kria_brief.apply_async", lambda **_: None)
    monkeypatch.setattr("app.tasks.kria_runtime.nudge_kria_observer", lambda *a: None)

    async def extractor(inputs, **_kwargs):  # noqa: ANN001, ANN202
        asks = inputs.agent_input.user_message == SCENE_ASK
        updates = [BriefUpdate(kind="style", scope="global", description=SCENE_ASK)] if asks else []
        return SimpleNamespace(
            brief_updates=updates, request_scope="edit" if asks else "rebuild", clarification=None
        )

    monkeypatch.setattr(planner, "_call_brief_extractor", extractor)

    copilot.answers.append(
        {
            "intent": "edit",
            "confidence": 0.9,
            "reply": "On it.",
            "claimed_ops": [],
            "ops": [{"op": "request_scenes", "request": SCENE_ASK}],
        }
    )
    rig = SimpleNamespace(enqueued=enqueued)
    scening = await sc_say(chat, SCENE_ASK)
    assert scening.content == "Bunun için sahneler hazırlıyorum. Burada görünecekler."
    await sc.run_enqueued(rig)
    (set_id,) = [
        uuid.UUID(key) for key, rec in sc.scene_sets(world).items() if rec["origin"] == "chat"
    ]
    picked = await chain.pick(world, set_id, own=[SCENE_PROMPT])
    (row,) = [r for r in picked.scenes if r.own]
    await chain.make(world, set_id, row.id)
    chain.render_pending(world)
    made = await chain.make(world, set_id, row.id)
    (row,) = [r for r in made.scenes if r.own]
    assert row.state == "ready" and row.placement_id, row
    return SimpleNamespace(world=world, chat=chat, job_id=job_id, row=row, set_id=set_id)


async def sc_say(chat: Chat, message: str, answers: dict[str, Any] | None = None):  # noqa: ANN201
    from app.services.client_protocol import bind_sending_build, unbind_sending_build

    token = bind_sending_build(chain.PROTOCOL)
    try:
        return await chat.send(message, answers or {})
    finally:
        unbind_sending_build(token)


def _brief(made: SimpleNamespace) -> CreativeBrief:
    with sync_session() as db:
        return load_latest_brief_sync(db, made.world.thread_id)


async def _for_remake(made: SimpleNamespace) -> scene_chat.SceneRemake:
    async def unread() -> None:
        return None

    async with AsyncSessionLocal() as db:
        return await scene_chat.for_remake(
            db,
            thread_id=made.world.thread_id,
            item_id=made.world.item_id,
            brief=_brief(made),
            load_variant=unread,
        )


def _scene_ask(made: SimpleNamespace) -> BriefRequirement:
    (ask,) = [req for req in _brief(made).requirements if req.description == SCENE_ASK]
    return ask


async def _redo(made: SimpleNamespace, message: str = REDO_WORD, *first: dict[str, Any]):  # noqa: ANN202
    return await sc_say(made.chat, message, _MainCreator(made.chat.models.main_prompts, *first))


def _assert_plan_card(made: SimpleNamespace, reply) -> None:  # noqa: ANN001
    assert reply.event_type == "draft_applied", reply.content
    assert "üretemiyorum" not in reply.content and "yükle" not in reply.content, reply.content
    assert SCENE_ASK not in reply.content, reply.content
    with sync_session() as db:
        assert db.scalar(
            select(CreatorAgentApproval.id).where(
                CreatorAgentApproval.turn_id == made.chat.turn_ids[-1]
            )
        ), "no approval card"


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [REDO_WORD, WHOLE_VIDEO])
async def test_a_new_version_plans_and_says_the_scene_is_not_in_it(monkeypatch, message) -> None:
    """Failure modes 1, 2, 3, 4, 9 and 10: thread 275f9d57, events 21-28."""
    made = await _video_with_a_scene(monkeypatch)
    assert _scene_ask(made).live

    reply = await _redo(made, message)
    _assert_plan_card(made, reply)
    assert reply.content.count(SCENE_LEFT_OUT) == 1, reply.content
    assert made.chat.models.calls["main_creator"] == 1, "nothing to ask her"
    prompt = made.chat.models.main_prompts[-1]
    assert SCENE_PROMPT in prompt.split("SCENES KRIA MAKES")[1]
    assert ("FRESH VERSION" in prompt) is (message == REDO_WORD)

    ask = _scene_ask(made)
    assert not ask.live and ask.facts[SUPERSEDED_BY_FACT] == SERVER_REMOVAL
    assert [req.description for req in _brief(made).live()] == [CAPTIONS["description"]]
    # 14: a later plan still knows the ask was for a scene, not for a clip of hers.
    assert (await _for_remake(made)).answered_ids == {ask.id}

    # "you can put it back": the scene is among what chat may place on her video.
    async with AsyncSessionLocal() as db:
        pool = await generated_overlay_pool.load_pool(db, made.world.item_id, made.world.user_id)
    assert len(pool) == 1, pool


@pytest.mark.asyncio
async def test_the_main_creator_looks_once_more_before_it_asks(monkeypatch) -> None:
    """Failure mode 5: told, it asked for the upload anyway."""
    made = await _video_with_a_scene(monkeypatch)
    reply = await _redo(made, REDO_WORD, ASKS_FOR_AN_UPLOAD)
    _assert_plan_card(made, reply)
    assert made.chat.models.calls["main_creator"] == 2
    assert "SERVER CHECK" in made.chat.models.main_prompts[-1]


@pytest.mark.asyncio
async def test_a_question_leaves_the_scene_ask_where_it_was(monkeypatch) -> None:
    """Failure mode 6. The next "Yeniden yap" plans as if it had not been asked."""
    made = await _video_with_a_scene(monkeypatch)
    which = {**ASKS_FOR_AN_UPLOAD, "action": {**WHICH_TITLE}}
    asked = await _redo(made, REDO_WORD, which, which)
    assert asked.event_type == "assistant_response", asked.content
    assert SCENE_LEFT_OUT not in asked.content
    assert _scene_ask(made).live

    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert SCENE_LEFT_OUT in reply.content


@pytest.mark.asyncio
@pytest.mark.parametrize("also", ["changed_something", "asked_for_a_picture", "reworded_older_ask"])
async def test_an_ask_beside_the_scene_is_never_taken_for_it(monkeypatch, also) -> None:
    """Failure mode 7: the turn also did something else, so its requirements stay hers. The new
    version is then held about them, as any ask nothing can check is, and says no upload."""
    made = await _video_with_a_scene(monkeypatch)
    ask = _scene_ask(made)
    with sync_session() as db:
        turn = db.get(CreatorAgentTurn, uuid.UUID(ask.source_turn_id))
        if also == "changed_something":
            turn.plan_json = {**turn.plan_json, "scene_reply": "Bunun için sahneler hazırlıyorum."}
        elif also == "asked_for_a_picture":
            turn.plan_json = {**turn.plan_json, "visual_request": {"prompt": "a stadium"}}
        else:
            first = db.scalar(
                select(CreativeBriefVersion).where(
                    CreativeBriefVersion.thread_id == made.world.thread_id,
                    CreativeBriefVersion.version == 1,
                )
            )
            older = {**ask.model_dump(mode="json"), "source_turn_id": None}
            first.requirements = [*first.requirements, older]
        db.commit()
    reply = await _redo(made, REDO_WORD, PROPOSES)
    assert _scene_ask(made).live, reply.content
    assert "üretemiyorum" not in reply.content, reply.content


@pytest.mark.asyncio
async def test_a_scene_she_took_out_is_not_missed(monkeypatch) -> None:
    """Failure mode 8: her ask is still off the new version, which starts without a scene."""
    made = await _video_with_a_scene(monkeypatch)
    await chain.undo(made.world, made.set_id, made.row.id)
    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert SCENE_LEFT_OUT not in reply.content
    assert NO_SCENE_YET in reply.content


@pytest.mark.asyncio
async def test_a_simpler_version_tap_keeps_the_scene_ask_off(monkeypatch) -> None:
    """Failure mode 12: the card offered before the new version, tapped."""
    made = await _video_with_a_scene(monkeypatch)
    _sentence, question = kria_runtime._simpler_version_offer(_brief(made), [CAPTIONS["id"]])
    with sync_session() as db:
        thread = db.scalar(
            select(CreationThread)
            .where(CreationThread.id == made.world.thread_id)
            .with_for_update()
        )
        kria_runtime._append_sync_event(
            db,
            thread,
            role="assistant",
            event_type="assistant_response",
            content="Bunlar olmadan yapayım mı?",
            payload={"turn_value": "question", "choice_question": question},
        )
        db.commit()
    made.chat.replies.append(made.chat._last_reply())
    reply = await made.chat.send(
        "Bunlar olmadan yap",
        _MainCreator(made.chat.models.main_prompts),
        option="simpler_version",
    )
    _assert_plan_card(made, reply)
    ask = _scene_ask(made)
    assert not ask.live and ask.facts[SUPERSEDED_BY_FACT] == SERVER_REMOVAL


@pytest.mark.asyncio
async def test_a_new_version_needs_no_edit_it_can_read(monkeypatch) -> None:
    """Failure mode 13: every scene placed in the chat then counts as in the video."""
    made = await _video_with_a_scene(monkeypatch)

    async def too_long(*_args, **_kwargs):  # noqa: ANN002, ANN003, ANN202
        raise BriefCoverageError("editor request exceeds 12,000-character limit")

    monkeypatch.setattr(planner, "_load_editor_target", too_long)
    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert SCENE_LEFT_OUT in reply.content


@pytest.mark.asyncio
async def test_with_scenes_off_the_chat_says_nothing_about_them(monkeypatch) -> None:
    """Failure mode 11: the kill switch gives today's prompt back."""
    made = await _video_with_a_scene(monkeypatch)
    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    reply = await _redo(made, REDO_WORD, PROPOSES)
    assert "SCENES KRIA MAKES" not in made.chat.models.main_prompts[-1]
    assert SCENE_LEFT_OUT not in reply.content and NO_SCENE_YET not in reply.content
