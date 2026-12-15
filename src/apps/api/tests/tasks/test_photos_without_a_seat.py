"""A photo the creator picked is never silently dropped by a speech-driven writer.

Through the REAL dispatcher fork (`_run_generative_job_impl`); only the render entries are
replaced by recorders (`Harness`). The voiceover montage and voice-behind-footage writers seat
each photo as a full-screen still (it takes picture time and adds none, so the voice stays
whole; the recipes are asserted in `tests/tasks/test_phone_montage_dispatch.py` and
`tests/services/test_phone_voice_behind_footage_job.py`); the speech-excerpt writer has its own
test beside them (`tests/services/test_phone_speech_montage_job.py`). Where the phone cannot
draw that still, the job refuses visibly instead.

Failure modes written first:

* the writer is refused over photos the phone CAN seat (the PR 1 refusal this replaces);
* the writer runs and publishes a recipe with no photo while the creator picked two (silent drop);
* the refusal names no way forward (the creator reads a bare "unsupported");
* a creator who said "videos only" is refused over photos they do not want;
* a photo the strategy itself places as a timed card (a seat the voiceover writer does have)
  is refused anyway;
* the refusal fires for a job with no photo at all;
* a Visuals video (the writers seat no video: it brings its own sound and source window) is
  dropped from the finished edit while the phone CAN draw stills (the photo check returns early);
* a video the strategy seats as a timed card, or the strategy's own pick leaves out, is refused;
* the dispatch gate and the worker disagree on a video;
* a real approved voiceover plan (the policy's own output, which keeps `media_scope` unset beside
  a list of own clips) is refused over a Visuals video it never picked, a new failure for a plan
  that told the creator nothing was lost;
* a card-seated visual on a writer that compiles no timed cards (excerpt, voice-behind-footage)
  is treated as seated and dropped.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.kria.brief import BriefRequirement, CreativeBrief
from app.tasks import generative_build as gb
from tests.tasks.test_route_shadow_dispatch import Harness, _job, _strategy
from tests.tasks.test_voice_behind_footage_dispatch import VOICE_STRATEGY

# The Harness stubs the pool loader; these cases drive the real one over a faked row query.
_REAL_VISUALS_LOADER = gb._load_unified_montage_visuals

PHOTO_IDS = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222")
VIDEO_ID = "33333333-3333-4333-8333-333333333333"


def _photo_rows(job) -> list:
    return [
        SimpleNamespace(
            id=photo_id,
            kind="image",
            status="ready",
            gcs_path=f"users/u/plan/i/pool/{photo_id}.jpg",
            gcs_generation="17",
            duration_s=0.0,
            analysis={},
            capture=None,
            aspect=1.0,
            source_filename="",
            user_context="",
            content_hash=None,
        )
        for photo_id in PHOTO_IDS
    ]


def _video_row() -> SimpleNamespace:
    return SimpleNamespace(
        id=VIDEO_ID,
        kind="video",
        status="ready",
        gcs_path=f"users/u/plan/i/pool/{VIDEO_ID}.mp4",
        gcs_generation="17",
        duration_s=6.0,
        analysis={},
        capture=None,
        aspect=0.5625,
        source_filename="",
        user_context="",
        content_hash=None,
    )


def _can_draw_stills(monkeypatch) -> None:
    from app.config import settings
    from tests._prod_profile import PROD_VERIFIED_FEATURES

    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))


def _world(
    monkeypatch,
    job,
    *,
    photos: bool = True,
    video: bool = False,
    brief: CreativeBrief | None = None,
):
    h = Harness(monkeypatch, job)
    session = Mock()

    @contextmanager
    def sessions():
        yield session

    monkeypatch.setattr(gb, "_sync_session", sessions)
    monkeypatch.setattr(gb, "_load_unified_montage_visuals", _REAL_VISUALS_LOADER)
    monkeypatch.setattr(gb, "_load_unified_montage_inputs", lambda _id: (job.user_id, [], brief))
    rows = [*(_photo_rows(job) if photos else []), *([_video_row()] if video else [])]
    monkeypatch.setattr(gb, "ready_visual_rows", lambda *_a, **_k: rows)
    failures: list[tuple] = []
    monkeypatch.setattr(gb, "_fail_job", lambda *a, **k: failures.append((a, k)) or True)
    monkeypatch.setattr(gb, "mark_failed_phase", lambda *_a: None)
    monkeypatch.setattr(gb, "_phone_rendering_globally_available", lambda: True)
    return h, failures


def _voiceover_job(**strategy):
    return _job(
        platform="phone",
        strategy=_strategy(audio_strategy="voiceover", **strategy),
        voiceover=True,
    )


def _voice_behind_footage_job():
    return _job(platform="phone", strategy=_strategy(**VOICE_STRATEGY))


def _videos_only() -> CreativeBrief:
    return CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(
                id="clips-only",
                kind="select",
                scope="global",
                description="video clips only",
                facts={"only_media_kind": "video"},
            )
        ],
    )


@pytest.mark.parametrize(
    ("make_job", "writer"),
    [
        (_voiceover_job, "_run_phone_voiceover_montage_job"),
        (_voice_behind_footage_job, "run_phone_voice_behind_footage_job"),
    ],
    ids=["voiceover-montage", "voice-behind-footage"],
)
def test_a_phone_that_cannot_draw_a_still_refuses_instead_of_dropping_the_photos(
    monkeypatch, make_job, writer
) -> None:
    h, failures = _world(monkeypatch, make_job())
    voice = h._recorder(writer, result=True)
    monkeypatch.setattr(f"app.services.phone_speech_montage_job.{writer}", voice, raising=False)
    monkeypatch.setattr(gb, writer, voice, raising=False)

    h.run()

    assert h.calls == [], "the writer must not run and publish an edit without the photos"
    [(_args, kwargs)] = failures
    assert kwargs["failure_reason"] == "phone_plan_unsupported"
    detail = kwargs["creator_detail"]
    assert "photo" in detail and "Visuals" in detail, detail


def test_a_creator_who_asked_for_videos_only_is_not_refused_over_photos(monkeypatch) -> None:
    h, failures = _world(monkeypatch, _voiceover_job(), brief=_videos_only())

    h.run()

    assert h.calls == ["_run_phone_voiceover_montage_job"]
    assert failures == []


def test_a_voiceover_montage_without_photos_runs(monkeypatch) -> None:
    h, failures = _world(monkeypatch, _voiceover_job(), photos=False)

    h.run()

    assert h.calls == ["_run_phone_voiceover_montage_job"]
    assert failures == []


def test_a_photo_the_voiceover_strategy_places_as_a_timed_card_is_not_refused(monkeypatch) -> None:
    cards = [
        {"card_id": f"card-{i}", "visual_id": f"asset-{photo_id}", "at_s": 1.0 + i, "hold_s": 1.5}
        for i, photo_id in enumerate(PHOTO_IDS)
    ]
    h, failures = _world(monkeypatch, _voiceover_job(timed_cards=cards))

    h.run()

    assert h.calls == ["_run_phone_voiceover_montage_job"]
    assert failures == []


@pytest.mark.parametrize(
    ("make_job", "writer"),
    [
        (_voiceover_job, "_run_phone_voiceover_montage_job"),
        (_voice_behind_footage_job, "run_phone_voice_behind_footage_job"),
    ],
    ids=["voiceover-montage", "voice-behind-footage"],
)
def test_a_phone_that_can_draw_a_still_runs_the_writer_over_the_photos(
    monkeypatch, make_job, writer
) -> None:
    _can_draw_stills(monkeypatch)
    h, failures = _world(monkeypatch, make_job())
    voice = h._recorder(writer, result=True)
    monkeypatch.setattr(f"app.services.phone_speech_montage_job.{writer}", voice, raising=False)
    monkeypatch.setattr(gb, writer, voice, raising=False)

    h.run()

    assert h.calls == [writer]
    assert failures == []


@pytest.mark.parametrize("capable", [False, True], ids=["cannot-draw", "can-draw"])
def test_the_gate_refuses_over_photos_only_where_the_phone_cannot_seat_them(
    monkeypatch, capable
) -> None:
    from app.tasks import content_plan_build as cpb

    if capable:
        _can_draw_stills(monkeypatch)
    job = _voiceover_job()
    item = SimpleNamespace(audio_mode="voiceover", voiceover_gcs_path="v/voice.m4a")
    monkeypatch.setattr(cpb, "_edit_asset_rows", lambda *_a, **_k: _photo_rows(job))

    refusal = cpb._photos_without_a_seat_refusal(Mock(), item, job, _strategy(), None)

    assert refusal == (None if capable else "guided_edit_bypass_unsafe")


WRITERS = [
    (_voiceover_job, "_run_phone_voiceover_montage_job"),
    (_voice_behind_footage_job, "run_phone_voice_behind_footage_job"),
]
WRITER_IDS = ["voiceover-montage", "voice-behind-footage"]


@pytest.mark.parametrize("can_draw", [False, True], ids=["cannot-draw", "can-draw"])
@pytest.mark.parametrize(("make_job", "writer"), WRITERS, ids=WRITER_IDS)
def test_a_visuals_video_refuses_the_job_whatever_the_phone_draws(
    monkeypatch, make_job, writer, can_draw
) -> None:
    if can_draw:
        _can_draw_stills(monkeypatch)
    h, failures = _world(monkeypatch, make_job(), photos=False, video=True)
    voice = h._recorder(writer, result=True)
    monkeypatch.setattr(f"app.services.phone_speech_montage_job.{writer}", voice, raising=False)
    monkeypatch.setattr(gb, writer, voice, raising=False)

    h.run()

    assert h.calls == [], "the writer must not publish an edit without the video"
    [(_args, kwargs)] = failures
    assert kwargs["failure_reason"] == "phone_plan_unsupported"
    detail = kwargs["creator_detail"]
    assert "video" in detail and "Visuals" in detail, detail


def test_a_video_the_voiceover_strategy_places_as_a_timed_card_is_not_refused(monkeypatch) -> None:
    _can_draw_stills(monkeypatch)
    cards = [{"card_id": "card-0", "visual_id": f"asset-{VIDEO_ID}", "at_s": 1.0, "hold_s": 1.5}]
    h, failures = _world(monkeypatch, _voiceover_job(timed_cards=cards), photos=False, video=True)

    h.run()

    assert h.calls == ["_run_phone_voiceover_montage_job"]
    assert failures == []


def test_a_video_the_plan_left_out_is_not_refused(monkeypatch) -> None:
    _can_draw_stills(monkeypatch)
    job = _voiceover_job(media_scope="selected", selected_media_ids=["clip-0", "clip-1"])
    h, failures = _world(monkeypatch, job, photos=False, video=True)

    h.run()

    assert h.calls == ["_run_phone_voiceover_montage_job"]
    assert failures == []


def test_a_photo_beside_a_video_is_still_seated_and_the_video_alone_is_refused(
    monkeypatch,
) -> None:
    _can_draw_stills(monkeypatch)
    h, failures = _world(monkeypatch, _voiceover_job(), photos=True, video=True)

    h.run()

    assert h.calls == []
    [(_args, kwargs)] = failures
    assert "video" in kwargs["creator_detail"]
    assert "photo" not in kwargs["creator_detail"]


@pytest.mark.parametrize("capable", [False, True], ids=["cannot-draw", "can-draw"])
@pytest.mark.parametrize(
    "route", ["speech_montage", "voice_behind_footage", "voiceover_montage"], ids=str
)
def test_the_gate_refuses_a_visuals_video_on_every_speech_route_whatever_the_phone_draws(
    monkeypatch, capable, route
) -> None:
    from app.services.render_route import ROUTE_STAMP_FIELD
    from app.tasks import content_plan_build as cpb

    if capable:
        _can_draw_stills(monkeypatch)
    job = _voiceover_job()
    job.assembly_plan = {**(job.assembly_plan or {}), ROUTE_STAMP_FIELD: {"route": route}}
    item = SimpleNamespace(audio_mode=None, voiceover_gcs_path=None)
    monkeypatch.setattr(cpb, "_edit_asset_rows", lambda *_a, **_k: [_video_row()])

    refusal = cpb._photos_without_a_seat_refusal(Mock(), item, job, _strategy(), None)

    assert refusal == "guided_edit_bypass_unsafe"


def test_the_gate_leaves_a_video_on_the_unified_montage_alone(monkeypatch) -> None:
    from app.services.render_route import ROUTE_STAMP_FIELD
    from app.tasks import content_plan_build as cpb

    job = _voiceover_job()
    job.assembly_plan = {
        **(job.assembly_plan or {}),
        ROUTE_STAMP_FIELD: {"route": "unified_montage"},
    }
    item = SimpleNamespace(audio_mode=None, voiceover_gcs_path=None)
    monkeypatch.setattr(cpb, "_edit_asset_rows", lambda *_a, **_k: [_video_row()])

    assert cpb._photos_without_a_seat_refusal(Mock(), item, job, _strategy(), None) is None


def _approved_voiceover_strategy(monkeypatch, **update) -> dict:
    """The strategy a real voiceover turn stores for a project with one Visuals video."""
    import copy

    from app.agents._schemas.creator_agent import CreativeStrategy
    from app.kria.strategy_policy import CheckedStrategy, check_strategy_for_runtime_v2
    from app.services import creator_capabilities as capabilities
    from tests._prod_profile import apply_prod_profile
    from tests.kria.test_kri598_voiceover_planner import CASE, OWN, PHOTO
    from tests.kria.test_kri598_voiceover_planner import _strategy as voiceover_strategy

    apply_prod_profile(monkeypatch)
    monkeypatch.setattr(capabilities.settings, "main_creator_agent_rollout_percent", 100)
    media = [m for m in copy.deepcopy(CASE["media"]) if m["media_id"] != PHOTO]
    media.append({"kind": "video", "label": None, "media_id": f"asset-{VIDEO_ID}", "duration_s": 6})
    manifest = capabilities.resolve_creator_manifest(
        item_id=CASE["item_id"],
        edit_format=CASE["edit_format"],
        has_voiceover=True,
        narration=CASE["narration"],
        media=media,
        phone_source_media_ids=OWN,
        phone_rendering_allowed=True,
        runs_guided_voiceover=False,
    )
    checked = check_strategy_for_runtime_v2(
        manifest,
        CreativeStrategy.model_validate(
            voiceover_strategy(reaction_beats=None, selected_media_ids=OWN, **update)
        ),
        ask_before_simplifying=True,
        requested_media={},
    )
    assert isinstance(checked, CheckedStrategy), getattr(checked, "question", None)
    return checked.strategy.model_dump(mode="json", exclude_none=True)


@pytest.mark.parametrize("media_scope", [None, "selected"], ids=["scope-unset", "scope-selected"])
def test_a_visuals_video_an_approved_voiceover_plan_never_picked_is_not_refused(
    monkeypatch, media_scope
) -> None:
    stored = _approved_voiceover_strategy(monkeypatch, media_scope=media_scope)
    assert VIDEO_ID not in " ".join(stored["selected_media_ids"])
    job = _job(platform="phone", strategy=stored, voiceover=True)
    h, failures = _world(monkeypatch, job, photos=False, video=True)
    _can_draw_stills(monkeypatch)

    h.run()

    assert h.calls == ["_run_phone_voiceover_montage_job"]
    assert failures == []


def test_a_voiceover_job_with_no_stored_strategy_is_refused_over_a_visuals_video(
    monkeypatch,
) -> None:
    job = _voiceover_job()
    job.all_candidates.pop("creator_strategy", None)
    h, failures = _world(monkeypatch, job, photos=False, video=True)
    _can_draw_stills(monkeypatch)

    h.run()

    assert h.calls == []
    [(_args, kwargs)] = failures
    assert "video" in kwargs["creator_detail"]


def test_a_card_names_a_video_on_a_writer_that_compiles_no_cards_is_still_refused(
    monkeypatch,
) -> None:
    _can_draw_stills(monkeypatch)
    cards = [{"card_id": "card-0", "visual_id": f"asset-{VIDEO_ID}", "at_s": 1.0, "hold_s": 1.5}]
    job = _job(platform="phone", strategy=_strategy(**VOICE_STRATEGY, timed_cards=cards))
    h, failures = _world(monkeypatch, job, photos=False, video=True)

    h.run()

    assert h.calls == []
    [(_args, kwargs)] = failures
    assert "video" in kwargs["creator_detail"]
