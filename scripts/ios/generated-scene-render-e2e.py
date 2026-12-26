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

KRI-1717, `prepare --mode voiceover`: a Voiceover (``narrated``) edit of two silent colour clips
under her recorded voice (the same three sentences and pilot tone). The idea quotes her kept
voiceover words, a ``segment`` answer stays a cover, chat's ``add_overlay`` places it on the scene
base and the editor Save recompiles the Voiceover lanes. The export runs through
`testVoiceoverNarrationRendersOnTheIPhone` (case ``narration``); `check` holds the frames to the
footage, the scene and the footage again, and the voice to one level under the scene and around it.

KRI-1717, `prepare --mode montage`: a unified-montage edit of three silent colour clips under
her own song (a click on every beat over a quiet bed). Two reference scenes become clips of the
sequence at the length `scene_clips.scene_length` picks from the beats (the opening, and between
clip 1 and clip 2) through the admission, the compile-only `add_scene_clip` op and the real
Save. The export runs through `testLicensedMusicBedReplacesOriginalAudioOnTheIPhone` (case
``music``); `check` labels every exported frame by its colour to find the order and the cuts
and holds them to the clips' lengths and the beat grid (a 3 s scene is the wrong-length control),
the scene frames to the right scene (a different scene is the control), and the song's clicks in
the export's audio to the beat grid, under the scenes too (a half-beat shift is the control).

KRI-1790, `prepare --trim HEAD:TAIL` (cover mode): after chat places the card, its leading edge
moves in by HEAD seconds and its trailing edge by TAIL, written as the iPhone editor's edge handles
write them (`NativeSceneTrim`: `start_s` and `clip_trim_start_s` move together, `end_s` moves).
The Save and the compile are the same. `check` then holds the trimmed-away head and tail to her
take (an untrimmed card would still show the scene there: the control), the covered frame to the
scene's frame at `clip_trim_start_s` + the time into the window (on the pixels where it differs
from the frame a slid scene would show: the control), her voice to the take under all of it, and
the export's length to the untrimmed edit's (a trim never ripples).

KRI-1737, `prepare --mode segment` also writes `editor-preview.json`: the sections and receipt the
iPhone editor reads after the Save. `SceneSegmentPreviewE2ETests` builds the editor's live preview
from it (the take paused for each scene row, the row drawn full screen over the gap), exports that
with the same engine to `frames/preview.mp4`, and `check --video preview.mp4` runs the same checks
on it, so the preview and the export are held to one expectation.

KRI-1713, `prepare --mode change --scene comparison --words KEY=TEXT` writes the inputs of
`SceneChangeExportUITests`, the app driven from the tap: the take, the scene first placed, the scene
with her words (`reword`), a second reference scene standing in for the designer's answer to Edit
prompt (a paid model call this fixture never makes), and what the routes answer for that edit (the
status variant, the source pool, the pinned recipe and the draft head after each swap). The test
makes the scene in the chat, changes it there, and exports twice from the editor; `check` holds both
exports to the card's window, with the scene before the change as the wrong-content control.

Usage (API venv, it imports `app`; needs ffmpeg, ffprobe and deno on PATH; macOS `say` speaks the
take, and without it each sentence is a tone as long as reading it takes):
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
import shutil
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
from app.pipeline.scene_words import parse_stored, reword, scene_words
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
        if shutil.which("say"):
            _run("say", "-v", "Samantha", "-o", str(aiff), sentence)
        else:
            # Linux CI has no `say`: a voice-band tone as long as the sentence would take to read.
            seconds = round(0.055 * len(sentence), 3)
            _ffmpeg("-f", "lavfi", "-i", f"sine=frequency=220:duration={seconds}", str(aiff))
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


def _render(name: str, path: Path, frames: int | None = None) -> dict:
    doc = json.loads((REFERENCES / f"{name}.json").read_text())
    if frames is not None:
        doc["duration_frames"] = frames
    receipt = render_scene(doc, str(path))
    return {"doc": doc, "render_seconds": receipt.render_seconds, "text_ok": receipt.ok}


def _scene_binding(out: Path, name: str, frames: int) -> tuple[PhoneVisualBinding, dict]:
    path = out / f"scene-{name}.mp4"
    rendered = _render(name, path, frames)
    video = inspect_scene_video(path, rendered["doc"])
    binding = PhoneVisualBinding(
        media_id=str(uuid.uuid4()),
        gcs_path=f"users/owner/plan/item/pool/{uuid.uuid4()}/{video.sha256}.mp4",
        generation="202",
        sha256=video.sha256,
        byte_count=video.byte_count,
        kind="video",
        **probed_phone_video(path),
    )
    return binding, {"file": path.name, "duration_s": video.duration_s, "codec": video.codec}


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
    placed_start, placed_end = args.start, end
    untrimmed_duration = None
    if args.trim:
        untrimmed_cards = _overlays_from_sections(
            state.media_overlays, previous=None, visuals=(binding,)
        )
        untrimmed_duration = compile_phone_subtitled_plan(
            (speaker,),
            caption_cues=cues,
            caption_style="sentence",
            visuals=(binding,),
            lanes=PhoneSubtitledLanes(overlays=untrimmed_cards),
        ).duration
        head, tail = args.trim
        if args.seconds - head - tail < 0.3:
            sys.exit(f"--trim {head}:{tail} leaves less than 0.3 s of the {args.seconds} s card")
        card = state.media_overlays[0]
        # What the editor's edge drags write (NativeSceneTrim): in at the head drops the scene's
        # first frames and keeps the rest on the video's clock; in at the tail ends it sooner.
        card["start_s"] = round(card["start_s"] + head, 3)
        card["clip_trim_start_s"] = round(float(card.get("clip_trim_start_s") or 0) + head, 3)
        card["end_s"] = round(card["end_s"] - tail, 3)
        args.start, end = card["start_s"], card["end_s"]
        args.seconds = end - args.start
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
    source_start = float(state.media_overlays[0].get("clip_trim_start_s") or 0)
    if args.trim:
        assert abs(clip.source_start - source_start) < 1e-6, "the export starts the scene elsewhere"
        assert abs(clip.timeline_start - args.start) < 1e-6, "the export moved the scene"
        assert abs(clip.source_duration - args.seconds) < 1e-6, "the export plays another window"
        assert abs(recipe.duration - untrimmed_duration) < 1e-6, "the trim changed the length"

    mid = args.start + args.seconds / 2
    covered = _frame(scene_path, source_start + mid - args.start, out / "expected-scene.png")
    expected = list(covered.getpixel(BACKGROUND_POINT))
    # Trimmed: the speaker shows in the middle of the head and of the tail the trim took away.
    before_t = (placed_start + args.start) / 2 if args.trim else args.start - 1.0
    after_t = (end + placed_end) / 2 if args.trim else end + 1.0
    samples = [
        {"name": "before", "t": before_t, "x": 540, "y": 330, "rgb": GREY},
        {
            "name": "scene",
            "t": mid,
            "x": BACKGROUND_POINT[0],
            "y": BACKGROUND_POINT[1],
            "rgb": expected,
        },
        {"name": "after", "t": after_t, "x": 540, "y": 330, "rgb": GREY},
    ]
    status = DeviceRenderStatus(
        phase="awaiting_device",
        request=make_device_request(
            job_id=uuid.uuid4(), variant_id="talking_head", revision=1, recipe=recipe
        ),
    ).model_dump(mode="json")
    (out / "subtitled-status.json").write_text(json.dumps(status, indent=2))
    audio_times = [before_t, args.start + 0.3, mid, end - 0.3, after_t]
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
        "source_start_s": source_start,
        "trim": {
            "head_s": args.trim[0],
            "tail_s": args.trim[1],
            "placed_start_s": placed_start,
            "placed_end_s": placed_end,
            "untrimmed_recipe_duration_s": untrimmed_duration,
        }
        if args.trim
        else None,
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


