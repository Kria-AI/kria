"""KRI-282: the worker entry for a spoken-excerpt phone montage + its kill switch."""

from __future__ import annotations

import contextlib
import uuid
from types import SimpleNamespace

import pytest

from app.config import settings
from app.kria.media_sources import OriginalMediaDescriptor
from app.schemas.speech_montage import SpeechMontagePlan
from app.services import phone_speech_montage_job as job_module
from app.services.device_render import DEVICE_RENDER_FIELD
from app.services.phone_sources import PHONE_SOURCES_FIELD, PhoneSourceBinding
from app.services.speech_montage_planning import NO_SPEECH_QUESTION
from app.tasks import generative_build as gb

pytestmark = pytest.mark.journey("kri-808-clip-speech-language")

SPEECH = (
    "So the thing I learned in Lisbon was, never rush a good espresso. "
    "Honestly it changed my whole morning routine!"
)
JOB_ID = str(uuid.uuid4())


def _binding(media_id: str, *, width=1080, height=1920, duration_s=30.0) -> PhoneSourceBinding:
    return PhoneSourceBinding(
        media_id=media_id,
        proxy_path=f"user/analysis-proxy-{media_id}.mp4",
        generation="1",
        original=OriginalMediaDescriptor(
            sha256="a" * 64,
            byte_count=1000,
            duration_s=duration_s,
            width=width,
            height=height,
            orientation_degrees=0,
            has_audio=True,
        ),
    )


def _words():
    out, t = [], 0.0
    for token in SPEECH.split():
        out.append({"text": token, "start_s": round(t, 3), "end_s": round(t + 0.3, 3)})
        t += 0.4
    return out


class _FakeDb:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


@pytest.fixture
def world(monkeypatch):
    talk = _binding("talk")
    others = [_binding(f"b{i}", width=1920, height=1080, duration_s=9.0) for i in range(3)]
    bindings = [talk, *others]
    assignments = [
        {
            "gcs_path": b.proxy_path,
            "kind": "video",
            "analysis": (
                {
                    "understanding": {
                        "summary": "me talking",
                        "speech": {"has_speech": True, "to_camera": True, "transcript": SPEECH},
                    }
                }
                if b is talk
                else {"understanding": {"summary": "a scene"}}
            ),
        }
        for b in bindings
    ]
    job = SimpleNamespace(
        id=uuid.UUID(JOB_ID),
        user_id=uuid.uuid4(),
        status="processing",
        assembly_plan={
            "creator_generation_id": "gen-1",
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
        },
        error_detail="x",
        failure_reason="x",
    )
    db = _FakeDb()
    state = SimpleNamespace(job=job, db=db, request="Play my espresso line over the clips")
    monkeypatch.setattr(
        gb, "_load_unified_montage_inputs", lambda _id: (job.user_id, assignments, None)
    )
    monkeypatch.setattr(gb, "_first_user_message", lambda _id: state.request)
    # The item's Visuals pool: none by default (the writer reads it to refuse an unplaceable photo).
    monkeypatch.setattr(gb, "_load_unified_montage_visuals", lambda *_a, **_k: [])
    monkeypatch.setattr(gb, "_phone_rendering_globally_available", lambda: True)
    monkeypatch.setattr(gb, "_sync_session", lambda: contextlib.nullcontext(db))
    monkeypatch.setattr(gb, "_lock_owned_entry_job", lambda _db, _id: (job, 3))
    monkeypatch.setattr(type(settings), "phone_rendering_for", lambda self, uid: True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        ["basicComposition", "local1080Export", "audioMix"],
    )
    state.assignments = assignments
    state.snapshot = dict(job.assembly_plan)
    state.candidates = {"clip_paths": [b.proxy_path for b in bindings]}
    return state


def _run(world, plan, **kw):
    return job_module.run_phone_speech_montage_job(
        JOB_ID,
        world.snapshot,
        world.candidates,
        ownership_epoch=3,
        run_planner=lambda _input: plan,
        load_words=lambda _c: (_words(), "en"),
        **kw,
    )


def _plan(*sections):
    return SpeechMontagePlan.model_validate(
        {"wants_speech_excerpts": True, "sections": list(sections)}
    )


def _contract(world, **requirements):
    from app.services.creator_render_contract import CONTRACT_FIELD, CreatorRenderContract

    contract = CreatorRenderContract(generation_id="gen-1").rebind(**requirements)
    world.snapshot[CONTRACT_FIELD] = contract.model_dump(mode="json")
    world.job.assembly_plan[CONTRACT_FIELD] = contract.model_dump(mode="json")
    return contract


def test_per_clip_camera_audio_is_not_sent_to_the_spoken_excerpt_planner(world):
    """A typed ambient-sound montage retains its source requirements in its own lane."""
    from app.services.creator_render_contract import PLAN_AUTHORITY_FIELD

    _contract(world, audio_source_ids=("b0", "b1"), original_audio="require")
    world.candidates.update(
        {
            PLAN_AUTHORITY_FIELD: 1,
            "creator_strategy": {"voice_mode": "per_clip"},
        }
    )
    before = dict(world.snapshot)
    handled = job_module.run_phone_speech_montage_job(
        JOB_ID,
        world.snapshot,
        world.candidates,
        ownership_epoch=3,
        run_planner=lambda _: pytest.fail("Ambient audio must not request spoken excerpts"),
        load_words=lambda _: pytest.fail("Ambient audio must not be transcribed for this lane"),
    )
    assert handled is False
    assert world.snapshot == before and world.db.commits == 0


