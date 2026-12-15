"""Render scenes to a review board: one page of videos and stills to react to.

A taste review needs the real pictures, not a description of them. This reads scene documents
(the stored scenes `scripts/admin.py --prod GET creation-threads/<id>/scenes` returns, and/or
the designer's own corpus), renders each with the real renderer and writes `index.html` next to
the MP4s and stills.

    python -m app.cli.scene_review_board --scenes prod-scenes.json --out .scene-board
    python -m app.cli.scene_review_board --corpus --out .scene-board
    python -m app.cli.scene_review_board --docs-dir prototypes/ --out .scene-board

`--scenes` takes a list of `ThreadScenesOut` objects (or one). `--docs-dir` takes `*.json` files
that each hold a scene document (or `{"scene": doc, "title": ..., "note": ...}`). A see-through
scene is drawn over a neutral moving plate, so no private footage is ever needed. Documents the
checker refuses are listed with their codes and never rendered. Free: no provider call.

Needs the scene renderer (Deno, the CanvasKit cache and FFmpeg): the prod image or a dev
machine that has them. `make verify-scenes` documents the image.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SAMPLES = 6  # stills per scene, evenly spaced from the first frame to the last
STILL_W = 270
PLATE_IMAGE = ""  # set by --plate: a still image standing in for footage
PLATE = "gradients=s=1080x1920:c0=0x9aa59a:c1=0x35424d:x0=0:y0=0:x1=1080:y1=1920:speed=0.02:rate=30"


@dataclass
class BoardScene:
    scene_id: str
    doc: dict[str, Any]
    source: str  # "prod", "corpus" or "prototype"
    title: str = ""
    note: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def _scenes_from_admin(path: Path) -> list[BoardScene]:
    raw = json.loads(path.read_text())
    threads = raw if isinstance(raw, list) else [raw]
    out: list[BoardScene] = []
    for thread in threads:
        for scene in thread.get("scenes", []):
            if not scene.get("scene_doc"):
                continue
            frames = scene.get("frames") or {}
            out.append(
                BoardScene(
                    scene_id=f"prod/{str(scene['id'])[:8]}",
                    doc=scene["scene_doc"],
                    source="prod",
                    title=scene.get("idea") or "",
                    meta={
                        "state": scene.get("state"),
                        "failure": scene.get("failure_code"),
                        "stage": scene.get("stage"),
                        "frame_check": frames.get("status"),
                        "frame_codes": frames.get("codes"),
                        "created": scene.get("created_at"),
                    },
                )
            )
    return out


def _scenes_from_dir(path: Path) -> list[BoardScene]:
    out: list[BoardScene] = []
    for file in sorted(
        path.glob("*.json"),
        key=lambda f: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", f.name)],
    ):
        raw = json.loads(file.read_text())
        doc = raw["scene"] if "scene" in raw and "nodes" not in raw else raw
        out.append(
            BoardScene(
                scene_id=f"proto/{file.stem}",
                doc=doc,
                source="prototype",
                title=raw.get("title", "") if "scene" in raw and "nodes" not in raw else "",
                note=raw.get("note", "") if "scene" in raw and "nodes" not in raw else "",
            )
        )
    return out


def _scenes_from_corpus() -> list[BoardScene]:
    from app.cli.scene_variety_report import load_corpus  # noqa: PLC0415

    corpus, _ = load_corpus()
    return [
        BoardScene(
            s.scene_id, s.doc.model_dump(mode="json"), "corpus", meta={"language": s.language}
        )
        for s in corpus
    ]


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)


def _preview(mp4: Path, transparent: bool, out: Path) -> None:
    """The file the page plays: opaque scenes as they are; see-through scenes merged with
    their mask over the plate."""
    if not transparent:
        out.write_bytes(mp4.read_bytes())
        return
    plate = (
        ["-loop", "1", "-framerate", "30", "-i", PLATE_IMAGE]
        if PLATE_IMAGE
        else ["-f", "lavfi", "-i", PLATE]
    )
    base = (
        "[1:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,format=rgb24[bg];"
        if PLATE_IMAGE
        else "[1:v]null[bg];"
    )
    _ffmpeg(
        "-i", str(mp4),
        *plate,
        "-filter_complex",
        "[0:v:0]format=rgb24[c];[0:v:1]format=gray[m];[c][m]alphamerge[fg];" + base +
        "[bg][fg]overlay=shortest=1,format=yuv420p",
        "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-movflags", "+faststart",
        str(out),
    )  # fmt: skip


def _stills(video: Path, frames: int, stem: Path) -> list[str]:
    names = []
    for k in range(SAMPLES):
        frame = round(k * (frames - 1) / (SAMPLES - 1))
        png = stem.with_name(f"{stem.name}-{k}.jpg")
        _ffmpeg(
            "-i", str(video),
            "-vf", f"select=eq(n\\,{frame}),scale={STILL_W}:-1",
            "-frames:v", "1", "-q:v", "3", str(png),
        )  # fmt: skip
        names.append(png.name)
    return names


def _asset_files(doc: Any, assets_dir: Path | None) -> dict[str, str]:
    found: dict[str, str] = {}
    for asset_id in doc.asset_ids():
        for ext in ("jpg", "jpeg", "png"):
            path = (assets_dir or Path()) / f"{asset_id}.{ext}"
            if assets_dir and path.exists():
                found[asset_id] = str(path)
    return found


def render_board(
    scenes: list[BoardScene], out_dir: Path, assets_dir: Path | None = None
) -> list[dict[str, Any]]:
    from app.pipeline.scene_doc import check_scene_doc  # noqa: PLC0415
    from app.pipeline.scene_render import render_scene  # noqa: PLC0415

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / ".gitignore").write_text("*\n")
    rows: list[dict[str, Any]] = []
    for scene in scenes:
        safe = scene.scene_id.replace("/", "_")
        row: dict[str, Any] = {"scene": scene, "safe": safe}
        check = check_scene_doc(scene.doc)
        row["repairs"] = [r.code for r in check.repairs]
        if not check.ok:
            row["refused"] = [f"{e.code} {e.path}" for e in check.errors]
            rows.append(row)
            continue
        try:
            raw = out_dir / f"{safe}.raw.mp4"
            render_scene(check.doc, str(raw), assets=_asset_files(check.doc, assets_dir))
            transparent = check.doc.background.type == "transparent"
            play = out_dir / f"{safe}.mp4"
            _preview(raw, transparent, play)
            raw.unlink()
            row["video"] = play.name
            row["stills"] = _stills(play, check.doc.duration_frames, out_dir / safe)
            row["transparent"] = transparent
            row["frames"] = check.doc.duration_frames
            row["background"] = check.doc.background.type
            row["fonts"] = sorted({n.font for n in _walk_text(check.doc)})
        except Exception as exc:  # noqa: BLE001 - one bad scene must not stop the board
            row["render_error"] = f"{type(exc).__name__}: {exc}"[:300]
        rows.append(row)
        print(f"  {scene.scene_id}: {'ok' if 'video' in row else 'skipped'}", flush=True)
    return rows


def _walk_text(doc: Any) -> list[Any]:
    found: list[Any] = []

    def visit(node: Any) -> None:
        if getattr(node, "type", None) == "text":
            found.append(node)
        for child in getattr(node, "children", None) or []:
            visit(child)

    for node in doc.nodes:
        visit(node)
    return found


def write_page(rows: list[dict[str, Any]], out_dir: Path, title: str) -> Path:
    e = html.escape
    cards = []
    for n, row in enumerate(rows, 1):
        scene: BoardScene = row["scene"]
        meta = " · ".join(f"{k}: {e(str(v))}" for k, v in scene.meta.items() if v not in (None, ""))
        head = (
            f"<div class=num>{n}</div><div><b>{e(scene.scene_id)}</b>"
            f"<div class=idea>{e(scene.title or '')}</div>"
            f"<div class=meta>{meta}</div>"
        )
        if scene.note:
            head += f"<div class=note>{e(scene.note)}</div>"
        head += "</div>"
        if "video" in row:
            tags = f"{row['frames']} frames · bg {row['background']} · {e(', '.join(row['fonts']))}"
            if row["transparent"]:
                tags += " · see-through, over a stand-in plate"
            if row["repairs"]:
                tags += f" · repaired: {e(', '.join(row['repairs']))}"
            stills = "".join(f"<img src='{s}'>" for s in row["stills"])
            body = (
                f"<video src='{row['video']}' controls loop muted playsinline height=420></video>"
                f"<div class=stills>{stills}</div><div class=meta>{tags}</div>"
            )
        elif "refused" in row:
            body = f"<div class=bad>refused by the checker: {e('; '.join(row['refused']))}</div>"
        else:
            body = f"<div class=bad>{e(row.get('render_error', 'not rendered'))}</div>"
        cards.append(f"<section class=card><header>{head}</header>{body}</section>")
    page = f"""<!doctype html><html><head><meta charset=utf-8><title>{e(title)}</title><style>
