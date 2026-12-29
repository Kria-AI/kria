"""KRI-1864: a new version of the video keeps the scenes Kria made, over the same words.

Production thread 275f9d57 (Talk to Camera, TestFlight 2273, 2026-12-26, events 21-28), read with
``scripts/admin.py --prod GET``: the creator asked for a short scene at a line they say, Kria made
it and it was saved in the video. "Yeniden yap" then got "... kısa bir video ya da fotoğraf yükler
misin? ... burada yeni sahne üretemiyorum." The product answer (#prs, 2026-12-29) is that the
approved scene comes along: the same file, over the same spoken words, never made again.

The chain is ``scene_planned_chain``'s: a real dispatch and the real Talking worker (transcript,
footage binding and faces replaced), the real scene routes, proposer, designer, operation and
render task (provider replayed, FFmpeg stand-in), then real chat turns, the real approval, its
real dispatch and the real worker again. Only the model answers are scripted. The Main Creator's
stand-in asks production's question until its prompt tells it about the scene, so it proves what
the prompt says, not that a live model obeys it.

Ways this goes wrong, written before the code:
 1. The Main Creator reads the scene ask as missing footage and asks for an upload, or says it
    cannot make scenes (the incident).
 2. It proposes, and the approval check holds the plan: no checker can prove the scene ask.
 3. The plan promises the scene, and the approved job knows nothing about it.
 4. The scene is made again, or another file, trim, size or sound comes back.
 5. The new version's speech is cut differently and the scene sits at its old second, over other
    words.
 6. The creator says the same words twice, and the scene moves to the other time.
 7. The words are gone, or the place is taken, and the scene disappears without a word, or is
    squeezed in, or takes the whole video down.
 8. The creator took the scene out, and it comes back.
 9. They took it out and undid that, or put it back, and it is missing.
10. They took it out on the phone, unsaved, and it comes back.
11. The plan is turned down, or held, and the next "Yeniden yap" has lost the scenes, or has a
    removed one again.
12. The scene ask is dropped from the request, or another ask of the same message with it.
13. An ask that is not (only) about a scene is called done.
14. The clip planner, which reads every message, looks for the scene among the creator's clips.
15. The new version is another format, which cannot show it, and nobody says so.
16. The scene's file was deleted from Visuals.
17. The kept scene cannot be edited, moved or taken out like the first one, or a Save drops it.
18. Scenes are switched off for the account and the chat still talks about them.
19. The model links an ask it was not offered, or a scene that does not exist.
20. Two scenes that touch are laid a hair over each other, and the compiler drops every picture.
21. A cut "um" counts as a lost word of the passage, or hides a real one that was cut with it.
22. The creator saves their edit while a plan waits, or after turning one down, and the next
    version still follows the old plan's list: a scene they removed comes back, one they moved
    jumps back, one they added is missing.
23. One scene that cannot be read or laid takes the others, or the whole answer, with it.
24. The plan promises a scene the new version's own kind of video cannot keep.
25. The first video failed, and a scene picked before it is called gone although the next try
    shows it.
26. The model links an ask that is not (only) for a scene to a real scene, or to none, and that
    hides what the ask's own checker, or the kind of video, says: the plan is approved, or the
    finished video says "Done", without the title, the captions or the photo.
27. "When I say X, add a scene" is held, because the checker of what is shown at a word knows
    photos, stickers and sounds and no scene.
28. The chat said "I can't" to the ask, the scene was made after that, and the new version still
    says "Couldn't" with the scene in it.
29. An ask at the very words the scene is over is for the creator's own photo or video, the request
    names it, and a link to the scene says it is done.
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.database import engine as async_engine
from app.kria import planner, scene_backend, scene_remake
from app.kria.api_schemas import ApprovalDecisionBody
from app.kria.brief import BriefRequirement, BriefUpdate, CreativeBrief, load_latest_brief_sync
from app.kria.contracts import RequirementReceipt
from app.kria.recorded_refusals import load_recorded_refusal_ids_sync
from app.kria.runtime import approval_fingerprint, decide_approval
from app.models import (
    CreationThread,
    CreationThreadEvent,
    CreativeBriefVersion,
    CreatorAgentApproval,
    CreatorAgentExecution,
    CreatorAgentSession,
    CreatorEditDraft,
    Job,
    PlanItem,
    PlanItemAsset,
)
from app.services import carried_scenes
from app.services.client_protocol import (
    SCENE_SETS_FEATURE,
    bind_sending_build,
    clear_request_context,
    set_client_features,
    set_client_protocol,
    unbind_sending_build,
)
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
KEEPS = "aynı sözlerin üzerinde tutacağım"
ROW_KEPT = "Bunun için yaptığım sahne aynı sözlerin üzerinde kalıyor"
STARTS_WITHOUT = (
    "Yaptığım bir sahne şu anki videonda yok, o yüzden yeni sürüm de onsuz başlıyor. Hâlâ "
    "Görseller'inde duruyor."
)
NO_SCENE = "Bunun için Görseller'inde bir sahne yok. Biten videoda benden isteyebilirsin"
CAPTIONS = {"id": "r1", "kind": "style", "scope": "global", "description": "Altyazılar olsun"}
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
    "story_structure": ["The whole take."],
    "rationale": "The take with clean captions.",
    "target_duration_s": chain.TAKE_S,
    "selected_media_ids": [chain.MEDIA_ID],
    "video_reuse_policy": "once",
    "optional_treatments": [],
}


def _answer(action: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "action": action,
        "brief_updates": [],
        "delegates_all_choices": False,
        "starts_fresh": False,
        **more,
    }


PROPOSES = _answer(
    {"kind": "propose_strategy", "strategy": STRATEGY, "summary": "Konuşmanı baştan kuracağım."}
)
ASKS_FOR_AN_UPLOAD = _answer(
    {"kind": "ask_user", "question": UPLOAD, "reason_code": "missing_media"}
)


class _MainCreator(dict):
    """The Main Creator's stand-in: production's question while its prompt does not say who makes
    scenes, else the plan with every scene ask it was shown linked to the scenes it was shown."""

    def __init__(self, prompts: list[str], *first: dict[str, Any], **strategy: Any) -> None:
        super().__init__(main_creator=None)
        self.prompts, self.first = prompts, list(first)
        self.action = {**PROPOSES["action"], "strategy": {**STRATEGY, **strategy}}

    def __getitem__(self, key: str) -> Any:
        if self.first:
            return self.first.pop(0)
        shown = _shown(self.prompts[-1])
        if shown is None:
            return ASKS_FOR_AN_UPLOAD
        return {
            **PROPOSES,
            "action": self.action,
            "scene_asks": [
                {"requirement_id": ask["id"], "scene_ids": [s["id"] for s in shown["made"]]}
                for ask in shown["asks"]
                if "sahne" in ask["text"]
            ],
        }


def _shown(prompt: str) -> dict[str, Any] | None:
    """What the prompt tells the Main Creator about Kria's scenes."""
    import json

    _, found, rest = prompt.partition("SCENES KRIA MAKES")
    if not found:
        return None
    return json.JSONDecoder().raw_decode(rest[rest.index('{"made"') :])[0]