def test_approved_source_and_duration_reach_planner_without_live_request(world, monkeypatch):
    from app.services.creator_render_contract import CreatorRenderContractError

    _contract(world, audio_source_ids=("talk",), original_audio="require", duration_s=30)
    world.snapshot["creative_contract_check_mode"] = "enforce"
    monkeypatch.setattr(gb, "_first_user_message", lambda _: pytest.fail("live text reread"))
    seen = []

    def planner(value):
        seen.append(value)
        return _plan({"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"})

    with pytest.raises(CreatorRenderContractError, match="length"):
        job_module.run_phone_speech_montage_job(
            JOB_ID,
            world.snapshot,
            world.candidates,
            ownership_epoch=3,
            run_planner=planner,
            load_words=lambda _: (_words(), "en"),
        )
    assert seen[0].target_duration_s == 30
    assert world.db.commits == 0


def test_a_short_speech_montage_ships_with_a_truthful_note(world):
    """log_only keeps the best video and says, in the creator's language, what it missed."""
    _contract(world, audio_source_ids=("talk",), original_audio="require", duration_s=30)
    world.snapshot["creative_contract_check_mode"] = "log_only"
    world.snapshot["creator_reply_language"] = "tr"
    assert (
        _run(
            world,
            _plan({"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"}),
        )
        is True
    )
    variant = world.job.assembly_plan["variants"][0]
    assert variant["variant_id"] == "speech_montage"
    assert variant["phone_repair_notes"] == ["Bu video, onayladığın uzunlukta değil"]
    assert variant["creative_contract_deviations"][0]["check"] == "duration_drift"
    assert world.db.commits == 1


def test_approved_speech_never_falls_through_when_switch_disabled(world, monkeypatch):
    _contract(world, audio_source_ids=("talk",), original_audio="require")
    monkeypatch.setattr(settings, "speech_excerpt_montage_enabled", False)
    with pytest.raises(job_module.SpeechMontageClarification, match="unavailable"):
        _run(world, SpeechMontagePlan(wants_speech_excerpts=False))


def test_contract_without_speech_does_not_probe_raw_text(world, monkeypatch):
    _contract(world, original_audio="forbid")
    monkeypatch.setattr(gb, "_load_unified_montage_inputs", lambda _: pytest.fail("speech probe"))
    assert _run(world, SpeechMontagePlan(wants_speech_excerpts=False)) is False


def test_approved_voice_and_length_pin_a_matching_real_compiler_recipe(world):
    from app.services.device_render import (
        device_record,
        device_status,
        verify_device_record_contract,
    )

    contract = _contract(world, original_audio="require", audio_source_ids=("talk",), duration_s=8)
    assert _run(
        world, _plan({"kind": "speech", "clip_ref": "c1", "quote": SPEECH, "visual": "cutaways"})
    )
    status = device_status(world.job, "speech_montage")
    record = device_record(world.job, "speech_montage")
    assert world.job.status == "awaiting_device"
    assert abs(status.request.recipe.duration - 8) < 0.8
    assert record["contract_digest"] == contract.digest
    verify_device_record_contract(world.job, record, status)


def test_contracted_retry_preserves_recipe_and_final_guard_rejects_changed_authority(world):
    from app.services.creator_render_contract import CONTRACT_FIELD, CreatorRenderContractError
    from app.services.device_render import (
        device_record,
        device_status,
        mark_device_failed,
        retry_device_render,
        verify_device_record_contract,
    )

    contract = _contract(world, original_audio="require", audio_source_ids=("talk",), duration_s=8)
    _run(world, _plan({"kind": "speech", "clip_ref": "c1", "quote": SPEECH, "visual": "cutaways"}))
    original = device_status(world.job, "speech_montage").request
    mark_device_failed(world.job, "speech_montage", reason_code="export_failed", detail="try again")
    retried = retry_device_render(world.job, "speech_montage")
    assert retried.request.recipe == original.recipe
    assert retried.request.identity.recipe_revision == original.identity.recipe_revision + 1
    record = device_record(world.job, "speech_montage")
    assert record["contract_digest"] == contract.digest
    verify_device_record_contract(world.job, record, retried)
    world.job.assembly_plan[CONTRACT_FIELD] = contract.rebind(duration_s=30).model_dump(mode="json")
    with pytest.raises(CreatorRenderContractError, match="changed"):
        verify_device_record_contract(world.job, record, retried)


def test_ready_plan_pins_a_speech_montage_variant(world) -> None:
    handled = _run(
        world,
        _plan(
            {"kind": "montage", "duration_s": 3.0},
            {
                "kind": "speech",
                "clip_ref": "c1",
                "quote": "never rush a good espresso",
                "visual": "cutaways",
            },
            {
                "kind": "speech",
                "clip_ref": "c1",
                "quote": "changed my whole morning routine",
                "visual": "speaker",
            },
        ),
    )
    assert handled is True and world.db.commits == 1
    job = world.job
    assert job.status == "awaiting_device" and job.error_detail is None
    variant = job.assembly_plan["variants"][0]
    assert variant["variant_id"] == "speech_montage" == variant["resolved_archetype"]
    assert variant["render_destination"] == "device"
    record = job.assembly_plan["speech_montage"]
    assert [s["kind"] for s in record["sections"]] == ["montage", "speech", "speech"]
    assert [s.get("visual") for s in record["sections"][1:]] == ["cutaways", "speaker"]
    pinned = job.assembly_plan[DEVICE_RENDER_FIELD]["speech_montage"]
    tracks = {t["id"]: t for t in pinned["status"]["request"]["recipe"]["tracks"]}
    assert set(tracks) == {"speech-montage", "speech-audio"}


