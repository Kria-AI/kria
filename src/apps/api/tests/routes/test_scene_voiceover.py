"""KRI-1717: scenes on a phone Voiceover edit (``narrated``), through the real routes on Postgres.

A scene covers part of her voiceover and the voice keeps running: the card replaces the picture
only. Same chain as ``test_scene_set_backend.py`` (real proposer and designer behind a replayed
provider, real operation, render task, draft and Save), on a Voiceover edit whose words are her
recorded voiceover's (``narration_words``), timed on the recording.

Failure list (written before the code; each row is a test below):

  V1  the chain: the server opens a set after the Voiceover video; the proposer sees her
      voiceover's words on the video's clock and no sentence offers a pause; two picked scenes
      are designed once each, rendered and placed full screen over their passages; the cards
      the first render compiled into the recipe stay in the draft; a Save plays both scenes
      muted on the full-screen track and leaves her voice exactly as pinned; Undo takes one out.
  V2  a ``segment`` answer on a Voiceover edit is kept as a cover over its quote, also for a build
      that shows a paused take: nothing pauses her voice and the video keeps its length.
  V3  a Voiceover edit with no kept words (made before them, or with the switch off) makes no
      model call and offers no idea; the creator's own prompt finds no room. Nothing invented.
  V4  a video shorter than her voiceover (a timeline Save cut it): words it no longer plays are
      not quoted; an idea on them is dropped as not said.
  V5  a scene inside the first seconds: the cover starts after the hook, as on Talking.
  V6  the Voiceover editor lanes are closed (the creator's Save could not render a card): the
      edit is not offered scenes.
  V7  Try again (KRI-1713) on a Voiceover scene designs for the voiceover words under the card.
  V8  (KRI-1911) a scene is written in the language of her voiceover: not the chat's, not that
      of chatter in her clips, and not ``caption_language`` (her captions may be translated).
      A video made before the language was kept says it by its own words.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import CreationThread, Job, PlanItem
from app.services.client_protocol import (
    SCENE_SEGMENTS_FEATURE,
    SCENE_SETS_FEATURE,
    clear_request_context,
    set_client_features,
    set_client_protocol,
)
from app.services.phone_sources import PHONE_SOURCES_FIELD, PHONE_VISUALS_FIELD
from app.services.scene_set_open import open_server_set
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import require_test_database

require_test_database()

VOICE_S = chain.TAKE_S


def _narrated_plan(
    world: Any, *, video_s: float = VOICE_S, sentences: Any = chain.SENTENCES
) -> dict[str, Any]:
    """A Voiceover edit as ``_run_phone_narrated_job`` leaves it, with the two cards the first
    render compiled into the recipe only (a full-screen photo late on, a corner photo in the
    hook). ``video_s`` below the voiceover is a timeline Save that cut the video, and the voice
    with it."""
    from app.pipeline.phone_narrated_plan import compile_phone_narrated_plan, replace_editor_lanes
    from app.pipeline.phone_subtitled_lanes import PhoneSubtitledLanes
    from app.services.device_render import make_device_request, pin_device_request
    from tests.pipeline.test_phone_narrated_plan import _binding, _narration, _step
    from tests.pipeline.test_phone_subtitled_plan import _overlay_card, _photo_visual

    half = video_s / 2
    bindings = (_binding("c0", duration_s=half), _binding("c1", duration_s=half))
    recipe = compile_phone_narrated_plan(
        [
            _step("s0", "c0", start_s=0.0, end_s=half),
            _step("s1", "c1", start_s=half, end_s=video_s),
        ],
        bindings,
        _narration(str(world.item_id), duration_s=VOICE_S),
        voiceover_duration_s=video_s,
        caption_cues=[
            {k: c[k] for k in ("text", "start_s", "end_s")}
            for c in chain.cues(sentences)
            if c["start_s"] < video_s
        ],
    )
    photo = _photo_visual(gcs_path=f"users/{world.user_id}/plan/{world.item_id}/pool/photo-1.jpg")
    cards = [
        _overlay_card(
            id="beat-fullscreen",
            gcs_path=photo.gcs_path,
            start_s=chain.FULLSCREEN_CARD[0],
            end_s=chain.FULLSCREEN_CARD[1],
            display_mode="fullscreen",
        ),
        _overlay_card(
            id="beat-corner",
            gcs_path=photo.gcs_path,
            start_s=chain.PIP_CARD[0],
            end_s=chain.PIP_CARD[1],
        ),
    ]
    cards = [card for card in cards if card.end_s <= video_s]
    recipe = replace_editor_lanes(
        recipe, lanes=PhoneSubtitledLanes(overlays=cards), visuals=(photo,)
    )
    job = SimpleNamespace(
        id=world.job_id,
        user_id=world.user_id,
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
            PHONE_VISUALS_FIELD: [photo.model_dump(mode="json")],
            "variants": [
                {
                    "variant_id": "narrated",
                    "rank": 1,
                    "resolved_archetype": "narrated",
                    "render_destination": "device",
                    "render_status": "awaiting_device",
                    "render_generation_id": chain.GENERATION,
                    "duration_s": recipe.duration,
                    "caption_cues": chain.cues(sentences),
                    "voiceover_caption_style": "sentence",
                    "caption_language": "en",
                    "narration_words": [
                        {"word": w["text"], "start_s": w["start_s"], "end_s": w["end_s"]}
                        for w in chain.words(sentences)
                    ],
                    "ok": False,
                }
            ],
        },
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id="narrated", revision=1, recipe=recipe),
        base_generation=chain.GENERATION,
    )
    return job.assembly_plan


def _pin(world: Any, **kwargs: Any) -> None:
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        job.assembly_plan = _narrated_plan(world, **kwargs)
        db.get(PlanItem, world.item_id).edit_format = "narrated"
        db.commit()


def allow_voiceover(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(settings, "phone_voiceover_editor_lanes_enabled", True)
    monkeypatch.setattr(settings, "phone_narrated_caption_edits_enabled", True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted(
            {*settings.phone_render_verified_features}
            | {"narrationAudio", "audioDucking", "variableSpeed"}
        ),
    )


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    allow_voiceover(monkeypatch)
    _pin(built)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


def _variant(world: Any) -> dict[str, Any]:
    with sync_session() as db:
        return dict(db.get(Job, world.job_id).assembly_plan["variants"][0])


def _set_variant(world: Any, **values: Any) -> None:
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        plan["variants"] = [{**plan["variants"][0], **values}]
        job.assembly_plan = plan
        db.commit()


async def _opened(world: Any, *, picks=(), own=()):  # noqa: ANN001, ANN202
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    ideas = (await chain.open_set(world, set_id)).scenes
    view = await chain.pick(
        world, set_id, picks=[(uuid.UUID(ideas[i].id), p) for i, p in picks], own=own
    )
    return set_id, ideas, view


async def _made(world: Any, set_id: uuid.UUID, scene_id: str) -> Any:
    await chain.make(world, set_id, scene_id)
    chain.render_pending(world)
    return await chain.make(world, set_id, scene_id)


def _row(view: Any, scene_id: str) -> Any:
    return next(s for s in view.scenes if s.id == str(scene_id))


def _draft_cards(world: Any) -> list[dict[str, Any]]:
    draft = chain.head(world)
    return list(
        ((draft.snapshot_json or {}).get("editor_payload") or {}).get("media_overlays") or []
    )


def _save(world: Any) -> Any:
    """The Save the phone posts for the draft's cards, through the real commit preparation."""
    from app.routes import generative_jobs as gj
    from app.services.device_render import device_status
    from app.services.phone_speaker_background import pin_background_for_commit_sync
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    job = load_job(world)
    request = gj.EditorCommitRequest(
        base_generation=chain.GENERATION, media_overlays=_draft_cards(world)
    )
    with sync_session() as db:
        pin_background_for_commit_sync(db, job, "narrated", request, plan_item_id=world.item_id)
    prep = gj.prepare_editor_commit(
        job, "narrated", request, user_id=str(world.user_id), plan_item_id=str(world.item_id)
    )
    return prep, device_status(job, "narrated").request.recipe


