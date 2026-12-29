"""KRI-1660 on every phone route with an opening title: her tap draws the first render's intro.

Emir's ruling: the intro-look ask and its pin work wherever the phone draws an opening title, not
only on Talking. Each link is the real code: the planner's choice gate asks and records her tap
(its DB reads stubbed as in the Talking test), approval freezes the answers (`BriefBinding`), the
real dispatch (`dispatch_item_render_for` on real PostgreSQL, the real job factory and stamps)
pins the look, and the route's real phone writer draws it. The one seam, as on Talking: the
writer runs on its harness's job carrying the dispatched job's pins, because it reads footage and
a recording this test does not have.

Ways this could go wrong, written before the code, and the guard for each:

Every route:
R1 the ask reads one title and the stamp or the answer another (a montage title can come from the
   brief): one `look_target` for the question, the answer and the stamp, her words as the route
   draws them (spaces collapsed, never cut); the writer draws her look only on the title it was
   picked for (the stamp's seed).
R3 the variant's legibility receipt describes the plain title the look replaced: it names the
   look's lines, measured on her frames.
R2 the tile is not what the render draws: the question's previews are version 2 on every option.

Narrated (a recorded voiceover; `phone_narrated_plan`):
N1 her pick never reaches the render, or reaches only the recipe or only the editor's rows: the
   pair's faces on the variant's title rows AND on the recipe's ``title-`` layers, EN and TR.
N2 the captions sit on the stack (they keep off the plain title's box only): every caption layer
   in the title's window stays clear of every look line.
N3 "Just the title", unanswered, an older title's answer: no stamp, and the whole variant entry
   and the pinned recipe equal the kill-switch control's.
N4 asked where the writer would not draw it (a title entrance, a typed hold): not asked.
N5 a look that fits nowhere on her footage: the plain title, and the finished render says so.

Lip-sync song montage (its own planner, then the same guided writer, the same call site):
L1 her pick never reaches the lip-sync render, or the song planner's typography drops it: the
   pair's faces on the title rows, EN and TR.
L2 "Just the title": the variant and the recipe equal the control's.
L3 a montage to her song (the unified planner on her song) is asked and drawn like a montage.

Montage (the unified planner, then the guided writer):
M1 her pick never reaches the render: the pair's faces on the variant's ``guided-title`` rows, the
   recipe draws those rows, EN and TR.
M2 the text pass restyles the stack, or the face placement moves line 1 alone: the look is put in
   after both passes, so the rows persisted are the look's.
M3 the render contract's repair finds line 1 short of her title and puts the plain title back
   (two titles on screen): one title family in the variant and the recipe, her words once.
M4 the stack lands on her labels or captions, or on her face: placed clear of the plan's other
   rows in the title's window and of the sampled faces; a face that leaves no room keeps the
   plain title, and the finished render says so.
M5 "Just the title", unanswered, an older title: the variant and the recipe equal the control's.
M6 asked where the planner draws its own title look (an entrance): not asked.
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from contextlib import ExitStack
from dataclasses import replace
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
from app.models import CreationThread, PlanItem
from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_scene as scene_mod
from app.pipeline import intro_scene_pick as pick
from app.services.choice_questions import CONFLICT_INTRO_LOOK, CONTENT_KEY, tag_event
from app.services.client_protocol import INTRO_STYLES_PROTOCOL, LANDSCAPE_INTRO_PREVIEW_PROTOCOL
from app.services.creator_render_contract import CONTRACT_FIELD
from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD
from app.tasks import generative_build as gb
from app.tasks.content_plan_build import dispatch_item_render_for
from tests.kria.test_kri1660_intro_look_e2e_postgres import without_tile
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project
from tests.tasks.test_unified_montage_dispatch import harness  # noqa: F401 - pytest fixture
from tests.tasks.test_user_song_montage_job import harness as _song_harness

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
UNFIT = "Your intro look didn't fit this take, so I kept a plain title."


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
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
        "phone_narrated_rendering_enabled": True,
        "phone_narration_rendering_enabled": True,
        "narrated_title_legibility_enabled": True,
        "speech_cleanup_mode": "opt_in",
        "guided_edit_capability_enabled": True,
        "kria_runtime_v2_phone_enabled": True,
        "kria_runtime_v2_phone_user_ids": [],
        "kria_plan_authority_enabled": True,
        "phone_render_verified_features": [
            *settings.phone_render_verified_features,
            "textDesigns",
            "narrationAudio",
            "musicBed",
            "audioMix",
        ],
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(settings, "narrated_archetype_enabled", True, raising=False)


# -- the routes ------------------------------------------------------------------------------


ROUTES = {
    "narrated": {
        "edit_format": "narrated_ready",
        "audio_strategy": "voiceover",
        "request": "Make a voiceover video from my clips",
        "media": "analysis-proxy-ios-walk.mp4",
    },
    "montage": {
        "edit_format": "montage",
        "audio_strategy": "licensed_music",
        "request": "Make a montage from my day",
        "media": "analysis-proxy-ios-day.mp4",
    },
    "lipsync": {
        "edit_format": "montage",
        "audio_strategy": "user_song",
        "song_sync": "lipsync",
        "request": "Make a lip-sync video to my song",
        "media": "analysis-proxy-ios-sing.mp4",
    },
    # Her song under a montage: the unified planner, so the montage route.
    "song": {
        "edit_format": "montage",
        "audio_strategy": "user_song",
        "song_sync": "background",
        "request": "Make a montage to my song",
        "media": "analysis-proxy-ios-dance.mp4",
    },
}


def _draft(route: str, title: str, **extra: object) -> dict:
    shape = ROUTES[route]
    return CreativeStrategy(
        direction="native",
        edit_format=shape["edit_format"],
        audio_strategy=shape["audio_strategy"],
        pacing="balanced",
        rationale="Her clips with her voice.",
        opening_title=title,
        selected_media_ids=[shape["media"]],
        **({"song_sync": shape["song_sync"]} if "song_sync" in shape else {}),
        **extra,
    ).model_dump(mode="json", exclude_none=True)


# -- the chat ----------------------------------------------------------------------------------


def _said(words: str) -> tuple[str, dict]:
    return tag_event("user", {}, "user_message", words)


async def _gate(
    monkeypatch,
    route,
    user_id,
    thread_id,
    item,
    title,
    events,
    brief=None,
    *,
    db=None,
    item_id=None,
    chat=None,
    **extra,
):
    monkeypatch.setattr(
        planner, "load_latest_brief", AsyncMock(return_value=brief or CreativeBrief(version=1))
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
            strategy=CreativeStrategy(**_draft(route, title, **extra)),
            summary="A video.",
        ),
    )
    planned = PlannedKriaTurn(
        plan=plan,
        manifest_hash="a" * 64,
        context_hash="b" * 64,
        client_protocol=LANDSCAPE_INTRO_PREVIEW_PROTOCOL,
    )
    planned = replace(planned, media_snapshot=snapshot_media(item))
    with reply_language_for(chat or LANGUAGE.get(title)):
        return await planner._gate_unresolved_choices(
            db or SimpleNamespace(),
            planned,
            thread_id=thread_id,
            creator_id=user_id,
            item_id=item_id,
        )


async def _chat(
    monkeypatch, route, user_id, thread_id, item, title, pick_key, brief=None, **extra
) -> dict:
    """Ask, then tap ``pick_key`` (``fit.PLAIN``, or the index of a look; ``None`` taps
    nothing): the strategy the draft carries after, validated as the draft validates it."""

    request = ROUTES[route]["request"]
    args = (monkeypatch, route, user_id, thread_id, item, title)
    first = await _gate(*args, [_said(request)], brief, **extra)
    question = first.plan.choice_question
    if pick_key is None or question is None or question.get("kind") != CONFLICT_INTRO_LOOK:
        events = [_said(request), _said("just make it")]
        if question is not None:
            events.insert(1, ("assistant", {"choice_question": question, CONTENT_KEY: "?"}))
    else:
        looks = [o for o in question["options"] if o["key"] != fit.PLAIN]
        [plain] = [o for o in question["options"] if o["key"] == fit.PLAIN]
        chosen = plain if pick_key == fit.PLAIN else looks[pick_key]
        events = [
            _said(request),
            ("assistant", {"choice_question": question, CONTENT_KEY: "Which look?"}),
            tag_event(
                "user",
                {
                    "choice_selection": {
                        "question_id": question["question_id"],
                        "option_key": chosen["key"],
                    }
                },
                "user_message",
                chosen["label"],
            ),
        ]
    result = await _gate(*args, events, brief, **extra)
    assert result.plan.mode == "act", result.plan.response
    strategy = CreativeStrategy.model_validate(result.plan.intents[0].arguments["strategy"])
    return {"asked": question, "strategy": strategy.model_dump(mode="json", exclude_none=True)}


def _run(coro):
    return asyncio.run(coro)


# -- approval and dispatch ---------------------------------------------------------------------


def _seed(route: str, orientation="portrait"):
    shape = ROUTES[route]
    user_id, thread_id, _session = _seed_runtime_project()
    with sync_session() as db:
        thread_item = db.get(CreationThread, thread_id).active_plan_item_id
        item = db.get(PlanItem, thread_item)
        path = f"users/{user_id}/raw/{shape['media']}"
        item.edit_format = shape["edit_format"]
        item.item_status = "ready"
        item.clip_gcs_paths = [path]
        item.clip_assignments = [
            {
                "media_id": shape["media"],
                "manifest_identity": shape["media"],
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
                            "width": 1920 if orientation == "landscape" else 1080,
                            "height": 1080 if orientation == "landscape" else 1920,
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
        if shape["audio_strategy"] == "user_song":
            item.song_gcs_path = f"users/{user_id}/creation-threads/{thread_id}/song.m4a"
            item.song_generation = 7
            item.song_duration_s = 120.0
            item.audio_mode = "song"
        if shape["audio_strategy"] == "voiceover":
            item.voiceover_gcs_path = f"voiceover-uploads/direct/{user_id}/{thread_item}/v.m4a"
            item.voiceover_generation = "9"
            item.voiceover_duration_s = 12.0
            item.audio_mode = "voiceover"
        db.commit()
        snapshot = SimpleNamespace(
            **{
                key: copy.deepcopy(getattr(item, key))
                for key in (
                    "id",
                    "clip_gcs_paths",
                    "clip_assignments",
                    "voiceover_gcs_path",
                    "voiceover_generation",
                    "voiceover_duration_s",
                    "song_gcs_path",
                    "song_generation",
                    "song_duration_s",
                    "song_analysis",
                    "song_alignment",
                )
            }
        )
    return user_id, thread_id, thread_item, snapshot


def _dispatch(
    route: str,
    item_id,
    thread_id,
    strategy: dict,
    *,
    protocol=INTRO_STYLES_PROTOCOL,
    orientation=None,
    brief=None,
):
    request = ROUTES[route]["request"]
    answers = strategy.get("choice_answers") or []
    with sync_session() as db:
        media = snapshot_media(db.get(PlanItem, item_id))
    binding = BriefBinding.create(
        thread_id,
        brief or CreativeBrief(version=1),
        latest_message=request,
        full_creator_request=request,
        media_snapshot=media,
        choice_answers=answers,
    ).model_dump(mode="json")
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
            creator_render_shape={"output_orientation": orientation, "landscape_fit": "fill"}
            if orientation
            else None,
        )
    assert result.outcome == "dispatched", result
    with sync_session() as db:
        from app.models import Job

        job = db.get(Job, uuid.UUID(str(result.job_id)))
        return copy.deepcopy(job.assembly_plan), copy.deepcopy(job.all_candidates), job.user_id


_PINS = (
    PHONE_TEXT_STYLE_FIELD,
    pick.INTRO_SCENE_ASK_FIELD,
    "creator_brief_binding",
    CONTRACT_FIELD,
    "creator_generation_id",
)


# -- the narrated writer -----------------------------------------------------------------------


def _narrated(
    monkeypatch, plan: dict, candidates: dict, owner, faces=(), frames=()
) -> SimpleNamespace:
    """The real narrated writer over the dispatched pins, the take's ``faces`` sampled where
    the phone draws them."""
    from app.services import phone_text_styling as styling
    from tests.tasks.test_phone_subtitled_narrated_dispatch import _setup_narrated, _words

    title = candidates["creator_strategy"]["opening_title"]
    words = title.split()
    spoken = _words(*((word, 0.6 * i, 0.6 * i + 0.5) for i, word in enumerate(words)))
    job, _snapshot, session, _bindings = _setup_narrated(monkeypatch, spoken_words=spoken)
    session.get = lambda *_a, **_k: SimpleNamespace(user_id=owner)
    monkeypatch.setattr(styling, "select_fonts", lambda *_a, **_k: {})
    pins = {key: copy.deepcopy(plan[key]) for key in _PINS if key in plan}
    pins[PHONE_TEXT_STYLE_FIELD] = {
        **pins[PHONE_TEXT_STYLE_FIELD],
        "_environment_sampled": True,
        "_face_boxes": list(faces),
        "_background_frames": [
            {"start_s": 0.0, "end_s": 60.0, "pixels": pixels} for pixels in frames
        ],
    }
    job.assembly_plan = {**job.assembly_plan, **pins}
    job.all_candidates = {
        **job.all_candidates,
        "creator_strategy": copy.deepcopy(candidates["creator_strategy"]),
        "language": LANGUAGE.get(title) or "en",
    }
    gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device", job.error_detail
    return job


def _narrated_title(job) -> tuple[list[dict], list]:
    """Her title as the editor reads it (the variant's rows) and as the phone draws it."""
    from app.services.device_render import device_status

    variant = job.assembly_plan["variants"][0]
    rows = [
        row
        for row in variant.get("narrated_title_text_elements") or []
        if str(row["id"]).startswith("narrated-title")
    ]
    layers = [
        layer
        for layer in device_status(job, "narrated").request.recipe.text_layers
        if layer.id.startswith("title-")
    ]
    return rows, layers


def _compiled(rows: list[dict]) -> list:
    from app.agents._schemas.text_element import TextElement
    from app.kria.recipes import Canvas
    from app.pipeline.phone_narrated_plan import _compile_title_layers

    return _compile_title_layers(
        [TextElement.model_validate(row) for row in rows],
        canvas=Canvas(width=1080, height=1920),
        timeline_duration_s=12.0,
    )


def _drawn(layers: list) -> list:
    return [
        [(run.text, run.font_asset_id, run.font_size) for run in layer.runs] for layer in layers
    ]


def _control(monkeypatch, route: str, title: str):
    """Today's dispatch: the kill switch closes the ask, so nothing is asked or stamped."""
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", 999)
    user_id, thread_id, item_id, item = _seed(route)
    chat = _run(_chat(monkeypatch, route, user_id, thread_id, item, title, pick_key=None))
    assert chat["asked"] is None or chat["asked"].get("kind") != CONFLICT_INTRO_LOOK
    dispatched = _dispatch(route, item_id, thread_id, chat["strategy"])
    assert pick.INTRO_SCENE_ASK_FIELD not in dispatched[0]
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", INTRO_STYLES_PROTOCOL)
    return dispatched


# -- N1, N2: her pick on the narrated render ---------------------------------------------------


@pytest.mark.parametrize("title", [EN, TR], ids=["en", "tr"])
def test_her_tapped_look_opens_the_voiceover_video(monkeypatch, title):
    user_id, thread_id, item_id, item = _seed("narrated")
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, title, pick_key=1))
    assert chat["asked"]["kind"] == CONFLICT_INTRO_LOOK
    picked = [o for o in chat["asked"]["options"] if o["key"] != fit.PLAIN][1]["key"]
    plan, candidates, owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    stamp = plan[pick.INTRO_SCENE_ASK_FIELD]
    assert stamp["source"] == "creator" and stamp["look"] == picked

    job = _narrated(monkeypatch, plan, candidates, owner)
    rows, layers = _narrated_title(job)
    pair = scene_mod.FONT_PAIRS[picked]
    faces = {pair.solid.family, pair.accent.family}
    assert len(rows) >= 2, "the look was drawn, not today's single row"
    assert [row["id"] for row in rows] == [
        "narrated-title",
        *(f"narrated-title-line-{n}" for n in range(2, len(rows) + 1)),
    ]
    assert {row["font_family"] for row in rows} <= faces
    assert " ".join(row["text"] for row in rows) == title
    assert _drawn(layers) == _drawn(_compiled(rows)), "the recipe draws the rows the editor shows"
    if LANGUAGE[title] == "tr":
        assert {row.get("text_language") for row in rows} == {"tr"}
    variant = job.assembly_plan["variants"][0]
    assert variant[pick.INTRO_LOOK_FIT_FIELD]["intro_scene"]["font_pair"] == picked