def _trim(value: str) -> tuple[float, float]:
    head, sep, tail = value.partition(":")
    try:
        trim = float(head), float(tail)
    except ValueError:
        trim = None
    if not sep or trim is None or min(trim) < 0:
        raise argparse.ArgumentTypeError("use HEAD:TAIL in seconds, for example 1:0.8")
    return trim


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
    trim = plan.get("trim")
    source = plan.get("source_start_s") or 0.0
    before_t = (trim["placed_start_s"] + start) / 2 if trim else start - 1.0
    after_t = (end + trim["placed_end_s"]) / 2 if trim else end + 1.0
    frames = {
        name: _frame(export, t, folder / f"{name}.png")
        for name, t in (("before", before_t), ("scene", mid), ("after", after_t))
    }
    right = _frame(out / "scene.mp4", source + mid - start, folder / "expected-scene.png")
    wrong = _frame(out / "scene-wrong.mp4", source + mid - start, folder / "wrong-scene.png")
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
    if trim:
        # KRI-1790 controls: an untrimmed card would show the scene over the head and the tail,
        # and a scene slid rather than trimmed would show its frame at the time into the window.
        placed = trim["placed_start_s"]
        untrimmed_head = _frame(out / "scene.mp4", before_t - placed, folder / "untrimmed-head.png")
        untrimmed_tail = _frame(out / "scene.mp4", after_t - placed, folder / "untrimmed-tail.png")
        slid = _frame(out / "scene.mp4", mid - start, folder / "slid-scene.png")
        # The pitch stays put, so only the pixels where the two frames differ can tell them apart.
        moved, to_right, to_slid = _changed_pixels(frames["scene"], right, slid)
        diffs |= {
            "untrimmed_head_vs_grey_speaker": _mean_diff(untrimmed_head, grey),
            "untrimmed_tail_vs_grey_speaker": _mean_diff(untrimmed_tail, grey),
            "trimmed_vs_slid_changed_pixels": moved,
            "scene_vs_trimmed_frame_there": to_right,
            "scene_vs_slid_frame_there": to_slid,
        }
        checks |= {
            "untrimmed_head_control_rejected": diffs["untrimmed_head_vs_grey_speaker"] >= 12,
            "untrimmed_tail_control_rejected": diffs["untrimmed_tail_vs_grey_speaker"] >= 12,
            "trimmed_and_slid_frames_differ": moved >= 2000,
            "covered_frame_is_the_trimmed_frame": to_right < 20,
            "slid_scene_control_rejected": to_slid > 3 * max(to_right, 5),
            "length_unchanged_by_the_trim": abs(duration - trim["untrimmed_recipe_duration_s"])
            < 0.1,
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


VOICE_ITEM = "item"
FOOTAGE = (("footage-0", "0x2a9d8f"), ("footage-1", "0xe76f51"))
VOICE_QUOTE = "Watch the left winger cut inside"


def _footage(
    out: Path, media_id: str, color: str, seconds: float
) -> tuple[Path, PhoneSourceBinding]:
    """A silent portrait clip of one colour: the footage her voiceover plays over."""
    import hashlib

    path = out / f"{media_id}.mp4"
    _ffmpeg(
        *("-f", "lavfi", "-i", f"color=c={color}:s=1080x1920:r=30:d={seconds}"),
        *("-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(path)),
    )
    probe = probed_phone_video(path)
    return path, PhoneSourceBinding(
        media_id=media_id,
        proxy_path=f"users/owner/creation/analysis-proxy-{media_id}.mp4",
        generation="101",
        original=OriginalMediaDescriptor(
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            byte_count=path.stat().st_size,
            duration_s=probe["duration_s"],
            width=probe["width"],
            height=probe["height"],
            has_audio=False,
        ),
    )


def _spoken_words(cues: list[dict]) -> list[dict]:
    """Each sentence's words timed by their share of it, as the render keeps them."""
    words = []
    for cue in cues:
        parts = cue["text"].split()
        step = (cue["end_s"] - cue["start_s"]) / len(parts)
        words += [
            {
                "word": part,
                "start_s": round(cue["start_s"] + i * step, 3),
                "end_s": round(cue["start_s"] + (i + 1) * step, 3),
            }
            for i, part in enumerate(parts)
        ]
    return words


def prepare_voiceover(args: argparse.Namespace) -> None:
    """KRI-1717: a scene covers part of a Voiceover edit and her voice runs on under it.

    The creator's path on a pinned ``narrated`` job: the idea quotes her kept voiceover words
    (`scene_host.voiceover_take`, the proposer's answer replayed as a ``segment`` that a Voiceover
    edit keeps as a cover), chat's ``add_overlay`` on the scene base (`scene_placement.edit_base`),
    then the editor Save (`prepare_editor_commit`, the Voiceover lanes recompile)."""
    import hashlib

    from app.agents.scene_proposer import ProposedScene, SceneProposerOutput
    from app.kria.render_assets import RenderFingerprint
    from app.pipeline.phone_narrated_plan import NarratedPhoneStep, compile_phone_narrated_plan
    from app.pipeline.phone_recipe_shared import PhoneNarrationBed
    from app.routes import generative_jobs as gj
    from app.services.device_render import device_status, pin_device_request
    from app.services.kria_editor_ops import (
        compile_editor_ops,
        editor_payload_dump,
        merge_editor_draft,
    )
    from app.services.phone_sources import PHONE_SOURCES_FIELD, PHONE_VISUALS_FIELD
    from app.services.scene_host import scene_host, voiceover_take
    from app.services.scene_ideas import propose_scene_ideas
    from app.services.scene_placement import edit_base

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    take, cues = _speaker(out)
    voice = out / "voice.m4a"
    _ffmpeg("-i", str(take), "-vn", "-c:a", "aac", "-b:a", "192k", str(voice))
    half = SPEAKER_SECONDS / 2
    footage = [_footage(out, media_id, color, half) for media_id, color in FOOTAGE]
    bindings = tuple(binding for _, binding in footage)
    bed = PhoneNarrationBed(
        plan_item_id=VOICE_ITEM,
        generation="9",
        fingerprint=RenderFingerprint(
            sha256=hashlib.sha256(voice.read_bytes()).hexdigest(),
            byte_count=voice.stat().st_size,
        ),
        duration_s=_duration(voice),
    )
    for flag in (
        "phone_rendering_enabled",
        "sound_effects_enabled",
        "media_overlays_enabled",
        "phone_voiceover_editor_lanes_enabled",
        "phone_subtitled_media_lanes_enabled",
        "generated_scenes_enabled",
        "phone_subtitled_fullscreen_overlays_enabled",
        "phone_subtitled_video_overlays_enabled",
    ):
        setattr(settings, flag, True)
    settings.generated_scenes_user_ids = ["*"]
    first = compile_phone_narrated_plan(
        [
            NarratedPhoneStep(step_id="s0", media_id=FOOTAGE[0][0], start_s=0.0, end_s=half),
            NarratedPhoneStep(
                step_id="s1", media_id=FOOTAGE[1][0], start_s=half, end_s=SPEAKER_SECONDS
            ),
        ],
        bindings,
        bed,
        voiceover_duration_s=SPEAKER_SECONDS,
        caption_cues=cues,
    )
    settings.phone_render_verified_features = sorted(
        set(first.required_capabilities)
        | {"stillImages", "visualBlocks", "alphaOverlay", "visualVideos", "audioMix"}
        | {"positionedText", "animatedText", "soundEffects"}
    )
    scene, scene_meta = _scene_binding(out, args.scene, None)
    (out / "scene.mp4").write_bytes((out / scene_meta["file"]).read_bytes())
    _render(args.wrong_scene, out / "scene-wrong.mp4")
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
            PHONE_VISUALS_FIELD: [scene.model_dump(mode="json")],
            "variants": [
                {
                    "variant_id": "narrated",
                    "rank": 1,
                    "resolved_archetype": "narrated",
                    "render_destination": "device",
                    "render_status": "awaiting_device",
                    "render_generation_id": "first",
                    "duration_s": first.duration,
                    "caption_cues": cues,
                    "voiceover_caption_style": "sentence",
                    "caption_language": "en",
                    "narration_words": _spoken_words(cues),
                    "ok": False,
                }
            ],
        },
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id="narrated", revision=1, recipe=first),
        base_generation="first",
    )
    variant = job.assembly_plan["variants"][0]
    if scene_host(variant) != "voiceover":
        sys.exit("the Voiceover edit is not offered scenes: check the lane flags")

    words, take_s = voiceover_take(job.assembly_plan, variant)
    answer = SceneProposerOutput(
        ideas=[
            ProposedScene(
                sentence=2,
                quote=VOICE_QUOTE,
                title="The winger's run",
                shows="The winger's run drawn on a pitch",
                mode="segment",
                length_s=args.seconds,
            )
        ]
    )
    ideas = propose_scene_ideas(
        words, take_s=take_s, language="en", segments=False, run_agent=lambda _input: answer
    )
    if len(ideas.ideas) != 1:
        sys.exit(f"the idea was dropped: {ideas.dropped}")
    idea = ideas.ideas[0]
    base = edit_base(job, variant, None, "voiceover")
    start, end = idea.start_s, round(idea.start_s + idea.length_s, 3)
    compiled = compile_editor_ops(
        job,
        base.projected,
        [{"op": "add_overlay", "asset_id": scene.media_id, "start_s": start, "end_s": end}],
        pool_assets={scene.media_id: PoolAsset(scene.gcs_path, "scene", scene.duration_s)},
    )
    draft = merge_editor_draft(base.prior_payload, editor_payload_dump(compiled.payload))
    gj.prepare_editor_commit(
        job,
        "narrated",
        gj.EditorCommitRequest(base_generation="first", media_overlays=draft["media_overlays"]),
        user_id="owner",
        plan_item_id=VOICE_ITEM,
    )
    recipe = device_status(job, "narrated").request.recipe
    required = sorted(recipe.required_capabilities)
    settings.phone_render_verified_features = sorted(
        set(required) | set(settings.phone_render_verified_features)
    )
    validate_phone_pilot_recipe(recipe, allow_editor_media=True)
    (track,) = [t for t in recipe.tracks if t.id == "subtitled-fullscreen"]
    (clip,) = track.clips
    (voice_track,) = [t for t in recipe.tracks if t.id == "narration"]
    (first_voice,) = [t for t in first.tracks if t.id == "narration"]
    if voice_track != first_voice:
        sys.exit("the Save moved or changed her voice")

    mid = (start + end) / 2
    covered = _frame(out / "scene.mp4", mid - start, out / "expected-scene.png")
    colours = {
        media_id: list(_frame(path, 1.0, out / f"expected-{media_id}.png").getpixel((540, 330)))
        for (media_id, _), (path, _) in zip(FOOTAGE, footage, strict=True)
    }
    before_t, after_t = start - 1.0, end + 1.0
    owner = lambda t: FOOTAGE[0][0] if t < half else FOOTAGE[1][0]  # noqa: E731
    samples = [
        {"name": "before", "t": before_t, "x": 540, "y": 330, "rgb": colours[owner(before_t)]},
        {
            "name": "scene",
            "t": mid,
            "x": BACKGROUND_POINT[0],
            "y": BACKGROUND_POINT[1],
            "rgb": list(covered.getpixel(BACKGROUND_POINT)),
        },
        {"name": "after", "t": after_t, "x": 540, "y": 330, "rgb": colours[owner(after_t)]},
    ]
    status = DeviceRenderStatus(
        phase="awaiting_device",
        request=make_device_request(
            job_id=uuid.uuid4(), variant_id="narration", revision=1, recipe=recipe
        ),
    ).model_dump(mode="json")
    (out / "narration-status.json").write_text(json.dumps(status, indent=2))
    e2e = {
        "verified_features": required,
        "cases": {
            "narration": {
                "status_file": "narration-status.json",
                "duration_s": recipe.duration,
                "required_capabilities": required,
                "drop_capability": "visualVideos",
                "clips": [
                    {"media_id": m, "file": p.name}
                    for (m, _), (p, _) in zip(FOOTAGE, footage, strict=True)
                ],
                "visual_files": {f"visual-{scene.media_id}": "scene.mp4"},
                "voiceover_asset_id": f"voiceover-{VOICE_ITEM}",
                "voiceover_file": voice.name,
                "music_asset_id": None,
                "music_file": None,
                "expects_source_audio": False,
                "expects_music_audio": False,
                "expects_narration_audio": True,
                "samples": samples,
            }
        },
    }
    (out / "e2e.json").write_text(json.dumps(e2e, indent=2))
    plan = {
        "mode": "voiceover",
        "scene": args.scene,
        "wrong_scene": args.wrong_scene,
        "idea": {
            "quote": idea.quote,
            "mode": idea.mode,
            "quote_start_s": idea.quote_start_s,
            "start_s": idea.start_s,
            "length_s": idea.length_s,
        },
        "start_s": start,
        "end_s": end,
        "cards": draft["media_overlays"],
        "scene_video": scene_meta,
        "fullscreen_clip": clip.model_dump(mode="json"),
        "voice_clip": voice_track.clips[0].model_dump(mode="json"),
        "recipe_duration_s": recipe.duration,
        "first_recipe_duration_s": first.duration,
        "required_capabilities": required,
        "cues": cues,
        "samples": samples,
    }
    (out / "plan.json").write_text(json.dumps(plan, indent=2, default=str))
    print(f"idea {idea.quote!r} ({idea.mode}) at {start}-{end}s; scene {scene_meta}")
    print(f"recipe {recipe.duration:.2f}s (first {first.duration:.2f}s) caps={required}")
    print("Render it on a simulator from src/apps/ios:")
    print(
        f"  TEST_RUNNER_KRIA_E2E_DIR={out} xcodebuild -project Kria.xcodeproj -scheme Kria "
        "-skipPackagePluginValidation -derivedDataPath .derived-data CODE_SIGNING_ALLOWED=NO "
        "ONLY_ACTIVE_ARCH=YES ARCHS=arm64 COMPILER_INDEX_STORE_ENABLE=NO "
        "-collect-test-diagnostics never "
        '-destination "platform=iOS Simulator,name=iPhone 17 Pro" '
        "-only-testing:KriaTests/DeviceMontageRenderE2ETests/"
        "testVoiceoverNarrationRendersOnTheIPhone test"
    )


