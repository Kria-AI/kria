"""Generated scenes: the designer's rules the scene checker cannot make (KRI-1707).

`check_scene_doc` (KRI-1705) refuses what breaks the frame or the renderer. A designed scene
must also:

1. Say only what the creator said or kept. Each number on screen must appear in her passage,
   a research fact she kept or the prompt she picked or wrote, or be covered by a citation:
   the model's own record of which of her words a shown fact comes from. A citation's quote
   must be verbatim in the source it names. Language policy (DECISIONS.md 2026-10-21): the
   model maps "seventy-three percent" to "73%" in that structured field and this code only
   checks it, so no number words, name lists or language tables live here.
2. Fit its words in their boxes. The checker measures the declared box, not the glyphs, so a
   long Turkish word in a narrow box passes it and fails only at render. This measures each
   word with the face's advance widths at the smallest size the renderer may shrink to.
3. Use only the faces this step offers (`SCENE_FONTS`) and no emoji: the colour emoji face
   exists only in the worker image, so an emoji that passes here can fail a render elsewhere,
   and a scene has no use for one.
4. Draw pictures only when the creator agreed to them (KRI-1714), at most as many as she agreed
   to, each one asked for in the answer's ``pictures`` with the words of hers it depicts, and no
   text straight on a picture background: the picture is made after the design, so the checker
   cannot measure what the text sits on.

What rule 1 does not catch: an invented name or claim without a digit and without a citation,
a citation whose quote is real but does not mean the number shown, a wrong claim built from her
real words, and a pitch's shirt numbers, which sit beside real names but are skipped as slot
numbers. The skill asks the model to cite every name and figure; the server checks
digits and quotes only.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.pipeline import font_coverage
from app.pipeline.scene_doc import (
    CANVAS_H,
    CANVAS_W,
    DEFAULT_FONT,
    MIN_TEXT_PX,
    ArrowNode,
    AssetId,
    BigNumberPart,
    ComparisonPart,
    Counter,
    GroupNode,
    LineNode,
    ListPart,
    PictureBackground,
    PictureNode,
    PitchPart,
    RectNode,
    RoutePart,
    SceneDoc,
    SceneIssue,
    TextNode,
    compile_primitives,
    matrix_scale,
)
from app.text_fold import loose_words

# Faces with a passing scene render in the prod image (`make verify-scenes`, KRI-1705). A face
# joins only with a render behind it; the checker's glyph fallback may still pick a script face.
STYLE_FONTS: tuple[str, ...] = (
    "Anybody",
    "Big Shoulders Display",
    "Archivo Black",
    "Bricolage Grotesque",
    "Host Grotesk",
)
SCENE_FONTS: tuple[str, ...] = (DEFAULT_FONT, "Noto Sans Arabic Bold", *STYLE_FONTS)
# Also offered to a graphic over her footage (KRI-1830): she asks for handwriting and light titles.
GRAPHIC_FONTS: tuple[str, ...] = (
    "Instrument Serif",
    "Instrument Serif Italic",
    "Playfair Display Regular",
    "Nothing You Could Do",
    "Zeyada",
    "Great Vibes",
)
# A filled shape over this much of the frame darkens or hides the footage.
_COVERS_FRAC = 0.5
# Each picture is a paid image (KRI-1714): two per scene is the cap, not the default.
MAX_SCENE_PICTURES = 2

# Separators inside one number ("1,200", "3.9", "1 200"); the digits around them are one value.
_IN_NUMBER = frozenset(".,'   ")
# A run of at most this many non-letter characters keeps numbers in one group ("4-3-3", "3 - 1").
_GROUP_GAP = 3
# Advance of a character the face has no glyph for (an emoji, drawn by Noto Color Emoji).
_MISSING_ADVANCE_EM = 1.2


class Citation(BaseModel):
    """The model's record of where one shown fact comes from."""

    model_config = ConfigDict(extra="forbid")

    shown: str = Field(min_length=1, max_length=120)
    source: Literal["passage", "facts", "prompt"]
    quote: str = Field(min_length=1, max_length=300)


@dataclass(frozen=True)
class Sources:
    """The creator's words a scene may state: what she said, kept, and picked or wrote."""

    passage: str
    facts: tuple[str, ...]
    prompt: str

    def texts(self, source: str) -> tuple[str, ...]:
        if source == "passage":
            return (self.passage,)
        if source == "facts":
            return self.facts
        return (self.prompt,)

    def all_texts(self) -> tuple[str, ...]:
        return (self.passage, *self.facts, self.prompt)


# --- faces and pictures -------------------------------------------------------------------


