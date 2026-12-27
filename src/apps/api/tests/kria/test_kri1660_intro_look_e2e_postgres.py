"""KRI-1660 end to end: her tap in the chat draws the first render's intro look.

Each link is the real code. The planner's choice gate asks and records her tap
(`planner._gate_unresolved_choices`, its DB reads stubbed as in the KRI-1582 test), approval
freezes the answers (`BriefBinding.create`), the real dispatch (`dispatch_item_render_for` on real
PostgreSQL, the real job factory and stamps) pins the look, and the real Talking worker
(`_run_generative_job`, transcript and face sampler stubbed) draws it. The one seam: the worker
runs on its harness's job carrying the dispatched job's pins (the stamp, the text policy, the
strategy), because the worker reads footage this test does not have.

Guards for the plan's failure list:
4  her pick reaches the render: ``source: creator``, the picked pair's faces on her title
   rows, the approval check accepts the recipe; EN and TR;
5  "Just the title", unanswered, an answer for an older title, and the kill switch stamp
   nothing, and the worker draws the kill-switch control's title rows byte for byte;
6  a look she is asked for is stamped and drawn, and where the ask would not run (a logo
   above the title, her own title-look ask, an older approving build, landscape) her
   answer stamps nothing.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import uuid
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.agents._schemas.creator_agent import CreativeStrategy, ProposeStrategy
from app.config import settings
from app.database import sync_engine, sync_session
from app.kria import planner
from app.kria.brief import CreativeBrief
from app.kria.brief_binding import BriefBinding, snapshot_media
from app.kria.planner import PlannedKriaTurn
from app.kria.reply_language import reply_language_for
from app.models import CreationThread, Job, PlanItem
from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_scene as scene_mod
from app.pipeline import intro_scene_pick as pick
from app.services.choice_questions import (
    CONFLICT_INTRO_LOOK,
    CONTENT_KEY,
    intro_look_answer,
    tag_event,
)
from app.services.client_protocol import INTRO_STYLES_PROTOCOL
from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD
from app.tasks import generative_build as gb
from app.tasks.content_plan_build import dispatch_item_render_for
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project

_database_name = make_url(settings.database_url).database or ""
if not _database_name.endswith("_test"):
    pytest.skip(f"refusing to write fixtures to {_database_name!r}", allow_module_level=True)
try:
    with sync_engine.connect() as _probe:
        _probe.execute(text("SELECT 1"))
except (OperationalError, OSError) as exc:
    pytest.skip(f"test PostgreSQL unavailable: {exc!r}", allow_module_level=True)

EN = "the biggest design trend right now"
TR = "bu yılın en büyük tasarım trendi şu an"
LANGUAGE = {EN: None, TR: "tr"}
REQUEST = "Make a talking video from my take"
MEDIA_ID = "analysis-proxy-ios-take.mp4"


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    from app.services import phone_text_styling

    monkeypatch.setattr(phone_text_styling, "select_fonts", lambda *_a, **_k: {})
    for key, value in {
        "intro_scene_enabled": True,
        "intro_scene_user_ids": ["*"],
        "intro_scene_model_enabled": False,
        "title_look_enabled": True,
        "informative_text_designs_enabled": True,
        "phone_text_styling_enabled": True,
        "kria_choice_questions_enabled": True,
        "phone_subtitled_rendering_enabled": True,
        "subtitled_archetype_enabled": True,
        "phone_rendering_enabled": True,
        "phone_render_user_ids": [],
        "speech_cleanup_mode": "opt_in",
        "guided_edit_capability_enabled": True,
        "kria_runtime_v2_phone_enabled": True,
        "kria_runtime_v2_phone_user_ids": [],
        "kria_plan_authority_enabled": True,
        "phone_render_verified_features": [
            *settings.phone_render_verified_features,
            "textDesigns",
        ],
    }.items():
        monkeypatch.setattr(settings, key, value)


# -- the chat ----------------------------------------------------------------------------------


def _draft(title: str, **extra: object) -> dict:
    return CreativeStrategy(
        direction="native",
        edit_format="subtitled",
        audio_strategy="original_audio",
        pacing="balanced",
        rationale="Her take with captions.",
        opening_title=title,
        selected_media_ids=[MEDIA_ID],
        **extra,
    ).model_dump(mode="json", exclude_none=True)


def _said(words: str) -> tuple[str, dict]:
    return tag_event("user", {}, "user_message", words)


async def _gate(monkeypatch, user_id, thread_id, item, title, events, **extra) -> PlannedKriaTurn:
    monkeypatch.setattr(
        planner, "load_latest_brief", AsyncMock(return_value=CreativeBrief(version=1))
    )
    monkeypatch.setattr(type(settings), "creative_brief_for", lambda _s, _i: True)
    monkeypatch.setattr(type(settings), "brief_binding_for", lambda _s, _i: True)
    monkeypatch.setattr(planner, "_load_thread_events", AsyncMock(return_value=list(events)))
    written = [p.get(CONTENT_KEY) for role, p in events if role == "user" and p.get(CONTENT_KEY)]
    monkeypatch.setattr(
        planner, "_load_raw_creator_request", AsyncMock(return_value="\n".join(written))
    )
    plan = planner.adapt_creator_action(
        ProposeStrategy(
            kind="propose_strategy",
            strategy=CreativeStrategy(**_draft(title, **extra)),
            summary="A talking video.",
        ),
    )
    planned = PlannedKriaTurn(
        plan=plan,
        manifest_hash="a" * 64,
        context_hash="b" * 64,
        client_protocol=INTRO_STYLES_PROTOCOL,
    )
    planned = replace(planned, media_snapshot=snapshot_media(item))
    with reply_language_for(LANGUAGE.get(title)):
        return await planner._gate_unresolved_choices(
            SimpleNamespace(), planned, thread_id=thread_id, creator_id=user_id
        )


async def _chat(monkeypatch, user_id, thread_id, item, title, pick_key, **extra) -> dict:
    """Ask, then tap ``pick_key`` (``fit.PLAIN``, or the index of a look; ``None`` taps
    nothing): the strategy the draft carries after, validated as the draft validates it."""

    first = await _gate(monkeypatch, user_id, thread_id, item, title, [_said(REQUEST)], **extra)
    question = first.plan.choice_question
    if pick_key is None or question is None or question.get("kind") != CONFLICT_INTRO_LOOK:
        events = [_said(REQUEST), _said("just make it")]
        if question is not None:
            events.insert(1, ("assistant", {"choice_question": question, CONTENT_KEY: "?"}))
    else:
        looks = [o for o in question["options"] if o["key"] != fit.PLAIN]
        [plain] = [o for o in question["options"] if o["key"] == fit.PLAIN]
        chosen = plain if pick_key == fit.PLAIN else looks[pick_key]
        key, label = chosen["key"], chosen["label"]
        events = [
            _said(REQUEST),
            ("assistant", {"choice_question": question, CONTENT_KEY: "Which look?"}),
            tag_event(
                "user",
                {"choice_selection": {"question_id": question["question_id"], "option_key": key}},
                "user_message",
                label,
            ),
        ]
    result = await _gate(monkeypatch, user_id, thread_id, item, title, events, **extra)
    assert result.plan.mode == "act", result.plan.response
    strategy = CreativeStrategy.model_validate(result.plan.intents[0].arguments["strategy"])
    return {"asked": question, "strategy": strategy.model_dump(mode="json", exclude_none=True)}


# -- approval and dispatch ---------------------------------------------------------------------


def _seed(title: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, SimpleNamespace]:
    user_id, thread_id, _session = _seed_runtime_project()
    with sync_session() as db:
        thread_item = db.get(CreationThread, thread_id).active_plan_item_id
        item = db.get(PlanItem, thread_item)
        path = f"users/{user_id}/raw/{MEDIA_ID}"
        item.edit_format = "subtitled"
        item.item_status = "ready"
        item.clip_gcs_paths = [path]
        item.clip_assignments = [
            {
                "media_id": MEDIA_ID,
                "manifest_identity": MEDIA_ID,
                "gcs_path": path,
                "kind": "video",
                "duration_s": 12.0,
                "has_audio": True,
                "storage_generation": "1",
                "analysis": {"duration_s": 12.0, "width": 320, "height": 568},
                "upload_contract": {
                    "purpose": "analysis_proxy",
                    "proxy": {
                        "original": {
                            "kind": "video",
                            "sha256": "c" * 64,
                            "byte_count": 9_000_000,
                            "duration_s": 12.0,
                            "width": 1080,
                            "height": 1920,
                            "has_audio": True,
                        },
                        "duration_s": 12.0,
                        "width": 320,
                        "height": 568,
                        "frame_rate": 30.0,
                        "timing_version": 1,
                    },
                },
            }
        ]
        db.commit()
        snapshot = SimpleNamespace(
            clip_gcs_paths=list(item.clip_gcs_paths),
            clip_assignments=copy.deepcopy(item.clip_assignments),
            id=item.id,
        )
    return user_id, thread_id, thread_item, snapshot


def _dispatch(
    item_id,
    thread_id,
    strategy: dict,
    *,
    protocol=INTRO_STYLES_PROTOCOL,
    shape=None,
    request=REQUEST,
    brief=None,
):
    answers = strategy.get("choice_answers") or []
    with sync_session() as db:
        row = db.get(PlanItem, item_id)
        item = SimpleNamespace(
            clip_gcs_paths=list(row.clip_gcs_paths), clip_assignments=list(row.clip_assignments)
        )
    binding = BriefBinding.create(
        thread_id,
        brief or CreativeBrief(version=1),
        latest_message=request,
        full_creator_request=request,
        media_snapshot=snapshot_media(item),
        choice_answers=answers,
    ).model_dump(mode="json")
    # The job factory erases the strategy's client-writable answers; dispatch puts the
    # binding's back (KRI-788).
    draft = {k: v for k, v in strategy.items() if k != "choice_answers"}
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "app.services.smart_captions.resolve_smart_captions_context_sync",
                return_value=None,
            )
        )
        stack.enter_context(
            patch(
                "app.services.edit_proposals.validate_approved_proposal_media_sync",
                return_value=(None, None),
            )
        )
        stack.enter_context(patch("app.services.job_dispatch.enqueue_orchestrator_sync"))
        result = dispatch_item_render_for(
            str(item_id),
            None,
            bypass_guided_edit_gate=True,
            allow_phone_unapproved_montage=True,
            phone_speech_cleanup_unattended=True,
            creator_strategy=draft,
            creator_request=binding["creator_request"],
            creator_brief_binding=binding,
            creator_client_protocol=protocol,
            **({"creator_render_shape": shape} if shape else {}),
        )
    assert result.outcome == "dispatched", result
    with sync_session() as db:
        job = db.get(Job, uuid.UUID(str(result.job_id)))
        return copy.deepcopy(job.assembly_plan), copy.deepcopy(job.all_candidates)


# -- the worker --------------------------------------------------------------------------------


def _rendered(monkeypatch, plan: dict, candidates: dict, faces: tuple = ()) -> SimpleNamespace:
    """The real Talking worker over the dispatched pins (``faces``: the take's sampled faces),
    with the approval check run on its recipe."""
    from tests.tasks.test_intro_scene_worker import _check
    from tests.tasks.test_phone_subtitled_narrated_dispatch import _setup_subtitled
    from tests.tasks.test_phone_subtitled_title_worker import _faces

    _faces(monkeypatch, faces)
    job, *_ = _setup_subtitled(monkeypatch)
    title = candidates["creator_strategy"]["opening_title"]
    job.all_candidates["language"] = LANGUAGE.get(title) or "en"
    job.all_candidates["creator_strategy"] = copy.deepcopy(candidates["creator_strategy"])
    if "creator_render_shape" in candidates:
        job.all_candidates["creator_render_shape"] = candidates["creator_render_shape"]
    pins = {
        key: copy.deepcopy(plan[key])
        for key in (PHONE_TEXT_STYLE_FIELD, pick.INTRO_SCENE_ASK_FIELD)
        if key in plan
    }
    job.assembly_plan = {**job.assembly_plan, **pins}
    gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device", job.error_detail
    _check(job, title)  # the approval check finds her words in the recipe
    return job


def _render(monkeypatch, plan: dict, candidates: dict) -> tuple[list[dict], dict]:
    """Her title rows and their placement receipt, on a take with no face found."""
    from tests.tasks.test_intro_scene_worker import _title_rows

    job = _rendered(monkeypatch, plan, candidates)
    return _title_rows(job), job.assembly_plan["variants"][0].get("opening_title_placement") or {}


def _run(coro):
    return asyncio.run(coro)


# -- 4. her pick reaches the render ------------------------------------------------------------


@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
@pytest.mark.parametrize("title", [EN, TR], ids=["en", "tr"])
@pytest.mark.parametrize(
    "forced_seed", [None, "3b227ca2f8116983"], ids=["random", "landscape-preflight"]
)
def test_her_tapped_look_is_the_first_render_s_intro(monkeypatch, title, orientation, forced_seed):
    if forced_seed is not None:
        monkeypatch.setattr(fit, "look_seed", lambda *_: forced_seed)
    user_id, thread_id, item_id, item = _seed(title)
    chat = _run(_chat(monkeypatch, user_id, thread_id, item, title, pick_key=1))
    picked = [o for o in chat["asked"]["options"] if o["key"] != fit.PLAIN][1]["key"]
    plan, candidates = _dispatch(
        item_id,
        thread_id,
        chat["strategy"],
        shape={"output_orientation": orientation, "landscape_fit": "fill"},
    )

    stamp = plan[pick.INTRO_SCENE_ASK_FIELD]
    assert stamp["source"] == "creator" and stamp["look"] == picked
    seed = fit.look_seed(thread_id, user_id, title)
    look = next(
        look for look in fit.fitted_intro_looks(title, seed, LANGUAGE[title]) if look.key == picked
    )
    pinned = {"canvas": "portrait", "language": LANGUAGE[title]}
    assert stamp.pop(fit.TREATMENT_PINNED) == pinned
    assert stamp == fit.creator_stamp(title, seed, picked, look.detail())
    stamp[fit.TREATMENT_PINNED] = pinned

    job = _rendered(monkeypatch, plan, candidates)
    from tests.tasks.test_intro_scene_worker import _title_rows

    rows = _title_rows(job)
    variant = job.assembly_plan["variants"][0]
    assert variant.get("orientation", "portrait") == orientation
    receipt = variant["opening_title_placement"]
    pair = scene_mod.FONT_PAIRS[picked]
    assert len(rows) >= 2, "the look was drawn, not today's single row"
    assert {row["font_family"] for row in rows} <= {pair.solid.family, pair.accent.family}
    assert " ".join(row["text"] for row in rows) == title
    assert receipt["intro_scene"]["source"] == "creator"
    assert receipt["intro_scene"]["font_pair"] == picked
    if LANGUAGE[title] == "tr":
        assert {row.get("text_language") for row in rows} == {"tr"}


# -- 5. every other answer renders today's title -----------------------------------------------


def without_tile(strategy: dict) -> dict:
    """The answer as recorded before KRI-1912, or off a card that showed no tile."""
    strategy = copy.deepcopy(strategy)
    for row in strategy["choice_answers"]:
        if row["kind"] == CONFLICT_INTRO_LOOK and "detail" in row:
            row["detail"].pop(fit.TREATMENT_PINNED, None)
            if not row["detail"]:
                del row["detail"]
    return strategy


def _control(monkeypatch, title: str) -> tuple[dict, dict]:
    """Today's dispatch: the kill switch closes the ask, so nothing is asked or stamped."""
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", 999)
    user_id, thread_id, item_id, item = _seed(title)
    chat = _run(_chat(monkeypatch, user_id, thread_id, item, title, pick_key=None))
    assert chat["asked"] is None or chat["asked"].get("kind") != CONFLICT_INTRO_LOOK
    dispatched = _dispatch(item_id, thread_id, chat["strategy"])
    assert pick.INTRO_SCENE_ASK_FIELD not in dispatched[0]
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", INTRO_STYLES_PROTOCOL)
    return dispatched


@pytest.mark.parametrize("arm", ["just_the_title_without_a_tile", "unanswered", "older_title"])
def test_every_other_answer_renders_today_s_title(monkeypatch, arm):
    title = EN
    user_id, thread_id, item_id, item = _seed(title)
    if arm == "just_the_title_without_a_tile":
        chat = _run(_chat(monkeypatch, user_id, thread_id, item, title, pick_key=fit.PLAIN))
        chat["strategy"] = without_tile(chat["strategy"])
        assert chat["asked"]["options"][-1]["key"] == fit.PLAIN
    elif arm == "unanswered":
        chat = _run(_chat(monkeypatch, user_id, thread_id, item, title, pick_key=None))
        assert chat["asked"]["kind"] == CONFLICT_INTRO_LOOK
    else:
        older = "my morning routine in five steps"
        chat = _run(_chat(monkeypatch, user_id, thread_id, item, older, pick_key=0))
        assert any(a["kind"] == CONFLICT_INTRO_LOOK for a in chat["strategy"]["choice_answers"])
        chat["strategy"]["opening_title"] = title
    plan, candidates = _dispatch(item_id, thread_id, chat["strategy"])
    control_plan, control_candidates = _control(monkeypatch, title)
    assert pick.INTRO_SCENE_ASK_FIELD not in plan
    assert plan[PHONE_TEXT_STYLE_FIELD] == control_plan[PHONE_TEXT_STYLE_FIELD]
    rows, _ = _render(monkeypatch, plan, candidates)
    control_rows, _ = _render(monkeypatch, control_plan, control_candidates)
    assert len(control_rows) == 1, "today's title is one row"
    assert rows == control_rows


# -- 6. asked, stamped, drawn agree ------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    ["logo_above_title", "her_title_look_ask", "older_approving_build"],
)
def test_her_answer_stamps_nothing_where_the_worker_would_not_draw_it(monkeypatch, case):
    title = EN
    user_id, thread_id, item_id, item = _seed(title)
    chat = _run(_chat(monkeypatch, user_id, thread_id, item, title, pick_key=0))
    strategy = chat["strategy"]
    assert chat["asked"]["kind"] == CONFLICT_INTRO_LOOK
    kwargs: dict = {}
    if case == "logo_above_title":
        strategy["reaction_beats"] = [
            {"beat_id": "logo", "trigger": "my logo", "visual_id": "logo", "anchor": "title"}
        ]
    elif case == "her_title_look_ask":
        # KRI-1864 (Emir: "A"): a colour ask keeps her look, in her colour
        # (`test_kri1864_picked_look_keeps_colour_postgres`); asking for a font still does not.
        kwargs["request"] = "Make a talking video from my take, use the Anton font for the title"
    elif case == "older_approving_build":
        kwargs["protocol"] = INTRO_STYLES_PROTOCOL - 1
    plan, _ = _dispatch(item_id, thread_id, strategy, **kwargs)
    assert pick.INTRO_SCENE_ASK_FIELD not in plan


