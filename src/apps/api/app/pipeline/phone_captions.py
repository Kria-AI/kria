"""Compile cloud caption cues into native phone text layers (KRI-132).

Shared by the "Talking to camera" (subtitled) phone lane
(`app.pipeline.phone_subtitled_plan.compile_phone_subtitled_plan`) and, in a
follow-up phase, the narrated phone lane -- both burn cloud caption cues the
same way the cloud renderer does
(`app.tasks.generative_build._render_subtitled_variant` for subtitled;
`assemble_narrated` for narrated) and both need those SAME cues expressed as
native `PortableTextLayer`s instead of an ASS file. See
`app.pipeline.phone_voiceover_montage_plan` / `app.pipeline.phone_guided_plan` for the
sibling phone compilers this module mirrors in structure, style, and
fail-closed error handling.

Cue shape (verified against the cloud producer,
`app.pipeline.captions.build_plain_cues`, captions.py:127-199, and its
callers in `app.tasks.generative_build._render_subtitled_variant`,
~generative_build.py:20958-20988): each cue is
``{"text": str, "start_s": float, "end_s": float}`` with an OPTIONAL
``"words"`` list of per-word timings, ``[{"text": str, "start_s": float,
"end_s": float}, ...]``, attached when the cue-building call passes
``attach_words=True`` (always true on the subtitled/narrated caption paths).
Word times share the SAME (base-clip) time coordinate as the cue's own
``start_s``/``end_s`` -- they are NOT relative to the cue's start. This exact
shape survives `correct_caption_cues` (`app.pipeline.caption_correct`) and
`resplit_cues_into_sentences` (`captions.py`), both of which run before a cue
reaches this compiler.

No media is downloaded or rendered here; only `PortableTextLayer` geometry is
compiled, exactly like `portable_text_layout.compile_text_overlay`, which
this module delegates to for every actual layout/font/shaping decision so
captions render identically to every other phone text layer.

The phone engine draws the Kria watermark over every export (KRI-548), so a
cue whose lines would run under it is re-broken around it -- see
`watermark_keepout_rect` and `_make_room_for_watermark`. This is phone-only:
the cloud burn carries no mark and never calls this module.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from app.agents._schemas.text_animation_phases import TextAnimationPhases
from app.kria.portable_text import PortableTextLayer
from app.kria.render_assets import RenderAsset
from app.pipeline.phone_guided_plan import UnsupportedPhonePlan
from app.services.editor_limits import (
    CAPTION_SIZE_EARLIER_MAX_PX,
    CAPTION_SIZE_MAX_PX,
    CAPTION_SIZE_MIN_PX,
)
from app.text_fold import same_word

# Caption look, mirrored from the cloud burn (`app.pipeline.narrated_assembler
# .CAPTION_FONT` and `app.pipeline.captions._ass_header_for`'s
# ``fontsize=78``): TikTok Sans at 78px, white fill, Treatment F (zero stroke,
# 3-layer glyph-hugging shadow). Both caption styles ("sentence" and "word")
# share this size/font -- only the effect and (for "word") the per-word
# highlight differ, exactly like the two cloud ASS styles share one
# `_ass_caption_header` call.
CAPTION_FONT_FAMILY = "TikTok Sans"
_CAPTION_TEXT_SIZE_PX = 78
_CAPTION_OUTLINE_PX = 0
_CAPTION_LEGACY_OUTLINE_PX = 4
_CAPTION_TEXT_COLOR = "#FFFFFF"
_CAPTION_HYBRID_F_MID = "caption_hybrid_f_mid"
# `captions.py::_ACTIVE_WORD_ASS_COLOR` is ``"&H0016CC84"`` -- ASS BGR order,
# so (B, G, R) = (0x16, 0xCC, 0x84) is this exact lime in "#RRGGBB".
_CAPTION_HIGHLIGHT_COLOR = "#84CC16"

# `captions.py::SUBTITLED_CAPTION_MARGIN_V` (384) is a pixel MarginV defined
# against a fixed 1920px-tall ASS PlayRes canvas. Convert it to a
# canvas-independent bottom-margin fraction so this compiler can target
# whatever portrait canvas height the phone recipe actually carries (the
# phone story canvas is 1080x1920 today, but this keeps the math honest
# rather than hardcoding 1920 a second time).
_CLOUD_CAPTION_CANVAS_HEIGHT_PX = 1920.0
_SUBTITLED_CAPTION_MARGIN_V = 384.0
_CAPTION_BOTTOM_MARGIN_FRAC = _SUBTITLED_CAPTION_MARGIN_V / _CLOUD_CAPTION_CANVAS_HEIGHT_PX

# Mirrors `EditRecipeV2.text_layers`'s own `Field(max_length=500)` (app/kria/
# recipes_v2.py). Not imported directly -- this module must stay usable
# without constructing a recipe -- but kept in lockstep by
# `test_matches_edit_recipe_v2_text_layer_cap` in this module's test suite.
MAX_CAPTION_LAYERS = 500

# A cue this short after clamping carries no meaningful on-screen window;
# mirrors the minimum cue floor `app.pipeline.captions.build_plain_cues` and
# `lyric_injector._MIN_OVERLAY_DURATION_S` both already enforce.
_MIN_CUE_DURATION_S = 0.01


class CaptionGuides:
    """Where a caption sits horizontally, mirrored about the frame centre (KRI-1703).

    A left-aligned caption pins its LEFT edge at ``LEFT_EDGE``, a right-aligned one its RIGHT
    edge at ``RIGHT_EDGE``, a centred one its middle at ``CENTER``; side captions wrap at most
    ``SIDE_WIDTH`` wide. The iPhone compiler (`CaptionGuides` in NativeEditorRenderCompiler.swift)
    uses the same numbers, so every caption writer and fallback here reads them. Titles, labels,
    pins, lyrics, regular text and the cloud ASS header margins (80 / 1000 of 1080) are not
    phone captions and do not.

    ``LEFT_EDGE`` clears the device watermark's keep-out (to 0.19 of a portrait width) at the
    widest outline and largest size a caption look takes, so `_make_room_for_watermark` never
    moves a caption off the left guide: the iPhone preview, which does not run that pass, shows
    the caption where the saved video draws it (KRI-1703). The mirrored ``RIGHT_EDGE`` keeps a
    long right-aligned line off the mark too."""

    LEFT_EDGE = 0.22
    CENTER = 0.5
    RIGHT_EDGE = 0.78
    SIDE_WIDTH = 0.56

    @classmethod
    def x_for(cls, alignment: str | None) -> float:
        if alignment == "left":
            return cls.LEFT_EDGE
        return cls.RIGHT_EDGE if alignment == "right" else cls.CENTER

    @classmethod
    def width_fraction(cls, stored: float | None, alignment: str | None) -> float | None:
        """``stored`` wrap width, never wider than ``SIDE_WIDTH`` for a side alignment. A side
        caption with none stored gets ``SIDE_WIDTH``; a centred one keeps what it has."""
        if alignment not in ("left", "right"):
            return stored
        return cls.SIDE_WIDTH if stored is None else min(stored, cls.SIDE_WIDTH)


_HEX_COLOR_RE = re.compile(r"#[0-9A-Fa-f]{6}")
_EDITOR_CAPTION_HIGHLIGHT_COLOR = "#C5F82A"

# --- Kria watermark keep-out (KRI-548) ----------------------------------------
#
# Every phone export carries the Kria wordmark (`KriaBranding` in
# KriaMediaEngine/Branding.swift): bottom-left for the whole timeline, drawn
# ABOVE text. On the 1080x1920 reference its opaque mark spans x 60-193,
# y 1416-1475 -- exactly where the first line of a default two- or three-line
# caption sits (block centre y=1536), so a wide line ran under it and lost its
# first letters ("İlk durak..." lost the İ). The mark's corner is brand-approved
# (brand/social/README.md), so captions make room, not the mark.
#
# Mirrors `markLeft` / `markWidth` / `markHeight` / `markBottomInset` and the
# engine's single scale, min(w/1080, h/1920) (`KriaBranding.tileTransform`).
# The numbers are the mark's opaque extent in the bundled PNG;
# `test_watermark_keepout_matches_the_bundled_mark` re-measures the asset.
_WATERMARK_REF_WIDTH_PX = 1080.0
_WATERMARK_REF_HEIGHT_PX = 1920.0
_WATERMARK_MARK_LEFT_PX = 60.0
_WATERMARK_MARK_WIDTH_PX = 133.0
_WATERMARK_MARK_HEIGHT_PX = 59.0
_WATERMARK_MARK_BOTTOM_INSET_PX = 445.0
# Clear air kept between caption ink (glyph outline + outline stroke) and the
# mark. It also covers the mark's own soft shadow, which fades out ~10px past
# the opaque edge.
_WATERMARK_GAP_PX = 12.0
# brand/social/README.md: below y=1530 (of 1920) is every platform's caption /
# username block. A caption that grows a line to clear the mark must not reach
# into it when it was clear of it before.
_PLATFORM_CAPTION_ZONE_TOP_PX = 1530.0
# Making room never leaves a cue with more rows than this (KRI-632): a cue that
# already wraps to more keeps its own count, but gains none. When no split into
# this many rows clears the mark, the cue is split in time instead
# (`_split_cue_in_time`), so a long sentence never grows toward the speaker's face.
_CAPTION_ROW_BUDGET = 2
# The frame budget of an ASKED caption position (`PhoneCaptionLook.frame_budget_frac`). The
# writer places an asked-bottom block to end at 0.84 and budgets 0.86; the extra 0.02 is the
# measured slack of the compiled line boxes.
ASKED_CAPTION_FRAME_BUDGET_FRAC = 0.88
# The last round of `compile_caption_layers` cannot split any more; a cue may then
# still gain this many lines rather than keep its ink on the mark.
_MAX_EXTRA_CAPTION_LINES = 2
# A split keeps at least this many words on each side (the ticket's "no cue under 3 words when
# it can merge"). A 4-5 word cue cannot be cut that way, and a third row was the filed bug, so
# it may be cut into pieces of `_MIN_SHORT_SPLIT_WORDS` or more (2+2, 2+3), never a single
# word; a cue of fewer words than that is never split and keeps today's re-break / lift
# behaviour (this is also what leaves a "two words at a time" cue whole).
_MIN_SPLIT_WORDS = 3
_MIN_SHORT_SPLIT_WORDS = 2
_MIN_SPLIT_CUE_WORDS = 2 * _MIN_SHORT_SPLIT_WORDS
# How many rounds of time splits `compile_caption_layers` runs: each halves the
# cues that still met the mark, so three rounds take a 16-word cue to 2-word pieces.
_MAX_TIME_SPLIT_ROUNDS = 3
# Last resort, in fractions of a line step: lift the block this far when no
# line split clears the mark where it sits (see `_clear_of_watermark`). 1.5
# steps is about one line plus the mark's height -- enough to lift the line
# level with the mark clear above it. Capped there because every extra pixel
# moves text toward the speaker; past the cap the original layout is kept.
_LIFT_FALLBACK_STEPS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5)
# KRI-1779: a cue sized past the earlier top (`CAPTION_SIZE_EARLIER_MAX_PX`) has rows so tall
# that the row under the mark's band can need a full two-line lift to pass above it. Only those
# cues try these, so every caption at a size the editor offered before compiles as it did.
_LARGE_CAPTION_LIFT_STEPS = (1.75, 2.0)
# Left-aligned captions start right of the mark instead (their left edge is
# the problem, so a narrower line cannot help). This margin past the stroke
# absorbs a first glyph whose ink starts left of its origin.
_LEFT_EDGE_SAFETY_EM = 0.1

Box = tuple[float, float, float, float]  # left, top, right, bottom (canvas px)


# KRI-1501 (two-language captions, docs/pipelines/dual-captions.md): the translated line under
# the spoken caption. One row, never wrapped: it shrinks to fit 0.9 of the canvas width, never
# below 24 px (still too wide: the line is dropped, never cut off). Mirrored by the iOS preview.
TRANSLATION_DEFAULT_COLOR = "#F5D33C"
_TRANSLATION_SIZE_SHARE = 0.6
_TRANSLATION_DEFAULT_MIN_PX = 28
TRANSLATION_MIN_PX = 24
TRANSLATION_MAX_PX = 120
_TRANSLATION_STROKE_SHARE = 0.6
_TRANSLATION_MIN_STROKE_PX = 2
_TRANSLATION_GAP_EM = 0.25
_TRANSLATION_WIDTH_FRAC = 0.9
# An attached line flipped above the spoken one never starts higher than this (canvas share).
_TRANSLATION_TOP_FRAC = 0.05
# Where an attached line may end when the spoken caption has no asked frame budget: the lowest
# block centre a caption may be moved to (`captions.CAPTION_Y_FRAC_MAX`).
_TRANSLATION_FRAME_BUDGET_FRAC = 0.90


@dataclass(frozen=True, slots=True)
class PhoneCaptionTranslationLook:
    """The translated caption track (``variant["caption_translation"]``, KRI-1501).

    ``enabled`` False keeps the texts but draws nothing. ``size_px`` None is 0.6 of the spoken
    caption (28-120); ``font`` None is the spoken caption's; ``stroke_width`` None is
    ``max(2, round(0.6 x spoken stroke))``. ``position_*_frac`` None is ATTACHED (centred under
    the spoken line's ink, or above it when below would leave the frame or meet a face); set, a
    detached block centre. ``line_overrides[cue_id]`` wins for that one line.
    """

    enabled: bool = True
    language: str = ""
    source_language: str = ""
    size_px: int | None = None
    color: str = TRANSLATION_DEFAULT_COLOR
    font: str | None = None
    stroke_width: int | None = None
    position_x_frac: float | None = None
    position_y_frac: float | None = None
    line_overrides: dict | None = None


@dataclass(frozen=True, slots=True)
class PhoneCaptionLook:
    """Every caption-appearance knob `compile_caption_layers` honours.

    The default (every field at its listed value) is Treatment F: zero stroke and the
    mid-tier 3-layer glyph-hugging shadow. `compile_caption_layers(look=None)` and
    `compile_caption_layers(look=PhoneCaptionLook())` must always compile the same
    layers. `caption_look_from_variant` is the only intended constructor for a
    non-default look; fields mirror the cloud burn's own persisted variant fields
    field-for-field (see that function's docstring).
    """

    animation_phases: TextAnimationPhases | None = None
    captions_enabled: bool = True
    font_family: str = CAPTION_FONT_FAMILY
    text_size_px: int = _CAPTION_TEXT_SIZE_PX
    text_color: str = _CAPTION_TEXT_COLOR
    highlight_color: str = _CAPTION_HIGHLIGHT_COLOR
    outline_px: int = _CAPTION_OUTLINE_PX
    shadow_style: str | None = _CAPTION_HYBRID_F_MID
    scrim: dict | None = None
    position_y_frac: float = 1.0 - _CAPTION_BOTTOM_MARGIN_FRAC
    # None = not set -- karaoke-line is chosen purely from ``style``
    # (see `compile_caption_layers`); True forces karaoke-line even for
    # ``style="sentence"``; False keeps karaoke-line's word-by-word reveal
    # timing but paints the active word in ``text_color`` (no lime tint) --
    # mirrors the cloud's "word display without tint".
    highlight_spoken_word: bool | None = None
    # None = centered (no `text_anchor`/`vertical_anchor` overlay keys at
    # all, exactly like today). "left"/"right" additionally pins
    # `vertical_anchor="center"` so the y position stays a block CENTER
    # instead of `_resolve_vertical_anchor`'s left-anchor default of "top".
    text_anchor: str | None = None
    position_x_frac: float = 0.5
    max_width_frac: float | None = None
    shape_text: bool = False
    # None = no frame budget (every unasked caption, byte-identical). Set (as a share of the
    # canvas height) only for a caption position the creator asked for: no cue's final ink
    # ends lower, a cue is lifted -- never shrunk -- to keep it (KRI-1266).
    frame_budget_frac: float | None = None
    # These four are only ever set onto the compiled overlay dict when NOT
    # None -- absent (the default) reproduces today's implicit "standard"
    # text_overlay_skia shadow/outline exactly (see `_base_overlay`).
    stroke_color: str | None = None
    shadow_color: str | None = None
    shadow_opacity: float | None = None
    shadow_enabled: bool | None = None
    # One word on screen at a time for ``style="word"`` with an explicit
    # ``highlight_spoken_word`` (`karaoke.single_word`, capability
    # ``singleWordText``). False (the default) is today's full-line karaoke sweep,
    # byte-for-byte. `caption_look_from_variant` sets it only when
    # `phone_rollout.single_word_captions_enabled` says the feature is verified AND the
    # app build is known to decode it.
    single_word: bool = False
    # KRI-1007: the all-captions animation default (`TextAnimationPhases` dump) from
    # ``caption_meta.animation_phases`` for cues without their own ``animation_phases``.
    # It wins over ``animation_phases`` (the appearance default) and keeps the karaoke
    # sweep. None keeps today's fade-in / karaoke timing.
    default_animation_phases: dict | None = None
    mixed_rhythm: bool = False
    line_overrides: dict | None = None
    # Qendresa item 12 (the caption shape). ``box_color`` draws every caption in a rounded box of
    # that colour (never karaoke: the device paints a karaoke layer's box once per word).
    # ``dim_words`` draws the not-yet-spoken word dimmed and the spoken one in ``text_color``.
    # Both default off: the default look compiles the same layers as before.
    box_color: str | None = None
    dim_words: bool = False
    # KRI-1501: the translated line under each cue carrying a ``translation``. None (the
    # default) draws no translated line: the compile is byte-identical to before.
    translation: PhoneCaptionTranslationLook | None = None


_DEFAULT_CAPTION_LOOK = PhoneCaptionLook()

# Qendresa item 12: the caption box. Padding and corner radius are fractions of the text size;
# the iOS editor mirrors these exact numbers (keep both sides in step).
_CAPTION_BOX_PAD_X_EM = 0.40
_CAPTION_BOX_PAD_Y_EM = 0.18
_CAPTION_BOX_RADIUS_EM = 0.35
# The not-yet-spoken word of the dimmed look is the text colour at this fraction of each RGB
# channel (white -> #A6A6A6); mirrored on iOS.
_CAPTION_DIM_FACTOR = 0.65


def dim_color(color: str) -> str:
    """``color`` with each RGB channel scaled by `_CAPTION_DIM_FACTOR`, as ``#RRGGBB``."""
    channels = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(c * _CAPTION_DIM_FACTOR):02X}" for c in channels)


def _phases_or_none(value: object) -> dict | None:
    """A valid ``TextAnimationPhases`` dump, or None for anything else."""
    from pydantic import ValidationError

    from app.agents._schemas.text_animation_phases import TextAnimationPhases

    if not isinstance(value, dict):
        return None
    try:
        return TextAnimationPhases.model_validate(value).model_dump()
    except ValidationError:
        return None


def _clamp_int(value: object, lo: int, hi: int, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, parsed))