def check_voiceover(args: argparse.Namespace, plan: dict) -> None:
    """The export shows her footage, then the scene over the passage, then her footage again;
    her voice runs on under the scene at the level it has around it; the video keeps its length.
    Controls that must fail: a different scene, and the export with one second silenced."""
    out: Path = args.out
    export = out / "frames" / "narration.mp4"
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
    half = SPEAKER_SECONDS / 2
    footage = {
        name: Image.new(
            "RGB",
            frames[name].size,
            tuple(Image.open(out / f"expected-{media}.png").getpixel((540, 330))),
        )
        for name, t in (("before", start - 1.0), ("after", end + 1.0))
        for media in [FOOTAGE[0][0] if t < half else FOOTAGE[1][0]]
    }
    diffs = {
        "scene_vs_right_scene": _mean_diff(frames["scene"], right),
        "scene_vs_wrong_scene": _mean_diff(frames["scene"], wrong),
        "before_vs_footage": _mean_diff(frames["before"], footage["before"]),
        "after_vs_footage": _mean_diff(frames["after"], footage["after"]),
    }
    exported, voice = _levels(export), _levels(out / "voice.m4a")
    lo, hi = int(start * 10) - 5, int(end * 10) + 5
    # The mix may set the voice's level; it must be one level, the same under the scene as around
    # it, so the export is held to the voice scaled by its own gain before the scene.
    calibration = [i for i in range(max(0, lo - 15), lo) if voice[i][0] > 0.02]
    gain = sum(exported[i][0] / voice[i][0] for i in calibration) / max(len(calibration), 1)
    scaled = [(p * gain, r * gain) for p, r in voice]
    deviation = _worst_deviation(exported, scaled, lo, hi)
    cut = [(0.0, 0.0) if lo + 10 <= i < lo + 20 else level for i, level in enumerate(exported)]
    cut_deviation = _worst_deviation(cut, scaled, lo, hi)
    duration = _duration(export)
    checks = {
        "idea_quotes_her_voiceover": plan["idea"]["quote"] == VOICE_QUOTE,
        "segment_answer_kept_as_a_cover": plan["idea"]["mode"] == "cover",
        "video_keeps_its_length": abs(plan["recipe_duration_s"] - plan["first_recipe_duration_s"])
        < 1e-6,
        "export_duration_matches_recipe": abs(duration - plan["recipe_duration_s"]) < 0.1,
        "covered_frame_is_the_scene": diffs["scene_vs_right_scene"] < 12,
        "footage_before_the_scene": diffs["before_vs_footage"] < 12,
        "footage_back_after_the_scene": diffs["after_vs_footage"] < 12,
        "wrong_scene_control_rejected": diffs["scene_vs_wrong_scene"]
        > 2 * max(diffs["scene_vs_right_scene"], 4),
        "voice_unbroken_under_the_scene": bool(calibration) and deviation < 0.25,
        "silenced_second_control_rejected": cut_deviation >= 0.25,
    }
    report = {
        "export": str(export),
        "duration_s": duration,
        "diffs": diffs,
        "voice_gain": gain,
        "audio_worst_deviation_from_voice_under_scene": deviation,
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


SEGMENT_SCENES = (("big_number", 90), ("comparison", 90))


def _segment_recipe(out: Path, speaker: PhoneSourceBinding, cues: list[dict]) -> dict:
    """Both scenes placed the way a creator gets them: chat's ``add_scene_segment`` (one bundle,
    an opening scene and one between her first two sentences), then the editor Save that pins
    the device recipe. Production code at every step but storage and the database."""
    from app.agents.edit_copilot import _parse_op, _ParseState
    from app.routes import generative_jobs as gj
    from app.services.client_protocol import (
        SCENE_SEGMENTS_FEATURE,
        set_client_features,
        set_client_protocol,
    )
    from app.services.device_render import device_status, pin_device_request
    from app.services.kria_editor_ops import (
        build_editor_snapshot,
        compile_editor_ops,
        project_editor_draft,
    )
    from app.services.phone_sources import PHONE_SOURCES_FIELD, PHONE_VISUALS_FIELD
    from app.services.phone_subtitled_editor import project_phone_subtitled_editor_sections

    (opening, opening_meta), (between, between_meta) = (
        _scene_binding(out, name, frames) for name, frames in SEGMENT_SCENES
    )
    for flag in (
        "phone_rendering_enabled",
        "sound_effects_enabled",
        "media_overlays_enabled",
        "phone_subtitled_editor_lanes_enabled",
        "phone_subtitled_media_lanes_enabled",
        "generated_scenes_enabled",
        "phone_subtitled_fullscreen_overlays_enabled",
        "phone_subtitled_video_overlays_enabled",
    ):
        setattr(settings, flag, True)
    settings.generated_scenes_user_ids = ["*"]
    set_client_protocol(settings.scene_segments_min_client_protocol)
    set_client_features(SCENE_SEGMENTS_FEATURE)
    first = compile_phone_subtitled_plan(
        (speaker,), caption_cues=cues, caption_style="sentence", visuals=(opening, between)
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            PHONE_SOURCES_FIELD: [speaker.model_dump(mode="json")],
            PHONE_VISUALS_FIELD: [v.model_dump(mode="json") for v in (opening, between)],
            "variants": [
                {
                    "variant_id": "subtitled",
                    "resolved_archetype": "subtitled",
                    "render_destination": "device",
                    "render_status": "awaiting_device",
                    "render_generation_id": "first",
                    "duration_s": first.duration,
                    "caption_cues": cues,
                    "voiceover_caption_style": "sentence",
                    "output_url": "https://storage.example/out.mp4",
                }
            ],
        },
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id="subtitled", revision=1, recipe=first),
        base_generation="first",
    )
    pause = round((cues[0]["end_s"] + cues[1]["start_s"]) / 2, 3)
    pool = [
        {"id": v.media_id, "kind": "scene", "subject": name, "duration_s": v.duration_s}
        for v, (name, _) in zip((opening, between), SEGMENT_SCENES, strict=True)
    ]
    variant = job.assembly_plan["variants"][0]
    base = project_editor_draft(variant, {}, job)
    snapshot = build_editor_snapshot(job, base, clip_context={"generated_overlay_pool": pool})
    asked = [
        {"op": "add_scene_segment", "asset_id": opening.media_id, "at_s": 0},
        {"op": "add_scene_segment", "asset_id": between.media_id, "at_s": pause},
    ]
    ops = [_parse_op(op, snapshot, _ParseState(0.9)) for op in asked]
    if None in ops:
        sys.exit(f"the copilot parser refused {asked}: families {snapshot['allowed_op_families']}")
    compiled = compile_editor_ops(
        job,
        base,
        ops,
        pool_assets={
            v.media_id: PoolAsset(v.gcs_path, "scene", v.duration_s) for v in (opening, between)
        },
    )
    payload = compiled.payload.model_copy(
        update={"base_generation": gj.variant_render_baseline(variant)}
    )
    gj.prepare_editor_commit(job, "subtitled", payload, user_id="owner", plan_item_id="item")
    saved = job.assembly_plan["variants"][0]
    receipt = ("resolved_archetype", "render_destination", "phone_insert_clips", "silence_cut")
    return {
        "editor": {
            # KRI-1737: what the iPhone editor reads after the Save: its sections and the receipt.
            "sections": {
                **project_phone_subtitled_editor_sections(job.assembly_plan, saved),
                "caption_cues": saved["caption_cues"],
                "caption_meta": {"enabled": True, "style": saved["voiceover_caption_style"]},
            },
            "variant": {key: saved[key] for key in receipt if key in saved},
        },
        "recipe": device_status(job, "subtitled").request.recipe,
        "visuals": (opening, between),
        "meta": (opening_meta, between_meta),
        "take_points": [0.0, pause],
        "draft_rows": [
            r for r in payload.media_overlays or [] if r.get("display_mode") == "segment"
        ],
    }


def _scene_windows(recipe) -> list[tuple[str, float, float]]:  # noqa: ANN001
    (track,) = [t for t in recipe.tracks if t.id == "subtitled"]
    return [
        (c.source_asset_id, c.timeline_start, c.timeline_start + c.source_duration)
        for c in sorted(track.clips, key=lambda c: c.timeline_start)
        if c.source_asset_id.startswith("visual-")
    ]


def prepare_segment(args: argparse.Namespace) -> None:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    take, cues = _speaker(out)
    speaker = _speaker_binding(take)
    settings.phone_render_verified_features = sorted(
        {"stillImages", "visualBlocks", "alphaOverlay", "visualVideos", "audioMix", "soundEffects"}
        | {"positionedText", "animatedText", "basicComposition", "local1080Export"}
    )
    built = _segment_recipe(out, speaker, cues)
    recipe = built["recipe"]
    required = sorted(recipe.required_capabilities)
    settings.phone_render_verified_features = sorted(
        set(required) | set(settings.phone_render_verified_features)
    )
    validate_phone_pilot_recipe(recipe, allow_editor_media=True)
    windows = _scene_windows(recipe)
    if len(windows) != 2:
        sys.exit(f"expected two scene segments on the main track, got {windows}")
    (_, a0, a1), (_, b0, b1) = windows

    def scene_rgb(meta: dict, t: float, name: str) -> list[int]:
        return list(
            _frame(out / meta["file"], t, out / f"expected-{name}.png").getpixel(BACKGROUND_POINT)
        )

    opening_meta, between_meta = built["meta"]
    samples = [
        {
            "name": "opening",
            "t": (a0 + a1) / 2,
            "x": BACKGROUND_POINT[0],
            "y": BACKGROUND_POINT[1],
            "rgb": scene_rgb(opening_meta, (a1 - a0) / 2, "opening"),
        },
        {"name": "talk", "t": (a1 + b0) / 2, "x": 540, "y": 330, "rgb": GREY},
        {
            "name": "between",
            "t": (b0 + b1) / 2,
            "x": BACKGROUND_POINT[0],
            "y": BACKGROUND_POINT[1],
            "rgb": scene_rgb(between_meta, (b1 - b0) / 2, "between"),
        },
        {"name": "after", "t": b1 + 1.0, "x": 540, "y": 330, "rgb": GREY},
    ]
    captions = [layer for layer in recipe.text_layers if layer.id.startswith("caption")]
    region = _caption_region(
        captions[0], canvas_width=recipe.canvas.width, canvas_height=recipe.canvas.height
    )
    first_word = cues[0]["start_s"] + (a1 - a0)
    caption_samples = [
        {
            "name": "before-first-word",
            "t": round(first_word - 0.2, 3),
            "region": region,
            "expect_text": False,
        },
        {
            "name": "first-sentence",
            "t": round((a1 + b0) / 2, 3),
            "region": region,
            "expect_text": True,
        },
        {"name": "second-sentence", "t": round(b1 + 1.0, 3), "region": region, "expect_text": True},
    ]
    status = DeviceRenderStatus(
        phase="awaiting_device",
        request=make_device_request(
            job_id=uuid.uuid4(), variant_id="talking_head", revision=1, recipe=recipe
        ),
    ).model_dump(mode="json")
    (out / "subtitled-status.json").write_text(json.dumps(status, indent=2))
    e2e = {
        "verified_features": required,
        "cases": {
            "talking_head": {
                "status_file": "subtitled-status.json",
                "duration_s": recipe.duration,
                "required_capabilities": required,
                "drop_capability": "visualVideos",
                "clips": [{"media_id": SPEAKER_ID, "file": "take.mp4"}],
                "visual_files": {
                    visual.render_asset().id: meta["file"]
                    for visual, meta in zip(built["visuals"], built["meta"], strict=True)
                },
                "music_asset_id": None,
                "music_file": None,
                "expects_source_audio": True,
                "expects_music_audio": False,
                "expects_narration_audio": False,
                "samples": samples,
                "caption_samples": caption_samples,
            }
        },
    }
    (out / "e2e.json").write_text(json.dumps(e2e, indent=2))
    plan = {
        "mode": "segment",
        "scenes": [
            {"name": name, "asset_id": asset_id, "start_s": start, "end_s": end, **meta}
            for (name, _), (asset_id, start, end), meta in zip(
                SEGMENT_SCENES, windows, built["meta"], strict=True
            )
        ],
        "take_points": built["take_points"],
        "draft_rows": built["draft_rows"],
        "cues": cues,
        "caption_layers": [
            {
                "id": layer.id,
                "start": layer.start,
                "end": layer.end,
                "text": " ".join(run.text for run in layer.runs),
            }
            for layer in captions
        ],
        "recipe_duration_s": recipe.duration,
        "required_capabilities": required,
        "samples": samples,
        "caption_samples": caption_samples,
    }
    (out / "plan.json").write_text(json.dumps(plan, indent=2, default=str))
    sections = built["editor"]["sections"]
    rows = [r for r in sections.get("media_overlays") or [] if r.get("display_mode") == "segment"]
    editor = {
        **built["editor"],
        "take": {"file": "take.mp4", "duration_s": _duration(take)},
        "scene_files": {
            row["id"]: meta["file"]
            for row in rows
            for visual, meta in zip(built["visuals"], built["meta"], strict=True)
            if row["src_gcs_path"] == visual.gcs_path
        },
    }
    (out / "editor-preview.json").write_text(json.dumps(editor, indent=2, default=str))
    for scene in plan["scenes"]:
        print(f"scene {scene['name']}: {scene['start_s']:.3f}-{scene['end_s']:.3f}s on the video")
    print(f"recipe {recipe.duration:.3f}s caps={required}")
    print("Render it on a simulator from src/apps/ios (see the cover mode's printed command).")