# -- step 5: a look that fits nowhere on her take is said ---------------------------------------


def _reply(monkeypatch, job) -> str:
    """The finished render's reply (`_approved_generation_review`), its requirement review
    stubbed to the plain ready line."""
    from app.tasks import kria_runtime

    ready = "Your video is ready."
    monkeypatch.setattr(
        kria_runtime,
        "_approved_generation_requirements_reply",
        lambda *_args, **_kwargs: kria_runtime.ReviewReply(ready, []),
    )
    variant = job.assembly_plan["variants"][0]
    text, _ = kria_runtime._approved_generation_review(None, None, job, variant, None, ready)
    return text


UNFIT = "Your intro look didn't fit this take, so I kept a plain title."


@pytest.mark.parametrize("arm", ["face_fills_the_take", "fits", "just_the_title"])
def test_the_finished_render_says_when_her_look_fit_nowhere(monkeypatch, arm):
    from app.pipeline.render_geometry import NormalizedBox, ProtectedRegion
    from tests.tasks.test_intro_scene_worker import _title_rows

    title = EN
    user_id, thread_id, item_id, item = _seed(title)
    tap = fit.PLAIN if arm == "just_the_title" else 0
    chat = _run(_chat(monkeypatch, user_id, thread_id, item, title, pick_key=tap))
    if arm == "face_fills_the_take":
        # A look with a tile is drawn there whatever is behind it (KRI-1912's own tests).
        chat["strategy"] = without_tile(chat["strategy"])
    plan, candidates = _dispatch(item_id, thread_id, chat["strategy"])
    faces = (
        (ProtectedRegion(0.0, 1e6, NormalizedBox(0.01, 0.01, 0.99, 0.99), kind="face"),)
        if arm == "face_fills_the_take"
        else ()
    )
    job = _rendered(monkeypatch, plan, candidates, faces)
    reply = _reply(monkeypatch, job)
    if arm == "face_fills_the_take":
        assert len(_title_rows(job)) == 1, "today's title is kept"
        assert UNFIT in reply
    else:
        assert UNFIT not in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("title_source", ["selected", "literal"])
