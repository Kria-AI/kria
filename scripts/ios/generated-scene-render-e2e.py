#!/usr/bin/env python3
"""KRI-1706: a generated scene plays full screen over a Talking edit on the iPhone simulator.

`prepare` builds an input folder for the existing simulator render test
`DeviceMontageRenderE2ETests/testTalkingHeadCutawayRendersOnTheIPhone`
(`assertCase("talking_head")`), so the REAL iPhone engine exports a phone Talking edit whose
speech is covered for `--seconds` by a reference scene. `check` inspects that export.

Production code at every step but storage and the database:

  render_scene                     the scene document -> 1080x1920 MP4 (Deno + CanvasKit + FFmpeg)
  inspect_scene_video              admission's checks on those bytes (the bind-time probe included)
  probed_phone_video               what `bind_phone_visual_assets` pins for a Visuals video
  _op_add_overlay                  chat's `add_overlay` on a scene: a full-screen video card
  _overlays_from_sections          the Save's card validation against the pinned visual
  compile_phone_subtitled_plan     the device recipe; `validate_phone_pilot_recipe` gates it

The speaker is a grey portrait take (a black marker crosses near the top) speaking three sentences
(macOS `say`) over a quiet 340 Hz pilot tone, so the simulator test can measure that her audio runs
on under the scene. The scene's own pixels are read from the scene MP4, never typed in.

`check` saves the export's three frames (before, during, after), compares the covered frame with
the right scene and with a different reference scene (the wrong-content control must not match),
and compares the export's audio with the take's, window by window, under the scene (a copy with
one second silenced is the control that must fail). It writes DIR/check/report.json and exits 1 on
any failure. Keep `--out` outside git.

KRI-1713, `prepare --words KEY=TEXT`: the card first shows the reference scene, then Edit words
replaces it. The reworded document comes from `reword` (the checker and fit rules a creator's
words pass), the card's media is swapped by `_op_replace_overlay_media` (the same card, the same
window), and the export must show the NEW words where the old ones were. The wrong-content
control is the scene before the change: on the pixels where the two scenes differ, the export
must match the new words and not the old ones.

Usage (API venv, it imports `app`; needs ffmpeg, ffprobe, deno and macOS `say` on PATH):
    src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py prepare --out DIR
    TEST_RUNNER_KRIA_E2E_DIR=DIR xcodebuild ... (printed by prepare)
    src/apps/api/.venv/bin/python scripts/ios/generated-scene-render-e2e.py check --out DIR
"""

# ruff: noqa: E402
from __future__ import annotations

import argparse
import json
import math
import os
import struct
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src/apps/api"))
for name, value in {
    "STORAGE_BUCKET": "nova-test",
    "DATABASE_URL": "postgresql://localhost/test",
    "REDIS_URL": "redis://localhost:6379/0",
    "INTERNAL_API_KEY": "test",
}.items():
    os.environ.setdefault(name, value)

from PIL import Image

from app.agents.editor_ops_v2.overlays import _op_add_overlay, _op_replace_overlay_media
from app.config import settings
from app.kria.device_render import DeviceRenderStatus, make_device_request
from app.kria.media_sources import OriginalMediaDescriptor
from app.pipeline.phone_subtitled_lanes import PhoneSubtitledLanes
from app.pipeline.phone_subtitled_plan import compile_phone_subtitled_plan
from app.pipeline.scene_render import render_scene
from app.pipeline.scene_words import reword
from app.services.generated_overlay_pool import PoolAsset
from app.services.generated_scenes import inspect_scene_video, scene_analysis
from app.services.phone_rollout import validate_phone_pilot_recipe
from app.services.phone_sources import PhoneSourceBinding, PhoneVisualBinding
from app.services.phone_subtitled_editor import _overlays_from_sections
from app.services.phone_visuals import probed_phone_video

REFERENCES = REPO / "src/apps/api/prompts/scene_references"
SPEAKER_ID = "scene-speaker"
SPEAKER_SECONDS = 10.0
PILOT_HZ = 340
GREY = [128, 128, 128]
SENTENCES = [
    "We lined up in a four three three today.",
    "Watch the left winger cut inside behind their full back.",
    "That run is what broke the game open in the second half.",
]
# Above the caption band and clear of the pitch, title and moving marker.
BACKGROUND_POINT = (90, 330)
# The covered frame is compared over the scene's own area, above the caption band.
COMPARE_BOX = (0, 0, 1080, 1150)


