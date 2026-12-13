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
* the refusal fires for a job with no photo at all.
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


def _can_draw_stills(monkeypatch) -> None:
    from app.config import settings
    from tests._prod_profile import PROD_VERIFIED_FEATURES

    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    monkeypatch.setattr(settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))


def _world(monkeypatch, job, *, photos: bool = True, brief: CreativeBrief | None = None):
    h = Harness(monkeypatch, job)
    session = Mock()

    @contextmanager
    def sessions():
        yield session

    monkeypatch.setattr(gb, "_sync_session", sessions)
    monkeypatch.setattr(gb, "_load_unified_montage_visuals", _REAL_VISUALS_LOADER)
    monkeypatch.setattr(gb, "_load_unified_montage_inputs", lambda _id: (job.user_id, [], brief))
    rows = _photo_rows(job) if photos else []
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
