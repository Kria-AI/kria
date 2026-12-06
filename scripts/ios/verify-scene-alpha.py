"""Render a real transparent scene and check native preview and export on synthetic footage."""

import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/apps/api"))
os.environ.setdefault("STORAGE_BUCKET", "offline")
os.environ.setdefault("DATABASE_URL", "postgresql://localhost/unused")

from app.pipeline.scene_render import render_scene  # noqa: E402
from app.services.generated_scenes import inspect_scene_video  # noqa: E402


def main() -> None:
    directory = Path(tempfile.mkdtemp(prefix="kria-scene-alpha-"))
    print(directory, flush=True)
    scene = {
        "duration_frames": 360,
        "background": {"type": "transparent"},
        "nodes": [
            # The opening of each O must show the footage. A box added by
            # either the model or the renderer would fill that opening.
            {
                "id": "plain",
                "type": "text",
                "text": "O",
                "x": 270,
                "y": 360,
                "width": 260,
                "size": 160,
                "color": "#FFFFFF",
                "max_lines": 1,
            },
            {
                "id": "boxed",
                "type": "text",
                "text": "O",
                "x": 810,
                "y": 360,
                "width": 260,
                "size": 160,
                "color": "#101010",
                "max_lines": 1,
                "backing": {"color": "#FFFFFF", "padding": 20, "radius": 12},
            },
            {
                "id": "marker",
                "type": "rect",
                "width": 240,
                "height": 240,
                "fill": "#FF0000",
                "x": 270,
                "y": 960,
                "keyframes": {
                    "x": [
                        {"frame": 0, "value": 270},
                        {"frame": 119, "value": 270},
                        {"frame": 120, "value": 810},
                        {"frame": 269, "value": 810},
                        {"frame": 270, "value": 270},
                        {"frame": 359, "value": 270},
                    ]
                },
            },
        ],
    }
    path = directory / "scene.mp4"
    render_scene(scene, str(path), render_scale=0.5)
    inspect_scene_video(path, scene)
    mask_frame = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:1",
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ]
    )
    mask = Image.open(io.BytesIO(mask_frame)).convert("L")
    for center in (270, 810):
        assert mask.getpixel((center, 360)) < 16, f"Opaque text box at x={center}"
        assert mask.crop((center - 90, 320, center + 90, 400)).getextrema()[1] > 240, (
            f"Missing glyph at x={center}"
        )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=360x640:r=30:d=4.5[b];color=lime:s=360x640:r=30:d=8.5[g];[b][g]concat=n=2:v=1:a=0",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            str(directory / "base.mp4"),
        ],
        check=True,
    )
    subprocess.run(
        [
            "swift",
            "test",
            "--jobs",
            "4",
            "--scratch-path",
            "/private/tmp/kria-scene-alpha-build",
            "--filter",
            "SceneAlphaCompositionTests",
        ],
        cwd=ROOT / "src/apps/ios/Packages/KriaMediaEngine",
        env={**os.environ, "KRIA_SCENE_ALPHA_DIR": str(directory)},
        check=True,
    )


if __name__ == "__main__":
    main()
