"""KRI-1585 / KRI-1815: the informative text designs a creator picks from (A1, A2, A3, B1).

Every informative edit opens with a hook title; the facts then follow in the chosen design.
Mode A (``title_details``) gives some clips a heading and a detail line and leaves others bare.
Mode B (``running_guide``) puts one line on every clip, with no headings. B1 keeps that shape
so the research writer still emits one line per clip; KRI-1815 only changes how the line looks
(Word pop) and what the picker calls it.

Sizes are px on the 1080x1920 canvas. Text stays inside x 72–1008. A left-aligned preset also
keeps a 160px right inset (right edge ≤ 920). The block's vertical spot stays between 0.12
and 0.78.

The shape a design draws (KRI-1581):

* Hook: one row, ``source_params.phone_text_role == "hook"``, at the design's own spot.
* Fact pair (Mode A): two research rows sharing ``source_params.text_stack_v1.stack_id``. The
  heading row has ``heading_level`` 2, the detail row 3. They are laid out as one block whose
  bottom sits at ``pair_bottom_frac``; a scrim rides on the pair's first row.
* Guide line (Mode B): one research row, laid out alone at ``pair_bottom_frac``.

A row joins a design through ``source_params.text_design``. `apply_text_design` writes the
design's values as design-tier fields (`informative_text.apply_design_values`), so a field the
creator set is never overwritten and a later design switch keeps her edits.

Plate padding and radius are not text-style fields. They live on ``source_params.text_plate``
and the overlay builder copies them onto the box the phone and Skia already draw.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

TextDesignId = Literal["A1", "A2", "A3", "B1"]
TextDesignMode = Literal["title_details", "running_guide"]
TextLevelName = Literal["hook", "heading", "detail"]

# Unstyled informative rows (an older build, or a row the design does not paint) keep these.
# A chosen design writes its own colours and never reads these.
HOOK_COLOR = "#FFFFFF"
HEADING_COLOR = "#FFE7A0"
DETAIL_COLOR = "#FFFFFF"
# The automatic legibility shadow, when a row has none of its own. Designs that name a shadow
# write that instead; a design that turns the shadow off is left off (its plate or scrim is
# the legibility device).
SHADOW = {
    "shadow_enabled": True,
    "shadow_color": "#000000",
    "shadow_opacity": 0.55,
    "shadow_blur": 14.0,
    "shadow_offset_y": 3.0,
}
# Safe zone on 1080x1920: text x in 72–1008. Left-aligned presets also keep 160px on the right.
_LEFT_X = 72 / 1080
_LEFT_WIDTH = 848 / 1080
_CENTER_WIDTH = 936 / 1080
# Teardown round 1: the hook holds 0-3.4 s over the opening shot; facts start at 4 s.
HOOK_WINDOW_S = (0.0, 3.4)
FACTS_START_S = 4.0
# Word pop's active-word plate. The same padding is drawn behind the relayed word on the phone.
WORD_POP_ACCENT = "#E6FF00"
WORD_POP_INK = "#0A0A0A"
PLATE_KEY = "text_plate"


def _shadow(*, blur: float, opacity: float, offset_y: float) -> dict[str, Any]:
    return {
        "shadow_enabled": True,
        "shadow_color": "#000000",
        "shadow_opacity": opacity,
        "shadow_blur": blur,
        "shadow_offset_y": offset_y,
    }


_NO_SHADOW = {"shadow_enabled": False}


@dataclass(frozen=True)
class TextPlate:
    """Rounded box behind one text row. One plate per row, not per wrapped line."""

    opacity: float = 1.0
    radius: float = 4
    padding_x: float = 8
    padding_y: float = 4

    def as_dict(self) -> dict[str, float]:
        return {
            "padding_x": self.padding_x,
            "padding_y": self.padding_y,
            "radius": self.radius,
            "opacity": self.opacity,
        }


@dataclass(frozen=True)
class TextLevel:
    """One level of informative text (hook, heading, detail or guide line)."""

    font_family: str
    size_px: int
    color: str
    line_spacing: float = 1.05
    text_case: Literal["upper"] | None = None
    letter_spacing: float | None = None
    shadow: dict[str, Any] | None = None
    stroke_width: float | None = None
    stroke_color: str | None = None
    background_color: str | None = None
    plate: TextPlate | None = None
    animation_phases: dict[str, Any] | None = None
    effect: str | None = None

    def style_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {
            "font_family": self.font_family,
            "size_px": self.size_px,
            "color": self.color,
            "line_spacing": self.line_spacing,
            **(self.shadow if self.shadow is not None else _NO_SHADOW),
        }
        if self.text_case is not None:
            values["text_case"] = self.text_case
        if self.letter_spacing is not None:
            values["letter_spacing"] = self.letter_spacing
        if self.stroke_width is not None:
            values["stroke_width"] = self.stroke_width
        if self.stroke_color is not None:
            values["stroke_color"] = self.stroke_color
        if self.background_color is not None:
            values["background_color"] = self.background_color
        if self.animation_phases is not None:
            values["animation_phases"] = dict(self.animation_phases)
        if self.effect is not None:
            values["effect"] = self.effect
        return values


@dataclass(frozen=True)
class TextDesign:
    id: TextDesignId
    mode: TextDesignMode
    hook: TextLevel
    detail: TextLevel
    heading: TextLevel | None = None
    alignment: Literal["left", "center"] = "left"
    # Left edge (left alignment) or centre (centre alignment) of the facts.
    x_frac: float = _LEFT_X
    max_width_frac: float = _LEFT_WIDTH
    pair_bottom_frac: float = 0.70
    # Visible space between the heading's last line box and the detail's first.
    pair_gap_px: float = 12.0
    scrim: dict[str, Any] | None = None
    # "facts" rides on the pair's first row. "all" also rides on the hook, so the hook
    # window and the fact window each have the dim (they do not share a frame).
    scrim_where: Literal["facts", "all"] = "facts"
    hook_alignment: Literal["left", "center"] = "center"
    hook_x_frac: float = 0.5
    hook_y_frac: float = 0.42
    hook_max_width_frac: float = _CENTER_WIDTH

    def level(self, name: TextLevelName) -> TextLevel:
        found = getattr(self, name)
        if found is None:
            raise ValueError(f"design {self.id} has no {name} level")
        return found


_SLIDE = {"entrance": "slide", "exit": "fade"}
_FOCUS = {"entrance": "focusPull", "exit": "fade"}
_RELAY = {"entrance": "wordRelay", "exit": "none"}
# Phases replace the legacy effect. Writing ``none`` here keeps a switch off scale-up
# from leaving the row with no effect while a fresh pick still has the writer's static.
_A1_SHADOW = _shadow(blur=12, opacity=0.45, offset_y=2)
_A3_SHADOW = _shadow(blur=24, opacity=0.55, offset_y=0)
_B1_HOOK_SHADOW = _shadow(blur=0, opacity=0.35, offset_y=4)
_LABEL = TextPlate(opacity=0.90, radius=20, padding_x=28, padding_y=18)
_FACT_BOX = TextPlate(opacity=0.85, radius=14, padding_x=22, padding_y=12)
_GOLD_BOX = TextPlate(opacity=1.0, radius=14, padding_x=22, padding_y=12)
_WORD_PLATE = TextPlate(opacity=1.0, radius=12, padding_x=12, padding_y=4)

# Fonts the spec named that the registry does not have, and the face used instead:
# Literata SemiBold Italic → Literata (SemiBold, the only Literata cut).
# Schibsted Grotesk ExtraBold → Schibsted Grotesk (Bold, the only cut; nothing heavier).
# Inter Black and Inter SemiBold → Inter (Bold, the heaviest Inter cut).
TEXT_DESIGNS: dict[str, TextDesign] = {
    design.id: design
    for design in (
        TextDesign(
            id="A1",
            mode="title_details",
            # Quiet editorial serif. The rise is the existing slide (40px sideways with a fade).
            hook=TextLevel(
                "Literata",
                92,
                "#FFFAF0",
                line_spacing=1.02,
                shadow=_A1_SHADOW,
                animation_phases=_SLIDE,
                effect="none",
            ),
            heading=TextLevel(
                "Literata",
                60,
                "#FFFAF0",
                shadow=_A1_SHADOW,
                animation_phases=_SLIDE,
                effect="none",
            ),
            detail=TextLevel(
                "Inter Medium",
                40,
                "#FFFAF0",
                line_spacing=1.25,
                shadow=_A1_SHADOW,
                animation_phases=_SLIDE,
                effect="none",
            ),
            alignment="left",
            x_frac=_LEFT_X,
            # ~28 characters at 40px, inside the 160px right inset.
            max_width_frac=0.52,
            pair_bottom_frac=0.74,
            pair_gap_px=12.0,
            scrim={"top_frac": 0.52, "opacity": 0.55, "color": "#000000"},
            hook_alignment="left",
            hook_x_frac=_LEFT_X,
            hook_y_frac=0.30,
            hook_max_width_frac=_LEFT_WIDTH,
        ),
        TextDesign(
            id="A2",
            mode="title_details",
            # Bold labels. The box spring is the existing scale-up (0.6 → 1 over 0.6s).
            hook=TextLevel(
                "Schibsted Grotesk",
                104,
                "#FFFFFF",
                line_spacing=1.02,
                letter_spacing=-0.02,
                shadow=_NO_SHADOW,
                background_color="#111111",
                plate=_LABEL,
                effect="scale-up",
            ),
            heading=TextLevel(
                "Schibsted Grotesk",
                64,
                "#111111",
                line_spacing=1.0,
                shadow=_NO_SHADOW,
                background_color="#FFD84D",
                plate=_GOLD_BOX,
                effect="scale-up",
            ),
            detail=TextLevel(
                "Inter",
                42,
                "#FFFFFF",
                shadow=_NO_SHADOW,
                background_color="#111111",
                plate=_FACT_BOX,
                effect="scale-up",
            ),
            alignment="left",
            x_frac=_LEFT_X,
            max_width_frac=_LEFT_WIDTH,
            pair_bottom_frac=0.68,
            pair_gap_px=12.0,
            hook_alignment="center",
            hook_x_frac=0.5,
            hook_y_frac=0.40,
            hook_max_width_frac=_CENTER_WIDTH,
        ),
        TextDesign(
            id="A3",
            mode="title_details",
            # Centred display serif, all white. Tracking-in is Focus Pull.
            hook=TextLevel(
                "Instrument Serif",
                140,
                "#FFFFFF",
                line_spacing=1.02,
                shadow=_A3_SHADOW,
                animation_phases=_FOCUS,
                effect="none",
            ),
            heading=TextLevel(
                "Instrument Serif",
                128,
                "#FFFFFF",
                line_spacing=1.0,
                shadow=_A3_SHADOW,
                animation_phases=_FOCUS,
                effect="none",
            ),
            detail=TextLevel(
                "Inter Medium",
                42,
                "#FFFFFF",
                letter_spacing=0.02,
                shadow=_A3_SHADOW,
                animation_phases=_FOCUS,
                effect="none",
            ),
            alignment="center",
            x_frac=0.5,
            # ~30 characters at 42px, centred inside x 72–1008.
            max_width_frac=0.60,
            pair_bottom_frac=0.66,
            pair_gap_px=8.0,
            # The spec's radial dim has no scrim shape the phone accepts. This is the
            # existing vertical scrim, feathered from mid-frame. See the module note.
            scrim={"top_frac": 0.34, "opacity": 0.40, "color": "#000000"},
            scrim_where="all",
            hook_alignment="center",
            hook_x_frac=0.5,
            hook_y_frac=0.42,
            hook_max_width_frac=_CENTER_WIDTH,
        ),
        TextDesign(
            id="B1",
            mode="running_guide",
            # Word pop. Words take the anchor one at a time (Word Relay).
            hook=TextLevel(
                "Inter",
                96,
                "#FFFFFF",
                text_case="upper",
                shadow=_B1_HOOK_SHADOW,
                stroke_width=6,
                stroke_color="#000000",
                animation_phases=_RELAY,
                effect="none",
            ),
            detail=TextLevel(
                "Inter",
                60,
                WORD_POP_INK,
                text_case="upper",
                shadow=_NO_SHADOW,
                background_color=WORD_POP_ACCENT,
                plate=_WORD_PLATE,
                animation_phases=_RELAY,
                effect="none",
            ),
            alignment="center",
            x_frac=0.5,
            # About three or four uppercase words, centred inside the safe zone.
            max_width_frac=0.78,
            pair_bottom_frac=0.70,
            hook_alignment="center",
            hook_x_frac=0.5,
            hook_y_frac=0.36,
            hook_max_width_frac=_CENTER_WIDTH,
        ),
    )
}


def default_design(*, asks_for_subtitles: bool) -> TextDesign:
    """The agent's pick before the creator chooses: B1 for a subtitle ask, A2 otherwise."""
    return TEXT_DESIGNS["B1" if asks_for_subtitles else "A2"]


