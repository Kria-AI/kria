"""Measure a generated instrumental and mix it under the original voice and crowd (KRI-1825).

The provider returns one mix. Instrument stems are never produced or exposed. Picture cuts
stay where the creator locked them: this module only writes audio.
"""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

MIX_SAMPLE_RATE = 48_000
PEAK_LIMIT = 0.89  # about -1 dBTP; clipping is a hard fail above 0.99
DURATION_SLACK_S = 0.05
_ONSET_HOP = 512
_ONSET_WIN = 1024


class UnusableInstrumental(ValueError):
    """The bytes are not a usable owned instrumental."""


@dataclass(frozen=True)
class MeasuredInstrumental:
    duration_s: float
    sample_rate: int
    channels: int
    tempo_bpm: float | None
    beat_times_s: tuple[float, ...]
    peak: float


@dataclass
class MixRecipe:
    """Local mix of one retained instrumental. Changing these never calls a model."""

    volume: float = 0.35
    mute: bool = False
    trim_start_s: float = 0.0
    trim_end_s: float | None = None
    slip_s: float = 0.0
    fade_in_s: float = 0.15
    fade_out_s: float = 0.4
    speech_duck_gain: float = 0.25
    speech_windows: list[tuple[float, float]] = field(default_factory=list)
    locked_cuts_s: list[float] = field(default_factory=list)
    picture_duration_s: float = 36.0

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["speech_windows"] = [list(window) for window in self.speech_windows]
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any] | None) -> MixRecipe:
        data = dict(payload or {})
        windows = [tuple(window) for window in data.pop("speech_windows", [])]
        return cls(**data, speech_windows=windows)


@dataclass(frozen=True)
class MixResult:
    output_path: str
    duration_s: float
    sample_rate: int
    peak: float
    recipe: dict[str, Any]
    measured: dict[str, Any]
    original_preserved: bool


def probe_audio(path: str | Path) -> dict[str, Any]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate,channels,duration:format=duration",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    payload = json.loads(result.stdout)
    stream = (payload.get("streams") or [{}])[0]
    duration = stream.get("duration") or payload.get("format", {}).get("duration")
    if duration is None:
        raise UnusableInstrumental("the file has no audio duration")
    return {
        "duration_s": float(duration),
        "sample_rate": int(stream.get("sample_rate") or 0),
        "channels": int(stream.get("channels") or 0),
    }


def decode_mono(path: str | Path, sample_rate: int = MIX_SAMPLE_RATE) -> np.ndarray:
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "f32le",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    samples = np.frombuffer(result.stdout, dtype=np.float32)
    if samples.size == 0:
        raise UnusableInstrumental("the file decoded to silence")
    return samples


def measure_instrumental(path: str | Path) -> MeasuredInstrumental:
    """Read duration, sample rate, peak, tempo and beat times from the owned file."""
    facts = probe_audio(path)
    samples = decode_mono(path)
    peak = float(np.max(np.abs(samples)))
    beats = _beat_times(samples, MIX_SAMPLE_RATE)
    tempo = _tempo_bpm(beats)
    return MeasuredInstrumental(
        duration_s=facts["duration_s"],
        sample_rate=facts["sample_rate"],
        channels=facts["channels"],
        tempo_bpm=tempo,
        beat_times_s=tuple(beats),
        peak=peak,
    )


def check_instrumental_bytes(path: str | Path, *, asked_duration_s: float) -> MeasuredInstrumental:
    measured = measure_instrumental(path)
    if measured.duration_s + 1.0 < asked_duration_s:
        raise UnusableInstrumental("the instrumental is shorter than the picture")
    if measured.sample_rate <= 0 or measured.channels <= 0:
        raise UnusableInstrumental("the instrumental has no usable audio stream")
    return measured


def mix_instrumental_under_original(
    *,
    voice_path: str | Path,
    crowd_path: str | Path,
    instrumental_path: str | Path | None,
    recipe: MixRecipe,
    output_path: str | Path,
    measured: MeasuredInstrumental | None = None,
) -> MixResult:
    """Mix voice + crowd + optional instrumental. Original tracks are never rewritten.

    A missing instrumental, a muted bed, or a generation failure keeps the original
    voice and crowd. Locked cut times are copied through unchanged.
    """
    duration_s = float(recipe.picture_duration_s)
    if duration_s <= 0:
        raise ValueError("picture timing must be known before the mix")
    voice = _fit(decode_mono(voice_path), duration_s)
    crowd = _fit(decode_mono(crowd_path), duration_s)
    original = voice + crowd
    bed = np.zeros_like(original)
    measured_payload: dict[str, Any] = {}
    used_instrumental = False
    if instrumental_path is not None and not recipe.mute:
        measured = measured or measure_instrumental(instrumental_path)
        measured_payload = {
            "duration_s": measured.duration_s,
            "sample_rate": measured.sample_rate,
            "channels": measured.channels,
            "tempo_bpm": measured.tempo_bpm,
            "beat_times_s": list(measured.beat_times_s),
            "peak": measured.peak,
        }
        bed = _instrumental_bed(decode_mono(instrumental_path), recipe, duration_s)
        used_instrumental = True
    mixed = original + bed
    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > PEAK_LIMIT:
        mixed = mixed * (PEAK_LIMIT / peak)
        peak = PEAK_LIMIT
    _write_wav(output_path, mixed, MIX_SAMPLE_RATE)
    out_facts = probe_audio(output_path)
    if abs(out_facts["duration_s"] - duration_s) > DURATION_SLACK_S:
        raise UnusableInstrumental("the mix drifted from the picture duration")
    recipe_payload = recipe.as_dict()
    recipe_payload["locked_cuts_s"] = list(recipe.locked_cuts_s)
    return MixResult(
        output_path=str(output_path),
        duration_s=out_facts["duration_s"],
        sample_rate=out_facts["sample_rate"],
        peak=peak,
        recipe=recipe_payload,
        measured=measured_payload,
        original_preserved=not used_instrumental,
    )


