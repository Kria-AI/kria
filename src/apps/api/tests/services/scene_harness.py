"""Offline stand-ins for generated-scene tests (KRI-1706): the bucket and the renderer.

The renderer needs Deno and the CanvasKit cache, which the API test job does not have, so a
scene "render" here encodes a real H.264 MP4 of the document's length with FFmpeg. Everything
after the encode (the bind-time probe, storage identity, the Visuals row) is production code.
`scripts/ios/generated-scene-render-e2e.py` renders the real scene on the simulator path.

`encoder` draws nothing (a flat frame). `ink_renderer` draws each filled rectangle of the document
and each text as bars of its colour inside its box, at their opacity, frame by frame and in draw
order, so the frame check (KRI-1732) reads real frames of the scene's layout (a light panel that
fades in behind white text reads as it would). It can also leave the text out of a render, the
way a broken render does.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
import uuid
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app import storage
from app.config import settings
from app.database import sync_session
from app.pipeline.scene_doc import (
    SCENE_FPS,
    RectNode,
    SceneDoc,
    TextNode,
    compile_primitives,
    device_box,
)
from tests.postgres_required import postgres_required

STORED_GENERATION = "1700000000000099"
FORMATION = json.loads(
    (Path(__file__).parents[2] / "prompts/scene_references/football_formation.json").read_text()
)


def require_test_database() -> None:
    name = make_url(settings.database_url).database or ""
    if not name.endswith("_test"):
        pytest.skip(f"refusing to write to non-test database {name!r}", allow_module_level=True)
    try:
        with sync_session() as probe:
            probe.execute(text("select 1"))
    except OperationalError:
        if postgres_required():
            raise
        pytest.skip("test Postgres not reachable", allow_module_level=True)


@cache
def _encoded(frames: int, size: str) -> Path:
    out = Path(tempfile.mkdtemp(prefix="scene-harness-")) / f"{frames}-{size}.mp4"
    subprocess.run(
        [
            shutil.which("ffmpeg") or "ffmpeg",
            *("-v", "error", "-f", "lavfi"),
            *("-i", f"color=c=0x0E1A12:s={size}:r={SCENE_FPS}"),
            *("-frames:v", str(frames), "-c:v", "libx264", "-pix_fmt", "yuv420p"),
            *("-movflags", "+faststart", "-an", str(out)),
        ],
        check=True,
    )
    return out


def encoder(size: str = "1080x1920"):  # noqa: ANN201
    """A stand-in for `render_scene`: a real MP4 as long as the document says."""

    def render(doc: dict[str, Any], out_path: str, **_: Any) -> None:
        shutil.copyfile(_encoded(int(doc["duration_frames"]), size), out_path)

    return render


_INK_SCALE = 0.5


def _hex(color: str) -> list[int]:
    return [int(color[i : i + 2], 16) for i in (1, 3, 5)]


@cache
def _inked(doc_json: str, mode: str) -> Path:
    import numpy as np

    doc = SceneDoc.model_validate(json.loads(doc_json))
    background = doc.background
    paint = (
        getattr(background, "color", None)
        or (getattr(background, "colors", None) or ["#808080"])[0]
    )
    under = np.array(_hex(paint), dtype=np.float64)
    drawn = [
        p
        for p in compile_primitives(doc)
        if isinstance(p.node, TextNode) or (isinstance(p.node, RectNode) and p.node.fill)
    ]
    canvas, scale = doc.canvas, _INK_SCALE
    ink_w, ink_h = canvas.width // 2, canvas.height // 2
    out = Path(tempfile.mkdtemp(prefix="scene-ink-")) / "scene.mp4"
    transparent = background.type == "transparent"
    if transparent:
        from app.pipeline.scene_render import _encode_command

        command = _encode_command(ink_w, ink_h, str(out), transparent=True, canvas=canvas)
    else:
        command = [
            shutil.which("ffmpeg") or "ffmpeg",
            *("-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"),
            *("-s", f"{ink_w}x{ink_h}", "-r", str(SCENE_FPS), "-i", "-"),
            *(
                "-vf",
                f"scale={canvas.width}:{canvas.height}:out_color_matrix=bt709:out_range=tv,format=yuv420p",
            ),
            *("-c:v", "libx264", "-preset", "ultrafast", "-colorspace", "bt709"),
            *("-color_primaries", "bt709", "-color_trc", "bt709"),
            *("-movflags", "+faststart", "-an", str(out)),
        ]
    encode = subprocess.Popen(command, stdin=subprocess.PIPE)
    assert encode.stdin is not None
    for frame in range(doc.duration_frames):
        image = np.empty((ink_h, ink_w, 3), dtype=np.float64)
        image[:] = under
        mask = np.zeros((ink_h, ink_w), dtype=np.float64) if transparent else None
        for primitive in drawn:
            node = primitive.node
            alpha = primitive.opacity[frame] if primitive.draw[frame] > 0 else 0.0
            if alpha <= 0 or (mode == "blank" and isinstance(node, TextNode)):
                continue
            is_text = isinstance(node, TextNode)
            half_w, half_h = node.width / 2, (node.box_height if is_text else node.height) / 2
            x0, y0, x1, y1 = device_box(
                primitive.matrices[frame],
                [(-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h)],
            )
            inset = int(0.1 * (x1 - x0) * scale) if is_text else 0
            left, right = (
                max(0, int(x0 * scale) + inset),
                min(ink_w, math.ceil(x1 * scale) - inset),
            )
            top, bottom = max(0, int(y0 * scale)), min(ink_h, math.ceil(y1 * scale))
            ink = np.array(_hex(node.color if is_text else node.fill), dtype=np.float64)
            for row in range(top, bottom):
                if not is_text or (row - top) // 6 % 3 == 0:
                    span = image[row, left:right]
                    span[:] = ink * alpha + span * (1 - alpha)
                    if mask is not None:
                        opacity = mask[row, left:right]
                        opacity[:] = alpha + opacity * (1 - alpha)
        if mask is not None:
            image = np.dstack((image, mask * 255))
        encode.stdin.write(image.round().astype(np.uint8).tobytes())
    encode.stdin.close()
    assert encode.wait() == 0
    return out


def ink_renderer(*plan: str):  # noqa: ANN201
    """A stand-in for `render_scene` whose frames show the document's panels and texts. ``plan``
    says what each render in turn does: ``ok`` draws the texts, ``blank`` leaves them out (a
    broken render); renders past the plan are ``ok``. ``render.modes`` keeps what each one did."""
    modes: list[str] = []

    def render(doc: dict[str, Any], out_path: str, **_: Any) -> None:
        mode = plan[len(modes)] if len(modes) < len(plan) else "ok"
        modes.append(mode)
        shutil.copyfile(_inked(json.dumps(doc, sort_keys=True), mode), out_path)

    render.modes = modes  # type: ignore[attr-defined]
    return render


class Bucket:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def upload(self, local, path, mime):  # noqa: ANN001, ANN201
        self.objects[path] = Path(local).read_bytes()
        return storage.ObjectMetadata(path, STORED_GENERATION, None, len(self.objects[path]), mime)

    def put(self, local, path, content_type=None):  # noqa: ANN001, ANN201
        self.objects[path] = Path(local).read_bytes()

    def download(self, path, local, *, generation):  # noqa: ANN001, ANN201
        assert generation == STORED_GENERATION, (path, generation)
        Path(local).write_bytes(self.objects[path])

    def metadata(self, path):  # noqa: ANN001, ANN201
        return storage.ObjectMetadata(
            path, STORED_GENERATION, None, len(self.objects[path]), "video/mp4"
        )


def install_bucket(monkeypatch) -> Bucket:  # noqa: ANN001
    store = Bucket()
    monkeypatch.setattr(storage, "upload_local_file_immutable", store.upload)
    monkeypatch.setattr(storage, "upload_local_file", store.put)
    monkeypatch.setattr(storage, "download_generation_to_file", store.download)
    monkeypatch.setattr(storage, "object_metadata", store.metadata)
    return store


def enable_scenes(monkeypatch, *user_ids: uuid.UUID) -> None:  # noqa: ANN001
    """The scene switch for these accounts and the full-screen video card it rides on."""
    monkeypatch.setattr(settings, "generated_scenes_enabled", True)
    monkeypatch.setattr(settings, "generated_scenes_user_ids", [str(u) for u in user_ids])
    monkeypatch.setattr(settings, "phone_subtitled_fullscreen_overlays_enabled", True)
    monkeypatch.setattr(settings, "phone_subtitled_video_overlays_enabled", True)
    monkeypatch.setattr(settings, "phone_subtitled_media_lanes_enabled", True)
    monkeypatch.setattr(settings, "media_overlays_enabled", True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted(
            {*settings.phone_render_verified_features}
            | {"stillImages", "visualBlocks", "alphaOverlay", "visualVideos", "audioMix"}
        ),
    )