def _track(recipe: Any, track_id: str) -> Any:
    return next(track for track in recipe.tracks if track.id == track_id)


# ── V1 ─────────────────────────────────────────────────────────────────────────────


async def test_v1_scenes_cover_her_voiceover_and_her_voice_runs_on(world):
    from app.services.device_render import device_status
    from tests.e2e_suggestions.test_r9_place_generated_image import load_job

    voice_before = _track(device_status(load_job(world), "narrated").request.recipe, "narration")

    set_id, ideas, view = await _opened(
        world, picks=[(0, None), (2, "A big 12 and the 40 shots I took")]
    )
    assert len(world.replay.proposer_prompts) == 1
    prompt = world.replay.proposer_prompts[0]
    assert "We won 3 games in a row this month." in prompt
    assert "| yes | no |" in prompt and "| yes | yes |" not in prompt
    assert [idea.mode for idea in ideas] == ["cover"] * 4

    picked = [s for s in view.scenes if s.state == "making"]
    done = [_row(await _made(world, set_id, s.id), s.id) for s in picked]
    assert [s.state for s in done] == ["ready", "ready"]
    assert world.replay.designed_prompts() == [
        "A counter that climbs to 3 wins",
        "A big 12 and the 40 shots I took",
    ]
    designed = {p["untrusted"]["prompt"]: p for p in world.replay.designer_payloads}
    passage = designed["A counter that climbs to 3 wins"]["untrusted"]["passage"]
    assert passage["text"].startswith("We won 3 games in a row")

    cards = _draft_cards(world)
    scenes = sorted([c["start_s"], c["end_s"]] for c in cards if c.get("kind") == "video")
    assert scenes == [[2.6, 5.6], [9.8, 12.8]]
    assert {c["id"] for c in cards} >= {"beat-fullscreen", "beat-corner"}

    prep, recipe = _save(world)
    assert prep["render_destination"] == "device"
    fullscreen = _track(recipe, "subtitled-fullscreen")
    played = sorted(
        [round(c.timeline_start, 3), round(c.timeline_start + c.source_duration, 3)]
        for c in fullscreen.clips
    )
    assert [2.6, 5.6] in played and [9.8, 12.8] in played
    assert all(c.volume == 0 for c in fullscreen.clips)
    assert _track(recipe, "narration") == voice_before
    assert recipe.duration == pytest.approx(VOICE_S)

    view = await chain.undo(world, set_id, done[0].id)
    assert _row(view, done[0].id).state == "undone"
    left = [c["id"] for c in _draft_cards(world) if c.get("kind") == "video"]
    assert left == [done[1].placement_id]


