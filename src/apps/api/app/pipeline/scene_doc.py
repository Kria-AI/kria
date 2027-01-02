"""Generated scenes: the scene document, its checker, and its compiler to timed primitives.

A scene is data, never code: a background plus nodes with keyframes, drawn by the server
renderer (`app.pipeline.scene_render`). The contract and the failure list live in
docs/pipelines/generated-scenes.md. This module imports no settings, storage or renderer so
an agent can build and check documents without the worker environment.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from app.pipeline import font_coverage
from app.pipeline.canvas import LANDSCAPE, PORTRAIT, Canvas
from app.services.editor_limits import EDITOR_MAX_TIMELINE_S

SCENE_FPS = 30
CANVAS_W = 1080
CANVAS_H = 1920
MIN_SCENE_FRAMES = 60
MIN_RENDER_S = MIN_SCENE_FRAMES / SCENE_FPS
# Reject impossible documents before allocating per-frame tracks. Scenes have no
# separate duration ceiling beyond the editor timeline they are rendered into.
MAX_SCENE_S = EDITOR_MAX_TIMELINE_S
MAX_SCENE_FRAMES = SCENE_FPS * MAX_SCENE_S
MAX_PRIMITIVES = 96
MAX_TEXT_PRIMITIVES = 24
MAX_GROUP_DEPTH = 3
MAX_PATH_POINTS = 200
MIN_TEXT_PX = 36.0
LARGE_TEXT_PX = 64.0
MIN_CONTRAST = 4.5
MIN_CONTRAST_LARGE = 3.0
SAFE_X = 54.0
SAFE_TOP = 96.0
# Captions keep running over a scene that covers the creator's words; mirrors
# phone_subtitled_lanes.CAPTION_BAND_TOP_FRAC (guarded by test_scene_doc).
CAPTION_ZONE_TOP_FRAC = 0.62
CAPTION_ZONE_TOP = CAPTION_ZONE_TOP_FRAC * CANVAS_H


def safe_top(canvas: Canvas) -> float:
    """The same share of the height on both shapes."""
    return SAFE_TOP * canvas.height / CANVAS_H


def caption_zone_top(canvas: Canvas) -> float:
    return CAPTION_ZONE_TOP_FRAC * canvas.height


VISIBLE_OPACITY = 0.02
READABLE_OPACITY = 0.6
DEFAULT_FONT = "Inter"
BLACK = "#000000"
WHITE = "#FFFFFF"

Easing = Literal[
    "linear", "ease-in-cubic", "ease-out-cubic", "ease-in-out-cubic", "ease-out-back", "hold"
]
Prop = Literal["x", "y", "scale", "rotation", "opacity", "draw"]
Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
NodeId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")]
AssetId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
Coord = Annotated[float, Field(ge=-2 * CANVAS_H, le=3 * CANVAS_H)]
Point = tuple[Coord, Coord]
Fraction = Annotated[float, Field(ge=0, le=1)]
FracPoint = tuple[Fraction, Fraction]
Length = Annotated[float, Field(gt=0, le=2 * CANVAS_H)]
Frame = Annotated[int, Field(ge=0, le=MAX_SCENE_FRAMES)]
Affine = tuple[float, float, float, float, float, float]

_PROP_BOUNDS: dict[str, tuple[float, float]] = {
    "x": (-2 * CANVAS_H, 3 * CANVAS_H),
    "y": (-2 * CANVAS_H, 3 * CANVAS_H),
    "scale": (0.0, 8.0),
    "rotation": (-720.0, 720.0),
    "opacity": (0.0, 1.0),
    "draw": (0.0, 1.0),
}


def _ease_out_back(t: float) -> float:
    c1 = 1.70158
    return 1 + (c1 + 1) * (t - 1) ** 3 + c1 * (t - 1) ** 2


EASINGS: dict[str, Callable[[float], float]] = {
    "linear": lambda t: t,
    "ease-in-cubic": lambda t: t**3,
    "ease-out-cubic": lambda t: 1 - (1 - t) ** 3,
    "ease-in-out-cubic": lambda t: 4 * t**3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2,
    "ease-out-back": _ease_out_back,
    "hold": lambda t: 1.0 if t >= 1 else 0.0,
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Keyframe(_Model):
    frame: Frame
    value: float
    easing: Easing = "ease-in-out-cubic"


class _Node(_Model):
    id: NodeId
    x: Coord = CANVAS_W / 2
    y: Coord = CANVAS_H / 2
    scale: Annotated[float, Field(ge=0, le=8)] = 1.0
    rotation: Annotated[float, Field(ge=-720, le=720)] = 0.0
    opacity: Fraction = 1.0
    draw: Fraction = 1.0
    keyframes: dict[Prop, list[Keyframe]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _keyframe_values_in_range(self) -> _Node:
        for prop, keys in self.keyframes.items():
            if not keys:
                raise ValueError(f"keyframes.{prop} is empty")
            low, high = _PROP_BOUNDS[prop]
            for key in keys:
                if not low <= key.value <= high:
                    raise ValueError(f"keyframes.{prop} value {key.value} is outside {low}..{high}")
        return self


class Backing(_Model):
    color: Color
    padding: Annotated[float, Field(ge=0, le=80)] = 16.0
    radius: Annotated[float, Field(ge=0, le=120)] = 16.0


class Counter(_Model):
    from_value: Annotated[float, Field(ge=-1e9, le=1e9)] = 0.0
    to_value: Annotated[float, Field(ge=-1e9, le=1e9)]
    decimals: Annotated[int, Field(ge=0, le=2)] = 0
    prefix: Annotated[str, Field(max_length=8)] = ""
    suffix: Annotated[str, Field(max_length=12)] = ""
    separator: Literal["", ",", ".", " ", " "] = ","

    def format(self, value: float) -> str:
        text = f"{value:,.{self.decimals}f}"
        decimal_mark = "," if self.separator in {".", " ", " "} else "."
        text = text.replace(",", "\0").replace(".", decimal_mark).replace("\0", self.separator)
        return f"{self.prefix}{text}{self.suffix}"

    def value_at(self, progress: float) -> str:
        value = self.from_value + (self.to_value - self.from_value) * progress
        return self.format(round(value, self.decimals))


class TextNode(_Node):
    type: Literal["text"]
    text: Annotated[str, Field(max_length=120)] | None = None
    font: Annotated[str, Field(min_length=1, max_length=64)] = DEFAULT_FONT
    size: Annotated[float, Field(ge=1, le=480)]
    color: Color = WHITE
    width: Annotated[float, Field(ge=40, le=CANVAS_W)]
    max_lines: Annotated[int, Field(ge=1, le=6)] = 2
    align: Literal["left", "center", "right"] = "center"
    line_height: Annotated[float, Field(ge=0.8, le=2.0)] = 1.15
    backing: Backing | None = None
    on: NodeId | None = None
    counter: Counter | None = None

    @model_validator(mode="after")
    def _one_source(self) -> TextNode:
        if self.counter is None and (self.text is None or not self.text.strip()):
            raise ValueError("text must not be empty")
        if self.counter is not None and self.text is not None:
            raise ValueError("a counter text has no text field")
        return self

    @property
    def box_height(self) -> float:
        return self.max_lines * self.size * self.line_height

    def shown_strings(self) -> list[str]:
        if self.counter is None:
            return [self.text or ""]
        return [self.counter.value_at(0.0), self.counter.value_at(1.0)]


class RectNode(_Node):
    type: Literal["rect"]
    width: Length
    height: Length
    radius: Annotated[float, Field(ge=0, le=CANVAS_W)] = 0.0
    fill: Color | None = None
    stroke: Color | None = None
    stroke_width: Annotated[float, Field(ge=0, le=60)] = 0.0

    @model_validator(mode="after")
    def _paints(self) -> RectNode:
        return _require_paint(self)


class CircleNode(_Node):
    type: Literal["circle"]
    radius: Length
    fill: Color | None = None
    stroke: Color | None = None
    stroke_width: Annotated[float, Field(ge=0, le=60)] = 0.0

    @model_validator(mode="after")
    def _paints(self) -> CircleNode:
        return _require_paint(self)


class LineNode(_Node):
    type: Literal["line"]
    points: Annotated[list[Point], Field(min_length=2, max_length=MAX_PATH_POINTS)]
    smooth: bool = False
    color: Color
    width: Annotated[float, Field(ge=1, le=60)] = 8.0


class ArrowNode(_Node):
    type: Literal["arrow"]
    points: Annotated[list[Point], Field(min_length=2, max_length=MAX_PATH_POINTS)]
    smooth: bool = False
    color: Color
    width: Annotated[float, Field(ge=1, le=60)] = 8.0
    head: Annotated[float, Field(ge=8, le=160)] = 36.0


class Marker(_Model):
    radius: Annotated[float, Field(ge=2, le=80)]
    color: Color


class PathNode(_Node):
    type: Literal["path"]
    points: Annotated[list[Point], Field(min_length=2, max_length=MAX_PATH_POINTS)]
    smooth: bool = False
    closed: bool = False
    fill: Color | None = None
    stroke: Color | None = None
    stroke_width: Annotated[float, Field(ge=0, le=60)] = 0.0
    marker: Marker | None = None

    @model_validator(mode="after")
    def _paints(self) -> PathNode:
        return _require_paint(self)


class PictureNode(_Node):
    type: Literal["picture"]
    asset_id: AssetId
    width: Length
    height: Length
    radius: Annotated[float, Field(ge=0, le=CANVAS_W)] = 0.0
    fit: Literal["cover", "contain"] = "cover"


class GroupNode(_Node):
    type: Literal["group"]
    children: Annotated[list[Node], Field(min_length=1, max_length=4 * MAX_PRIMITIVES)]


class _Part(_Node):
    start_frame: Frame = 0
    font: Annotated[str, Field(min_length=1, max_length=64)] = DEFAULT_FONT


class PitchPlayer(_Model):
    number: Annotated[int, Field(ge=1, le=99)]
    name: Annotated[str, Field(min_length=1, max_length=14)] | None = None


FORMATIONS: dict[str, tuple[int, ...]] = {
    "4-3-3": (4, 3, 3),
    "4-4-2": (4, 4, 2),
    "4-2-3-1": (4, 2, 3, 1),
    "3-5-2": (3, 5, 2),
    "3-4-3": (3, 4, 3),
    "5-3-2": (5, 3, 2),
}


class PitchPart(_Part):
    type: Literal["pitch"]
    width: Annotated[float, Field(ge=200, le=CANVAS_W)]
    height: Annotated[float, Field(ge=300, le=CANVAS_H)]
    formation: Literal["4-3-3", "4-4-2", "4-2-3-1", "3-5-2", "3-4-3", "5-3-2"] = "4-3-3"
    team_color: Color = "#E53935"
    pitch_color: Color = "#2E7D32"
    line_color: Color = WHITE
    players: Annotated[list[PitchPlayer], Field(min_length=11, max_length=11)] | None = None


class ListPart(_Part):
    type: Literal["list"]
    width: Annotated[float, Field(ge=300, le=CANVAS_W)]
    items: Annotated[list[Annotated[str, Field(max_length=60)]], Field(min_length=2, max_length=6)]
    numbered: bool = True
    size: Annotated[float, Field(ge=24, le=120)] = 56.0
    color: Color = WHITE
    accent: Color = "#FFD400"
    stagger_frames: Annotated[int, Field(ge=0, le=30)] = 6

    @field_validator("items")
    @classmethod
    def _no_empty_items(cls, items: list[str]) -> list[str]:
        if any(not item.strip() for item in items):
            raise ValueError("list items must not be empty")
        return items


class BigNumberPart(_Part):
    type: Literal["big_number"]
    value: Annotated[float, Field(ge=-1e9, le=1e9)]
    from_value: Annotated[float, Field(ge=-1e9, le=1e9)] = 0.0
    decimals: Annotated[int, Field(ge=0, le=2)] = 0
    prefix: Annotated[str, Field(max_length=8)] = ""
    suffix: Annotated[str, Field(max_length=12)] = ""
    separator: Literal["", ",", ".", " ", " "] = ","
    label: Annotated[str, Field(max_length=80)] | None = None
    width: Annotated[float, Field(ge=200, le=CANVAS_W)] = 960.0
    size: Annotated[float, Field(ge=60, le=480)] = 240.0
    label_size: Annotated[float, Field(ge=24, le=120)] = 56.0
    color: Color = WHITE
    label_color: Color = WHITE
    count_frames: Annotated[int, Field(ge=0, le=MAX_SCENE_FRAMES)] = 36

    @field_validator("label")
    @classmethod
    def _no_empty_label(cls, label: str | None) -> str | None:
        if label is not None and not label.strip():
            raise ValueError("label must not be empty")
        return label


class RoutePart(_Part):
    type: Literal["route"]
    width: Annotated[float, Field(ge=200, le=CANVAS_W)]
    height: Annotated[float, Field(ge=200, le=CANVAS_H)]
    route: Annotated[list[FracPoint], Field(min_length=2, max_length=100)]
    land: Annotated[list[FracPoint], Field(min_length=3, max_length=MAX_PATH_POINTS)] | None = None
    smooth: bool = True
    land_color: Color = "#2B3A4A"
    route_color: Color = "#FFD400"
    route_width: Annotated[float, Field(ge=2, le=40)] = 12.0
    pin_color: Color = WHITE
    start_label: Annotated[str, Field(min_length=1, max_length=24)] | None = None
    end_label: Annotated[str, Field(min_length=1, max_length=24)] | None = None
    label_size: Annotated[float, Field(ge=24, le=96)] = 44.0
    label_backing: Color = "#111111"
    draw_frames: Annotated[int, Field(ge=1, le=MAX_SCENE_FRAMES)] = 45


class ComparisonSide(_Model):
    title: Annotated[str, Field(min_length=1, max_length=30)]
    value: Annotated[str, Field(min_length=1, max_length=20)]
    color: Color


class ComparisonPart(_Part):
    type: Literal["comparison"]
    width: Annotated[float, Field(ge=300, le=CANVAS_W)] = 972.0
    height: Annotated[float, Field(ge=200, le=CANVAS_H)] = 520.0
    left: ComparisonSide
    right: ComparisonSide
    vs_label: Annotated[str, Field(min_length=1, max_length=4)] | None = "VS"
    vs_color: Color = WHITE
    title_size: Annotated[float, Field(ge=24, le=96)] = 52.0
    value_size: Annotated[float, Field(ge=36, le=200)] = 96.0


Node = Annotated[
    TextNode
    | RectNode
    | CircleNode
    | LineNode
    | ArrowNode
    | PathNode
    | PictureNode
    | GroupNode
    | PitchPart
    | ListPart
    | BigNumberPart
    | RoutePart
    | ComparisonPart,
    Field(discriminator="type"),
]
Primitive = TextNode | RectNode | CircleNode | LineNode | ArrowNode | PathNode | PictureNode
Part = PitchPart | ListPart | BigNumberPart | RoutePart | ComparisonPart
GroupNode.model_rebuild()


class TransparentBackground(_Model):
    type: Literal["transparent"]


class SolidBackground(_Model):
    type: Literal["solid"]
    color: Color


class GradientBackground(_Model):
    type: Literal["gradient"]
    colors: Annotated[list[Color], Field(min_length=2, max_length=4)]
    angle: Annotated[float, Field(ge=-360, le=360)] = 90.0


class PictureBackground(_Model):
    type: Literal["picture"]
    asset_id: AssetId
    dim: Annotated[float, Field(ge=0, le=0.85)] = 0.35
    zoom: Annotated[float, Field(ge=0, le=0.2)] = 0.06


class FieldBackground(_Model):
    type: Literal["field"]
    pattern: Literal["dots", "grid"] = "dots"
    color: Color
    ink: Color = WHITE
    ink_opacity: Annotated[float, Field(ge=0.02, le=0.5)] = 0.16
    speed: Annotated[float, Field(ge=0, le=6)] = 0.8


Background = Annotated[
    SolidBackground
    | GradientBackground
    | PictureBackground
    | FieldBackground
    | TransparentBackground,
    Field(discriminator="type"),
]


class SceneDoc(_Model):
    version: Literal[1] = 1
    duration_frames: Annotated[int, Field(ge=MIN_SCENE_FRAMES, le=MAX_SCENE_FRAMES)]
    # A graphic over a horizontal video is drawn for 1920x1080 (KRI-1830).
    shape: Literal["portrait", "landscape"] = "portrait"
    background: Background
    nodes: Annotated[list[Node], Field(min_length=1, max_length=4 * MAX_PRIMITIVES)]

    @property
    def canvas(self) -> Canvas:
        return LANDSCAPE if self.shape == "landscape" else PORTRAIT

    @model_serializer(mode="wrap")
    def _upright_as_before(self, handler: Any) -> dict[str, Any]:
        out = handler(self)
        if self.shape == "portrait":  # a worker of the release before knows no shape
            out.pop("shape", None)
        return out

    def asset_ids(self) -> set[str]:
        """Every picture asset the document draws; the render task resolves these."""
        ids = (
            {self.background.asset_id} if isinstance(self.background, PictureBackground) else set()
        )
        for node, _path, _depth in _walk(self.nodes):
            if isinstance(node, PictureNode):
                ids.add(node.asset_id)
        return ids


def _require_paint(node: Any) -> Any:
    if node.fill is None and node.stroke is None:
        raise ValueError("needs a fill or a stroke")
    if node.stroke is not None and node.stroke_width <= 0:
        raise ValueError("a stroke needs a stroke_width above 0")
    return node


# --- checking ----------------------------------------------------------------------------


@dataclass(frozen=True)
class SceneIssue:
    code: str
    path: str
    message: str


@dataclass(frozen=True)
class SceneCheck:
    doc: SceneDoc | None
    repairs: tuple[SceneIssue, ...]
    errors: tuple[SceneIssue, ...]

    @property
    def ok(self) -> bool:
        return self.doc is not None and not self.errors


@dataclass(frozen=True)
class ScenePrimitive:
    """One drawable node after parts and groups expand, with its per-frame state."""

    node: Primitive
    path: str
    matrices: tuple[Affine, ...]
    opacity: tuple[float, ...]
    draw: tuple[float, ...]
    texts: tuple[str, ...] | None
    on_fill: str | None
    generated: bool

    @property
    def probe_frame(self) -> int:
        """Middle of the longest run of frames at the primitive's highest opacity."""
        peak = max(self.opacity)
        best_start, best_len, start = 0, 0, None
        for frame, value in enumerate([*self.opacity, -1.0]):
            if value >= peak - 1e-9:
                start = frame if start is None else start
                continue
            if start is not None and frame - start > best_len:
                best_start, best_len = start, frame - start
            start = None
        return best_start + best_len // 2


