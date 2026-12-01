"""How varied are designed scenes? Features of a `SceneDoc` and the corpus verdict (KRI-1718).

Pure data: no renderer, no settings, no network, so the API test job (no Deno) can run it. The
CLI that loads the corpus, runs the controls and draws the montage is
`app/cli/scene_variety_report.py`; the reasons for every rule are in its docstring.

A scene is read on four axes, each from the checked document after parts and groups expand
(`compile_primitives`), at its settled frame (the latest frame where the most is on screen):

* ``layout``: geometry only, so words, colours and a few units of jitter never change it. The
  content is cut into vertical blocks (ink boxes that overlap or sit within ``BLOCK_GAP`` of each
  other on the y axis), then the signature is the block count, how many columns the largest block
  splits into, where the visual mass sits (top, middle or low third of the content area) and
  whether one block dominates (``HERO_SHARE`` of the content height). A part kind is never read.
* ``palette``: background kind, its tone (dark, mid or light by luminance) and the hue family of
  the strongest accent (the most saturated non-neutral fill or ink on screen).
* ``parts``: the ready-made part kinds the scene uses, or ``primitives`` when it uses none.
* ``motion``: which entrance moves the scene uses (fade, slide, pop, draw-on, count, turn), as a
  set, read from every primitive's per-frame track.
"""

from __future__ import annotations

import colorsys
import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from app.pipeline.scene_doc import (
    CANVAS_H,
    CANVAS_W,
    CAPTION_ZONE_TOP,
    SAFE_TOP,
    ArrowNode,
    CircleNode,
    FieldBackground,
    GradientBackground,
    LineNode,
    PathNode,
    PictureBackground,
    PictureNode,
    RectNode,
    SceneDoc,
    ScenePrimitive,
    SolidBackground,
    TextNode,
    compile_primitives,
    device_box,
    relative_luminance,
)
from app.pipeline.scene_frames import on_screen, settled_frame

AXES = ("layout", "palette", "parts", "motion")
LOOK_KEY = ("layout", "palette", "motion")
HEADER_GAP = 40.0  # design units of clear space under a text line before it reads as a header
HEADER_DEPTH = 0.3  # a header ends in the top 30 percent of the content area
ROW_GAP = 12.0
COLUMN_GAP = 8.0
COLUMN_MIN_W = CANVAS_W / 4
DIAGRAM_SHARE = 0.15  # of the content area, for one shape that is not text
MOVE_EPS = 6.0  # design units of travel before a track counts as a slide

# The verdict. LAYOUT_CAP is the ticket's bar: more than half of the scenes in one layout fails.
LAYOUT_CAP = 0.5
TOP3_CAP = 0.75  # five scene kinds in equal shares already put 60 percent in the top three looks
MIN_SCENES = 10
MIN_LANGUAGE_SCENES = 6

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class SceneFeatures:
    scene_id: str
    language: str
    source: str
    layout: str
    palette: str
    parts: str
    motion: str
    settled_frame: int

    def axis(self, name: str) -> str:
        return str(getattr(self, name))

    @property
    def look(self) -> str:
        return " / ".join(self.axis(axis) for axis in LOOK_KEY)


# --- features --------------------------------------------------------------------------------


def _local_corners(node: Any) -> list[tuple[float, float]]:
    if isinstance(node, TextNode):
        pad = node.backing.padding if node.backing else 0.0
        half_w, half_h = node.width / 2 + pad, node.box_height / 2 + pad
    elif isinstance(node, RectNode | PictureNode):
        half_w, half_h = node.width / 2, node.height / 2
    elif isinstance(node, CircleNode):
        half_w = half_h = node.radius
    elif isinstance(node, LineNode | ArrowNode | PathNode):
        width = node.stroke_width if isinstance(node, PathNode) else node.width
        xs = [p[0] for p in node.points]
        ys = [p[1] for p in node.points]
        pad = width / 2
        return [
            (min(xs) - pad, min(ys) - pad),
            (max(xs) + pad, min(ys) - pad),
            (max(xs) + pad, max(ys) + pad),
            (min(xs) - pad, max(ys) + pad),
        ]
    else:  # pragma: no cover - every primitive type is listed above
        raise TypeError(type(node).__name__)
    return [(-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h)]


def _clip(box: Box) -> Box | None:
    x0, y0, x1, y1 = (
        max(box[0], 0.0),
        max(box[1], 0.0),
        min(box[2], CANVAS_W),
        min(box[3], CANVAS_H),
    )
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def ink_boxes(primitives: Sequence[ScenePrimitive], frame: int) -> list[tuple[Any, Box]]:
    """Device boxes (design units, clipped to the canvas) of what is on screen at ``frame``."""
    out = []
    for primitive in primitives:
        if not on_screen(primitive, frame):
            continue
        box = _clip(device_box(primitive.matrices[frame], _local_corners(primitive.node)))
        if box is not None:
            out.append((primitive.node, box))
    return out


