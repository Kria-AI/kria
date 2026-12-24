"""Mix a generated instrumental under original voice and crowd audio (KRI-1825).

Synthetic fixtures only. No provider is called.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from app.pipeline.instrumental_audio import (
    MIX_SAMPLE_RATE,
    MixRecipe,
    decode_mono,
    measure_instrumental,
    mix_instrumental_under_original,
    window_rms,
)
from app.services.fal_fake import fake_instrumental


def _tone(path: Path, *, duration_s: float, sample_rate: int, freq: float, amp: float) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate={sample_rate}:duration={duration_s}",
            "-af",
            f"volume={amp}",
            str(path),
        ],
        check=True,
        timeout=60,
    )


def test_mix_36s_instrumental_under_speech_and_crowd(tmp_path: Path) -> None:
    voice = tmp_path / "voice.wav"
    crowd = tmp_path / "crowd.wav"
    instrumental = tmp_path / "instrumental.mp3"
    mixed = tmp_path / "mixed.wav"
    original = tmp_path / "original.wav"
    _tone(voice, duration_s=36, sample_rate=22050, freq=180, amp=0.35)
    _tone(crowd, duration_s=36, sample_rate=44100, freq=90, amp=0.25)
    instrumental.write_bytes(fake_instrumental(36, sample_rate=48000, bpm=120))

    measured = measure_instrumental(instrumental)
    assert measured.duration_s >= 35.0
    assert measured.sample_rate == 48000
    assert measured.tempo_bpm is not None
    assert 100 <= measured.tempo_bpm <= 140
    assert len(measured.beat_times_s) >= 8

    locked = [0.0, 8.0, 20.0, 35.0]
    recipe = MixRecipe(
        volume=0.4,
        fade_in_s=0.15,
        fade_out_s=0.4,
        speech_duck_gain=0.25,
        speech_windows=[(4.0, 8.0), (22.0, 26.0)],
        locked_cuts_s=locked,
        picture_duration_s=36.0,
        trim_end_s=36.0,
    )
    result = mix_instrumental_under_original(
        voice_path=voice,
        crowd_path=crowd,
        instrumental_path=instrumental,
        recipe=recipe,
        output_path=mixed,
        measured=measured,
    )
    assert abs(result.duration_s - 36.0) <= 0.05
    assert result.sample_rate == MIX_SAMPLE_RATE
    assert result.peak <= 0.99
    assert result.recipe["locked_cuts_s"] == locked
    assert result.original_preserved is False
    assert "stems" not in result.recipe

    ducked = window_rms(mixed, 4.2, 7.8)
    open_bed = window_rms(mixed, 10.0, 14.0)
    assert ducked < open_bed

    silent = tmp_path / "silent.wav"
    _tone(silent, duration_s=36, sample_rate=48000, freq=180, amp=0.0)
    mix_instrumental_under_original(
        voice_path=silent,
        crowd_path=silent,
        instrumental_path=instrumental,
        recipe=MixRecipe(
            volume=0.8,
            speech_windows=[(4.0, 8.0)],
            speech_duck_gain=0.2,
            picture_duration_s=36.0,
            fade_in_s=0.0,
            fade_out_s=0.0,
        ),
        output_path=tmp_path / "ducked-bed.wav",
    )
    assert window_rms(tmp_path / "ducked-bed.wav", 4.2, 7.8) < window_rms(
        tmp_path / "ducked-bed.wav", 10.0, 14.0
    )

    preserved = mix_instrumental_under_original(
        voice_path=voice,
        crowd_path=crowd,
        instrumental_path=None,
        recipe=MixRecipe(picture_duration_s=36.0, locked_cuts_s=locked),
        output_path=original,
    )
    assert preserved.original_preserved is True
    assert preserved.recipe["locked_cuts_s"] == locked
    voice_energy = window_rms(original, 1.0, 2.0)
    assert voice_energy > 0.02
    samples = decode_mono(original)
    assert samples.size == 36 * MIX_SAMPLE_RATE


def test_mute_trim_slip_and_volume_stay_on_the_recipe(tmp_path: Path) -> None:
    voice = tmp_path / "voice.wav"
    crowd = tmp_path / "crowd.wav"
    instrumental = tmp_path / "instrumental.mp3"
    _tone(voice, duration_s=8, sample_rate=48000, freq=200, amp=0.2)
    _tone(crowd, duration_s=8, sample_rate=48000, freq=80, amp=0.1)
    instrumental.write_bytes(fake_instrumental(8, sample_rate=44100, bpm=120))
    muted = mix_instrumental_under_original(
        voice_path=voice,
        crowd_path=crowd,
        instrumental_path=instrumental,
        recipe=MixRecipe(mute=True, picture_duration_s=8.0, locked_cuts_s=[2.0]),
        output_path=tmp_path / "muted.wav",
    )
    original = mix_instrumental_under_original(
        voice_path=voice,
        crowd_path=crowd,
        instrumental_path=None,
        recipe=MixRecipe(picture_duration_s=8.0, locked_cuts_s=[2.0]),
        output_path=tmp_path / "original.wav",
    )
    assert muted.original_preserved is True
    assert muted.recipe["locked_cuts_s"] == [2.0]
    assert (
        abs(window_rms(muted.output_path, 1.0, 2.0) - window_rms(original.output_path, 1.0, 2.0))
        < 0.02
    )

    slipped = mix_instrumental_under_original(
        voice_path=voice,
        crowd_path=crowd,
        instrumental_path=instrumental,
        recipe=MixRecipe(
            picture_duration_s=8.0,
            trim_start_s=0.5,
            trim_end_s=7.5,
            slip_s=0.25,
            volume=0.3,
            locked_cuts_s=[2.0],
        ),
        output_path=tmp_path / "slipped.wav",
    )
    assert slipped.recipe["locked_cuts_s"] == [2.0]
    assert slipped.peak <= 0.99
