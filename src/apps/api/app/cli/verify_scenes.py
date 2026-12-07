"""CLI: render the five reference scenes and measure what was drawn (KRI-1705).

Run it inside the prod image at the worker's size:

    make verify-scenes

For each reference scene in `prompts/scene_references/` it runs `render_scene` (checker, Deno
CanvasKit renderer, FFmpeg) and records render seconds, the drawn-text verdicts, the decoded
frame count and a background colour read back from the MP4. Then it runs every case of the
failure list in docs/pipelines/generated-scenes.md and five negative controls that skip the
checker and MUST fail the drawn-text verdicts.

Then a picture scene (KRI-1714): a photo background and a cut-out of another aspect, drawn from
deterministic stand-ins of the image provider's output, at the scale picture scenes ship at and
at full size for the timing, and the same scene with its pictures gone (images off).

Outputs to `.scene-verify/`: `report.json`, `montage.png` (three decoded frames per reference and
picture scene, then the failure-list and control stills) and one MP4 per reference. Exit 1 when
a reference fails, a failure-list case deviates, a control passes, or a 6-second scene takes 60 s
or more.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.pipeline import scene_render
from app.pipeline.scene_doc import (
    MAX_PRIMITIVES,
    MAX_SCENE_FRAMES,
    MAX_TEXT_PRIMITIVES,
    SceneDoc,
    check_scene_doc,
)
from app.pipeline.scene_render import (
    SceneCheckError,
    SceneReceipt,
    SceneRenderError,
    probe_video,
    render_scene,
    render_unchecked,
)

REFERENCES = Path(__file__).resolve().parents[2] / "prompts" / "scene_references"
SIX_SECOND_TARGET_S = 60.0
# The earlier worst Fly x86 estimate over the arm64 measurement of the zooming picture case
# (46 s over 12.6 s). An estimate, not a measurement: Fly x86 has not been timed.
X86_OVER_ARM64 = 46 / 12.6
# A picture scene is at risk when its x86 estimate passes this share of the target.
AT_RISK_SHARE = 0.75
_GREEN, _RED, _GREY = (46, 160, 67), (218, 54, 51), (110, 118, 129)


def environment() -> dict[str, Any]:
    def read(path: str) -> str | None:
        try:
            return Path(path).read_text().strip()
        except OSError:
            return None

    def version(cmd: list[str]) -> str | None:
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
        except OSError:
            return None
        return (out.stdout or out.stderr).splitlines()[0] if (out.stdout or out.stderr) else None

    return {
        "arch": platform.machine(),
        "cpu_count": os.cpu_count(),
        "cgroup_cpu_max": read("/sys/fs/cgroup/cpu.max"),
        "cgroup_memory_max": read("/sys/fs/cgroup/memory.max"),
        "in_prod_image": os.environ.get("NOVA_IN_PROD_IMAGE") == "1",
        "deno": version(["deno", "--version"]),
        "ffmpeg": version(["ffmpeg", "-version"]),
    }


def _verdicts(receipt: SceneReceipt | None) -> list[dict[str, Any]]:
    if receipt is None:
        return []
    return [
        {
            "id": v.id,
            "ok": v.ok,
            "reasons": list(v.reasons),
            "fitted_size": v.fitted_size,
            "effective_size": v.effective_size,
            "contrast": v.contrast,
            "probe_frame": v.probe_frame,
        }
        for v in receipt.text
    ]


def _extract_frame(video: str, frame: int, out_png: str) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            video,
            "-vf",
            # FFmpeg's default yuv->rgb path is off by 2-3 levels; decode exactly so the
            # background read-back measures the encode, not the decoder.
            f"select=eq(n\\,{frame}),scale=in_color_matrix=bt709:in_range=tv:"
            "flags=accurate_rnd+full_chroma_int,format=rgb24",
            "-frames:v",
            "1",
            "-y",
            out_png,
        ],
        check=True,
        timeout=120,
    )


def _background_readback(frame_png: str, doc: SceneDoc) -> dict[str, Any] | None:
    """Decode a background-only patch and compare it with the document colour (bt709 check)."""
    if doc.background.type != "solid":
        return None
    expected = tuple(int(doc.background.color[i : i + 2], 16) for i in (1, 3, 5))
    patch = Image.open(frame_png).convert("RGB").crop((12, 1868, 28, 1884))
    mean = patch.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    drift = max(abs(a - b) for a, b in zip(mean, expected, strict=True))
    return {"expected": list(expected), "decoded": list(mean), "max_drift": drift, "ok": drift <= 2}


def reference_cases(
    out_dir: Path, *, render_scale: float, only: str | None
) -> list[dict[str, Any]]:
    cases = []
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(REFERENCES.glob("*.json")):
        name = path.stem
        if only and name != only:
            continue
        doc = SceneDoc.model_validate_json(path.read_text())
        video = out_dir / f"{name}.mp4"
        case: dict[str, Any] = {"name": name, "duration_frames": doc.duration_frames}
        started = time.perf_counter()
        receipt = None
        try:
            receipt = render_scene(doc, str(video), render_scale=render_scale)
            case["error"] = None
        except (SceneCheckError, SceneRenderError) as exc:
            receipt = getattr(exc, "receipt", None)
            case["error"] = str(exc)
        case["render_seconds"] = round(time.perf_counter() - started, 2)
        case["renderer_ms"] = receipt.renderer_ms if receipt else None
        case["text"] = _verdicts(receipt)
        stills = []
        if video.is_file():
            case["video"] = video.name
            case["probe"] = probe_video(str(video))
            for frame in (
                int(doc.duration_frames * 0.15),
                doc.duration_frames // 2,
                doc.duration_frames - 6,
            ):
                png = frames_dir / f"{name}_{frame:03d}.png"
                _extract_frame(str(video), frame, str(png))
                stills.append(str(png.relative_to(out_dir)))
            case["background_readback"] = _background_readback(str(out_dir / stills[1]), doc)
        case["stills"] = stills
        timing_ok = doc.duration_frames > 180 or case["render_seconds"] < SIX_SECOND_TARGET_S
        readback = case.get("background_readback")
        case["ok"] = bool(
            case["error"] is None
            and video.is_file()
            and case["probe"]["frames"] == doc.duration_frames
            and case["probe"]["color"] == ["bt709", "bt709", "bt709"]
            and timing_ok
            and (readback is None or readback["ok"])
        )
        cases.append(case)
    return cases


# --- failure list ------------------------------------------------------------------------


def _text(**overrides: Any) -> dict[str, Any]:
    node = {
        "id": "t",
        "type": "text",
        "text": "Four steps",
        "size": 96,
        "width": 900,
        "max_lines": 2,
        "x": 540,
        "y": 600,
    }
    node.update(overrides)
    return node


def _doc(
    *nodes: dict[str, Any], duration: int = 90, background: dict | None = None
) -> dict[str, Any]:
    return {
        "duration_frames": duration,
        "background": background or {"type": "solid", "color": "#101418"},
        "nodes": list(nodes),
    }


def _grid(count: int, texts: int = 0) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for i in range(count):
        x, y = 120 + (i % 8) * 120, 140 + (i // 8) * 86
        if i < texts:
            nodes.append(
                _text(
                    id=f"n{i}",
                    text=f"{i}",
                    size=40,
                    width=110,
                    max_lines=1,
                    x=x,
                    y=y,
                    keyframes={
                        "rotation": [
                            {"frame": 0, "value": 0},
                            {"frame": 240, "value": 8},
                        ]
                    },
                )
            )
        else:
            nodes.append(
                {
                    "id": f"n{i}",
                    "type": "circle",
                    "x": x,
                    "y": y,
                    "radius": 30,
                    "fill": "#2E7D32",
                    "keyframes": {
                        "scale": [
                            {"frame": 0, "value": 0.5},
                            {"frame": 60 + i, "value": 1, "easing": "ease-out-back"},
                        ]
                    },
                }
            )
    return nodes


def _png(path: Path, color: tuple[int, int, int], size: tuple[int, int]) -> None:
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    for x in range(0, size[0], 64):
        draw.line([(x, 0), (x + size[1] // 2, size[1])], fill=(255, 255, 255), width=10)
    image.save(path)


FailureCase = tuple[str, dict[str, Any], str, set[str]]


def failure_list() -> list[FailureCase]:
    """(name, document, expected verdict, codes that must appear)."""
    eight_s = _doc(_text(), duration=240)
    overlapping = _text(
        keyframes={
            "opacity": [
                {"frame": 0, "value": 0},
                {"frame": 12, "value": 0.4},
                {"frame": 12, "value": 1},
            ]
        }
    )
    unordered = _text(keyframes={"y": [{"frame": 20, "value": 600}, {"frame": 0, "value": 640}]})
    return [
        ("empty_text", _doc(_text(text="  ")), "refuse", {"invalid"}),
        ("emoji", _doc(_text(text="Full time ⚽ 3-1 🔥")), "render", set()),
        (
            "turkish_dotted_i",
            _doc(_text(text="İstanbul'da ışık ağır", font="Alte Haas Grotesk")),
            "render",
            {"glyph_fallback"},
        ),
        ("rtl_arabic", _doc(_text(text="مرحبا بالعالم")), "render", {"glyph_fallback"}),
        ("rtl_hebrew", _doc(_text(text="שלום עולם")), "refuse", {"glyphs_missing"}),
        ("zero_nodes", _doc(), "refuse", {"invalid"}),
        (
            "max_nodes_8s",
            _doc(*_grid(MAX_PRIMITIVES, MAX_TEXT_PRIMITIVES), duration=240),
            "video",
            set(),
        ),
        (
            "one_over_max_nodes",
            _doc(*_grid(MAX_PRIMITIVES + 1), duration=240),
            "refuse",
            {"too_many_nodes"},
        ),
        ("eight_seconds", eight_s, "accept", set()),
        ("twelve_seconds", _doc(_text(), duration=360), "video", set()),
        ("over_timeline", _doc(_text(), duration=MAX_SCENE_FRAMES + 1), "refuse", {"invalid"}),
        ("overlapping_keyframes", _doc(overlapping), "render", {"keyframe_duplicate"}),
        ("unordered_keyframes", _doc(unordered), "render", {"keyframe_order"}),
        (
            "keyframe_past_end",
            _doc(_text(keyframes={"x": [{"frame": 0, "value": 540}, {"frame": 95, "value": 560}]})),
            "refuse",
            {"keyframe_out_of_range"},
        ),
        (
            "zooming_picture_6s",
            _doc(
                {
                    "id": "photo",
                    "type": "picture",
                    "asset_id": "photo",
                    "x": 540,
                    "y": 760,
                    "width": 720,
                    "height": 520,
                    "radius": 32,
                    "keyframes": {"draw": [{"frame": 0, "value": 0}, {"frame": 30, "value": 1}]},
                },
                _text(text="Pictures draw", y=300, backing={"color": "#111111"}),
                background={"type": "picture", "asset_id": "bg", "dim": 0.4, "zoom": 0.08},
                duration=180,
            ),
            "video",
            set(),
        ),
    ]


def run_failure_case(
    name: str,
    raw: dict[str, Any],
    expect: str,
    codes: set[str],
    out_dir: Path,
    assets: dict[str, str],
) -> dict[str, Any]:
    check = check_scene_doc(raw)
    seen = {issue.code for issue in (*check.repairs, *check.errors)}
    case: dict[str, Any] = {
        "name": name,
        "expect": expect,
        "repairs": [issue.code for issue in check.repairs],
        "errors": [f"{issue.code}: {issue.message}" for issue in check.errors],
        "stills": [],
    }
    ok = codes <= seen
    if expect == "refuse":
        ok = ok and not check.ok
    else:
        ok = ok and check.ok
    if ok and expect in {"render", "video"}:
        assert check.doc is not None
        started = time.perf_counter()
        try:
            if expect == "video":
                video = out_dir / f"{name}.mp4"
                receipt = render_unchecked(check.doc, str(video), assets=assets)
                case["probe"] = probe_video(str(video))
                ok = ok and case["probe"]["frames"] == check.doc.duration_frames
                still = out_dir / "frames" / f"{name}_mid.png"
                _extract_frame(str(video), check.doc.duration_frames // 2, str(still))
                case["stills"] = [str(still.relative_to(out_dir))]
            else:
                frame = check.doc.duration_frames // 2
                receipt = render_unchecked(
                    check.doc,
                    None,
                    assets=assets,
                    stills=(frame,),
                    stills_dir=str(out_dir / "frames" / name),
                )
                case["stills"] = [
                    str(Path(p).relative_to(out_dir)) for p in receipt.stills.values()
                ]
            case["text"] = _verdicts(receipt)
            ok = ok and receipt.ok
        except SceneRenderError as exc:
            case["render_error"] = str(exc)
            ok = False
        case["render_seconds"] = round(time.perf_counter() - started, 2)
        if expect == "video" and check.doc.duration_frames <= 180:
            ok = ok and case["render_seconds"] < SIX_SECOND_TARGET_S
    case["ok"] = ok
    return case


def streaming_failures(out_dir: Path) -> list[dict[str, Any]]:
    """A renderer that dies mid-stream or stops short must not leave a video behind."""
    frame_bytes = 1080 * 1920 * 4
    cases = []
    for name, script in (
        ("renderer_crash_mid_stream", f"head -c {frame_bytes * 10} /dev/zero; exit 3"),
        ("short_frame_count", f"head -c {frame_bytes * 10} /dev/zero"),
    ):
        target = out_dir / f"{name}.mp4"
        with tempfile.TemporaryDirectory() as tmpdir:
            try:
                scene_render._run_streaming(
                    ["sh", "-c", script], 1080, 1920, str(target), 90, tmpdir
                )
                outcome = "no error"
            except SceneRenderError as exc:
                outcome = str(exc)[:200]
        left_behind = target.exists() or Path(f"{target}.partial.mp4").exists()
        cases.append(
            {
                "name": name,
                "error": outcome,
                "file_left": left_behind,
                "ok": outcome != "no error" and not left_behind,
            }
        )
    return cases


def controls() -> list[tuple[str, dict[str, Any], str]]:
    """Each must FAIL the drawn-text verdicts, for its own reason, while skipping the checker."""
    black = {"type": "solid", "color": "#000000"}
    return [
        ("past_canvas_edge", _doc(_text(x=1000, width=600, max_lines=1)), "ink clipped"),
        ("in_caption_zone", _doc(_text(y=1520, max_lines=1)), "text_in_caption_zone"),
        (
            "grey_on_black",
            _doc(_text(color="#333333", max_lines=1), background=black),
            "contrast",
        ),
        (
            "word_cannot_fit",
            _doc(_text(text="Supercalifragilisticexpialidocious", width=300, max_lines=1, size=80)),
            "does not fit",
        ),
        ("below_readable_size", _doc(_text(size=24, max_lines=1)), "drawn at"),
    ]


def run_control(name: str, raw: dict[str, Any], expected: str, out_dir: Path) -> dict[str, Any]:
    doc = SceneDoc.model_validate(raw)
    check = check_scene_doc(raw)
    frame = doc.duration_frames // 2
    receipt = render_unchecked(
        doc, None, stills=(frame,), stills_dir=str(out_dir / "frames" / name)
    )
    reasons = [reason for verdict in receipt.text for reason in verdict.reasons]
    return {
        "name": name,
        "expected_reason": expected,
        "checker_errors": [issue.code for issue in check.errors],
        "checker_repairs": [issue.code for issue in check.repairs],
        "text": _verdicts(receipt),
        "stills": [str(Path(p).relative_to(out_dir)) for p in receipt.stills.values()],
        "ok": any(expected in reason for reason in reasons),
    }


# --- pictures (KRI-1714) ------------------------------------------------------------------


def stub_picture(role: str, seed: int = 1714) -> bytes:
    """What the image provider hands back, deterministically: a 1024x1536 PNG. A background is a
    photo-like gradient with grain (it compresses and decodes like a photo, unlike a flat fill);
    a cut-out is a textured disc on a transparent background."""
    import io  # noqa: PLC0415

    rng = np.random.default_rng(seed)
    height, width = 1536, 1024
    rows = np.linspace(0.0, 1.0, height)[:, None, None]
    top, bottom = np.array([28, 64, 52]), np.array([150, 186, 92])
    base = top + (bottom - top) * rows
    grain = rng.normal(0.0, 18.0, (height, width, 3))
    pixels = np.clip(base + grain, 0, 255).astype(np.uint8)
    if role == "background":
        image = Image.fromarray(pixels, "RGB")
        draw = ImageDraw.Draw(image)
        for x in range(0, width, 128):
            draw.line([(x, 900), (width // 2, 520)], fill=(232, 236, 228), width=6)
    else:
        alpha = np.zeros((height, width), dtype=np.uint8)
        yy, xx = np.mgrid[0:height, 0:width]
        alpha[(xx - width / 2) ** 2 + (yy - height / 2) ** 2 < 420**2] = 255
        image = Image.fromarray(np.dstack([pixels, alpha]), "RGBA")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def picture_answer() -> dict[str, Any]:
    """A designed picture scene as the designer answers it (KRI-1714): the photo background and
    the cut-out are asked for in ``pictures`` and drawn by those ids."""
    backing = {"color": "#141210", "padding": 24, "radius": 18}
    return {
        "scene": {
            "version": 1,
            "duration_frames": 180,
            "background": {"type": "picture", "asset_id": "pitch", "dim": 0.45, "zoom": 0.08},
            "nodes": [
                {
                    "id": "ball",
                    "type": "picture",
                    "asset_id": "ball",
                    "x": 540,
                    "y": 760,
                    "width": 560,
                    "height": 560,
                    "fit": "contain",
                    "keyframes": {
                        "opacity": [{"frame": 6, "value": 0}, {"frame": 20, "value": 1}],
                        "scale": [
                            {"frame": 6, "value": 0.8},
                            {"frame": 24, "value": 1, "easing": "ease-out-back"},
                        ],
                    },
                },
                {
                    "id": "head",
                    "type": "text",
                    "text": "3 in a row",
                    "font": "Inter",
                    "size": 92,
                    "color": "#F4EFE6",
                    "width": 900,
                    "max_lines": 1,
                    "x": 540,
                    "y": 380,
                    "backing": backing,
                },
                {
                    "id": "sub",
                    "type": "text",
                    "text": "this month",
                    "font": "Inter",
                    "size": 56,
                    "color": "#F4EFE6",
                    "width": 700,
                    "max_lines": 1,
                    "x": 540,
                    "y": 1100,
                    "backing": backing,
                    "keyframes": {
                        "opacity": [{"frame": 30, "value": 0}, {"frame": 42, "value": 1}]
                    },
                },
            ],
        },
        "facts": [{"shown": "3 in a row", "source": "passage", "quote": "We won 3 games in a row"}],
        "pictures": [
            {
                "id": "pitch",
                "prompt": "A grass football pitch under floodlights at night, seen from the stands",
                "source": "passage",
                "quote": "We won 3 games",
            },
            {
                "id": "ball",
                "prompt": "A worn leather football",
                "source": "passage",
                "quote": "3 games",
            },
        ],
    }


def _picture_files(directory: Path) -> dict[str, str]:
    files = {}
    for asset_id, role, seed in (("pitch", "background", 1), ("ball", "cutout", 2)):
        path = directory / f"{asset_id}.png"
        path.write_bytes(stub_picture(role, seed))
        files[asset_id] = str(path)
    # A cut-out of another aspect: the renderer bounds it and `contain` letterboxes it.
    wide = Image.open(files["ball"]).transpose(Image.Transpose.ROTATE_90)
    wide.save(directory / "ball_wide.png")
    files["ball"] = str(directory / "ball_wide.png")
    return files


def picture_cases(out_dir: Path) -> list[dict[str, Any]]:
    """The picture scene at the shipped scale and at full size, then without its pictures."""
    from app.agents.scene_designer import PassageWord, SceneDesignInput, drop_pictures  # noqa: PLC0415
    from app.services.scene_pictures import PICTURE_RENDER_SCALE  # noqa: PLC0415

    doc = SceneDoc.model_validate(picture_answer()["scene"])
    words = "We won 3 games in a row this month.".split()
    design_input = SceneDesignInput(
        language="en",
        prompt="A counter that climbs to 3 wins",
        passage=[
            PassageWord(text=w, start_s=i * 0.75, end_s=i * 0.75 + 0.7) for i, w in enumerate(words)
        ],
        pictures=2,
    )
    without = drop_pictures(doc, doc.asset_ids(), design_input)
    runs = [
        ("picture_scene", doc, PICTURE_RENDER_SCALE),
        ("picture_scene_full_size", doc, 1.0),
        ("picture_scene_images_off", without, 1.0),
    ]
    cases = []
    with tempfile.TemporaryDirectory() as tmpdir:
        assets = _picture_files(Path(tmpdir))
        for name, case_doc, scale in runs:
            case: dict[str, Any] = {"name": name, "render_scale": scale, "stills": []}
            if case_doc is None:
                cases.append({**case, "error": "no scene without pictures", "ok": False})
                continue
            video = out_dir / f"{name}.mp4"
            started = time.perf_counter()
            try:
                receipt = render_scene(case_doc, str(video), assets=assets, render_scale=scale)
                case["error"] = None
                case["text"] = _verdicts(receipt)
                case["renderer_ms"] = receipt.renderer_ms
            except (SceneCheckError, SceneRenderError) as exc:
                case["error"] = str(exc)
            case["render_seconds"] = round(time.perf_counter() - started, 2)
            case["asset_ids"] = sorted(case_doc.asset_ids())
            if video.is_file():
                case["probe"] = probe_video(str(video))
                for frame in (12, case_doc.duration_frames // 2, case_doc.duration_frames - 6):
                    png = out_dir / "frames" / f"{name}_{frame:03d}.png"
                    _extract_frame(str(video), frame, str(png))
                    case["stills"].append(str(png.relative_to(out_dir)))
            estimate = round(case["render_seconds"] * X86_OVER_ARM64, 1)
            case["x86_estimate_seconds"] = estimate
            case["at_risk"] = estimate >= AT_RISK_SHARE * SIX_SECOND_TARGET_S
            case["ok"] = bool(
                case["error"] is None
                and video.is_file()
                and case["probe"]["frames"] == case_doc.duration_frames
                and case["render_seconds"] < SIX_SECOND_TARGET_S
                and (name != "picture_scene_images_off" or not case["asset_ids"])
            )
            cases.append(case)
    return cases


# --- montage -----------------------------------------------------------------------------


def build_montage(report: dict[str, Any], out_dir: Path) -> None:
    thumb_w, thumb_h, pad, label_h = 216, 384, 10, 40
    tiles: list[tuple[str, bool, list[str]]] = []
    for case in report["references"]:
        tiles.append((f"{case['name']} {case['render_seconds']}s", case["ok"], case["stills"]))
    for case in report["pictures"]:
        label = f"{case['name']} x{case['render_scale']} {case.get('render_seconds')}s"
        tiles.append((label, case["ok"], case["stills"]))
    for section in ("failure_list", "controls"):
        for case in report[section]:
            if case.get("stills"):
                label = case["name"] + (" (must fail)" if section == "controls" else "")
                tiles.append((label, case["ok"], case["stills"]))
    cols = 3
    row_w = cols * (thumb_w + pad) + pad
    rows: list[Image.Image] = []
    for label, ok, stills in tiles:
        row = Image.new("RGB", (row_w, thumb_h + label_h + 2 * pad), (22, 27, 34))
        draw = ImageDraw.Draw(row)
        draw.text(
            (pad, 8),
            f"[{'PASS' if ok else 'FAIL'}] {label}",
            fill=_GREEN if ok else _RED,
            font=ImageFont.load_default(size=22),
        )
        for index, rel in enumerate(stills[:cols]):
            thumb = Image.open(out_dir / rel).convert("RGB").resize((thumb_w, thumb_h))
            x = pad + index * (thumb_w + pad)
            row.paste(thumb, (x, label_h))
            draw.rectangle(
                [x - 2, label_h - 2, x + thumb_w + 1, label_h + thumb_h + 1],
                outline=_GREEN if ok else _RED,
                width=2,
            )
        rows.append(row)
    if not rows:
        return
    per_line = 2
    sheet_w = per_line * row_w
    lines = (len(rows) + per_line - 1) // per_line
    sheet = Image.new("RGB", (sheet_w, lines * rows[0].height), _GREY)
    for index, row in enumerate(rows):
        sheet.paste(row, ((index % per_line) * row_w, (index // per_line) * row.height))
    sheet.save(out_dir / "montage.png")


def run(out_dir: Path, *, render_scale: float, only: str | None) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    references = reference_cases(out_dir, render_scale=render_scale, only=only)
    report: dict[str, Any] = {
        "environment": environment(),
        "render_scale": render_scale,
        "target": {"six_second_scene_seconds": SIX_SECOND_TARGET_S},
        "references": references,
        "pictures": [],
        "failure_list": [],
        "streaming": [],
        "controls": [],
    }
    if only is None:
        report["pictures"] = picture_cases(out_dir)
        with tempfile.TemporaryDirectory() as tmpdir:
            assets = {"photo": str(Path(tmpdir) / "photo.png"), "bg": str(Path(tmpdir) / "bg.png")}
            _png(Path(assets["photo"]), (196, 92, 40), (1200, 900))
            _png(Path(assets["bg"]), (30, 70, 110), (1080, 1920))
            report["failure_list"] = [
                run_failure_case(*case, out_dir, assets) for case in failure_list()
            ]
        report["streaming"] = streaming_failures(out_dir)
        report["controls"] = [
            run_control(name, raw, expected, out_dir) for name, raw, expected in controls()
        ]
    sections: list[Callable[[], list[dict[str, Any]]]] = [
        lambda: report["references"],
        lambda: report["pictures"],
        lambda: report["failure_list"],
        lambda: report["streaming"],
        lambda: report["controls"],
    ]
    report["ok"] = bool(references) and all(
        case["ok"] for section in sections for case in section()
    )
    report["elapsed_seconds"] = round(time.perf_counter() - started, 1)
    report["montage"] = "montage.png"
    build_montage(report, out_dir)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify_scenes", description=__doc__)
    parser.add_argument("--out", default=".scene-verify")
    parser.add_argument("--render-scale", type=float, default=1.0)
    parser.add_argument("--only", help="render one reference scene (no failure list or controls)")
    args = parser.parse_args(argv)
    report = run(Path(args.out), render_scale=args.render_scale, only=args.only)
    print(f"\nscene-verify: {'PASS' if report['ok'] else 'FAIL'} in {report['elapsed_seconds']}s")
    for case in report["references"]:
        bad = [f"{t['id']}: {', '.join(t['reasons'])}" for t in case["text"] if not t["ok"]]
        print(
            f"  [{'PASS' if case['ok'] else 'FAIL'}] {case['name']}: {case['render_seconds']}s"
            + (f" {case['error']}" if case.get("error") else "")
            + (f" {bad}" if bad else "")
        )
    for case in report["pictures"]:
        print(
            f"  [{'PASS' if case['ok'] else 'FAIL'}] {case['name']} x{case['render_scale']}: "
            f"{case.get('render_seconds')}s (x86 estimate {case.get('x86_estimate_seconds')}s"
            f"{', AT RISK' if case.get('at_risk') else ''})"
            + (f" {case['error']}" if case.get("error") else "")
        )
    for section in ("failure_list", "streaming", "controls"):
        for case in report[section]:
            if not case["ok"]:
                detail = json.dumps(case, ensure_ascii=False)[:400]
                print(f"  [FAIL] {section}/{case['name']}: {detail}")
    print(f"  report:  {Path(args.out) / 'report.json'}")
    print(f"  montage: {Path(args.out) / 'montage.png'}  <- read this")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
