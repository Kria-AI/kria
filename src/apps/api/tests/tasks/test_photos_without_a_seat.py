"""A photo the creator picked is never silently dropped by a writer that has no seat for it.

Through the REAL dispatcher fork (`_run_generative_job_impl`); only the render entries are
replaced by recorders (`Harness`). The voiceover montage and voice-behind-footage writers place
no full-screen still (a photo there would take picture time and add none, so the voice stays
whole); the speech-excerpt writer has its own test beside it
(`tests/services/test_phone_speech_montage_job.py`).

Failure modes written first:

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
def test_a_writer_with_no_seat_for_photos_refuses_instead_of_dropping_them(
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