@pytest.mark.parametrize(
    "seed,choice",
    [(3, 1), (0, 0), (12, 1), (0, 1), (1, 0), (0, fit.PLAIN)],
)
async def test_intro_look_selection_preserves_title_in_runtime(
    monkeypatch, title_source, seed, choice
):
    from app.services.client_protocol import bind_sending_build, unbind_sending_build
    from tests._prod_profile import PROD_VERIFIED_FEATURES
    from tests.kria.test_kri945_global_text_journey import Chat, _wire

    for key, value in {
        "kria_runtime_v2_enabled": True,
        "main_creator_agent_enabled": True,
        "kria_creative_brief_enabled": True,
        "kria_brief_binding_enabled": True,
        "kria_approval_readiness_enabled": True,
        "kria_clip_understanding_enabled": False,
        "kria_opening_title_options_enabled": False,
        "phone_render_verified_features": [*PROD_VERIFIED_FEATURES, "textDesigns"],
        "clip_intents_enabled": False,
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(fit, "look_seed", lambda *_: f"seed-{seed}")
    user_id, thread_id, _, _ = _seed(EN)
    chat = Chat(user_id, thread_id, _wire(monkeypatch))
    proposed = {
        "action": {
            "kind": "propose_strategy",
            "strategy": {**_draft(EN), "target_duration_s": 12.0},
            "summary": "A talking edit with the selected title.",
        },
        "brief_updates": [],
    }
    first = {
        "action": {
            "kind": "ask_user",
            "question": f"Use {EN}?",
            "reason_code": "title",
        },
        "creative_decision": {
            "target": "opening_title",
            "status": "candidate",
            "proposed_text": EN,
        },
        "brief_updates": [
            {"kind": "text", "scope": "title", "description": "add an opening title"}
        ],
    }
    token = bind_sending_build(INTRO_STYLES_PROTOCOL)
    try:
        if title_source == "selected":
            await chat.send("Make a talking video with an opening title", {"main_creator": first})
            assert chat.replies[-1].payload["choice_question"]["candidate"] == EN
            await chat.send("Use this title", {"main_creator": proposed}, option="approve")
        else:
            literal = {
                **proposed,
                "brief_updates": [
                    {
                        "kind": "text",
                        "scope": "title",
                        "literal": EN,
                        "description": "add an opening title",
                    }
                ],
            }
            await chat.send(
                f'Make a talking video with the title "{EN}"', {"main_creator": literal}
            )
        question = chat.replies[-1].payload.get("choice_question")
        assert question, chat.replies[-1].content
        assert question["kind"] == CONFLICT_INTRO_LOOK
        # The visible options can differ with the renderer's font metrics. Tap what Kria offered.
        options = question["options"]
        if choice == fit.PLAIN:
            selected = options[-1]
            assert selected["key"] == fit.PLAIN
        else:
            visible_looks = [option for option in options if option["key"] != fit.PLAIN]
            assert len(visible_looks) >= 2
            selected = visible_looks[choice]
        echo = {
            **proposed,
            "brief_updates": [
                {
                    "kind": "text",
                    "scope": "title",
                    "description": "Style the approved opening title",
                }
            ],
        }
        await chat.send(selected["label"], {"main_creator": echo}, option=selected["key"])
        assert chat.strategy["opening_title"] == EN
        title_requirements = [r for r in chat.brief().live() if r.scope == "title"]
        assert [r.literal for r in title_requirements] == [EN]
        assert chat.readiness()["ready"], chat.readiness()
        answer = intro_look_answer(
            chat.strategy, title=EN, seed=fit.look_seed(thread_id, user_id, EN)
        )
        assert answer and answer[0] == selected["key"]
    finally:
        unbind_sending_build(token)


def _saved_talking_edit(monkeypatch, *, needs_title: bool, native: bool) -> SimpleNamespace:
    """A ready portrait Talking edit (no title when ``needs_title``) and the chat that edits it.
    ``native``: the phone sends its editor state, and the offered looks are pinned."""
    from app.cli import intro_styles_fixtures as fx
    from app.kria.brief import BriefUpdate
    from app.models import CreatorAgentSession
    from app.pipeline import intro_styles
    from tests.kria.test_kri945_global_text_journey import Chat, _wire

    for key, value in fx.flag_overrides().items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    monkeypatch.setattr(settings, "main_creator_agent_enabled", True)
    monkeypatch.setattr("app.tasks.kria_runtime.extract_kria_brief.apply_async", lambda **_: None)
    if native:
        monkeypatch.setattr(settings, "kria_editor_state_turns_enabled", True)
        # Stable fitted options, independently of the scratch database's job UUID.
        monkeypatch.setattr(intro_styles, "offer_seed", lambda *_: "d455ec0061b2731a")
    user_id, thread_id, item_id, _ = _seed(EN)
    monkeypatch.setattr(settings, "intro_scene_user_ids", [str(user_id)])
    monkeypatch.setattr(
        planner, "run_copilot_turn", AsyncMock(side_effect=AssertionError("unexpected model path"))
    )
    ready, variant_id, _rows = fx.BUILDERS["talking"](EN)
    before = copy.deepcopy(ready.assembly_plan)
    variant = before["variants"][0]
    variant["render_status"] = "ready"
    if needs_title:
        variant["text_elements"] = []
        monkeypatch.setattr(settings, "kria_creative_brief_enabled", True)
        monkeypatch.setattr(settings, "kria_brief_binding_enabled", True)
        monkeypatch.setattr(settings, "kria_opening_title_options_enabled", False)
        monkeypatch.setattr(settings, "kria_clip_understanding_enabled", False)
        monkeypatch.setattr(settings, "clip_intents_enabled", False)
        monkeypatch.setattr(
            planner,
            "_call_brief_extractor",
            AsyncMock(
                return_value=SimpleNamespace(
                    brief_updates=[
                        BriefUpdate(kind="text", scope="title", description="add title")
                    ],
                    request_scope="edit",
                    clarification=None,
                )
            ),
        )
    with sync_session() as db:
        thread = db.get(CreationThread, thread_id)
        item = db.get(PlanItem, item_id)
        session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
        db.add(
            Job(
                id=ready.id,
                user_id=user_id,
                status="variants_ready",
                mode="generative",
                raw_storage_path="",
                content_plan_item_id=item_id,
                content_plan_ownership_epoch=0,
                assembly_plan=before,
                all_candidates={},
            )
        )
        db.flush()
        item.current_job_id = ready.id
        thread.active_job_id = ready.id
        session.target_job_id = ready.id
        session.target_variant_id = variant_id
        session.target_generation_id = variant["render_generation_id"]
        db.commit()
    return SimpleNamespace(
        user_id=user_id,
        thread_id=thread_id,
        item_id=item_id,
        ready=ready,
        before=before,
        variant=variant,
        chat=Chat(user_id, thread_id, _wire(monkeypatch)),
    )


def _head_draft(thread_id):
    from sqlalchemy import select

    from app.models import CreatorEditDraft

    with sync_session() as db:
        return db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.thread_id == thread_id, CreatorEditDraft.is_head.is_(True)
            )
        )