@pytest.fixture(autouse=True)
def _clean():
    yield
    scene_backend.register_backend(None)
    clear_request_context()


@pytest_asyncio.fixture(autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


async def _video_with_a_scene(
    monkeypatch,  # noqa: ANN001
    *,
    ask: str = SCENE_ASK,
    also: dict[str, Any] | None = None,
    make: bool = True,
    more: tuple[str, ...] = (),
    whisper: list[list] = chain.FIXTURE["take"]["whisper"],  # noqa: B006
) -> SimpleNamespace:
    """The finished Talking video, the scene ask in chat (``also``: another ask of the same
    message), and the scene made and placed (``make``: or only offered). ``more``: ideas
    of other scenes, made too. ``whisper``: what the creator says."""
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
        "kria_editor_state_turns_enabled": True,
        "main_creator_agent_enabled": True,
        "kria_clip_understanding_enabled": False,
        "kria_opening_title_options_enabled": False,
        "clip_intents_enabled": False,
        # Not under test: on a busy machine a turn of this chain can outlive the 15 s lease.
        "kria_turn_lease_seconds": 120,
    }.items():
        monkeypatch.setattr(settings, key, value)
    # The chain's worker opens these for its own run; a Save checks them again.
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted(
            {*settings.phone_render_verified_features}
            | {"basicComposition", "local1080Export", "positionedText", "animatedText"}
            # As in production: a photo or a sound at a spoken word has a checker of its own.
            | {"stillImages", "mediaOverlays", "soundEffects", "audioMix"}
        ),
    )
    monkeypatch.setattr(settings, "phone_subtitled_reaction_beats_enabled", True)
    job_id = chain.dispatch(world)
    chain.render_first_video(world, job_id, whisper)
    generation = _phone_made_it(job_id)
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        thread.active_job_id = job_id
        thread.state = {**(thread.state or {}), "reply_language": "tr"}
        session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
        session.target_job_id = job_id
        session.target_variant_id = "subtitled"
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
        asks = inputs.agent_input.user_message == ask
        updates = [
            BriefUpdate(kind="style", scope="global", description=SCENE_ASK),
            *([BriefUpdate(**also)] if also else []),
        ]
        return SimpleNamespace(
            brief_updates=updates if asks else [],
            request_scope="edit" if asks else "rebuild",
            clarification=None,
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
    scening = await _say(chat, ask, {})
    assert scening.content == "Bunun için sahneler hazırlıyorum. Burada görünecekler."
    await sc.run_enqueued(SimpleNamespace(enqueued=enqueued))
    (set_id,) = [
        uuid.UUID(key) for key, rec in sc.scene_sets(world).items() if rec["origin"] == "chat"
    ]
    if not make:
        return SimpleNamespace(world=world, chat=chat, job_id=job_id, set_id=set_id)
    world.replay.designs.update({prompt: scene_answer(prompt) for prompt in more})
    own = [
        row
        for row in (await chain.pick(world, set_id, own=[SCENE_PROMPT, *more])).scenes
        if row.own
    ]
    for row in own:
        await chain.make(world, set_id, row.id)
        chain.render_pending(world)
        done = await chain.make(world, set_id, row.id)
    rows = [row for row in done.scenes if row.own]
    assert all(row.state == "ready" and row.placement_id for row in rows), rows
    made = SimpleNamespace(world=world, chat=chat, job_id=job_id, row=rows[0], set_id=set_id)
    made.card = next(card for card in _cards(made) if card["id"] == rows[0].placement_id)
    made.more = [card for card in _cards(made) if card["id"] != rows[0].placement_id]
    made.spent = _spent(made)
    return made


async def _say(chat: Chat, message: str, answers: dict[str, Any], **kwargs: Any):  # noqa: ANN202
    token = bind_sending_build(chain.PROTOCOL)
    try:
        return await chat.send(message, answers, **kwargs)
    finally:
        unbind_sending_build(token)


async def _redo(  # noqa: ANN202
    made: SimpleNamespace, message: str = REDO_WORD, *first: dict[str, Any], **strategy: Any
):
    """``first``: the Main Creator's own answers, before its stand-in's. ``strategy``: what the
    stand-in plans differently."""
    answers = _MainCreator(made.chat.models.main_prompts, *first, **strategy)
    return await _say(made.chat, message, answers)


def _phone_made_it(job_id: uuid.UUID) -> str:
    """The phone published the video: the job as its upload leaves it."""
    from app.services.device_render import DEVICE_RENDER_FIELD

    with sync_session() as db:
        job = db.get(Job, job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        (variant,) = plan["variants"]
        variant["render_status"] = "ready"
        for record in plan[DEVICE_RENDER_FIELD].values():
            record["status"]["phase"] = "published"
            record["published_attempt"] = variant["render_generation_id"]
        job.assembly_plan, job.status = plan, "variants_ready"
        db.commit()
        return variant["render_generation_id"]


def _edit(made: SimpleNamespace) -> dict[str, Any]:
    from app.services import scene_placement

    with sync_session() as db:
        ed = scene_placement.editable(db, made.world.user_id, made.world.item_id, lock=False)
        return copy.deepcopy(scene_placement.projected(db, ed).projected)


def _cards(made: SimpleNamespace) -> list[dict[str, Any]]:
    """The scenes' cards in the creator's edit: which file, from which second of it, where in the
    video and how it looks."""
    paths = _scene_paths(made)
    cards = [row for row in _edit(made).get("media_overlays") or [] if row["src_gcs_path"] in paths]
    for card in cards:
        # A card read back from a finished video also says it has no entrance and no exit.
        assert {card.pop(key, "none") for key in ("entrance_token", "exit_token")} == {"none"}
        card.pop("source", None)
    return cards


def _card(made: SimpleNamespace) -> dict[str, Any]:
    (card,) = _cards(made)
    return card


def _place(card: dict[str, Any]) -> tuple:
    return (
        card["id"],
        card["src_gcs_path"],
        pytest.approx(card["start_s"], abs=0.02),
        pytest.approx(card["end_s"], abs=0.02),
    )


def _scene_paths(made: SimpleNamespace) -> set[str]:
    with sync_session() as db:
        return {
            db.get(PlanItemAsset, uuid.UUID(asset_id)).gcs_path
            for asset_id in chain.scene_assets(made.world).values()
        }


def _spent(made: SimpleNamespace) -> dict[str, int]:
    """Everything a scene costs: its operation, and each paid model call behind it."""
    return {
        "operations": len(chain.operations(made.world)),
        "designed": len(made.world.replay.designer_payloads),
        "proposed": len(made.world.replay.proposer_prompts),
    }


def _brief(made: SimpleNamespace) -> CreativeBrief:
    with sync_session() as db:
        return load_latest_brief_sync(db, made.world.thread_id)


def _scene_ask(made: SimpleNamespace) -> BriefRequirement:
    (ask,) = [req for req in _brief(made).requirements if req.description == SCENE_ASK]
    return ask


def _approval(made: SimpleNamespace) -> CreatorAgentApproval | None:
    with sync_session() as db:
        row = db.scalar(
            select(CreatorAgentApproval).where(
                CreatorAgentApproval.turn_id == made.chat.turn_ids[-1]
            )
        )
        if row is not None:
            db.expunge(row)
        return row


def _assert_plan_card(made: SimpleNamespace, reply: Any) -> None:
    assert reply.event_type == "draft_applied", reply.content
    assert "üretemiyorum" not in reply.content and "yükle" not in reply.content, reply.content
    assert _approval(made) is not None, "no approval card"


async def _decide(made: SimpleNamespace, decision: str) -> uuid.UUID:
    approval = _approval(made)
    with sync_session() as db:
        body = ApprovalDecisionBody(
            expected_thread_revision=int(db.get(CreationThread, made.world.thread_id).revision),
            expected_draft_revision=approval.draft_revision,
            expected_approval_fingerprint=approval_fingerprint(approval),
        )
    set_client_protocol(chain.PROTOCOL)
    async with AsyncSessionLocal() as db:
        await decide_approval(
            db,
            thread_id=made.world.thread_id,
            approval_id=approval.id,
            creator_id=made.world.user_id,
            decision=decision,
            body=body,
        )
    clear_request_context()
    set_client_features(SCENE_SETS_FEATURE)
    return approval.id


async def _approve(made: SimpleNamespace) -> uuid.UUID:
    """The creator approves the plan and its real dispatch mints the new job."""
    approval_id = await _decide(made, "approve")
    with (
        patch("app.services.smart_captions.resolve_smart_captions_context_sync", return_value=None),
        patch(
            "app.services.edit_proposals.validate_approved_proposal_media_sync",
            return_value=(None, None),
        ),
        patch("app.services.job_dispatch.enqueue_orchestrator_sync"),
    ):
        done = await asyncio.to_thread(kria_runtime.execute_kria_approval.run, str(approval_id))
    assert done["status"] == "dispatched", done
    return uuid.UUID(str(done["job_id"]))


def _without_titles(variant: dict[str, Any]) -> None:
    """The video came out with no text on it."""
    for key in ("text_elements", "text_elements_user_edited", "intro_text"):
        variant.pop(key, None)


async def _new_version(
    made: SimpleNamespace, *, after: Any = None, **render: Any
) -> SimpleNamespace:
    """Approve the plan, make the video, let the phone publish it; what the chat then says.
    ``after(variant)`` changes the finished video."""
    job_id = await _approve(made)
    assert job_id != made.job_id
    job = chain.render_first_video(made.world, job_id, **render)
    _phone_made_it(job_id)
    if after is not None:
        with sync_session() as db:
            row = db.get(Job, job_id, with_for_update=True)
            plan = copy.deepcopy(row.assembly_plan)
            after(plan["variants"][0])
            row.assembly_plan = plan
            db.commit()
    with sync_session() as db:
        execution_id = db.scalar(
            select(CreatorAgentExecution.id).where(CreatorAgentExecution.target_job_id == job_id)
        )
    outcome, _ = await asyncio.to_thread(kria_runtime._observe_dispatched_execution, execution_id)
    assert outcome == "completed", outcome
    with sync_session() as db:
        review = db.scalar(
            select(CreationThreadEvent)
            .where(
                CreationThreadEvent.thread_id == made.world.thread_id,
                CreationThreadEvent.event_type == "assistant_review",
            )
            .order_by(CreationThreadEvent.sequence.desc())
        )
        db.expunge(review)
    return SimpleNamespace(job_id=job_id, job=job, review=review)


def _speech_clips(job: Any) -> list[Any]:
    from app.services.device_render import device_status

    recipe = device_status(job, "subtitled").request.recipe
    return list(next(track for track in recipe.tracks if track.id == "subtitled").clips)


def _asset(made: SimpleNamespace) -> str:
    (asset_id,) = chain.scene_assets(made.world).values()
    return asset_id


def _receipt(video: SimpleNamespace, ask_id: str) -> dict[str, Any]:
    (row,) = [
        row
        for row in video.review.payload["requirement_receipts"]
        if row["requirement_id"] == ask_id
    ]
    return row


def _without_words(*quotes: str) -> Any:
    """The new version's request also cuts these words: the worker's own explicit cut."""
    from app.kria.speech_cut_ask import SpeechCutAsk

    asks = tuple(
        SpeechCutAsk(requirement_ids=("cut",), quote=quote, occurrence=1) for quote in quotes
    )

    def before(mp) -> None:  # noqa: ANN001
        from app.tasks import generative_build as gb

        mp.setattr(gb, "_phone_speech_cut_asks", lambda _snapshot: asks)

    return before


def _cleaned(cuts: list[tuple[float, float]], reason: str = "silence") -> Any:
    """The new version's speech cleanup took these out. Everything after that is the worker's."""
    from app.pipeline.silence_cut import CutPlan, Removal

    edges = [0.0, *(second for cut in cuts for second in cut), chain.TAKE_S]
    plan = CutPlan(
        keep_segments=[(a, b) for a, b in zip(edges[::2], edges[1::2], strict=True) if b > a],
        removed=[Removal(a, b, reason) for a, b in cuts],
        time_saved_s=sum(b - a for a, b in cuts),
    )

    def before(mp) -> None:  # noqa: ANN001
        from app.tasks import generative_build as gb

        _without_words("nothing")(mp)
        mp.setattr(gb, "_phone_explicit_speech_cuts", lambda *a, **k: (plan, []))

    return before


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [REDO_WORD, WHOLE_VIDEO])
async def test_a_new_version_keeps_the_scene_over_the_same_words(monkeypatch, message) -> None:
    """Failure modes 1, 2, 3, 4 and 12: thread 275f9d57, events 21-28, through to the video."""
    made = await _video_with_a_scene(monkeypatch)
    reply = await _redo(made, message)
    _assert_plan_card(made, reply)
    assert f"{SCENE_ASK} ({ROW_KEPT})" in reply.content
    assert KEEPS not in reply.content, "the row of the ask already says it"
    assert made.chat.models.calls["main_creator"] == 1, "nothing to ask"
    assert [req.description for req in _brief(made).live()] == [
        CAPTIONS["description"],
        SCENE_ASK,
    ]

    video = await _new_version(made)
    assert _card(made) == made.card
    assert chain.first_video_scenes(video.job) == [
        {
            "asset_id": _asset(made),
            "window": [made.card["start_s"], made.card["end_s"]],
            "muted": True,
        }
    ]
    assert _spent(made) == made.spent
    assert _receipt(video, _scene_ask(made).id)["status"] == "met"
    assert "videoda yok" not in video.review.content, video.review.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "speech",
    [
        _without_words("Hey everyone,"),
        _without_words("See you next week."),
    ],
    ids=["words-before-it", "words-after-it"],
)
async def test_the_scene_moves_with_its_words(monkeypatch, speech) -> None:
    """Failure mode 5: the new version's speech starts elsewhere, and the scene is as long."""
    from app.pipeline.phone_scene_segments import cut_time

    made = await _video_with_a_scene(monkeypatch)
    _assert_plan_card(made, await _redo(made))
    video = await _new_version(made, before=speech)
    keep = [
        (clip.source_start, clip.source_start + clip.source_duration)
        for clip in _speech_clips(video.job)
    ]
    assert sum(b - a for a, b in keep) < chain.TAKE_S - 0.2, "nothing was cut"
    # "We", the first word under it, was said 2.9 s into the clip.
    ahead = 2.9 - made.card["start_s"]
    start_s = cut_time(2.9, keep) - ahead
    assert _card(made) == {
        **made.card,
        "start_s": pytest.approx(start_s, abs=0.02),
        "end_s": pytest.approx(start_s + made.card["end_s"] - made.card["start_s"], abs=0.02),
    }
    assert "videoda yok" not in video.review.content