def window_rms(path: str | Path, start_s: float, end_s: float) -> float:
    samples = decode_mono(path)
    start = max(0, int(start_s * MIX_SAMPLE_RATE))
    end = min(samples.size, int(end_s * MIX_SAMPLE_RATE))
    window = samples[start:end]
    if window.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(window))))


def _fit(samples: np.ndarray, duration_s: float) -> np.ndarray:
    needed = int(round(duration_s * MIX_SAMPLE_RATE))
    if samples.size >= needed:
        return samples[:needed].copy()
    out = np.zeros(needed, dtype=np.float32)
    out[: samples.size] = samples
    return out


def _instrumental_bed(samples: np.ndarray, recipe: MixRecipe, duration_s: float) -> np.ndarray:
    start = max(0.0, recipe.trim_start_s)
    end = recipe.trim_end_s if recipe.trim_end_s is not None else duration_s + start
    start_i = int(round(start * MIX_SAMPLE_RATE))
    end_i = int(round(end * MIX_SAMPLE_RATE))
    trimmed = samples[start_i:end_i]
    slip = int(round(recipe.slip_s * MIX_SAMPLE_RATE))
    bed = np.zeros(int(round(duration_s * MIX_SAMPLE_RATE)), dtype=np.float32)
    if slip >= 0:
        dest = slip
        src = 0
    else:
        dest = 0
        src = -slip
    available = min(trimmed.size - src, bed.size - dest)
    if available > 0:
        bed[dest : dest + available] = trimmed[src : src + available]
    bed *= float(recipe.volume)
    _apply_fades(bed, recipe.fade_in_s, recipe.fade_out_s)
    _apply_speech_duck(bed, recipe.speech_windows, recipe.speech_duck_gain)
    return bed


def _apply_fades(samples: np.ndarray, fade_in_s: float, fade_out_s: float) -> None:
    fade_in = min(samples.size, int(round(max(0.0, fade_in_s) * MIX_SAMPLE_RATE)))
    fade_out = min(samples.size, int(round(max(0.0, fade_out_s) * MIX_SAMPLE_RATE)))
    if fade_in:
        samples[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
    if fade_out:
        samples[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)


def _apply_speech_duck(
    samples: np.ndarray, windows: list[tuple[float, float]], duck_gain: float
) -> None:
    gain = min(1.0, max(0.0, duck_gain))
    for start_s, end_s in windows:
        start = max(0, int(round(start_s * MIX_SAMPLE_RATE)))
        end = min(samples.size, int(round(end_s * MIX_SAMPLE_RATE)))
        if end > start:
            samples[start:end] *= gain


def _beat_times(samples: np.ndarray, sample_rate: int) -> list[float]:
    if samples.size < _ONSET_WIN:
        return []
    hop = _ONSET_HOP
    window = np.hanning(_ONSET_WIN).astype(np.float32)
    energies = []
    for start in range(0, samples.size - _ONSET_WIN, hop):
        frame = samples[start : start + _ONSET_WIN] * window
        energies.append(float(np.sqrt(np.mean(np.square(frame)))))
    if not energies:
        return []
    envelope = np.asarray(energies, dtype=np.float32)
    flux = np.maximum(0.0, np.diff(envelope, prepend=envelope[0]))
    threshold = float(np.median(flux) + 1.5 * np.std(flux))
    min_gap = int(0.2 * sample_rate / hop)
    beats: list[float] = []
    last = -min_gap
    for index, value in enumerate(flux):
        if value >= threshold and index - last >= min_gap:
            beats.append(index * hop / sample_rate)
            last = index
    return beats


def _tempo_bpm(beats: list[float]) -> float | None:
    if len(beats) < 3:
        return None
    intervals = np.diff(np.asarray(beats, dtype=np.float64))
    intervals = intervals[(intervals > 0.25) & (intervals < 1.5)]
    if intervals.size == 0:
        return None
    bpm = 60.0 / float(np.median(intervals))
    if not math.isfinite(bpm):
        return None
    return round(bpm, 2)


def _write_wav(path: str | Path, samples: np.ndarray, sample_rate: int) -> None:
    pcm = np.clip(samples, -1.0, 1.0)
    raw = (pcm * 32767.0).astype(np.int16).tobytes()
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "s16le",
            "-ar",
            str(sample_rate),
            "-ac",
            "1",
            "-i",
            "pipe:0",
            str(path),
        ],
        input=raw,
        check=True,
        capture_output=True,
        timeout=60,
    )
