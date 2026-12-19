"""The photo card's answer, through the real unified writer and the phone recipe.

Fourteen clips and three Visuals photos go through `_run_generative_job` (the harness of
`test_unified_montage_dispatch.py`: real unified writer, real phone recipe). The brief is what the
server records from a tap on the card (`photo_placement_updates`), so a drift between the answer
path and the writer shows here. "Photo 2 on top" must give exactly one timed card (photo 2) and
two full-screen stills (photos 1 and 3); "None" must give three stills and no card lane.

Failure modes written first:

* the tapped photo is drawn full screen, or an untapped one becomes a card;
* a card photo also plays in the story track (a duplicate);
* a still photo is dropped from the story track;
* "None" pins a card lane, or drops a photo;
* the photo the plan drew as a card cannot come back full screen because the revision's source
  list never held it (it is listed ``fixed_overlay``, or a Save refuses the cut it asks for);
* an edit whose imports were indexed before card photos had a place in the list keeps opening
  (the card photo stays ``fixed_overlay``) instead of failing its source catalog check.
"""

from __future__ import annotations

import uuid

import pytest

from app.kria.brief import apply_updates
from app.kria.photo_placement_ask import PhotoOverlayAnswer, photo_placement_updates
from app.pipeline.unified_montage import UnifiedClip
from app.services import phone_visuals
from app.services.device_render import device_status
from app.services.phone_sources import PhoneVisualBinding
from app.tasks import generative_build as gb
from tests.services import test_phone_visuals as stills
from tests.tasks.test_unified_montage_dispatch import harness  # noqa: F401  (fixture)

IDS = (
    "5b3f6a1e-8f1c-4c55-9a8e-2f7d1c9b0a11",
    "6c4a7b2f-9a2d-4d66-8b9f-3a8e2d0c1b22",
    "7d5b8c3a-0b3e-4e77-9ca0-4b9f3e1d2c33",
)
MANIFEST = tuple(f"asset-{photo_id}" for photo_id in IDS)


def _photos(job) -> list[UnifiedClip]:
    return [
        UnifiedClip(
            media_id=photo_id,
            proxy_path=f"users/{job.user_id}/plan/{job.content_plan_item_id}/pool/p{i}.jpg",
            generation="17",
            duration_s=0.0,
            lane="asset",
            kind="image",
            manifest_id=f"asset-{photo_id}",
            aspect=4 / 3,
        )
        for i, photo_id in enumerate(IDS)
    ]


def _render(harness, monkeypatch, answer: PhotoOverlayAnswer):  # noqa: F811
    from tests._prod_profile import PROD_VERIFIED_FEATURES

    brief = apply_updates(
        None, photo_placement_updates(answer, None), source_turn_id="1", creator_text="x"
    )
    job, _snapshot, session, *_ = harness(brief=brief)
    monkeypatch.setattr(gb.settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))
    monkeypatch.setattr(gb.settings, "phone_timed_cards_enabled", True, raising=False)
    monkeypatch.setattr(gb.settings, "media_overlays_enabled", True)
    photos = _photos(job)
    monkeypatch.setattr(gb, "_load_unified_montage_visuals", lambda *_a, **_k: photos)
    # The pool rows the timed-card lane binds its cards from, pinned by (path, generation).
    session.get.return_value = job
    session.execute.return_value.scalars.return_value.all.return_value = [
        stills.photo_row(
            id=uuid.UUID(photo.media_id),
            plan_item_id=job.content_plan_item_id,
            user_id=job.user_id,
            gcs_path=photo.proxy_path,
            gcs_generation=photo.generation,
            source_filename="p.jpg",
            duration_s=None,
            aspect=None,
            analysis={},
        )
        for photo in photos
    ]
    stills.fake_storage(
        monkeypatch, {(p.proxy_path, p.generation): stills.PHOTO_BYTES + b"x" for p in photos}
    )

    def bind(_open, *, job_id, story_timeline, kinds):  # noqa: ANN001, ANN202
        return tuple(
            PhoneVisualBinding(
                media_id=photo.media_id,
                gcs_path=photo.proxy_path,
                generation=photo.generation,
                sha256="b" * 64,
                byte_count=2048,
                kind="image",
            )
            for photo in photos
        )

    monkeypatch.setattr(phone_visuals, "bind_phone_visuals", bind)
    gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device"
    return job


def _lanes(job) -> tuple[set[str], list[str]]:
    recipe = device_status(job, "guided_story").request.recipe
    story = next(track for track in recipe.tracks if track.id == "story")
    cards = next((track for track in recipe.tracks if track.id == "subtitled-overlays"), None)
    return (
        {clip.source_asset_id for clip in story.clips},
        [clip.source_asset_id for clip in cards.clips] if cards is not None else [],
    )