# "We ... um ... won 3 games": the pauses around the sound are silence.
UM = [[2.9, 3.2, "We"], [3.8, 4.1, "um,"], [4.6, 6.3, "won 3 games in a row this month."]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cut", "reason", "stays"),
    [
        # A cleanup merges cuts that touch and keeps the first one's reason.
        ((3.25, 4.55), "silence", True),
        ((3.75, 4.55), "filler_lexical", True),
        ((3.75, 5.2), "filler_lexical", False),
    ],
    ids=["a-pause-then-the-um", "the-um-then-a-pause", "the-um-then-real-words"],
)
async def test_an_um_is_no_word_of_the_scene(monkeypatch, cut, reason, stays) -> None:
    """Failure mode 21: a cut "um" is not a lost word, and a real word cut with it is."""
    lines = chain.FIXTURE["take"]["whisper"]
    whisper = [lines[0], *UM, *lines[2:]]
    made = await _video_with_a_scene(monkeypatch, whisper=whisper)
    _save(made, made.job_id, [{**made.card, "start_s": 2.8, "end_s": 5.8}])
    _assert_plan_card(made, await _redo(made))
    video = await _new_version(made, whisper=whisper, before=_cleaned([cut], reason))
    if stays:
        assert _card(made)["start_s"] == pytest.approx(2.8, abs=0.02)
        assert "videoda yok" not in video.review.content
    else:
        assert _cards(made) == []
        assert "üzerinde durduğu sözler bu videoda yok" in video.review.content