@pytest.mark.parametrize(
    ("kept", "chat", "drawn"),
    [("tr", "en", "tr"), ("en", "tr", None), ("", "tr", "tr")],
    ids=["turkish-voice", "english-voice", "nothing-kept"],
)
def test_kri1911_the_tile_reads_the_voiceovers_language(monkeypatch, kept, chat, drawn):
    """The narrated render capitalises her title by the voiceover's language; the tile read the
    chat's. With nothing kept for the recording the chat's still stands in."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.models import SpeechCleanupAnalysis

    user_id, thread_id, item_id, item = _seed("narrated")
    if kept:
        with sync_session() as db:
            db.add(
                SpeechCleanupAnalysis(
                    plan_item_id=item.id,
                    source_kind="voiceover",
                    source_media_identity="voice",
                    source_storage_path=item.voiceover_gcs_path,
                    source_generation=item.voiceover_generation,
                    source_policy_fingerprint="f",
                    engine_version="1",
                    detector_version="1",
                    status="no_findings",
                    analysis_payload={"language": kept, "timed_words": []},
                )
            )
            db.commit()
    seen = []
    fitted = fit.fitted_intro_looks

    def spy(title, seed, language, *args, **kwargs):
        seen.append(language)
        return fitted(title, seed, language, *args, **kwargs)

    monkeypatch.setattr(fit, "fitted_intro_looks", spy)

    async def ask():
        engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
        async with AsyncSession(engine) as db:
            return await _gate(
                monkeypatch,
                "narrated",
                user_id,
                thread_id,
                item,
                "Yeni trendi hemen dene",
                [_said(ROUTES["narrated"]["request"])],
                db=db,
                item_id=item.id,
                chat=chat,
            )

    result = _run(ask())
    assert result.plan.choice_question["kind"] == CONFLICT_INTRO_LOOK
    assert set(seen) == {drawn}, "the question and its tiles"


@pytest.mark.parametrize("option", [0, 1, 2, fit.PLAIN])
def test_an_english_chat_about_a_turkish_voiceover_gets_the_tile_s_letters(monkeypatch, option):
    """KRI-1911 with KRI-1912: the tile capitalises by the voiceover ("TRENDİ") and the finished
    video draws those same letters."""
    import sys

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.models import SpeechCleanupAnalysis

    title = "Yeni trendi hemen dene"
    monkeypatch.setitem(LANGUAGE, title, "tr")
    user_id, thread_id, item_id, item = _seed("narrated")
    with sync_session() as db:
        db.add(
            SpeechCleanupAnalysis(
                plan_item_id=item.id,
                source_kind="voiceover",
                source_media_identity="voice",
                source_storage_path=item.voiceover_gcs_path,
                source_generation=item.voiceover_generation,
                source_policy_fingerprint="f",
                engine_version="1",
                detector_version="1",
                status="no_findings",
                analysis_payload={"language": "tr", "timed_words": []},
            )
        )
        db.commit()
    gate = _gate

    async def english_chat(*args, **kwargs):
        engine = create_async_engine(settings.asyncpg_database_url, poolclass=NullPool)
        async with AsyncSession(engine) as db:
            return await gate(*args, db=db, item_id=item.id, chat="en", **kwargs)

    monkeypatch.setattr(sys.modules[__name__], "_gate", english_chat)
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, title, pick_key=option))
    options = chat["asked"]["options"]
    looks = [o for o in options if o["key"] != fit.PLAIN]
    tile = (
        next(o for o in options if o["key"] == fit.PLAIN) if option == fit.PLAIN else looks[option]
    )
    letters = [run["text"] for layer in tile["preview"]["text_layers"] for run in layer["runs"]]
    plan, candidates, owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    _rows, layers = _narrated_title(_narrated(monkeypatch, plan, candidates, owner))
    print("LETTERS", tile["key"], letters)
    assert [run.text for layer in layers for run in layer.runs] == letters


def test_the_captions_keep_off_every_line_of_her_look(monkeypatch):
    """Her face fills the lower half and her captions keep their default low, centred spot over
    it, while her look is placed up top. Each look line's drawn ink is clear of each caption's by
    the placement's own bound (`_MAX_COVERAGE` either way round)."""
    from app.pipeline import phone_subtitled_title as title_mod
    from app.pipeline.canvas import PORTRAIT
    from app.pipeline.phone_title_look import _MAX_COVERAGE, _ink_insets
    from app.pipeline.render_geometry import NormalizedBox
    from app.services import phone_text_styling as styling

    user_id, thread_id, item_id, item = _seed("narrated")
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, EN, pick_key=0))
    plan, candidates, owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    drawn: list = []
    remember = styling.remember_caption_bounds

    def kept(layers, *, canvas):
        remember(layers, canvas=canvas)
        drawn[:] = (styling._POLICY.get() or {}).get("_caption_boxes") or []

    monkeypatch.setattr(styling, "remember_caption_bounds", kept)
    face = {"box": (0.0, 0.5, 1.0, 0.98), "start_s": 0.0, "end_s": 60.0, "kind": "face"}
    job = _narrated(monkeypatch, plan, candidates, owner, [face])
    rows, _layers = _narrated_title(job)
    assert len(rows) >= 2
    end = max(float(row["end_s"]) for row in rows)
    captions = [NormalizedBox(*c["box"]) for c in drawn if float(c["start_s"]) < end]
    assert captions and all(c.top >= 0.5 for c in captions), "the captions left their low spot"
    for row in rows:
        box = title_mod._measure_title_box(row, canvas=PORTRAIT)
        above, below = _ink_insets(row, PORTRAIT)
        line = NormalizedBox(box.left, box.top + above, box.right, box.bottom - below)
        for caption in captions:
            assert max(line.coverage_by(caption), caption.coverage_by(line)) <= _MAX_COVERAGE