def check_scene_doc(doc: SceneDoc | Mapping[str, Any]) -> SceneCheck:
    """Parse, repair what has one clear fix, refuse the rest. See generated-scenes.md."""
    if isinstance(doc, SceneDoc):
        doc = doc.model_dump(mode="json")
    try:
        parsed = SceneDoc.model_validate(doc)
    except ValidationError as exc:
        errors = tuple(
            SceneIssue("invalid", ".".join(str(part) for part in err["loc"]), err["msg"])
            for err in exc.errors()
        )
        return SceneCheck(doc=None, repairs=(), errors=errors)

    repairs: list[SceneIssue] = []
    errors: list[SceneIssue] = []
    ids: dict[str, str] = {}
    for node, path, depth in _walk(parsed.nodes):
        if node.id in ids:
            errors.append(
                SceneIssue("duplicate_id", path, f"id {node.id!r} is also used at {ids[node.id]}")
            )
        ids.setdefault(node.id, path)
        if depth > MAX_GROUP_DEPTH:
            errors.append(
                SceneIssue("group_too_deep", path, f"groups nest at most {MAX_GROUP_DEPTH} deep")
            )
        _repair_keyframes(node, path, parsed.duration_frames, repairs, errors)
        if isinstance(node, TextNode | _Part):
            _repair_font(node, path, parsed.duration_frames, repairs, errors)
    if errors:
        return SceneCheck(doc=parsed, repairs=tuple(repairs), errors=tuple(errors))

    # Reject oversized expansions before allocating a full timeline of matrices
    # for every player, label and shape in an untrusted document.
    count = 0
    for node, _, _ in _walk(parsed.nodes):
        if isinstance(node, GroupNode):
            continue
        if isinstance(node, _Part):
            expanded = expand_part(node, parsed.duration_frames)
            count += sum(
                not isinstance(child, GroupNode) for child, _, _ in _walk(expanded.children)
            )
        else:
            count += 1
        if count > MAX_PRIMITIVES:
            issue = SceneIssue("too_many_nodes", "nodes", f"more than {MAX_PRIMITIVES} drawn nodes")
            return SceneCheck(doc=parsed, repairs=tuple(repairs), errors=(issue,))

    primitives = compile_primitives(parsed)
    texts = [p for p in primitives if isinstance(p.node, TextNode)]
    order = {primitive.node.id: index for index, primitive in enumerate(primitives)}
    for index, text in enumerate(primitives):
        if isinstance(text.node, TextNode):
            _repair_contrast(text, order, index, parsed.background, repairs, errors)
    if len(primitives) > MAX_PRIMITIVES:
        errors.append(
            SceneIssue(
                "too_many_nodes",
                "nodes",
                f"{len(primitives)} drawn nodes after parts and groups expand; "
                f"the limit is {MAX_PRIMITIVES}",
            )
        )
    if len(texts) > MAX_TEXT_PRIMITIVES:
        errors.append(
            SceneIssue(
                "too_many_text", "nodes", f"{len(texts)} texts; the limit is {MAX_TEXT_PRIMITIVES}"
            )
        )
    seen: set[str] = set()
    for primitive in primitives:
        if primitive.node.id in seen:
            errors.append(
                SceneIssue("duplicate_id", primitive.path, f"id {primitive.node.id!r} repeats")
            )
        seen.add(primitive.node.id)
    for text in texts:
        errors.extend(_text_geometry_issues(text, parsed.canvas))
    return SceneCheck(doc=parsed, repairs=tuple(repairs), errors=tuple(errors))