def design_level_values(design_id: str, level: TextLevelName) -> dict:
    return TEXT_DESIGNS[design_id].level(level).style_values()


def row_level(row: dict, design: TextDesign) -> TextLevelName | None:
    """Which level of ``design`` a row is drawn in, or None for a row the design leaves alone."""
    from app.pipeline.informative_text import HOOK_ROLE  # noqa: PLC0415
    from app.pipeline.text_stack_layout import STACK_LAYOUT_PARAM  # noqa: PLC0415

    source = row.get("source_params") or {}
    if source.get("phone_text_role") == HOOK_ROLE:
        return "hook"
    if not isinstance(source.get("research"), dict):
        return None
    stack = source.get(STACK_LAYOUT_PARAM) or {}
    if design.heading is not None and stack.get("heading_level") == 2:
        return "heading"
    return "detail"


def _line_box_trailing_px(level: TextLevel) -> float:
    """The space a level's last line box holds below its ink box at the level's line spacing.

    The stack layout anchors the last line's own height; the design's bottom is raised by the
    difference so the block's bottom sits on ``pair_bottom_frac``.
    """
    import skia  # noqa: PLC0415

    from app.pipeline.text_overlay_skia import _resolve_typeface_for_overlay  # noqa: PLC0415

    face = _resolve_typeface_for_overlay({"font_family": level.font_family}).typeface
    metrics = skia.Font(face, level.size_px).getMetrics()
    return (metrics.fDescent - metrics.fAscent) * (level.line_spacing - 1)