def menu_font(look_font: str | None) -> str:
    """The face a scene sets its text in: the edit's own when the menu has it, else Inter."""
    return look_font if look_font in SCENE_FONTS else DEFAULT_FONT


def covered_footage_issues(doc: SceneDoc) -> list[SceneIssue]:
    """A filled rect over most of the frame: a graphic leaves her footage as it is (KRI-1830)."""
    return [
        SceneIssue(
            "footage_covered",
            path,
            "This darkens or hides her footage. Take it out: only the graphic is on top.",
        )
        for node, path in _walk(doc.nodes, "nodes")
        if isinstance(node, RectNode)
        and node.fill is not None
        and node.width * node.height >= _COVERS_FRAC * CANVAS_W * CANVAS_H
    ]


def restrict_fonts(
    raw: dict[str, Any], look_font: str | None, *, graphic: bool = False
) -> list[SceneIssue]:
    """Repair, in place, a face outside the menu to the edit's face (one clear fix)."""
    offered = (*SCENE_FONTS, *GRAPHIC_FONTS) if graphic else SCENE_FONTS
    allowed = menu_font(look_font)
    repairs: list[SceneIssue] = []

    def visit(nodes: Any, prefix: str) -> None:
        if not isinstance(nodes, list):
            return
        for index, node in enumerate(nodes):
            if not isinstance(node, dict):
                continue
            path = f"{prefix}.{index}"
            font = node.get("font")
            if font is not None and font not in offered:
                repairs.append(
                    SceneIssue("font_not_offered", f"{path}.font", f"{font!r} is not offered")
                )
                node["font"] = allowed
            visit(node.get("children"), f"{path}.children")

    visit(raw.get("nodes"), "nodes")
    return repairs


class PictureAsk(BaseModel):
    """One picture the designer asks for: generated after the design, drawn where the scene names
    ``id``. ``quote`` is her words the picture depicts, checked like a fact's."""

    model_config = ConfigDict(extra="forbid")

    id: AssetId
    prompt: str = Field(min_length=1, max_length=300)
    source: Literal["passage", "facts", "prompt"]
    quote: str = Field(min_length=1, max_length=300)


@dataclass(frozen=True)
class PictureCheck:
    """``asks`` are the pictures the scene draws, in the answer's order; an asked picture the
    scene never draws is dropped (a repair), so it is never paid for."""

    issues: list[SceneIssue]
    asks: list[PictureAsk]
    repairs: list[SceneIssue]


def _drawn(doc: SceneDoc) -> list[tuple[str, str]]:
    """(asset id, path) of every picture the document draws."""
    drawn = (
        [(doc.background.asset_id, "background")]
        if isinstance(doc.background, PictureBackground)
        else []
    )
    drawn += [
        (node.asset_id, path)
        for node, path in _walk(doc.nodes, "nodes")
        if isinstance(node, PictureNode)
    ]
    return drawn


def _text_on_picture(doc: SceneDoc) -> list[SceneIssue]:
    if not isinstance(doc.background, PictureBackground):
        return []
    unbacked = {
        _owner_path(primitive.path): None
        for primitive in compile_primitives(doc)
        if isinstance(primitive.node, TextNode)
        and primitive.node.backing is None
        and primitive.node.on is None
    }
    return [
        SceneIssue(
            "text_on_picture",
            path,
            "text on a picture background needs a `backing` or must sit `on` a filled node",
        )
        for path in unbacked
    ]


# A photo card is the scene's picture, not a thumbnail: at least this big (px on the 1080 canvas).
MIN_PHOTO_W = 480.0
MIN_PHOTO_H = 600.0


def photo_issues(doc: SceneDoc, photo: str | None, name: str = "") -> list[SceneIssue]:
    """The idea is the photo of someone: a scene that never draws the offered photo is the wrong
    scene (a list of her words, with no face), so it goes back once."""
    if photo is None:
        return []
    drawn = [(asset, path) for asset, path in _drawn(doc) if asset == photo]
    if drawn:
        small = [
            node
            for node, _path in _walk(doc.nodes, "nodes")
            if isinstance(node, PictureNode)
            and node.asset_id == photo
            and (node.width < MIN_PHOTO_W or node.height < MIN_PHOTO_H)
        ]
        return [
            SceneIssue(
                "photo_too_small",
                node.id,
                f"the photo is the scene: draw it at least {MIN_PHOTO_W:g} by {MIN_PHOTO_H:g}",
            )
            for node in small
        ]
    return [
        SceneIssue(
            "photo_not_drawn",
            "background",
            f"this scene is the photo of {name or 'the subject'}: draw it with "
            f'`asset_id: "{photo}"`, in a photo-wash or photo-card style',
        )
    ]