# -- N3: every other answer is today's video ---------------------------------------------------


def _video(job, variant_id: str = "narrated") -> tuple[dict, dict]:
    """The variant entry and the pinned recipe, less the dispatch's own generation id."""
    from app.services.device_render import device_status

    variant = copy.deepcopy(job.assembly_plan["variants"][0])
    del variant["render_generation_id"]
    return variant, device_status(job, variant_id).request.recipe.model_dump(mode="json")


@pytest.mark.parametrize("arm", ["just_the_title_without_a_tile", "unanswered", "older_title"])
def test_every_other_answer_is_today_s_voiceover_video(monkeypatch, arm):
    user_id, thread_id, item_id, item = _seed("narrated")
    args = (monkeypatch, "narrated", user_id, thread_id, item)
    if arm == "just_the_title_without_a_tile":
        chat = _run(_chat(*args, EN, pick_key=fit.PLAIN))
        chat["strategy"] = without_tile(chat["strategy"])
    elif arm == "unanswered":
        chat = _run(_chat(*args, EN, pick_key=None))
        assert chat["asked"]["kind"] == CONFLICT_INTRO_LOOK
    else:
        chat = _run(_chat(*args, "my morning routine in five steps", pick_key=0))
        chat["strategy"]["opening_title"] = EN
    plan, candidates, owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    assert pick.INTRO_SCENE_ASK_FIELD not in plan
    control_plan, control_candidates, control_owner = _control(monkeypatch, "narrated", EN)
    video = _video(_narrated(monkeypatch, plan, candidates, owner))
    control = _video(_narrated(monkeypatch, control_plan, control_candidates, control_owner))
    assert len(_narrated_title_rows(control[0])) == 1, "today's title is one row"
    assert video == control