def _walk(
    nodes: list[Any], prefix: str = "nodes", depth: int = 0
) -> Iterator[tuple[Any, str, int]]:
    for index, node in enumerate(nodes):
        path = f"{prefix}.{index}"
        nested = depth + (1 if isinstance(node, GroupNode | _Part) else 0)
        yield node, path, nested
        if isinstance(node, GroupNode):
            yield from _walk(node.children, f"{path}.children", nested)


def _repair_keyframes(
    node: Any, path: str, duration: int, repairs: list[SceneIssue], errors: list[SceneIssue]
) -> None:
    for prop, keys in list(node.keyframes.items()):
        if any(key.frame > duration for key in keys):
            errors.append(
                SceneIssue(
                    "keyframe_out_of_range",
                    f"{path}.keyframes.{prop}",
                    f"a key sits past the last frame ({duration})",
                )
            )
            continue
        ordered = sorted(keys, key=lambda key: key.frame)
        if [key.frame for key in ordered] != [key.frame for key in keys]:
            repairs.append(
                SceneIssue("keyframe_order", f"{path}.keyframes.{prop}", "keys sorted by frame")
            )
        last_by_frame = {key.frame: key for key in ordered}
        if len(last_by_frame) != len(ordered):
            repairs.append(
                SceneIssue(
                    "keyframe_duplicate",
                    f"{path}.keyframes.{prop}",
                    "two keys on one frame; the last one is kept",
                )
            )
        node.keyframes[prop] = list(last_by_frame.values())