def _pool_photo(job, index: int = 0):
    from app.pipeline.unified_montage import UnifiedClip

    row_id = str(uuid.uuid4())
    return UnifiedClip(
        media_id=row_id,
        proxy_path=f"users/{job.user_id}/pool/p{index}.jpg",
        generation="17",
        duration_s=0.0,
        lane="asset",
        kind="image",
        manifest_id=f"asset-{row_id}",
        aspect=1.0,
    )


# A picked photo is never silently dropped: the excerpt montage seats it as a full-screen still
# over b-roll (never over the speaker while they talk), and refuses visibly where the phone cannot
# draw one. Failure modes: the montage is pinned with the photos missing; the voice or length
# moves; a still covers the speaker's section; the montage that declines (not requested) is
# refused over photos the ordinary montage would have placed.
def test_a_pool_photo_the_phone_cannot_draw_is_refused_not_dropped(world, monkeypatch):
    from app.pipeline.phone_guided_plan import UnsupportedPhonePlan

    monkeypatch.setattr(
        gb, "_load_unified_montage_visuals", lambda *_a, **_k: [_pool_photo(world.job)]
    )
    plan = _plan(
        {"kind": "montage", "duration_s": 3.0},
        {"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"},
    )

    with pytest.raises(UnsupportedPhonePlan, match="photo"):
        _run(world, plan)

    assert world.db.commits == 0 and "variants" not in world.job.assembly_plan


def test_a_visuals_video_is_refused_not_dropped_even_where_the_phone_draws_stills(
    world, monkeypatch
):
    from app.pipeline.phone_guided_plan import UnsupportedPhonePlan
    from tests._prod_profile import PROD_VERIFIED_FEATURES
    from tests._speech_photos import pool_video

    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))
    monkeypatch.setattr(
        gb, "_load_unified_montage_visuals", lambda *_a, **_k: [pool_video(world.job.user_id)]
    )
    plan = _plan(
        {"kind": "montage", "duration_s": 3.0},
        {"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"},
    )

    with pytest.raises(UnsupportedPhonePlan, match="video"):
        _run(world, plan)

    assert world.db.commits == 0 and "variants" not in world.job.assembly_plan


def test_a_visuals_video_stays_for_the_ordinary_lane_when_this_is_not_an_excerpt_request(
    world, monkeypatch
):
    from tests._speech_photos import pool_video

    monkeypatch.setattr(
        gb, "_load_unified_montage_visuals", lambda *_a, **_k: [pool_video(world.job.user_id)]
    )
    world.request = "fast montage with city names"

    assert _run(world, SpeechMontagePlan(wants_speech_excerpts=False)) is False


def test_a_montage_that_is_not_an_excerpt_request_keeps_its_photos_for_the_ordinary_lane(
    world, monkeypatch
):
    monkeypatch.setattr(
        gb, "_load_unified_montage_visuals", lambda *_a, **_k: [_pool_photo(world.job)]
    )
    world.request = "fast montage with city names"

    assert _run(world, SpeechMontagePlan(wants_speech_excerpts=False)) is False


def test_server_editor_commit_fails_closed_with_a_reason(world) -> None:
    from fastapi import HTTPException

    from app.services.phone_editor import prepare_phone_editor_commit

    _run(
        world,
        _plan({"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"}),
    )
    with pytest.raises(HTTPException) as info:
        prepare_phone_editor_commit(
            world.job,
            "speech_montage",
            prepare=lambda _staged: {"has_render_section": True, "sections": {}},
        )
    assert info.value.status_code == 422
    assert "spoken-excerpt montage" in info.value.detail["reason"]


def test_not_requested_falls_through_to_the_ordinary_montage(world) -> None:
    world.request = "fast montage with city names"
    plan = SpeechMontagePlan(wants_speech_excerpts=False)
    assert _run(world, plan) is False
    assert world.db.commits == 0 and "variants" not in world.job.assembly_plan


def test_ungroundable_quote_raises_a_specific_question(world) -> None:
    plan = _plan({"kind": "speech", "clip_ref": "c1", "quote": "I flew to the moon"})
    with pytest.raises(job_module.SpeechMontageClarification, match="I flew to the moon"):
        _run(world, plan)
    assert world.db.commits == 0


def test_planner_question_becomes_the_jobs_clarification(world) -> None:
    plan = SpeechMontagePlan(wants_speech_excerpts=True, question="Whose words should I play?")
    with pytest.raises(job_module.SpeechMontageClarification, match="Whose words"):
        _run(world, plan)


def test_missing_speech_is_an_actionable_question(world, monkeypatch) -> None:
    for row in gb._load_unified_montage_inputs(JOB_ID)[1]:
        row["analysis"] = {"understanding": {"summary": "a scene"}}
    plan = _plan({"kind": "speech", "clip_ref": "c1", "quote": "anything"})
    with pytest.raises(job_module.SpeechMontageClarification) as info:
        _run(world, plan)
    assert str(info.value) == NO_SPEECH_QUESTION


def test_kill_switch_off_is_a_no_op_that_touches_nothing(world, monkeypatch) -> None:
    monkeypatch.setattr(settings, "speech_excerpt_montage_enabled", False)
    before = dict(world.job.assembly_plan)

    def boom(*_a, **_k):
        raise AssertionError("must not run when the kill switch is off")

    monkeypatch.setattr(gb, "_load_unified_montage_inputs", boom)
    handled = job_module.run_phone_speech_montage_job(
        JOB_ID,
        world.snapshot,
        world.candidates,
        ownership_epoch=3,
        run_planner=boom,
        load_words=boom,
    )
    assert handled is False and world.job.assembly_plan == before and world.db.commits == 0