def test_a_stamp_she_did_not_pick_leaves_the_voiceover_title_alone(monkeypatch):
    """The seeded and model arms (KRI-1611/1612) stamp without a ``source``; only her own pick
    is drawn off Talking."""
    user_id, thread_id, item_id, item = _seed("narrated")
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, EN, pick_key=0))
    plan, candidates, owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    seeded = {key: value for key, value in plan[pick.INTRO_SCENE_ASK_FIELD].items()}
    del seeded["source"]
    control_plan, control_candidates, control_owner = _control(monkeypatch, "narrated", EN)
    video = _video(
        _narrated(monkeypatch, {**plan, pick.INTRO_SCENE_ASK_FIELD: seeded}, candidates, owner)
    )
    control = _video(_narrated(monkeypatch, control_plan, control_candidates, control_owner))
    assert video == control


def _narrated_title_rows(variant: dict) -> list[dict]:
    return [
        row
        for row in variant.get("narrated_title_text_elements") or []
        if str(row["id"]).startswith("narrated-title")
    ]


# -- N4: not asked where the writer draws its own title look -----------------------------------


@pytest.mark.parametrize("extra", ["title_animation", "opening_title_duration_s"])
def test_a_title_the_writer_animates_or_holds_is_not_asked(monkeypatch, extra):
    from app.schemas.text_style_intent import _TITLE_ANIMATIONS

    value = {"title_animation": _TITLE_ANIMATIONS[0], "opening_title_duration_s": 2.0}[extra]
    user_id, thread_id, _item_id, item = _seed("narrated")
    chat = _run(
        _chat(monkeypatch, "narrated", user_id, thread_id, item, EN, pick_key=0, **{extra: value})
    )
    assert chat["asked"] is None or chat["asked"].get("kind") != CONFLICT_INTRO_LOOK