def _asset_status(made: SimpleNamespace) -> str | None:
    with sync_session() as db:
        row = db.get(PlanItemAsset, uuid.UUID(_asset(made)))
        return row.status if row is not None else None


def _editor_state(made: SimpleNamespace, cards: list[dict[str, Any]]) -> dict[str, Any]:
    """What the phone sends with a message while its editor holds ``cards``, not saved."""
    with sync_session() as db:
        job = db.get(Job, _current_job(made))
        head = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == made.world.item_id,
                CreatorEditDraft.variant_key == "subtitled",
                CreatorEditDraft.is_head.is_(True),
            )
        )
        return {
            "base_generation": job.assembly_plan["variants"][0]["render_generation_id"],
            "client_state_id": uuid.uuid4().hex,
            **({"draft_revision": head.draft_revision} if head is not None else {}),
            "lanes": {"media_overlays": cards},
        }


def _current_job(made: SimpleNamespace) -> uuid.UUID:
    from app.models import PlanItem

    with sync_session() as db:
        return db.get(PlanItem, made.world.item_id).current_job_id


@pytest.mark.asyncio
async def test_a_scene_whose_words_are_cut_is_named_and_waits_in_visuals(monkeypatch) -> None:
    """Failure mode 7: nothing is moved over other words, and the creator hears about it."""
    made = await _video_with_a_scene(monkeypatch)
    _assert_plan_card(made, await _redo(made))
    video = await _new_version(made, before=_without_words("We won 3 games in a row this month."))
    assert _cards(made) == []
    assert _asset_status(made) == "ready"
    assert _spent(made) == made.spent
    assert video.review.content.endswith(
        f"- Yapamadım: {SCENE_ASK} (Bunun için yaptığım sahne bu videoda yok)\n"
        "“A big 12 on a scoreboard” videoda yok: üzerinde durduğu sözler bu videoda yok. Hâlâ "
        "Görseller'inde duruyor. Orada ona bir zaman seç ya da dışarıda bırak."
    ), video.review.content

    # Left out, it is not in the video the creator has now: the next version says so up front.
    reply = await _redo(made, WHOLE_VIDEO)
    _assert_plan_card(made, reply)
    assert STARTS_WITHOUT in reply.content and "Yapamadım" not in reply.content


SAID = "We won 3 games in a row this month."


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", [None, SAID], ids=["both-said", "the-first-one-cut"])
async def test_words_said_twice_are_never_mixed_up(monkeypatch, cut) -> None:
    """Failure mode 6: the scene is over the first time, and never moves to the second."""
    twice = [*chain.FIXTURE["take"]["whisper"][:5], [17.3, 19.3, SAID]]
    made = await _video_with_a_scene(monkeypatch, whisper=twice)
    assert made.card["end_s"] < 6.5
    _assert_plan_card(made, await _redo(made))
    speech = {"before": _without_words(cut)} if cut else {}
    video = await _new_version(made, whisper=twice, **speech)
    if cut is None:
        assert _card(made) == made.card
    else:
        assert _cards(made) == []
        assert "üzerinde durduğu sözler bu videoda yok" in video.review.content


@pytest.mark.asyncio
async def test_a_scene_with_no_room_left_is_named_never_squeezed_in(monkeypatch) -> None:
    """Failure mode 7: a pause is cut, which brings the second scene over the first, and the third
    now ends after the video does. Both wait in Visuals, and the first plays as before."""
    lines = chain.FIXTURE["take"]["whisper"]
    paused = [*lines[:2], [8.0, 9.9, lines[2][2]], *lines[3:]]
    made = await _video_with_a_scene(monkeypatch, more=("Our coach", "See you"), whisper=paused)
    second, third = made.more
    cards = [
        made.card,
        {**second, "start_s": 7.0, "end_s": 10.0},
        {**third, "start_s": chain.TAKE_S - 3.0, "end_s": chain.TAKE_S},
    ]
    _save(made, made.job_id, cards)
    assert len(_cards(made)) == 3
    reply = await _redo(made)
    _assert_plan_card(made, reply)

    speech = _cleaned([(6.35, 7.95), (19.35, chain.TAKE_S)])
    video = await _new_version(made, whisper=paused, before=speech)
    assert [c["id"] for c in _cards(made)] == [made.card["id"]]
    assert "“Our coach” videoda yok: şimdi orada başka bir görsel var." in video.review.content
    assert "“See you” videoda yok: video sahneden önce bitiyor." in video.review.content
    assert "Hâlâ Görseller'inde duruyorlar. Orada onlara bir zaman seç" in video.review.content