def _shown_text(node: TextNode | _Part, duration: int) -> str:
    if isinstance(node, TextNode):
        return " ".join(node.shown_strings())
    return " ".join(
        " ".join(child.shown_strings())
        for child, _path, _depth in _walk([expand_part(node, duration)])
        if isinstance(child, TextNode)
    )


def _repair_font(
    node: TextNode | _Part,
    path: str,
    duration: int,
    repairs: list[SceneIssue],
    errors: list[SceneIssue],
) -> None:
    """One face per text node, or per part so a part's texts stay in one face."""
    family = font_coverage.registry_font_name(node.font)
    if family not in font_coverage._registry().get("fonts", {}):
        repairs.append(
            SceneIssue(
                "unknown_font",
                f"{path}.font",
                f"{node.font!r} is not bundled; using {DEFAULT_FONT}",
            )
        )
        family = DEFAULT_FONT
    text = _shown_text(node, duration)
    safe = font_coverage.glyph_safe_family(family, text) or family
    if safe != family:
        repairs.append(
            SceneIssue(
                "glyph_fallback", f"{path}.font", f"{family} cannot draw this text; using {safe}"
            )
        )
    missing = font_coverage.missing_glyphs(safe, text)
    if missing:
        errors.append(
            SceneIssue(
                "glyphs_missing", f"{path}.text", f"no bundled face draws {''.join(missing)!r}"
            )
        )
    node.font = safe


