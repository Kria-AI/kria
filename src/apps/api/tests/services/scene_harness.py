"""Offline stand-ins for generated-scene tests (KRI-1706): the bucket and the renderer.

The renderer needs Deno and the CanvasKit cache, which the API test job does not have, so a
scene "render" here encodes a real H.264 MP4 of the document's length with FFmpeg. Everything
after the encode (the bind-time probe, storage identity, the Visuals row) is production code.
`scripts/ios/generated-scene-render-e2e.py` renders the real scene on the simulator path.
"""

from __future__ import annotations

import json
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
from app.pipeline.scene_doc import SCENE_FPS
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
