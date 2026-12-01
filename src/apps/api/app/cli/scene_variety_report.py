"""CLI: are designed scenes still varied, or have they drifted to one look? (KRI-1718)

Copies the shape of the intro-scene report (`intro_variety_report.py`). It reads the scene corpus,
describes each scene on four axes (`app/pipeline/scene_variety.py`: layout, palette, part kinds,
motion), and FAILS when one value dominates. Offline: no model, no network.

The corpus is every scene the designer learns from or is replayed with, 20 today:

* the five reference scenes (`prompts/scene_references/`), which are also the English examples
  of the teardowns, so they count once;
* every scene written inline in a teardown (`prompts/scene_teardowns.json`, the Turkish examples);
* the replay cassettes (`tests/fixtures/agent_evals/scene_designer/golden/`), five kinds in English
  and Turkish.

Ways the report could be wrong, and the guard for each (tests/pipeline/test_scene_variety.py):

* V1 one layout takes the corpus. Rule: more than ``LAYOUT_CAP`` (half) of the scenes in one layout
  fails, a plain count: 11 of 20 fails, 10 of 20 passes. No confidence bound, because the corpus is
  fixed data, not a sample, and a bound at n=20 would let 11 of 20 through.
* V2 the layout is read from the words or colours, so re-skinned copies of one scene look varied.
  The layout is geometry only, and the control ``reskinned_layout_takes_11_of_20`` (one scene with
  new words, colours and backgrounds) must fail on layout while its palettes differ.
* V3 every scene is the same scene (``same_scene_20_times``): must fail.
* V4 a corpus too small to judge passes (``one_scene``): a verdict needs ``MIN_SCENES``.
* V5 pooling hides a language: layout is also judged per language with at least
  ``MIN_LANGUAGE_SCENES``; ``turkish_collapses_alone`` (6 of 10 Turkish scenes in one layout, 8 of
  20 pooled) must fail.
* V6 another axis collapses (palette, part kinds, motion): cap ``min(0.85, max(0.5, 2.5/k))`` for
  ``k`` values seen, as the intro report; the three most common looks may cover at most
  ``TOP3_CAP``.
* V7 the gate is blind: a control that passes exits 1, and so does the boundary case
  ``layout_10_of_20`` if it fails (the bar is "more than half", not "half").
* V8 a corpus scene the checker refuses is described anyway: it is listed under ``invalid`` and
  fails the report.

The montage needs the scene renderer (Deno and the CanvasKit cache: the prod image or a dev
machine). The API test job has neither, so there the report records ``rendered: false`` with the
reason and judges the documents alone. Where it renders, it makes each scene's MP4 as the make path
does (`render_scene`, then `frames_from_video`), reads its three frames with the frame check's
free pixel half (`app/pipeline/scene_frames.py`) and lists any
finding under ``pixel_check``: a healthy corpus should have none.

Run:

    cd src/apps/api && python -m app.cli.scene_variety_report [--out .scene-variety] [--no-render]

Outputs ``report.json`` and, when rendered, ``montage.png`` (three frames per scene, labelled with
its layout). Exit 0 when the corpus passes, every must-fail control fails and the boundary passes.
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

# The CLI reads no secrets; importing the renderer's settings just needs these to exist.
os.environ.setdefault("STORAGE_BUCKET", "scene-variety")
os.environ.setdefault("STORAGE_PROVIDER", "gcs")
os.environ.setdefault("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/nova")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.pipeline import scene_frames  # noqa: E402
from app.pipeline import scene_variety as sv  # noqa: E402
from app.pipeline.scene_doc import SceneDoc, check_scene_doc  # noqa: E402

API_ROOT = Path(__file__).resolve().parents[2]
REFERENCES = API_ROOT / "prompts" / "scene_references"
TEARDOWNS = API_ROOT / "prompts" / "scene_teardowns.json"
CASSETTES = API_ROOT / "tests" / "fixtures" / "agent_evals" / "scene_designer" / "golden"
FONT = API_ROOT / "assets" / "fonts" / "Inter-Bold.ttf"
DEFAULT_OUT = ".scene-variety"
RENDER_SCALE = 0.25
TILE = (135, 240)


@dataclass(frozen=True)
class CorpusScene:
    scene_id: str
    language: str
    source: str
    doc: SceneDoc


def load_corpus(
    *, references: Path = REFERENCES, teardowns: Path = TEARDOWNS, cassettes: Path = CASSETTES
) -> tuple[list[CorpusScene], list[dict[str, Any]]]:
    """Every corpus scene, checked; and the ones the checker refuses (V8)."""
    raw: list[tuple[str, str, str, Any]] = [
        (f"reference/{path.stem}", "en", "reference", json.loads(path.read_text()))
        for path in sorted(references.glob("*.json"))
    ]
    for teardown in json.loads(teardowns.read_text())["teardowns"]:
        for language, example in sorted(teardown["examples"].items()):
            if "scene" in example:
                raw.append(
                    (
                        f"teardown/{teardown['id']}/{language}",
                        language,
                        "teardown",
                        example["scene"],
                    )
                )
    for path in sorted(cassettes.glob("*.json")):
        fixture = json.loads(path.read_text())
        answer = json.loads(fixture["raw_text"])
        raw.append(
            (f"cassette/{path.stem}", fixture["meta"]["language"], "cassette", answer["scene"])
        )
    scenes, invalid = [], []
    for scene_id, language, source, document in raw:
        check = check_scene_doc(document)
        if check.ok and check.doc is not None:
            scenes.append(CorpusScene(scene_id, language, source, check.doc))
        else:
            invalid.append({"scene_id": scene_id, "errors": [e.code for e in check.errors]})
    return scenes, invalid


def describe(scenes: list[CorpusScene]) -> list[sv.SceneFeatures]:
    return [
        sv.scene_features(s.doc, scene_id=s.scene_id, language=s.language, source=s.source)
        for s in scenes
    ]


# --- controls --------------------------------------------------------------------------------

_SKINS = (
    ({"type": "solid", "color": "#2B0B3F"}, "#7CF29A", "#FFFFFF"),
    ({"type": "gradient", "colors": ["#04263B", "#0B4F6C"], "angle": 120}, "#FF8FAB", "#FFFFFF"),
    (
        {"type": "field", "pattern": "grid", "color": "#1C1C1C", "ink": "#FFFFFF"},
        "#4DD0FF",
        "#F5F5F5",
    ),
    ({"type": "solid", "color": "#3D0C02"}, "#FFC857", "#FFFFFF"),
    ({"type": "gradient", "colors": ["#0F3D2E", "#14213D"], "angle": 45}, "#E0AAFF", "#FFFFFF"),
)
_WORDS = (
    ("Train fares", "of riders pay full price"),
    ("Coffee math", "spent on lattes each year"),
    ("Sleep debt", "of nights under seven hours"),
    ("Gym streak", "workouts since January"),
    ("Book club", "pages read this month"),
)


def reskin(doc: SceneDoc, index: int) -> SceneDoc:
    """The same composition with other words, numbers, colours and background (V2's control).
    Built from the big-number reference: a kicker over a counted value and its label."""
    background, accent, ink = _SKINS[index % len(_SKINS)]
    kicker, label = _WORDS[index % len(_WORDS)]
    raw = copy.deepcopy(doc.model_dump(mode="json"))
    raw["background"] = background
    for node in raw["nodes"]:
        if node["type"] == "text":
            node.update(text=kicker, color=accent)
        elif node["type"] == "big_number":
            node.update(value=12 + 7 * index, label=label, color=ink, label_color=ink)
    check = check_scene_doc(raw)
    assert check.doc is not None, [e.code for e in check.errors]
    return check.doc


def _replace_scenes(
    corpus: list[CorpusScene], victims: list[CorpusScene], template: SceneDoc
) -> list[CorpusScene]:
    ids = {victim.scene_id for victim in victims}
    out, n = [], 0
    for scene in corpus:
        if scene.scene_id in ids:
            out.append(replace(scene, doc=reskin(template, n)))
            n += 1
        else:
            out.append(scene)
    return out


def _with_layout(
    corpus: list[CorpusScene], template: SceneDoc, target: int, *, language: str | None
):
    """Re-skin scenes outside the template's layout until ``target`` share it."""
    features = {f.scene_id: f for f in describe(corpus)}
    layout = describe([CorpusScene("t", "en", "t", template)])[0].layout
    have = sum(
        1 for f in features.values() if f.layout == layout and (language in (None, f.language))
    )
    others = [
        s
        for s in corpus
        if features[s.scene_id].layout != layout and language in (None, s.language)
    ]
    # Alternate languages so a pooled control does not also collapse one language.
    seen: dict[str, int] = {}
    rank = []
    for scene in others:
        seen[scene.language] = seen.get(scene.language, 0) + 1
        rank.append(seen[scene.language])
    others = [scene for _rank, _i, scene in sorted(zip(rank, range(len(others)), others))]
    return _replace_scenes(corpus, others[: max(0, target - have)], template), layout


def controls(corpus: list[CorpusScene]) -> list[dict[str, Any]]:
    """Each control is a corpus and the verdict it must get: ``fail`` (the gate sees a collapse)
    or ``pass`` (the boundary of the ticket's bar)."""
    template = next(s.doc for s in corpus if s.scene_id == "reference/big_number")
    eleven, layout = _with_layout(corpus, template, 11, language=None)
    ten, _ = _with_layout(corpus, template, 10, language=None)
    turkish, _ = _with_layout(corpus, template, 6, language="tr")
    cases = [
        (
            "same_scene_20_times",
            [replace(corpus[0], scene_id=f"copy/{i}") for i in range(20)],
            "fail",
            "V3",
        ),
        ("one_scene", corpus[:1], "fail", "V4"),
        ("reskinned_layout_takes_11_of_20", eleven, "fail", "V1 V2"),
        ("turkish_collapses_alone", turkish, "fail", "V5"),
        ("layout_10_of_20", ten, "pass", "V7"),
    ]
    out = []
    for name, scenes, expected, guards in cases:
        features = describe(scenes)
        verdict = sv.judge_corpus(features)
        got = "pass" if not verdict["failures"] else "fail"
        out.append(
            {
                "name": name,
                "guards": guards,
                "expected": expected,
                "got": got,
                "ok": got == expected,
                "n": len(scenes),
                "layout_share": round(
                    sum(1 for f in features if f.layout == layout) / max(len(features), 1), 3
                ),
                "palettes": len({f.palette for f in features}),
                "failures": verdict["failures"],
            }
        )
    return out


# --- rendering -------------------------------------------------------------------------------


def render_frames(doc: SceneDoc) -> list[tuple[int, bytes]]:
    """The frame check's three frames as the make path will take them: `render_scene` to an
    MP4 at the worker's size, then `frames_from_video`. Raises `SceneRenderError` where the
    renderer is missing."""
    from app.pipeline.scene_render import render_scene  # noqa: PLC0415
    from app.services.scene_frame_check import frames_from_video  # noqa: PLC0415

    with tempfile.TemporaryDirectory(prefix="scene_variety_") as tmp:
        video = os.path.join(tmp, "scene.mp4")
        render_scene(doc, video)
        return frames_from_video(video, doc)


def _label_font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.truetype(str(FONT), size)
    except OSError:
        return ImageFont.load_default()


def build_montage(rows: list[tuple[sv.SceneFeatures, list[bytes]]], out_png: Path) -> None:
    per_row, gap, label_h = 4, 12, 44
    cell_w = TILE[0] * 3 + 4 * 2
    cols = min(per_row, len(rows))
    lines = (len(rows) + per_row - 1) // per_row
    sheet = Image.new(
        "RGB",
        (cols * cell_w + (cols + 1) * gap, lines * (TILE[1] + label_h) + (lines + 1) * gap),
        (24, 24, 27),
    )
    draw = ImageDraw.Draw(sheet)
    small, tiny = _label_font(13), _label_font(11)
    for index, (features, jpegs) in enumerate(rows):
        x = gap + (index % per_row) * (cell_w + gap)
        y = gap + (index // per_row) * (TILE[1] + label_h + gap)
        for k, jpeg in enumerate(jpegs):
            tile = Image.open(io.BytesIO(jpeg)).convert("RGB").resize(TILE)
            sheet.paste(tile, (x + k * (TILE[0] + 4), y))
        draw.text((x, y + TILE[1] + 4), features.scene_id, fill=(235, 235, 235), font=small)
        draw.text((x, y + TILE[1] + 22), features.layout, fill=(160, 200, 255), font=tiny)
    sheet.save(out_png)


# --- run -------------------------------------------------------------------------------------


def run(*, out_dir: str, render: bool = True) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # Ignore the folder from inside: an edit to the repo's .gitignore selects every CI suite.
    (out / ".gitignore").write_text("*\n")
    corpus, invalid = load_corpus()
    features = describe(corpus)
    verdict = sv.judge_corpus(features)
    control_rows = controls(corpus)
    report: dict[str, Any] = {
        "corpus": {
            "n": len(corpus),
            "by_source": {
                source: sum(1 for s in corpus if s.source == source)
                for source in sorted({s.source for s in corpus})
            },
            "by_language": {
                lang: sum(1 for s in corpus if s.language == lang)
                for lang in sorted({s.language for s in corpus})
            },
            "invalid": invalid,
        },
        "rules": {
            "layout_cap": sv.LAYOUT_CAP,
            "top3_cap": sv.TOP3_CAP,
            "min_scenes": sv.MIN_SCENES,
            "min_language_scenes": sv.MIN_LANGUAGE_SCENES,
        },
        "scenes": [asdict(f) for f in features],
        "verdict": verdict,
        "controls": control_rows,
        "rendered": False,
    }
    if invalid:
        verdict["failures"].append(
            {"stratum": "all", "axis": "*", "check": "invalid", "detail": f"{len(invalid)} refused"}
        )
    if render:
        report.update(_render_section(corpus, features, out))
    else:
        report["render_skipped"] = "--no-render"
    failed_controls = [c["name"] for c in control_rows if not c["ok"]]
    report["ok"] = (
        not verdict["failures"] and not failed_controls and not report.get("pixel_failures")
    )
    report["failed_controls"] = failed_controls
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


def _render_section(
    corpus: list[CorpusScene], features: list[sv.SceneFeatures], out: Path
) -> dict[str, Any]:
    from app.pipeline.scene_render import SceneRenderError  # noqa: PLC0415

    rows, pixel_rows = [], []
    try:
        for scene, feature in zip(corpus, features, strict=True):
            frames = render_frames(scene.doc)
            pixels = scene_frames.read_frames(scene.doc, frames)
            pixel_rows.append(
                {
                    "scene_id": scene.scene_id,
                    "frames": [f for f, _ in frames],
                    "texts_judged": [len(r.texts_judged) for r in pixels.frames],
                    "findings": [asdict(f) for f in pixels.findings],
                }
            )
            rows.append((feature, [jpeg for _, jpeg in frames]))
    except SceneRenderError as exc:
        return {"rendered": False, "render_skipped": f"scene renderer unavailable: {exc}"[:300]}
    build_montage(rows, out / "montage.png")
    failures = [row for row in pixel_rows if row["findings"]]
    return {
        "rendered": True,
        "montage": "montage.png",  # next to report.json
        "pixel_check": pixel_rows,
        "pixel_failures": [row["scene_id"] for row in failures],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scene_variety_report",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--no-render", action="store_true", help="documents only; no montage")
    args = parser.parse_args(argv)
    report = run(out_dir=args.out, render=not args.no_render)
    verdict = report["verdict"]
    print(f"scenes: {report['corpus']['n']}  looks: {verdict.get('looks', {})}")
    for row in verdict["axes"]:
        mark = "ok  " if row["ok"] else "FAIL"
        print(
            f"  {mark} {row['stratum']:>3} {row['axis']:<8} top {row['share']:.0%} ({row['top']})"
        )
    for control in report["controls"]:
        mark = "ok  " if control["ok"] else "FAIL"
        expected, got = control["expected"], control["got"]
        print(f"  {mark} control {control['name']}: expected {expected}, got {got}")
    if report["rendered"]:
        findings = report["pixel_failures"] or "none"
        print(f"montage: {args.out}/montage.png; pixel findings: {findings}")
    else:
        print(f"not rendered: {report['render_skipped']}")
    print("PASS" if report["ok"] else "FAIL", f"{args.out}/report.json")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