# -- N5: a look that fits nowhere is said --------------------------------------------------------


def _reply(monkeypatch, job) -> str:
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


@pytest.mark.parametrize("arm", ["face_fills_the_frame", "fits", "just_the_title"])
def test_the_voiceover_video_says_when_her_look_fit_nowhere(monkeypatch, arm):
    user_id, thread_id, item_id, item = _seed("narrated")
    tap = fit.PLAIN if arm == "just_the_title" else 0
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, EN, pick_key=tap))
    if arm == "face_fills_the_frame":
        # A look with a tile is drawn there whatever is behind it (KRI-1912's own tests).
        chat["strategy"] = without_tile(chat["strategy"])
    plan, candidates, owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    faces = (
        [{"box": (0.01, 0.01, 0.99, 0.99), "start_s": 0.0, "end_s": 60.0, "kind": "face"}]
        if arm == "face_fills_the_frame"
        else []
    )
    job = _narrated(monkeypatch, plan, candidates, owner, faces)
    rows = _narrated_title_rows(job.assembly_plan["variants"][0])
    reply = _reply(monkeypatch, job)
    if arm == "face_fills_the_frame":
        assert len(rows) == 1, "today's title is kept"
        assert UNFIT in reply
    else:
        assert (len(rows) >= 2) == (arm == "fits")
        assert UNFIT not in reply


# -- the montage writers -----------------------------------------------------------------------


def _sampled(monkeypatch, faces, frames) -> None:
    """The guided writer's proxy sampler: ``faces`` (canvas space) and one grey frame."""
    from app.pipeline import phone_guided_text_placement as placement
    from app.pipeline import phone_text_background as background
    from app.pipeline.render_geometry import NormalizedBox, ProtectedRegion

    regions = [ProtectedRegion(0.0, 60.0, NormalizedBox(*box), kind="face") for box in faces]
    moment = SimpleNamespace(output_start_s=0.0, output_end_s=60.0, source_crop=None)

    def sampler_for(*_a, observe_frames=None, **_k):
        def sample(*_b):
            if observe_frames is not None:
                observe_frames("proxy.mp4", [(moment, 0.5)])
            return regions, {}

        return sample

    monkeypatch.setattr(placement, "build_phone_face_sampler", sampler_for)
    monkeypatch.setattr(
        background, "sample_background", lambda *_a, **_k: frames[0] if frames else None
    )


def _montage(
    monkeypatch,
    harness,  # noqa: F811
    plan: dict,
    candidates: dict,
    owner,
    faces=(),
    frames=(),
    title=None,
    orientation="portrait",
) -> object:
    """The real unified planner and guided writer over the dispatched pins, ``faces`` (canvas
    space) sampled on her clips."""
    from app.services import phone_text_styling as styling

    job, _snapshot, session, _bindings, _plain = harness()
    session.get = lambda *_a, **_k: SimpleNamespace(user_id=owner)
    _sampled(monkeypatch, faces, frames)
    monkeypatch.setattr(styling, "select_fonts", lambda *_a, **_k: {})
    pins = {key: copy.deepcopy(plan[key]) for key in _PINS if key in plan}
    job.assembly_plan = {**job.assembly_plan, **pins}
    title = title or candidates["creator_strategy"]["opening_title"]
    job.all_candidates["creator_strategy"] = {
        **job.all_candidates["creator_strategy"],
        "opening_title": title,
    }
    job.all_candidates["creator_client_protocol"] = INTRO_STYLES_PROTOCOL
    # Her clip votes portrait, so the app approves the portrait shape (the harness's clips are
    # landscape, which on their own make a landscape montage).
    job.all_candidates["creator_render_shape"] = {
        "output_orientation": orientation,
        "landscape_fit": "fill",
    }
    gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device", job.error_detail
    return job


def _montage_title(job) -> tuple[list[dict], list]:
    from app.pipeline.title_family import title_family_of
    from app.services.device_render import device_status

    variant = job.assembly_plan["variants"][0]
    rows = [row for row in variant["text_elements"] if title_family_of(row["id"])]
    layers = device_status(job, "guided_story").request.recipe.text_layers
    return rows, layers


def _shown(layers: list, at_s: float) -> list[str]:
    return [
        " ".join(run.text for run in layer.runs)
        for layer in layers
        if float(layer.start) <= at_s < float(layer.end)
    ]