def _fills_by_id(nodes: list[Any]) -> dict[str, str]:
    return {
        node.id: node.fill
        for node, _path, _depth in _walk(nodes)
        if isinstance(node, RectNode | CircleNode | PathNode) and node.fill is not None
    }


def relative_luminance(color: str) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast_ratio(luminance_a: float, luminance_b: float) -> float:
    high, low = max(luminance_a, luminance_b), min(luminance_a, luminance_b)
    return (high + 0.05) / (low + 0.05)


def required_contrast(effective_size: float) -> float:
    return MIN_CONTRAST_LARGE if effective_size >= LARGE_TEXT_PX else MIN_CONTRAST


def _mix(color: str, ink: str, amount: float) -> str:
    channels = [
        round(int(color[i : i + 2], 16) * (1 - amount) + int(ink[i : i + 2], 16) * amount)
        for i in (1, 3, 5)
    ]
    return "#" + "".join(f"{c:02X}" for c in channels)


def _background_colors(background: Any) -> list[str]:
    if isinstance(background, SolidBackground):
        return [background.color]
    if isinstance(background, GradientBackground):
        return list(background.colors)
    if isinstance(background, FieldBackground):
        return [background.color, _mix(background.color, background.ink, background.ink_opacity)]
    return []


def best_ink(backdrops: list[str]) -> str:
    """Black or white, whichever reads better on every backdrop."""

    def worst(ink: str) -> float:
        return min(
            contrast_ratio(relative_luminance(ink), relative_luminance(b)) for b in backdrops
        )

    return max((WHITE, BLACK), key=worst)


def _repair_contrast(
    primitive: ScenePrimitive,
    order: dict[str, int],
    index: int,
    background: Any,
    repairs: list[SceneIssue],
    errors: list[SceneIssue],
) -> None:
    """Contrast against what the text declares it sits on; the render probe measures pixels."""
    node = primitive.node
    assert isinstance(node, TextNode)
    path = primitive.path
    if node.backing is not None:
        backdrops = [node.backing.color]
    elif node.on is not None:
        if primitive.on_fill is None or order.get(node.on, index) >= index:
            errors.append(
                SceneIssue(
                    "unknown_on", f"{path}.on", f"{node.on!r} is not a filled node drawn earlier"
                )
            )
            return
        backdrops = [primitive.on_fill]
    else:
        backdrops = _background_colors(background)
    if not backdrops:
        return
    needed = required_contrast(node.size * matrix_scale(primitive.matrices[primitive.probe_frame]))

    def reads(ink: str) -> bool:
        return all(
            contrast_ratio(relative_luminance(ink), relative_luminance(b)) >= needed
            for b in backdrops
        )

    if reads(node.color):
        return
    ink = best_ink(backdrops)
    if not reads(ink):
        errors.append(
            SceneIssue(
                "low_contrast",
                f"{path}.color",
                f"no ink reads at {needed}:1 on {', '.join(backdrops)}; add a backing",
            )
        )
        return
    if primitive.generated:
        errors.append(
            SceneIssue(
                "low_contrast",
                path,
                f"{node.color} does not read on {', '.join(backdrops)}; "
                f"set the part's color to {ink}",
            )
        )
        return
    repairs.append(
        SceneIssue("low_contrast", f"{path}.color", f"{node.color} does not read; using {ink}")
    )
    node.color = ink


def _box_corners(primitive: ScenePrimitive) -> list[tuple[float, float]]:
    node = primitive.node
    assert isinstance(node, TextNode)
    pad = node.backing.padding if node.backing else 0.0
    half_w, half_h = node.width / 2 + pad, node.box_height / 2 + pad
    return [(-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h)]


def device_box(
    matrix: Affine, corners: list[tuple[float, float]]
) -> tuple[float, float, float, float]:
    a, b, c, d, e, f = matrix
    xs = [a * x + c * y + e for x, y in corners]
    ys = [b * x + d * y + f for x, y in corners]
    return min(xs), min(ys), max(xs), max(ys)


def box_placement_issue(
    box: tuple[float, float, float, float], canvas: Canvas = PORTRAIT
) -> str | None:
    """`text_off_canvas`, `text_in_caption_zone` or None for one design-unit box."""
    x0, y0, x1, y1 = box
    right = canvas.width - SAFE_X
    if x0 < SAFE_X - 1e-6 or x1 > right + 1e-6 or y0 < safe_top(canvas) - 1e-6:
        return "text_off_canvas"
    if y1 > caption_zone_top(canvas) + 1e-6:
        return "text_in_caption_zone" if y1 <= canvas.height else "text_off_canvas"
    return None


def matrix_scale(matrix: Affine) -> float:
    a, b, c, d, _e, _f = matrix
    return math.sqrt(abs(a * d - b * c))


def _text_geometry_issues(primitive: ScenePrimitive, canvas: Canvas) -> list[SceneIssue]:
    node = primitive.node
    assert isinstance(node, TextNode)
    issues: list[SceneIssue] = []
    corners = _box_corners(primitive)
    for frame, (matrix, opacity) in enumerate(
        zip(primitive.matrices, primitive.opacity, strict=True)
    ):
        if opacity < VISIBLE_OPACITY:
            continue
        code = box_placement_issue(device_box(matrix, corners), canvas)
        if code:
            where = "outside the safe frame" if code == "text_off_canvas" else "in the caption zone"
            issues.append(SceneIssue(code, primitive.path, f"text box is {where} at frame {frame}"))
            break
    if max(primitive.opacity) < READABLE_OPACITY:
        issues.append(
            SceneIssue(
                "text_never_visible",
                primitive.path,
                f"text never reaches {READABLE_OPACITY} opacity",
            )
        )
        return issues
    probe = primitive.probe_frame
    effective = node.size * matrix_scale(primitive.matrices[probe])
    if effective < MIN_TEXT_PX - 1e-6:
        issues.append(
            SceneIssue(
                "text_too_small",
                primitive.path,
                f"text is {effective:.0f} units at its most visible frame; "
                f"the minimum is {MIN_TEXT_PX:.0f}",
            )
        )
    return issues