def _apply(row: dict, values: dict[str, Any], design_id: str) -> None:
    """Write ``values`` as design fields, first dropping what an earlier design wrote that this
    one does not (A1's tracking, A2's plate). Her own fields stay untouched."""
    from app.pipeline.informative_text import (  # noqa: PLC0415
        DESIGN_FIELDS_KEY,
        apply_design_values,
        creator_fields,
    )

    earlier = set((row.get("source_params") or {}).get(DESIGN_FIELDS_KEY) or [])
    for field in earlier - set(values) - creator_fields(row):
        row.pop(field, None)
    apply_design_values(row, values, design_id)


def _set_plate(row: dict, plate: TextPlate | None) -> None:
    source = row.setdefault("source_params", {})
    if plate is None:
        source.pop(PLATE_KEY, None)
    else:
        source[PLATE_KEY] = plate.as_dict()


def _with_writer_tag(row: dict) -> dict:
    """Read the research writer's own tag (KRI-1580 ``research.design``: ``id``, ``level``,
    ``pair``) into this module's shape, and return the row's ``source_params``.

    A ``text_design`` already on the row wins, so a later design switch keeps its pick. A pair
    becomes one ``text_stack_v1`` group: the heading at level 2, the detail at level 3.
    """
    from app.pipeline.informative_text import DESIGN_ID_KEY, HOOK_ROLE  # noqa: PLC0415
    from app.pipeline.text_stack_layout import STACK_LAYOUT_PARAM  # noqa: PLC0415

    source = dict(row.get("source_params") or {})
    tag = (
        (source.get("research") or {}).get("design")
        if isinstance(source.get("research"), dict)
        else None
    )
    if not isinstance(tag, dict) or tag.get("id") not in TEXT_DESIGNS:
        return source
    source.setdefault(DESIGN_ID_KEY, tag["id"])
    level, pair = tag.get("level"), tag.get("pair")
    if level == "hook":
        source.setdefault("phone_text_role", HOOK_ROLE)
    elif level in ("heading", "detail") and pair is not None:
        source.setdefault(
            STACK_LAYOUT_PARAM,
            {"stack_id": f"pair-{pair}", "heading_level": 2 if level == "heading" else 3},
        )
    row["source_params"] = source
    return source


