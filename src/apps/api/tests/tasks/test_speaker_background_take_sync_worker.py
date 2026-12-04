"""KRI-1752: a take-synced background through the real phone Talking worker and compiler.

The strategy names the movie the phone baked (``take_synced``); speech cleanup cuts the take.
Same harness as the KRI-1162 speech-cut test. Failure list:
`docs/reviews/kri-1752-background-pause-failure-modes.md` (rules 1, 4, 9, 10, 22, 23, 28, 29).
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.services.client_protocol import clear_request_context
from app.tasks import generative_build as gb
from tests.tasks.test_kri841_talking_ending_clip import (
    BITE,
    BITE_S,
    OBLEA,
    _bind,
    _offline,  # noqa: F401 - autouse fixture the harness needs
    _pool_rows,
    _recipe,
)
from tests.tasks.test_phone_subtitled_narrated_dispatch import (
    DURATION,
    _enable_beats,
    _raw_preflight_snapshot,
    _setup_subtitled,
)

# The harness cuts 0.54 s and 1.9 s out of a 6.5 s take. The pool video (6.4 s) stands in for
# the baked movie: a tenth of a second short, as an encoder may leave it.
CUT_S = DURATION - (0.54 + 1.9)


def _render(monkeypatch, background, *, cut=True, pause=True, windows_token=True):
    job, snapshot, _session, binding = _setup_subtitled(monkeypatch, duration_s=DURATION)
    if cut:
        snapshot["speech_cleanup_contract"] = "required_v1"
        snapshot["_speech_cleanup_internal"] = {
            "preflight_snapshot": _raw_preflight_snapshot(storage_path=binding.proxy_path)
        }
    import app.services.phone_overlay_grounding as ogm
    import app.services.phone_reaction_grounding as rgm
    import app.services.phone_visuals as phone_visuals_mod

    _enable_beats(monkeypatch, extra_features=("visualVideos", "authoredText"))
    monkeypatch.setattr(phone_visuals_mod, "bind_phone_visual_assets", _bind)
    monkeypatch.setattr(ogm, "_load_ready_pool_assets", lambda *a, **k: _pool_rows())
    monkeypatch.setattr(rgm, "_load_ready_pool_assets", lambda *a, **k: _pool_rows())
    clear_request_context()
    monkeypatch.setattr(settings, "speaker_background_enabled", True)
    monkeypatch.setattr(settings, "speaker_background_pause_enabled", pause)
    features = [*gb.settings.phone_render_verified_features, "speakerBackground"]
    if windows_token:
        features.append("speakerBackgroundWindows")
    monkeypatch.setattr(gb.settings, "phone_render_verified_features", features)
    job.all_candidates["creator_strategy"] = {
        "edit_format": "subtitled",
        "audio_strategy": "original_audio",
        "background_media": background,
    }
    gb._run_phone_subtitled_job(str(job.id), snapshot, job.all_candidates, ownership_epoch=3)
    return job


def _movie(**extra):
    return {"media_id": f"asset-{BITE}", **extra}


def _take_time_at(recipe, output_s: float) -> float:
    """The take time the speaker's own picture shows at ``output_s``."""
    main = next(track for track in recipe.tracks if track.id == "subtitled")
    for clip in main.clips:
        if (
            clip.timeline_start - 1e-6
            <= output_s
            < clip.timeline_start + clip.source_duration - 1e-6
        ):
            return clip.source_start + (output_s - clip.timeline_start)
    raise AssertionError(f"no speaker picture at {output_s}")


def _assert_movie_stays_with_the_speaker(recipe) -> None:
    movie = [w for w in recipe.speaker_background.windows if w.asset_id == f"visual-{BITE}"]
    assert movie, "the movie must be laid as windows"
    for window in movie:
        length = window.end - window.start
        # Held back only when the movie is too short to play the whole stretch from there.
        expected = min(_take_time_at(recipe, window.start), BITE_S - length)
        assert window.source_start == pytest.approx(expected, abs=1e-6)


def _lane_receipt(job) -> dict:
    return job.assembly_plan["variants"][0]["phone_lane_receipt"]