# ── V2 ─────────────────────────────────────────────────────────────────────────────


async def test_v2_a_segment_answer_covers_her_quote_and_never_pauses_her_voice(world):
    set_client_protocol(settings.scene_segments_min_client_protocol)
    set_client_features([SCENE_SETS_FEATURE, SCENE_SEGMENTS_FEATURE])
    answer = dict(chain.IDEAS)
    answer["ideas"] = [{**idea, "mode": "segment"} for idea in chain.IDEAS["ideas"]]
    world.replay.ideas = answer

    set_id, ideas, view = await _opened(world, picks=[(0, None)])
    assert [idea.mode for idea in ideas] == ["cover"] * 4
    assert ideas[0].start_s == pytest.approx(2.6)

    made = _row(await _made(world, set_id, ideas[0].id), ideas[0].id)
    assert made.state == "ready"
    cards = _draft_cards(world)
    assert not any(c.get("display_mode") == "segment" for c in cards)
    scene = next(c for c in cards if c.get("kind") == "video")
    assert [scene["start_s"], scene["end_s"]] == [2.6, 5.6]
    _, recipe = _save(world)
    assert recipe.duration == pytest.approx(VOICE_S)


# ── V3 ─────────────────────────────────────────────────────────────────────────────


async def test_v3_no_kept_words_means_no_model_call_and_no_room_for_her_own(world):
    _set_variant(world, narration_words=None)
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "no_ideas"
    assert world.replay.proposer_prompts == []

    set_id = uuid.uuid4()
    opened = await chain.open_set(world, set_id)
    assert (opened.scenes, opened.skipped) == ([], "no_speech")
    view = await chain.pick(world, set_id, own=["Our team crest"])
    own = view.scenes[0]
    made = _row(await chain.make(world, set_id, own.id), own.id)
    assert (made.state, made.error_code) == ("failed", "no_room")
    assert world.replay.designer_payloads == []
    assert chain.operations(world) == []


# ── V4 ─────────────────────────────────────────────────────────────────────────────