def _swift_json(value):
    """``value`` after the phone decodes it as `JSONValue` and encodes it with `JSONEncoder`
    (`Core/Services.swift`): every number is a Double, written without a fraction when whole."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else float(value)
    if isinstance(value, dict):
        return {key: _swift_json(item) for key, item in value.items()}
    return [_swift_json(item) for item in value]


def _ios_editor_state(thread_id, base_generation: str) -> dict:
    """The `EditorStateRequest` build 2172 sends with a turn: `exportEditorStateSyncingDraft` first
    stages the chat's head draft (KRI-529), then a changed text lane is each row as
    `NativeEditorDocument.encodeText` writes it (the decoded row, with ``role`` null when it has
    none) and a clean editor sends no lane (`EditorCommitRequest.encode`)."""
    lanes: dict = {"remove_music": False, "editor_state_version": 2}
    state: dict = {"version": 1, "client_state_id": str(uuid.uuid4()).upper(), "lanes": lanes}
    head = _head_draft(thread_id)
    if head is not None:
        state["draft_revision"] = head.draft_revision
        payload = head.snapshot_json["editor_payload"]
        rows = (payload.get("sections") or {}).get("text_elements", payload.get("text_elements"))
        if rows is not None:
            lanes["text_elements"] = [
                _swift_json(
                    {**row, "role": row["role"] if isinstance(row.get("role"), str) else None}
                )
                for row in rows
            ]
    lanes["base_generation"] = state["base_generation"] = base_generation
    return state


def _outcome_of(turn_id) -> tuple[str, str] | None:
    from app.kria.turn_outcome import read_outcome
    from app.models import CreatorAgentTurn

    with sync_session() as db:
        return read_outcome((db.get(CreatorAgentTurn, turn_id).plan_json or {}).get("diagnostics"))


@pytest.mark.asyncio
@pytest.mark.parametrize("pick_key", ["grotesk_pen", "none"])
@pytest.mark.parametrize("editor_open", [False, True], ids=["no-editor-state", "ios-editor-state"])
async def test_approved_wording_asks_the_look_before_the_title_is_added(
    monkeypatch, editor_open, pick_key
):
    """KRI-1734: approving generated wording on a saved Talking edit asks for the look and stages
    nothing; her tap adds the title in that look, or "Just the title" adds it plain, in one draft.
    A later restyle through the phone's own editor state (whole numbers written as integers)
    applies too."""
    from app.pipeline import intro_styles
    from app.pipeline.canvas import PORTRAIT
    from app.routes.generative_jobs import variant_render_baseline
    from app.services.client_protocol import bind_sending_build, unbind_sending_build

    saved = _saved_talking_edit(monkeypatch, needs_title=True, native=True)
    chat = saved.chat
    generation = variant_render_baseline(saved.variant)

    def state():
        return _ios_editor_state(saved.thread_id, generation) if editor_open else None

    def staged_title():
        head = _head_draft(saved.thread_id)
        assert head is not None and head.snapshot_json["kind"] == "editor"
        return intro_styles.read_title_rows(
            head.snapshot_json["editor_payload"]["text_elements"], "talking"
        )

    token = bind_sending_build(INTRO_STYLES_PROTOCOL)
    try:
        first = await chat.send("Add an opening title", {}, editor_state=state())
        assert first.payload["choice_question"]["kind"] == "creative_copy_authorship"
        candidate = await chat.send(
            "Generate one",
            {
                "main_creator": {
                    "action": {
                        "kind": "ask_user",
                        "question": "Use this title?",
                        "reason_code": "title",
                    },
                    "creative_decision": {
                        "target": "opening_title",
                        "status": "candidate",
                        "proposed_text": EN,
                        "source_evidence": "Generate one",
                    },
                }
            },
            editor_state=state(),
        )
        assert candidate.payload["choice_question"]["candidate"] == EN

        asked = await chat.send("Use this wording", {}, option="approve", editor_state=state())
        question = asked.payload.get("choice_question") or {}
        assert question.get("conflict") == "saved_editor_intro", asked.content
        assert asked.event_type == "assistant_response", "the title waits for her look"
        assert _head_draft(saved.thread_id) is None
        options = {option["key"]: option for option in question["options"]}
        assert options["grotesk_pen"]["label"] == "Bold + marker"
        assert question["options"][-1]["key"] == "none"
        assert options["none"]["label"] == "Just the title"

        picked = options[pick_key]
        tapped = await chat.send(picked["label"], {}, option=pick_key, editor_state=state())
        assert tapped.event_type == "draft_applied", (
            tapped.content,
            _outcome_of(chat.turn_ids[-1]),
        )
        title = staged_title()
        assert title.words == EN
        assert title.intro_key == (None if pick_key == "none" else pick_key)
        assert title.is_intro_stack is (pick_key != "none")
        time_s, layers, fonts = intro_styles.preview_layers(list(title.rows), canvas=PORTRAIT)
        assert (time_s, layers, fonts) == (
            picked["preview"]["time_s"],
            picked["preview"]["text_layers"],
            picked["preview"]["fonts"],
        )

        offer = await chat.send("Try intro styles", {}, editor_state=state())
        restyle = offer.payload["choice_question"]
        assert restyle["conflict"] == "saved_editor_intro", offer.content
        other = next(o for o in restyle["options"] if o["key"] not in {pick_key, "none"})
        restyled = await chat.send(other["label"], {}, option=other["key"], editor_state=state())
        assert restyled.event_type == "draft_applied", (
            restyled.content,
            _outcome_of(chat.turn_ids[-1]),
        )
        title = staged_title()
        assert title.words == EN and title.intro_key == other["key"]
        with sync_session() as db:
            assert db.get(Job, saved.ready.id).assembly_plan == saved.before
            assert db.get(PlanItem, saved.item_id).current_job_id == saved.ready.id
    finally:
        unbind_sending_build(token)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "needs_title,native_state",
    [
        (False, None),
        (True, None),
        (True, "roundtrip"),
        (True, "changed_words"),
        (True, "changed_position"),
        (True, "changed_size"),
    ],
    ids=[
        "existing-title",
        "new-title",
        "native-roundtrip",
        "native-changed-words",
        "native-changed-position",
        "native-changed-size",
    ],
)
async def test_existing_portrait_talking_chat_picks_stage_exact_preview_rows_twice(
    monkeypatch, needs_title, native_state
):
    from sqlalchemy import select

    from app.models import (
        CreationThreadEvent,
        CreatorAgentApproval,
        CreatorEditDraft,
    )
    from app.pipeline import intro_styles
    from app.pipeline.canvas import PORTRAIT
    from app.services.client_protocol import bind_sending_build, unbind_sending_build

    saved = _saved_talking_edit(monkeypatch, needs_title=needs_title, native=bool(native_state))
    thread_id, item_id, ready = saved.thread_id, saved.item_id, saved.ready
    before, variant, chat = saved.before, saved.variant, saved.chat
    token = bind_sending_build(INTRO_STYLES_PROTOCOL)
    choices = []
    capture_path = (
        os.environ.get("KRI1660_SAVED_INTRO_FIXTURE_OUT")
        if needs_title and native_state is None
        else None
    )
    capture = {"variant": variant, "drafts": []}

    def capture_head(draft, style):
        if capture_path:
            capture["drafts"].append(
                {
                    "snapshot": {
                        key: copy.deepcopy(draft.snapshot_json[key])
                        for key in ("kind", "edit_format", "editor_payload")
                    },
                    "style": style,
                }
            )

    try:
        offer = None
        if needs_title:
            first = await chat.send("Add a title", {})
            assert first.payload["choice_question"]["kind"] == "creative_copy_authorship"
            candidate = await chat.send(
                "Generate one",
                {
                    "main_creator": {
                        "action": {
                            "kind": "ask_user",
                            "question": "Use this title?",
                            "reason_code": "title",
                        },
                        "creative_decision": {
                            "target": "opening_title",
                            "status": "candidate",
                            "proposed_text": EN,
                            "source_evidence": "Generate one",
                        },
                    }
                },
            )
            assert candidate.payload["choice_question"]["candidate"] == EN
            assert candidate.payload["choice_question"].get("editor_title_request"), (
                first.payload,
                candidate.payload,
            )
            offer = await chat.send("Use this wording", {}, option="approve")
            assert offer.event_type == "assistant_response", "her look is asked before the title"
        for index in range(2):
            if offer is None:
                offer = await chat.send("Try intro styles", {})
            question = (offer.payload or {}).get("choice_question")
            assert question and question["conflict"] == "saved_editor_intro", offer.content
            option = next(
                row for row in question["options"] if row["key"] not in {*choices, "none"}
            )
            state = None
            if native_state:
                if index == 0:
                    option = next(
                        row for row in question["options"] if row["key"] == "serif_italic"
                    )
                    assert option["label"] == "Serif + italic"
                state = json.loads(
                    (
                        Path(__file__).parents[1] / "fixtures/kri1660_native_title_state.json"
                    ).read_text()
                )
                with sync_session() as db:
                    prior = db.scalar(
                        select(CreatorEditDraft).where(
                            CreatorEditDraft.thread_id == thread_id,
                            CreatorEditDraft.is_head.is_(True),
                        )
                    )
                    if prior is None:
                        # Her look is asked before the title is added (KRI-1734): the phone's
                        # editor holds no chat draft and sends no text lane.
                        del state["draft_revision"]
                        del state["lanes"]["text_elements"]
                    else:
                        state["draft_revision"] = prior.draft_revision
                        persisted = prior.snapshot_json["editor_payload"]["text_elements"]
                        # Use the actual saved rows, not the captured device's font
                        # metrics (the fitted size varies between Mac and Linux).
                        # Model only the integral numeric spelling observed in Swift.
                        state["lanes"]["text_elements"] = json.loads(
                            json.dumps(persisted),
                            parse_float=lambda raw: (
                                int(float(raw)) if float(raw).is_integer() else float(raw)
                            ),
                        )
                        if index:
                            state["client_state_id"] = "synthetic-native-title-state-next"
                        assert persisted == state["lanes"]["text_elements"]
                        assert json.dumps(persisted, sort_keys=True) != json.dumps(
                            state["lanes"]["text_elements"], sort_keys=True
                        )
            if state is not None and "text_elements" in state["lanes"]:
                if native_state == "changed_words":
                    state["lanes"]["text_elements"][0]["text"] = "Different words"
                elif native_state == "changed_position":
                    state["lanes"]["text_elements"][0]["y_frac"] += 0.1
                elif native_state == "changed_size":
                    state["lanes"]["text_elements"][0]["size_px"] += 1
            choices.append(option["key"])
            replied = await chat.send(option["label"], {}, option=option["key"], editor_state=state)
            if index and native_state in {"changed_words", "changed_position", "changed_size"}:
                assert replied.content == "I couldn't apply that edit, so your video is unchanged."
                assert _outcome_of(chat.turn_ids[-1]) == ("recovery", "editor_intro_stale_pin")
                assert not chat.planned.plan.intents
                with sync_session() as db:
                    head = db.scalar(
                        select(CreatorEditDraft).where(
                            CreatorEditDraft.thread_id == thread_id,
                            CreatorEditDraft.is_head.is_(True),
                        )
                    )
                    assert head is not None and head.draft_revision == state["draft_revision"]
                    assert db.get(Job, ready.id).assembly_plan == before
                return
            assert [intent.tool_name for intent in chat.planned.plan.intents] == [
                "draft.apply_editor_ops"
            ], replied.content
            with sync_session() as db:
                draft = db.scalar(
                    select(CreatorEditDraft).where(
                        CreatorEditDraft.thread_id == thread_id, CreatorEditDraft.is_head.is_(True)
                    )
                )
                assert draft is not None
                assert draft.snapshot_json["kind"] == "editor"
                payload = draft.snapshot_json["editor_payload"]
                rows = payload["text_elements"]
                capture_head(draft, option["key"])
                assert payload.get("timeline_slots") is None and payload.get("mix") is None
                assert db.get(Job, ready.id).assembly_plan == before
                assert db.get(PlanItem, item_id).current_job_id == ready.id
                assert (
                    db.scalar(
                        select(CreatorAgentApproval.id).where(
                            CreatorAgentApproval.turn_id.in_(chat.turn_ids)
                        )
                    )
                    is None
                )
            title = intro_styles.read_title_rows(rows, "talking")
            assert title.words == EN and title.intro_key == option["key"]
            time_s, layers, fonts = intro_styles.preview_layers(rows, canvas=PORTRAIT)
            assert time_s == option["preview"]["time_s"]
            assert (
                layers == option["preview"]["text_layers"] and fonts == option["preview"]["fonts"]
            )
            offer = None
        if capture_path:
            Path(capture_path).write_text(json.dumps(capture, ensure_ascii=False, indent=2) + "\n")
        stale = await chat.send("Try intro styles", {})
        card = stale.payload["choice_question"]
        stale_option = card["options"][0]
        with sync_session() as db:
            job = db.get(Job, ready.id)
            updated = copy.deepcopy(job.assembly_plan)
            updated_variant = updated["variants"][0]
            updated_variant["render_generation_id"] = uuid.uuid4().hex
            job.assembly_plan = updated
            db.commit()
        reply = await chat.send(stale_option["label"], {}, option=stale_option["key"])
        assert "unchanged" in reply.content
        # A newer render leaves the saved title off the card's pin; a title chat staged is gone
        # with its now-stale draft.
        assert _outcome_of(chat.turn_ids[-1]) == (
            "recovery",
            "editor_intro_title_rows_invalid" if needs_title else "editor_intro_stale_pin",
        )
        assert not chat.planned.plan.intents
        with sync_session() as db:
            assert db.get(Job, ready.id).assembly_plan == updated
            assert not list(
                db.scalars(
                    select(CreationThreadEvent.event_type).where(
                        CreationThreadEvent.thread_id == thread_id,
                        CreationThreadEvent.event_type.in_({"approval_requested", "render_queued"}),
                    )
                )
            )
    finally:
        unbind_sending_build(token)