def picture_issues(
    doc: SceneDoc,
    asks: list[PictureAsk],
    offered: int,
    sources: Sources,
    photo: str | None = None,
) -> PictureCheck:
    """``photo`` is the id of a stored real photo the designer was offered (``scene_photos``): the
    scene may draw it without asking for it, and it never counts against ``offered``."""
    drawn = [(asset, path) for asset, path in _drawn(doc) if asset != photo]
    if not offered:
        issues = [
            SceneIssue("picture_not_offered", path, "no pictures are offered; use a colour")
            for _asset, path in drawn
        ]
        if asks:
            issues.append(SceneIssue("picture_not_offered", "pictures", "ask for no pictures"))
        return PictureCheck(issues + _text_on_picture(doc), [], [])
    issues: list[SceneIssue] = []
    repairs: list[SceneIssue] = []
    seen: set[str] = set()
    for index, ask in enumerate(asks):
        if ask.id in seen:
            issues.append(
                SceneIssue("duplicate_picture", f"pictures.{index}", f"{ask.id!r} is asked twice")
            )
        seen.add(ask.id)
    drawn_ids = {asset for asset, _path in drawn}
    issues += [
        SceneIssue("unknown_picture", path, f"{asset!r} is not in `pictures`; ask for it there")
        for asset, path in drawn
        if asset not in seen
    ]
    if len(drawn_ids) > offered:
        issues.append(
            SceneIssue(
                "too_many_pictures", "pictures", f"draw at most {offered} different pictures"
            )
        )
    kept: list[PictureAsk] = []
    for index, ask in enumerate(asks):
        if ask.id not in drawn_ids:
            repairs.append(
                SceneIssue("picture_unused", f"pictures.{index}", f"{ask.id!r} is never drawn")
            )
        elif not quote_found(ask.quote, sources.texts(ask.source)):
            issues.append(
                SceneIssue(
                    "picture_not_grounded",
                    f"pictures.{index}",
                    f"the quote {ask.quote!r} is not in the creator's {ask.source}; a picture "
                    "shows only what her words describe",
                )
            )
        elif ask.id not in {k.id for k in kept}:
            kept.append(ask)
    issues += _text_on_picture(doc)
    return PictureCheck(issues, kept, repairs)


def emoji_issues(doc: SceneDoc) -> list[SceneIssue]:
    return [
        SceneIssue("emoji_not_offered", path, "the scene's faces draw no emoji; drop them")
        for path, text in _shown_texts(doc)
        if font_coverage.drop_color_emoji(text) != text
    ]


# --- rule 1: facts ------------------------------------------------------------------------


def number_groups(text: str) -> list[tuple[str, ...]]:
    """Numbers in reading order, grouped when only a short non-letter gap sits between them.

    "Our 4-3-3" -> [("4", "3", "3")]; "€1,200/mo" -> [("1200",)]; "30-year at 3.9%" ->
    [("30",), ("39",)]. A value is its digits with in-number separators dropped, so "1.200"
    and "1,200" are one value. Any letter, of any script, ends a group.
    """
    groups: list[tuple[str, ...]] = []
    current: list[str] = []
    digits: list[str] = []
    gap = 0
    index = 0
    while index < len(text):
        ch = text[index]
        if ch.isdecimal():
            digits.append(str(int(ch)))
            index += 1
            continue
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if digits and ch in _IN_NUMBER and nxt.isdecimal():
            index += 1
            continue
        if digits:
            current.append("".join(digits))
            digits = []
            gap = 0
        if ch.isalpha() or gap >= _GROUP_GAP:
            if current:
                groups.append(tuple(current))
                current = []
        elif current:
            gap += 1
        index += 1
    if digits:
        current.append("".join(digits))
    if current:
        groups.append(tuple(current))
    return groups


def _values(text: str) -> list[str]:
    return [value for group in number_groups(text) for value in group]


def _contains(haystack: list[str], needle: list[str] | tuple[str, ...]) -> bool:
    size = len(needle)
    return size > 0 and any(
        haystack[i : i + size] == list(needle) for i in range(len(haystack) - size + 1)
    )