@pytest.mark.asyncio
async def test_scenes_that_touch_do_not_cost_each_other(monkeypatch) -> None:
    """Failure mode 20: one scene ends where the next begins. A new version finds each by its own
    words, so rounding can lay them a hair over each other, and the video compiler then refuses
    every picture of the edit."""
    made = await _video_with_a_scene(monkeypatch, more=("Our coach",))
    # Two cuts whose lengths are not whole milliseconds: before the first scene, and between them.
    speech = {"before": _cleaned([(0.0, 0.2606), (6.32, 6.4598)])}
    _assert_plan_card(made, await _redo(made))
    video = await _new_version(made, **speech)
    touching = [
        {**made.card, "start_s": 3.0, "end_s": 6.0},
        {**made.more[0], "start_s": 6.0, "end_s": 12.0},
    ]
    touching[1]["end_s"] = 6.0 + made.more[0]["end_s"] - made.more[0]["start_s"]
    _save(made, video.job_id, touching)
    _assert_plan_card(made, await _redo(made, WHOLE_VIDEO))
    video = await _new_version(made, **speech)
    first, second = _cards(made)
    assert (first["id"], second["id"]) == (made.card["id"], made.more[0]["id"])
    assert first["end_s"] == pytest.approx(6.0, abs=0.01)
    assert second["start_s"] == pytest.approx(6.0, abs=0.01)
    assert first["end_s"] <= second["start_s"] + 1e-6
    assert len(chain.first_video_scenes(video.job)) == 2
    assert "videoda yok" not in video.review.content


@pytest.mark.asyncio
async def test_a_scene_taken_out_does_not_come_back(monkeypatch) -> None:
    """Failure mode 8: the scene is still in Visuals, and only there."""
    made = await _video_with_a_scene(monkeypatch)
    await chain.undo(made.world, made.set_id, made.row.id)
    assert _cards(made) == []
    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert reply.content.endswith(STARTS_WITHOUT), reply.content
    assert ROW_KEPT not in reply.content and "Yapamadım" not in reply.content
    assert _scene_ask(made).live, "nothing of the request is dropped"
    video = await _new_version(made)
    assert _cards(made) == []
    assert _asset_status(made) == "ready"
    assert "Yapamadım" not in video.review.content, "the creator took it out themselves"
    assert "sahne" not in video.review.content, video.review.content


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["taken-out", "moved"])
async def test_unsaved_edits_on_the_phone_count(monkeypatch, held) -> None:
    """Failure mode 10, and a scene moved by hand is kept where it was moved to."""
    made = await _video_with_a_scene(monkeypatch)
    moved = {**made.card, "start_s": 10.0, "end_s": 12.0, "clip_trim_start_s": 0.5}
    cards = [] if held == "taken-out" else [moved]
    reply = await _say(
        made.chat,
        REDO_WORD,
        _MainCreator(made.chat.models.main_prompts),
        editor_state=_editor_state(made, cards),
    )
    _assert_plan_card(made, reply)
    await _new_version(made)
    assert _cards(made) == [] if held == "taken-out" else _card(made) == moved


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["again", "taken-out"])
async def test_a_plan_turned_down_loses_and_revives_nothing(monkeypatch, then) -> None:
    """Failure mode 11."""
    made = await _video_with_a_scene(monkeypatch)
    _assert_plan_card(made, await _redo(made))
    await _decide(made, "deny")
    if then == "taken-out":
        await chain.undo(made.world, made.set_id, made.row.id)
    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert (ROW_KEPT in reply.content) is (then == "again"), reply.content
    await _new_version(made)
    assert _cards(made) == [] if then == "taken-out" else _card(made) == made.card


@pytest.mark.asyncio
@pytest.mark.parametrize("plan", ["turned-down", "waiting"])
@pytest.mark.parametrize("saved", ["taken-out", "moved", "one-more"])
async def test_a_save_on_the_phone_counts_more_than_an_older_plan(monkeypatch, saved, plan) -> None:
    """Failure mode 22: the creator saves their edit after the plan was made. What they saved is
    what the next version keeps, whether they turn the plan down first or approve it as it is."""
    made = await _video_with_a_scene(monkeypatch, more=("Our coach",))
    (second,) = made.more
    _save(made, made.job_id, [made.card])
    _assert_plan_card(made, await _redo(made))
    moved = {**made.card, "start_s": 13.8, "end_s": 16.8}
    cards = {"taken-out": [], "moved": [moved], "one-more": [made.card, second]}[saved]
    if plan == "turned-down":
        await _decide(made, "deny")
        _save(made, made.job_id, cards)
        _assert_plan_card(made, await _redo(made))
    else:
        _save(made, made.job_id, cards)
    video = await _new_version(made)
    assert [_place(card) for card in _cards(made)] == [_place(card) for card in cards]
    assert "videoda yok" not in video.review.content, video.review.content


@pytest.mark.asyncio
async def test_a_scene_that_cannot_be_laid_costs_only_itself(monkeypatch) -> None:
    """Failure mode 23."""
    made = await _video_with_a_scene(monkeypatch, more=("Our coach",))
    _assert_plan_card(made, await _redo(made))
    real = carried_scenes._card

    def card(scene, *window):  # noqa: ANN001, ANN202
        if scene.card_id == made.card["id"]:
            raise ValueError("this card is refused")
        return real(scene, *window)

    video = await _new_version(made, before=lambda mp: mp.setattr(carried_scenes, "_card", card))
    assert [_place(card) for card in _cards(made)] == [_place(card) for card in made.more]
    assert "“A big 12 on a scoreboard” videoda yok: onu yerleştiremedim." in video.review.content


@pytest.mark.asyncio
async def test_a_card_that_cannot_be_read_costs_only_itself(monkeypatch) -> None:
    """Failure mode 23, when the plan is made: the turn goes on, and says it stays behind."""
    made = await _video_with_a_scene(monkeypatch, more=("Our coach",))
    real, read = carried_scenes._keys, []

    def keys(words):  # noqa: ANN001, ANN202
        read.append(words[0]["text"])
        if words[0]["text"] == read[0]:
            raise ValueError("unreadable")
        return real(words)

    with monkeypatch.context() as mp:
        mp.setattr(carried_scenes, "_keys", keys)
        reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert "“A big 12 on a scoreboard” yeni sürümde olmayacak" in reply.content, reply.content
    await _new_version(made)
    assert [_place(card) for card in _cards(made)] == [_place(card) for card in made.more]


@pytest.mark.asyncio
async def test_a_scene_deleted_while_the_video_was_made_is_named(monkeypatch) -> None:
    """Failure mode 16: a card with no file behind it would take every other card with it."""
    made = await _video_with_a_scene(monkeypatch)
    _assert_plan_card(made, await _redo(made))

    def deleted(_mp) -> None:  # noqa: ANN001
        with sync_session() as db:
            db.get(PlanItemAsset, uuid.UUID(_asset(made))).status = "deleted"
            db.commit()

    asset_id = _asset(made)
    video = await _new_version(made, before=deleted)
    assert asset_id not in str(chain.first_video_scenes(video.job))
    assert "videoda yok: onu Görseller'inden sildin." in video.review.content

    # The next plan says there is none, and never that it is still in Visuals.
    reply = await _redo(made, WHOLE_VIDEO)
    _assert_plan_card(made, reply)
    assert f"{SCENE_ASK} ({NO_SCENE})" in reply.content, reply.content
    assert "duruyor" not in reply.content and "kalıyor" not in reply.content, reply.content