def _clean_hex_or(value: object, default: str) -> str:
    if isinstance(value, str) and _HEX_COLOR_RE.fullmatch(value.strip()):
        return value.strip().upper()
    return default


def _clean_hex_or_none(value: object) -> str | None:
    if isinstance(value, str) and _HEX_COLOR_RE.fullmatch(value.strip()):
        return value.strip().upper()
    return None


def _bool_or_none(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _shadow_opacity_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0.0, min(1.0, float(value)))


def _caption_hybrid_f_eligible(
    *,
    text_color: str,
    box_color: str | None,
    shadow_enabled: bool | None,
    outline_px: int,
    shadow_color: str | None = None,
    shadow_opacity: float | None = None,
) -> bool:
    """Treatment F is only for default light-ink, unboxed, unstroked captions."""
    from app.pipeline.caption_legibility import LIGHT_INK_MIN_LUMINANCE, relative_luminance

    return (
        shadow_enabled is not False
        and box_color is None
        and shadow_color is None
        and shadow_opacity is None
        and outline_px <= 0
        and relative_luminance(text_color) >= LIGHT_INK_MIN_LUMINANCE
    )


def _caption_shadow_style(
    editor_style: dict,
    shadow_enabled: bool | None,
    *,
    text_color: str,
    box_color: str | None,
    outline_px: int,
) -> str | None:
    """Treatment F unless the look is boxed, dark-ink, stroked, or shadows are off."""
    if not _caption_hybrid_f_eligible(
        text_color=text_color,
        box_color=box_color,
        shadow_enabled=shadow_enabled,
        outline_px=outline_px,
        shadow_color=_clean_hex_or_none(editor_style.get("shadow_color")),
        shadow_opacity=_shadow_opacity_or_none(editor_style.get("shadow_opacity")),
    ):
        return None
    raw = editor_style.get("shadow_style")
    if isinstance(raw, str) and raw.startswith("caption_hybrid_f_"):
        return raw
    return _CAPTION_HYBRID_F_MID


def caption_look_from_variant(variant: dict) -> PhoneCaptionLook:
    """Project a subtitled variant's persisted caption-appearance fields into a
    `PhoneCaptionLook`, mirroring the cloud burn's own field-by-field
    semantics closely enough that a phone Save's compiled captions match what
    the SAME persisted fields would produce on a cloud reburn:

      - ``voiceover_caption_font`` -> ``font_family``, kept as the RAW
        font-registry KEY (`app.pipeline.narrated_assembler.
        is_valid_caption_font`) -- NEVER resolved to its ASS ``ass_name``
        (`resolve_caption_font`), because `_registry_typeface`
        (`text_overlay_skia.py`) looks up registry keys, not ASS names, and
        an ass_name that happens to differ from every registry key would
        silently fall back to the default typeface. Unknown/deprecated/None
        falls back to `CAPTION_FONT_FAMILY`.
      - ``caption_size_px`` -> ``text_size_px``, clamped to ``CAPTION_SIZE_MIN_PX``-
        ``CAPTION_SIZE_MAX_PX`` (KRI-1779; mirrors
        `app.pipeline.captions.CaptionStyleOverrides.from_value`), default 78.
      - ``caption_text_color`` / ``caption_highlight_color`` -> ``text_color``
        / ``highlight_color``, default ``#FFFFFF`` / ``#84CC16``.
      - ``caption_stroke_width`` -> ``outline_px``, clamped 0-12, default 0.
      - ``caption_margin_v`` -> ``position_y_frac``, resolved exactly like
        `app.tasks.generative_build._resolve_caption_margin_v` (absent/
        invalid/out-of-band -> the legacy `SUBTITLED_CAPTION_MARGIN_V`
        safe-zone margin) then converted with the same
        ``1 - margin_v / 1920`` this module already used for its hardcoded
        default. NOT re-derived from `generative_build` directly --
        `generative_build` imports `phone_subtitled_plan` (which imports this
        module), so importing back would cycle; the small resolve is mirrored
        here against `app.pipeline.captions`'s public constants instead. Kept
        as a block-CENTER y (this module's pre-existing deviation from the
        cloud's ASS bottom-anchored MarginV) rather than switched to a
        bottom anchor, so an untouched variant's position stays pixel-for-
        pixel where it always was.
      - ``caption_editor_style.alignment`` "left"/"right" -> ``text_anchor``
        (+ an explicit ``position_x_frac`` derived from the SAME 80px
        MarginL/MarginR the cloud ASS header hardcodes on its 1080-wide
        canvas); "center"/absent -> ``None`` (centered, byte-identical).
      - ``caption_editor_style.highlight_spoken_word`` -> passed through
        as-is (``None`` when absent/non-bool).
      - ``caption_editor_style.stroke_color`` / ``shadow_color`` /
        ``shadow_opacity``, and ``caption_shadow_enabled`` (top-level,
        overridable by a ``caption_editor_style.shadow_enabled`` bool, same
        last-write-wins order as `app.tasks.generative_build.
        _caption_style_overrides`'s ``appearance.update(editor_style)``) ->
        the matching `PhoneCaptionLook` field, or ``None`` when absent/
        invalid so `_base_overlay` never sets that overlay key at all.
      - ``captions_enabled`` -> ``captions_enabled`` (``False`` only when the
        field is explicitly ``False``, matching
        `_burn_persisted_captions_onto_base`'s own "absent means on" gate).

    An untouched variant (none of the above fields ever set) resolves every
    field to `PhoneCaptionLook()`'s own default, so a phone Save on a variant
    with no caption edits recompiles byte-identical captions.
    """
    from app.pipeline.captions import (
        CAPTION_Y_FRAC_MAX,
        CAPTION_Y_FRAC_MIN,
        SUBTITLED_CAPTION_MARGIN_V,
        y_frac_to_margin_v,
    )
    from app.pipeline.narrated_assembler import is_valid_caption_font

    captions_enabled = variant.get("captions_enabled", True) is not False

    font_key = variant.get("voiceover_caption_font")
    font_family = (
        font_key
        if isinstance(font_key, str) and font_key and is_valid_caption_font(font_key)
        else CAPTION_FONT_FAMILY
    )

    margin_v = SUBTITLED_CAPTION_MARGIN_V
    raw_margin = variant.get("caption_margin_v")
    if raw_margin is not None:
        try:
            candidate = int(raw_margin)
        except (TypeError, ValueError):
            candidate = None
        if candidate is not None:
            min_margin = y_frac_to_margin_v(CAPTION_Y_FRAC_MAX)
            max_margin = y_frac_to_margin_v(CAPTION_Y_FRAC_MIN)
            if min_margin <= candidate <= max_margin:
                margin_v = candidate

    editor_style = variant.get("caption_editor_style")
    editor_style = editor_style if isinstance(editor_style, dict) else {}

    alignment = editor_style.get("alignment")
    text_anchor = alignment if alignment in ("left", "right") else None
    position_x_frac = CaptionGuides.x_for(text_anchor)

    # New phone generations persist the resolved geometry in the existing
    # appearance map. Legacy variants have none of these fields.
    def fraction(key, lower, upper, fallback):
        import math

        value = editor_style.get(key)
        return (
            value
            if isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and lower <= value <= upper
            else fallback
        )

    position_x_frac = fraction("position_x_frac", 0.05, 0.95, position_x_frac)
    position_y_frac = fraction("position_y_frac", 0.10, 0.90, 1.0 - margin_v / 1920)

    highlight_spoken_word = _bool_or_none(editor_style.get("highlight_spoken_word"))
    # The cloud's editor caption path (`captions._write_editor_caption_cues`,
    # taken once `highlight_spoken_word` is explicitly set) defaults the active
    # word to #C5F82A -- the same fallback the iOS Settings picker shows. Only
    # the untouched legacy word-pop keeps the #84CC16 lime.
    default_highlight = (
        _EDITOR_CAPTION_HIGHLIGHT_COLOR
        if highlight_spoken_word is not None
        else _CAPTION_HIGHLIGHT_COLOR
    )

    shadow_enabled = _bool_or_none(variant.get("caption_shadow_enabled"))
    editor_shadow_enabled = _bool_or_none(editor_style.get("shadow_enabled"))
    if editor_shadow_enabled is not None:
        shadow_enabled = editor_shadow_enabled

    text_color = _clean_hex_or(variant.get("caption_text_color"), _CAPTION_TEXT_COLOR)
    shape_fields = _caption_shape_fields(variant)
    box_color = shape_fields.get("box_color")
    from app.pipeline.caption_legibility import LIGHT_INK_MIN_LUMINANCE, relative_luminance

    light_ink = relative_luminance(text_color) >= LIGHT_INK_MIN_LUMINANCE
    outline_default = (
        _CAPTION_OUTLINE_PX if light_ink and box_color is None else _CAPTION_LEGACY_OUTLINE_PX
    )
    outline_px = _clamp_int(variant.get("caption_stroke_width"), 0, 12, outline_default)
    shadow_style = _caption_shadow_style(
        editor_style,
        shadow_enabled,
        text_color=text_color,
        box_color=box_color,
        outline_px=outline_px,
    )
    scrim = editor_style.get("scrim") if isinstance(editor_style.get("scrim"), dict) else None
    if shadow_style != "caption_hybrid_f_bright":
        # Track-level scrim is only valid for a uniformly bright Treatment F look.
        scrim = None

    return PhoneCaptionLook(
        animation_phases=TextAnimationPhases.model_validate(editor_style["animation_phases"])
        if editor_style.get("animation_phases")
        else None,
        captions_enabled=captions_enabled,
        font_family=font_family,
        text_size_px=_clamp_int(
            variant.get("caption_size_px"),
            CAPTION_SIZE_MIN_PX,
            CAPTION_SIZE_MAX_PX,
            _CAPTION_TEXT_SIZE_PX,
        ),
        text_color=text_color,
        highlight_color=_clean_hex_or(variant.get("caption_highlight_color"), default_highlight),
        outline_px=outline_px,
        position_y_frac=position_y_frac,
        highlight_spoken_word=highlight_spoken_word,
        text_anchor=text_anchor,
        position_x_frac=position_x_frac,
        max_width_frac=CaptionGuides.width_fraction(
            fraction("max_width_frac", 0.2, 1, None), text_anchor
        ),
        shape_text=(variant.get("phone_text_style") or {}).get("version") == 1,
        stroke_color=_clean_hex_or_none(editor_style.get("stroke_color")),
        shadow_color=_clean_hex_or_none(editor_style.get("shadow_color")),
        shadow_opacity=_shadow_opacity_or_none(editor_style.get("shadow_opacity")),
        shadow_enabled=shadow_enabled,
        shadow_style=shadow_style,
        scrim=scrim,
        single_word=_single_word_enabled(variant),
        default_animation_phases=_phases_or_none(variant.get("caption_animation_phases")),
        line_overrides=editor_style.get("line_overrides"),
        mixed_rhythm=editor_style.get("rhythm") in ("alternating", "steady", "frequent"),
        frame_budget_frac=_frame_budget_or_none(variant.get("caption_frame_budget_frac")),
        **shape_fields,
        **_caption_translation_fields(variant),
    )


def _fraction_or_none(value: object, lower: float, upper: float) -> float | None:
    import math

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return max(lower, min(upper, float(value)))