@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
@pytest.mark.parametrize("title", [EN, TR], ids=["en", "tr"])
def test_her_tapped_look_opens_the_montage(monkeypatch, harness, title, orientation):  # noqa: F811
    from app.text_fold import fold_text

    user_id, thread_id, item_id, item = _seed("montage", orientation)
    chat = _run(_chat(monkeypatch, "montage", user_id, thread_id, item, title, pick_key=1))
    question = chat["asked"]
    assert question["kind"] == CONFLICT_INTRO_LOOK
    assert question["version"] == 2 and all(o.get("preview") for o in question["options"])
    assert all(
        o["preview"].get("output_orientation", "portrait") == orientation
        for o in question["options"]
    )
    picked = [o for o in question["options"] if o["key"] != fit.PLAIN][1]["key"]
    plan, candidates, owner = _dispatch(
        "montage", item_id, thread_id, chat["strategy"], orientation=orientation
    )
    assert plan[pick.INTRO_SCENE_ASK_FIELD]["look"] == picked

    job = _montage(monkeypatch, harness, plan, candidates, owner, orientation=orientation)
    from app.services.device_render import device_status

    recipe = device_status(job, "guided_story").request.recipe
    assert (recipe.canvas.width, recipe.canvas.height) == (
        (1920, 1080) if orientation == "landscape" else (1080, 1920)
    )
    rows, layers = _montage_title(job)
    pair = scene_mod.FONT_PAIRS[picked]
    assert len(rows) >= 2, "the look was drawn, not today's single row"
    assert [row["id"] for row in rows] == [
        "guided-title",
        *(f"guided-title-line-{n}" for n in range(2, len(rows) + 1)),
    ]
    assert {row["font_family"] for row in rows} <= {pair.solid.family, pair.accent.family}
    assert " ".join(row["text"] for row in rows) == title
    on_screen = " ".join(_shown(layers, max(float(r["start_s"]) for r in rows) + 0.5))
    assert fold_text(on_screen).count(fold_text(rows[-1]["text"])) == 1, "her words once"
    assert fold_text(title.split()[0]) in fold_text(on_screen)
    if LANGUAGE[title] == "tr":
        assert {row.get("text_language") for row in rows} == {"tr"}
    receipt = job.assembly_plan["variants"][0][pick.INTRO_LOOK_FIT_FIELD]
    assert receipt["intro_scene"]["font_pair"] == picked

    import json
    import os
    from pathlib import Path

    if evidence_dir := os.environ.get("KRIA_LANDSCAPE_INTRO_EVIDENCE_DIR"):
        preview = next(o["preview"] for o in question["options"] if o["key"] == picked)
        fonts = {
            asset.id: asset.catalog_id
            for asset in recipe.asset_manifest.assets
            if getattr(asset, "catalog", None) == "font"
        }
        fixture = {
            "title": title,
            "canvas": recipe.canvas.model_dump(),
            "preview": preview,
            "layers": [
                layer.model_dump(mode="json", exclude_none=True)
                for layer in layers
                if fold_text(" ".join(run.text for run in layer.runs))
                in {fold_text(row["text"]) for row in rows}
            ],
            "fonts": fonts,
        }
        output = Path(evidence_dir) / f"{orientation}-{LANGUAGE[title] or 'en'}.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(fixture, indent=2) + "\n")


@pytest.mark.parametrize("arm", ["just_the_title_without_a_tile", "unanswered", "older_title"])
@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
def test_every_other_answer_is_today_s_montage(monkeypatch, harness, arm, orientation):  # noqa: F811
    user_id, thread_id, item_id, item = _seed("montage", orientation)
    args = (monkeypatch, "montage", user_id, thread_id, item)
    if arm == "just_the_title_without_a_tile":
        chat = _run(_chat(*args, EN, pick_key=fit.PLAIN))
        chat["strategy"] = without_tile(chat["strategy"])
    elif arm == "unanswered":
        chat = _run(_chat(*args, EN, pick_key=None))
        assert chat["asked"]["kind"] == CONFLICT_INTRO_LOOK
    else:
        chat = _run(_chat(*args, "my morning routine in five steps", pick_key=0))
        chat["strategy"]["opening_title"] = EN
    plan, candidates, owner = _dispatch(
        "montage", item_id, thread_id, chat["strategy"], orientation=orientation
    )
    assert pick.INTRO_SCENE_ASK_FIELD not in plan
    control_plan, control_candidates, control_owner = _control(monkeypatch, "montage", EN)
    video = _video(
        _montage(monkeypatch, harness, plan, candidates, owner, orientation=orientation),
        "guided_story",
    )
    control = _video(
        _montage(
            monkeypatch,
            harness,
            control_plan,
            control_candidates,
            control_owner,
            orientation=orientation,
        ),
        "guided_story",
    )
    assert [row["id"] for row in control[0]["text_elements"]].count("guided-title") == 1
    assert video == control


@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
def test_a_face_that_fills_her_clips_keeps_the_montage_title_and_says_so(
    monkeypatch,
    harness,  # noqa: F811
    orientation,
):
    user_id, thread_id, item_id, item = _seed("montage", orientation)
    chat = _run(_chat(monkeypatch, "montage", user_id, thread_id, item, EN, pick_key=0))
    plan, candidates, owner = _dispatch(
        "montage",
        item_id,
        thread_id,
        without_tile(chat["strategy"]),
        orientation=orientation,
    )
    job = _montage(
        monkeypatch,
        harness,
        plan,
        candidates,
        owner,
        faces=[(0.01, 0.01, 0.99, 0.99)],
        orientation=orientation,
    )
    rows, _layers = _montage_title(job)
    assert len(rows) == 1, "today's title is kept"
    assert UNFIT in _reply(monkeypatch, job)