def test_redelivery_after_pinning_does_nothing(world) -> None:
    snapshot = dict(world.snapshot)
    snapshot[DEVICE_RENDER_FIELD] = {"speech_montage": {"base_generation": "gen-1"}}

    def boom(*_a, **_k):
        raise AssertionError("already pinned")

    assert (
        job_module.run_phone_speech_montage_job(
            JOB_ID,
            snapshot,
            world.candidates,
            ownership_epoch=3,
            run_planner=boom,
            load_words=boom,
        )
        is True
    )
    assert world.db.commits == 0


def test_lost_ownership_publishes_nothing(world, monkeypatch) -> None:
    monkeypatch.setattr(gb, "_lock_owned_entry_job", lambda _db, _id: (world.job, 9))
    plan = _plan({"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"})
    assert _run(world, plan) is True
    assert world.db.commits == 0 and "variants" not in world.job.assembly_plan


def test_strategy_voice_target_and_capture_order_reach_the_plan(world, monkeypatch) -> None:
    """Prod job fecf9337 (voice clip, 30s target, chronological) was ignored."""
    from datetime import UTC, datetime

    from app.services import clip_facts

    seen = {}

    def planner(planner_input):
        seen["input"] = planner_input
        return _plan({"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"})

    # b0 was filmed last, b2 first: chronological means b2, b1, b0.
    stamps = {"b0": 3, "b1": 2, "b2": 1}
    monkeypatch.setattr(
        clip_facts,
        "capture_time_from_facts",
        lambda facts: next(
            (datetime(2026, 10, v, tzinfo=UTC) for k, v in stamps.items() if k in str(facts)),
            None,
        ),
    )
    monkeypatch.setattr(clip_facts, "facts_for_prompt", lambda facts: [str(f) for f in facts])
    monkeypatch.setattr(
        clip_facts,
        "assignment_facts",
        lambda entry: [entry["gcs_path"]],
    )
    from app.kria.brief import BriefRequirement, CreativeBrief

    brief = CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(
                id="r1",
                kind="order",
                scope="global",
                description="chronologically",
                facts={"key": "capture_time"},
                source_turn_id="t1",
            )
        ],
    )
    monkeypatch.setattr(
        gb,
        "_load_unified_montage_inputs",
        lambda _id: (world.job.user_id, world.assignments, brief),
    )
    world.candidates["creator_strategy"] = {
        "target_duration_s": 30,
        "montage_audio": {"source_media_ids": ["talk"], "preserve_source_audio": True},
    }
    job_module.run_phone_speech_montage_job(
        JOB_ID,
        world.snapshot,
        world.candidates,
        ownership_epoch=3,
        run_planner=planner,
        load_words=lambda _c: (_words(), "en"),
    )
    assert seen["input"].voice_clip_ref == "c1" and seen["input"].target_duration_s == 30
    record = world.job.assembly_plan["speech_montage"]
    assert record["ordering_basis"] == "capture_time"


# --- KRI-470 PR-G: the job records the order it actually used ----------------------------


def _order_brief(key: str | None):
    from app.kria.brief import BriefRequirement, CreativeBrief

    return CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(
                id="r1",
                kind="order",
                scope="global",
                description="in the order I attached them",
                facts={"key": key} if key else {},
                source_turn_id="t1",
            )
        ],
    )


def _run_with_brief(world, monkeypatch, brief):
    monkeypatch.setattr(
        gb,
        "_load_unified_montage_inputs",
        lambda _id: (world.job.user_id, world.assignments, brief),
    )
    return _run(
        world,
        _plan({"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"}),
    )


def _receipts(world):
    return {
        row["requirement_id"]: row
        for row in world.job.assembly_plan["speech_montage"].get("requirement_receipts", [])
    }


def test_the_attachment_order_it_used_is_always_recorded(world, monkeypatch):
    assert _run_with_brief(world, monkeypatch, None) is True
    assert world.job.assembly_plan["speech_montage"]["ordering_basis"] == "attachment"


def test_an_unstamped_attachment_order_is_met_not_a_false_couldnt(world, monkeypatch):
    _run_with_brief(world, monkeypatch, _order_brief("attachment"))

    assert world.job.assembly_plan["speech_montage"]["ordering_basis"] == "attachment"
    assert _receipts(world)["r1"]["status"] == "met"


def test_an_unstamped_unapplied_order_keeps_the_legacy_soft_verdict(world, monkeypatch):
    _run_with_brief(world, monkeypatch, _order_brief(None))

    assert _receipts(world)["r1"]["status"] != "not_possible"


def test_a_bound_job_judges_an_order_the_plan_did_not_apply(world, monkeypatch):
    world.snapshot["creator_brief_binding"] = {"saved": "binding"}  # a brief-binding cohort
    world.job.assembly_plan["creator_brief_binding"] = {"saved": "binding"}

    _run_with_brief(world, monkeypatch, _order_brief(None))

    receipt = _receipts(world)["r1"]
    assert receipt["status"] == "not_possible"
    assert "attached" in receipt["reason"]


# KRI-939: a montage that keeps one spoken line routes here, and this route drew no
# confirmed title or clip label, so `verify_phone_recipe` refused every such edit after
# approval. Ways the fix could still fail, each pinned below:
#   1. the title is missing, starts after 0 s, or is shorter than its confirmed hold;
#   2. the title's words drift (emoji dropped, re-cased, truncated);
#   3. a clip label spans a cut, or labels only the first of that clip's cuts;
#   4. text is claimed for a clip the edit never shows (must still refuse, never fake it);
#   5. the variant row omits the rows, so the editor preview shows no text the render has.
TITLE = "Parrilla Don Julio 🇦🇷"
BUTCHER = "The butcher's counter 🔪"
PLAQUES = "MICHELIN 2024 · 2025"