@pytest.mark.asyncio
async def test_with_scenes_off_the_chat_says_nothing_about_them(monkeypatch) -> None:
    """Failure mode 18: the kill switch gives today's prompt back."""
    made = await _video_with_a_scene(monkeypatch)
    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    reply = await _redo(made, REDO_WORD, PROPOSES)
    assert _shown(made.chat.models.main_prompts[-1]) is None
    assert ROW_KEPT not in reply.content and KEEPS not in reply.content


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["no-such-scene", "no-such-ask", "twice", "none"])
async def test_a_wrong_link_settles_no_ask(monkeypatch, link) -> None:
    """Failure modes 13 and 19: the scene still comes along; only the ask is not called done."""
    made = await _video_with_a_scene(monkeypatch)
    ask = _scene_ask(made).id
    links = {
        "no-such-scene": [{"requirement_id": ask, "scene_ids": ["s9"]}],
        "no-such-ask": [{"requirement_id": CAPTIONS["id"], "scene_ids": ["s1"]}],
        "twice": [
            {"requirement_id": ask, "scene_ids": ["s1"]},
            {"requirement_id": ask, "scene_ids": []},
        ],
        "none": [],
    }[link]
    reply = await _redo(made, REDO_WORD, {**PROPOSES, "scene_asks": links})
    assert ROW_KEPT not in reply.content
    assert "üretemiyorum" not in reply.content


@pytest.mark.asyncio
async def test_another_ask_of_the_same_message_is_judged_by_itself(monkeypatch) -> None:
    """Failure modes 11, 12 and 13: the scene is linked, the title is not. The plan is held about
    the title alone, both asks stay, and the next plan still has the scene."""
    title = MATCH_DAY
    made = await _video_with_a_scene(
        monkeypatch, ask=f"{SCENE_ASK} ve başta 'Maç günü' yazsın", also=title
    )
    asked = {SCENE_ASK, title["description"]}
    held = await _redo(made)
    assert _approval(made) is None, "the title is not in the plan"
    assert title["description"] in held.content
    assert SCENE_ASK not in held.content and "sahne" not in held.content, held.content
    assert asked <= {req.description for req in _brief(made).live()}

    reply = await _redo(made, WHOLE_VIDEO, opening_title=title["literal"])
    _assert_plan_card(made, reply)
    assert f"{SCENE_ASK} ({ROW_KEPT})" in reply.content
    assert asked <= {req.description for req in _brief(made).live()}
    video = await _new_version(made)
    assert _card(made) == made.card
    assert _receipt(video, _scene_ask(made).id)["status"] == "met"


MATCH_DAY = {
    "kind": "text",
    "scope": "title",
    "description": "Başta 'Maç günü' yazsın",
    "literal": "Maç günü",
}
# "We won 3 games in a row this month." is what the creator says under the scene.
UNDER_IT = {"triggers": ["3 games in a row"]}
COACH = {"triggers": ["coach"]}
NO_POP_IN = "Bu taslakta sözlerine göre çıkan görsel yok"


def _asked(description: str, facts: dict[str, Any], kind: str = "style") -> dict[str, Any]:
    return {"kind": kind, "scope": "global", "description": description, "facts": facts}


def _links(made: SimpleNamespace, *descriptions: str, scenes: tuple[str, ...] = ("s1",)) -> dict:
    """The Main Creator plans the video, and calls each of these asks an ask for ``scenes``."""
    ids = {req.description: req.id for req in _brief(made).live()}
    return {
        **PROPOSES,
        "scene_asks": [
            {"requirement_id": ids[SCENE_ASK], "scene_ids": ["s1"]},
            *({"requirement_id": ids[ask], "scene_ids": list(scenes)} for ask in descriptions),
        ],
    }


def _pin_ask(made: SimpleNamespace, description: str, media_id: str) -> None:
    """The request names ``media_id`` for this ask."""
    with sync_session() as db:
        row = db.scalars(
            select(CreativeBriefVersion)
            .where(CreativeBriefVersion.thread_id == made.world.thread_id)
            .order_by(CreativeBriefVersion.version.desc())
            .limit(1)
        ).one()
        row.requirements = [
            {**req, "scope": f"clip:{media_id}"} if req["description"] == description else req
            for req in row.requirements
        ]
        db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("scenes", [("s1",), ()], ids=["linked-to-the-scene", "linked-to-none"])
@pytest.mark.parametrize(
    ("other", "verdict"),
    [
        (MATCH_DAY, "Bu tam yazı bu taslakta yok"),
        (_asked("Altyazı olmasın", {}), "Bu taslakta altyazılar hâlâ açık"),
        (_asked("coach dediğimde koçun fotoğrafını göster", COACH), NO_POP_IN),
        # The words the scene is over, and something more that no scene is.
        (
            _asked(
                "“3 games in a row” dediğimde kısa bir sahne ekle, sonda kupa fotoğrafım olsun",
                {**UNDER_IT, "closing": "kupa fotoğrafım"},
            ),
            "Bu taslak istediğin fotoğrafla bitmiyor",
        ),
        (
            _asked(
                "“3 games in a row” ve “See you” dediğimde birer sahne ekle",
                {"triggers": ["3 games in a row", "See you"]},
            ),
            NO_POP_IN,
        ),
        # The words of the last line, and no scene is there.
        (
            _asked("“See you” dediğimde kısa bir sahne ekle", {"triggers": ["See you"]}),
            NO_POP_IN,
        ),
    ],
    ids=[
        "title",
        "captions",
        "photo-at-a-word",
        "and-a-closing-photo",
        "one-scene-for-two-words",
        "scene-at-other-words",
    ],
)
async def test_a_scene_never_answers_for_another_checker(
    monkeypatch, other, verdict, scenes
) -> None:
    """Failure mode 26: the model links an ask to a real scene, and the plan does not do that ask.
    Its own checker says so, and the plan waits for the creator as it does without a scene."""
    made = await _video_with_a_scene(
        monkeypatch, ask=f"{SCENE_ASK}. {other['description']}", also=other
    )
    held = await _redo(made, REDO_WORD, _links(made, other["description"], scenes=scenes))
    assert _approval(made) is None, held.content
    assert f"{other['description']}" in held.content and verdict in held.content, held.content
    assert "sahne aynı" not in held.content and NO_SCENE not in held.content, held.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other",
    [
        MATCH_DAY,
        {
            "kind": "text",
            "scope": "global",
            "description": "“3 games in a row” dediğimde ÜÇTE ÜÇ yaz",
            "literal": "ÜÇTE ÜÇ",
            "facts": UNDER_IT,
        },
        # No checker: a Talking video cannot animate its text, and the plan says so.
        _asked("Yazılar kayarak girsin", {"animation": "any"}, kind="text"),
    ],
    ids=["title", "text-at-the-scene's-words", "what-this-video-cannot-do"],
)
async def test_a_wrong_link_hides_nothing_the_video_lacks(monkeypatch, other) -> None:
    """Failure mode 26, in the finished video: the plan had the text and the video does not, or
    the plan already said it can't be done."""
    made = await _video_with_a_scene(
        monkeypatch, ask=f"{SCENE_ASK}. {other['description']}", also=other
    )
    links = _links(made, other["description"])
    if other is MATCH_DAY:
        strategy = {**STRATEGY, "opening_title": other["literal"]}
        links["action"] = {**PROPOSES["action"], "strategy": strategy}
    reply = await _redo(made, REDO_WORD, links)
    _assert_plan_card(made, reply)
    assert reply.content.count(ROW_KEPT) == 1, reply.content
    video = await _new_version(made, after=_without_titles)
    (ask,) = [req for req in _brief(made).live() if req.description == other["description"]]
    assert _receipt(video, ask.id)["status"] != "met", video.review.content
    assert f"Yapıldı: {other['description']}" not in video.review.content
    assert _receipt(video, _scene_ask(made).id)["status"] == "met"


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["kept", "moved", "taken-out", "its-words-cut"])
@pytest.mark.parametrize("named", ["recorded", "only-in-the-sentence"])
async def test_a_scene_asked_for_at_words_is_answered_by_the_scene(
    monkeypatch, named, then
) -> None:
    """Failure mode 27: "when I say X, add a scene" also reads as a photo or a sound at a word,
    whose checker knows no scene and says there is none. The scene made for X is the answer, also
    where the creator moved it, and it holds no plan."""
    ask = {
        "recorded": _asked("“3 games in a row” dediğimde kısa bir sahne ekle", UNDER_IT),
        "only-in-the-sentence": _asked("We won 3 games dediğimde kısa bir sahne ekle", {}),
    }[named]
    description = ask["description"]
    made = await _video_with_a_scene(monkeypatch, ask=f"{SCENE_ASK}. {description}", also=ask)
    if then == "taken-out":
        await chain.undo(made.world, made.set_id, made.row.id)
    if then == "moved":
        _save(made, made.job_id, [{**made.card, "start_s": 13.8, "end_s": 16.8}])
    reply = await _redo(made, REDO_WORD, _links(made, description))
    _assert_plan_card(made, reply)
    assert (f"{description} ({ROW_KEPT})" in reply.content) is (then != "taken-out"), reply.content
    cut = _without_words("We won 3 games in a row this month.")
    video = await _new_version(made, **({"before": cut} if then == "its-words-cut" else {}))
    said = video.review.content
    assert (f"Yapıldı: {description}" in said) is (then in ("kept", "moved")), said
    assert (f"Yapamadım: {description}" in said) is (then == "its-words-cut"), said
    assert NO_POP_IN not in said, said


