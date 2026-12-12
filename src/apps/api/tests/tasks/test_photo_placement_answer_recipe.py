"""The photo card's answer reaches the pinned phone recipe: one timed card, never more.

Through the real phone guided writer (`_run_phone_guided_job`), the same harness as
`test_phone_timed_cards_dispatch.py`, over one video and three Visuals photos. The brief holds
what the server records from a tap on the photo card (`photo_placement_updates`), never a hand
written fact, so a drift between the answer path and the writer shows here. (The harness stubs
the story planner, so the still cuts are asserted on the unified plan record in
`test_photo_per_photo_placement.py` / `test_photo_placement_question.py`.)

Failure modes written first:

* the tapped photo is not the card in the recipe, or an untapped one becomes a card;
* a card photo also stays in the story track (a duplicate);
* "None" still pins a card lane.
"""

from __future__ import annotations

import uuid

from app.kria.brief import apply_updates
from app.kria.photo_placement_ask import PhotoOverlayAnswer, photo_placement_updates
from app.pipeline.phone_timed_cards import TIMED_CARDS_FIELD
from app.pipeline.unified_montage import UnifiedClip, brief_view, plan_unified_montage
from app.tasks import generative_build as gb
from tests.services import test_phone_visuals as photos
from tests.tasks.test_phone_timed_cards_dispatch import _overlay_clips, _timed_setup

IDS = (
    photos.PHOTO_ID,
    "6c4a7b2f-9a2d-4d66-8b9f-3a8e2d0c1b22",
    "7d5b8c3a-0b3e-4e77-9ca0-4b9f3e1d2c33",
)
MANIFEST = tuple(f"asset-{photo_id}" for photo_id in IDS)


def _path(i: int) -> str:
    return f"users/{photos.USER_ID}/plan/{photos.ITEM_ID}/pool/photo-{i}.jpg"


def _generation(i: int) -> str:
    return str(70 + i)


def _pin_three_photos(monkeypatch, job_session):
    rows = [
        photos.photo_row(
            id=uuid.UUID(photo_id),
            gcs_path=_path(i),
            gcs_generation=_generation(i),
            source_filename=f"p{i}.jpg",
            duration_s=None,
            aspect=None,
            analysis={},
        )
        for i, photo_id in enumerate(IDS)
    ]
    job_session.execute.return_value.scalars.return_value.all.return_value = rows
    photos.fake_storage(
        monkeypatch,
        {(_path(i), _generation(i)): photos.PHOTO_BYTES + bytes([i]) for i in range(3)},
    )


def _record_for(answer: PhotoOverlayAnswer) -> dict:
    brief = apply_updates(
        None, photo_placement_updates(answer, None), source_turn_id="1", creator_text="x"
    )
    plan = plan_unified_montage(
        [
            UnifiedClip(
                media_id="source",
                proxy_path="synthetic/video.mp4",
                generation="1",
                duration_s=6,
                width=1080,
                height=1920,
            )
        ],
        brief_view(brief),
        visuals=[
            UnifiedClip(
                media_id=photo_id,
                manifest_id=f"asset-{photo_id}",
                proxy_path=_path(i),
                generation=_generation(i),
                duration_s=0,
                lane="asset",
                kind="image",
            )
            for i, photo_id in enumerate(IDS)
        ],
    )
    return plan.record()


def test_a_tap_on_photo_two_pins_exactly_that_photo_as_the_one_card(monkeypatch):
    job, snapshot, _cloud = _timed_setup(monkeypatch)
    with gb._sync_session() as session:
        _pin_three_photos(monkeypatch, session)
    record = _record_for(
        PhotoOverlayAnswer(overlay_ids=(MANIFEST[1],), sequence_ids=(MANIFEST[0], MANIFEST[2]))
    )
    snapshot["unified_montage"] = record
    job.assembly_plan["unified_montage"] = record

    gb._run_phone_guided_job(str(job.id), snapshot, ownership_epoch=3)

    recipe, clips = _overlay_clips(job)
    assert [clip.source_asset_id for clip in clips] == [f"visual-{IDS[1]}"]
    story = next(track for track in recipe.tracks if track.id == "story")
    assert f"visual-{IDS[1]}" not in {clip.source_asset_id for clip in story.clips}
    assert [row["media_id"] for row in job.assembly_plan["variants"][0][TIMED_CARDS_FIELD]] == [
        IDS[1]
    ]


def test_a_none_answer_pins_no_card_lane(monkeypatch):
    job, snapshot, _cloud = _timed_setup(monkeypatch)
    with gb._sync_session() as session:
        _pin_three_photos(monkeypatch, session)
    record = _record_for(PhotoOverlayAnswer(overlay_ids=(), sequence_ids=MANIFEST))
    snapshot["unified_montage"] = record
    job.assembly_plan["unified_montage"] = record

    gb._run_phone_guided_job(str(job.id), snapshot, ownership_epoch=3)

    _recipe, clips = _overlay_clips(job)
    assert clips == []
    assert not job.assembly_plan["variants"][0].get(TIMED_CARDS_FIELD)