def _walk_in_plan():
    return _plan(
        {"kind": "montage", "duration_s": 6.0, "cut_s": 1.0},
        {"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"},
    )


def _drawn(layer):
    # One run per wrapped line here; line wrapping is layout, not a change to the words.
    return " ".join(" ".join(run.text for run in layer.runs).split())


def _layers_inside(recipe, media_id, text):
    asset_media = {a.id: getattr(a, "media_id", None) for a in recipe.asset_manifest.assets}
    picture = [
        clip
        for track in recipe.tracks
        if track.kind == "video"
        for clip in track.clips
        if asset_media.get(clip.source_asset_id) == media_id
    ]
    assert picture, f"{media_id} is not in the edit"
    for clip in picture:
        end = clip.timeline_start + clip.source_duration / clip.rate
        assert any(
            _drawn(layer) == text
            and layer.start >= clip.timeline_start - 1e-3
            and layer.end <= end + 1e-3
            for layer in recipe.text_layers
        ), f"{text!r} missing on the {media_id} cut at {clip.timeline_start}"
    return picture


def test_kept_line_montage_draws_the_confirmed_title_and_clip_labels(world, monkeypatch):
    from app.services.creator_render_contract import TextRequirement

    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [
            *settings.phone_render_verified_features,
            "positionedText",
            "animatedText",
            "authoredText",
        ],
    )
    from app.services.device_render import (
        device_record,
        device_status,
        verify_device_record_contract,
    )

    contract = _contract(
        world,
        original_audio="require",
        audio_source_ids=("talk",),
        exact_texts=(
            TextRequirement(role="opening", text=TITLE, duration_s=2.2),
            TextRequirement(role="any", text=TITLE),
            TextRequirement(role="clip", text=BUTCHER, media_id="b1"),
            TextRequirement(role="clip", text=PLAQUES, media_id="b2"),
        ),
    )
    assert _run(world, _walk_in_plan()) is True
    assert world.job.status == "awaiting_device"
    status = device_status(world.job, "speech_montage")
    recipe = status.request.recipe
    titles = [layer for layer in recipe.text_layers if _drawn(layer) == TITLE]
    assert len(titles) == 1 and titles[0].start == 0 and titles[0].end >= 2.2 - 1 / 30
    assert len(_layers_inside(recipe, "b1", BUTCHER)) >= 2  # every cut, not just the first
    _layers_inside(recipe, "b2", PLAQUES)
    verify_device_record_contract(world.job, device_record(world.job, "speech_montage"), status)
    assert device_record(world.job, "speech_montage")["contract_digest"] == contract.digest
    rows = world.job.assembly_plan["variants"][0]["text_elements"]
    assert {TITLE, BUTCHER, PLAQUES} <= {row["text"] for row in rows}
    assert all(row["source_params"]["read_only"] for row in rows)


def test_a_chapter_title_is_drawn_once_on_the_chapters_first_cut(world, monkeypatch):
    """KRI-1331: "a title at the beginning of each event" over two clips is one title."""
    from app.services.creator_render_contract import TextRequirement

    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "positionedText", "authoredText"],
    )
    from app.services.device_render import device_status

    _contract(
        world,
        original_audio="require",
        audio_source_ids=("talk",),
        exact_texts=(TextRequirement(role="clip", text=BUTCHER, chapter_media_ids=("b1", "b2")),),
    )
    assert _run(world, _walk_in_plan()) is True
    recipe = device_status(world.job, "speech_montage").request.recipe
    asset_media = {a.id: getattr(a, "media_id", None) for a in recipe.asset_manifest.assets}
    first = min(
        (
            clip
            for track in recipe.tracks
            if track.kind == "video"
            for clip in track.clips
            if asset_media.get(clip.source_asset_id) in {"b1", "b2"}
        ),
        key=lambda clip: clip.timeline_start,
    )
    [title] = [layer for layer in recipe.text_layers if _drawn(layer) == BUTCHER]
    assert title.start == pytest.approx(first.timeline_start, abs=1e-3)
    assert title.end <= first.timeline_start + first.source_duration / first.rate + 1e-3


def test_a_label_for_a_clip_the_edit_never_shows_still_refuses(world):
    from app.services.creator_render_contract import CreatorRenderContractError, TextRequirement

    _contract(
        world,
        original_audio="require",
        audio_source_ids=("talk",),
        exact_texts=(TextRequirement(role="clip", text=BUTCHER, media_id="talk"),),
    )
    world.snapshot["creative_contract_check_mode"] = "enforce"
    plan = _plan(
        {
            "kind": "speech",
            "clip_ref": "c1",
            "quote": "never rush a good espresso",
            "visual": "cutaways",
        }
    )
    with pytest.raises(CreatorRenderContractError):
        _run(world, plan)
    assert world.db.commits == 0


def _prod_phone_with_photos(world, monkeypatch, count: int = 2) -> None:
    from app.services import phone_visuals
    from tests._prod_profile import PROD_VERIFIED_FEATURES
    from tests._speech_photos import fake_bind, pool_photos

    monkeypatch.setattr(
        gb, "_load_unified_montage_visuals", lambda *_a, **_k: pool_photos(world.job.user_id, count)
    )
    monkeypatch.setattr(phone_visuals, "bind_phone_visual_assets", lambda _s, **kw: fake_bind(**kw))
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))