# --- compiling ---------------------------------------------------------------------------

_IDENTITY: Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def sample(keys: list[Keyframe], frame: int) -> float:
    if frame <= keys[0].frame:
        return keys[0].value
    if frame >= keys[-1].frame:
        return keys[-1].value
    for start, end in pairwise(keys):
        if start.frame <= frame <= end.frame:
            t = (frame - start.frame) / (end.frame - start.frame)
            return start.value + (end.value - start.value) * EASINGS[end.easing](t)
    return keys[-1].value


def _track(node: Any, prop: str, duration: int) -> list[float]:
    keys = node.keyframes.get(prop)
    if not keys:
        return [float(getattr(node, prop))] * duration
    return [sample(keys, frame) for frame in range(duration)]


def _local(x: float, y: float, scale: float, rotation: float) -> Affine:
    radians = math.radians(rotation)
    cos, sin = math.cos(radians) * scale, math.sin(radians) * scale
    return (cos, sin, -sin, cos, x, y)


def _compose(parent: Affine, child: Affine) -> Affine:
    a1, b1, c1, d1, e1, f1 = parent
    a2, b2, c2, d2, e2, f2 = child
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def compile_primitives(doc: SceneDoc) -> list[ScenePrimitive]:
    """Expand parts and groups into primitives with composed per-frame state, in draw order."""
    duration = doc.duration_frames
    fills = _fills_by_id(doc.nodes)
    out: list[ScenePrimitive] = []
    root = ([_IDENTITY] * duration, [1.0] * duration)
    for index, node in enumerate(doc.nodes):
        _compile_node(node, f"nodes.{index}", root, duration, fills, out, generated=False)
    if isinstance(doc.background, TransparentBackground):
        # Enforce this after part expansion so stored designs and generated
        # labels also leave the footage visible between glyphs.
        for index, primitive in enumerate(out):
            text = primitive.node
            if isinstance(text, TextNode) and text.backing is not None:
                out[index] = replace(primitive, node=text.model_copy(update={"backing": None}))
    return out


def _compile_node(
    node: Any,
    path: str,
    parent: tuple[list[Affine], list[float]],
    duration: int,
    fills: dict[str, str],
    out: list[ScenePrimitive],
    *,
    generated: bool,
) -> None:
    if isinstance(node, _Part):
        node = expand_part(node, duration)
        fills = {**fills, **_fills_by_id(node.children)}
        generated = True
    xs, ys = _track(node, "x", duration), _track(node, "y", duration)
    scales, turns = _track(node, "scale", duration), _track(node, "rotation", duration)
    opacity = [p * o for p, o in zip(parent[1], _track(node, "opacity", duration), strict=True)]
    matrices = [
        _compose(parent[0][f], _local(xs[f], ys[f], scales[f], turns[f])) for f in range(duration)
    ]
    if isinstance(node, GroupNode):
        for index, child in enumerate(node.children):
            _compile_node(
                child,
                f"{path}.children.{index}",
                (matrices, opacity),
                duration,
                fills,
                out,
                generated=generated,
            )
        return
    draw = _track(node, "draw", duration)
    texts = None
    if isinstance(node, TextNode) and node.counter is not None:
        texts = tuple(node.counter.value_at(progress) for progress in draw)
    on_fill = fills.get(node.on) if isinstance(node, TextNode) and node.on else None
    out.append(
        ScenePrimitive(
            node=node,
            path=path,
            matrices=tuple(matrices),
            opacity=tuple(opacity),
            draw=tuple(draw),
            texts=texts,
            on_fill=on_fill,
            generated=generated,
        )
    )


def text_direction(text: str) -> Literal["ltr", "rtl"]:
    for ch in text:
        kind = unicodedata.bidirectional(ch)
        if kind in {"R", "AL"}:
            return "rtl"
        if kind == "L":
            return "ltr"
    return "ltr"


# --- ready-made parts --------------------------------------------------------------------


def _keys(duration: int, *points: tuple[int, float, Easing]) -> list[Keyframe]:
    by_frame: dict[int, Keyframe] = {}
    for frame, value, easing in points:
        clamped = max(0, min(frame, duration))
        by_frame[clamped] = Keyframe(frame=clamped, value=value, easing=easing)
    return [by_frame[frame] for frame in sorted(by_frame)]


def _fade_in(duration: int, start: int, frames: int = 10) -> list[Keyframe]:
    return _keys(duration, (start, 0.0, "linear"), (start + frames, 1.0, "ease-out-cubic"))