def _intervals(spans: Iterable[tuple[float, float]], gap: float) -> list[tuple[float, float]]:
    merged: list[list[float]] = []
    for low, high in sorted(spans):
        if merged and low <= merged[-1][1] + gap:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    return [(low, high) for low, high in merged]


def layout_signature(nodes_and_boxes: Sequence[tuple[Any, Box]]) -> str:
    """Header or not, then the body's arrangement, then where the mass sits. Geometry only."""
    content_h = CAPTION_ZONE_TOP - SAFE_TOP
    ordered = sorted(nodes_and_boxes, key=lambda item: item[1][1])
    body = list(ordered)
    header = False
    first_node, first_box = ordered[0]
    rest = ordered[1:]
    if (
        isinstance(first_node, TextNode)
        and rest
        and min(box[1] for _node, box in rest) - first_box[3] >= HEADER_GAP
        and (first_box[3] - SAFE_TOP) / content_h <= HEADER_DEPTH
    ):
        header, body = True, rest
    boxes = [box for _node, box in body]
    rows = _intervals(((b[1], b[3]) for b in boxes), ROW_GAP)
    widest_row = max(rows, key=lambda span: span[1] - span[0])
    # Only blocks a quarter of the canvas wide or more can make a column: a badge or a "vs"
    # disc sits across or beside columns without being one.
    in_row = [
        b
        for b in boxes
        if b[1] >= widest_row[0] - 1e-6
        and b[3] <= widest_row[1] + 1e-6
        and COLUMN_MIN_W <= b[2] - b[0] < 0.8 * CANVAS_W
    ]
    columns = len(_intervals(((b[0], b[2]) for b in in_row), COLUMN_GAP))
    content_area = CANVAS_W * content_h
    shape = any(
        not isinstance(node, TextNode)
        and (box[2] - box[0]) * (box[3] - box[1]) / content_area >= DIAGRAM_SHARE
        for node, box in body
    )
    if columns >= 2:
        arrangement = "split"
    elif len(rows) >= 3:
        arrangement = "rows"
    elif shape:
        arrangement = "diagram"
    else:
        arrangement = "stack"
    areas = [(b[2] - b[0]) * (b[3] - b[1]) for _node, b in ordered]
    mass_y = sum(
        ((b[1] + b[3]) / 2) * a for (_node, b), a in zip(ordered, areas, strict=True)
    ) / sum(areas)
    third = (mass_y - SAFE_TOP) / content_h
    mass = "high" if third < 1 / 3 else "mid" if third < 2 / 3 else "low"
    return f"{'header + ' if header else ''}{arrangement} · mass {mass}"


def tone(colors: Sequence[str]) -> str:
    """Dark, mid or light by mean relative luminance."""
    luminance = sum(relative_luminance(color) for color in colors) / len(colors)
    return "dark" if luminance < 0.08 else "light" if luminance > 0.45 else "mid"


def _hue_family(color: str) -> str | None:
    red, green, blue = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    hue, lightness, saturation = colorsys.rgb_to_hls(red, green, blue)
    if saturation < 0.35 or not 0.12 < lightness < 0.92:
        return None
    degrees = hue * 360
    for limit, name in ((20, "red"), (50, "orange"), (70, "yellow"), (170, "green"), (200, "cyan")):
        if degrees < limit:
            return name
    return "blue" if degrees < 260 else "purple" if degrees < 320 else "red"


def _node_colors(node: Any) -> list[str]:
    names = ("color", "fill", "stroke")
    return [value for name in names if isinstance(value := getattr(node, name, None), str)]


def _saturation(color: str) -> float:
    red, green, blue = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return colorsys.rgb_to_hls(red, green, blue)[2]


def palette_signature(doc: SceneDoc, on_screen: Sequence[Any]) -> str:
    background = doc.background
    if isinstance(background, SolidBackground):
        kind, shade = "solid", tone([background.color])
    elif isinstance(background, GradientBackground):
        kind, shade = "gradient", tone(background.colors)
    elif isinstance(background, FieldBackground):
        kind, shade = f"field-{background.pattern}", tone([background.color])
    elif isinstance(background, PictureBackground):
        kind, shade = "picture", "dark" if background.dim >= 0.5 else "mid"
    else:  # pragma: no cover
        raise TypeError(type(background).__name__)
    accents = [c for node in on_screen for c in _node_colors(node) if _hue_family(c) is not None]
    accent = _hue_family(max(accents, key=_saturation)) if accents else "neutral"
    return f"{kind} {shade} · {accent}"


def parts_signature(doc: SceneDoc) -> str:
    kinds = sorted({node.type for node in doc.nodes if node.type in _PART_TYPES})
    return "+".join(kinds) if kinds else "primitives"


_PART_TYPES = frozenset({"pitch", "list", "big_number", "route", "comparison"})