def test_pool_photos_are_seated_over_broll_and_the_voice_and_length_do_not_move(world, monkeypatch):
    from app.services.device_render import device_status

    plan = _plan(
        {"kind": "montage", "duration_s": 6.0, "cut_s": 1.5},
        {"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"},
        {"kind": "montage", "duration_s": 6.0, "cut_s": 1.5},
    )
    assert _run(world, plan)
    before = device_status(world.job, "speech_montage").request.recipe
    world.job.assembly_plan.pop("variants")
    world.job.assembly_plan.pop(DEVICE_RENDER_FIELD)
    world.job.assembly_plan.pop("speech_montage")
    world.snapshot = {k: v for k, v in world.job.assembly_plan.items() if k != "speech_montage"}

    _prod_phone_with_photos(world, monkeypatch)
    assert _run(world, plan)
    recipe = device_status(world.job, "speech_montage").request.recipe

    stills = sorted(
        next(t for t in recipe.tracks if t.id == "subtitled-fullscreen").clips,
        key=lambda c: c.timeline_start,
    )
    assert len(stills) == 2
    audio = lambda r: [t.model_dump(mode="json") for t in r.tracks if t.kind == "audio"]  # noqa: E731
    assert audio(recipe) == audio(before), "the voice moved"
    assert recipe.duration == before.duration
    main = lambda r: [  # noqa: E731
        c.model_dump(mode="json")
        for c in next(t for t in r.tracks if t.id == "speech-montage").clips
    ]
    assert main(recipe) == main(before), "the picture lane changed"
    speaker = next(
        c for c in next(t for t in recipe.tracks if t.id == "speech-montage").clips if c.volume > 0
    )
    on_camera = (speaker.timeline_start, speaker.timeline_start + speaker.source_duration)
    for still in stills:
        end = still.timeline_start + still.source_duration
        assert end <= on_camera[0] + 1e-6 or still.timeline_start >= on_camera[1] - 1e-6
    assert len(world.job.assembly_plan["speech_montage"]["photo_seats"]) == 2


def _source_audio(world) -> dict[str, bool]:
    return {
        PhoneSourceBinding.model_validate(row).media_id: PhoneSourceBinding.model_validate(
            row
        ).original.has_audio
        for row in world.snapshot[PHONE_SOURCES_FIELD]
    }


def _add_confirmed_speaker(world, media_id: str) -> None:
    binding = _binding(media_id)
    sources = list(world.snapshot[PHONE_SOURCES_FIELD]) + [binding.model_dump(mode="json")]
    world.snapshot[PHONE_SOURCES_FIELD] = sources
    world.job.assembly_plan[PHONE_SOURCES_FIELD] = sources
    world.assignments.append(
        {
            "gcs_path": binding.proxy_path,
            "kind": "video",
            "analysis": {
                "understanding": {
                    "summary": "second person talking",
                    "speech": {"has_speech": True, "to_camera": True, "transcript": SPEECH},
                }
            },
        }
    )
    world.candidates["clip_paths"] = [
        *world.candidates["clip_paths"],
        binding.proxy_path,
    ]


def test_two_confirmed_sources_survive_a_planner_that_uses_only_one(world, monkeypatch):
    """Incident shape: photos + videos, original audio required, two confirmed sources.

    The planner quotes only the first source. The compiled recipe must still play
    both, and the phone verifier must accept it.
    """
    from app.services.creator_render_contract import (
        PLAN_AUTHORITY_FIELD,
        audible_camera_source_ids,
    )
    from app.services.device_render import (
        device_record,
        device_status,
        verify_device_record_contract,
    )

    _add_confirmed_speaker(world, "src-b")
    _contract(world, original_audio="require", audio_source_ids=("talk", "src-b"))
    world.candidates.update(
        {
            PLAN_AUTHORITY_FIELD: 1,
            "creator_strategy": {"voice_mode": "excerpts"},
            "creator_request": "Use the confirmed camera-audio sources.",
        }
    )
    _prod_phone_with_photos(world, monkeypatch, count=2)
    plan = _plan(
        {"kind": "montage", "duration_s": 4.0, "cut_s": 1.0},
        {
            "kind": "speech",
            "clip_ref": "c1",
            "quote": "never rush a good espresso",
            "visual": "cutaways",
        },
    )
    assert _run(world, plan) is True
    status = device_status(world.job, "speech_montage")
    recipe = status.request.recipe
    source_audio = _source_audio(world)
    assert audible_camera_source_ids(recipe, source_audio) == {"talk", "src-b"}
    verify_device_record_contract(world.job, device_record(world.job, "speech_montage"), status)
    assert len(world.job.assembly_plan["speech_montage"]["photo_seats"]) == 2


def test_extra_audible_original_is_silenced_before_the_post_approval_check(world):
    from app.services.creator_render_contract import (
        audible_camera_source_ids,
        refuse_unmatched_camera_sources,
        verify_phone_recipe,
    )
    from app.services.device_render import device_status

    contract = _contract(world, original_audio="require", audio_source_ids=("talk",))
    assert _run(
        world,
        _plan(
            {"kind": "montage", "duration_s": 4.0, "cut_s": 1.0},
            {"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"},
        ),
    )
    recipe = device_status(world.job, "speech_montage").request.recipe
    source_audio = _source_audio(world)
    broll = next(
        clip
        for track in recipe.tracks
        if track.kind == "video"
        for clip in track.clips
        if clip.volume == 0
    )
    broll.volume = 1.0
    assert audible_camera_source_ids(recipe, source_audio) != {"talk"}
    refuse_unmatched_camera_sources(recipe, contract.audio_source_ids, source_audio)
    assert audible_camera_source_ids(recipe, source_audio) == {"talk"}
    verify_phone_recipe(contract, recipe, source_audio=source_audio)


