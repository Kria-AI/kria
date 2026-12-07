"""Build a spoken, offline fixture for DevicePhotoRenderE2ETests/testSavedPicturesLandOnTheirWords.

Run with the API venv on macOS and an output directory. Set TEST_RUNNER_KRIA_E2E_DIR
to that directory for xcodebuild. No model calls or private footage.
"""

import json
import runpy
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw

helpers = runpy.run_path(str(Path(__file__).with_name("phone-photo-render-e2e.py")))
from app.services.visual_library_placement import match_visuals

out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)
ffmpeg = helpers["_ffmpeg"]
bindings, files, assets, speech = [], {}, [], []
for index, (name, color) in enumerate(
    [("red circle", "red"), ("green square", "lime"), ("green circle", "lime")]
):
    path = out / (name + ".png")
    image = Image.new("RGBA", (400, 400))
    draw = ImageDraw.Draw(image)
    draw_method = draw.ellipse if "circle" in name else draw.rectangle
    draw_method((0, 0, 399, 399), fill=color)
    image.save(path)
    sha, size = helpers["_fingerprint"](path)
    binding = helpers["PhoneVisualBinding"](
        media_id=str(uuid4()),
        gcs_path="users/owner/pool/" + path.name,
        generation="202",
        sha256=sha,
        byte_count=size,
    )
    bindings.append(binding)
    files[binding.render_asset().id] = path.name
    assets.append(
        {"id": binding.media_id, "kind": "image", "analysis": {"subject": name}}
    )
    if index < 2:
        subprocess.run(["say", "-o", str(out / f"line{index}.aiff"), name], check=True)
        start = [1, 5][index]
        words = [
            {"quote": w, "start_s": start + i * 0.24, "end_s": start + (i + 1) * 0.24}
            for i, w in enumerate(name.split())
        ]
        speech.append(
            {
                "kind": "speech",
                "reference_id": f"speech-{index}",
                "quote": name,
                "words": words,
                "start_s": start,
                "end_s": words[-1]["end_s"],
            }
        )
video = out / "video.mp4"
ffmpeg(
    "-f",
    "lavfi",
    "-i",
    "color=c=blue:s=540x960:r=30:d=9",
    "-i",
    str(out / "line0.aiff"),
    "-i",
    str(out / "line1.aiff"),
    "-filter_complex",
    "[1:a]adelay=1000:all=1[a];[2:a]adelay=5000:all=1[b];[a][b]amix=inputs=2,apad=whole_dur=9[voice]",
    "-map",
    "0:v",
    "-map",
    "[voice]",
    "-t",
    "9",
    "-c:v",
    "libx264",
    "-pix_fmt",
    "yuv420p",
    "-c:a",
    "aac",
    str(video),
)
sha, size = helpers["_fingerprint"](video)
source = helpers["PhoneSourceBinding"](
    media_id="analysis-proxy-spoken-shapes.mp4",
    proxy_path="users/owner/creation/analysis-proxy-spoken-shapes.mp4",
    generation="101",
    original=helpers["OriginalMediaDescriptor"](
        sha256=sha, byte_count=size, duration_s=9, width=540, height=960, has_audio=True
    ),
)
ids = [a["id"] for a in assets]
rows, reasons = match_visuals(
    ids,
    assets,
    speech,
    anchors={ids[0]: "red circle"},
    duration=9,
    occupied=[],
    capacity=20,
    semantic=None,
)
assert reasons == {ids[2]: "no_match"}
moment = helpers["_moment"](
    "take",
    0,
    9,
    media_id=source.media_id,
    lane="clip",
    kind="video",
    gcs_path=source.proxy_path,
    generation=source.generation,
    source_start_s=0,
    source_end_s=9,
)
plan = helpers["_plan"]([moment], [source.media_id], source_audio=True)
plan.editor_visual_blocks = [
    {
        "id": str(r.id),
        "kind": "media",
        "asset_id": r.asset_id,
        "src_gcs_path": bindings[ids.index(r.asset_id)].gcs_path,
        "media_kind": "image",
        "start_s": r.start_s,
        "end_s": r.end_s,
        "display_mode": "overlay",
        "x_frac": r.x_frac,
        "y_frac": r.y_frac,
        "scale": r.scale,
        "z": i + 1,
        "transform": {"fit_mode": "contain", "focal_x": 0.5, "focal_y": 0.5, "zoom": 1},
    }
    for i, r in enumerate(rows)
]
features = [
    *helpers["VERIFIED"],
    "stillImages",
    "visualBlocks",
    "alphaOverlay",
    "visualVideos",
    "sourceCrop",
]
helpers["settings"].phone_render_verified_features = features
status, recipe = helpers["_status"](
    plan, (source,), tuple(bindings), allow_editor_media=True
)
(out / "spoken-shapes.json").write_text(json.dumps(status))
(out / "e2e.json").write_text(
    json.dumps(
        {
            "video_media_id": source.media_id,
            "visual_files": files,
            "verified_features": features,
        }
    )
)