body{{background:#111;color:#eee;font:15px -apple-system,sans-serif;margin:0;padding:24px}}
h1{{font-size:24px}}.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(900px,1fr));gap:20px}}
.card{{background:#1b1b1d;border:1px solid #333;border-radius:8px;padding:14px}}
header{{display:flex;gap:12px;margin-bottom:10px}}.num{{background:#c7f36b;color:#111;font-weight:700;
border-radius:50%;width:34px;height:34px;display:flex;align-items:center;justify-content:center;flex:none}}
.idea{{color:#ddd}}.meta{{color:#888;font-size:12px;margin-top:4px}}.note{{color:#c7f36b;margin-top:4px}}
.stills{{display:flex;gap:4px;margin-top:8px;overflow-x:auto}}.stills img{{width:{STILL_W // 2}px}}
video{{border-radius:6px;background:#000}}.bad{{color:#ff8a7a}}
</style></head><body><h1>{e(title)}</h1><p>{len(rows)} scenes. Say the numbers you like, hate or
want changed.</p><div class=grid>{"".join(cards)}</div></body></html>"""
    index = out_dir / "index.html"
    index.write_text(page)
    return index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scene_review_board", description=__doc__)
    parser.add_argument("--scenes", action="append", default=[], help="admin scenes JSON")
    parser.add_argument("--docs-dir", action="append", default=[], help="folder of scene JSONs")
    parser.add_argument("--corpus", action="store_true", help="the designer's own corpus")
    parser.add_argument("--plate", default="", help="image to use as the see-through backdrop")
    parser.add_argument("--assets", default="", help="folder of <asset_id>.jpg|png pictures")
    parser.add_argument("--out", default=".scene-board")
    parser.add_argument("--title", default="Scene review board")
    parser.add_argument("--limit", type=int, default=0, help="render at most this many")
    args = parser.parse_args(argv)
    scenes: list[BoardScene] = []
    for path in args.scenes:
        scenes += _scenes_from_admin(Path(path))
    for path in args.docs_dir:
        scenes += _scenes_from_dir(Path(path))
    if args.corpus:
        scenes += _scenes_from_corpus()
    if args.limit:
        scenes = scenes[: args.limit]
    if not scenes:
        print("nothing to render: pass --scenes, --docs-dir or --corpus")
        return 2
    global PLATE_IMAGE  # noqa: PLW0603
    PLATE_IMAGE = args.plate
    out = Path(args.out)
    rows = render_board(scenes, out, Path(args.assets) if args.assets else None)
    index = write_page(rows, out, args.title)
    made = sum(1 for r in rows if "video" in r)
    print(f"{made}/{len(rows)} rendered -> {index}")
    return 0 if made else 1


if __name__ == "__main__":
    sys.exit(main())