def test_missing_required_source_asks_instead_of_offering_the_same_rebuild(world):
    from app.services.creator_render_contract import (
        _PHONE_REPAIR,
        AUDIO_SOURCE_CHOICE,
        AUDIO_SOURCE_MISMATCH,
        AudioChoiceError,
        verify_phone_recipe,
    )
    from app.services.device_render import device_status

    contract = _contract(world, original_audio="require", audio_source_ids=("talk", "src-b"))
    _add_confirmed_speaker(world, "src-b")
    # Re-bind after the speaker exists so the contract still names both, then compile
    # a recipe that only heard `talk` by running before src-b was required... The
    # planner below quotes only c1; src-b's words are too thin to ground, so the
    # job asks instead of pinning a recipe verify would reject.
    thin = []
    clock = 0.0
    for token in ("one", "two", "three", "four", "five", "six"):
        thin.append({"text": token, "start_s": round(clock, 3), "end_s": round(clock + 0.02, 3)})
        clock += 0.05

    def load_words(candidate):
        if candidate.media_id == "src-b":
            return thin, "en"
        return _words(), "en"

    with pytest.raises(job_module.SpeechMontageClarification, match="spoken line") as info:
        job_module.run_phone_speech_montage_job(
            JOB_ID,
            world.snapshot,
            world.candidates,
            ownership_epoch=3,
            run_planner=lambda _input: _plan(
                {"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"}
            ),
            load_words=load_words,
        )
    assert "src-b" not in str(info.value)
    assert world.db.commits == 0

    # A recipe that still reaches the verifier with the wrong audible set names
    # the ids and does not invite rebuilding that same set.
    contract = _contract(world, original_audio="require", audio_source_ids=("talk",))
    assert _run(
        world, _plan({"kind": "speech", "clip_ref": "c1", "quote": "never rush a good espresso"})
    )
    recipe = device_status(world.job, "speech_montage").request.recipe
    for track in recipe.tracks:
        for clip in track.clips:
            clip.volume = 0.0
    source_audio = _source_audio(world)
    with pytest.raises(AudioChoiceError) as mismatch:
        verify_phone_recipe(contract, recipe, source_audio=source_audio)
    assert mismatch.value.alternative == AUDIO_SOURCE_CHOICE
    assert mismatch.value.alternative != _PHONE_REPAIR
    assert str(mismatch.value) == AUDIO_SOURCE_MISMATCH
    assert mismatch.value.expected_audio_source_ids == ("talk",)
    assert mismatch.value.actual_audible_source_ids == ()
    assert mismatch.value.field_path == "montage_audio.source_media_ids[]"


def test_phone_plan_failed_trace_records_audio_source_ids_only(monkeypatch):
    from app.services.creator_render_contract import AudioChoiceError
    from app.tasks.generative_build import _record_phone_plan_failure

    events = []
    monkeypatch.setattr(
        "app.services.pipeline_trace.record_pipeline_event",
        lambda stage, event, data: events.append((stage, event, data)),
    )
    _record_phone_plan_failure(
        AudioChoiceError(
            "This edit couldn't keep the confirmed camera-audio sources.",
            field="audio_source_ids",
            decline_reason="evidence_missing",
            field_path="montage_audio.source_media_ids[]",
            alternative=(
                "Tell me which confirmed clip should keep its sound, "
                "or say I can leave one of them out."
            ),
            expected_audio_source_ids=("talk", "src-b"),
            actual_audible_source_ids=("talk",),
        ),
        failure_reason="phone_plan_unsupported",
        kind="plan_defect",
        retry_in_s=None,
    )
    assert len(events) == 1
    stage, event, data = events[0]
    assert stage == "assembly" and event == "phone_plan_failed"
    assert data["expected_audio_source_ids"] == ["talk", "src-b"]
    assert data["actual_audible_source_ids"] == ["talk"]
    assert "espresso" not in str(data)
    assert "transcript" not in str(data)

    events.clear()
    _record_phone_plan_failure(
        RuntimeError("boom"),
        failure_reason="phone_plan_failed",
        kind="bug",
        retry_in_s=None,
    )
    assert "expected_audio_source_ids" not in events[0][2]