def _run(*args: str) -> bytes:
    return subprocess.run(args, check=True, capture_output=True).stdout


def _ffmpeg(*args: str) -> None:
    _run("ffmpeg", "-y", "-v", "error", *args)


def _duration(path: Path) -> float:
    out = _run(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)
    )
    return float(json.loads(out)["format"]["duration"])


def _speaker(out: Path) -> tuple[Path, list[dict]]:
    """Speech sentence by sentence (timed from each sentence's real length) over a pilot tone."""
    cues, parts, at = [], [], 0.4
    for index, sentence in enumerate(SENTENCES):
        aiff = out / f"sentence-{index}.aiff"
        _run("say", "-v", "Samantha", "-o", str(aiff), sentence)
        length = _duration(aiff)
        cues.append({"text": sentence, "start_s": round(at, 3), "end_s": round(at + length, 3)})
        parts.append((aiff, at))
        at += length + 0.25
    if at > SPEAKER_SECONDS - 0.3:
        sys.exit(f"the sentences run {at:.1f}s, longer than the {SPEAKER_SECONDS}s take")
    inputs, mix = [], []
    for index, (aiff, start) in enumerate(parts):
        inputs += ["-i", str(aiff)]
        delay = int(start * 1000)
        mix.append(f"[{index + 2}:a]adelay={delay}|{delay},aresample=48000[s{index}]")
    labels = "".join(f"[s{i}]" for i in range(len(parts)))
    take = out / "take.mp4"
    _ffmpeg(
        *("-f", "lavfi", "-i", f"color=c=0x808080:s=1080x1920:r=30:d={SPEAKER_SECONDS}"),
        *("-f", "lavfi", "-i", f"sine=frequency={PILOT_HZ}:duration={SPEAKER_SECONDS}"),
        *inputs,
        *("-f", "lavfi", "-i", f"color=c=black:s=80x80:r=30:d={SPEAKER_SECONDS}"),
        "-filter_complex",
        ";".join(
            [
                f"[0][{len(parts) + 2}]overlay=x='t*90':y=120[v]",
                *mix,
                "[1:a]volume=0.5,aresample=48000[pilot]",
                f"[pilot]{labels}amix=inputs={len(parts) + 1}:normalize=0:duration=first[a]",
            ]
        ),
        *("-map", "[v]", "-map", "[a]", "-t", str(SPEAKER_SECONDS)),
        *("-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(take)),
    )
    return take, cues


def _speaker_binding(take: Path) -> PhoneSourceBinding:
    probe = probed_phone_video(take)
    import hashlib

    return PhoneSourceBinding(
        media_id=SPEAKER_ID,
        proxy_path=f"users/owner/creation/analysis-proxy-{SPEAKER_ID}.mp4",
        generation="101",
        original=OriginalMediaDescriptor(
            sha256=hashlib.sha256(take.read_bytes()).hexdigest(),
            byte_count=take.stat().st_size,
            duration_s=probe["duration_s"],
            width=probe["width"],
            height=probe["height"],
            has_audio=True,
        ),
    )


def _frame(video: Path, t: float, png: Path) -> Image.Image:
    _ffmpeg("-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", str(png))
    return Image.open(png).convert("RGB")


def _render(name: str, path: Path) -> dict:
    doc = json.loads((REFERENCES / f"{name}.json").read_text())
    receipt = render_scene(doc, str(path))
    return {"doc": doc, "render_seconds": receipt.render_seconds, "text_ok": receipt.ok}


def prepare(args: argparse.Namespace) -> None:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    take, cues = _speaker(out)
    speaker = _speaker_binding(take)

    scene_path = out / "scene.mp4"
    if args.words:
        before = json.loads((REFERENCES / f"{args.scene}.json").read_text())
        reworded = reword(before, dict(args.words))
        if reworded.doc is None:
            sys.exit(f"the words were refused: {reworded.issues}")
        receipt = render_scene(reworded.doc, str(scene_path))
        rendered = {"doc": reworded.doc, "render_seconds": receipt.render_seconds}
        render_scene(before, str(out / "scene-wrong.mp4"))
    else:
        rendered = _render(args.scene, scene_path)
        _render(args.wrong_scene, out / "scene-wrong.mp4")
    video = inspect_scene_video(scene_path, rendered["doc"])
    media_id = str(uuid.uuid4())
    pool_path = f"users/owner/plan/item/pool/{uuid.uuid4()}/{video.sha256}.mp4"
    binding = PhoneVisualBinding(
        media_id=media_id,
        gcs_path=pool_path,
        generation="202",
        sha256=video.sha256,
        byte_count=video.byte_count,
        kind="video",
        **probed_phone_video(scene_path),
    )

    for flag in (
        "phone_subtitled_fullscreen_overlays_enabled",
        "phone_subtitled_video_overlays_enabled",
        "phone_subtitled_media_lanes_enabled",
        "media_overlays_enabled",
    ):
        setattr(settings, flag, True)
    settings.phone_render_verified_features = sorted(
        {"stillImages", "visualBlocks", "alphaOverlay", "visualVideos", "audioMix"}
        | {"positionedText", "animatedText"}
    )
    state = SimpleNamespace(
        pool_assets={media_id: PoolAsset(pool_path, "scene", video.duration_s)},
        media_overlays=[],
        changed=set(),
        variant={"duration_s": SPEAKER_SECONDS},
    )
    end = args.start + args.seconds
    if args.words:
        earlier = str(uuid.uuid4())
        state.pool_assets[earlier] = PoolAsset(f"{pool_path}.before", "scene", video.duration_s)
        _op_add_overlay(
            state, {"op": "add_overlay", "asset_id": earlier, "start_s": args.start, "end_s": end}
        )
        placed = dict(state.media_overlays[0])
        _op_replace_overlay_media(
            state, {"op": "replace_overlay_media", "overlay_index": 0, "asset_id": media_id}
        )
        swapped = state.media_overlays[0]
        assert {k: v for k, v in swapped.items() if k != "src_gcs_path"} == {
            k: v for k, v in placed.items() if k != "src_gcs_path"
        }, "the change moved or re-keyed the card"
        assert swapped["src_gcs_path"] == pool_path
    else:
        _op_add_overlay(
            state, {"op": "add_overlay", "asset_id": media_id, "start_s": args.start, "end_s": end}
        )
    cards = _overlays_from_sections(state.media_overlays, previous=None, visuals=(binding,))
    recipe = compile_phone_subtitled_plan(
        (speaker,),
        caption_cues=cues,
        caption_style="sentence",
        visuals=(binding,),
        lanes=PhoneSubtitledLanes(overlays=cards),
    )
    required = sorted(recipe.required_capabilities)
    settings.phone_render_verified_features = sorted(
        set(required) | set(settings.phone_render_verified_features)
    )
    validate_phone_pilot_recipe(recipe, allow_editor_media=True)
    (track,) = [t for t in recipe.tracks if t.id == "subtitled-fullscreen"]
    (clip,) = track.clips

    mid = args.start + args.seconds / 2
    covered = _frame(scene_path, mid - args.start, out / "expected-scene.png")
    expected = list(covered.getpixel(BACKGROUND_POINT))
    samples = [
        {"name": "before", "t": args.start - 1.0, "x": 540, "y": 330, "rgb": GREY},
        {
            "name": "scene",
            "t": mid,
            "x": BACKGROUND_POINT[0],
            "y": BACKGROUND_POINT[1],
            "rgb": expected,
        },
        {"name": "after", "t": end + 1.0, "x": 540, "y": 330, "rgb": GREY},
    ]
    status = DeviceRenderStatus(
        phase="awaiting_device",
        request=make_device_request(
            job_id=uuid.uuid4(), variant_id="talking_head", revision=1, recipe=recipe
        ),
    ).model_dump(mode="json")
    (out / "subtitled-status.json").write_text(json.dumps(status, indent=2))
    audio_times = [args.start - 1.0, args.start + 0.3, mid, end - 0.3, end + 1.0]
    e2e = {
        "verified_features": required,
        "cases": {
            "talking_head": {
                "status_file": "subtitled-status.json",
                "duration_s": recipe.duration,
                "required_capabilities": required,
                "drop_capability": "visualVideos",
                "clips": [{"media_id": SPEAKER_ID, "file": "take.mp4"}],
                "visual_files": {f"visual-{media_id}": "scene.mp4"},
                "music_asset_id": None,
                "music_file": None,
                "expects_source_audio": True,
                "expects_music_audio": False,
                "expects_narration_audio": False,
                "samples": samples,
                "audio_samples": [
                    {"name": f"t{t:.1f}", "t": t, "speaker_hz": PILOT_HZ, "muted_hz": 659}
                    for t in audio_times
                ],
            }
        },
    }
    (out / "e2e.json").write_text(json.dumps(e2e, indent=2))
    plan = {
        "scene": args.scene,
        "wrong_scene": f"{args.scene} before the change" if args.words else args.wrong_scene,
        "words": dict(args.words),
        "start_s": args.start,
        "end_s": end,
        "card": state.media_overlays[0],
        "scene_video": {
            "sha256": video.sha256,
            "byte_count": video.byte_count,
            "duration_s": video.duration_s,
            "codec": video.codec,
            "pix_fmt": video.pix_fmt,
            "render_seconds": rendered["render_seconds"],
        },
        "analysis": scene_analysis(video, prompt=args.scene, title="Our 4-3-3"),
        "fullscreen_clip": clip.model_dump(mode="json"),
        "recipe_duration_s": recipe.duration,
        "required_capabilities": required,
        "cues": cues,
        "samples": samples,
    }
    (out / "plan.json").write_text(json.dumps(plan, indent=2, default=str))
    print(f"scene {args.scene}: {video.duration_s:.2f}s, {video.byte_count} bytes, {video.codec}")
    print(
        f"card {state.media_overlays[0]['start_s']}-{state.media_overlays[0]['end_s']}s full screen"
    )
    print(
        f"fullscreen clip at {clip.timeline_start}s for {clip.source_duration}s, "
        f"volume {clip.volume}; recipe {recipe.duration:.2f}s caps={required}"
    )
    print("Render it on a simulator from src/apps/ios:")
    print(
        f"  TEST_RUNNER_KRIA_E2E_DIR={out} xcodebuild -project Kria.xcodeproj -scheme Kria "
        "-skipPackagePluginValidation -derivedDataPath .derived-data CODE_SIGNING_ALLOWED=NO "
        "ONLY_ACTIVE_ARCH=YES ARCHS=arm64 COMPILER_INDEX_STORE_ENABLE=NO "
        "-collect-test-diagnostics never "
        '-destination "platform=iOS Simulator,name=iPhone 17 Pro" '
        "-only-testing:KriaTests/DeviceMontageRenderE2ETests/"
        "testTalkingHeadCutawayRendersOnTheIPhone test"
    )


def _mean_diff(a: Image.Image, b: Image.Image) -> float:
    box_a, box_b = a.crop(COMPARE_BOX), b.crop(COMPARE_BOX)
    total = 0
    for pa, pb in zip(box_a.get_flattened_data(), box_b.get_flattened_data(), strict=True):
        total += abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) + abs(pa[2] - pb[2])
    return total / (3 * box_a.width * box_a.height)


