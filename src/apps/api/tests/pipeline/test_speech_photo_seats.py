"""A photo on a speech-driven phone montage takes picture time and adds none.

The three real compilers (voiceover montage, spoken-excerpt montage, voice-behind-footage) build
one recipe each; `seat_photo_cutaways` seats the creator's photos on it. The proof is the
recipe: audio identical, length identical, the picture lane untouched, N stills present.

Failure modes written first:

* the photos never reach the recipe (the refusal this replaces, or a silent drop): N stills != N;
* seating moves the voice: an audio track, the duration or a picture clip differs afterwards;
* a still covers a speaker's on-camera section (spoken-excerpt montage);
* stills overlap, open the edit (t = 0) or run into the last frames;
* a creator-owned hold is shortened to fit instead of refused;
* every photo lands in one clump at the start instead of between the footage;
* no footage to cover, or no room for a creator's hold, raises the creator-facing refusal.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.pipeline.phone_guided_plan import PhotosHaveNoSeat
from app.pipeline.phone_speech_montage_plan import (
    MAIN_TRACK_ID,
    VOICE_FOOTAGE_TRACK_ID,
    PhoneSpeechSection,
    VoiceWindow,
    compile_phone_speech_montage_plan,
    compile_phone_voice_behind_footage_plan,
)
from app.pipeline.phone_voiceover_montage_plan import compile_phone_voiceover_montage_plan
from app.pipeline.speech_photo_seats import (
    FULLSCREEN_TRACK_ID,
    place_photo_windows,
    seat_photo_cutaways,
    seated_photo_count,
)
from app.services.phone_rollout import phone_photo_cutaways_supported, validate_phone_pilot_recipe
from app.services.phone_sources import PhoneVisualBinding
from tests._prod_profile import PROD_VERIFIED_FEATURES
from tests.pipeline.test_phone_voiceover_montage_plan import _narration, fixture
from tests.services.test_phone_speech_montage_job import _binding


def _photo(index: int) -> PhoneVisualBinding:
    return PhoneVisualBinding(
        media_id=f"1111111{index}-1111-4111-8111-111111111111",
        gcs_path=f"users/u/plan/i/pool/photo-{index}.jpg",
        generation="7",
        sha256="e" * 64,
        byte_count=2048,
        kind="image",
    )


PHOTOS = (_photo(0), _photo(1))


@pytest.fixture(autouse=True)
def _prod_phone(monkeypatch) -> None:
    monkeypatch.setattr(settings, "phone_render_verified_features", list(PROD_VERIFIED_FEATURES))
    monkeypatch.setattr(settings, "media_overlays_enabled", True)


def _voiceover_recipe():
    decision, bindings = fixture()
    return compile_phone_voiceover_montage_plan(decision, bindings, narration=_narration()), (
        "montage"
    )


def _speech_recipe():
    speaker = _binding("talk", duration_s=40.0)
    broll = tuple(_binding(f"b{i}", duration_s=8.0, width=1920, height=1080) for i in range(4))
    sections = (
        PhoneSpeechSection(kind="montage", duration_s=6.0, cut_s=1.5),
        PhoneSpeechSection(
            kind="speech",
            speaker=speaker,
            source_start_s=0.0,
            source_end_s=6.0,
            visual="speaker",
            quote="q",
        ),
        PhoneSpeechSection(kind="montage", duration_s=6.0, cut_s=1.5),
    )
    recipe, _receipt = compile_phone_speech_montage_plan(sections, broll)
    return recipe, MAIN_TRACK_ID


def _voice_footage_recipe():
    picture = tuple(_binding(f"c{i}", duration_s=20.0) for i in range(5))
    recipe, _receipt = compile_phone_voice_behind_footage_plan(
        _binding("talk", duration_s=90.0),
        VoiceWindow(start_s=0.34, end_s=29.8),
        picture,
        duration_s=30.0,
    )
    return recipe, VOICE_FOOTAGE_TRACK_ID


WRITERS = pytest.mark.parametrize(
    ("make", "muted_only"),
    [
        pytest.param(_voiceover_recipe, False, id="voiceover-montage"),
        pytest.param(_speech_recipe, True, id="speech-excerpt-montage"),
        pytest.param(_voice_footage_recipe, False, id="voice-behind-footage"),
    ],
)


def _audio_tracks(recipe) -> list[dict]:
    return [t.model_dump(mode="json") for t in recipe.tracks if t.kind == "audio"]


def _picture(recipe, track_id: str) -> list[dict]:
    track = next(t for t in recipe.tracks if t.id == track_id)
    return [c.model_dump(mode="json") for c in track.clips]


def _stills(recipe) -> list:
    track = next(t for t in recipe.tracks if t.id == FULLSCREEN_TRACK_ID)
    return sorted(track.clips, key=lambda c: c.timeline_start)


@WRITERS
def test_the_photos_are_seated_and_the_voice_the_length_and_the_picture_lane_do_not_move(
    make, muted_only
) -> None:
    recipe, track = make()

    seated, receipt, _cards = seat_photo_cutaways(
        recipe, video_track_id=track, photos=PHOTOS, muted_only=muted_only
    )

    assert seated_photo_count(seated) == len(PHOTOS) == len(receipt)
    assert _audio_tracks(seated) == _audio_tracks(recipe), "audio changed"
    assert seated.duration == recipe.duration, "the edit's length moved"
    assert _picture(seated, track) == _picture(recipe, track), "the picture lane changed"
    assert seated.audio == recipe.audio
    validate_phone_pilot_recipe(seated, allow_editor_media=True)


@WRITERS
def test_stills_sit_between_the_footage_without_overlap_or_opening_the_edit(
    make, muted_only
) -> None:
    recipe, track = make()

    seated, _receipt, _cards = seat_photo_cutaways(
        recipe, video_track_id=track, photos=PHOTOS, muted_only=muted_only
    )

    stills = _stills(seated)
    placed = [(c.timeline_start, c.timeline_start + c.source_duration) for c in stills]
    assert placed[0][0] > 0, "a photo opens the edit"
    assert all(a_end <= b_start + 1e-6 for (_, a_end), (b_start, _) in zip(placed, placed[1:]))
    assert placed[-1][1] <= recipe.duration - 0.3 + 1e-6, "a photo runs into the last frames"
    assert placed[0][0] != placed[1][0]
    assert placed[1][0] - placed[0][1] > 0.5, "the photos are clumped, not spread"
    assert all(1.0 <= end - start <= 3.0 for start, end in placed)


def test_a_still_never_covers_the_speaker_while_they_talk() -> None:
    recipe, track = _speech_recipe()
    speaker = next(c for c in next(t for t in recipe.tracks if t.id == track).clips if c.volume > 0)
    speaking = (speaker.timeline_start, speaker.timeline_start + speaker.source_duration)

    seated, _receipt, _cards = seat_photo_cutaways(
        recipe, video_track_id=track, photos=PHOTOS, muted_only=True
    )

    for still in _stills(seated):
        start, end = still.timeline_start, still.timeline_start + still.source_duration
        assert end <= speaking[0] + 1e-6 or start >= speaking[1] - 1e-6, (start, end, speaking)


@WRITERS
def test_a_creator_owned_hold_is_kept_exactly(make, muted_only) -> None:
    recipe, track = make()

    seated, receipt, _cards = seat_photo_cutaways(
        recipe,
        video_track_id=track,
        photos=PHOTOS,
        holds={PHOTOS[1].media_id: 2.0},
        muted_only=muted_only,
    )

    lengths = {c.source_asset_id: c.source_duration for c in _stills(seated)}
    held = next(row for row in receipt if row["media_id"] == PHOTOS[1].media_id)
    assert held["hold_basis"] == "explicit"
    assert held["hold_s"] == pytest.approx(2.0, abs=1 / 30)
    assert sorted(lengths.values())[-1] == pytest.approx(2.0, abs=1 / 30)


def test_a_hold_that_fits_nowhere_is_refused_not_shortened() -> None:
    recipe, track = _voice_footage_recipe()

    with pytest.raises(PhotosHaveNoSeat, match="room"):
        seat_photo_cutaways(
            recipe, video_track_id=track, photos=PHOTOS, holds={PHOTOS[0].media_id: 25.0}
        )


def test_footage_the_voice_needs_on_screen_leaves_no_seat() -> None:
    recipe, track = _speech_recipe()
    only_speaker = recipe.model_copy(
        update={
            "tracks": [
                t.model_copy(update={"clips": [c for c in t.clips if c.volume > 0]})
                if t.id == track
                else t
                for t in recipe.tracks
            ]
        }
    )

    with pytest.raises(PhotosHaveNoSeat):
        seat_photo_cutaways(only_speaker, video_track_id=track, photos=PHOTOS, muted_only=True)


def test_many_photos_share_a_short_edit_by_giving_way_on_their_default_length() -> None:
    windows = place_photo_windows(
        [None] * 6, spans=[(0.0, 4.0), (4.0, 8.0), (8.0, 12.0)], timeline_end=12.0
    )

    assert len(windows) == 6
    assert all(b > a for a, b in windows)
    assert all(a2 >= b1 - 1e-6 for (_, b1), (a2, _) in zip(windows, windows[1:]))


@pytest.mark.parametrize("missing", ["visualBlocks", "stillImages", "alphaOverlay", "audioMix"])
def test_the_seat_needs_the_drawable_still_and_the_overlay_lane(monkeypatch, missing) -> None:
    assert phone_photo_cutaways_supported()
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [f for f in PROD_VERIFIED_FEATURES if f != missing],
    )

    assert not phone_photo_cutaways_supported()


def test_the_overlay_kill_switch_removes_the_seat(monkeypatch) -> None:
    monkeypatch.setattr(settings, "media_overlays_enabled", False)

    assert not phone_photo_cutaways_supported()