def _moves(primitive: ScenePrimitive) -> set[str]:
    moves: set[str] = set()
    opacity, draw = primitive.opacity, primitive.draw
    if max(opacity) - min(opacity) > 0.3:
        moves.add("fade")
    if max(draw) - min(draw) > 0.3:
        moves.add("count" if getattr(primitive.node, "counter", None) else "draw")
    xs = [m[4] for m in primitive.matrices]
    ys = [m[5] for m in primitive.matrices]
    if max(xs) - min(xs) > MOVE_EPS or max(ys) - min(ys) > MOVE_EPS:
        moves.add("slide")
    scales = [math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) for m in primitive.matrices]
    if max(scales) - min(scales) > 0.15:
        moves.add("pop")
    turns = [math.degrees(math.atan2(m[1], m[0])) for m in primitive.matrices]
    if max(turns) - min(turns) > 5:
        moves.add("turn")
    return moves


def motion_signature(primitives: Sequence[ScenePrimitive]) -> str:
    moves = set().union(*(_moves(p) for p in primitives)) if primitives else set()
    return "+".join(sorted(moves)) if moves else "still"


def scene_features(doc: SceneDoc, *, scene_id: str, language: str, source: str) -> SceneFeatures:
    primitives = compile_primitives(doc)
    frame = settled_frame(primitives, doc.duration_frames)
    on_screen = ink_boxes(primitives, frame)
    return SceneFeatures(
        scene_id=scene_id,
        language=language,
        source=source,
        layout=layout_signature(on_screen) if on_screen else "empty",
        palette=palette_signature(doc, [node for node, _box in on_screen]),
        parts=parts_signature(doc),
        motion=motion_signature(primitives),
        settled_frame=frame,
    )


# --- the verdict -----------------------------------------------------------------------------


def cap_for(axis: str, options: int) -> float:
    """The most one value may take of a stratum. Layout is the ticket's fixed bar."""
    if axis == "layout":
        return LAYOUT_CAP
    return min(0.85, max(0.5, 2.5 / max(options, 1)))


def _failure(stratum: str, axis: str, check: str, detail: str, **data: Any) -> dict[str, Any]:
    return {"stratum": stratum, "axis": axis, "check": check, "detail": detail, **data}


def judge_axis(scenes: Sequence[SceneFeatures], axis: str, stratum: str) -> dict[str, Any]:
    counts = Counter(scene.axis(axis) for scene in scenes)
    top, hits = counts.most_common(1)[0]
    share = hits / len(scenes)
    cap = cap_for(axis, len(counts))
    return {
        "stratum": stratum,
        "axis": axis,
        "n": len(scenes),
        "distinct": len(counts),
        "top": top,
        "top_count": hits,
        "share": round(share, 3),
        "cap": round(cap, 3),
        "ok": share <= cap,
        "counts": dict(counts.most_common()),
    }


def judge_corpus(scenes: Sequence[SceneFeatures]) -> dict[str, Any]:
    """Verdict over a corpus. Plain counts (no confidence bound): the corpus is fixed data, and
    the ticket's bar is an exact one (11 of 20 in one layout fails, 10 of 20 passes)."""
    failures: list[dict[str, Any]] = []
    if len(scenes) < MIN_SCENES:
        failures.append(
            _failure(
                "all",
                "*",
                "too_small",
                f"{len(scenes)} scenes; a variety verdict needs at least {MIN_SCENES}",
            )
        )
        return {"n": len(scenes), "axes": [], "failures": failures}
    if len({scene.scene_id for scene in scenes}) != len(scenes):
        failures.append(_failure("all", "*", "duplicate_id", "two scenes share an id"))
    axes = [judge_axis(scenes, axis, "all") for axis in AXES]
    by_language: dict[str, list[SceneFeatures]] = {}
    for scene in scenes:
        by_language.setdefault(scene.language, []).append(scene)
    for language, group in sorted(by_language.items()):
        if len(group) >= MIN_LANGUAGE_SCENES:
            axes.append(judge_axis(group, "layout", language))
    for row in axes:
        if not row["ok"]:
            failures.append(
                _failure(
                    row["stratum"],
                    row["axis"],
                    "dominance",
                    f"{row['top_count']} of {row['n']} scenes share {row['axis']} "
                    f"'{row['top']}' (cap {row['cap']:.0%})",
                    share=row["share"],
                )
            )
    looks = Counter(scene.look for scene in scenes)
    top3 = sum(count for _look, count in looks.most_common(3)) / len(scenes)
    if top3 > TOP3_CAP:
        failures.append(
            _failure(
                "all",
                "look",
                "collapse",
                f"the three most common looks cover {top3:.0%} of scenes (cap {TOP3_CAP:.0%})",
                share=round(top3, 3),
            )
        )
    return {
        "n": len(scenes),
        "axes": axes,
        "looks": {"distinct": len(looks), "top3_share": round(top3, 3)},
        "failures": failures,
    }