def test_after_speech_cuts_the_movie_still_plays_with_the_words(monkeypatch):
    job = _render(monkeypatch, _movie(take_synced=True))

    recipe = _recipe(job)
    assert recipe.duration == pytest.approx(CUT_S, abs=1e-3)
    windows = recipe.speaker_background.windows
    assert len(windows) == 3, "one window per kept stretch"
    assert windows[0].start == 0.0 and windows[-1].end == pytest.approx(recipe.duration)
    _assert_movie_stays_with_the_speaker(recipe)
    # The creator still has one background, so the reply says nothing about several.
    assert "background" in _lane_receipt(job)["applied"]
    assert "background" not in _lane_receipt(job)
    assert _lane_receipt(job)["dropped"] == []


def test_the_alignment_check_rejects_a_movie_left_on_output_time(monkeypatch):
    """Wrong-content control: same windows, same order and lengths, but the wrong frames."""
    recipe = _recipe(_render(monkeypatch, _movie(take_synced=True)))
    layer = recipe.speaker_background
    drifted = [w.model_copy(update={"source_start": w.start}) for w in layer.windows]
    wrong = recipe.model_copy(
        update={"speaker_background": layer.model_copy(update={"windows": drifted})}
    )

    with pytest.raises(AssertionError):
        _assert_movie_stays_with_the_speaker(wrong)


def test_another_photo_in_a_sequence_wins_and_the_movie_fills_around_it(monkeypatch):
    job = _render(
        monkeypatch,
        _movie(
            take_synced=True,
            sequence=[{"media_id": f"asset-{BITE}"}, {"media_id": f"asset-{OBLEA}"}],
            cadence_s=2.0,
        ),
    )

    recipe = _recipe(job)
    windows = recipe.speaker_background.windows
    photo = [w for w in windows if w.asset_id == f"visual-{OBLEA}"]
    assert [(w.start, w.end) for w in photo] == [(pytest.approx(2.0), pytest.approx(CUT_S))]
    _assert_movie_stays_with_the_speaker(recipe)
    receipt = _lane_receipt(job)["background"]
    assert receipt["media"] == 2
    assert "unshown" not in receipt, "the movie named in the sequence is on screen"


def test_with_nothing_cut_the_movie_just_plays_from_the_start(monkeypatch):
    marked = _recipe(_render(monkeypatch, _movie(take_synced=True), cut=False))
    unmarked = _recipe(_render(monkeypatch, _movie(), cut=False))

    assert marked.speaker_background.windows is None
    assert marked.model_dump_json() == unmarked.model_dump_json()


def test_a_sequence_naming_the_movie_again_does_not_restart_it(monkeypatch):
    job = _render(
        monkeypatch,
        _movie(take_synced=True, sequence=[{"media_id": f"asset-{BITE}"}], cadence_s=2.0),
        cut=False,
    )

    assert _recipe(job).speaker_background.windows is None


@pytest.mark.parametrize("closed", ["pause_flag", "windows_token"])
def test_a_closed_gate_renders_exactly_the_unmarked_background(monkeypatch, closed):
    gate = {"pause": closed != "pause_flag", "windows_token": closed != "windows_token"}
    marked = _render(monkeypatch, _movie(take_synced=True), **gate)
    unmarked = _render(monkeypatch, _movie(), **gate)

    assert _recipe(marked).speaker_background.windows is None
    assert _recipe(marked).model_dump_json() == _recipe(unmarked).model_dump_json()
    assert _lane_receipt(marked) == _lane_receipt(unmarked)


def test_an_unmarked_video_is_untouched_by_a_cut_with_the_gate_open(monkeypatch):
    job = _render(monkeypatch, _movie())

    assert _recipe(job).speaker_background.windows is None


def test_the_editor_can_save_the_windows_it_is_given_back(monkeypatch):
    """Rule 30: the editor reads the pinned recipe and echoes the windows on Save."""
    from app.routes import generative_jobs as gj
    from app.services.phone_sources import PHONE_VISUALS_FIELD, PhoneVisualBinding
    from app.services.phone_subtitled_editor import lanes_from_recipe, speaker_background_document

    job = _render(monkeypatch, _movie(take_synced=True))
    visuals = tuple(
        PhoneVisualBinding.model_validate(row) for row in job.assembly_plan[PHONE_VISUALS_FIELD]
    )
    background = lanes_from_recipe(_recipe(job), visuals=visuals).background
    document = speaker_background_document(background)

    requested = gj.EditorCommitSpeakerBackground.model_validate(document)

    assert len(requested.windows) == 3
    gj._validate_speaker_background_windows(requested, job.assembly_plan)