def test_photo_two_on_top_gives_one_timed_card_and_two_stills(harness, monkeypatch):  # noqa: F811
    job = _render(
        harness,
        monkeypatch,
        PhotoOverlayAnswer(overlay_ids=(MANIFEST[1],), sequence_ids=(MANIFEST[0], MANIFEST[2])),
    )

    story, cards = _lanes(job)
    assert cards == [f"visual-{IDS[1]}"]
    assert {f"visual-{IDS[0]}", f"visual-{IDS[2]}"} <= story
    assert f"visual-{IDS[1]}" not in story
    record = job.assembly_plan["unified_montage"]
    assert [pin["media_id"] for pin in record["photo_overlay_pins"]] == [IDS[1]]


def test_a_none_answer_gives_three_stills_and_no_card_lane(harness, monkeypatch):  # noqa: F811
    job = _render(harness, monkeypatch, PhotoOverlayAnswer(overlay_ids=(), sequence_ids=MANIFEST))

    story, cards = _lanes(job)
    assert cards == []
    assert {f"visual-{photo_id}" for photo_id in IDS} <= story


@pytest.mark.parametrize("on_top", [(0,), (0, 2), (0, 1, 2)])
def test_each_tapped_photo_is_a_card_and_each_other_photo_is_a_still(
    harness,  # noqa: F811
    monkeypatch,
    on_top,
):
    answer = PhotoOverlayAnswer(
        overlay_ids=tuple(MANIFEST[i] for i in on_top),
        sequence_ids=tuple(MANIFEST[i] for i in range(3) if i not in on_top),
    )
    job = _render(harness, monkeypatch, answer)

    story, cards = _lanes(job)
    assert sorted(cards) == sorted(f"visual-{IDS[i]}" for i in on_top)
    for i in range(3):
        assert (f"visual-{IDS[i]}" in story) is (i not in on_top)


def test_the_photo_the_plan_drew_as_a_card_comes_back_full_screen_through_the_real_save(
    harness,  # noqa: F811
    monkeypatch,
):
    from app.config import settings
    from app.routes import generative_jobs as gj
    from app.services.kria_editor_ops import build_editor_snapshot, compile_editor_ops

    job = _render(
        harness,
        monkeypatch,
        PhotoOverlayAnswer(overlay_ids=(MANIFEST[1],), sequence_ids=(MANIFEST[0], MANIFEST[2])),
    )
    for flag in (
        "guided_story_editor_v2_enabled",
        "kria_guided_timeline_ops",
        "phone_timed_cards_enabled",
        "media_overlays_enabled",
    ):
        monkeypatch.setattr(settings, flag, True, raising=False)
    variant = job.assembly_plan["variants"][0]
    assert _lanes(job)[1] == [f"visual-{IDS[1]}"]
    assert {"media_id": IDS[1], "placement": "overlay"} in build_editor_snapshot(job, variant)[
        "timed_overlay_repair"
    ]["photos"]

    back = compile_editor_ops(
        job,
        variant,
        [{"op": "set_photo_placement", "placement": "full_screen", "media_ids": [IDS[1]]}],
    )
    gj.prepare_editor_commit(job, "guided_story", back.payload)

    story, cards = _lanes(job)
    assert cards == []
    assert {f"visual-{photo_id}" for photo_id in IDS} <= story


def test_an_edit_with_earlier_imports_still_opens_and_keeps_the_card_photo_fixed(
    harness,  # noqa: F811
    monkeypatch,
):
    from app.routes import generative_jobs as gj
    from app.services.kria_editor_ops import build_editor_snapshot
    from app.services.phone_editor_sources import EDITOR_SOURCES_FIELD

    job = _render(
        harness,
        monkeypatch,
        PhotoOverlayAnswer(overlay_ids=(MANIFEST[1],), sequence_ids=(MANIFEST[0], MANIFEST[2])),
    )
    variant = job.assembly_plan["variants"][0]
    listed = gj._guided_v2_revision(job, variant)["sources"]
    assert listed[-1]["media_id"] == IDS[1]
    before = len(listed)
    variant[EDITOR_SOURCES_FIELD] = {
        "imports": {},
        "sources": [
            {
                "media_id": "imported-before",
                "lane": "asset",
                "gcs_path": "users/u/plan/i/pool/x.jpg",
                "generation": "3",
                "kind": "image",
                "duration_s": None,
                "source_index": before - 1,
                "status": "ready",
            }
        ],
    }
    revision = gj._guided_v2_revision(job, variant)
    assert revision is not None
    assert {"media_id": IDS[1], "placement": "fixed_overlay"} in build_editor_snapshot(
        job, variant
    )["timed_overlay_repair"]["photos"]