def _shown_texts(doc: SceneDoc) -> Iterator[tuple[str, str]]:
    """(path, text) for every string a viewer reads, from the document, not the compiled parts.

    Numbers the parts generate (list badges, shirt numbers) are not claims and are skipped.
    """
    for node, path in _walk(doc.nodes, "nodes"):
        if isinstance(node, TextNode):
            if node.counter is not None:
                yield from _counter_texts(node.counter, path)
            elif node.text:
                yield path, node.text
        elif isinstance(node, ListPart):
            for index, item in enumerate(node.items):
                yield f"{path}.items.{index}", item
        elif isinstance(node, BigNumberPart):
            counter = Counter(
                from_value=node.from_value,
                to_value=node.value,
                decimals=node.decimals,
                prefix=node.prefix,
                suffix=node.suffix,
                separator=node.separator,
            )
            yield from _counter_texts(counter, path)
            if node.label:
                yield f"{path}.label", node.label
        elif isinstance(node, RoutePart):
            for name in ("start_label", "end_label"):
                if label := getattr(node, name):
                    yield f"{path}.{name}", label
        elif isinstance(node, ComparisonPart):
            for side in ("left", "right"):
                for field in ("title", "value"):
                    yield f"{path}.{side}.{field}", getattr(getattr(node, side), field)
        elif isinstance(node, PitchPart):
            yield f"{path}.formation", node.formation
            for index, player in enumerate(node.players or []):
                if player.name:
                    yield f"{path}.players.{index}.name", player.name


def _counter_texts(counter: Counter, path: str) -> Iterator[tuple[str, str]]:
    yield f"{path}.value", counter.value_at(1.0)
    # Counting up from 0 is motion, not a claim; another start value is shown and is one.
    if counter.from_value != 0:
        yield f"{path}.from_value", counter.value_at(0.0)


def quote_found(quote: str, texts: tuple[str, ...]) -> bool:
    """The quote's words, in order, in one of the texts (case, Turkish i and accents folded)."""
    words = loose_words(quote)
    return any(_contains(loose_words(text), words) for text in texts)


def grounding_issues(
    doc: SceneDoc, citations: list[Citation], sources: Sources
) -> list[SceneIssue]:
    issues: list[SceneIssue] = []
    valid: list[Citation] = []
    for index, citation in enumerate(citations):
        if quote_found(citation.quote, sources.texts(citation.source)):
            valid.append(citation)
        else:
            issues.append(
                SceneIssue(
                    "quote_not_found",
                    f"facts.{index}",
                    f"the quote {citation.quote!r} is not in the creator's {citation.source}; "
                    "cite her exact words or drop the fact",
                )
            )
    source_values = [_values(text) for text in sources.all_texts()]
    cited_values = [_values(citation.shown) for citation in valid]
    for path, text in _shown_texts(doc):
        for group in number_groups(text):
            if any(_contains(values, group) for values in source_values + cited_values):
                continue
            issues.append(
                SceneIssue(
                    "ungrounded_number",
                    path,
                    f"{'-'.join(group)} in {text!r} is not in the creator's words or kept facts; "
                    "show only figures she gave, citing the words that say them",
                )
            )
    return issues


# --- rule 2: fit --------------------------------------------------------------------------


@lru_cache(maxsize=32)
def _advances(family: str) -> tuple[dict[int, float], float]:
    """Advance width per codepoint in em, and the space's, for one registry face."""
    entry = font_coverage._registry().get("fonts", {}).get(family)
    if entry is None:
        return {}, 0.3
    font = font_coverage._font(entry["file"])
    upem = font["head"].unitsPerEm
    metrics = font["hmtx"].metrics
    widths = {
        cp: metrics[name][0] / upem for cp, name in font_coverage._cmap(entry["file"]).items()
    }
    return widths, widths.get(ord(" "), 0.3)


def _word_em(word: str, widths: dict[int, float]) -> float:
    total = 0.0
    for ch in word:
        if unicodedata.combining(ch) or unicodedata.category(ch) == "Cf":
            continue
        total += widths.get(ord(ch), _MISSING_ADVANCE_EM)
    return total


def fit_issues(doc: SceneDoc) -> list[SceneIssue]:
    """Text that cannot fit its box even at the smallest size the renderer may shrink it to.

    Advance widths without kerning or shaping: kerning only narrows Latin text, so a pass here
    is a safe pass there. Shaped scripts (Arabic) are approximate; the render verdict decides.
    """
    issues: list[SceneIssue] = []
    for primitive in compile_primitives(doc):
        node = primitive.node
        if not isinstance(node, TextNode):
            continue
        scale = max(matrix_scale(primitive.matrices[primitive.probe_frame]), 1e-6)
        size = min(node.size, MIN_TEXT_PX / scale)
        text = max(primitive.texts or (node.text or "",), key=len)
        widths, space = _advances(node.font)
        lines, line_w = 1, 0.0
        path = _owner_path(primitive.path) if primitive.generated else primitive.path
        problem = None
        for word in text.split():
            width = _word_em(word, widths) * size
            if width > node.width:
                problem = (
                    f"{word!r} is {width:.0f} units wide at the smallest readable size and the "
                    f"box is {node.width:.0f}; widen the box or show a shorter phrase of her words"
                )
                break
            needed = width if line_w == 0 else line_w + space * size + width
            if needed > node.width:
                lines, line_w = lines + 1, width
            else:
                line_w = needed
        if problem is None and lines > node.max_lines:
            problem = (
                f"the text needs {lines} lines at the smallest readable size and the box allows "
                f"{node.max_lines}; allow more lines, widen the box or say less"
            )
        if problem is not None:
            issues.append(SceneIssue("text_overflow", path, f"{node.id}: {problem}"))
    return issues


