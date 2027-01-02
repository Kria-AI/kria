"""Render a checked scene document to a silent 1080x1920 H.264 MP4 (generated scenes).

Python owns every keyframe and group: the render plan carries one matrix, opacity and draw value
per primitive per frame. `motion-runtime/server/render-scene.ts` lays out text, draws, streams raw
RGBA on stdout straight into FFmpeg, then measures each text at its probe frame. The verdicts here
turn those measurements into PASS/FAIL. Contract: docs/pipelines/generated-scenes.md.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from app.pipeline.canvas import PORTRAIT, Canvas
from app.pipeline.font_coverage import FONTS_DIR, _registry
from app.pipeline.motion_scene import (
    MotionSceneError,
    _normalize_motion_asset,
    deno_sandbox_command,
)
from app.pipeline.reframe import _encoding_args
from app.pipeline.scene_doc import (
    MIN_TEXT_PX,
    SCENE_FPS,
    VISIBLE_OPACITY,
    ArrowNode,
    CircleNode,
    LineNode,
    PathNode,
    PictureNode,
    RectNode,
    SceneCheck,
    SceneDoc,
    SceneIssue,
    ScenePrimitive,
    TextNode,
    box_placement_issue,
    check_scene_doc,
    compile_primitives,
    contrast_ratio,
    device_box,
    matrix_scale,
    relative_luminance,
    required_contrast,
    text_direction,
)

log = structlog.get_logger()

RENDER_TIMEOUT_S = 300
EMOJI_FONT_PATHS = (Path("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"),)


class SceneCheckError(RuntimeError):
    def __init__(self, check: SceneCheck) -> None:
        self.check = check
        super().__init__("; ".join(f"{e.code} at {e.path}: {e.message}" for e in check.errors))


class SceneRenderError(RuntimeError):
    def __init__(self, message: str, receipt: SceneReceipt | None = None) -> None:
        self.receipt = receipt
        super().__init__(message)


@dataclass(frozen=True)
class TextVerdict:
    id: str
    path: str
    reasons: tuple[str, ...]
    fitted_size: float | None
    effective_size: float | None
    contrast: float | None
    probe_frame: int

    @property
    def ok(self) -> bool:
        return not self.reasons


@dataclass(frozen=True)
class SceneReceipt:
    width: int
    height: int
    render_width: int
    render_height: int
    frames: int
    render_seconds: float
    renderer_ms: dict[str, float]
    text: tuple[TextVerdict, ...]
    repairs: tuple[SceneIssue, ...] = ()
    stills: dict[int, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(verdict.ok for verdict in self.text)


def render_scene(
    doc: SceneDoc | Mapping[str, Any],
    out_path: str,
    *,
    assets: Mapping[str, str] | None = None,
    render_scale: float = 1.0,
) -> SceneReceipt:
    """Check, render and encode `doc` to `out_path`. Raises instead of writing a bad scene."""
    check = check_scene_doc(doc)
    if not check.ok:
        raise SceneCheckError(check)
    assert check.doc is not None
    receipt = render_unchecked(
        check.doc, out_path, assets=assets, render_scale=render_scale, repairs=check.repairs
    )
    if not receipt.ok:
        failed = [f"{v.id}: {', '.join(v.reasons)}" for v in receipt.text if not v.ok]
        raise SceneRenderError("drawn text failed: " + "; ".join(failed), receipt)
    return receipt


def render_unchecked(
    doc: SceneDoc,
    out_path: str | None,
    *,
    assets: Mapping[str, str] | None = None,
    render_scale: float = 1.0,
    repairs: tuple[SceneIssue, ...] = (),
    stills: tuple[int, ...] = (),
    stills_dir: str | None = None,
) -> SceneReceipt:
    """Render without the checker; `out_path=None` measures text and writes stills only.

    The verifier's negative controls use this to prove the drawn-text verdicts catch what the
    checker would have refused. Production callers use `render_scene`.
    """
    missing = doc.asset_ids() - set(assets or {})
    if missing:
        raise SceneRenderError(f"no file for asset(s) {sorted(missing)}")
    if not 0.25 <= render_scale <= 1.0:
        raise SceneRenderError("render_scale must be between 0.25 and 1")
    canvas = doc.canvas
    render_w = int(round(canvas.width * render_scale / 2)) * 2
    render_h = int(round(canvas.height * render_scale / 2)) * 2
    started = time.perf_counter()
    primitives = compile_primitives(doc)
    with tempfile.TemporaryDirectory(prefix="nova_scene_") as tmpdir:
        images = _prepare_images(doc, assets or {}, tmpdir)
        receipt_path = os.path.join(tmpdir, "receipt.json")
        request = build_render_request(
            doc,
            primitives,
            width=render_w,
            height=render_h,
            images=images,
            receipt_path=receipt_path,
            stills={frame: os.path.join(tmpdir, f"still_{frame:03d}.png") for frame in stills},
            stream=out_path is not None,
        )
        request_path = os.path.join(tmpdir, "request.json")
        Path(request_path).write_text(json.dumps(request, separators=(",", ":")))
        try:
            cmd = deno_sandbox_command(
                "render-scene.ts",
                request_path,
                tmpdir=tmpdir,
                read_roots=[FONTS_DIR, *(str(p.parent) for p in _emoji_font())],
            )
        except MotionSceneError as exc:
            raise SceneRenderError(str(exc)) from exc
        if out_path is None:
            _run_measure_only(cmd, tmpdir)
        else:
            _run_streaming(
                cmd,
                render_w,
                render_h,
                out_path,
                doc.duration_frames,
                tmpdir,
                transparent=doc.background.type == "transparent",
                canvas=canvas,
            )
        raw = json.loads(Path(receipt_path).read_text())
        if out_path is not None and raw.get("frames_written") != doc.duration_frames:
            raise SceneRenderError(
                f"renderer wrote {raw.get('frames_written')} of {doc.duration_frames} frames"
            )
        copied: dict[int, str] = {}
        if stills_dir is not None:
            os.makedirs(stills_dir, exist_ok=True)
            for item in request["stills"]:
                target = os.path.join(stills_dir, os.path.basename(item["path"]))
                shutil.copyfile(item["path"], target)
                copied[item["frame"]] = target
    scale = render_w / canvas.width
    verdicts = text_verdicts(primitives, raw["text"], scale=scale, canvas=canvas)
    receipt = SceneReceipt(
        width=canvas.width,
        height=canvas.height,
        render_width=render_w,
        render_height=render_h,
        frames=doc.duration_frames,
        render_seconds=round(time.perf_counter() - started, 3),
        renderer_ms={
            k: round(float(raw.get(k, 0.0)), 1) for k in ("init_ms", "render_ms", "probe_ms")
        },
        text=tuple(verdicts),
        repairs=repairs,
        stills=copied,
    )
    log.info(
        "scene_rendered",
        frames=receipt.frames,
        render_size=f"{render_w}x{render_h}",
        render_seconds=receipt.render_seconds,
        text_ok=receipt.ok,
    )
    return receipt


def _emoji_font() -> list[Path]:
    return [path for path in EMOJI_FONT_PATHS if path.is_file()][:1]


def _prepare_images(doc: SceneDoc, assets: Mapping[str, str], tmpdir: str) -> dict[str, str]:
    images: dict[str, str] = {}
    for index, asset_id in enumerate(sorted(doc.asset_ids())):
        try:
            images[asset_id] = _normalize_motion_asset(assets[asset_id], index=index, tmpdir=tmpdir)
        except MotionSceneError as exc:
            raise SceneRenderError(f"asset {asset_id}: {exc}") from exc
    return images


@functools.lru_cache(maxsize=1)
def _names_alpha_mode() -> bool:
    """Newer ffmpeg (seen on 8.1) tracks how alpha is stored and its ``unpremultiply`` leaves raw
    RGBA alone unless the frames are marked premultiplied. 7.1 has no such option and needs none.
    """
    return (
        b"alpha_mode"
        in subprocess.run(
            ["ffmpeg", "-hide_banner", "-h", "filter=setparams"],
            check=True,
            capture_output=True,
            timeout=30,
        ).stdout
    )


def _encode_command(
    width: int,
    height: int,
    out_path: str,
    *,
    transparent: bool = False,
    canvas: Canvas = PORTRAIT,
) -> list[str]:
    """Raw RGBA on stdin to the final H.264, 1080x1920 or the ``canvas`` of a horizontal one.

    The scale filter owns the RGB->YUV matrix (its default is bt601) and setparams tags the
    frames, because the encoder's colour flags alone leave primaries and transfer unknown.
    """
    scale = (
        f"scale={canvas.width}:{canvas.height}:flags=lanczos:out_color_matrix=bt709:out_range=tv,"
        "format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )
    filters = ["-vf", scale]
    if transparent:
        # CanvasKit writes premultiplied RGBA. The phone applies the mask once, so
        # store straight colour and coverage with the same timestamps in one MP4.
        marked = "setparams=alpha_mode=premultiplied," if _names_alpha_mode() else ""
        filters = [
            "-filter_complex",
            f"[0:v]split[c][a];[c]{marked}format=gbrap,unpremultiply=inplace=1,{scale}[rgb];"
            f"[a]alphaextract,{scale}[mask]",
            "-map",
            "[rgb]",
            "-map",
            "[mask]",
            "-metadata:s:v:1",
            "handler_name=KriaSceneAlpha",
            "-disposition:v:0",
            "default",
            "-disposition:v:1",
            "0",
        ]
    return [
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgba",
        "-s",
        f"{width}x{height}",
        "-framerate",
        str(SCENE_FPS),
        "-i",
        "pipe:0",
        *filters,
        *_encoding_args(out_path, preset="fast", crf="18", include_audio=False, canvas=canvas),
    ]


def _tail(path: str) -> str:
    try:
        return Path(path).read_text(errors="replace")[-1600:]
    except OSError:
        return ""


def _run_measure_only(cmd: list[str], tmpdir: str) -> None:
    log_path = os.path.join(tmpdir, "deno.log")
    with open(log_path, "wb") as deno_log:
        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=deno_log,
                timeout=RENDER_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise SceneRenderError("scene renderer timed out") from exc
    if result.returncode != 0:
        raise SceneRenderError(f"scene renderer failed (rc={result.returncode}): {_tail(log_path)}")


def _run_streaming(
    cmd: list[str],
    width: int,
    height: int,
    out_path: str,
    frames: int,
    tmpdir: str,
    *,
    transparent: bool = False,
    canvas: Canvas = PORTRAIT,
) -> None:
    partial = f"{out_path}.partial.mp4"
    deno_log_path = os.path.join(tmpdir, "deno.log")
    ffmpeg_log_path = os.path.join(tmpdir, "ffmpeg.log")
    deadline = time.monotonic() + RENDER_TIMEOUT_S
    with open(deno_log_path, "wb") as deno_log, open(ffmpeg_log_path, "wb") as ffmpeg_log:
        deno = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=deno_log)
        try:
            ffmpeg = subprocess.Popen(
                _encode_command(width, height, partial, transparent=transparent, canvas=canvas),
                stdin=deno.stdout,
                stdout=subprocess.DEVNULL,
                stderr=ffmpeg_log,
            )
        except OSError:
            deno.kill()
            deno.wait()
            raise
        assert deno.stdout is not None
        # Only FFmpeg may hold the read end, so Deno gets EPIPE if FFmpeg dies.
        deno.stdout.close()
        try:
            ffmpeg_rc = ffmpeg.wait(timeout=max(1.0, deadline - time.monotonic()))
            deno_rc = deno.wait(timeout=max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            for process in (deno, ffmpeg):
                process.kill()
                process.wait()
            _remove(partial)
            raise SceneRenderError("scene render timed out") from exc
    try:
        # A dead FFmpeg also fails Deno with a broken pipe, so report FFmpeg's own error first.
        if ffmpeg_rc != 0:
            raise SceneRenderError(
                f"scene encode failed (rc={ffmpeg_rc}): {_tail(ffmpeg_log_path)}"
            )
        if deno_rc != 0:
            raise SceneRenderError(f"scene renderer failed (rc={deno_rc}): {_tail(deno_log_path)}")
        probe = probe_video(partial)
        if transparent:
            mask = probe_video(partial, track=1)
            if mask != probe:
                raise SceneRenderError("scene mask does not match the colour track")
        expected = (canvas.width, canvas.height, frames)
        if (probe["width"], probe["height"], probe["frames"]) != expected:
            raise SceneRenderError(
                f"encoded {probe}, expected {canvas.width}x{canvas.height} x {frames} frames"
            )
    except BaseException:
        _remove(partial)
        raise
    os.replace(partial, out_path)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def probe_video(path: str, *, track: int = 0) -> dict[str, Any]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            f"v:{track}",
            "-show_entries",
            "stream=codec_name,width,height,nb_read_frames,pix_fmt,color_primaries,color_transfer,"
            "color_space,color_range",
            "-of",
            "json",
            path,
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    streams = json.loads(result.stdout or b"{}").get("streams") or [{}]
    stream = streams[0]
    return {
        "codec": stream.get("codec_name"),
        "pix_fmt": stream.get("pix_fmt"),
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "frames": int(stream.get("nb_read_frames") or 0),
        "color": [stream.get(key) for key in ("color_primaries", "color_transfer", "color_space")],
    }


# --- render plan -------------------------------------------------------------------------


def _round(value: float) -> float:
    return round(value, 3)


def _track(values: tuple[float, ...]) -> float | list[float]:
    first = values[0]
    if all(value == first for value in values):
        return _round(first)
    return [_round(value) for value in values]


def _matrix_track(matrices: tuple[Any, ...]) -> list[float] | list[list[float]]:
    first = matrices[0]
    if all(matrix == first for matrix in matrices):
        return [_round(v) for v in first]
    return [[_round(v) for v in matrix] for matrix in matrices]


def _font_file(family: str) -> str:
    entry = _registry()["fonts"][family]
    return os.path.join(FONTS_DIR, entry["file"])


def _item(primitive: ScenePrimitive) -> dict[str, Any]:
    node = primitive.node
    item: dict[str, Any] = {
        "id": node.id,
        "matrix": _matrix_track(primitive.matrices),
        "opacity": _track(primitive.opacity),
        "draw": _track(primitive.draw),
    }
    if isinstance(node, TextNode):
        shown = primitive.texts or (node.text or "",)
        probe = primitive.probe_frame
        scale = max(matrix_scale(primitive.matrices[probe]), 1e-6)
        item.update(
            kind="text",
            text=list(shown) if primitive.texts else shown[0],
            fit_text=max(shown, key=len),
            font=node.font,
            size=node.size,
            min_size=_round(min(node.size, MIN_TEXT_PX / scale)),
            color=node.color,
            width=node.width,
            height=_round(node.box_height),
            max_lines=node.max_lines,
            align=node.align,
            line_height=node.line_height,
            direction=text_direction(shown[-1]),
            backing=node.backing.model_dump() if node.backing else None,
            reveal=node.counter is None,
            probe_frame=probe,
        )
    elif isinstance(node, RectNode):
        item.update(
            kind="rect",
            width=node.width,
            height=node.height,
            radius=node.radius,
            fill=node.fill,
            stroke=node.stroke,
            stroke_width=node.stroke_width,
        )
    elif isinstance(node, CircleNode):
        item.update(
            kind="circle",
            radius=node.radius,
            fill=node.fill,
            stroke=node.stroke,
            stroke_width=node.stroke_width,
        )
    elif isinstance(node, ArrowNode | LineNode):
        item.update(
            kind="arrow" if isinstance(node, ArrowNode) else "line",
            points=[list(point) for point in node.points],
            smooth=node.smooth,
            color=node.color,
            width=node.width,
        )
        if isinstance(node, ArrowNode):
            item["head"] = node.head
    elif isinstance(node, PathNode):
        item.update(
            kind="path",
            points=[list(point) for point in node.points],
            smooth=node.smooth,
            closed=node.closed,
            fill=node.fill,
            stroke=node.stroke,
            stroke_width=node.stroke_width,
            marker=node.marker.model_dump() if node.marker else None,
        )
    elif isinstance(node, PictureNode):
        item.update(
            kind="picture",
            asset_id=node.asset_id,
            width=node.width,
            height=node.height,
            radius=node.radius,
            fit=node.fit,
        )
    return item


def build_render_request(
    doc: SceneDoc,
    primitives: list[ScenePrimitive],
    *,
    width: int,
    height: int,
    images: Mapping[str, str],
    receipt_path: str,
    stills: Mapping[int, str],
    stream: bool,
) -> dict[str, Any]:
    families = sorted({p.node.font for p in primitives if isinstance(p.node, TextNode)})
    emoji = _emoji_font()
    return {
        "version": 1,
        "width": width,
        "height": height,
        "scale": width / doc.canvas.width,
        "duration_frames": doc.duration_frames,
        "stream": stream,
        "receipt_path": receipt_path,
        "stills": [{"frame": frame, "path": path} for frame, path in sorted(stills.items())],
        "fonts": [{"family": family, "path": _font_file(family)} for family in families],
        "emoji_font": str(emoji[0]) if emoji else None,
        "images": [{"asset_id": key, "path": path} for key, path in sorted(images.items())],
        "background": doc.background.model_dump(mode="json"),
        "items": [_item(primitive) for primitive in primitives],
    }


# --- drawn-text verdicts -----------------------------------------------------------------


def _ink_in_design_units(ink: list[float], scale: float) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = ink
    return x0 / scale, y0 / scale, x1 / scale, y1 / scale


def text_verdicts(
    primitives: list[ScenePrimitive],
    measured: list[dict[str, Any]],
    *,
    scale: float,
    canvas: Canvas = PORTRAIT,
) -> list[TextVerdict]:
    """PASS/FAIL per text from what the renderer drew, independent of the checker."""
    by_id = {entry["id"]: entry for entry in measured}
    verdicts: list[TextVerdict] = []
    for primitive in primitives:
        node = primitive.node
        if not isinstance(node, TextNode):
            continue
        entry = by_id.get(node.id)
        probe = primitive.probe_frame
        if entry is None:
            verdicts.append(
                TextVerdict(node.id, primitive.path, ("not measured",), None, None, None, probe)
            )
            continue
        reasons: list[str] = []
        if entry["unresolved"]:
            missing = "".join(chr(cp) for cp in entry["unresolved"])
            reasons.append(f"missing glyphs {missing!r}")
        if entry["overflow"]:
            reasons.append("does not fit its box at the minimum size")
        bx0, by0, bx1, by1 = entry["box"]
        # The renderer allows SkParagraph's whole-unit line rounding: 0.5 per line.
        half_w = node.width / 2 + 1
        half_h = node.box_height / 2 + 0.5 * node.max_lines + 0.5
        if bx0 < -half_w or bx1 > half_w or by0 < -half_h or by1 > half_h:
            reasons.append("glyphs spill out of the text box")
        pad = node.backing.padding if node.backing else 0.0
        corners = [
            (bx0 - pad, by0 - pad),
            (bx1 + pad, by0 - pad),
            (bx1 + pad, by1 + pad),
            (bx0 - pad, by1 + pad),
        ]
        for frame, (matrix, opacity) in enumerate(
            zip(primitive.matrices, primitive.opacity, strict=True)
        ):
            if opacity < VISIBLE_OPACITY:
                continue
            code = box_placement_issue(device_box(matrix, corners), canvas)
            if code:
                reasons.append(f"{code} at frame {frame}")
                break
        effective = entry["fitted_size"] * matrix_scale(primitive.matrices[probe])
        if effective < MIN_TEXT_PX - 0.5:
            reasons.append(f"drawn at {effective:.0f} units, under {MIN_TEXT_PX:.0f}")
        contrast = None
        ink = entry.get("ink")
        if ink is None:
            reasons.append("no ink drawn")
        else:
            x0, y0, x1, y1 = ink
            # Antialiased glyph edges can stay under the ink threshold in the last column.
            right, bottom = canvas.width * scale - 1, canvas.height * scale - 1
            if x0 <= 1 or y0 <= 1 or x1 >= right or y1 >= bottom:
                reasons.append("ink clipped by the canvas edge")
            code = box_placement_issue(_ink_in_design_units(ink, scale), canvas)
            if code:
                reasons.append(f"ink {code}")
            luma = entry.get("backdrop_luma")
            if luma is not None:
                opacity = primitive.opacity[probe]
                text_l = relative_luminance(node.color)
                contrast = min(
                    contrast_ratio(opacity * text_l + (1 - opacity) * backdrop, backdrop)
                    for backdrop in (luma[0], luma[2])
                )
                needed = required_contrast(effective)
                if contrast < needed:
                    reasons.append(f"contrast {contrast:.1f}:1 under {needed}:1")
        verdicts.append(
            TextVerdict(
                id=node.id,
                path=primitive.path,
                reasons=tuple(reasons),
                fitted_size=round(entry["fitted_size"], 1),
                effective_size=round(effective, 1),
                contrast=round(contrast, 2) if contrast is not None else None,
                probe_frame=probe,
            )
        )
    return verdicts
