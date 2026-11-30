#!/usr/bin/env python3
"""Prepare synthetic Talking sources and verify their native export.

Run prepare OUT, then AudioParityFixtureTests (see phone-audio-parity.py), then compare OUT.
No original creator footage or model calls are used.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src/apps/api"))
for name, value in {
    "STORAGE_BUCKET": "nova-test",
    "DATABASE_URL": "postgresql://localhost/test",
    "REDIS_URL": "redis://localhost:6379/0",
    "INTERNAL_API_KEY": "test",
    "OPENAI_API_KEY": "sk-test",
}.items():
    os.environ.setdefault(name, value)


def duration(path: Path) -> float:
    return float(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(path),
            ],
            text=True,
        ).strip()
    )


def prepare(out: Path) -> None:
    from app.kria.media_sources import OriginalMediaDescriptor
    from app.pipeline.phone_subtitled_plan import compile_phone_subtitled_plan
    from app.pipeline.silence_cut import CutPlan, Removal
    from app.services.phone_sources import PhoneSourceBinding
    from app.tasks.generative_build import _native_talking_cut

    case = out / "cases" / "four-takes"
    case.mkdir(parents=True, exist_ok=True)
    bindings, plans, assets, expected = [], [], {}, []
    cursor = 0.0
    for i, (native, proxy) in enumerate(
        [(6.46, 6.5), (6.54, 6.5), (431.0, 431.0), (6.46, 6.5)]
    ):
        media_id = f"take{i + 1}"
        file = case / f"{media_id}.mp4"
        hz1, hz2 = 300 + i * 160, 380 + i * 160
        expr = (
            f"if(lt(t,1),0.13*sin(2*PI*{hz1}*t),"
            f"if(gte(t,{proxy - 1}),0.13*sin(2*PI*{hz2}*t),0))"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c=blue:size=160x284:rate=50:duration={native}",
                "-f",
                "lavfi",
                "-i",
                f"aevalsrc='{expr}':s=16000:d={native}",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(file),
            ],
            check=True,
        )
        actual = duration(file)
        assert abs(actual - native) < 1e-6, (actual, native)
        bindings.append(
            PhoneSourceBinding(
                media_id=media_id,
                proxy_path=f"u/analysis-proxy-{media_id}.mp4",
                generation="1",
                original=OriginalMediaDescriptor(
                    sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
                    byte_count=file.stat().st_size,
                    duration_s=native,
                    width=160,
                    height=284,
                    has_audio=True,
                ),
            )
        )
        plan = _native_talking_cut(
            CutPlan(
                keep_segments=[(0, 1), (proxy - 1, proxy)],
                removed=[Removal(1, proxy - 1, "silence")],
                time_saved_s=proxy - 2,
            ),
            proxy,
            native,
        )
        independently_expected = [(0, 1), (proxy - 1, native)]
        assert plan.keep_segments == independently_expected
        plans.append(plan)
        assets[media_id] = str(file.resolve())
        for (start, end), frequency in zip(
            independently_expected, (hz1, hz2), strict=True
        ):
            expected.append(
                {
                    "take": media_id,
                    "start": start,
                    "end": end,
                    "timeline_center": cursor + (end - start) / 2,
                    "hz": frequency,
                }
            )
            cursor += end - start
    recipe = compile_phone_subtitled_plan(
        (bindings[0],),
        keep_segments=plans[0].keep_segments,
        additional_speakers=tuple(bindings[1:]),
        additional_speaker_keep_segments={
            b.media_id: p.keep_segments
            for b, p in zip(bindings[1:], plans[1:], strict=True)
        },
        caption_cues=[],
    )
    (case / "recipe.json").write_text(recipe.model_dump_json())
    (case / "assets.json").write_text(json.dumps(assets))
    (case / "expected.json").write_text(
        json.dumps({"timeline": expected, "duration_s": cursor}, indent=2)
    )


def compare(out: Path) -> None:
    case = out / "cases" / "four-takes"
    expected = json.loads((case / "expected.json").read_text())
    output = case / "phone.mp4"
    actual_duration = duration(output)
    assert abs(actual_duration - expected["duration_s"]) < 0.12
    rate = 16000
    pcm = np.frombuffer(
        subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(output),
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(rate),
                "-f",
                "f32le",
                "-",
            ]
        ),
        dtype=np.float32,
    )
    rows = []
    for witness in expected["timeline"]:
        center = witness["timeline_center"]
        span = pcm[round((center - 0.20) * rate) : round((center + 0.20) * rate)]
        spectrum = np.abs(np.fft.rfft(span * np.hanning(len(span))))
        measured = float(np.argmax(spectrum) * rate / len(span))
        assert abs(measured - witness["hz"]) < 5, (witness, measured)
        rows.append({**witness, "measured_hz": measured})
    report = {
        "status": "passed",
        "actual_duration_s": actual_duration,
        "expected": expected,
        "measured": rows,
    }
    (out / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    command, directory = sys.argv[1:]
    {"prepare": prepare, "compare": compare}[command](Path(directory).resolve())