THIS_PHOTO = "“3 games in a row” dediğimde bu fotoğrafı göster"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("other", "verdict"),
    [
        ({**_asked(THIS_PHOTO, UNDER_IT), "scope": "clip:asset-6f1d2c3b4a59"}, NO_POP_IN),
        (
            _asked(
                "We won 3 games in a row derken fotoğraflarımı göster",
                {"visuals_match_speech": True},
            ),
            NO_POP_IN,
        ),
        (
            _asked(
                "“3 games in a row” dediğimde kupa fotoğrafım küçük kart olsun",
                {**UNDER_IT, "timed_card": {"visual": "kupa fotoğrafım", "at_s": 3.0}},
            ),
            "Tam zamanlı küçük kartlar bu düzenleme için henüz yok",
        ),
        (
            _asked(
                "“3 games in a row” dediğimde maç videomu araya koy",
                {**UNDER_IT, "insert_clip": "maç videom"},
            ),
            "Konuşmanın ortasında klip oynatmak henüz yok",
        ),
    ],
    ids=["this-photo", "my-photos", "photo-as-a-card", "my-clip-in-between"],
)
async def test_a_scene_never_answers_for_a_file_the_request_names(
    monkeypatch, other, verdict
) -> None:
    """Failure mode 29: the words are the scene's, and the request records whose picture is wanted
    there. The scene is not it, so the ask is judged as if nothing were linked."""
    made = await _video_with_a_scene(
        monkeypatch, ask=f"{SCENE_ASK}. {other['description']}", also=other
    )
    held = await _redo(made, REDO_WORD, _links(made, other["description"]))
    assert _approval(made) is None, held.content
    assert f"{other['description']}: {verdict}" in held.content, held.content


@pytest.mark.asyncio
@pytest.mark.parametrize("names", ["the-scene", "the-take-it-is-in"])
async def test_a_file_the_request_names_can_be_the_scene_or_its_take(monkeypatch, names) -> None:
    """Failure mode 29, the other way: an ask pinned to the scene itself, or to the video the scene
    lies in, is still answered by the scene."""
    ask = _asked("“3 games in a row” dediğimde kısa bir sahne ekle", UNDER_IT)
    description = ask["description"]
    made = await _video_with_a_scene(monkeypatch, ask=f"{SCENE_ASK}. {description}", also=ask)
    with sync_session() as db:
        (scene,) = carried_scenes.in_edit(db, made.world.user_id, made.world.item_id).made
    # The worker's own id of the take, which `bind_phone_sources` holds to the chat's.
    _pin_ask(made, description, scene.asset_id if names == "the-scene" else scene.takes[0])
    reply = await _redo(made, REDO_WORD, _links(made, description))
    _assert_plan_card(made, reply)
    assert f"{description} ({ROW_KEPT})" in reply.content, reply.content


@pytest.mark.asyncio
async def test_a_scene_made_after_the_chat_said_no_is_said(monkeypatch) -> None:
    """Failure mode 28: the chat could not do it, then the creator had the scene made."""
    made = await _video_with_a_scene(monkeypatch)
    ask = _scene_ask(made)
    with sync_session() as db:
        said_no = RequirementReceipt(
            requirement_id=ask.id,
            status="not_possible",
            verification="checked",
            stage="understood",
            reason="Bunu burada yapamıyorum",
        )
        thread = db.get(CreationThread, made.world.thread_id, with_for_update=True)
        thread.revision += 1
        latest = db.scalar(
            select(func.max(CreationThreadEvent.sequence)).where(
                CreationThreadEvent.thread_id == thread.id
            )
        )
        db.add(
            CreationThreadEvent(
                thread_id=thread.id,
                sequence=latest + 1,
                revision=thread.revision,
                role="assistant",
                event_type="assistant_response",
                content="Bunu burada yapamıyorum",
                payload={"requirement_receipts": [said_no.model_dump(mode="json")]},
            )
        )
        db.commit()
        assert load_recorded_refusal_ids_sync(
            db, thread_id=made.world.thread_id, requirements=_brief(made).live()
        ) == [ask.id]
    monkeypatch.setattr(settings, "kria_pinned_refusals_write_enabled", True)
    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert f"{SCENE_ASK} ({ROW_KEPT})" in reply.content, reply.content
    video = await _new_version(made)
    assert _receipt(video, ask.id)["status"] == "met", video.review.content


@pytest.mark.asyncio
async def test_a_scene_not_made_yet_is_said_and_holds_nothing(monkeypatch) -> None:
    made = await _video_with_a_scene(monkeypatch, make=False)
    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert f"- Yapamadım: {SCENE_ASK} ({NO_SCENE})" in reply.content, reply.content
    assert _scene_ask(made).live


@pytest.mark.asyncio
async def test_a_montage_version_says_the_scene_stays_behind(monkeypatch) -> None:
    """Failure mode 15."""
    made = await _video_with_a_scene(monkeypatch)
    with sync_session() as db:
        db.get(PlanItem, made.world.item_id).edit_format = "montage"
        db.commit()
    reply = await _redo(made, "Bunu montaj olarak yap", edit_format="montage")
    _assert_plan_card(made, reply)
    assert ROW_KEPT not in reply.content
    assert reply.content.endswith(
        "“A big 12 on a scoreboard” yeni sürümde olmayacak ama Görseller'inde kalıyor. Video "
        "hazır olunca yeniden ekleyebilirsin."
    ), reply.content
    assert _asset_status(made) == "ready"