def _caption_region(
    layer, *, canvas_width: int, canvas_height: int, pad: float = 56.0
) -> list[int]:  # noqa: ANN001
    runs = layer.runs
    x0 = max(0.0, min(r.x for r in runs) - pad)
    x1 = min(float(canvas_width), max(r.x + len(r.text) * r.font_size * 0.66 for r in runs) + pad)
    y0 = max(0.0, min(r.baseline_y - r.font_size * 1.1 for r in runs) - pad)
    y1 = min(float(canvas_height), max(r.baseline_y + r.font_size * 0.4 for r in runs) + pad)
    return [round(x0), round(y0), round(x1), round(y1)]


def _pcm(video: Path, rate: int = 16000) -> list[float]:
    raw = _run(
        "ffmpeg", "-v", "error", "-i", str(video), "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"
    )
    return [v / 32768 for v in struct.unpack(f"<{len(raw) // 2}h", raw[: len(raw) // 2 * 2])]


def _level(
    pcm: list[float], start_s: float, window_s: float, rate: int = 16000
) -> tuple[float, float]:
    """(pilot amplitude by Goertzel, broadband RMS) of ``pcm`` from ``start_s`` on."""
    lo, hi = max(0, int(round(start_s * rate))), int(round((start_s + window_s) * rate))
    values = pcm[lo:hi]
    if not values:
        return 0.0, 0.0
    coefficient = 2 * math.cos(2 * math.pi * PILOT_HZ / rate)
    s1 = s2 = energy = 0.0
    for sample in values:
        s1, s2 = sample + coefficient * s1 - s2, s1
        energy += sample * sample
    power = s1 * s1 + s2 * s2 - coefficient * s1 * s2
    return 2 * math.sqrt(max(power, 0.0)) / len(values), math.sqrt(energy / len(values))


def _take_time(t: float, scenes: list[tuple[float, float]]) -> float | None:
    """Where output second ``t`` reads the take, or None inside a scene."""
    shift = 0.0
    for start, end in scenes:
        if t >= end:
            shift += end - start
        elif t >= start:
            return None
    return t - shift


def _splice_deviation(
    export: list[float],
    take: list[float],
    scenes: list[tuple[float, float]],
    duration: float,
    *,
    window_s: float = 0.1,
    margin_s: float = 0.03,
) -> tuple[float, float, list[str]]:
    """Worst deviation of the export from the take spliced at the scenes (speech windows), the
    loudest window inside a scene, and the speech windows that strayed."""
    worst, loudest, strays = 0.0, 0.0, []
    t = 0.0
    while t + window_s <= duration - 0.05:
        lo, hi = t, t + window_s
        inside = [s for s in scenes if lo < s[1] and hi > s[0]]
        if inside:
            start, end = inside[0]
            if lo >= start + margin_s and hi <= end - margin_s:
                loudest = max(loudest, _level(export, lo, window_s)[1])
        else:
            source = _take_time(lo, scenes)
            got, want = _level(export, lo, window_s), _level(take, source, window_s)
            deviation = max(abs(g - w) / (w + 0.01) for g, w in zip(got, want, strict=True))
            if deviation > worst:
                worst = deviation
            if deviation >= 0.15:
                strays.append(f"{lo:.2f}s")
        t = round(t + window_s, 6)
    return worst, loudest, strays


def _edge_sliver(export: list[float], scenes: list[tuple[float, float]]) -> float:
    """Loudest 20 ms just inside each scene edge: a speech-cut audio handle would show here."""
    return max(
        _level(export, at, 0.02)[1] for start, end in scenes for at in (start + 0.005, end - 0.025)
    )


def _marker_x(frame: Image.Image) -> float | None:
    """Left edge of the black marker the take's picture carries (it moves 90 px a second)."""
    row = [frame.getpixel((x, 160)) for x in range(frame.width)]
    dark = [x for x, rgb in enumerate(row) if max(rgb) < 40]
    return float(dark[0]) if dark else None


def check_segment(args: argparse.Namespace, plan: dict) -> None:
    out: Path = args.out
    export = out / "frames" / args.video
    if not export.exists():
        sys.exit(f"no export at {export}: run the simulator test first")
    name = Path(args.video).stem
    folder = out / ("check" if args.video == "talking_head.mp4" else f"check-{name}")
    folder.mkdir(exist_ok=True)
    scenes = [(s["start_s"], s["end_s"]) for s in plan["scenes"]]
    (a0, a1), (b0, b1) = scenes
    frame_times = {
        "opening": (a0 + a1) / 2,
        "opening-last-frame": a1 - 1.5 / 30,
        "talk-first-frame": a1 + 0.5 / 30,
        "talk": (a1 + b0) / 2,
        "between-first-frame": b0 + 0.5 / 30,
        "between": (b0 + b1) / 2,
        "after-first-frame": b1 + 0.5 / 30,
        "after": b1 + 1.0,
    }
    frames = {name: _frame(export, t, folder / f"{name}.png") for name, t in frame_times.items()}
    # Both scenes at the same offset into their own clip: the one playing must match, the other
    # (the wrong-content control) must not.
    offsets = {
        name: t - next(s for s, e in scenes if s <= t < e)
        for name, t in frame_times.items()
        if any(s <= t < e for s, e in scenes)
    }
    scene_frames = {
        name: [
            _frame(out / s["file"], offset, folder / f"expected-{name}-{s['name']}.png")
            for s in plan["scenes"]
        ]
        for name, offset in offsets.items()
    }
    grey = Image.new("RGB", frames["talk"].size, tuple(GREY))
    diffs: dict[str, float] = {}
    for name, frame in frames.items():
        t = frame_times[name]
        index = next((i for i, (s, e) in enumerate(scenes) if s <= t < e), None)
        if index is None:
            diffs[f"{name}_vs_speaker"] = _mean_diff(frame, grey)
        else:
            right, wrong = scene_frames[name][index], scene_frames[name][1 - index]
            diffs[f"{name}_vs_its_scene"] = _mean_diff(frame, right)
            diffs[f"{name}_vs_other_scene"] = _mean_diff(frame, wrong)
    # The take resumes at the second it stopped: the marker shows which second is on screen.
    resumed = {
        name: {
            "take_s": _take_time(frame_times[name], scenes),
            "marker_x": _marker_x(frames[name]),
        }
        for name in ("talk-first-frame", "talk", "after-first-frame", "after")
    }
    resume_errors = [
        abs(row["marker_x"] - 90 * row["take_s"])
        if row["marker_x"] is not None and row["take_s"] is not None
        else math.inf
        for row in resumed.values()
    ]
    exported, take = _pcm(export), _pcm(out / "take.mp4")
    duration = _duration(export)
    deviation, loudest_in_scene, strays = _splice_deviation(exported, take, scenes, duration)
    unshifted, _, _ = _splice_deviation(exported, take, [(0.0, 0.0)], duration)
    muted = list(exported)
    lo = int((a1 + 1.0) * 16000)
    muted[lo : lo + 16000] = [0.0] * 16000
    silenced, _, _ = _splice_deviation(muted, take, scenes, duration)
    sliver = _edge_sliver(exported, scenes)
    expected_caption_starts = []
    for cue in plan["cues"]:
        point = cue["start_s"]
        out_t = point
        for (s, e), take_point in zip(scenes, plan["take_points"], strict=True):
            if take_point <= point + 1e-6:
                out_t += e - s
        expected_caption_starts.append(round(out_t, 3))
    caption_starts = [round(layer["start"], 3) for layer in plan["caption_layers"]]
    captions_in_scenes = [
        layer["id"]
        for layer in plan["caption_layers"]
        if any(layer["start"] < e - 1e-3 and layer["end"] > s + 1e-3 for s, e in scenes)
    ]
    checks = {
        "export_duration_matches_recipe": abs(duration - plan["recipe_duration_s"]) < 0.1,
        "video_grew_by_both_scenes": abs(
            duration - (SPEAKER_SECONDS + sum(e - s for s, e in scenes))
        )
        < 0.1,
        "opening_frame_is_the_opening_scene": diffs["opening_vs_its_scene"] < 12
        and diffs["opening_vs_other_scene"] > 2 * max(diffs["opening_vs_its_scene"], 4),
        "between_frame_is_the_between_scene": diffs["between_vs_its_scene"] < 12
        and diffs["between_vs_other_scene"] > 2 * max(diffs["between_vs_its_scene"], 4),
        "scene_runs_to_its_last_frame": diffs["opening-last-frame_vs_its_scene"] < 12
        and diffs["between-first-frame_vs_its_scene"] < 12,
        "speaker_back_on_the_next_frame": diffs["talk-first-frame_vs_speaker"] < 12
        and diffs["after-first-frame_vs_speaker"] < 12,
        "take_resumes_at_the_second_it_stopped": max(resume_errors) <= 6,
        "speaker_between_and_after": diffs["talk_vs_speaker"] < 12
        and diffs["after_vs_speaker"] < 12,
        "talk_is_the_take_spliced_at_the_scenes": deviation < 0.15,
        "silent_inside_the_scenes": loudest_in_scene < 0.003,
        "no_speech_sliver_at_scene_edges": sliver < 0.003,
        "captions_start_on_their_words": caption_starts == expected_caption_starts,
        "no_caption_over_a_scene": not captions_in_scenes,
        "unshifted_take_control_rejected": unshifted >= 0.15,
        "silenced_second_control_rejected": silenced >= 0.15,
    }
    report = {
        "export": str(export),
        "duration_s": duration,
        "scenes": plan["scenes"],
        "diffs": diffs,
        "audio": {
            "worst_deviation_from_spliced_take": deviation,
            "speech_windows_that_strayed": strays,
            "loudest_rms_inside_a_scene": loudest_in_scene,
            "loudest_rms_20ms_inside_a_scene_edge": sliver,
            "control_unshifted_take_deviation": unshifted,
            "control_one_second_silenced_deviation": silenced,
        },
        "captions": {"expected_starts": expected_caption_starts, "recipe_starts": caption_starts},
        "resumed": resumed,
        "checks": checks,
        "frames": {name: str(folder / f"{name}.png") for name in frames},
    }
    names = ("opening", "talk-first-frame", "talk", "between", "after-first-frame", "after")
    montage = Image.new("RGB", (len(names) * 270, 480))
    for index, name in enumerate(names):
        montage.paste(frames[name].resize((270, 480)), (index * 270, 0))
    montage.save(folder / "montage.png")
    report["montage"] = str(folder / "montage.png")
    (folder / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    if not all(checks.values()):
        sys.exit(1)


# KRI-1717, `--mode montage`: three silent colour clips under her own song, a click on every beat
# of 16 frames (112.5 BPM) over a quiet 220 Hz bed, the song starting on its tenth beat. Six beats
# (3.2 s) is the whole-beat span nearest 3 s, so `L` visibly snaps.
MONTAGE_CLIPS = (("clip-0", "0x2a9d8f", 4), ("clip-1", "0xe76f51", 5), ("clip-2", "0xe9c46a", 4))
# References whose keyframes all fit in the 96 frames the beats give a scene.
MONTAGE_SCENES = ("big_number", "numbered_steps")
MONTAGE_WRONG_SCENE = "route_map"
MONTAGE_BEAT_S = 16 / 30
MONTAGE_SONG_START_BEAT = 10
MONTAGE_SONG_S = 40.0
CLICK_HZ, BED_HZ = 1000, 220
CLIP_POINT = (540, 330)


def _song(out: Path) -> Path:
    """Her song: a 30 ms click on every beat, sample-exact, over a quiet bed, as AAC."""
    import wave

    rate = 44100
    clicks = {round(k * MONTAGE_BEAT_S * rate) for k in range(int(MONTAGE_SONG_S / MONTAGE_BEAT_S))}
    burst = int(0.03 * rate)
    samples = bytearray()
    since = burst
    for n in range(int(MONTAGE_SONG_S * rate)):
        since = 0 if n in clicks else since + 1
        value = 0.08 * math.sin(2 * math.pi * BED_HZ * n / rate)
        if since < burst:
            value += 0.5 * math.sin(2 * math.pi * CLICK_HZ * since / rate)
        samples += struct.pack("<h", int(value * 32767))
    raw = out / "song.wav"
    with wave.open(str(raw), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(samples))
    path = out / "song.m4a"
    _ffmpeg("-i", str(raw), "-c:a", "aac", "-b:a", "192k", str(path))
    return path


def prepare_montage(args: argparse.Namespace) -> None:
    """KRI-1717: two scenes become clips of a phone Montage under her beat-synced song.

    The production path on a pinned unified-montage ``guided_story`` job: the clip length from
    the song's beats (`scene_clips.scene_length`), the real scene renders at that length, each
    scene admitted as a scene clip source (`scene_clips.admit`), placed by the compile-only
    ``add_scene_clip`` op at the room `scene_clips.next_index` picks (the opening, then between
    clip 1 and clip 2), the drafts merged as the scene set writes them, and the real Save
    (`prepare_editor_commit`). The pinned recipe goes into the ``music`` case of
    `DeviceMontageRenderE2ETests` (`testLicensedMusicBedReplacesOriginalAudioOnTheIPhone`).
    """
    import copy
    import hashlib

    from app.kria.render_assets import RenderFingerprint
    from app.pipeline.guided_story import GuidedStoryExecutionPlan, compile_execution_plan
    from app.pipeline.phone_guided_plan import compile_phone_guided_plan
    from app.pipeline.phone_recipe_shared import PhoneSongBed
    from app.routes import generative_jobs as gj
    from app.schemas.edit_proposal import (
        EditProposalSnapshot,
        FastMontageCut,
        MediaRef,
        StoryBeat,
        canonical_media_digest,
    )
    from app.schemas.user_song import UserSongPlan
    from app.services import scene_clips as clips
    from app.services.device_render import device_status, pin_device_request
    from app.services.kria_editor_ops import (
        compile_editor_ops,
        editor_payload_dump,
        merge_editor_draft,
        project_editor_draft,
    )
    from app.services.phone_sources import PHONE_SOURCES_FIELD

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    for flag in (
        "phone_rendering_enabled",
        "guided_story_editor_v2_enabled",
        "kria_guided_timeline_ops",
        "edit_transitions_enabled",
        "phone_editor_media_enabled",
        "visual_blocks_enabled",
    ):
        setattr(settings, flag, True)
    settings.phone_render_verified_features = sorted(
        {"stillImages", "visualBlocks", "alphaOverlay", "visualVideos", "audioMix", "musicBed"}
        | {"positionedText", "animatedText", "authoredText", "basicComposition"}
        | {"local1080Export", "crossfade"}
    )
    beat = MONTAGE_BEAT_S
    start = round(MONTAGE_SONG_START_BEAT * beat, 6)
    durations = [round(beats * beat, 3) for _, _, beats in MONTAGE_CLIPS]
    footage = [_footage(out, media_id, color, 6.0) for media_id, color, _ in MONTAGE_CLIPS]
    song = _song(out)
    item_id = "item"
    refs = [
        MediaRef(
            lane="clip",
            media_id=binding.media_id,
            gcs_path=binding.proxy_path,
            generation=binding.generation,
            kind="video",
            duration_s=binding.original.duration_s,
        )
        for _, binding in footage
    ]
    total = round(sum(durations), 3)
    snapshot = EditProposalSnapshot(
        direction="fast_montage",
        duration_s=total,
        title="Match day",
        video_reuse_policy="once",
        media=refs,
        fast_cuts=[
            FastMontageCut(
                cut_id=f"cut-{i}",
                media_id=ref.media_id,
                source_start_s=1.0,
                source_end_s=1.0 + duration,
                output_duration_s=duration,
                role="hook" if i == 0 else "build",
            )
            for i, (ref, duration) in enumerate(zip(refs, durations, strict=True))
        ],
        story_beats=[
            StoryBeat(
                beat_id="story",
                topic="Match day",
                media_ids=[ref.media_id for ref in refs],
                duration_s=total,
            )
        ],
        user_song=UserSongPlan(
            mode="background",
            plan_item_id=item_id,
            generation=77,
            duration_s=MONTAGE_SONG_S,
            window_start_s=start,
            window_end_s=round(start + total, 3),
        ),
    )
    guided = {
        "proposal_version": 1,
        "media_digest": canonical_media_digest(refs),
        "approved_proposal": snapshot.model_dump(mode="json"),
        "media_identities": [
            {k: getattr(m, k) for k in ("lane", "media_id", "gcs_path", "generation", "kind")}
            for m in refs
        ],
    }
    plan = compile_execution_plan(guided, track=None)
    plan["text_elements"] = []
    bindings = tuple(binding for _, binding in footage)
    bed = PhoneSongBed(
        plan_item_id=item_id,
        generation="77",
        fingerprint=RenderFingerprint(
            sha256=hashlib.sha256(song.read_bytes()).hexdigest(), byte_count=song.stat().st_size
        ),
        duration_s=_duration(song),
    )
    variant = {
        "variant_id": "guided_story",
        "resolved_archetype": "guided_story",
        "render_destination": "device",
        "render_status": "awaiting_device",
        "render_generation_id": "first",
        "duration_s": plan["resolved_duration_s"],
        "text_mode": "agent_text",
        "intro_mode": "linear",
        "intro_layout": "linear",
        "text_elements": [],
    }
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        status="awaiting_device",
        current_phase=None,
        assembly_plan={
            "guided_edit": guided,
            "guided_story_execution_plan": plan,
            "unified_montage": {"user_song": {"mode": "background", "window_start_s": start}},
            PHONE_SOURCES_FIELD: [b.model_dump(mode="json") for b in bindings],
            "variants": [variant],
        },
    )
    pin_device_request(
        job,
        make_device_request(
            job_id=job.id,
            variant_id="guided_story",
            revision=1,
            recipe=compile_phone_guided_plan(
                GuidedStoryExecutionPlan.model_validate(plan), bindings, song=bed
            ),
        ),
        base_generation="first",
    )
    before = device_status(job, "guided_story").request.recipe
    song_beats = [k * beat for k in range(1, int(MONTAGE_SONG_S / beat))]
    video_beats = [b - start for b in song_beats if b - start >= 0]

    def variant_now() -> dict:
        return job.assembly_plan["variants"][0]

    payload: dict = {}
    placed = []
    for name in MONTAGE_SCENES:
        edit = project_editor_draft(variant_now(), payload, job)
        slots = clips.timeline(job, edit)
        scenes = clips.scene_sources(edit)
        at = clips.next_index([slot.media_id in scenes for slot in slots])
        at_s = 0.0 if at == 0 else slots[at - 1].end_s
        length, snapped = clips.scene_length(at_s, video_beats)
        binding, meta = _scene_binding(out, name, round(length * 30))
        receipt = {"length_s": binding.duration_s, "at_s": round(at_s, 3), "on_beats": snapped}
        admitted = copy.deepcopy(job.assembly_plan)
        clips.admit(job, admitted, "guided_story", binding, receipt)
        job.assembly_plan = admitted
        edit = project_editor_draft(variant_now(), payload, job)
        compiled = compile_editor_ops(
            job,
            edit,
            [{"op": "add_scene_clip", "asset_id": binding.media_id, "at_index": at}],
            pool_assets={binding.media_id: PoolAsset(binding.gcs_path, "scene", length)},
        )
        payload = merge_editor_draft(payload, editor_payload_dump(compiled.payload))
        placed.append(
            {
                "name": name,
                "asset_id": binding.media_id,
                "at_index": at,
                "at_s": round(at_s, 4),
                "length_s": length,
                "on_beats": snapped,
                **meta,
            }
        )
    _render(MONTAGE_WRONG_SCENE, out / "scene-wrong.mp4")
    # KRI-1741: what the iPhone editor reads before and after the Save, from the route's projection.
    unsigned = {"sign_url": lambda path, _ttl: f"https://media.invalid/{path}"}
    draft_read = gj._guided_v2_timeline_projection(job, variant_now(), **unsigned)
    gj.prepare_editor_commit(job, "guided_story", gj.EditorCommitRequest.model_validate(payload))
    saved_read = gj._guided_v2_timeline_projection(job, variant_now(), **unsigned)
    recipe = device_status(job, "guided_story").request.recipe
    required = sorted(recipe.required_capabilities)
    settings.phone_render_verified_features = sorted(
        set(required) | set(settings.phone_render_verified_features)
    )
    validate_phone_pilot_recipe(recipe, allow_editor_media=True)
    (story,) = [t for t in recipe.tracks if t.kind == "video"]
    segments = [
        {
            "asset": clip.source_asset_id,
            "start_s": round(clip.timeline_start, 4),
            "end_s": round(clip.timeline_start + clip.source_duration, 4),
            "source_start_s": round(clip.source_start, 4),
            "volume": clip.volume,
        }
        for clip in sorted(story.clips, key=lambda c: c.timeline_start)
    ]
    colours = {media_id: colour for media_id, colour, _ in MONTAGE_CLIPS}
    by_asset = {f"visual-{scene['asset_id']}": scene for scene in placed}
    for segment in segments:
        scene = by_asset.get(segment["asset"])
        segment["kind"] = "scene" if scene else "clip"
        segment["name"] = (
            scene["name"]
            if scene
            else next(media_id for media_id in colours if segment["asset"].endswith(media_id))
        )
    samples = []
    for segment in segments:
        mid = (segment["start_s"] + segment["end_s"]) / 2
        if segment["kind"] == "scene":
            local = mid - segment["start_s"]
            file = out / by_asset[segment["asset"]]["file"]
            rgb = list(
                _frame(file, local, out / f"expected-{segment['name']}.png").getpixel(
                    BACKGROUND_POINT
                )
            )
            point = BACKGROUND_POINT
        else:
            value = int(colours[segment["name"]], 16)
            rgb, point = [value >> 16, (value >> 8) & 255, value & 255], CLIP_POINT
        samples.append(
            {"name": segment["name"], "t": round(mid, 3), "x": point[0], "y": point[1], "rgb": rgb}
        )
    (song_asset,) = [t for t in recipe.tracks if t.id == "song"][0].clips
    status = DeviceRenderStatus(
        phase="awaiting_device",
        request=make_device_request(job_id=job.id, variant_id="music", revision=1, recipe=recipe),
    ).model_dump(mode="json")
    (out / "montage-status.json").write_text(json.dumps(status, indent=2))
    e2e = {
        "verified_features": required,
        "cases": {
            "music": {
                "status_file": "montage-status.json",
                "duration_s": recipe.duration,
                "required_capabilities": required,
                "drop_capability": "visualVideos",
                "clips": [{"media_id": b.media_id, "file": p.name} for p, b in footage],
                "music_asset_id": recipe.audio.music_asset_id,
                "music_file": song.name,
                "visual_files": {f"visual-{s['asset_id']}": s["file"] for s in placed},
                "expects_source_audio": False,
                "expects_music_audio": True,
                "expects_narration_audio": False,
                "samples": samples,
            }
        },
    }
    (out / "e2e.json").write_text(json.dumps(e2e, indent=2))
    plan_out = {
        "mode": "montage",
        "beat_s": beat,
        "song_start_s": start,
        "clip_durations_s": durations,
        "clip_colours": colours,
        "scenes": placed,
        "wrong_scene": MONTAGE_WRONG_SCENE,
        "segments": segments,
        "song_bed": {
            "asset": song_asset.source_asset_id,
            "timeline_start": song_asset.timeline_start,
            "source_start": song_asset.source_start,
            "source_duration": song_asset.source_duration,
            "volume": song_asset.volume,
        },
        "recipe_duration_s": recipe.duration,
        "recipe_duration_before_s": before.duration,
        "draft_slots": [
            {k: row.get(k) for k in ("slot_id", "clip_index", "in_s", "duration_s", "muted")}
            | {"transition_after": row.get("transition_after")}
            for row in payload["timeline_slots"]
        ],
        "required_capabilities": required,
        "samples": samples,
    }
    (out / "plan.json").write_text(json.dumps(plan_out, indent=2, default=str))
    scene_files = {s["asset_id"]: s["file"] for s in placed}
    footage_files = {b.media_id: p.name for p, b in footage}
    editor = {
        "slots": {"draft": payload["timeline_slots"], "saved": saved_read["slots"]},
        "clip_files": {
            read: {
                str(clip["clip_index"]): (scene_files | footage_files)[clip["media_id"]]
                for clip in projection["clips"]
            }
            for read, projection in (("draft", draft_read), ("saved", saved_read))
        },
        "song_file": song.name,
    }
    (out / "editor-preview.json").write_text(json.dumps(editor, indent=2, default=str))
    for segment in segments:
        print(f"{segment['kind']} {segment['name']}: {segment['start_s']}-{segment['end_s']}s")
    print(f"recipe {recipe.duration:.3f}s (was {before.duration:.3f}s) caps={required}")
    print(
        "Render it on a simulator from src/apps/ios with the cover mode's command and "
        "-only-testing:KriaTests/DeviceMontageRenderE2ETests/"
        "testLicensedMusicBedReplacesOriginalAudioOnTheIPhone"
    )
    print(
        "Export the editor's preview with -only-testing:KriaTests/SceneClipPreviewE2ETests, then "
        "check --video preview-draft.mp4 and check --video preview-saved.mp4"
    )


def _label(pixel: tuple, colours: dict[str, str]) -> str:
    """The clip whose colour this pixel is, else ``scene``."""
    for name, colour in colours.items():
        value = int(colour, 16)
        rgb = (value >> 16, (value >> 8) & 255, value & 255)
        if sum(abs(a - b) for a, b in zip(pixel[:3], rgb, strict=True)) < 60:
            return name
    return "scene"


def _onsets(pcm: list[float], hz: float, rate: int = 16000, window_s: float = 0.005) -> list:
    """Times a tone of ``hz`` starts, from its Goertzel amplitude in 5 ms windows."""
    size = int(rate * window_s)
    coefficient = 2 * math.cos(2 * math.pi * hz / rate)
    levels = []
    for lo in range(0, len(pcm) - size, size):
        s1 = s2 = 0.0
        for sample in pcm[lo : lo + size]:
            s1, s2 = sample + coefficient * s1 - s2, s1
        levels.append(2 * math.sqrt(max(s1 * s1 + s2 * s2 - coefficient * s1 * s2, 0)) / size)
    peak = max(levels or [0.0])
    onsets, above = [], False
    for index, level in enumerate(levels):
        if not above and level > peak * 0.5:
            first = index
            while first > 0 and levels[first - 1] > peak * 0.25:
                first -= 1
            onsets.append(first * window_s)
            above = True
        elif above and level < peak * 0.25:
            above = False
    return onsets


def _tone(pcm: list[float], hz: float, start_s: float, end_s: float, rate: int = 16000) -> float:
    values = pcm[int(start_s * rate) : int(end_s * rate)]
    coefficient = 2 * math.cos(2 * math.pi * hz / rate)
    s1 = s2 = 0.0
    for sample in values:
        s1, s2 = sample + coefficient * s1 - s2, s1
    return 2 * math.sqrt(max(s1 * s1 + s2 * s2 - coefficient * s1 * s2, 0)) / max(1, len(values))


def check_montage(args: argparse.Namespace, plan: dict) -> None:
    """The export against expectations derived from the song and the clips, not the recipe:
    which picture plays when (every frame labelled by its colour), where the cuts fall against
    the beat grid, the scenes' pixels against the right and a wrong scene, and the clicks of the
    song in the export's audio."""
    out: Path = args.out
    export = out / "frames" / args.video
    if not export.exists():
        sys.exit(f"no export at {export}: run the simulator test first")
    folder = out / "check"
    folder.mkdir(exist_ok=True)
    beat, start = plan["beat_s"], plan["song_start_s"]
    colours = plan["clip_colours"]
    duration = _duration(export)
    fps, (w, h) = 30, (54, 96)
    raw = _run(
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(export),
        "-vf",
        f"fps={fps},scale={w}:{h}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    )
    count = len(raw) // (w * h * 3)
    px, py = round(BACKGROUND_POINT[0] * w / 1080), round(BACKGROUND_POINT[1] * h / 1920)
    labels = [
        _label(
            tuple(raw[(i * w * h + py * w + px) * 3 : (i * w * h + py * w + px) * 3 + 3]), colours
        )
        for i in range(count)
    ]
    runs: list[list] = []
    for index, label in enumerate(labels):
        if runs and runs[-1][0] == label:
            runs[-1][2] = index + 1
        else:
            runs.append([label, index, index + 1])
    order = [label for label, _, _ in runs]
    cuts = [first / fps for _, first, _ in runs[1:]]
    # The expectation comes from the rule and her inputs, never from the code's own output: L is
    # the whole-beat span nearest 3 s inside 2 to 4 s, in whole frames; the first scene opens the
    # video and the second plays between clip 1 and clip 2; her clips keep their beat lengths.
    spans = [round(n * beat * fps) / fps for n in range(1, 20) if 2.0 <= n * beat <= 4.0]
    length_l = min(spans, key=lambda span: (abs(span - 3.0), span))
    (c0, d0), (c1, d1), (c2, d2) = zip(colours, plan["clip_durations_s"], strict=True)
    sequence = [("scene", length_l), (c0, d0), ("scene", length_l), (c1, d1), (c2, d2)]
    expected_order, expected_cuts, t = [], [], 0.0
    for name, length in sequence:
        expected_order.append(name)
        t += length
        expected_cuts.append(t)
    expected_cuts = expected_cuts[:-1]

    def on_grid(value: float, offset: float) -> float:
        song_t = value + offset
        return abs(song_t - round(song_t / beat) * beat)

    def matches(predicted: list[float]) -> bool:
        return len(predicted) == len(cuts) and all(
            abs(a - b) <= 1 / fps + 1e-6 for a, b in zip(predicted, cuts, strict=True)
        )

    wrong_l = []
    t = 0.0
    for name, length in sequence[:-1]:
        t += 3.0 if name == "scene" else length
        wrong_l.append(t)
    scenes = [s for s in plan["segments"] if s["kind"] == "scene"]
    frames, diffs = {}, {}
    for index, segment in enumerate(plan["segments"]):
        mid = (segment["start_s"] + segment["end_s"]) / 2
        frames[f"{index}-{segment['name']}"] = _frame(
            export, mid, folder / f"{index}-{segment['name']}.png"
        )
    for scene in scenes:
        mid = (scene["start_s"] + scene["end_s"]) / 2
        local = mid - scene["start_s"]
        meta = next(s for s in plan["scenes"] if s["name"] == scene["name"])
        exported = _frame(export, mid, folder / f"scene-{scene['name']}.png")
        right = _frame(out / meta["file"], local, folder / f"right-{scene['name']}.png")
        wrong = _frame(out / "scene-wrong.mp4", local, folder / f"wrong-{scene['name']}.png")
        diffs[scene["name"]] = {
            "vs_right_scene": _mean_diff(exported, right),
            "vs_wrong_scene": _mean_diff(exported, wrong),
        }
    pcm = _pcm(export)
    clicks = _onsets(pcm, CLICK_HZ)
    beats = [k * beat - start for k in range(int((start + duration) / beat) + 1)]
    beats = [b for b in beats if 0.05 <= b <= duration - 0.05]

    def heard(times: list[float]) -> tuple[int, float]:
        near = [min((abs(c - b) for c in clicks), default=9.0) for b in times]
        return sum(n <= 0.03 for n in near), max(near, default=9.0)

    hit, worst = heard(beats)
    half_hit, _ = heard([b + beat / 2 for b in beats])
    in_scenes = [b for b in beats if any(s["start_s"] < b < s["end_s"] for s in scenes)]
    scene_hit, _ = heard(in_scenes)
    bed_scene = [_tone(pcm, BED_HZ, s["start_s"] + 0.2, s["end_s"] - 0.2) for s in scenes]
    clips_ = [s for s in plan["segments"] if s["kind"] == "clip"]
    bed_clip = [_tone(pcm, BED_HZ, s["start_s"] + 0.2, s["end_s"] - 0.2) for s in clips_]
    bed_ratio = (sum(bed_scene) / len(bed_scene)) / max(sum(bed_clip) / len(bed_clip), 1e-9)
    later_cuts = [c for c in cuts if c > scenes[0]["end_s"] - 0.5]
    checks = {
        "export_duration_is_her_clips_plus_the_scenes": abs(
            duration - sum(length for _, length in sequence)
        )
        < 0.1,
        "pictures_play_scene_clip_scene_clip_clip": order == expected_order,
        "cuts_where_the_lengths_put_them": matches(expected_cuts),
        "wrong_length_control_rejected": not matches(wrong_l),
        "every_cut_on_a_beat_of_the_song": all(on_grid(c, start) <= 1 / fps + 1e-6 for c in cuts),
        "scene_length_is_whole_beats": all(
            abs(s["length_s"] - length_l) < 1e-6 for s in plan["scenes"]
        )
        and abs(length_l / beat - round(length_l / beat)) * beat <= 1 / fps,
        "scene_frames_are_the_scenes": all(d["vs_right_scene"] < 12 for d in diffs.values()),
        "wrong_scene_control_rejected": all(
            d["vs_wrong_scene"] > 2 * max(d["vs_right_scene"], 4) for d in diffs.values()
        ),
        "every_beat_heard_on_time": hit == len(beats) and worst <= 0.03,
        "half_beat_shift_control_rejected": half_hit < len(beats) / 2,
        "song_plays_on_under_the_scenes": scene_hit == len(in_scenes) and 0.7 < bed_ratio < 1.4,
        "song_keeps_its_start": abs(plan["song_bed"]["source_start"] - start) < 1e-3,
    }
    report = {
        "export": f"frames/{args.video}",
        "duration_s": duration,
        "frames_decoded": count,
        "order": order,
        "expected_order": expected_order,
        "cuts_s": [round(c, 4) for c in cuts],
        "expected_cuts_s": [round(c, 4) for c in expected_cuts],
        "wrong_length_cuts_s": [round(c, 4) for c in wrong_l],
        "cut_offsets_from_beat_ms": [round(on_grid(c, start) * 1000, 1) for c in cuts],
        "later_cuts_s": [round(c, 4) for c in later_cuts],
        "expected_scene_length_s": round(length_l, 4),
        "scene_lengths_s": [s["length_s"] for s in plan["scenes"]],
        "scene_lengths_in_beats": [round(s["length_s"] / beat, 3) for s in plan["scenes"]],
        "scene_frame_diffs": diffs,
        "beats_expected": len(beats),
        "beats_heard_within_30ms": hit,
        "worst_click_offset_ms": round(worst * 1000, 1),
        "half_beat_shift_hits": half_hit,
        "beats_inside_scenes": len(in_scenes),
        "beats_heard_inside_scenes": scene_hit,
        "bed_220hz_scene_over_clip_ratio": round(bed_ratio, 3),
        "checks": checks,
    }
    names = list(frames)
    montage = Image.new("RGB", (len(names) * 216, 384))
    for index, name in enumerate(names):
        montage.paste(frames[name].resize((216, 384)), (index * 216, 0))
    montage.save(folder / "montage.png")
    report["montage"] = "check/montage.png"
    (folder / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    if not all(checks.values()):
        sys.exit(1)


CHANGE_VARIANT = "original_text"
CHANGE_PROMPT = "A big number: the monthly cost of buying"
# Stands in for the designer's answer to CHANGE_PROMPT: a different reference document, rendered by
# the same renderer. The designer itself is a paid model call this offline fixture never makes.
CHANGE_PROMPT_DESIGN = "big_number"
ATTEMPTS = ("__ATTEMPT_1__", "__ATTEMPT_2__")


def _draft_head(job: SimpleNamespace, payload: dict, revision: int, change: str) -> dict:
    """A draft head as `scene_placement._write` stores it, in the shape `GET .../draft` answers."""
    from app.kria.drafts import KriaDraftDocument, canonical_snapshot, draft_etag
    from app.routes.generative_jobs import variant_render_baseline

    variant = job.assembly_plan["variants"][0]
    snapshot, digest = canonical_snapshot(
        KriaDraftDocument(
            kind="editor",
            intent=change,
            edit_format="subtitled",
            editor_payload=payload,
            changes=[change],
        )
    )
    return {
        "draft_id": str(uuid.uuid4()),
        "item_id": str(job.content_plan_item_id),
        "variant_key": CHANGE_VARIANT,
        "draft_revision": revision,
        "snapshot_hash": digest,
        "etag": draft_etag(digest),
        "base_job_id": str(job.id),
        "base_generation_id": variant_render_baseline(variant) or None,
        "snapshot": snapshot,
        "can_undo": revision > 0,
        "created_at": "2026-12-01T10:00:00Z",
    }


def _swap(job: SimpleNamespace, head: dict | None, ops: list[dict], pool: dict) -> dict:
    """`scene_placement._compile` on the edit a chat turn sees now (`edit_base`)."""
    from app.services.kria_editor_ops import (
        compile_editor_ops,
        editor_payload_dump,
        merge_editor_draft,
    )
    from app.services.scene_placement import edit_base

    variant = job.assembly_plan["variants"][0]
    stored = None
    if head is not None:
        stored = SimpleNamespace(
            snapshot_json=head["snapshot"],
            base_job_id=job.id,
            base_generation_id=head["base_generation_id"],
            draft_revision=head["draft_revision"],
        )
    base = edit_base(job, variant, stored, "talking")
    compiled = compile_editor_ops(job, base.projected, ops, pool_assets=pool)
    return merge_editor_draft(base.prior_payload, editor_payload_dump(compiled.payload))


def _editor_state(job: SimpleNamespace, files: dict[str, str]) -> dict:
    """What the editor reads for the saved edit: the status variant, the source pool and the pinned
    recipe, each through the route's own projection. Storage paths are signed to fixture URLs."""
    from app.routes import generative_jobs as gj
    from app.services.device_render import device_status

    def sign(path: str, _ttl: int) -> str:
        return f"https://fixture-sources.invalid/scene-change/{files[path]}"

    (variant,) = gj._variants_for_response(job)
    timeline = gj.dispatch_get_timeline(job, CHANGE_VARIANT, sign_url=sign)
    timeline["base_generation"] = gj.variant_render_baseline(job.assembly_plan["variants"][0])
    timeline["native_assets"] = gj._native_editor_assets(job, CHANGE_VARIANT, sign_url=sign)
    status = device_status(job, CHANGE_VARIANT).model_dump(mode="json")
    return {"variant": variant, "timeline": timeline, "device_render": status}


def _publish(job: SimpleNamespace, attempt: str) -> None:
    """What `_complete_device_export` writes once the phone's upload of the pinned recipe checks
    out: the record published under the attempt, and the variant ready at that generation. The
    route itself needs the database and the uploaded bytes, so its writes are repeated here."""
    from app.services.device_render import device_record, device_status, save_device_record

    record = device_record(job, CHANGE_VARIANT)
    status = device_status(job, CHANGE_VARIANT)
    status.phase = "published"
    record.update(
        status=status.model_dump(mode="json"), published_attempt=attempt, base_generation=attempt
    )
    save_device_record(job, CHANGE_VARIANT, record)
    (variant,) = job.assembly_plan["variants"]
    variant.update(
        ok=True,
        render_status="ready",
        render_generation_id=attempt,
        video_path=f"users/owner/plan/item/renders/{attempt}.mp4",
        output_url=f"https://storage.example/renders/{attempt}.mp4",
        render_destination="device",
    )


def _save(job: SimpleNamespace, payload: dict) -> None:
    """The editor Save of a draft's card: the route's own validation and recipe pin."""
    from app.routes import generative_jobs as gj

    gj.prepare_editor_commit(
        job,
        CHANGE_VARIANT,
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(job.assembly_plan["variants"][0]),
            media_overlays=payload["media_overlays"],
        ),
        user_id="owner",
        plan_item_id="item",
    )


def prepare_change(args: argparse.Namespace) -> None:
    """KRI-1713 on the iPhone: the inputs of `SceneChangeExportUITests`, which taps Edit words and
    Edit prompt on a made scene in the chat and exports the edit from the editor.

    Production code at every step but storage, the database and the designer (see
    CHANGE_PROMPT_DESIGN): the take, the scene first placed (`add_overlay` on the chat's
    `edit_base`), Edit words (`reword`, rendered by `render_scene`, swapped in by
    `replace_overlay_media` on that draft), the editor Save (`prepare_editor_commit`, which pins
    the recipe the phone renders), then Edit prompt swapped in on the saved edit and saved again.
    The status variant, the source pool and the pinned recipe are the routes' own projections;
    the publish of each phone render repeats the device route's writes (`_publish`).
    `scene-change.json` is what the app's stub server serves; `plan.json` is what `check` holds
    the exports to."""
    from app.services.client_protocol import (
        SCENE_SETS_FEATURE,
        set_client_features,
        set_client_protocol,
    )
    from app.services.device_render import pin_device_request
    from app.services.phone_sources import PHONE_SOURCES_FIELD, PHONE_VISUALS_FIELD
    from app.services.scene_placement import card_windows

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    take, cues = _speaker(out)
    speaker = _speaker_binding(take)
    edits = dict(args.words)
    if not edits:
        sys.exit("change mode needs --words KEY=TEXT, e.g. nodes.0.text=Rent or buy in Porto?")
    before_doc = json.loads((REFERENCES / f"{args.scene}.json").read_text())
    reworded = reword(before_doc, edits)
    if reworded.doc is None:
        sys.exit(f"the words were refused: {reworded.issues}")
    renders = {
        "before": before_doc,
        "words": reworded.doc,
        "prompt": json.loads((REFERENCES / f"{CHANGE_PROMPT_DESIGN}.json").read_text()),
    }
    from app.services.client_protocol import SCENE_ALPHA_PROTOCOL
    from app.services.phone_sources import SCENE_ALPHA_SUFFIX

    if args.transparent:
        renders["prompt"]["background"] = {"type": "transparent"}
    visuals, meta = {}, {}
    for name, doc in renders.items():
        path = out / f"scene-{name}.mp4"
        receipt = render_scene(doc, str(path))
        video = inspect_scene_video(path, doc)
        suffix = SCENE_ALPHA_SUFFIX if args.transparent and name == "prompt" else ".mp4"
        visuals[name] = PhoneVisualBinding(
            media_id=str(uuid.uuid4()),
            gcs_path=f"users/owner/plan/item/pool/{uuid.uuid4()}/{video.sha256}{suffix}",
            generation="202",
            sha256=video.sha256,
            byte_count=video.byte_count,
            kind="video",
            **probed_phone_video(path),
        )
        meta[name] = {
            "file": path.name,
            "duration_s": video.duration_s,
            "sha256": video.sha256,
            "render_seconds": receipt.render_seconds,
        }
    files = {speaker.proxy_path: take.name}
    files |= {visuals[name].gcs_path: meta[name]["file"] for name in renders}
    if args.transparent:
        # Independent reference for XCTest, never served to the app. The colour
        # track alone has black pixels wherever the take should be visible.
        _ffmpeg(
            "-ss",
            str(args.start),
            "-i",
            str(take),
            "-i",
            str(out / "scene-prompt.mp4"),
            "-filter_complex",
            "[1:v:1]format=gray[mask];[1:v:0][mask]alphamerge[scene];"
            "[0:v][scene]overlay=shortest=1",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "18",
            str(out / "prompt-reference.mp4"),
        )

    for flag in (
        "phone_rendering_enabled",
        "sound_effects_enabled",
        "media_overlays_enabled",
        "phone_subtitled_editor_lanes_enabled",
        "phone_subtitled_media_lanes_enabled",
        "generated_scenes_enabled",
        "phone_subtitled_fullscreen_overlays_enabled",
        "phone_subtitled_video_overlays_enabled",
    ):
        setattr(settings, flag, True)
    settings.generated_scenes_user_ids = ["*"]
    settings.phone_render_verified_features = sorted(
        {"stillImages", "visualBlocks", "alphaOverlay", "visualVideos", "audioMix", "soundEffects"}
        | {"positionedText", "animatedText", "basicComposition", "local1080Export"}
    )
    set_client_protocol(
        SCENE_ALPHA_PROTOCOL if args.transparent else settings.scene_set_min_client_protocol
    )
    set_client_features(SCENE_SETS_FEATURE + (",sceneAlpha" if args.transparent else ""))
    first = compile_phone_subtitled_plan(
        (speaker,), caption_cues=cues, caption_style="sentence", visuals=tuple(visuals.values())
    )
    job = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        status="ready",
        mode="generative",
        current_phase=None,
        content_plan_item_id=uuid.uuid4(),
        all_candidates={"clip_paths": [speaker.proxy_path]},
        assembly_plan={
            PHONE_SOURCES_FIELD: [speaker.model_dump(mode="json")],
            PHONE_VISUALS_FIELD: [v.model_dump(mode="json") for v in visuals.values()],
            "variants": [
                {
                    "variant_id": CHANGE_VARIANT,
                    "resolved_archetype": "subtitled",
                    "render_destination": "device",
                    "render_status": "awaiting_device",
                    "render_generation_id": "first",
                    "duration_s": first.duration,
                    "caption_cues": cues,
                    "voiceover_caption_style": "sentence",
                }
            ],
        },
    )
    pin_device_request(
        job,
        make_device_request(job_id=job.id, variant_id=CHANGE_VARIANT, revision=1, recipe=first),
        base_generation="first",
    )
    pool = {
        v.media_id: PoolAsset(v.gcs_path, "scene", meta[name]["duration_s"])
        for name, v in visuals.items()
    }
    end = args.start + args.seconds
    _publish(job, "first")
    editor = {"made": _editor_state(job, files)}
    placed = _swap(
        job,
        None,
        [
            {
                "op": "add_overlay",
                "asset_id": visuals["before"].media_id,
                "start_s": args.start,
                "end_s": end,
            }
        ],
        pool,
    )
    (card,) = placed["media_overlays"]
    swap = {"op": "replace_overlay_media", "overlay_index": 0}
    heads = {"made": _draft_head(job, placed, 0, "Added a scene")}
    words_payload = _swap(
        job, heads["made"], [swap | {"asset_id": visuals["words"].media_id}], pool
    )
    heads["words"] = _draft_head(job, words_payload, 1, "Changed the scene")
    # The phone names its upload attempt; the app's stub writes it over these placeholders.
    _save(job, words_payload)
    editor["words_saved"] = _editor_state(job, files)
    _publish(job, ATTEMPTS[0])
    editor["words_published"] = _editor_state(job, files)
    prompt_payload = _swap(job, None, [swap | {"asset_id": visuals["prompt"].media_id}], pool)
    heads["prompt"] = _draft_head(job, prompt_payload, 2, "Changed the scene")
    _save(job, prompt_payload)
    editor["prompt_saved"] = _editor_state(job, files)
    _publish(job, ATTEMPTS[1])
    editor["prompt_published"] = _editor_state(job, files)

    shown = {
        name: next(row for row in heads[name]["snapshot"]["editor_payload"]["media_overlays"])
        for name in heads
    }
    placement = ("id", "start_s", "end_s", "display_mode", "z", "x_frac", "y_frac", "scale")
    for name, row in shown.items():
        if any(row.get(key) != card.get(key) for key in placement):
            sys.exit(f"the {name} draft moved or re-keyed the card: {row} != {card}")
    expected_paths = {"made": "before", "words": "words", "prompt": "prompt"}
    for name, scene in expected_paths.items():
        if shown[name]["src_gcs_path"] != visuals[scene].gcs_path:
            sys.exit(f"the {name} draft does not show the {scene} scene")
    if card_windows({"media_overlays": [card]}) != [(args.start, end)]:
        sys.exit(f"the card is not in its window: {card}")

    words = [
        {"key": w.key, "text": w.text, "max_chars": w.max_chars}
        for w in scene_words(parse_stored(before_doc))
    ]
    fixture = {
        "variant_id": CHANGE_VARIANT,
        "card_id": card["id"],
        "window": [args.start, end],
        "words": words,
        "edits": [{"key": k, "text": v} for k, v in edits.items()],
        "prompt": CHANGE_PROMPT + (" with a transparent background" if args.transparent else ""),
        "idea": {
            "title": "Rent or buy?",
            "shows": "Renting and buying side by side, a month at a time.",
            "quote": cues[1]["text"],
            "start_s": args.start,
            "length_s": args.seconds,
        },
        "files": {path.rsplit("/", 1)[-1]: name for path, name in files.items()},
        "visuals": [
            {
                "id": v.media_id,
                "kind": "video",
                "status": "ready",
                "gcs_path": v.gcs_path,
                "source_url": f"https://fixture-sources.invalid/scene-change/{meta[name]['file']}",
                "source_generation": v.generation,
                "duration_s": meta[name]["duration_s"],
                "source_filename": f"{name}.mp4",
            }
            for name, v in visuals.items()
        ],
        "editor": editor,
        "drafts": heads,
    }
    (out / "scene-change.json").write_text(json.dumps(fixture, indent=1, default=str))
    plan = {
        "mode": "change",
        "transparent": args.transparent,
        "scene": args.scene,
        "prompt_design_stand_in": CHANGE_PROMPT_DESIGN,
        "edits": edits,
        "start_s": args.start,
        "end_s": end,
        "card": card,
        "scenes": meta,
        "take": {"file": take.name, "duration_s": _duration(take)},
        "recipe_duration_s": first.duration,
        "exports": {"words": "editor-export-1.mp4", "prompt": "editor-export-2.mp4"},
        "cues": cues,
    }
    (out / "plan.json").write_text(json.dumps(plan, indent=2, default=str))
    print(f"card {card['id']} {args.start}-{end}s; scenes {sorted(meta)}")
    print(
        f"Run SceneChangeExportUITests with TEST_RUNNER_KRIA_E2E_DIR={out}, then "
        f"`check --out {out}`"
    )


def check_change(args: argparse.Namespace, plan: dict) -> None:
    """The two exports `SceneChangeExportUITests` made in the editor after Edit words and after
    Edit prompt, each saved first. Each shows its scene just inside both edges of the card's window
    and the speaker just outside them; mid-window the first shows the new words and is rejected as
    the scene before the change on the pixels the words changed (the wrong-content control), and
    the second shows the new design and differs from the first. Both are this iPhone's render of
    the saved recipe (`editor-export-<n>.json`, written by the app's evidence hook)."""
    out: Path = args.out
    folder = out / "check"
    folder.mkdir(exist_ok=True)
    start, end = plan["start_s"], plan["end_s"]
    step, mid = 1 / 30, (start + end) / 2
    times = {
        "outside-start": start - 2 * step,
        "inside-start": start + 2 * step,
        "mid": mid,
        "inside-end": end - 2 * step,
        "outside-end": end + 2 * step,
    }
    scenes = {"words": "scene-words.mp4", "prompt": "scene-prompt.mp4"}

    def expected(name: str, t: float, label: str) -> Image.Image:
        source = out / scenes[name]
        color = _frame(source, t - start, folder / f"{name}-scene-{label}.png")
        if not plan.get("transparent") or name != "prompt":
            return color
        mask = folder / f"mask-{label}.png"
        _ffmpeg(
            "-ss",
            f"{t - start:.3f}",
            "-i",
            str(source),
            "-map",
            "0:v:1",
            "-frames:v",
            "1",
            str(mask),
        )
        take = _frame(out / plan["take"]["file"], t, folder / f"take-{label}.png")
        return Image.composite(color, take, Image.open(mask).convert("L"))

    diffs: dict[str, float] = {}
    checks: dict[str, bool] = {}
    frames: dict[str, Image.Image] = {}
    receipts = {}
    for name, file in plan["exports"].items():
        export = out / file
        if not export.exists():
            sys.exit(f"no export at {export}: run SceneChangeExportUITests first")
        receipts[name] = json.loads(export.with_suffix(".json").read_text())
        copy = out / str(receipts[name].get("published_copy"))
        checks[f"{name}_export_is_this_iphones_render"] = (
            receipts[name].get("route") in ("localFile", "server")
            and copy.is_file()
            and copy.read_bytes() == export.read_bytes()
        )
        for label, t in times.items():
            frames[f"{name}-{label}"] = _frame(export, t, folder / f"{name}-{label}.png")
            if label.startswith("outside"):
                take = _frame(out / plan["take"]["file"], t, folder / f"take-{label}.png")
                diffs[f"{name}_{label}_vs_speaker"] = _mean_diff(frames[f"{name}-{label}"], take)
                checks[f"{name}_speaker_{label.replace('-', '_')}"] = (
                    diffs[f"{name}_{label}_vs_speaker"] < 12
                )
            else:
                scene = expected(name, t, label)
                diffs[f"{name}_{label}_vs_its_scene"] = _mean_diff(frames[f"{name}-{label}"], scene)
                checks[f"{name}_scene_{label.replace('-', '_')}"] = (
                    diffs[f"{name}_{label}_vs_its_scene"] < 12
                )
    new = _frame(out / scenes["words"], mid - start, folder / "expected-new-words.png")
    old = _frame(out / "scene-before.mp4", mid - start, folder / "control-old-words.png")
    design = expected("prompt", mid, "expected-design")
    changed, new_words, old_words = _changed_pixels(frames["words-mid"], new, old)
    diffs |= {
        "changed_pixels": changed,
        "words_mid_vs_new_words": new_words,
        "words_mid_vs_old_words": old_words,
        "prompt_mid_vs_design": _mean_diff(frames["prompt-mid"], design),
        "prompt_mid_vs_words_scene": _mean_diff(frames["prompt-mid"], new),
        "prompt_mid_vs_words_export": _mean_diff(frames["prompt-mid"], frames["words-mid"]),
    }
    checks |= {
        "the_words_changed_visibly": changed >= 2000,
        "mid_window_shows_the_new_words": new_words < 20,
        "old_words_control_rejected": old_words > 3 * max(new_words, 5),
        "mid_window_shows_the_new_design": diffs["prompt_mid_vs_design"] < 12,
        "reworded_scene_rejected_after_edit_prompt": diffs["prompt_mid_vs_words_scene"]
        > 2 * max(diffs["prompt_mid_vs_design"], 4),
        "second_export_differs_from_the_first": diffs["prompt_mid_vs_words_export"] > 12,
    }
    report = {
        "exports": {name: str(out / file) for name, file in plan["exports"].items()},
        "routes": receipts,
        "window_s": [start, end],
        "times_s": times,
        "prompt_design_stand_in": plan["prompt_design_stand_in"],
        "diffs": diffs,
        "checks": checks,
        "frames": {name: str(folder / f"{name}.png") for name in frames},
    }
    columns = list(times)
    montage = Image.new("RGB", (len(columns) * 216, 2 * 384))
    for row, name in enumerate(plan["exports"]):
        for column, label in enumerate(columns):
            montage.paste(frames[f"{name}-{label}"].resize((216, 384)), (column * 216, row * 384))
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
    prep.add_argument(
        "--transparent",
        action="store_true",
        help="Change mode: put the new animation over the take.",
    )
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
    prep.add_argument(
        "--trim",
        type=_trim,
        default=None,
        metavar="HEAD:TAIL",
        help="KRI-1790, cover mode: trim the placed scene's leading edge in by HEAD seconds and "
        "its trailing edge by TAIL, as the iPhone editor's edge handles write it",
    )
    prep.add_argument(
        "--mode",
        choices=("cover", "segment", "voiceover", "montage", "change"),
        default="cover",
        help="cover: the scene runs over her words; segment (KRI-1715): the take pauses for an "
        "opening scene and for one between her first two sentences; voiceover (KRI-1717): the "
        "scene covers part of a Voiceover edit and her voice runs on; montage (KRI-1717): two "
        "scenes become clips of a beat-synced Montage, at the opening and between clips 1 and 2; "
        "change (KRI-1713): the inputs of SceneChangeExportUITests, Edit words then Edit prompt "
        "on a made scene",
    )
    verify = sub.add_parser("check")
    verify.add_argument("--out", type=Path, required=True)
    verify.add_argument(
        "--video",
        default="talking_head.mp4",
        help="segment mode: the file under frames/ to check; preview.mp4 is the iPhone editor's "
        "live preview of the same saved edit, exported (KRI-1737); montage mode: music.mp4",
    )
    args = parser.parse_args()
    if args.command == "prepare":
        modes = {
            "segment": prepare_segment,
            "voiceover": prepare_voiceover,
            "montage": prepare_montage,
            "change": prepare_change,
        }
        modes.get(args.mode, prepare)(args)
        return
    plan = json.loads((args.out / "plan.json").read_text())
    checks = {
        "segment": check_segment,
        "voiceover": check_voiceover,
        "montage": check_montage,
        "change": check_change,
    }
    if plan.get("mode") == "montage" and args.video == "talking_head.mp4":
        args.video = "music.mp4"
    if plan.get("mode") in checks:
        checks[plan["mode"]](args, plan)
    else:
        check(args)


if __name__ == "__main__":
    main()