def _changed_pixels(
    export: Image.Image, right: Image.Image, wrong: Image.Image
) -> tuple[int, float, float]:
    """Where the scene before and after the change differ: how many pixels, and the export's mean
    distance there from the new words and from the old ones."""
    from PIL import ImageChops, ImageStat

    mask = ImageChops.difference(right, wrong).convert("L").point(lambda v: 255 if v > 40 else 0)
    changed = mask.histogram()[255]
    if not changed:
        return 0, 255.0, 0.0

    def distance(other: Image.Image) -> float:
        return ImageStat.Stat(ImageChops.difference(export, other).convert("L"), mask).mean[0]

    return changed, distance(right), distance(wrong)


def _edit(value: str) -> tuple[str, str]:
    key, sep, text = value.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError("use KEY=TEXT, for example nodes.0.text=Our 4-4-2")
    return key, text


def _levels(video: Path, rate: int = 16000, window_s: float = 0.1) -> list[tuple[float, float]]:
    """(340 Hz pilot amplitude by Goertzel, broadband RMS) in every 100 ms window."""
    pcm = _run(
        "ffmpeg", "-v", "error", "-i", str(video), "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"
    )
    values = struct.unpack(f"<{len(pcm) // 2}h", pcm[: len(pcm) // 2 * 2])
    size = int(rate * window_s)
    coefficient = 2 * math.cos(2 * math.pi * PILOT_HZ / rate)
    levels = []
    for start in range(0, len(values) - size + 1, size):
        s1 = s2 = energy = 0.0
        for raw in values[start : start + size]:
            sample = raw / 32768
            s1, s2 = sample + coefficient * s1 - s2, s1
            energy += sample * sample
        power = s1 * s1 + s2 * s2 - coefficient * s1 * s2
        levels.append((2 * math.sqrt(max(power, 0.0)) / size, math.sqrt(energy / size)))
    return levels


def _worst_deviation(export: list, source: list, lo: int, hi: int) -> float:
    """How far the export's audio strays from the take's in windows lo..hi (0 = identical).

    Speech partly cancels the pilot in some windows of the take itself, so the export is
    compared with the take window by window rather than with a fixed level.
    """
    worst = 0.0
    for (pilot_e, rms_e), (pilot_s, rms_s) in zip(export[lo:hi], source[lo:hi], strict=True):
        for got, want in ((pilot_e, pilot_s), (rms_e, rms_s)):
            worst = max(worst, abs(got - want) / (want + 0.01))
    return worst


def check(args: argparse.Namespace) -> None:
    out: Path = args.out
    plan = json.loads((out / "plan.json").read_text())
    export = out / "frames" / "talking_head.mp4"
    if not export.exists():
        sys.exit(f"no export at {export}: run the simulator test first")
    folder = out / "check"
    folder.mkdir(exist_ok=True)
    start, end = plan["start_s"], plan["end_s"]
    mid = (start + end) / 2
    frames = {
        name: _frame(export, t, folder / f"{name}.png")
        for name, t in (("before", start - 1.0), ("scene", mid), ("after", end + 1.0))
    }
    right = _frame(out / "scene.mp4", mid - start, folder / "expected-scene.png")
    wrong = _frame(out / "scene-wrong.mp4", mid - start, folder / "wrong-scene.png")
    grey = Image.new("RGB", frames["before"].size, tuple(GREY))
    diffs = {
        "scene_vs_right_scene": _mean_diff(frames["scene"], right),
        "scene_vs_wrong_scene": _mean_diff(frames["scene"], wrong),
        "before_vs_grey_speaker": _mean_diff(frames["before"], grey),
        "after_vs_grey_speaker": _mean_diff(frames["after"], grey),
    }
    exported, take = _levels(export), _levels(out / "take.mp4")
    lo, hi = int(start * 10) - 5, int(end * 10) + 5
    deviation = _worst_deviation(exported, take, lo, hi)
    cut = [(0.0, 0.0) if lo + 10 <= i < lo + 20 else level for i, level in enumerate(exported)]
    cut_deviation = _worst_deviation(cut, take, lo, hi)
    duration = _duration(export)
    checks = {
        "export_duration_matches_recipe": abs(duration - plan["recipe_duration_s"]) < 0.1,
        "covered_frame_is_the_scene": diffs["scene_vs_right_scene"] < 12,
        "speaker_before_the_scene": diffs["before_vs_grey_speaker"] < 12,
        "speaker_back_after_the_scene": diffs["after_vs_grey_speaker"] < 12,
        "voice_unbroken_under_the_scene": deviation < 0.15,
        "silenced_second_control_rejected": cut_deviation >= 0.15,
    }
    if plan.get("words"):
        changed, new_words, old_words = _changed_pixels(frames["scene"], right, wrong)
        diffs |= {"changed_pixels": changed, "new_words": new_words, "old_words": old_words}
        checks |= {
            "the_words_changed_visibly": changed >= 2000,
            "covered_frame_shows_the_new_words": new_words < 20,
            "old_words_control_rejected": old_words > 3 * max(new_words, 5),
        }
    else:
        checks["wrong_scene_control_rejected"] = diffs["scene_vs_wrong_scene"] > 2 * max(
            diffs["scene_vs_right_scene"], 4
        )
    report = {
        "export": str(export),
        "duration_s": duration,
        "diffs": diffs,
        "audio_worst_deviation_from_take_under_scene": deviation,
        "audio_control_deviation_with_one_second_silenced": cut_deviation,
        "checks": checks,
        "frames": {name: str(folder / f"{name}.png") for name in frames},
    }
    montage = Image.new("RGB", (3 * 360, 640))
    for index, name in enumerate(("before", "scene", "after")):
        montage.paste(frames[name].resize((360, 640)), (index * 360, 0))
    montage.save(folder / "montage.png")
    report["montage"] = str(folder / "montage.png")
    (folder / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    if not all(checks.values()):
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--out", type=Path, required=True)
    prep.add_argument("--scene", default="football_formation")
    prep.add_argument("--wrong-scene", default="big_number")
    prep.add_argument(
        "--words",
        type=_edit,
        action="append",
        default=[],
        metavar="KEY=TEXT",
        help="KRI-1713: change these words of --scene, swapping the card's media",
    )
    prep.add_argument("--start", type=float, default=3.0)
    prep.add_argument("--seconds", type=float, default=4.0)
    verify = sub.add_parser("check")
    verify.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    prepare(args) if args.command == "prepare" else check(args)


if __name__ == "__main__":
    main()