MIN_LINE_TEXT_CONTRAST = 3.0  # the drawn-text check's own floor (scene_render)
PLAIN_CAPTION_SIZE_RATIO = 1.5
MIN_PLAIN_CAPTION_TEXTS = 3  # a title and one line is a layout; three or more lines is captions


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def line_over_text_issues(doc: SceneDoc) -> list[SceneIssue]:
    """A line or arrow drawn across text in a colour that cannot be read against the text.

    The render refuses it as ``contrast N:1 under 3.0:1`` after the paid call and the scene fails
    for good; named here, the repair turn fixes it. The text box is its own: centred on ``y``,
    ``width`` wide, ``size * line_height`` tall for each line it may use. Nodes inside a group
    are not placed on the scene's own axes, so only top-level nodes are checked, and a text with
    a backing or sitting ``on`` a fill is read against that, not against the line.
    """
    texts = [n for n in doc.nodes if isinstance(n, TextNode) and n.backing is None and n.on is None]
    issues: list[SceneIssue] = []
    for line in doc.nodes:
        if not isinstance(line, LineNode | ArrowNode):
            continue
        xs = [line.x + p[0] for p in line.points]
        ys = [line.y + p[1] for p in line.points]
        for text in texts:
            half_h = text.size * text.line_height * text.max_lines / 2
            half_w = text.width / 2
            across = (
                min(ys) - line.width / 2 <= text.y + half_h
                and max(ys) + line.width / 2 >= text.y - half_h
                and min(xs) <= text.x + half_w
                and max(xs) >= text.x - half_w
            )
            if across and _contrast(line.color, text.color) < MIN_LINE_TEXT_CONTRAST:
                issues.append(
                    SceneIssue(
                        "line_over_text",
                        f"nodes.{line.id}",
                        f"{line.id} crosses {text.id} and its colour reads under "
                        f"{MIN_LINE_TEXT_CONTRAST:.0f}:1 against the text; move it clear of the "
                        "text or pick a colour that contrasts with it",
                    )
                )
    return issues


def plain_caption_issues(doc: SceneDoc) -> list[SceneIssue]:
    """Only text, in one face at nearly one size: the spoken words again, which the captions
    already show. A scene earns its place with a figure, a picture, a drawn shape, or a real
    jump in scale."""
    nodes = [node for node, _ in _walk(doc.nodes, "nodes")]
    texts = [n for n in nodes if isinstance(n, TextNode)]
    if len(texts) < MIN_PLAIN_CAPTION_TEXTS or len(texts) != len(nodes):
        return []
    sizes = [n.size for n in texts]
    if len({n.font for n in texts}) == 1 and max(sizes) / min(sizes) <= PLAIN_CAPTION_SIZE_RATIO:
        return [
            SceneIssue(
                "plain_captions",
                "nodes",
                "this is her words typeset in one face at one size, which her captions already "
                "show. Make one thing the scene: a large figure or word, a drawn line or shape, "
                "or a picture, with a second face or a clear jump in scale",
            )
        ]
    return []


def _owner_path(path: str) -> str:
    """A part's generated text is fixed through the part: report the part's own path."""
    return ".".join(path.split(".")[:2])


def _walk(nodes: list[Any], prefix: str) -> Iterator[tuple[Any, str]]:
    for index, node in enumerate(nodes):
        path = f"{prefix}.{index}"
        yield node, path
        if isinstance(node, GroupNode):
            yield from _walk(node.children, f"{path}.children")


__all__ = [
    "MAX_SCENE_PICTURES",
    "GRAPHIC_FONTS",
    "SCENE_FONTS",
    "STYLE_FONTS",
    "Citation",
    "PictureAsk",
    "PictureCheck",
    "covered_footage_issues",
    "emoji_issues",
    "Sources",
    "fit_issues",
    "grounding_issues",
    "line_over_text_issues",
    "plain_caption_issues",
    "menu_font",
    "number_groups",
    "picture_issues",
    "photo_issues",
    "quote_found",
    "restrict_fonts",
]