def apply_text_design(rows: list[dict]) -> list[dict]:
    """Style every hook and research row that names a design, in place.

    The hook keeps the design's spot (its position fields are design-tier, so placement leaves
    them). Facts get the design's face, size, colour and wrap width, and join a
    ``text_stack_v1`` group at the design's corner; the stack layout then measures each pair
    as one block. Rows naming no known design are left as they are.
    """
    from app.pipeline.informative_text import (  # noqa: PLC0415
        DESIGN_ID_KEY,
        authored_fields,
    )
    from app.pipeline.text_stack_layout import STACK_LAYOUT_PARAM  # noqa: PLC0415

    scrimmed: set[str] = set()
    for row in rows:
        source = _with_writer_tag(row)
        design = TEXT_DESIGNS.get(str(source.get(DESIGN_ID_KEY) or ""))
        level_name = row_level(row, design) if design is not None else None
        if design is None or level_name is None:
            continue
        level = design.level(level_name)
        values = level.style_values()
        if level_name == "hook":
            values.update(
                position="custom",
                x_frac=design.hook_x_frac,
                y_frac=design.hook_y_frac,
                alignment=design.hook_alignment,
                max_width_frac=design.hook_max_width_frac,
            )
            if design.scrim is not None and design.scrim_where == "all":
                values["scrim"] = dict(design.scrim)
            _apply(row, values, design.id)
            _set_plate(row, level.plate)
            continue
        values.update(alignment=design.alignment, max_width_frac=design.max_width_frac)
        stack = dict((row.get("source_params") or {}).get(STACK_LAYOUT_PARAM) or {})
        stack_id = str(stack.get("stack_id") or row.get("id"))
        if design.scrim is not None and stack_id not in scrimmed:
            values["scrim"] = dict(design.scrim)
            scrimmed.add(stack_id)
        _apply(row, values, design.id)
        _set_plate(row, level.plate)
        stack.update(
            stack_id=stack_id,
            corner="bottom_left" if design.alignment == "left" else "bottom",
            bottom_frac=round(
                design.pair_bottom_frac - _line_box_trailing_px(design.detail) / 1920, 6
            ),
            shaped=True,
        )
        if level_name == "detail" and stack.get("heading_level") == 3:
            stack["gap_before_px"] = design.pair_gap_px
        row["source_params"][STACK_LAYOUT_PARAM] = stack
        # The corner's edge, not a recorded spot: the stack layout still places the block.
        if "x_frac" not in authored_fields(row):
            row.update(position="custom", x_frac=design.x_frac)
    return rows