@pytest.mark.parametrize("case", ["title_animation", "her_title_entrance"])
def test_a_montage_title_the_planner_animates_is_not_asked(monkeypatch, case):
    from app.kria.brief import BriefRequirement
    from app.schemas.text_style_intent import _TITLE_ANIMATIONS

    user_id, thread_id, item_id, item = _seed("montage")
    extra: dict = {}
    if case == "title_animation":
        extra["title_animation"] = _TITLE_ANIMATIONS[0]
    elif case == "her_title_entrance":
        extra["brief"] = CreativeBrief(
            version=1,
            requirements=[
                BriefRequirement(
                    id="t1",
                    kind="text",
                    scope="title",
                    literal=EN,
                    facts={"animation": _TITLE_ANIMATIONS[0]},
                )
            ],
        )
    chat = _run(_chat(monkeypatch, "montage", user_id, thread_id, item, EN, pick_key=0, **extra))
    assert chat["asked"] is None or chat["asked"].get("kind") != CONFLICT_INTRO_LOOK


# -- the lip-sync writer -----------------------------------------------------------------------


@pytest.fixture
def song_harness(monkeypatch):
    return _song_harness.__wrapped__(monkeypatch)


def _lipsync(
    monkeypatch,
    song_harness,
    plan: dict,
    candidates: dict,
    owner,
    sync="lipsync",
    orientation="portrait",
    faces=(),
    frames=(),
) -> object:
    """The real song planner (lip-sync, or ``sync="background"``: the unified planner on her
    song) and guided writer over the dispatched pins."""
    from contextlib import contextmanager
    from unittest.mock import Mock

    from app.services import phone_text_styling as styling
    from tests.pipeline.user_song_helpers import confident

    title = candidates["creator_strategy"]["opening_title"]
    job, _snapshot, _bindings = song_harness(
        sync=sync,
        rows=[confident("clip-a", 10), confident("clip-b", 28), confident("clip-c", 46)],
        strategy_extra={"opening_title": title},
    )
    session = Mock()
    session.get = lambda *_a, **_k: SimpleNamespace(user_id=owner)

    @contextmanager
    def sessions():
        yield session

    monkeypatch.setattr(gb, "_sync_session", sessions)
    _sampled(monkeypatch, faces, frames)
    monkeypatch.setattr(styling, "select_fonts", lambda *_a, **_k: {})
    pins = {key: copy.deepcopy(plan[key]) for key in _PINS if key in plan}
    job.assembly_plan = {**job.assembly_plan, **pins}
    job.all_candidates["creator_client_protocol"] = INTRO_STYLES_PROTOCOL
    job.all_candidates["creator_render_shape"] = {
        "output_orientation": orientation,
        "landscape_fit": "fill",
    }
    gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device", job.error_detail
    return job


@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
@pytest.mark.parametrize(
    ("route", "title"),
    [("lipsync", EN), ("lipsync", TR), ("song", EN)],
    ids=["lipsync-en", "lipsync-tr", "background-song-en"],
)
def test_her_tapped_look_opens_the_song_video(monkeypatch, song_harness, route, title, orientation):
    sync = ROUTES[route]["song_sync"]
    user_id, thread_id, item_id, item = _seed(route, orientation)
    chat = _run(_chat(monkeypatch, route, user_id, thread_id, item, title, pick_key=0))
    question = chat["asked"]
    assert question["kind"] == CONFLICT_INTRO_LOOK
    picked = [o for o in question["options"] if o["key"] != fit.PLAIN][0]["key"]
    plan, candidates, owner = _dispatch(
        route, item_id, thread_id, chat["strategy"], orientation=orientation
    )
    assert plan[pick.INTRO_SCENE_ASK_FIELD]["look"] == picked

    job = _lipsync(monkeypatch, song_harness, plan, candidates, owner, sync, orientation)
    assert job.assembly_plan["guided_story_execution_plan"]["user_song"]["mode"] == sync
    assert job.assembly_plan["variants"][0]["orientation"] == orientation
    rows, _layers = _montage_title(job)
    pair = scene_mod.FONT_PAIRS[picked]
    assert len(rows) >= 2, "the look was drawn, not today's single row"
    assert {row["font_family"] for row in rows} <= {pair.solid.family, pair.accent.family}
    assert " ".join(row["text"] for row in rows) == title


def test_just_the_title_without_a_tile_is_today_s_lip_sync_video(monkeypatch, song_harness):
    user_id, thread_id, item_id, item = _seed("lipsync")
    chat = _run(_chat(monkeypatch, "lipsync", user_id, thread_id, item, EN, pick_key=fit.PLAIN))
    plan, candidates, owner = _dispatch(
        "lipsync", item_id, thread_id, without_tile(chat["strategy"])
    )
    assert pick.INTRO_SCENE_ASK_FIELD not in plan
    control_plan, control_candidates, control_owner = _control(monkeypatch, "lipsync", EN)
    video = _video(_lipsync(monkeypatch, song_harness, plan, candidates, owner), "guided_story")
    control = _video(
        _lipsync(monkeypatch, song_harness, control_plan, control_candidates, control_owner),
        "guided_story",
    )
    assert video == control


# -- R2: the "Just the title" tile is the route's own plain title ---------------------------------

_LOOK_KEYS = ("font_family", "size_px", "x_frac", "y_frac", "alignment", "max_width_frac", "color")


@pytest.mark.parametrize("route", ["narrated", "montage", "lipsync", "song"])
def test_the_just_the_title_tile_is_the_title_the_render_draws(
    monkeypatch,
    harness,  # noqa: F811
    song_harness,
    route,
):
    from app.kria import intro_look_ask

    drawn: list = []
    plain = intro_look_ask._plain_rows
    monkeypatch.setattr(
        intro_look_ask, "_plain_rows", lambda *a: drawn.extend(plain(*a)) or list(drawn)
    )
    user_id, thread_id, _item_id, item = _seed(route)
    chat = _run(_chat(monkeypatch, route, user_id, thread_id, item, EN, pick_key=None))
    assert chat["asked"]["version"] == 2
    [tile] = drawn
    plan, candidates, owner = _control(monkeypatch, route, EN)
    job = {
        "narrated": lambda: _narrated(monkeypatch, plan, candidates, owner),
        "montage": lambda: _montage(monkeypatch, harness, plan, candidates, owner),
        "lipsync": lambda: _lipsync(monkeypatch, song_harness, plan, candidates, owner),
        "song": lambda: _lipsync(monkeypatch, song_harness, plan, candidates, owner, "background"),
    }[route]()
    variant = job.assembly_plan["variants"][0]
    rows = variant.get("narrated_title_text_elements") or variant["text_elements"]
    [title] = [row for row in rows if row["id"] in ("narrated-title", "guided-title")]
    assert {key: tile.get(key) for key in _LOOK_KEYS} == {key: title.get(key) for key in _LOOK_KEYS}


