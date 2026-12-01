"""CLI: record the frame check's test frames with the real scene renderer (KRI-1718).

The frame check's replay tests (`tests/evals/test_scene_frame_check_evals.py`) read JPEG frames
from `tests/fixtures/scene_frame_check/<case>/`. They are drawn here, once, by the real renderer
(`render_unchecked`, so a deliberately broken scene still draws) and encoded exactly as
`check_scene_frames` sends them. The API test job has no renderer, so the frames are committed;
rerun this after a renderer or `scene_frames` change and review the diff.

    cd src/apps/api && python -m app.cli.record_scene_frames [--only busy_picture]

Cases:

* ``healthy``: the big-number reference scene, unchanged.
* ``late_panel``: white text over a dark background, and a light panel that fades in behind it
  after the text's own probe frame. The checker passes it (the text declares no fill under it)
  and so does the renderer's text verdict (it reads the text at its probe frame, before the
  panel): only the frames see the white-on-light end of the scene.
* ``busy_picture``: white text with no backing over a busy picture (random light and dark
  blocks). The renderer's text verdict also refuses this one.
* ``low_contrast``: dark grey text on a near-black background.
* ``empty``: the big-number reference as written, drawn with every node invisible (a renderer
  that drew the background alone).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

os.environ.setdefault("STORAGE_BUCKET", "scene-frames")
os.environ.setdefault("STORAGE_PROVIDER", "gcs")
os.environ.setdefault("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/nova")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from app.pipeline import scene_frames  # noqa: E402
from app.pipeline.scene_doc import SceneDoc, check_scene_doc  # noqa: E402

API_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = API_ROOT / "tests" / "fixtures" / "scene_frame_check"
REFERENCE = API_ROOT / "prompts" / "scene_references" / "big_number.json"


def _reference() -> dict[str, Any]:
    return json.loads(REFERENCE.read_text())


def _texts(color: str) -> list[dict[str, Any]]:
    fade = {"opacity": [{"frame": 0, "value": 0}, {"frame": 12, "value": 1}]}
    return [
        {
            "id": "title",
            "type": "text",
            "text": "Three ways to save on rent",
            "size": 64,
            "color": color,
            "width": 900,
            "max_lines": 2,
            "x": 540,
            "y": 420,
            "keyframes": fade,
        },
        {
            "id": "body",
            "type": "text",
            "text": "Share, negotiate, move out of the centre",
            "size": 44,
            "color": color,
            "width": 900,
            "max_lines": 2,
            "x": 540,
            "y": 640,
            "keyframes": fade,
        },
    ]


Case = tuple[dict[str, Any], dict[str, str], dict[str, Any] | None]


def healthy() -> Case:
    return _reference(), {}, None


def late_panel() -> Case:
    doc = {
        "version": 1,
        "duration_frames": 180,
        "background": {"type": "solid", "color": "#101828"},
        "nodes": [
            {
                "id": "panel",
                "type": "rect",
                "x": 540,
                "y": 530,
                "width": 980,
                "height": 420,
                "radius": 36,
                "fill": "#F2F2F2",
                "keyframes": {"opacity": [{"frame": 100, "value": 0}, {"frame": 112, "value": 1}]},
            },
            *_texts("#FFFFFF"),
        ],
    }
    return doc, {}, None


def busy_picture() -> Case:
    doc = {
        "version": 1,
        "duration_frames": 120,
        "background": {"type": "picture", "asset_id": "busy", "dim": 0, "zoom": 0},
        "nodes": _texts("#FFFFFF"),
    }
    return doc, {"busy": "busy.png"}, None


def low_contrast() -> Case:
    doc = {
        "version": 1,
        "duration_frames": 120,
        "background": {"type": "solid", "color": "#101010"},
        "nodes": _texts("#3C3C3C"),
    }
    return doc, {}, None


def empty() -> Case:
    """The scene as written, and what a broken render drew instead."""
    drawn = _reference()
    for node in drawn["nodes"]:
        node["opacity"] = 0
        node.pop("keyframes", None)
    return _reference(), {}, drawn


CASES: dict[str, Callable[[], Case]] = {
    "healthy": healthy,
    "late_panel": late_panel,
    "busy_picture": busy_picture,
    "low_contrast": low_contrast,
    "empty": empty,
}


def busy_image(path: Path) -> None:
    """Light and dark blocks with a seed, so a rerun draws the same picture."""
    rng = np.random.default_rng(1718)
    blocks = rng.integers(0, 256, size=(48, 27, 3), dtype=np.uint8)
    Image.fromarray(blocks).resize((1080, 1920), Image.NEAREST).save(path)


def record(name: str) -> dict[str, Any]:
    from app.pipeline.scene_render import render_unchecked  # noqa: PLC0415

    raw, assets, drawn = CASES[name]()
    doc = SceneDoc.model_validate(raw)
    drawn_doc = SceneDoc.model_validate(drawn) if drawn is not None else doc
    folder = FIXTURES / name
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("f*.jpg"):
        old.unlink()
    frames = scene_frames.check_frames(doc)
    with tempfile.TemporaryDirectory(prefix="scene_frames_") as tmp:
        paths = {}
        for asset_id, filename in assets.items():
            paths[asset_id] = os.path.join(tmp, filename)
            busy_image(Path(paths[asset_id]))
        receipt = render_unchecked(
            drawn_doc, None, assets=paths, stills=frames, stills_dir=tmp, render_scale=0.5
        )
        for frame in frames:
            jpeg = scene_frames.encode_jpeg(Image.open(receipt.stills[frame]))
            (folder / f"f{frame:03d}.jpg").write_bytes(jpeg)
    (folder / "scene.json").write_text(
        json.dumps(doc.model_dump(mode="json"), indent=1, ensure_ascii=False) + "\n"
    )
    return {
        "case": name,
        "frames": list(frames),
        "checker_ok": check_scene_doc(raw).ok,
        "renderer_text_ok": receipt.ok,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="record_scene_frames", description=__doc__)
    parser.add_argument("--only", choices=sorted(CASES))
    args = parser.parse_args(argv)
    for name in [args.only] if args.only else list(CASES):
        print(json.dumps(record(name)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