def _pop(duration: int, start: int, frames: int = 10) -> dict[str, list[Keyframe]]:
    return {
        "scale": _keys(duration, (start, 0.0, "linear"), (start + frames, 1.0, "ease-out-back")),
        "opacity": _fade_in(duration, start, max(1, frames // 2)),
    }


def _draw_on(duration: int, start: int, frames: int) -> list[Keyframe]:
    return _keys(duration, (start, 0.0, "linear"), (start + frames, 1.0, "ease-in-out-cubic"))


def _slide_in(
    duration: int, start: int, axis: Prop, origin: float, offset: float
) -> dict[str, list[Keyframe]]:
    return {
        axis: _keys(
            duration, (start, origin + offset, "linear"), (start + 14, origin, "ease-out-cubic")
        ),
        "opacity": _fade_in(duration, start, 10),
    }


def _part_group(part: _Part, children: list[Any]) -> GroupNode:
    return GroupNode(
        id=part.id,
        type="group",
        x=part.x,
        y=part.y,
        scale=part.scale,
        rotation=part.rotation,
        opacity=part.opacity,
        keyframes=part.keyframes,
        children=children,
    )


def expand_part(part: Part, duration: int) -> GroupNode:
    """A ready-made part as a group of primitives centred on the part's position."""
    expanders: dict[type, Callable[[Any, int], list[Any]]] = {
        PitchPart: _pitch_children,
        ListPart: _list_children,
        BigNumberPart: _big_number_children,
        RoutePart: _route_children,
        ComparisonPart: _comparison_children,
    }
    return _part_group(part, expanders[type(part)](part, duration))


def _pitch_children(part: PitchPart, duration: int) -> list[Any]:
    pw = min(part.width, part.height * 68 / 105)
    ph = pw * 105 / 68
    line = max(3.0, pw * 0.006)
    start = part.start_frame
    lines_in = {"draw": _draw_on(duration, start, 18)}
    pid = part.id
    box_w, box_h = pw * 40.3 / 68, ph * 16.5 / 105
    goal_w, goal_h = pw * 18.3 / 68, ph * 5.5 / 105
    children: list[Any] = [
        RectNode(
            id=f"{pid}.pitch",
            type="rect",
            x=0,
            y=0,
            width=pw,
            height=ph,
            radius=6,
            fill=part.pitch_color,
            stroke=part.line_color,
            stroke_width=line,
            keyframes=dict(lines_in),
        ),
        LineNode(
            id=f"{pid}.half",
            type="line",
            x=0,
            y=0,
            points=[(-pw / 2, 0), (pw / 2, 0)],
            color=part.line_color,
            width=line,
            keyframes=dict(lines_in),
        ),
        CircleNode(
            id=f"{pid}.centre",
            type="circle",
            x=0,
            y=0,
            radius=pw * 9.15 / 68,
            stroke=part.line_color,
            stroke_width=line,
            keyframes=dict(lines_in),
        ),
    ]
    for side, sign in (("top", -1), ("bottom", 1)):
        children.append(
            RectNode(
                id=f"{pid}.box-{side}",
                type="rect",
                x=0,
                y=sign * (ph / 2 - box_h / 2),
                width=box_w,
                height=box_h,
                stroke=part.line_color,
                stroke_width=line,
                keyframes=dict(lines_in),
            )
        )
        children.append(
            RectNode(
                id=f"{pid}.goal-{side}",
                type="rect",
                x=0,
                y=sign * (ph / 2 - goal_h / 2),
                width=goal_w,
                height=goal_h,
                stroke=part.line_color,
                stroke_width=line,
                keyframes=dict(lines_in),
            )
        )
    rows = (1, *FORMATIONS[part.formation])
    players = part.players or [PitchPlayer(number=n) for n in range(1, 12)]
    radius = pw * 0.06
    ink = best_ink([part.team_color])
    index = 0
    for row, count in enumerate(rows):
        fy = 0.92 if row == 0 else 0.76 - (row - 1) * (0.46 / max(1, len(rows) - 2))
        for slot in range(count):
            player = players[index]
            px, py = ((slot + 1) / (count + 1) - 0.5) * pw, (fy - 0.5) * ph
            gid = f"{pid}.p{index + 1}"
            members: list[Any] = [
                CircleNode(
                    id=f"{gid}.dot",
                    type="circle",
                    x=0,
                    y=0,
                    radius=radius,
                    fill=part.team_color,
                    stroke=WHITE,
                    stroke_width=max(2.0, radius * 0.08),
                ),
                TextNode(
                    id=f"{gid}.num",
                    type="text",
                    x=0,
                    y=0,
                    text=str(player.number),
                    font=part.font,
                    size=radius * 1.05,
                    color=ink,
                    width=radius * 2,
                    max_lines=1,
                    on=f"{gid}.dot",
                ),
            ]
            if player.name:
                spacing = pw / (count + 1)
                members.append(
                    TextNode(
                        id=f"{gid}.name",
                        type="text",
                        x=0,
                        y=radius + 34,
                        text=player.name,
                        font=part.font,
                        size=MIN_TEXT_PX,
                        color=WHITE,
                        width=min(spacing * 0.96, 300),
                        max_lines=1,
                        backing=Backing(color="#111111", padding=6, radius=8),
                    )
                )
            children.append(
                GroupNode(
                    id=gid,
                    type="group",
                    x=px,
                    y=py,
                    children=members,
                    keyframes=_pop(duration, start + 14 + index * 3),
                )
            )
            index += 1
    return children


def _list_children(part: ListPart, duration: int) -> list[Any]:
    line_height = 1.15
    badge = part.size * 0.62
    row_h = max(2 * badge, 2 * part.size * line_height)
    gap = part.size * 0.45
    total = len(part.items) * row_h + (len(part.items) - 1) * gap
    text_left = -part.width / 2 + 2 * badge + 28
    text_w = part.width / 2 - text_left
    children: list[Any] = []
    for index, item in enumerate(part.items):
        y = -total / 2 + row_h / 2 + index * (row_h + gap)
        gid = f"{part.id}.row{index + 1}"
        mark_r = badge if part.numbered else part.size * 0.16
        members: list[Any] = [
            CircleNode(
                id=f"{gid}.badge",
                type="circle",
                x=-part.width / 2 + badge,
                y=0,
                radius=mark_r,
                fill=part.accent,
            ),
        ]
        if part.numbered:
            members.append(
                TextNode(
                    id=f"{gid}.num",
                    type="text",
                    x=-part.width / 2 + badge,
                    y=0,
                    text=str(index + 1),
                    font=part.font,
                    size=badge * 1.1,
                    color=best_ink([part.accent]),
                    width=badge * 2,
                    max_lines=1,
                    on=f"{gid}.badge",
                )
            )
        members.append(
            TextNode(
                id=f"{gid}.text",
                type="text",
                x=text_left + text_w / 2,
                y=0,
                text=item,
                font=part.font,
                size=part.size,
                color=part.color,
                width=text_w,
                max_lines=2,
                align="left",
                line_height=line_height,
            )
        )
        start = part.start_frame + index * part.stagger_frames
        children.append(
            GroupNode(
                id=gid,
                type="group",
                x=0,
                y=y,
                children=members,
                keyframes=_slide_in(duration, start, "y", y, 36),
            )
        )
    return children


def _big_number_children(part: BigNumberPart, duration: int) -> list[Any]:
    number_h = part.size * 1.15
    label_h = 2 * part.label_size * 1.15 if part.label else 0.0
    gap = part.size * 0.12 if part.label else 0.0
    total = number_h + gap + label_h
    start = part.start_frame
    counter = Counter(
        from_value=part.from_value,
        to_value=part.value,
        decimals=part.decimals,
        prefix=part.prefix,
        suffix=part.suffix,
        separator=part.separator,
    )
    number_keys: dict[str, list[Keyframe]] = {
        "opacity": _fade_in(duration, start, 8),
        "scale": _keys(duration, (start, 0.92, "linear"), (start + 14, 1.0, "ease-out-cubic")),
    }
    if part.count_frames:
        number_keys["draw"] = _keys(
            duration, (start, 0.0, "linear"), (start + part.count_frames, 1.0, "ease-out-cubic")
        )
    children: list[Any] = [
        TextNode(
            id=f"{part.id}.value",
            type="text",
            x=0,
            y=-total / 2 + number_h / 2,
            counter=counter,
            font=part.font,
            size=part.size,
            color=part.color,
            width=part.width,
            max_lines=1,
            keyframes=number_keys,
        )
    ]
    if part.label:
        children.append(
            TextNode(
                id=f"{part.id}.label",
                type="text",
                x=0,
                y=total / 2 - label_h / 2,
                text=part.label,
                font=part.font,
                size=part.label_size,
                color=part.label_color,
                width=part.width,
                max_lines=2,
                keyframes={
                    "opacity": _fade_in(duration, start + max(8, part.count_frames - 8), 12)
                },
            )
        )
    return children


def _route_children(part: RoutePart, duration: int) -> list[Any]:
    def local(point: tuple[float, float]) -> tuple[float, float]:
        return ((point[0] - 0.5) * part.width, (point[1] - 0.5) * part.height)

    start = part.start_frame
    route_start = start + 8
    arrive = route_start + part.draw_frames
    children: list[Any] = []
    if part.land:
        children.append(
            PathNode(
                id=f"{part.id}.land",
                type="path",
                x=0,
                y=0,
                points=[local(p) for p in part.land],
                smooth=part.smooth,
                closed=True,
                fill=part.land_color,
                keyframes={"opacity": _fade_in(duration, start, 10)},
            )
        )
    children.append(
        PathNode(
            id=f"{part.id}.route",
            type="path",
            x=0,
            y=0,
            points=[local(p) for p in part.route],
            smooth=part.smooth,
            stroke=part.route_color,
            stroke_width=part.route_width,
            marker=Marker(radius=part.route_width * 1.4, color=part.route_color),
            keyframes={"draw": _draw_on(duration, route_start, part.draw_frames)},
        )
    )
    label_w = min(420.0, part.width)
    for name, point, appear, label in (
        ("start", part.route[0], start + 4, part.start_label),
        ("end", part.route[-1], arrive, part.end_label),
    ):
        px, py = local(point)
        children.append(
            CircleNode(
                id=f"{part.id}.{name}",
                type="circle",
                x=px,
                y=py,
                radius=18,
                fill=part.pin_color,
                stroke=part.route_color,
                stroke_width=6,
                keyframes=_pop(duration, appear),
            )
        )
        if label:
            lx = min(max(px, -part.width / 2 + label_w / 2), part.width / 2 - label_w / 2)
            children.append(
                TextNode(
                    id=f"{part.id}.{name}-label",
                    type="text",
                    x=lx,
                    y=py - 74,
                    text=label,
                    font=part.font,
                    size=part.label_size,
                    color=best_ink([part.label_backing]),
                    width=label_w,
                    max_lines=1,
                    backing=Backing(color=part.label_backing, padding=12, radius=14),
                    keyframes={"opacity": _fade_in(duration, appear + 2, 8)},
                )
            )
    return children


def _comparison_children(part: ComparisonPart, duration: int) -> list[Any]:
    gap = 24.0
    panel_w = (part.width - gap) / 2
    title_h = 2 * part.title_size * 1.15
    children: list[Any] = []
    for index, (name, side, sign) in enumerate((("left", part.left, -1), ("right", part.right, 1))):
        gid = f"{part.id}.{name}"
        cx = sign * (panel_w + gap) / 2
        ink = best_ink([side.color])
        members = [
            RectNode(
                id=f"{gid}.panel",
                type="rect",
                x=0,
                y=0,
                width=panel_w,
                height=part.height,
                radius=36,
                fill=side.color,
            ),
            TextNode(
                id=f"{gid}.title",
                type="text",
                x=0,
                y=-part.height / 2 + 40 + title_h / 2,
                text=side.title,
                font=part.font,
                size=part.title_size,
                color=ink,
                width=panel_w - 56,
                max_lines=2,
                on=f"{gid}.panel",
            ),
            TextNode(
                id=f"{gid}.value",
                type="text",
                x=0,
                y=part.height * 0.1,
                text=side.value,
                font=part.font,
                size=part.value_size,
                color=ink,
                width=panel_w - 48,
                max_lines=1,
                on=f"{gid}.panel",
            ),
        ]
        children.append(
            GroupNode(
                id=gid,
                type="group",
                x=cx,
                y=0,
                children=members,
                keyframes=_slide_in(duration, part.start_frame + index * 6, "x", cx, sign * 40),
            )
        )
    if part.vs_label:
        vid = f"{part.id}.vs"
        appear = part.start_frame + 20
        # On the panels' bottom edge, clear of both titles and values.
        children.append(
            GroupNode(
                id=vid,
                type="group",
                x=0,
                y=part.height / 2,
                keyframes=_pop(duration, appear),
                children=[
                    CircleNode(
                        id=f"{vid}.dot", type="circle", x=0, y=0, radius=58, fill=part.vs_color
                    ),
                    TextNode(
                        id=f"{vid}.text",
                        type="text",
                        x=0,
                        y=0,
                        text=part.vs_label,
                        font=part.font,
                        size=44,
                        color=best_ink([part.vs_color]),
                        width=110,
                        max_lines=1,
                        on=f"{vid}.dot",
                    ),
                ],
            )
        )
    return children