# Start with the second use of the very same source, then replace only that use.
# Apply Fade to both uses; their distinct identities, source paths and timing survive compilation.
from copy import deepcopy

original = deepcopy(plan.editor_visual_blocks[0])
second = deepcopy(original)
second.update(id=str(uuid4()), start_s=5.0, end_s=7.4)
second.update(asset_id=ids[1], src_gcs_path=bindings[1].gcs_path)
for block in [original, second]:
    block["editor_style"] = {"fit_mode": "contain", "animation": {"entrance": "fade"}}
plan.editor_visual_blocks = [original, second]
versioned, _ = helpers["_status"](plan, (source,), tuple(bindings), allow_editor_media=True)
(out / "visual-uses.json").write_text(json.dumps(versioned))


# Two uses of each source. A wrong crop or a lost video in-point changes the sampled color.
photo = out / "split.png"
img = Image.new("RGB", (400, 400), "red")
img.paste("lime", (200, 0, 400, 400))
img.save(photo)
movie = out / "split-time.mp4"
ffmpeg("-f", "lavfi", "-i", "color=c=red:s=400x400:r=30:d=2", "-f", "lavfi", "-i",
       "color=c=cyan:s=400x400:r=30:d=2", "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", str(movie))
blocks = []
for path, kind, starts in [(photo, "image", (1, 3)), (movie, "video", (5, 7))]:
    sha, size = helpers["_fingerprint"](path)
    source_fields = {"duration_s": 4, "width": 400, "height": 400} if kind == "video" else {}
    binding = helpers["PhoneVisualBinding"](media_id=str(uuid4()), kind=kind, gcs_path="users/owner/pool/" + path.name,
                                            generation="203", sha256=sha, byte_count=size, **source_fields)
    bindings.append(binding)
    files[binding.render_asset().id] = path.name
    for use, start in enumerate(starts):
        block = {**original, "id": str(uuid4()), "asset_id": binding.media_id, "src_gcs_path": binding.gcs_path,
                 "media_kind": kind, "start_s": start, "end_s": start + 1, "x_frac": 0.5, "y_frac": 0.3, "scale": 0.35}
        if kind == "image" and use:
            block["source_crop"] = {"x": 0.5, "y": 0, "width": 0.5, "height": 1}
        if kind == "video":
            block.update(source_duration_s=4, trim_start_s=2 * use, trim_end_s=2 * use + 1)
        blocks.append(block)
plan.editor_visual_blocks = blocks
edited, _ = helpers["_status"](plan, (source,), tuple(bindings), allow_editor_media=True)
(out / "crop-trim.json").write_text(json.dumps(edited))
manifest = json.loads((out / "e2e.json").read_text())
manifest["visual_files"] = files
(out / "e2e.json").write_text(json.dumps(manifest))