def test_existing_cutaways_reopen_with_real_picture_slots_and_source_sentences(world, monkeypatch):
    from app.kria.drafts import bootstrap_editor_payload
    from app.routes.generative_jobs import dispatch_get_timeline

    assert _run(
        world,
        _plan(
            {"kind": "montage", "duration_s": 3.0},
            {
                "kind": "speech",
                "clip_ref": "c1",
                "quote": "never rush a good espresso",
                "visual": "cutaways",
            },
            {
                "kind": "speech",
                "clip_ref": "c1",
                "quote": "changed my whole morning routine",
                "visual": "speaker",
            },
        ),
    )
    job = world.job
    job.all_candidates = {"clip_paths": list(reversed(world.candidates["clip_paths"]))}
    job.assembly_plan["variants"][0].pop("ai_timeline", None)
    timeline = dispatch_get_timeline(job, "speech_montage", sign_url=lambda *_: None)
    slots = bootstrap_editor_payload(job, "speech_montage", "gen-1")["sections"]["timeline_slots"]
    assert len(slots) == len(timeline["slots"]) > 2
    assert slots[-1]["clip_index"] == 3
    assert slots[-1]["source_audio_volume"] == 1
    assert slots[0]["source_audio_volume"] == 0
    assert all(s["clip_index"] != 3 for s in slots[:-1])
    segment = {"start_s": 0.5, "end_s": 1.4, "text": "To you both"}
    world.assignments[0]["analysis"]["understanding"]["speech"]["segments"] = [segment]
    from app.routes.generative_jobs import _attach_montage_sentences

    _attach_montage_sentences(job, timeline, world.assignments)
    assert timeline["clips"][3]["speech_segments"] == [segment]
    assert all(not c.get("speech_segments") for c in timeline["clips"][:3])

    from app.services.client_protocol import (
        SPEECH_MONTAGE_EDITOR_PROTOCOL,
        clear_request_context,
        set_client_protocol,
    )
    from app.services.kria_editor_ops import build_editor_snapshot, compile_editor_ops
    from tests.routes.test_editor_commit import _arm_every_editor_lane

    _arm_every_editor_lane(monkeypatch)
    start = slots[-1]["in_s"]
    segment.update(start_s=start + 0.1, end_s=start + 0.6)
    variant = job.assembly_plan["variants"][0]
    set_client_protocol(SPEECH_MONTAGE_EDITOR_PROTOCOL)
    try:
        view = build_editor_snapshot(
            job, variant, clip_context={"montage_assignments": world.assignments}
        )
        choices = view["montage_captions"]
        assert [line["position"] for line in choices.values()] == [len(slots)]
        assert view["slots"][-1]["seen"]["text"] == "me talking"
        draft = compile_editor_ops(
            job,
            variant,
            [{"op": "caption_clips", "target_ids": list(choices)}],
            montage_captions=choices,
        )
        assert draft.payload.text_elements[-1]["text"] == "To you both"
    finally:
        clear_request_context()


def test_speech_montage_save_keeps_photos_and_voice_while_changing_the_cut(world, monkeypatch):
    from app.routes import generative_jobs as gj
    from app.services.client_protocol import (
        SPEECH_MONTAGE_EDITOR_PROTOCOL,
        clear_request_context,
        set_client_protocol,
    )
    from app.services.device_render import device_status
    from app.services.phone_voiceover_cut_editor import phone_voiceover_cut_editable
    from tests.routes.test_editor_commit import _arm_every_editor_lane

    _arm_every_editor_lane(monkeypatch)
    _prod_phone_with_photos(world, monkeypatch)
    assert _run(
        world,
        _plan(
            {"kind": "montage", "duration_s": 6.0, "cut_s": 1.5},
            {
                "kind": "speech",
                "clip_ref": "c1",
                "quote": "never rush a good espresso",
                "visual": "cutaways",
            },
            {"kind": "montage", "duration_s": 6.0, "cut_s": 1.5},
        ),
    )
    job = world.job
    job.content_plan_item_id = None
    job.mode = "content_plan"
    job.all_candidates = world.candidates
    key = "speech_montage"
    variant = job.assembly_plan["variants"][0]
    before = device_status(job, key).request.recipe
    assert any(t.id == "subtitled-fullscreen" for t in before.tracks)
    try:
        set_client_protocol(SPEECH_MONTAGE_EDITOR_PROTOCOL - 1)
        assert not gj._editor_capabilities(job, variant)["timeline"]
        assert not gj._editor_capabilities(job, variant)["text_elements"]
        set_client_protocol(SPEECH_MONTAGE_EDITOR_PROTOCOL)
        locked = {**variant, "text_elements": [{"source_params": {"read_only": True}}]}
        assert not gj._editor_capabilities(job, locked)["timeline"]
        assert phone_voiceover_cut_editable(job, variant)
        assert gj._editor_capabilities(job, variant)["timeline"]
        assert gj._editor_capabilities(job, variant)["text_elements"]
        timeline = gj.dispatch_get_timeline(job, key, sign_url=lambda *_: None)
        slots = timeline["slots"]
        slots[0]["in_s"] = 1.0
        gj.prepare_editor_commit(
            job,
            key,
            gj.EditorCommitRequest(
                base_generation=gj.variant_render_baseline(variant),
                timeline_slots=slots,
                text_elements=[
                    {"id": "toast", "start_s": 0.3, "end_s": 1.3, "text": "To you both"}
                ],
            ),
            user_id="owner",
            plan_item_id="item",
        )
        after = device_status(job, key).request.recipe
        assert next(t for t in after.tracks if t.id == "speech-montage").clips[0].source_start == 1
        assert [t for t in after.tracks if t.id != "speech-montage"] == [
            t for t in before.tracks if t.id != "speech-montage"
        ]
        assert after.text_layers
        reopened = gj.dispatch_get_timeline(job, key, sign_url=lambda *_: None)
        assert reopened["slots"][0]["in_s"] == 1
        saved = job.assembly_plan["variants"][0]
        baseline = gj.editor_deletion_timeline(job, saved)
        deletion = gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(saved),
            editor_state_version=1,
            deletions=[{"kind": "clip", "id": baseline[-1]["slot_id"]}],
        )
        normalized = gj.normalize_editor_deletion_request(job, key, deletion)
        gj.prepare_editor_commit(job, key, normalized, user_id="owner", plan_item_id="item")
        shortened = device_status(job, key).request.recipe
        assert len(shortened.tracks[0].clips) == len(baseline) - 1
        assert [t for t in shortened.tracks if t.kind == "audio"] == [
            t for t in before.tracks if t.kind == "audio"
        ]
        assert shortened.text_layers == after.text_layers
    finally:
        clear_request_context()