# -- R1, R3: her words as drawn, and the receipt of what is drawn ------------------------------

# A light top half over a dark bottom (the 108 x 192 grey analysis grid).
_LIGHT_TOP = bytes([235] * (108 * 96) + [30] * (108 * 96))


def test_a_title_she_typed_with_two_spaces_still_gets_her_look(monkeypatch):
    spaced = EN.replace(" design ", "  design ")
    user_id, thread_id, item_id, item = _seed("narrated")
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, spaced, pick_key=0))
    assert chat["asked"]["kind"] == CONFLICT_INTRO_LOOK
    plan, candidates, owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    rows, _layers = _narrated_title(_narrated(monkeypatch, plan, candidates, owner))
    assert len(rows) >= 2 and " ".join(row["text"] for row in rows) == EN


def test_a_title_longer_than_the_voiceover_title_draws_is_not_asked(monkeypatch):
    user_id, thread_id, _item_id, item = _seed("narrated")
    long_title = " ".join([EN] * 3)
    assert len(long_title) > 80
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, long_title, pick_key=0))
    assert chat["asked"] is None or chat["asked"].get("kind") != CONFLICT_INTRO_LOOK


def test_another_title_at_render_keeps_its_plain_look(monkeypatch, harness):  # noqa: F811
    """Her look was picked for one title; the planner draws another of the same length: the look
    is not drawn on words she never saw it on, and nothing claims it did not fit."""
    user_id, thread_id, item_id, item = _seed("montage")
    chat = _run(_chat(monkeypatch, "montage", user_id, thread_id, item, EN, pick_key=0))
    plan, candidates, owner = _dispatch("montage", item_id, thread_id, chat["strategy"])
    # Without her confirmed words in the contract, whose repair would put them back.
    plan = {key: value for key, value in plan.items() if key != CONTRACT_FIELD}
    other = "my morning routine in six steps"
    assert len(other.split()) == len(EN.split())
    job = _montage(monkeypatch, harness, plan, candidates, owner, title=other)
    rows, _layers = _montage_title(job)
    assert [row["text"] for row in rows] == [other]
    assert pick.INTRO_LOOK_FIT_FIELD not in job.assembly_plan["variants"][0]


@pytest.mark.parametrize(
    ("route", "orientation"),
    [("narrated", "portrait"), ("montage", "portrait"), ("montage", "landscape")],
)
def test_the_legibility_receipt_is_her_look_s(monkeypatch, harness, route, orientation):  # noqa: F811
    user_id, thread_id, item_id, item = _seed(route, orientation)
    chat = _run(_chat(monkeypatch, route, user_id, thread_id, item, EN, pick_key=0))
    plan, candidates, owner = _dispatch(
        route, item_id, thread_id, chat["strategy"], orientation=orientation
    )
    if route == "narrated":
        job = _narrated(monkeypatch, plan, candidates, owner, frames=[_LIGHT_TOP])
        rows, _layers = _narrated_title(job)
    else:
        job = _montage(
            monkeypatch,
            harness,
            plan,
            candidates,
            owner,
            frames=[_LIGHT_TOP],
            orientation=orientation,
        )
        rows, _layers = _montage_title(job)
    assert len(rows) >= 2
    receipt = job.assembly_plan["variants"][0]["title_legibility"]
    assert [line["id"] for line in receipt["lines"]] == [row["id"] for row in rows]
    assert all(line["contrast"] is not None for line in receipt["lines"]), "measured on her frames"


# -- R4: an intro look never fails a dispatch or a render ----------------------------------------


def test_a_target_that_raises_still_dispatches_with_no_stamp(monkeypatch):
    user_id, thread_id, item_id, item = _seed("narrated")
    chat = _run(_chat(monkeypatch, "narrated", user_id, thread_id, item, EN, pick_key=0))

    def broken(**_kwargs):
        raise RuntimeError("route table unreadable")

    monkeypatch.setattr(fit, "look_target", broken)
    plan, _candidates, _owner = _dispatch("narrated", item_id, thread_id, chat["strategy"])
    assert pick.INTRO_SCENE_ASK_FIELD not in plan


def test_with_no_intro_look_answer_the_dispatch_resolves_no_route(monkeypatch):
    user_id, thread_id, item_id, item = _seed("montage")
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", 999)
    chat = _run(_chat(monkeypatch, "montage", user_id, thread_id, item, EN, pick_key=None))
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", INTRO_STYLES_PROTOCOL)
    calls: list = []
    monkeypatch.setattr(fit, "look_target", lambda **kwargs: calls.append(kwargs))
    plan, _candidates, _owner = _dispatch("montage", item_id, thread_id, chat["strategy"])
    assert pick.INTRO_SCENE_ASK_FIELD not in plan and calls == []


@pytest.mark.parametrize(
    ("route", "where"),
    [("narrated", "_text_boxes"), ("montage", "_text_boxes"), ("montage", "_creator_look_hook")],
)
def test_a_look_that_raises_keeps_the_plain_title(monkeypatch, harness, route, where):  # noqa: F811
    user_id, thread_id, item_id, item = _seed(route)
    chat = _run(_chat(monkeypatch, route, user_id, thread_id, item, EN, pick_key=0))
    plan, candidates, owner = _dispatch(route, item_id, thread_id, chat["strategy"])
    assert plan[pick.INTRO_SCENE_ASK_FIELD]["source"] == "creator"

    def broken(*_a, **_k):
        raise RuntimeError("a box that cannot be measured")

    monkeypatch.setattr(gb, where, broken)
    if route == "narrated":
        rows, _layers = _narrated_title(_narrated(monkeypatch, plan, candidates, owner))
    else:
        rows, _layers = _montage_title(_montage(monkeypatch, harness, plan, candidates, owner))
    assert [row["text"] for row in rows] == [EN], "today's title, and the video is made"