def _translation_size_or_none(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(TRANSLATION_MIN_PX, min(TRANSLATION_MAX_PX, int(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def dual_captions_renderable() -> bool:
    """The build-independent half of `phone_rollout.dual_captions_planned_for`: the kill switch
    is on and ``dualCaptions`` is verified on device. A compile has no app build to ask; the
    build is gated where a translated line is planned (worker) or accepted (editor Save)."""
    from app.config import settings

    return bool(
        settings.dual_captions_enabled
        and "dualCaptions" in set(settings.phone_render_verified_features)
    )


def caption_translation_look(value: object) -> PhoneCaptionTranslationLook | None:
    """``variant["caption_translation"]`` as a `PhoneCaptionTranslationLook`, or None.

    None unless the two-language kill switch is on, ``dualCaptions`` is verified on device, and
    the document names a supported language other than its source. Out-of-range values are
    clamped to the contract ranges (sizes 24-120, x 0.05-0.95, y 0.10-0.90)."""
    if not isinstance(value, dict) or not dual_captions_renderable():
        return None
    from app.services.phone_rollout import DUAL_CAPTION_LANGUAGES

    language = str(value.get("language") or "").strip().casefold()
    source = str(value.get("source_language") or "").strip().casefold()
    if language not in DUAL_CAPTION_LANGUAGES or language == source:
        return None
    overrides: dict[str, dict] = {}
    raw_overrides = value.get("line_overrides")
    if isinstance(raw_overrides, dict):
        for cue_id, own in raw_overrides.items():
            if not isinstance(cue_id, str) or not isinstance(own, dict):
                continue
            entry = {
                key: parsed
                for key, parsed in (
                    ("position_x_frac", _fraction_or_none(own.get("position_x_frac"), 0.05, 0.95)),
                    ("position_y_frac", _fraction_or_none(own.get("position_y_frac"), 0.10, 0.90)),
                    ("size_px", _translation_size_or_none(own.get("size_px"))),
                )
                if parsed is not None
            }
            if entry:
                overrides[cue_id] = entry
    stroke = value.get("stroke_width")
    return PhoneCaptionTranslationLook(
        enabled=value.get("enabled", True) is not False,
        language=language,
        source_language=source,
        size_px=_translation_size_or_none(value.get("size_px")),
        color=_clean_hex_or(value.get("color"), TRANSLATION_DEFAULT_COLOR),
        font=_valid_font_or_none(value.get("font")),
        stroke_width=None if stroke is None else _clamp_int(stroke, 0, 12, _CAPTION_OUTLINE_PX),
        position_x_frac=_fraction_or_none(value.get("position_x_frac"), 0.05, 0.95),
        position_y_frac=_fraction_or_none(value.get("position_y_frac"), 0.10, 0.90),
        line_overrides=overrides or None,
    )


def _valid_font_or_none(value: object) -> str | None:
    from app.pipeline.narrated_assembler import is_valid_caption_font

    return value if isinstance(value, str) and value and is_valid_caption_font(value) else None


def _caption_translation_fields(variant: dict) -> dict:
    """``translation`` from ``variant["caption_translation"]``; {} when there is none to draw."""
    look = caption_translation_look(variant.get("caption_translation"))
    return {"translation": look} if look is not None else {}


def _frame_budget_or_none(value: object) -> float | None:
    """``variant["caption_frame_budget_frac"]`` when it is a sane canvas fraction, else None."""
    import math

    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0.5 <= value <= 1.0
    ):
        return float(value)
    return None


def _caption_shape_fields(variant: dict) -> dict:
    """``box_color`` / ``dim_words`` from ``variant["caption_shape"]`` (version 1); {} otherwise."""
    shape = variant.get("caption_shape")
    if not isinstance(shape, dict) or shape.get("version") != 1:
        return {}
    fields: dict = {}
    box = _clean_hex_or_none(shape.get("box"))
    if box is not None:
        fields["box_color"] = box
    if shape.get("dim") is True:
        fields["dim_words"] = True
    return fields


def caption_y_fields(variant: dict, y_frac: float) -> dict:
    """The variant fields holding the caption block's vertical spot, all moved to ``y_frac``.

    A phone variant keeps that spot twice: ``caption_margin_v`` and, once a generation
    resolved its geometry, ``caption_editor_style.position_y_frac`` -- which
    `caption_look_from_variant` and the iOS editor read first. Moving only the margin
    leaves the drawn captions where they were (KRI-1008).

    KRI-1844: a device variant without a style y gets one too. This module centres the
    block on either value, but iPhone builds before KRI-1844 hang a lane-only y from the
    block's bottom edge, so their preview sat about half a block above the saved video.
    A cloud-burned variant keeps the margin-only shape: its ASS burn hangs the block from
    MarginV and reads no style y.
    """
    from app.pipeline.captions import y_frac_to_margin_v

    fields: dict = {"caption_margin_v": y_frac_to_margin_v(y_frac)}
    style = variant.get("caption_editor_style")
    style = style if isinstance(style, dict) else {}
    if style.get("position_y_frac") is not None or variant.get("render_destination") == "device":
        fields["caption_editor_style"] = {**style, "position_y_frac": y_frac}
    return fields


def _single_word_enabled(variant: dict) -> bool:
    # Imported here: `phone_rollout` imports the recipe models this module's importers load.
    from app.services.phone_rollout import single_word_captions_enabled

    return single_word_captions_enabled(variant)


def compile_caption_layers(
    cues: list[dict],
    *,
    canvas_width: int,
    canvas_height: int,
    style: str = "sentence",
    id_prefix: str = "caption",
    timeline_duration_s: float | None = None,
    look: PhoneCaptionLook | None = None,
    single_line: bool = False,
) -> list[PortableTextLayer]:
    """Compile cloud caption cues into native caption `PortableTextLayer`s.

    ``cues`` are the cloud caption-cue dicts exactly as produced by
    `build_plain_cues`/`correct_caption_cues`/`resplit_cues_into_sentences`
    (see this module's docstring for the exact shape) -- callers pass the
    SAME list they would otherwise hand to `generate_ass_from_cues` /
    `generate_word_pop_ass`.

    ``style``:
      - ``"sentence"`` (default) -- the cloud's "plain" bottom-third look:
        one `PortableTextLayer` per cue, ``effect="fade-in"``.
      - ``"word"`` -- the cloud's word-pop look: a cue WITH per-word timings
        (``cue["words"]``) compiles to ``effect="karaoke-line"`` with a lime
        highlight sweeping word-by-word (`KaraokeContent`); a cue WITHOUT
        word timings falls back to the same ``"fade-in"`` sentence layer
        ``style="sentence"`` would have produced, rather than dropping the
        cue or raising. One word at a time (``look.single_word`` with an explicit
        highlight) never shows a whole sentence: a cue without usable timings
        spreads its own words across it (`_single_word_timed`, KRI-1777).

    ``look`` (optional, `PhoneCaptionLook`, KRI-216) carries every
    caption-appearance override (font/size/color/outline/position/shadow/
    alignment/highlight) -- see `caption_look_from_variant`. ``None``
    (default) is `PhoneCaptionLook()`'s own default look, byte-identical to
    this module's pre-KRI-216 hardcoded appearance. ``look.captions_enabled
    is False`` compiles NO layers at all (an empty list) -- the clip still
    renders, just caption-free, mirroring `_burn_persisted_captions_onto_base`'s
    own on/off gate. ``look.highlight_spoken_word`` additionally widens which
    cues get the karaoke-line (word-by-word) treatment: `True` forces it even
    for ``style="sentence"``; `False` keeps ``style="word"``'s karaoke-line
    reveal timing but paints the active word in ``look.text_color`` instead
    of ``look.highlight_color`` (no lime tint) -- both mirror the cloud's own
    ``highlight_spoken_word`` semantics.

    Cues are sorted by `start_s`, empty-text cues are dropped, and an
    overlapping cue's `end_s` is clamped to the next cue's `start_s` (the
    device text-layer overlap the cloud's monotonic ASS Dialogue lines never
    have to consider, since libass just draws whatever events are active).
    ``timeline_duration_s``, if given, additionally clamps every cue into
    ``[0, timeline_duration_s]``; a cue that clamps to zero (or negative)
    duration is dropped. Raises `UnsupportedPhonePlan` if the compiled layer
    count would exceed `EditRecipeV2.text_layers`'s own 500-layer cap.

    Layer ids are deterministic: ``f"{id_prefix}-{index}"`` over the
    FINAL (sorted, clamped, filtered) cue list -- never the caller's original
    cue index, so a dropped cue never leaves a gap in the id sequence.

    Watermark (KRI-548): every phone export draws the Kria mark bottom-left,
    above text (`watermark_keepout_rect`). A cue whose ink would touch it is
    re-broken so it does not (`_clear_of_watermark`); every other cue compiles
    exactly as it always has.
    """
    from app.pipeline.canvas import Canvas as PipelineCanvas
    from app.services.phone_text_styling import (
        caption_legibility_pass,
        generation_caption_look,
        remember_caption_bounds,
    )

    canvas = PipelineCanvas(width=canvas_width, height=canvas_height)
    look = generation_caption_look(cues, look, canvas=canvas)
    # KRI-1343/1344: readable on what is behind it; lines clear of a full-screen picture's text.
    look, cues = caption_legibility_pass(cues, look, canvas=canvas)
    resolved_look = look if look is not None else _DEFAULT_CAPTION_LOOK
    if not resolved_look.captions_enabled:
        return []

    from app.pipeline.portable_text_layout import compile_text_overlay

    translation = _active_translation(resolved_look)
    one_word_at_a_time = (
        resolved_look.single_word
        and style == "word"
        and resolved_look.highlight_spoken_word is not None
    )
    from app.services.phone_rollout import caption_row_budget_enabled

    one_row = (
        (single_line or (resolved_look.mixed_rhythm and one_row_caption_pieces()))
        and caption_row_budget_enabled()
        and not one_word_at_a_time
    )
    if (one_row or (one_word_at_a_time and single_line)) and one_size_per_sentence():
        needed_size = _one_word_size if one_word_at_a_time else _one_row_size
        cues = _with_sentence_sizes(cues, resolved_look, canvas=canvas, needed_size=needed_size)
    prepared = _prepare_cues(
        cues, timeline_duration_s=timeline_duration_s, keep_translation=translation is not None
    )
    # KRI-1501: the translated line belongs to the cue as prepared here, before any split in
    # time below; each piece remembers its original cue.
    originals = prepared
    if translation is not None:
        prepared = [{**cue, _TRANSLATION_ORIGIN: index} for index, cue in enumerate(prepared)]
    if one_row:
        # KRI-1778: the saved video groups a cue as the app build that previews it does.
        fit = _fit_single_line_cues if one_row_caption_pieces() else _fit_kri1570_single_line_cues
        prepared = fit(prepared, resolved_look, canvas=canvas)
    if len(prepared) > MAX_CAPTION_LAYERS:
        raise UnsupportedPhonePlan(
            f"{len(prepared)} caption cues would exceed the phone recipe's "
            f"{MAX_CAPTION_LAYERS}-text-layer cap"
        )
    canvas = PipelineCanvas(width=canvas_width, height=canvas_height)
    # Switch off (PHONE_CAPTION_ROW_BUDGET_ENABLED): no split round runs, so the compile is the
    # one that shipped before KRI-632 -- one layer per cue, rows gained to clear the mark.
    max_rounds = _MAX_TIME_SPLIT_ROUNDS if caption_row_budget_enabled() else 0
    rounds = 0
    while True:
        layers: list[PortableTextLayer] = []
        overlays: list[dict[str, Any]] = []
        # What each cue became: a flat index into `layers`, or the one-word group whose
        # per-word layers sit at `layers[first:first + count]` until they are merged below.
        entries: list[int | _SingleWordCue] = []
        from app.services.phone_rollout import caption_animation_renderable

        animate = caption_animation_renderable()
        for index, cue in enumerate(prepared):
            if one_word_at_a_time:
                cue = _single_word_timed(cue)
            overlay = _base_overlay(cue, resolved_look)
            if one_word_at_a_time and cue.get(_SENTENCE_SIZE) is not None:
                overlay["text_size_px"] = int(cue[_SENTENCE_SIZE])
            if cue.get("_single_line_size") is not None:
                overlay["text_size_px"] = cue["_single_line_size"]
                overlay["max_width_frac"] = cue["_single_line_width"]
                overlay["position_x_frac"] = cue["_single_line_x"]
            if cue.get(_SENTENCE_SIZE) is not None and "background_color" in overlay:
                # The caption box is scaled for the letters in it, as the iPhone preview draws it.
                overlay.update(_caption_box_metrics(overlay["text_size_px"]))
            phases = cue.get("animation_phases") or resolved_look.default_animation_phases
            phases = phases if animate else None
            if phases is not None:
                # A word-highlight line keeps its karaoke sweep: the phases move the whole line.
                overlay["animation_phases"] = phases
            use_karaoke = (
                (phases is not None or resolved_look.animation_phases is None)
                and "words" in cue
                and (style == "word" or resolved_look.highlight_spoken_word is True)
                # A box is painted once per karaoke word on the device, hiding earlier words.
                and resolved_look.box_color is None
            )
            word_timings = _relative_word_timings(cue, cue["words"]) if use_karaoke else []
            layer_id = f"{id_prefix}-{index}"
            if word_timings:
                overlay["effect"] = "karaoke-line"
                overlay["highlight_color"] = (
                    resolved_look.text_color
                    if resolved_look.highlight_spoken_word is False
                    else resolved_look.highlight_color
                )
                if resolved_look.dim_words and resolved_look.highlight_spoken_word is None:
                    # The not-yet-spoken word is dimmed; only the spoken one is drawn in the colour.
                    overlay["highlight_color"] = overlay["text_color"]
                    overlay["text_color"] = dim_color(overlay["text_color"])
                    overlay["karaoke_active_only"] = True
                overlay["word_timings"] = word_timings
                if one_word_at_a_time:
                    try:
                        group = _compile_single_word_cue(
                            overlay,
                            word_timings,
                            layer_id=layer_id,
                            canvas=canvas,
                            first=len(layers),
                        )
                    except Exception as exc:  # noqa: BLE001 - untrusted transcript/edited cue content
                        raise UnsupportedPhonePlan(f"unable to compile caption cue: {exc}") from exc
                    if group is not None:
                        entries.append(group)
                        layers.extend(group.layers)
                        overlays.extend(group.overlays)
                        continue
                    # Not one word left to show (or a word that is not one run): full-line karaoke.
            elif phases is not None:
                # Same rule as authored text (`build_overlays_from_text_elements`): explicit
                # phases replace the single-effect schedule.
                overlay["effect"] = (
                    "typewriter" if "typewriter" in (phases["entrance"], phases["exit"]) else "none"
                )
            else:
                overlay["effect"] = "none" if cue.get("_single_line_continuation") else "fade-in"
            if isinstance(overlay.get("animation_phases"), dict):
                phases = dict(overlay["animation_phases"])
                if cue.get("_single_line_continuation"):
                    phases["entrance"] = "none"
                if cue.get("_single_line_has_next"):
                    phases["exit"] = "none"
                overlay["animation_phases"] = phases
            if cue.get("_single_line_size") is None:
                fitted_size = _fit_large_caption_size(overlay, canvas)
                if fitted_size is not None:
                    overlay["text_size_px"] = fitted_size
            try:
                layer, _font = compile_text_overlay(overlay, layer_id=layer_id, canvas=canvas)
            except Exception as exc:  # noqa: BLE001 - untrusted transcript/edited cue content
                raise UnsupportedPhonePlan(f"unable to compile caption cue: {exc}") from exc
            entries.append(len(layers))
            layers.append(layer)
            overlays.append(overlay)
        # One-word cues were laid out word by word, so the keep-out pass treats each word as the
        # one-word caption it would be on its own.
        # The last round may not ask for splits: what still meets the mark gains lines instead.
        unresolved: list[int] | None = [] if rounds < max_rounds else None
        resolved = _make_room_for_watermark(
            layers, overlays, canvas=canvas, look=resolved_look, unresolved=unresolved
        )
        if unresolved:
            split = _split_unresolved(prepared, entries, unresolved)
            rounds = rounds + 1 if split is not None else max_rounds
            prepared = split if split is not None else prepared
            continue
        if resolved_look.frame_budget_frac is not None:
            resolved = _keep_cues_in_frame(
                layers,
                resolved,
                overlays,
                canvas=canvas,
                budget=canvas.height * resolved_look.frame_budget_frac,
            )
        spoken_pieces = resolved
        if any(isinstance(entry, _SingleWordCue) for entry in entries):
            resolved = _merge_single_word_cues(entries, resolved)
            if len(resolved) > MAX_CAPTION_LAYERS:
                raise UnsupportedPhonePlan(
                    f"{len(resolved)} caption layers would exceed the phone recipe's "
                    f"{MAX_CAPTION_LAYERS}-text-layer cap"
                )
        break
    if translation is not None:
        translated = _compile_translation_layers(
            originals,
            _pieces_by_origin(prepared, entries, spoken_pieces, overlays),
            look=resolved_look,
            translation=translation,
            canvas=canvas,
            id_prefix=id_prefix,
            animate=animate,
        )
        # The spoken captions keep their room; translated lines past the layer cap are dropped.
        resolved = [*resolved, *translated[: max(0, MAX_CAPTION_LAYERS - len(resolved))]]
    if (
        translation is None
        and style != "word"
        and not resolved_look.highlight_spoken_word
        and resolved_look.line_overrides
        and len(prepared) == len(resolved)
    ):
        from app.pipeline.scattered_captions import hold_ends

        hidden = {c.get("id") for c in cues if c.get("hidden_spans")}
        for index, end in hold_ends(
            prepared,
            resolved_look.line_overrides,
            hidden,
            look=resolved_look,
            canvas=canvas,
            ordinary_y=resolved_look.position_y_frac
            if resolved_look.mixed_rhythm and one_row_caption_pieces()
            else None,
        ).items():
            resolved[index] = resolved[index].model_copy(update={"end": end})
    remember_caption_bounds(resolved, canvas=canvas)
    return resolved


# The original (pre-split) cue index each prepared cue carries while a translated line is drawn.
_TRANSLATION_ORIGIN = "_translation_origin"


def _active_translation(look: PhoneCaptionLook) -> PhoneCaptionTranslationLook | None:
    """The translated line this compile draws: the look's own (an editor Save), else the one the
    running generation registered; None when there is none or it is switched off."""
    translation = look.translation
    if translation is None:
        from app.services.phone_text_styling import generation_caption_translation

        translation = generation_caption_translation()
    if translation is None or not translation.enabled or not translation.language:
        return None
    return translation


def _pieces_by_origin(
    prepared: list[dict],
    entries: list[Any],
    layers: list[PortableTextLayer],
    overlays: list[dict[str, Any]],
) -> dict[int, list[tuple[PortableTextLayer, dict[str, Any]]]]:
    """Each original cue's drawn spoken layers (one per piece of a cue split in time, one per
    word of a one-word-at-a-time cue) with the overlay each was compiled from."""
    out: dict[int, list[tuple[PortableTextLayer, dict[str, Any]]]] = {}
    for cue, entry in zip(prepared, entries, strict=True):
        origin = cue.get(_TRANSLATION_ORIGIN)
        if not isinstance(origin, int):
            continue
        if isinstance(entry, int):
            items = [(layers[entry], overlays[entry])]
        else:
            span = slice(entry.first, entry.first + len(entry.layers))
            items = list(zip(layers[span], overlays[span], strict=True))
        out.setdefault(origin, []).extend(items)
    return out


def _compile_translation_layers(
    originals: list[dict],
    pieces_by_origin: dict[int, list[tuple[PortableTextLayer, dict[str, Any]]]],
    *,
    look: PhoneCaptionLook,
    translation: PhoneCaptionTranslationLook,
    canvas: Any,
    id_prefix: str,
    animate: bool,
) -> list[PortableTextLayer]:
    """One translated layer per original cue with a non-empty ``translation`` (KRI-1501).

    Ids are ``f"{id_prefix}-tr-{index}"`` over the original cues; each spans its cue's whole
    time even when the spoken line was split in time. A line that cannot be drawn (wider than
    the frame at 24 px, no room above or below the spoken line clear of a face, the frame
    budget and the watermark) is dropped -- never cut off, never on a face -- and recorded."""
    from app.services.phone_text_styling import generation_face_boxes

    faces = generation_face_boxes()
    out: list[PortableTextLayer] = []
    dropped: list[dict[str, Any]] = []
    for index, cue in enumerate(originals):
        text = " ".join(str(cue.get("translation") or "").split())
        pieces = pieces_by_origin.get(index) or []
        if not text or not pieces:
            continue
        try:
            layer, reason = _translation_layer(
                cue,
                text,
                pieces,
                look=look,
                translation=translation,
                canvas=canvas,
                layer_id=f"{id_prefix}-tr-{index}",
                animate=animate,
                faces=faces,
            )
        except Exception as exc:  # noqa: BLE001 - a translated line never fails a render
            layer, reason = None, f"error:{type(exc).__name__}"
        if layer is None:
            dropped.append({"cue": cue.get("id") or index, "reason": reason})
            continue
        out.append(layer)
    if dropped:
        try:
            from app.services.pipeline_trace import record_pipeline_event

            record_pipeline_event(
                "captions",
                "caption_translation_lines_not_drawn",
                {"language": translation.language, "lines": dropped[:50]},
            )
        except Exception:  # noqa: BLE001 - observability only
            pass
    return out


def _translation_layer(
    cue: dict,
    text: str,
    pieces: list[tuple[PortableTextLayer, dict[str, Any]]],
    *,
    look: PhoneCaptionLook,
    translation: PhoneCaptionTranslationLook,
    canvas: Any,
    layer_id: str,
    animate: bool,
    faces: list,
) -> tuple[PortableTextLayer | None, str]:
    """The translated line of one cue, or (None, why it is not drawn)."""
    import math
    from dataclasses import replace

    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.portable_text_layout import compile_text_overlay

    spoken_layer, spoken_overlay = pieces[0]
    spoken_size = (
        spoken_layer.runs[0].font_size if spoken_layer.runs else spoken_overlay["text_size_px"]
    )
    own = (translation.line_overrides or {}).get(cue.get("id")) if cue.get("id") else None
    own = own if isinstance(own, dict) else {}
    size = own.get("size_px") or translation.size_px
    if size is None:
        size = max(
            _TRANSLATION_DEFAULT_MIN_PX,
            min(TRANSLATION_MAX_PX, round(_TRANSLATION_SIZE_SHARE * spoken_size)),
        )
    size = max(TRANSLATION_MIN_PX, min(TRANSLATION_MAX_PX, int(size)))
    stroke = (
        translation.stroke_width
        if translation.stroke_width is not None
        else max(
            _TRANSLATION_MIN_STROKE_PX,
            round(_TRANSLATION_STROKE_SHARE * float(spoken_overlay.get("outline_px") or 0)),
        )
    )
    x_set = own.get("position_x_frac", translation.position_x_frac)
    y_set = own.get("position_y_frac", translation.position_y_frac)
    line_look = replace(
        look,
        # The font asked for, not the face the spoken line needed: this line has letters of its own.
        font_family=translation.font
        or (cue["font_family"] if cue.get("font_family") is not None else look.font_family),
        text_size_px=size,
        text_color=translation.color,
        outline_px=stroke,
        position_x_frac=0.5,
        position_y_frac=0.5,
        text_anchor=None,
        max_width_frac=_TRANSLATION_WIDTH_FRAC,
        box_color=None,
        dim_words=False,
        line_overrides=None,
        # Plain fill + stroke: no shadow.
        shadow_enabled=False,
        shadow_color=None,
        shadow_opacity=None,
        translation=None,
    )
    overlay = _base_overlay(
        {"text": text, "start_s": cue["start_s"], "end_s": cue["end_s"]}, line_look
    )
    phases = cue.get("animation_phases") or look.default_animation_phases
    phases = phases if animate else None
    if phases is not None:
        overlay["animation_phases"] = phases
        overlay["effect"] = (
            "typewriter" if "typewriter" in (phases["entrance"], phases["exit"]) else "none"
        )
    else:
        overlay["effect"] = "fade-in"

    # One row: shrink to fit the width budget, never below 24 px.
    typeface = cloud._resolve_typeface_for_overlay(overlay).typeface
    shaped = bool(overlay.get("shape_text"))
    limit = canvas.width * _TRANSLATION_WIDTH_FRAC

    def width_at(px: int) -> float:
        spacing = cloud._overlay_letter_spacing_px(overlay, px)
        return cloud._measure_line(_caption_font(typeface, px), text, spacing, shape_text=shaped)

    width = width_at(size) + stroke
    while width > limit:
        smaller = min(size - 1, math.floor(size * limit / width))
        if smaller < TRANSLATION_MIN_PX:
            return None, "too_wide"
        size = smaller
        width = width_at(size) + stroke
    overlay["text_size_px"] = size

    # Horizontal: detached at its own x, attached centred under the spoken ink.
    spoken_face = cloud._resolve_typeface_for_overlay(spoken_overlay).typeface
    spoken_inks = [
        ink
        for layer, _overlay in pieces
        for run in layer.runs
        if (ink := caption_ink_box(run, spoken_face)) is not None
    ]
    spoken_ink = _union(spoken_inks)
    if x_set is not None:
        cx = float(x_set) * canvas.width
    elif spoken_ink is not None:
        cx = (spoken_ink[0] + spoken_ink[2]) / 2
    else:
        cx = float(look.position_x_frac) * canvas.width
    if y_set is None:
        # An attached line stays inside the frame's side margins.
        half = width / 2
        cx = min(max(cx, 0.05 * canvas.width + half), 0.95 * canvas.width - half)
    overlay["position_x_frac"] = cx / canvas.width

    def compiled_at(cy: float) -> PortableTextLayer:
        layer, _font = compile_text_overlay(
            {**overlay, "position_y_frac": cy / canvas.height}, layer_id=layer_id, canvas=canvas
        )
        return layer

    def one_row(layer: PortableTextLayer) -> bool:
        return (
            bool(layer.runs)
            and len({run.baseline_y for run in layer.runs}) == 1
            and all(run.font_size == size for run in layer.runs)
        )

    if y_set is not None:
        layer = compiled_at(float(y_set) * canvas.height)
        return (layer, "") if one_row(layer) else (None, "wrapped")
    if spoken_ink is None:
        return None, "no_spoken_ink"

    trial_cy = canvas.height / 2
    trial = compiled_at(trial_cy)
    if not one_row(trial):
        return None, "wrapped"
    ink = _union([b for run in trial.runs if (b := caption_ink_box(run, typeface)) is not None])
    if ink is None:
        return None, "no_ink"
    gap = _TRANSLATION_GAP_EM * size
    budget = canvas.height * (
        look.frame_budget_frac
        if look.frame_budget_frac is not None
        else _TRANSLATION_FRAME_BUDGET_FRAC
    )
    keepout = watermark_keepout_rect(canvas.width, canvas.height)
    window = {"start_s": cue["start_s"], "end_s": cue["end_s"]}
    below = trial_cy + (spoken_ink[3] + gap - ink[1])
    above = trial_cy + (spoken_ink[1] - gap - ink[3])
    reason = "no_room"
    for cy in (below, above):
        shift = cy - trial_cy
        box = (ink[0], ink[1] + shift, ink[2], ink[3] + shift)
        if box[3] > budget or box[1] < canvas.height * _TRANSLATION_TOP_FRAC:
            reason = "no_room"
            continue
        dx = 0.0
        if _intersects(box, keepout):
            # Slide right just past the mark when the line has the room (it is narrower than
            # the frame); otherwise this placement is not usable.
            dx = keepout[2] - box[0] + 1.0
            if box[2] + dx > canvas.width * 0.95:
                reason = "watermark"
                continue
            box = (box[0] + dx, box[1], box[2] + dx, box[3])
        if _box_on_face(box, faces, window, canvas):
            reason = "face"
            continue
        if dx:
            overlay["position_x_frac"] = (cx + dx) / canvas.width
        layer = compiled_at(cy)
        overlay["position_x_frac"] = cx / canvas.width
        if one_row(layer):
            return layer, ""
        reason = "wrapped"
    return None, reason


def _box_on_face(box: Box, faces: list, window: dict, canvas: Any) -> bool:
    """Does ``box`` (canvas px) overlap a face sampled while ``window`` is on screen?"""
    if not faces:
        return False
    frac = (
        box[0] / canvas.width,
        box[1] / canvas.height,
        box[2] / canvas.width,
        box[3] / canvas.height,
    )
    for face in faces:
        edges = face.get("box") if isinstance(face, dict) else face
        if not isinstance(edges, (list, tuple)) or len(edges) != 4:
            continue
        if isinstance(face, dict) and not (
            float(face.get("start_s", 0)) < float(window["end_s"])
            and float(window["start_s"]) < float(face.get("end_s", 0))
        ):
            continue
        left, top, right, bottom = (float(value) for value in edges)
        if frac[0] < right and left < frac[2] and frac[1] < bottom and top < frac[3]:
            return True
    return False


# A karaoke layer holds at most this many words (`KaraokeContent.starts`); a longer cue is
# sent as consecutive layers.
_SINGLE_WORD_LAYER_WORDS = 100
# Smallest on-screen time a word gets when the timings overlap (matches `_relative_word_timings`).
_MIN_WORD_S = 0.01


@dataclass(slots=True)
class _SingleWordCue:
    """One cue shown a word at a time: its per-word standalone layers, before merging."""

    layer_id: str
    first: int  # index of this cue's first per-word layer in the flat layer list
    layers: list[PortableTextLayer]
    overlays: list[dict[str, Any]]
    cue_start: float
    starts: list[float]  # layer-local to `cue_start`, one per word
    end: float  # absolute


def _compile_single_word_cue(
    overlay: dict[str, Any],
    word_timings: list[dict],
    *,
    layer_id: str,
    canvas: Any,
    first: int,
) -> _SingleWordCue | None:
    """Lay out each word of the cue STANDALONE, as the one-word caption it would be alone.

    Every word goes through the same karaoke layout the full line uses, with a single
    word, so it carries the line's font, size, tracking, stroke and shadow and sits
    centred (or anchored) on its own line at the caption anchor. A word wider than the
    caption box is fitted on its own (`_single_word_px`, KRI-1777): the cue stays one
    word at a time whatever the font, size or box width. ``word_timings`` hold one
    whitespace-free word each (`_single_word_timed`). Returns None when no word is left
    to show (every word starts too late in the cue) or a word does not lay out as one
    run; the caller then sends the cue as full-line karaoke.
    """
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.portable_text_layout import compile_text_overlay

    resolved = cloud._resolve_typeface_for_overlay(overlay)

    # Non-decreasing starts that each leave the word a frame on screen; a word the
    # overlap pushed past the cue's end is dropped (it would never show).
    cue_duration = overlay["end_s"] - overlay["start_s"]
    kept: list[dict] = []
    starts: list[float] = []
    for entry in word_timings:
        start = max(entry["start_s"], starts[-1] + _MIN_WORD_S if starts else 0.0)
        if start + _MIN_WORD_S > cue_duration + 1e-9:
            continue
        kept.append(entry)
        starts.append(round(start, 3))
    if not kept:
        return None
    last_end = min(cue_duration, max(kept[-1]["end_s"], starts[-1] + _MIN_WORD_S))
    end = min(overlay["end_s"], overlay["start_s"] + last_end)

    layers: list[PortableTextLayer] = []
    overlays: list[dict[str, Any]] = []
    for number, entry in enumerate(kept):
        word_overlay = {
            **overlay,
            "word_timings": [{"text": entry["text"], "start_s": 0.0, "end_s": 1.0}],
        }
        fitted = _single_word_px(word_overlay, entry["text"], resolved.typeface, canvas=canvas)
        if fitted is not None:
            word_overlay["text_size_px"] = fitted
        layer, _font = compile_text_overlay(
            word_overlay, layer_id=f"{layer_id}-word-{number}", canvas=canvas
        )
        if len(layer.runs) != 1 or layer.runs[0].text != entry["text"]:
            return None
        layers.append(layer)
        overlays.append(word_overlay)
    return _SingleWordCue(
        layer_id=layer_id,
        first=first,
        layers=layers,
        overlays=overlays,
        cue_start=overlay["start_s"],
        starts=starts,
        end=end,
    )


def _single_word_px(
    overlay: dict[str, Any], word: str, typeface: Any, *, canvas: Any
) -> int | None:
    """The size a one-word-at-a-time word draws at when it is wider than the caption box.

    KRI-1777: the same rule as iOS `AuthoredTextLayout.compileSingleWords`. Only the
    over-wide word shrinks, to the largest whole pixel size at which it fits the box and
    the frame's room at the anchor (`text_fit.authored_safe_width`), never below
    ``min(size, 24)``; at that floor it overflows whole. A larger caption size therefore
    never draws that word smaller. None: it fits the box at the caption's own size, which
    stays.
    """
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.portable_text_layout import needs_text_shaping
    from app.pipeline.text_fit import authored_safe_width

    shaped = needs_text_shaping(word)

    def width(px: int) -> float:
        # Linear (unhinted) advances: CoreText measures a word that way, and so does Skia
        # on macOS. FreeType on the Linux workers otherwise rounds each glyph's advance to
        # a whole pixel, so a 24-letter word measured ~2 px wider there and fitted 1 px
        # smaller than the iPhone preview (Anybody 27 vs 26 px at a 540 px box).
        font = _caption_font(typeface, px)
        font.setLinearMetrics(True)
        spacing = cloud._overlay_letter_spacing_px(overlay, px)
        return cloud._measure_line(font, word, spacing, shape_text=shaped)

    size = cloud._resolve_font_size_px(overlay)
    box = cloud._overlay_max_width_px(overlay, canvas)
    if width(size) <= box:
        return None
    room = min(
        box,
        authored_safe_width(
            canvas.width, overlay.get("position_x_frac"), cloud._resolve_text_anchor(overlay)
        ),
    )
    low, high = min(size, cloud._MIN_FONT_SIZE), size - 1
    while low < high:
        mid = (low + high + 1) // 2
        if width(mid) <= room:
            low = mid
        else:
            high = mid - 1
    return low


def _one_word_size(cue: dict, look: PhoneCaptionLook, *, canvas: Any) -> tuple[float, float]:
    """The size asked for, and the largest up to it at which every word of ``cue`` fits shown one
    word at a time. A word that overflows even at the floor (`_single_word_px`) does not count."""
    from app.pipeline import text_overlay_skia as cloud

    overlay = _base_overlay(cue, look)
    typeface = cloud._resolve_typeface_for_overlay(overlay).typeface
    size = cloud._resolve_font_size_px(overlay)
    floor = min(size, cloud._MIN_FONT_SIZE)
    fits = {
        _single_word_px(overlay, word, typeface, canvas=canvas) for word in set(cue["text"].split())
    }
    return size, min([size, *(px for px in fits if px is not None and px > floor)])


def _single_word_timed(cue: dict) -> dict:
    """``cue`` with word timings a one-word-at-a-time caption can show (KRI-1777).

    A cue with no word timings, or a timed "word" holding a space (a caption fix that
    turned one heard word into two), used to burn as the whole sentence. Its own words
    are spread evenly across it instead, exactly as the iOS editor preview times a cue
    whose words do not match its text (`NativeEditorRenderCompiler`, `_words_spelling`).
    """
    words = cue.get("words") or []
    if words and not any(
        any(char.isspace() for char in str(word.get("text", "")).strip()) for word in words
    ):
        return cue
    return {
        **cue,
        "words": _words_spelling(cue["text"], [], start_s=cue["start_s"], end_s=cue["end_s"]),
    }


def _merge_single_word_cues(
    entries: list[int | _SingleWordCue], resolved: list[PortableTextLayer]
) -> list[PortableTextLayer]:
    """One `single_word` karaoke layer per cue (per 100 words) from its resolved word layers."""
    from app.kria.portable_text import KaraokeContent

    merged: list[PortableTextLayer] = []
    for entry in entries:
        if not isinstance(entry, _SingleWordCue):
            merged.append(resolved[entry])
            continue
        words = resolved[entry.first : entry.first + len(entry.layers)]
        anchor = words[0]
        assert anchor.karaoke is not None
        absolute = [entry.cue_start + start for start in entry.starts]
        for part, lower in enumerate(range(0, len(words), _SINGLE_WORD_LAYER_WORDS)):
            upper = min(lower + _SINGLE_WORD_LAYER_WORDS, len(words))
            merged.append(
                PortableTextLayer(
                    id=entry.layer_id if part == 0 else f"{entry.layer_id}-part-{part}",
                    start=absolute[lower],
                    end=absolute[upper] if upper < len(words) else entry.end,
                    anchor_x=anchor.anchor_x,
                    anchor_y=anchor.anchor_y,
                    rotation_degrees=anchor.rotation_degrees,
                    runs=[layer.runs[0] for layer in words[lower:upper]],
                    effect="karaoke-line",
                    animation_phases=anchor.animation_phases,
                    scrim=anchor.scrim,
                    srgb_blend=anchor.srgb_blend,
                    karaoke=KaraokeContent(
                        starts=[
                            round(value - absolute[lower], 3) for value in absolute[lower:upper]
                        ],
                        highlight=anchor.karaoke.highlight,
                        active_only=True,
                        single_word=True,
                    ),
                )
            )
    return merged


def watermark_keepout_rect(canvas_width: float, canvas_height: float) -> Box:
    """The device watermark's opaque rect plus the clearance gap, in canvas px.

    Same one-scale rule as `KriaBranding.tileTransform`, so a square or
    landscape canvas gets the proportionally placed mark the engine draws.
    """
    scale = min(canvas_width / _WATERMARK_REF_WIDTH_PX, canvas_height / _WATERMARK_REF_HEIGHT_PX)
    bottom = canvas_height - _WATERMARK_MARK_BOTTOM_INSET_PX * scale
    gap = _WATERMARK_GAP_PX * scale
    return (
        _WATERMARK_MARK_LEFT_PX * scale - gap,
        bottom - _WATERMARK_MARK_HEIGHT_PX * scale - gap,
        (_WATERMARK_MARK_LEFT_PX + _WATERMARK_MARK_WIDTH_PX) * scale + gap,
        bottom + gap,
    )


def caption_ink_box(run: Any, typeface: Any) -> Box | None:
    """Canvas-space ink of one compiled run: glyph outlines plus the outline stroke.

    Positioned (legacy) runs are measured glyph by glyph, exactly as the device
    draws them. A shaped run is laid out by the phone itself, so it is bounded
    by its advance width and the font's full ascent/descent instead.
    """
    from app.pipeline import text_overlay_skia as cloud

    font = _caption_font(typeface, run.font_size)
    if run.glyphs:
        rel = _glyph_ink(font, run.glyphs)
    else:
        metrics = font.getMetrics()
        width = cloud._measure_line(font, run.text, run.letter_spacing, shape_text=True)
        rel = (0.0, metrics.fAscent, width, metrics.fDescent)
    if rel is None:
        return None
    bleed = run.stroke_width / 2
    return (
        run.x + rel[0] - bleed,
        run.baseline_y + rel[1] - bleed,
        run.x + rel[2] + bleed,
        run.baseline_y + rel[3] + bleed,
    )


def _caption_font(typeface: Any, size: float) -> Any:
    import skia

    font = skia.Font(typeface, size)
    font.setSubpixel(True)
    return font


def _glyph_ink(font: Any, glyphs: list[Any], dx: float = 0.0) -> Box | None:
    """Union of the glyph outline bounds, relative to the run origin (+``dx``)."""
    bounds = font.getBounds([glyph.glyph_id for glyph in glyphs])
    boxes = [
        (dx + g.x + b.left(), g.y + b.top(), dx + g.x + b.right(), g.y + b.bottom())
        for g, b in zip(glyphs, bounds, strict=True)
        if not b.isEmpty()
    ]
    return _union(boxes)


def _union(boxes: list[Box]) -> Box | None:
    if not boxes:
        return None
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


def _intersects(a: Box, b: Box) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _layer_touches(layer: PortableTextLayer, typeface: Any, keepout: Box) -> bool:
    return any(
        (ink := caption_ink_box(run, typeface)) is not None and _intersects(ink, keepout)
        for run in layer.runs
    )


def _make_room_for_watermark(
    layers: list[PortableTextLayer],
    overlays: list[dict[str, Any]],
    *,
    canvas: Any,
    look: PhoneCaptionLook,
    unresolved: list[int] | None = None,
) -> list[PortableTextLayer]:
    """Re-break the cues whose ink would sit under the device watermark (KRI-548).

    Centred and right-aligned cues keep their anchor and only change where
    their lines break, so the line crossing the mark's band is short enough to
    clear it. A left-aligned caption's left edge IS the problem, so once any of
    its cues touches the mark, every cue in the set starts just right of the
    mark instead -- one shared edge rather than captions that jump sideways
    from cue to cue. Cues that never touch the mark are returned unchanged.

    A re-break never adds rows past `_CAPTION_ROW_BUDGET`. With ``unresolved`` given, the
    index of every cue that no such re-break clears is appended to it (its layer is kept
    as it was) so the caller can split that cue in time; without it the cue falls back to
    lifting the block.
    """
    if not layers:
        return layers
    from app.pipeline import text_overlay_skia as cloud

    keepout = watermark_keepout_rect(canvas.width, canvas.height)
    try:
        typeface = cloud._resolve_typeface_for_overlay(overlays[0]).typeface
        typefaces = [typeface] * len(overlays)
        from app.pipeline.font_coverage import needs_non_latin_letter

        if any(needs_non_latin_letter(cloud._overlay_text(overlay)) for overlay in overlays):
            # KRI-1192: each cue's runs are glyph ids of ITS glyph-safe face (a Hangul
            # cue in Noto Sans KR, a digits-only one in TikTok Sans), so each is measured
            # in its own face. Latin caption sets keep the one shared face exactly.
            typefaces = [
                cloud._resolve_typeface_for_overlay(overlay).typeface for overlay in overlays
            ]
        touching = [
            _layer_touches(layer, face, keepout)
            for layer, face in zip(layers, typefaces, strict=True)
        ]
    except Exception:  # noqa: BLE001 - making room is cosmetic; never fail a render on it
        return layers
    if not any(touching):
        return layers
    shift_left_edge = look.text_anchor == "left"
    result = list(layers)
    for index, (layer, overlay) in enumerate(zip(layers, overlays, strict=True)):
        if not (touching[index] or shift_left_edge):
            continue
        left_edge: tuple[float, float] | None = None
        if shift_left_edge:
            x, _y = cloud._resolve_anchor(overlay, canvas)
            right_bound = x + cloud._overlay_max_width_px(overlay, canvas)
            new_x = keepout[2] + look.outline_px + _LEFT_EDGE_SAFETY_EM * look.text_size_px
            left_edge = (new_x, right_bound - new_x)
        try:
            cleared = _clear_of_watermark(
                overlay,
                layer,
                canvas=canvas,
                keepout=keepout,
                typeface=typefaces[index],
                left_edge=left_edge,
                may_split=unresolved is not None,
                frame_budget_px=(
                    None
                    if look.frame_budget_frac is None
                    else canvas.height * look.frame_budget_frac
                ),
            )
        except Exception:  # noqa: BLE001 - keep today's layer on any surprise
            cleared = None
        if cleared is _SPLIT_IN_TIME:
            assert unresolved is not None
            unresolved.append(index)
        elif cleared is not None:
            result[index] = cleared
    return result


def _clear_of_watermark(
    overlay: dict[str, Any],
    layer: PortableTextLayer,
    *,
    canvas: Any,
    keepout: Box,
    typeface: Any,
    left_edge: tuple[float, float] | None = None,
    may_split: bool = False,
    frame_budget_px: float | None = None,
) -> Any:
    """This cue re-broken so no line's ink meets ``keepout``, or None to keep it.

    Picks the fewest lines (starting from today's count, never past
    `_CAPTION_ROW_BUDGET` rows while ``may_split`` is set, else at most
    `_MAX_EXTRA_CAPTION_LINES` more) for which some line split keeps every
    line inside the usual wrap width AND clear of the mark at the position it
    will actually be drawn; among those splits, the most even line widths
    win. The words, timing, size and anchor point stay as they were. Extra lines
    grow the block about its centre like any longer caption -- unless the cue's
    letters sat above the platform caption zone: then no line may reach into
    it, and the block grows upward instead of down.

    When no re-break within the row budget clears the mark and ``may_split`` is
    set, `_SPLIT_IN_TIME` comes back for a cue of `_MIN_SPLIT_CUE_WORDS` or more words (and no
    authored line breaks): the caller shows it as two shorter cues rather than
    growing it toward the speaker.

    Only when no split clears the mark at the natural position (a long word
    stuck on the line level with the mark: large custom sizes, wide fonts) is
    the block lifted, by at most 1.5 lines (`_LIFT_FALLBACK_STEPS`; 2 lines for a
    cue sized past the earlier 160 px top, `_LARGE_CAPTION_LIFT_STEPS`). It never
    moves down: below is the platforms' caption zone.

    ``left_edge`` (left-aligned captions only) moves the left edge to
    ``left_edge[0]`` and narrows the wrap width to ``left_edge[1]`` so the
    right edge stays where it was.

    The re-broken cue is compiled through the normal path and re-measured;
    any surprise (a shrunk font, ink still on the mark) keeps today's layer, as
    does any exception (caught by `_make_room_for_watermark`).
    """
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.portable_text_layout import (
        compile_text_overlay,
        legacy_glyphs_resolvable,
        needs_text_shaping,
        resolve_legacy_glyphs,
    )

    karaoke = layer.effect == "karaoke-line"
    if not layer.runs:
        return None
    size = layer.runs[0].font_size
    if any(run.font_size != size for run in layer.runs):
        return None
    font = _caption_font(typeface, size)
    updates: dict[str, Any] = {}
    if size != cloud._resolve_font_size_px(overlay):
        # A word wider than the frame already made today's layout shrink this
        # cue; keep that size rather than letting the re-wrap shrink it again.
        updates["text_size_px"] = int(size)
    if left_edge is not None:
        updates["position_x_frac"] = left_edge[0] / canvas.width
        updates["max_width_frac"] = left_edge[1] / canvas.width
    candidate = {**overlay, **updates}
    max_width = cloud._overlay_max_width_px(candidate, canvas)
    anchor = cloud._resolve_text_anchor(candidate)
    cx, cy = cloud._resolve_anchor(candidate, canvas)

    # Words, the breaks the text forces, and each candidate line's width and
    # ink relative to (its left edge, its baseline) -- measured the way the
    # compile path below will place it.
    hard_breaks: set[int] = set()
    if karaoke:
        words = [
            text
            for entry in overlay.get("word_timings") or []
            if (text := str(entry.get("text", "")).strip())
        ]
        spacing = cloud._overlay_letter_spacing_px(overlay, size)
        # KRI-1192: Arabic karaoke words are shaped runs the phone lays out itself;
        # bound each by its shaped advance and the font's ascent/descent.
        shaped_words = needs_text_shaping(" ".join(words))
        word_widths = [
            cloud._measure_line(font, word, spacing, shape_text=shaped_words) for word in words
        ]
        if shaped_words:
            metrics = font.getMetrics()
            word_inks = [(0.0, metrics.fAscent, width, metrics.fDescent) for width in word_widths]
        else:
            word_inks = [_glyph_ink(font, resolve_legacy_glyphs(font, w, spacing)) for w in words]
        gap = font.measureText(" ") + 2 * spacing

        def measure(start: int, end: int) -> tuple[float, Box | None]:
            boxes, cursor = [], 0.0
            for i in range(start, end):
                ink = word_inks[i]
                if ink is not None:
                    boxes.append((ink[0] + cursor, ink[1], ink[2] + cursor, ink[3]))
                cursor += word_widths[i] + gap
            return cursor - gap, _union(boxes)

    else:
        text = cloud._overlay_text(overlay)
        raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if any(not raw.split() for raw in raw_lines):
            return None  # an authored blank line; keep the creator's layout
        words = []
        for raw in raw_lines:
            if words:
                hard_breaks.add(len(words))
            words.extend(raw.split())
        spacing = cloud.resolve_letter_spacing_em(overlay.get("letter_spacing")) * size
        shaped = bool(overlay.get("shape_text")) or not legacy_glyphs_resolvable(
            _caption_font(typeface, 40), text
        )
        metrics = font.getMetrics()

        def measure(start: int, end: int) -> tuple[float, Box | None]:
            line = " ".join(words[start:end])
            width = cloud._measure_line(font, line, spacing, shape_text=shaped)
            if shaped:
                return width, (0.0, metrics.fAscent, width, metrics.fDescent)
            return width, _glyph_ink(font, resolve_legacy_glyphs(font, line, spacing))

    if not words:
        return None
    measured: dict[tuple[int, int], tuple[float, Box | None]] = {}

    def segment(start: int, end: int) -> tuple[float, Box | None]:
        if (start, end) not in measured:
            measured[(start, end)] = measure(start, end)
        return measured[(start, end)]

    bleed = layer.runs[0].stroke_width / 2
    line_spacing = cloud.resolve_line_spacing(overlay.get("line_spacing"))
    vertical = cloud._resolve_vertical_anchor(candidate)
    scale = min(canvas.width / _WATERMARK_REF_WIDTH_PX, canvas.height / _WATERMARK_REF_HEIGHT_PX)
    zone_top = canvas.height - (_WATERMARK_REF_HEIGHT_PX - _PLATFORM_CAPTION_ZONE_TOP_PX) * scale

    def block_at(count: int) -> tuple[dict[str, Any], float]:
        block = cloud._measure_block(font, ["x"] * count, line_spacing=line_spacing)
        return block, cloud._vertical_block_top(vertical, cy, block["block_h"])

    today_lines = len({run.baseline_y for run in layer.runs})
    today_block, today_top = block_at(today_lines)
    today_bottom = today_top + today_block["block_h"]
    # Judged by ink: a cue whose letters stayed above the platform zone keeps
    # them there (every line is checked below), and its block may not grow
    # lower than the zone line or where it already ended, whichever is lower.
    today_inks = [ink for run in layer.runs if (ink := caption_ink_box(run, typeface))]
    clear_of_zone = bool(today_inks) and max(ink[3] for ink in today_inks) <= zone_top
    lowest_bottom = max(today_bottom, zone_top)
    word_total = sum(segment(i, i + 1)[0] for i in range(len(words)))
    space = font.measureText(" ")

    # With a split available the rows stay in budget; without one (the last round) the
    # cue may still gain lines, because ink on the mark is the worse outcome.
    can_split = may_split and not hard_breaks and len(words) >= _MIN_SPLIT_CUE_WORDS
    most_rows = (
        max(today_lines, _CAPTION_ROW_BUDGET)
        if can_split
        else today_lines + _MAX_EXTRA_CAPTION_LINES
    )
    counts = [count for count in range(today_lines, most_rows + 1) if count <= len(words)]
    # Natural placements first; a lift is only the fallback when no line split
    # clears the mark where the block would naturally sit.
    steps = _LIFT_FALLBACK_STEPS
    if cloud._resolve_font_size_px(overlay) > CAPTION_SIZE_EARLIER_MAX_PX:
        steps += _LARGE_CAPTION_LIFT_STEPS
    placements = [(count, 0.0) for count in counts] + [
        (count, step) for step in steps for count in counts
    ]
    split_before_lift = can_split
    for count, step in placements:
        if split_before_lift and step:
            return _SPLIT_IN_TIME
        block, top = block_at(count)
        lift = step * block["line_step"]
        bottom = top + block["block_h"]
        if clear_of_zone and bottom - lift > lowest_bottom:
            lift = bottom - lowest_bottom
        if frame_budget_px is not None and bottom - lift > frame_budget_px:
            # An asked position: a rewrap that adds lines never grows the block past the frame.
            lift = bottom - frame_budget_px
        baselines = [
            top - lift + block["ascent_offset"] + k * block["line_step"] for k in range(count)
        ]
        target = (word_total + space * (len(words) - count)) / count

        def line_cost(
            start: int,
            end: int,
            line: int,
            baselines: list[float] = baselines,
            target: float = target,
        ) -> float | None:
            width, ink = segment(start, end)
            if width > max_width and not (karaoke and end - start == 1):
                return None
            if ink is not None:
                left = cloud._anchored_left_x(anchor, cx, width)
                box = (
                    left + ink[0] - bleed,
                    baselines[line] + ink[1] - bleed,
                    left + ink[2] + bleed,
                    baselines[line] + ink[3] + bleed,
                )
                if _intersects(box, keepout) or (clear_of_zone and box[3] > zone_top):
                    return None
            # A lone short word on its own line ("yer.") reads as a mistake; a
            # lone long one ("Yeldeğirmeni'nde.") is just a line.
            orphan = 1.0 if end - start == 1 and width < target / 2 else 0.0
            return orphan + ((width - target) / max_width) ** 2

        rows = _best_rows(len(words), count, hard_breaks, line_cost)
        if rows is None:
            continue
        if karaoke:
            updates["karaoke_row_sizes"] = [end - start for start, end in rows]
        else:
            updates["text"] = "\n".join(" ".join(words[start:end]) for start, end in rows)
        if lift:
            updates["position_y_frac"] = (cy - lift) / canvas.height
        cleared, _font = compile_text_overlay(
            {**overlay, **updates}, layer_id=layer.id, canvas=canvas
        )
        if any(run.font_size != size for run in cleared.runs) or _layer_touches(
            cleared, typeface, keepout
        ):
            return None
        return cleared
    if left_edge is not None and not karaoke:
        # A word too long for the room right of the mark (large custom sizes):
        # let the usual wrap shrink it to fit there, the way a word wider
        # than the frame is already handled, rather than keep it on the mark.
        cleared, _font = compile_text_overlay(candidate, layer_id=layer.id, canvas=canvas)
        if frame_budget_px is not None:
            cleared = _lift_into_frame(
                cleared, candidate, typeface=typeface, canvas=canvas, budget=frame_budget_px
            )
        if not _layer_touches(cleared, typeface, keepout):
            return cleared
    return None


# What `_clear_of_watermark` returns when only a shorter cue can clear the mark.
_SPLIT_IN_TIME: Any = object()
_CLAUSE_END = re.compile(r"[,;:.!?\u2026]$")


def _split_unresolved(
    prepared: list[dict], entries: list[Any], unresolved: list[int]
) -> list[dict] | None:
    """``prepared`` with each cue behind an ``unresolved`` layer split in time, or None
    when none could be (a cue whose words cannot be told apart, or no layer room left).

    ``unresolved`` holds layer indices; one-word groups never ask for a split, so every
    index is the flat layer of exactly one cue."""
    cue_of_layer = {entry: i for i, entry in enumerate(entries) if isinstance(entry, int)}
    room = MAX_CAPTION_LAYERS - len(prepared)
    halves: dict[int, tuple[dict, dict]] = {}
    for layer_index in unresolved:
        index = cue_of_layer.get(layer_index)
        if index is None or len(halves) >= room:
            continue
        pair = _split_cue_in_time(prepared[index])
        if pair is not None:
            halves[index] = pair
    if not halves:
        return None
    out: list[dict] = []
    for i, cue in enumerate(prepared):
        out.extend(halves.get(i, (cue,)))
    return out


def _split_cue_in_time(cue: dict) -> tuple[dict, dict] | None:
    """One cue as two consecutive cues, cut where the speaker pauses or a clause ends and
    the halves are about as long as each other. No word, word time or cue edge moves: the
    first half holds until the second begins (as `build_plain_cues` does for the blocks of
    one sentence), so the caption never flickers off between them. A piece keeps 3 or more
    words when the cue has 6 or more, else 2 or more. None for a shorter cue, or when the
    cue's words are not its text's words."""
    tokens = cue["text"].split()
    count = len(tokens)
    if count < _MIN_SPLIT_CUE_WORDS:
        return None
    least = _MIN_SPLIT_WORDS if count >= 2 * _MIN_SPLIT_WORDS else _MIN_SHORT_SPLIT_WORDS
    words = cue.get("words")
    if words is not None and len(words) != count:
        return None
    start, end = float(cue["start_s"]), float(cue["end_s"])
    widths = [len(token) for token in tokens]
    total = sum(widths) + count - 1

    def cost(cut: int) -> float:
        left = sum(widths[:cut]) + cut - 1
        value = ((left - (total - left - 1)) / total) ** 2
        if _CLAUSE_END.search(tokens[cut - 1]):
            value -= 0.1
        if words is not None:
            gap = float(words[cut]["start_s"]) - float(words[cut - 1]["end_s"])
            value -= 0.2 * min(max(gap, 0.0), 0.5) / 0.5
        return value

    cuts = range(least, count - least + 1)
    # KRI-1626: never between two copies of one word ("son, | son") while another cut exists,
    # a two-word piece included; only a cue with no other cut is halved on the pair.
    apart = [
        cut
        for cut in range(_MIN_SHORT_SPLIT_WORDS, count - _MIN_SHORT_SPLIT_WORDS + 1)
        if not same_word(tokens[cut - 1], tokens[cut])
    ]
    cut = min([c for c in apart if c in cuts] or apart or cuts, key=cost)
    if words is not None:
        edge = float(words[cut]["start_s"])
    else:
        left = sum(widths[:cut]) + cut - 1
        edge = start + (end - start) * left / total
    if not start + _MIN_CUE_DURATION_S < edge < end - _MIN_CUE_DURATION_S:
        return None
    first = {**cue, "text": " ".join(tokens[:cut]), "end_s": edge}
    second = {**cue, "text": " ".join(tokens[cut:]), "start_s": edge}
    if words is not None:
        first["words"], second["words"] = words[:cut], words[cut:]
    return first, second


def _keep_cues_in_frame(
    before: list[PortableTextLayer],
    resolved: list[PortableTextLayer],
    overlays: list[dict[str, Any]],
    *,
    canvas: Any,
    budget: float,
) -> list[PortableTextLayer]:
    """Lift any cue the watermark pass left untouched whose ink still ends below the budget.

    A rewrapped cue was already held to the budget while it was re-broken; a cue that never
    touched the mark keeps its layout and is recompiled from its own overlay, lifted."""
    from app.pipeline import text_overlay_skia as cloud

    out = list(resolved)
    for index, (layer, overlay) in enumerate(zip(resolved, overlays, strict=True)):
        if layer is not before[index]:
            continue
        try:
            typeface = cloud._resolve_typeface_for_overlay(overlay).typeface
            out[index] = _lift_into_frame(
                layer, overlay, typeface=typeface, canvas=canvas, budget=budget
            )
        except Exception:  # noqa: BLE001 - never fail a render on a cosmetic lift
            continue
    return out


def _ink_bottom(layer: PortableTextLayer, typeface: Any) -> float | None:
    inks = [ink for run in layer.runs if (ink := caption_ink_box(run, typeface))]
    return max(ink[3] for ink in inks) if inks else None


def _lift_into_frame(
    layer: PortableTextLayer,
    overlay: dict[str, Any],
    *,
    typeface: Any,
    canvas: Any,
    budget: float,
) -> PortableTextLayer:
    """Recompile ``overlay`` lifted just far enough that its ink ends inside the frame budget.

    The caption keeps its size and line breaks; only its anchor moves up. Anything unexpected
    (no ink, the lift not compiling, ink still too low) keeps ``layer``."""
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.portable_text_layout import compile_text_overlay

    bottom = _ink_bottom(layer, typeface)
    if bottom is None or bottom <= budget + 0.5:
        return layer
    try:
        _cx, cy = cloud._resolve_anchor(overlay, canvas)
        lifted, _font = compile_text_overlay(
            {**overlay, "position_y_frac": (cy - (bottom - budget)) / canvas.height},
            layer_id=layer.id,
            canvas=canvas,
        )
    except Exception:  # noqa: BLE001 - lifting is cosmetic; keep today's layer
        return layer
    new_bottom = _ink_bottom(lifted, typeface)
    if (
        new_bottom is None
        or new_bottom >= bottom
        or any(run.font_size != layer.runs[0].font_size for run in lifted.runs)
    ):
        return layer
    return lifted


def _best_rows(
    word_count: int,
    line_count: int,
    hard_breaks: set[int],
    line_cost: Any,
) -> list[tuple[int, int]] | None:
    """Cheapest split of ``word_count`` words into exactly ``line_count`` lines.

    ``line_cost(start, end, line)`` prices words ``[start, end)`` on line
    ``line`` (0-based) or returns None when that line is not allowed. A line
    never spans one of ``hard_breaks`` (word indices that must start a line).
    """
    inf = float("inf")
    best = [[inf] * (word_count + 1) for _ in range(line_count + 1)]
    back = [[-1] * (word_count + 1) for _ in range(line_count + 1)]
    best[0][0] = 0.0
    for line in range(line_count):
        for start in range(word_count):
            if best[line][start] == inf:
                continue
            for end in range(start + 1, word_count + 1):
                if any(start < brk < end for brk in hard_breaks):
                    break
                cost = line_cost(start, end, line)
                if cost is None:
                    continue
                total = best[line][start] + cost
                if total < best[line + 1][end]:
                    best[line + 1][end] = total
                    back[line + 1][end] = start
    if best[line_count][word_count] == inf:
        return None
    rows: list[tuple[int, int]] = []
    end = word_count
    for line in range(line_count, 0, -1):
        start = back[line][end]
        rows.append((start, end))
        end = start
    return rows[::-1]


def caption_font_assets(layers: list[PortableTextLayer]) -> dict[str, RenderAsset]:
    """Library font `RenderAsset`s keyed by id for every run across `layers`.

    `compile_caption_layers` returns `PortableTextLayer`s only, matching its
    locked public signature -- but `EditRecipeV2.validate_asset_manifest`
    (app/kria/recipes_v2.py) requires every text-layer run's
    `font_asset_id` to resolve to a library font asset in the recipe's own
    `asset_manifest`. Callers assembling the full recipe (e.g.
    `phone_subtitled_plan.compile_phone_subtitled_plan`) call this right
    after `compile_caption_layers` and merge the result into their
    `assets`/`asset_manifest` dicts, exactly as `phone_voiceover_montage_plan.py` and
    `phone_guided_plan.py` do with the font asset `compile_text_overlay`
    returns directly.

    Reconstructs each font from its asset id alone, relying on this module's
    own (and `portable_text_layout._compile_text_overlay`'s / `
    _compile_karaoke_overlay`'s) established convention that a font asset id
    is always ``"font-" + <bundled font filename>`` -- so no extra state
    needs to round-trip out of `compile_caption_layers`.
    """
    from app.services.render_library import bundled_font_asset

    assets: dict[str, RenderAsset] = {}
    for layer in layers:
        for run in layer.runs:
            if run.font_asset_id in assets:
                continue
            filename = run.font_asset_id.removeprefix("font-")
            assets[run.font_asset_id] = bundled_font_asset(filename, asset_id=run.font_asset_id)
    return assets


# --- Which one-row rule (KRI-1778) ---------------------------------------------
#
# The iPhone editor previews a Talking caption with its own copy of the one-row rule
# (`NativeEditorRenderCompiler.captionParts`). A build from before KRI-1778 previews the
# KRI-1570 rule (words grouped at 44 px, then the whole cue shrunk to fit), so the saved video
# keeps that rule for it, byte for byte (`_fit_kri1570_single_line_cues`). A build that declares
# `CAPTION_PIECES_PROTOCOL` and names `captionPieces` previews `single_line_pieces` and gets
# them (Tadic, #prs 2026-12-07). The build is the one this compile is for: a worker acting for
# an app build binds it with `caption_preview_build` (the first Talking plan: the approving
# build stamped on the Job; a chat edit: the approving build on its approval), and an HTTP
# request is the calling build (`X-Kria-Client-Protocol` / `X-Kria-Client-Features`). No build
# (scripts, other workers, the web): the KRI-1570 rule, as before.

_CAPTION_PREVIEW_BUILD: ContextVar[tuple[int | None, frozenset[str]] | None] = ContextVar(
    "kria_caption_preview_build", default=None
)


@contextmanager
def caption_preview_build(protocol: int | None, features: object = ()) -> Iterator[None]:
    """Group one-row captions, inside this block, for the app build ``protocol`` that names
    ``features`` (a stored list or the header's comma-separated value)."""
    from app.services.client_protocol import parse_client_features

    token = _CAPTION_PREVIEW_BUILD.set((protocol, parse_client_features(features)))
    try:
        yield
    finally:
        _CAPTION_PREVIEW_BUILD.reset(token)


# The approving build of a phone Job, for paint gates only. Kept apart from
# `_CAPTION_PREVIEW_BUILD`, which also picks the one-row grouping rule: a Montage or Voiceover
# worker compile must know the phone it draws for without changing how its captions are grouped.
_COMPILE_BUILD: ContextVar[tuple[int | None] | None] = ContextVar(
    "kria_phone_compile_build", default=None
)


@contextmanager
def phone_compile_build(protocol: int | None) -> Iterator[None]:
    """Paint caption layers, inside this block, for the app build ``protocol``."""
    token = _COMPILE_BUILD.set((protocol,))
    try:
        yield
    finally:
        _COMPILE_BUILD.reset(token)


def _bound_compile_build() -> tuple[int | None] | None:
    """The build a worker bound (``(None,)`` when that build is unknown); None when unbound."""
    preview = _CAPTION_PREVIEW_BUILD.get()
    return (preview[0],) if preview is not None else _COMPILE_BUILD.get()


def compile_client_protocol() -> int | None:
    """The app build this compile is for.

    A worker binds that build with ``caption_preview_build`` or ``phone_compile_build``.
    An HTTP request records it with ``set_client_protocol``. A bound build wins, and a
    bound ``None`` does not fall through to the request protocol: an unknown build
    stays closed.
    """
    bound = _bound_compile_build()
    if bound is not None:
        return bound[0]
    from app.services.client_protocol import current_client_protocol

    return current_client_protocol()


def bound_build_decodes(minimum: int) -> bool:
    """May a worker compile use paint that needs app protocol ``minimum``? True when no build
    is bound (the request gates decide); a bound unknown build stays closed."""
    bound = _bound_compile_build()
    return bound is None or (bound[0] is not None and bound[0] >= minimum)


def caption_pieces_for(protocol: int | None, features: frozenset[str]) -> bool:
    """Does the app build ``protocol`` naming ``features`` preview one-row caption pieces?"""
    from app.services.client_protocol import CAPTION_PIECES_FEATURE, CAPTION_PIECES_PROTOCOL

    return bool(
        isinstance(protocol, int)
        and not isinstance(protocol, bool)
        and protocol >= CAPTION_PIECES_PROTOCOL
        and CAPTION_PIECES_FEATURE in features
    )


def _preview_build_has(rule: Callable[[int | None, frozenset[str]], bool]) -> bool:
    """``rule`` for the app build this compile is for; False when it is for no build."""
    from app.services.client_protocol import (
        current_client_features,
        current_client_protocol,
        in_http_request,
    )

    bound = _CAPTION_PREVIEW_BUILD.get()
    if bound is not None:
        return rule(*bound)
    if in_http_request():
        return rule(current_client_protocol(), current_client_features())
    return False


def one_row_caption_pieces() -> bool:
    """Does a one-row compile now use `single_line_pieces` (else the KRI-1570 rule)?"""
    return _preview_build_has(caption_pieces_for)


def sentence_caption_size_for(protocol: int | None, features: frozenset[str]) -> bool:
    """Does the app build ``protocol`` naming ``features`` preview one size per sentence?"""
    from app.services.client_protocol import (
        CAPTION_SENTENCE_SIZE_FEATURE,
        CAPTION_SENTENCE_SIZE_PROTOCOL,
    )

    return bool(
        caption_pieces_for(protocol, features)
        and protocol >= CAPTION_SENTENCE_SIZE_PROTOCOL
        and CAPTION_SENTENCE_SIZE_FEATURE in features
    )


def one_size_per_sentence() -> bool:
    """Does a Talking compile now draw a whole sentence at one size (KRI-1955)? Decided from the
    same build as `one_row_caption_pieces`; an older build previews word by word sizes and keeps
    them."""
    return _preview_build_has(sentence_caption_size_for)


# KRI-1778: an automatic caption shown one row at a time keeps the creator's size. Only a single
# word too wide for the box on its own is drawn smaller, never below this; a word still too wide
# here is split between letters. Mirrored by the iOS `CaptionLineFit.minimumSize`.
SINGLE_LINE_MIN_PX = 24.0


@dataclass(frozen=True)
class SingleLinePiece:
    """One on-screen piece of a cue fitted to one row (KRI-1778).

    ``start`` and ``end`` are places in the cue's words, ``(word index, share of that word's
    letters before the place)``: a piece of whole words runs from ``(i, 0)`` to ``(j, 0)``, a
    piece of one split word stays inside that word."""

    text: str
    size: float
    start: tuple[int, float]
    end: tuple[int, float]


def fitted_word_size(
    word: str, *, size: float, limit: float, width: Callable[[str, float], float]
) -> float | None:
    """The size ``word`` is drawn at alone on one row: ``size`` when it fits, else the largest
    the shrink steps reach, never below ``min(size, SINGLE_LINE_MIN_PX)``. None: still too wide
    there. Mirrors the iPhone's `CaptionLineFit.fittedSize`."""
    import math

    smallest = min(size, SINGLE_LINE_MIN_PX)
    fitted = size
    measured = width(word, fitted)
    while fitted > smallest and measured > limit:
        fitted = max(smallest, min(fitted - 1, math.floor(fitted * limit / measured)))
        measured = width(word, fitted)
    return fitted if measured <= limit else None


def sentence_sizes(texts: list[str], requested: list[float], needed: list[float]) -> list[float]:
    """KRI-1955: one size for every line of a sentence, set by its longest word.

    A sentence runs over consecutive lines until one ends it (`captions.text_ends_sentence`).
    ``needed`` is the size at which each line's own words all fit. Lines asking for another size
    (one the creator sized on its own) share only with lines asking for the same. Mirrors the
    iPhone's `CaptionLineFit.sentences`.
    """
    from app.pipeline.captions import text_ends_sentence

    sizes: list[float] = []
    first = 0
    for index in range(len(texts)):
        if index + 1 < len(texts) and not text_ends_sentence(texts[index]):
            continue
        group = range(first, index + 1)
        sizes += [min(needed[j] for j in group if requested[j] == requested[i]) for i in group]
        first = index + 1
    return sizes


def single_line_pieces(
    words: list[str], *, size: float, limit: float, width: Callable[[str, float], float]
) -> list[SingleLinePiece]:
    """The pieces an automatic caption cue is shown in, one after another, each on one row.

    KRI-1778, the same rule as the iPhone preview's `CaptionLineFit.pieces`, step for step:
      - words are grouped greedily while the group measures at most ``limit`` px at the
        creator's ``size``; every such group is drawn at ``size``, never smaller;
      - a word wider than ``limit`` on its own at ``size`` is shown alone at the largest size
        that fits, found by the same shrink steps as every other one-row fit, never below
        ``SINGLE_LINE_MIN_PX`` (or ``size`` when that is smaller); its neighbours keep ``size``;
      - a word still too wide at that floor is split between grapheme clusters into pieces that
        fit at the floor (`text_fit.break_wide_run`), so nothing runs off the frame or is lost.

    ``width(text, size)`` measures one row of ``text`` in the caption's font and spacing.
    """
    import regex

    from app.pipeline.text_fit import break_wide_run

    pieces: list[SingleLinePiece] = []
    current: list[int] = []

    def flush() -> None:
        if current:
            text = " ".join(words[i] for i in current)
            pieces.append(SingleLinePiece(text, size, (current[0], 0.0), (current[-1] + 1, 0.0)))
            current.clear()

    smallest = min(size, SINGLE_LINE_MIN_PX)
    for index, word in enumerate(words):
        if width(word, size) > limit:
            flush()
            fitted = fitted_word_size(word, size=size, limit=limit, width=width)
            if fitted is not None:
                pieces.append(SingleLinePiece(word, fitted, (index, 0.0), (index + 1, 0.0)))
                continue
            total = len(regex.findall(r"\X", word))
            before = 0
            for fragment in break_wide_run(word, lambda part: width(part, smallest), limit):
                count = len(regex.findall(r"\X", fragment))
                last = before + count >= total
                end = (index + 1, 0.0) if last else (index, (before + count) / total)
                pieces.append(SingleLinePiece(fragment, smallest, (index, before / total), end))
                before += count
            continue
        if current and width(" ".join([*(words[i] for i in current), word]), size) > limit:
            flush()
        current.append(index)
    flush()
    return pieces


@dataclass(frozen=True)
class _OneRowBox:
    """The one-row caption box of a cue: the size asked for, the text width that fits inside the
    outline, and where it is anchored."""

    requested: float
    stroke: float
    limit: float
    anchor_x: float
    width: Callable[[str, float], float]


def _one_row_box(cue: dict, look: PhoneCaptionLook, *, canvas: Any) -> _OneRowBox:
    """The creator's caption width, kept inside the frame (`text_fit.authored_safe_width`, the
    room from the anchor to the frame edge) and clear of the Kria mark."""
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.text_fit import authored_safe_width

    overlay = _base_overlay(cue, look)
    typeface = cloud._resolve_typeface_for_overlay(overlay).typeface
    requested = float(overlay["text_size_px"])
    stroke = float(overlay.get("outline_px") or 0)
    anchor_x = float(overlay.get("position_x_frac", 0.5)) * canvas.width
    width_limit = cloud._overlay_max_width_px(overlay, canvas)
    mark = watermark_keepout_rect(canvas.width, canvas.height)
    anchor_y = float(overlay.get("position_y_frac", 0.5)) * canvas.height
    if anchor_y + requested >= mark[1] and anchor_y - requested <= mark[3]:
        left = mark[2] + 2 * stroke
        minimum_width = canvas.width * 0.2
        if look.text_anchor == "left":
            anchor_x = min(max(anchor_x, left), canvas.width * 0.97 - minimum_width)
            width_limit = min(width_limit, canvas.width * 0.97 - anchor_x)
        elif look.text_anchor == "right":
            anchor_x = max(anchor_x, left + minimum_width)
            width_limit = min(width_limit, anchor_x - left)
        else:
            anchor_x = max(anchor_x, left + minimum_width / 2)
            width_limit = min(width_limit, 2 * (anchor_x - left))
    room = authored_safe_width(canvas.width, anchor_x / canvas.width, look.text_anchor)
    width_limit = min(width_limit, room)
    width_limit = max(1.0, width_limit - 2 * stroke)
    shaped = cloud._auto_shape(typeface, cue["text"], bool(overlay.get("shape_text")))
    measured: dict[tuple[str, float], float] = {}

    def width(text: str, size: float) -> float:
        key = (text, size)
        if key not in measured:
            font = _caption_font(typeface, size)
            measured[key] = cloud._measure_line(
                font, text, cloud._overlay_letter_spacing_px(overlay, size), shape_text=shaped
            )
        return measured[key]

    return _OneRowBox(requested, stroke, width_limit, anchor_x, width)


def _one_row_size(cue: dict, look: PhoneCaptionLook, *, canvas: Any) -> tuple[float, float]:
    """The size asked for, and the largest up to it at which every word of ``cue`` fits alone on
    one row. A word too wide even at the floor is split there and does not count."""
    box = _one_row_box(cue, look, canvas=canvas)
    fits = [
        fitted_word_size(word, size=box.requested, limit=box.limit, width=box.width)
        for word in cue["text"].split()
    ]
    return box.requested, min([box.requested, *(px for px in fits if px is not None)])


# KRI-1955: on a cue, the size its sentence is drawn at.
_SENTENCE_SIZE = "_sentence_size"
# KRI-1955: on a cue, the face its font is drawn in when a caption of that font needs another one.
_CAPTION_FACE = "_caption_face"


def _with_caption_faces(cues: list[dict], look: PhoneCaptionLook) -> list[dict]:
    """``cues`` with one face per font asked for: the one that draws every caption in that font.

    `font_coverage.glyph_safe_overlays`' rule, which the iPhone preview follows
    (`NativeEditorRenderCompiler.captionLayers`). Picked cue by cue, a line in another script was
    measured in another face than its neighbours, so a sentence was saved at another size than it
    was previewed at. When no face draws them all, or this app build may not be sent the one that
    does, each cue still gets its own.
    """
    from app.pipeline.font_coverage import glyph_safe_family
    from app.pipeline.portable_text_layout import phone_script_face_allowed

    asked = [
        cue["font_family"] if cue.get("font_family") is not None else look.font_family
        for cue in cues
    ]
    texts: dict[str, list[str]] = {}
    for family, cue in zip(asked, cues, strict=True):
        texts.setdefault(family, []).append(cue["text"])
    faces = {family: glyph_safe_family(family, " ".join(parts)) for family, parts in texts.items()}
    return [
        {**cue, _CAPTION_FACE: faces[family]}
        if faces[family] != family and phone_script_face_allowed(faces[family])
        else cue
        for family, cue in zip(asked, cues, strict=True)
    ]


def _with_sentence_sizes(
    cues: list[dict], look: PhoneCaptionLook, *, canvas: Any, needed_size: Callable[..., Any]
) -> list[dict]:
    """``cues`` with the size of the sentence each belongs to.

    Read from every caption line of the edit, before any is hidden, clamped or dropped
    (`_prepare_cues`): the iPhone preview groups the document's lines, so a line that is not drawn
    must neither lend nor withhold a size, nor join two sentences, on one side only.
    """
    lines = [{**cue, "text": text} for cue in cues if (text := str(cue.get("text") or "").strip())]
    lines.sort(key=lambda cue: max(0.0, _finite(cue.get("start_s"), 0.0)))
    lines = _with_caption_faces(lines, look)
    pairs = [needed_size(cue, look, canvas=canvas) for cue in lines]
    sizes = sentence_sizes(
        [cue["text"] for cue in lines], [pair[0] for pair in pairs], [pair[1] for pair in pairs]
    )
    return [{**cue, _SENTENCE_SIZE: size} for cue, size in zip(lines, sizes, strict=True)]


def _fit_single_line_cues(cues: list[dict], look: PhoneCaptionLook, *, canvas: Any) -> list[dict]:
    """Show each spoken cue one row at a time: `single_line_pieces`, timed on the cue's words.

    In the cue's `_one_row_box`, at its sentence's size when it has one. A piece starts when its
    first word is spoken (a piece of one split word, at its share of that word's time); without
    word times, or with times out of order, the cue's time is shared out by word.
    """
    result: list[dict] = []
    for cue in cues:
        words = str(cue["text"]).split()
        if not words:
            result.append(cue)
            continue
        box = _one_row_box(cue, look, canvas=canvas)
        size = cue.get(_SENTENCE_SIZE, box.requested)
        pieces = single_line_pieces(words, size=size, limit=box.limit, width=box.width)
        word_rows = cue.get("words") or []
        timed = len(word_rows) == len(words) and all(
            str(row.get("text") or "").strip() == word
            for row, word in zip(word_rows, words, strict=True)
        )
        start, end = float(cue["start_s"]), float(cue["end_s"])

        def at(place: tuple[int, float], timed: bool) -> float:
            index, share = place
            if index >= len(words):
                return end
            if timed:
                begin = _finite(word_rows[index].get("start_s"), start)
                finish = _finite(word_rows[index].get("end_s"), begin)
            else:
                begin = start + (end - start) * index / len(words)
                finish = start + (end - start) * (index + 1) / len(words)
            return begin + (finish - begin) * share

        bounds = [start, *(at(piece.start, timed) for piece in pieces[1:]), end]
        if timed and any(a >= b for a, b in zip(bounds, bounds[1:], strict=False)):
            timed = False
            bounds = [start, *(at(piece.start, False) for piece in pieces[1:]), end]
        for number, piece in enumerate(pieces):
            piece_start, piece_end = bounds[number], bounds[number + 1]
            entry = {
                **cue,
                "text": piece.text,
                "start_s": piece_start,
                "end_s": piece_end,
                "_single_line_size": piece.size,
                "_single_line_width": (box.limit + 2 * box.stroke) / canvas.width,
                "_single_line_x": box.anchor_x / canvas.width,
                "_single_line_continuation": number > 0,
                "_single_line_has_next": number + 1 < len(pieces),
            }
            whole_words = piece.start[1] == 0 and piece.end[1] == 0
            if timed and whole_words:
                entry["words"] = word_rows[piece.start[0] : piece.end[0]]
            elif len(pieces) > 1 and word_rows:
                shown = piece.text.split()
                entry["words"] = [
                    {
                        "text": word,
                        "start_s": piece_start + (piece_end - piece_start) * index / len(shown),
                        "end_s": piece_start + (piece_end - piece_start) * (index + 1) / len(shown),
                    }
                    for index, word in enumerate(shown)
                ]
            result.append(entry)
    return result


def _fit_kri1570_single_line_cues(
    cues: list[dict], look: PhoneCaptionLook, *, canvas: Any
) -> list[dict]:
    """KRI-1570, kept byte for byte for app builds before KRI-1778 (`one_row_caption_pieces`):
    fit each spoken cue to one row; split long ones on their word times."""
    import math

    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.text_fit import break_wide_run

    result: list[dict] = []
    for cue in cues:
        overlay = _base_overlay(cue, look)
        typeface = cloud._resolve_typeface_for_overlay(overlay).typeface
        words = str(cue["text"]).split()
        if not words:
            result.append(cue)
            continue
        requested = float(overlay["text_size_px"])
        stroke = float(overlay.get("outline_px") or 0)
        anchor_x = float(overlay.get("position_x_frac", 0.5)) * canvas.width
        width_limit = cloud._overlay_max_width_px(overlay, canvas)
        mark = watermark_keepout_rect(canvas.width, canvas.height)
        anchor_y = float(overlay.get("position_y_frac", 0.5)) * canvas.height
        if anchor_y + requested >= mark[1] and anchor_y - requested <= mark[3]:
            left = mark[2] + 2 * stroke
            minimum_width = canvas.width * 0.2
            if look.text_anchor == "left":
                anchor_x = min(max(anchor_x, left), canvas.width * 0.97 - minimum_width)
                width_limit = min(width_limit, canvas.width * 0.97 - anchor_x)
            elif look.text_anchor == "right":
                anchor_x = max(anchor_x, left + minimum_width)
                width_limit = min(width_limit, anchor_x - left)
            else:
                anchor_x = max(anchor_x, left + minimum_width / 2)
                width_limit = min(width_limit, 2 * (anchor_x - left))
        width_limit = max(1.0, width_limit - 2 * stroke)
        floor = min(requested, 44.0)
        shaped = cloud._auto_shape(typeface, cue["text"], bool(overlay.get("shape_text")))
        measured: dict[tuple[str, float], float] = {}

        def width(text: str, size: float) -> float:
            key = (text, size)
            if key not in measured:
                font = _caption_font(typeface, size)
                measured[key] = cloud._measure_line(
                    font, text, cloud._overlay_letter_spacing_px(overlay, size), shape_text=shaped
                )
            return measured[key]

        groups: list[list[str]] = []
        current: list[str] = []
        if width(" ".join(words), floor) <= width_limit:
            groups = [words]
        else:
            for word in words:
                if current and width(" ".join([*current, word]), floor) > width_limit:
                    groups.append(current)
                    current = []
                if width(word, floor) > width_limit:
                    fragments = break_wide_run(word, lambda part: width(part, floor), width_limit)
                    groups.extend([[fragment] for fragment in fragments[:-1]])
                    current = fragments[-1:]
                else:
                    current.append(word)
            if current:
                groups.append(current)
        words = [word for group in groups for word in group]
        word_rows = cue.get("words") or []
        timed = len(word_rows) == len(words) and all(
            str(row.get("text") or "").strip() == word
            for row, word in zip(word_rows, words, strict=True)
        )
        start, end = float(cue["start_s"]), float(cue["end_s"])
        boundaries = []
        offset = 0
        for group in groups[:-1]:
            offset += len(group)
            if timed:
                boundaries.append(_finite(word_rows[offset].get("start_s"), start))
        if timed and any(
            a >= b for a, b in zip([start, *boundaries], [*boundaries, end], strict=True)
        ):
            timed = False
        # Keep a single size throughout one cue so splitting a line does not make
        # the captions visibly jump between sizes as the speaker talks.
        size = requested
        widest = max(width(" ".join(group), size) for group in groups)
        while size > 24 and widest > width_limit:
            size = max(24, min(size - 1, math.floor(size * width_limit / widest)))
            widest = max(width(" ".join(group), size) for group in groups)
        cursor = 0
        for group in groups:
            next_cursor = cursor + len(group)
            piece_start = (
                start
                if cursor == 0
                else (
                    float(word_rows[cursor]["start_s"])
                    if timed
                    else start + (end - start) * cursor / len(words)
                )
            )
            piece_end = (
                end
                if next_cursor == len(words)
                else (
                    float(word_rows[next_cursor]["start_s"])
                    if timed
                    else start + (end - start) * next_cursor / len(words)
                )
            )
            text = " ".join(group)
            piece = {
                **cue,
                "text": text,
                "start_s": piece_start,
                "end_s": piece_end,
                "_single_line_size": size,
                "_single_line_width": (width_limit + 2 * stroke) / canvas.width,
                "_single_line_x": anchor_x / canvas.width,
                "_single_line_continuation": cursor > 0,
                "_single_line_has_next": next_cursor < len(words),
            }
            if timed:
                piece["words"] = word_rows[cursor:next_cursor]
            elif len(groups) > 1 and word_rows:
                piece["words"] = [
                    {
                        "text": word,
                        "start_s": piece_start + (piece_end - piece_start) * index / len(group),
                        "end_s": piece_start + (piece_end - piece_start) * (index + 1) / len(group),
                    }
                    for index, word in enumerate(group)
                ]
            result.append(piece)
            cursor = next_cursor
    return result


def _fit_large_caption_size(overlay: dict[str, Any], canvas: Any) -> int | None:
    """KRI-1779: the size at which a caption sized past `CAPTION_SIZE_EARLIER_MAX_PX` fits its
    box, when the renderer would not get it there; else None, and the caption is laid out as
    before.

    A sentence caption shrinks at most six steps of 0.85 from the asked size
    (`text_overlay_skia._shrink_to_fit`): from 240 px that ends near 89 px, still too wide for a
    long word in a wide font. Here the shrink goes on until every line fits or the 24 px floor;
    the renderer, starting at that size, fits at once. Captions at a size the editor offered
    before KRI-1779 never come here, so they compile as they did. The highlighted full-line sweep
    (`karaoke-line`) is left to its own fit, which follows the iPhone's (KRI-1782), and one word at
    a time cues are laid out word by word before this (KRI-1777)."""
    from app.pipeline import text_overlay_skia as cloud

    requested = cloud._resolve_font_size_px(overlay)
    if requested <= CAPTION_SIZE_EARLIER_MAX_PX or overlay.get("effect") == "karaoke-line":
        return None
    text = cloud._overlay_text(overlay)
    typeface = cloud._resolve_typeface_for_overlay(overlay).typeface
    max_width = cloud._overlay_max_width_px(overlay, canvas)
    em = cloud.resolve_letter_spacing_em(overlay.get("letter_spacing"))
    shape = cloud._auto_shape(typeface, text, bool(overlay.get("shape_text")))
    size = requested
    while True:
        font, size, lines = cloud._shrink_to_fit(
            text, typeface, size, max_width, em, shape_text=shape
        )
        widest = max(
            (cloud._measure_line(font, line, em * size, shape_text=shape) for line in lines),
            default=0.0,
        )
        if widest <= max_width or size <= cloud._MIN_FONT_SIZE:
            break
    fitted = cloud._shrink_to_fit(text, typeface, requested, max_width, em, shape_text=shape)[1]
    return None if size == fitted else size


def _base_overlay(cue: dict, look: PhoneCaptionLook) -> dict[str, Any]:
    from dataclasses import replace

    cue_patch = {
        target: cue[source]
        for source, target in (
            ("font_family", "font_family"),
            ("text_color", "text_color"),
            ("size_px", "text_size_px"),
            ("stroke_width", "outline_px"),
            ("shadow_enabled", "shadow_enabled"),
            ("shadow_style", "shadow_style"),
            ("scrim", "scrim"),
        )
        if cue.get(source) is not None
    }
    if cue_patch:
        look = replace(look, **cue_patch)
    own = (look.line_overrides or {}).get(cue.get("id"), {})
    patch = {
        target: own[source]
        for source, target in (
            ("size_px", "text_size_px"),
            ("position_x_frac", "position_x_frac"),
            ("position_y_frac", "position_y_frac"),
        )
        if own.get(source) is not None
    }
    if patch:
        look = replace(look, **patch)
    overlay: dict[str, Any] = {
        "text": cue["text"],
        "start_s": cue["start_s"],
        "end_s": cue["end_s"],
        "font_family": look.font_family,
        "text_size_px": look.text_size_px,
        "text_color": look.text_color,
        "outline_px": look.outline_px,
        "position_x_frac": look.position_x_frac,
        "position_y_frac": look.position_y_frac,
    }
    if cue.get(_CAPTION_FACE) is not None:
        overlay["font_family"] = cue[_CAPTION_FACE]
    if look.animation_phases is not None:
        overlay["animation_phases"] = look.animation_phases.model_dump()
    if look.text_anchor is not None:
        # `_resolve_vertical_anchor` (text_overlay_skia.py) defaults a "left"
        # anchor to a TOP vertical anchor -- pin an explicit "center" so
        # `position_y_frac` keeps meaning the same block-center y it means
        # for the default centered layout.
        overlay["text_anchor"] = look.text_anchor
        overlay["vertical_anchor"] = "center"
    if look.max_width_frac is not None:
        overlay["max_width_frac"] = look.max_width_frac
    if look.shape_text:
        overlay["shape_text"] = True
    if look.stroke_color is not None:
        overlay["stroke_color"] = look.stroke_color
    if look.shadow_color is not None:
        overlay["shadow_color"] = look.shadow_color
    if look.shadow_opacity is not None:
        overlay["shadow_opacity"] = look.shadow_opacity
    if look.shadow_enabled is not None:
        overlay["shadow_enabled"] = look.shadow_enabled
    hybrid = (
        _caption_hybrid_f_eligible(
            text_color=look.text_color,
            box_color=look.box_color,
            shadow_enabled=look.shadow_enabled,
            outline_px=look.outline_px,
            shadow_color=look.shadow_color,
            shadow_opacity=look.shadow_opacity,
        )
        and isinstance(look.shadow_style, str)
        and look.shadow_style.startswith("caption_hybrid_f_")
    )
    if hybrid:
        overlay["shadow_style"] = look.shadow_style
        overlay["srgb_blend"] = True
        # Scrim is locked to the cue's own bright tier. A track-level bright
        # scrim must not paint onto a dark or mid cue that omitted `scrim`.
        if look.shadow_style == "caption_hybrid_f_bright":
            from app.pipeline.caption_legibility import caption_hybrid_f_scrim

            # The saved scrim is the generation position. A later move must
            # recompute from the caption's final y, or a bottom scrim stays
            # behind after the line moves to the top of the frame.
            overlay["scrim"] = caption_hybrid_f_scrim(look.position_y_frac)
    elif look.shadow_style is not None and not str(look.shadow_style).startswith(
        "caption_hybrid_f_"
    ):
        overlay["shadow_style"] = look.shadow_style
        if look.scrim is not None:
            overlay["scrim"] = look.scrim
    if look.box_color is not None:
        overlay["background_color"] = look.box_color
        overlay.update(_caption_box_metrics(look.text_size_px))
    return overlay


def _caption_box_metrics(size: float) -> dict[str, float]:
    return {
        "background_padding_x_px": _CAPTION_BOX_PAD_X_EM * size,
        "background_padding_y_px": _CAPTION_BOX_PAD_Y_EM * size,
        "background_radius_px": _CAPTION_BOX_RADIUS_EM * size,
    }


def _prepare_cues(
    cues: list[dict], *, timeline_duration_s: float | None, keep_translation: bool = False
) -> list[dict]:
    """Sort, drop empty/degenerate cues, and clamp overlap (and, optionally,
    the timeline bound) -- see `compile_caption_layers`'s docstring. A cue's
    ``hidden_spans`` (KRI-1344) are cut out of its time first
    (`caption_legibility.visible_cues`); cues without any pass through unchanged."""
    from app.pipeline.caption_legibility import visible_cues

    cleaned: list[dict] = []
    for cue in visible_cues(cues):
        text = str(cue.get("text", "")).strip()
        if not text:
            continue
        start = max(0.0, _finite(cue.get("start_s"), 0.0))
        end = _finite(cue.get("end_s"), start)
        if end - start < _MIN_CUE_DURATION_S:
            continue
        entry: dict[str, Any] = {"text": text, "start_s": start, "end_s": end}
        if isinstance(cue.get("id"), str):
            entry["id"] = cue["id"]
        for key in (
            "font_family",
            "text_color",
            "size_px",
            "stroke_width",
            "shadow_enabled",
            "shadow_style",
            "scrim",
        ):
            if cue.get(key) is not None:
                entry[key] = cue[key]
        for key in (_SENTENCE_SIZE, _CAPTION_FACE):
            if cue.get(key) is not None:
                entry[key] = cue[key]
        phases = _phases_or_none(cue.get("animation_phases"))
        if phases is not None:
            entry["animation_phases"] = phases
        if keep_translation and isinstance(cue.get("translation"), str):
            translated = " ".join(cue["translation"].split())
            if translated:
                entry["translation"] = translated
        words = cue.get("words")
        if isinstance(words, list) and words:
            entry["words"] = _words_spelling(text, words, start_s=start, end_s=end)
        cleaned.append(entry)
    cleaned.sort(key=lambda entry: entry["start_s"])
    for i in range(len(cleaned) - 1):
        next_start = cleaned[i + 1]["start_s"]
        if cleaned[i]["end_s"] > next_start:
            cleaned[i]["end_s"] = next_start
    if timeline_duration_s is not None:
        bound = max(0.0, float(timeline_duration_s))
        for entry in cleaned:
            entry["start_s"] = min(entry["start_s"], bound)
            entry["end_s"] = min(entry["end_s"], bound)
    return [entry for entry in cleaned if entry["end_s"] - entry["start_s"] >= _MIN_CUE_DURATION_S]


def _words_spelling(text: str, words: list[dict], *, start_s: float, end_s: float) -> list[dict]:
    """``words`` when they still spell ``text``, else an even spread of the text.

    A karaoke line draws its runs from the cue's ``words``, not its ``text``,
    so a text edit that kept the old word list (the chat edit path does) would
    burn the pre-edit words (KRI-280; plan 026 R11). Spelling is compared with
    all whitespace removed, so languages written without spaces keep their
    real timings. On a mismatch the text's own tokens are spread across the
    cue the way the iOS preview already does (`NativeEditorRenderCompiler`):
    equal slices, at least 0.05 s apart.
    """
    spelled = "".join(str(word.get("text", "")) for word in words if isinstance(word, dict))
    if "".join(spelled.split()) == "".join(text.split()):
        return words
    tokens = text.split()
    duration = max(_MIN_CUE_DURATION_S, end_s - start_s)
    spread: list[dict] = []
    cursor = 0.0
    for index, token in enumerate(tokens):
        nxt = max((index + 1) * duration / len(tokens), cursor + 0.05)
        spread.append({"text": token, "start_s": start_s + cursor, "end_s": start_s + nxt})
        cursor = nxt
    return spread


def _relative_word_timings(cue: dict, words: list[dict]) -> list[dict]:
    """Convert a cue's absolute (base-clip time) per-word timings into the
    layer-local offsets `KaraokeContent.starts` (and `_compile_karaoke_overlay`'s
    `word_timings` input) expect -- mirrors `lyric_injector.schedule_karaoke_lines`'s
    identical absolute-to-relative conversion for lyric lines."""
    cue_start = cue["start_s"]
    duration = max(_MIN_CUE_DURATION_S, cue["end_s"] - cue_start)
    timings: list[dict] = []
    for word in words:
        text = str(word.get("text", "")).strip()
        if not text:
            continue
        rel_start = max(0.0, _finite(word.get("start_s"), cue_start) - cue_start)
        if rel_start >= duration:
            continue  # the word falls entirely past this (possibly clamped) cue window
        rel_end_abs = _finite(word.get("end_s"), cue_start) - cue_start
        rel_end = min(duration, max(rel_start + 0.01, rel_end_abs))
        timings.append({"text": text, "start_s": round(rel_start, 3), "end_s": round(rel_end, 3)})
    return timings


def _finite(value: object, default: float) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return result if result == result and result not in (float("inf"), float("-inf")) else default