async def test_v4_words_past_a_shortened_video_are_not_quoted(world):
    _pin(world, video_s=12.0)
    set_id, ideas, _ = await _opened(world)
    prompt = world.replay.proposer_prompts[0]
    assert "I scored 12 goals across" in prompt
    assert "the season." not in prompt
    assert "We train on Monday" not in prompt
    assert [idea.title for idea in ideas] == ["Three in a row", "Our 4-3-3"]
    assert all(idea.start_s + idea.length_s <= 12.0 - 1.0 + 1e-6 for idea in ideas)
    del set_id


# ── V5 ─────────────────────────────────────────────────────────────────────────────


async def test_v5_a_scene_never_covers_her_first_seconds(world):
    world.replay.ideas = {
        "ideas": [
            {
                "sentence": 1,
                "quote": "today it is football",
                "title": "Football",
                "shows": "A football",
                "mode": "cover",
                "length_s": 3.0,
            }
        ]
    }
    ideas = scene_backend.backend().propose_ideas(
        owner_id=world.user_id, item_id=world.item_id, request=""
    )
    assert ideas.ideas == ()
    assert [d.reason for d in ideas.dropped] == ["in_hook"]
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "no_ideas"


# ── V6 ─────────────────────────────────────────────────────────────────────────────


async def test_v6_closed_voiceover_lanes_offer_no_scenes(world, monkeypatch):
    monkeypatch.setattr(settings, "phone_voiceover_editor_lanes_enabled", False)
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "not_offered"
    with pytest.raises(HTTPException) as refused:
        await chain.open_set(world, uuid.uuid4())
    assert refused.value.status_code == 502
    assert world.replay.proposer_prompts == []


# ── V7 ─────────────────────────────────────────────────────────────────────────────


async def test_v7_try_again_designs_for_the_voiceover_words_under_the_card(world):
    import app.routes.scene_sets as routes

    set_id, ideas, _ = await _opened(world, picks=[(2, None)])
    made = _row(await _made(world, set_id, ideas[2].id), ideas[2].id)
    assert made.state == "ready"
    world.replay.designer_payloads.clear()

    change_id = uuid.uuid4()
    body = routes.SceneChangeBody(kind="again", operation_id=uuid.UUID(made.operation_id))
    await chain.call(world, routes.change_scene, made.placement_id, change_id, body)
    passage = world.replay.designer_payloads[0]["untrusted"]["passage"]
    assert passage["text"].startswith("I scored 12 goals")


# ── V8 (KRI-1911) ─────────────────────────────────────────────────────────────────────

TURKISH_VOICE = [
    (0.0, 2.4, "Herkese merhaba, bugün futbol var."),
    (2.6, 6.0, "Bu ay üst üste üç maç kazandık."),
    (6.2, 9.6, "Hocamız bizi yeni bir dizilişe geçirdi."),
    (9.8, 13.2, "Bu sezon toplam on iki gol attım."),
    (13.4, 16.8, "Pazartesi, çarşamba ve cuma antrenman yapıyoruz."),
    (17.0, 19.0, "Haftaya görüşürüz."),
]


@pytest.mark.parametrize("kept", ["tr", None], ids=["language-kept", "made-before-it-was"])
async def test_v8_a_scene_is_in_her_voiceovers_language(world, kept):
    _pin(world, sentences=TURKISH_VOICE)
    _set_variant(world, narration_language=kept, caption_language="en")
    with sync_session() as db:
        item = db.get(PlanItem, world.item_id, with_for_update=True)
        chatter = {"has_speech": True, "language": "en", "transcript": "Hey, look at that!"}
        item.clip_assignments = [
            {
                "media_id": "clip-1",
                "kind": "video",
                "analysis": {"understanding": {"speech": chatter}},
            }
        ]
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        thread.state = {**(thread.state or {}), "reply_language": "en"}
        db.commit()
    world.replay.ideas = {
        "ideas": [
            {
                "sentence": 4,
                "quote": "toplam on iki gol attım",
                "title": "On iki gol",
                "shows": "Kocaman bir on iki",
                "mode": "cover",
                "length_s": 3.0,
            }
        ]
    }
    world.replay.designs["Kocaman bir on iki"] = chain.scene_answer("On iki gol")
    set_id, ideas, _view = await _opened(world, picks=[(0, None)])
    assert _row(await _made(world, set_id, ideas[0].id), ideas[0].id).state == "ready"
    (op,) = chain.operations(world)
    assert op.request_metadata["frame_check"]["design"]["language"] == "tr"