@pytest.mark.asyncio
async def test_a_voiceover_version_says_the_scene_stays_behind(monkeypatch) -> None:
    """Failure mode 24: the scene is tied to the words of the take, which it does not play."""
    made = await _video_with_a_scene(monkeypatch)
    with sync_session() as db:
        found = carried_scenes.in_edit(db, made.world.user_id, made.world.item_id)
    voiceover = {"edit_format": "narrated_ready", "audio_strategy": "voiceover"}
    (scene,) = scene_remake.planned(found, {}, voiceover).scenes
    assert scene.stays == "format"
    own_sound = {"edit_format": "narrated_ready", "audio_strategy": "original_audio"}
    (scene,) = scene_remake.planned(found, {}, own_sound).scenes
    assert scene.stays is None, "told by the camera's own sound, it is a Talking video"


@pytest.mark.asyncio
async def test_the_kept_scene_is_edited_like_the_first_one(monkeypatch) -> None:
    """Failure mode 17: saved, opened again, changed, taken out, and kept by the next version."""
    from tests.kria import scene_change_chain as cc

    made = await _video_with_a_scene(monkeypatch)
    _assert_plan_card(made, await _redo(made))
    video = await _new_version(made)
    card = made.card["id"]

    # Saved with the card a little later, as the phone posts it, and made again by the phone.
    moved = {**made.card, "start_s": 3.0, "end_s": 6.0}
    _save(made, video.job_id, [moved])
    assert _card(made) == moved

    # "Try again" designs for the words under it and swaps the file on the same card.
    row = next(
        r
        for payload in chain.newest(made.world).values()
        for r in payload["scenes"]
        if r.get("placement_id") == card
    )
    await cc.changed(made.world, card, uuid.uuid4(), kind="again", operation_id=row["operation_id"])
    (after,) = _edit(made)["media_overlays"]
    assert after["id"] == card and after["src_gcs_path"] != made.card["src_gcs_path"]
    assert (after["start_s"], after["end_s"]) == (3.0, 6.0)

    # The next new version keeps the scene the creator sees now, not the first one.
    _assert_plan_card(made, await _redo(made, WHOLE_VIDEO))
    await _new_version(made)
    (kept,) = _edit(made)["media_overlays"]
    same = ("id", "src_gcs_path", "start_s", "end_s", "clip_trim_start_s", "display_mode")
    assert {key: kept.get(key) for key in same} == {key: after.get(key) for key in same}

    # And it can still be taken out, for good.
    await chain.undo(made.world, made.set_id, made.row.id)
    _assert_plan_card(made, await _redo(made))
    await _new_version(made)
    assert _edit(made).get("media_overlays") in (None, [])


@pytest.mark.asyncio
async def test_a_scene_put_back_is_kept_where_it_was_put(monkeypatch) -> None:
    """Failure mode 9: taken out, then added again from Visuals at another time, and saved."""
    made = await _video_with_a_scene(monkeypatch)
    await chain.undo(made.world, made.set_id, made.row.id)
    back = {**made.card, "id": uuid.uuid4().hex, "start_s": 6.5, "end_s": 9.5}
    _save(made, made.job_id, [back])
    assert _card(made) == back
    reply = await _redo(made)
    _assert_plan_card(made, reply)
    assert f"{SCENE_ASK} ({ROW_KEPT})" in reply.content
    await _new_version(made)
    assert _card(made) == back


def _save(made: SimpleNamespace, job_id: uuid.UUID, cards: list[dict[str, Any]]) -> None:
    """The phone's Save of these cards, through the real commit preparation, then its export."""
    from app.routes import generative_jobs as gj
    from app.services.phone_speaker_background import pin_background_for_commit_sync

    with sync_session() as db:
        job = db.get(Job, job_id, with_for_update=True)
        (variant,) = job.assembly_plan["variants"]
        request = gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(variant), media_overlays=cards
        )
        pin_background_for_commit_sync(
            db, job, "subtitled", request, plan_item_id=made.world.item_id
        )
        prep = gj.prepare_editor_commit(
            job,
            "subtitled",
            request,
            user_id=str(made.world.user_id),
            plan_item_id=str(made.world.item_id),
        )
        assert prep["render_destination"] == "device", prep
        db.commit()
    _phone_made_it(job_id)


@pytest.mark.asyncio
async def test_a_version_that_was_never_made_loses_nothing(monkeypatch) -> None:
    """Failure mode 11: approved, but the video failed before there was one to read."""
    made = await _video_with_a_scene(monkeypatch)
    _assert_plan_card(made, await _redo(made))
    job_id = await _approve(made)
    with sync_session() as db:
        db.get(Job, job_id).status = "processing_failed"
        db.get(PlanItem, made.world.item_id).current_job_id = job_id
        db.commit()
        execution_id = db.scalar(
            select(CreatorAgentExecution.id).where(CreatorAgentExecution.target_job_id == job_id)
        )
    outcome, _ = await asyncio.to_thread(kria_runtime._observe_dispatched_execution, execution_id)
    assert outcome == "failed", outcome
    reply = await _redo(made, WHOLE_VIDEO)
    _assert_plan_card(made, reply)
    assert f"{SCENE_ASK} ({ROW_KEPT})" in reply.content
    await _new_version(made)
    assert _card(made) == made.card


@pytest.mark.asyncio
async def test_a_scene_waiting_for_the_first_video_is_not_called_gone(monkeypatch) -> None:
    """Failure mode 25: picked before the first video, which failed. The next first video places
    it itself (`planned_scenes`), so the plan must not say that it starts without it."""
    from tests.kria.test_scene_planned_postgres import _first_waits, _two_ideas

    world = chain.seed(monkeypatch)
    set_id, first, second = _two_ideas(world)
    await _first_waits(world, set_id, first, second)
    await chain.make(world, set_id, first)
    job_id = chain.dispatch(world)
    with sync_session() as db:
        db.get(Job, job_id).status = "processing_failed"
        db.get(PlanItem, world.item_id).current_job_id = job_id
        db.commit()
        found = carried_scenes.in_edit(db, world.user_id, world.item_id)
    (made,) = found.made
    carried = scene_remake.planned(found, {"ask": (made.asset_id,)}, STRATEGY)
    assert carried.states() == {"ask": "kept"}
    assert scene_remake.plan_reply(carried) is None

    # The next try shows it, and the finished video says so.
    with sync_session() as db:
        job = db.get(Job, job_id)
        job.all_candidates = {**job.all_candidates, carried_scenes.FIELD: carried.dump()}
        job.status = "queued"
        db.commit()
    job = chain.render_first_video(world, job_id)
    assert made.asset_id in {scene["asset_id"] for scene in chain.first_video_scenes(job)}
    with sync_session() as db:
        job = db.get(Job, job_id)
        (variant,) = job.assembly_plan["variants"]
        assert carried_scenes.finished_states(job, variant) == {"ask": "kept"}
        assert scene_remake.review_note(carried_scenes.settle(job, variant)) is None
