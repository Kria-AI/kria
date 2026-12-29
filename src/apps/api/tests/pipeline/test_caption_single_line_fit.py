"""KRI-1778: automatic Talking captions shown one row at a time, at the creator's size.

The iPhone editor preview (`NativeEditorRenderCompiler.captionParts` with KriaMediaEngine's
`CaptionLineFit`) and the saved video (`phone_captions._fit_single_line_cues`, compiled here) must
split a cue into the same pieces. ``src/apps/ios/Tests/Fixtures/KRI1778OneLineCaptions.json`` holds,
from this module:

  - ``pieces``: `single_line_pieces` for a font, size, box width and text (English and Turkish,
    short and long words, an unbreakable token), checked with CoreText widths by the engine's
    `CaptionLineFitTests`;
  - ``documents``: whole Talking caption edits (canvas, alignment, box width, font, size, word
    times) and the caption layers this compiler draws for them, checked by the app's
    `OneLineCaptionParityTests`, which compiles the same edit with the preview compiler; and
    ``kri1570_layers``: the same edits as an app build from before KRI-1778 gets them (the
    KRI-1570 rule its editor previews), pinned from main before this change.

Ways this can fail, written before the code:
   1. a cue wider than its box at the chosen size is drawn on two or more rows;
   2. pieces are grouped at another size than the one drawn (the old 44 px floor), so a cue that
      fits at 44 px but not at the chosen size stays whole and is shrunk ("silently smaller");
   3. a piece of two or more words, or a word that fits, is drawn below the chosen size;
   4. a change of font, size or box width keeps the old split, so the new look wraps;
   5. a word is dropped, repeated or reordered, punctuation leaves its word, or a Turkish word that
      fits ("İstanbul'daki") is split;
   6. a piece starts before or after its first word is spoken, pieces overlap or leave gaps, the
      cue's own start or end moves, or the pieces of one split word lose that word's time;
   7. a left/right/centre cue's pieces leave their guide;
   8. an unusually long word shrinks its neighbours, drops below 24 px, splits a grapheme cluster
      or runs off the frame;
   9. a box dragged off-centre keeps its full width and runs past the frame edge;
  10. the preview and the saved video split a cue differently;
  11. a landscape or square canvas is fitted with portrait numbers.

The build gate (Tadic, #prs 2026-12-07: an older build previews the KRI-1570 rule, so it must
not be saved the new pieces). Ways it can fail, written before the code:
  12. an older build (a protocol below `CAPTION_PIECES_PROTOCOL`, a build of that number that
      does not name `captionPieces`, or no build at all) gets the new pieces, so its shrunk-cue
      preview and the saved video disagree;
  13. the KRI-1570 output for an older build changes at all;
  14. a build that previews pieces gets the KRI-1570 rule, so they disagree the other way;
  15. a worker acting for a build (the first Talking plan, a chat edit's Save) cannot tell which
      build it is for and groups for the wrong one;
  16. the gate leaks: a bound build outlives its block, or one request's build reaches the next.

Regenerate after a deliberate rule change, on macOS::

    cd src/apps/api && .venv/bin/python -m tests.pipeline.test_caption_single_line_fit
"""

from __future__ import annotations

import json
import math
import os
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

FIXTURE = (
    Path(__file__).resolve().parents[5] / "src/apps/ios/Tests/Fixtures/KRI1778OneLineCaptions.json"
)

_TR_SHORT = "İstanbul'daki yeni oyuncuyla ilgileniyor."
_TR_LONG_WORD = "Kardeşlerimizleyken bile çok gülüyorduk, değil mi?"
_EN = "The extraordinarily complicated football transfer discussion needs a much longer caption"
_EN_SHORT = "Hi! Are you ready?"
_TOKEN = "https://example.com/an-unusually-long-unbreakable-token-for-captions"

# (name, font family, size px, box width px, text): the box widths are the caption boxes the
# editor offers on a 1080 px wide canvas, less a 4 px outline on each side: the centre default
# (920), the side width (0.56), a stored 0.68 and the default box beside the Kria mark (0.6 by
# the mark's keep-out), plus a landscape centre box.
_PIECE_CASES: list[tuple[str, str, float, float, str]] = [
    ("tr-78-centre", "TikTok Sans", 78, 912, _TR_SHORT),
    ("tr-120-centre", "TikTok Sans", 120, 912, _TR_SHORT),
    ("tr-160-centre", "TikTok Sans", 160, 912, _TR_SHORT),
    ("tr-120-mark", "TikTok Sans", 120, 646, _TR_SHORT),
    ("tr-anybody-120-side", "Anybody", 120, 596.8, _TR_LONG_WORD),
    ("tr-anybody-160-side", "Anybody", 160, 596.8, _TR_LONG_WORD),
    ("en-78-stored", "Inter", 78, 726.4, _EN),
    ("en-120-stored", "Inter", 120, 726.4, _EN),
    ("en-anybody-78-stored", "Anybody", 78, 726.4, _EN),
    ("en-montserrat-96-centre", "Montserrat Bold", 96, 912, _EN),
    ("en-78-landscape", "TikTok Sans", 78, 1627.6, _EN),
    ("en-short-78", "Inter", 78, 726.4, _EN_SHORT),
    ("token-96-narrow", "Montserrat Bold", 96, 400, _TOKEN),
]


def _width_fn(family: str, text: str) -> tuple[Callable[[str, float], float], str]:
    """One-row widths in the caption's face, exactly as `_fit_single_line_cues` measures them."""
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.phone_captions import _caption_font

    overlay = {"font_family": family, "text": text}
    resolution = cloud._resolve_typeface_for_overlay(overlay)
    shaped = cloud._auto_shape(resolution.typeface, text, False)
    cache: dict[tuple[str, float], float] = {}

    def width(part: str, size: float) -> float:
        key = (part, size)
        if key not in cache:
            font = _caption_font(resolution.typeface, size)
            cache[key] = cloud._measure_line(
                font, part, cloud._overlay_letter_spacing_px(overlay, size), shape_text=shaped
            )
        return cache[key]

    return width, Path(resolution.file).name


def _pieces(family: str, size: float, limit: float, text: str) -> list[dict[str, Any]]:
    from app.pipeline.phone_captions import single_line_pieces

    width, _file = _width_fn(family, text)
    return [
        {"text": p.text, "size_px": p.size, "start": list(p.start), "end": list(p.end)}
        for p in single_line_pieces(text.split(), size=size, limit=limit, width=width)
    ]


def _old_rule(family: str, size: float, limit: float, text: str) -> list[dict[str, Any]]:
    """The rule before KRI-1778 (KRI-1570): group at min(size, 44 px), then shrink the whole cue."""
    width, _file = _width_fn(family, text)
    words = text.split()
    floor = min(size, 44.0)
    groups: list[list[str]] = []
    current: list[str] = []
    if width(text, floor) <= limit:
        groups = [words]
    else:
        for word in words:
            if current and width(" ".join([*current, word]), floor) > limit:
                groups.append(current)
                current = []
            current.append(word)
        groups.append(current)
    shrunk = size
    widest = max(width(" ".join(g), shrunk) for g in groups)
    while shrunk > 24 and widest > limit:
        shrunk = max(24, min(shrunk - 1, math.floor(shrunk * limit / widest)))
        widest = max(width(" ".join(g), shrunk) for g in groups)
    return [{"text": " ".join(g), "size_px": shrunk} for g in groups]


def _defects(
    family: str, size: float, limit: float, text: str, pieces: list[dict[str, Any]]
) -> list[str]:
    """What is wrong with ``pieces`` as the one-row display of ``text`` (empty: nothing)."""
    width, _file = _width_fn(family, text)
    defects = []
    if " ".join(p["text"] for p in pieces).split() != text.split() and "".join(
        p["text"] for p in pieces
    ).replace(" ", "") != text.replace(" ", ""):
        defects.append("words changed")
    for piece in pieces:
        if width(piece["text"], piece["size_px"]) > limit + 0.01:
            defects.append(f"wider than the box: {piece['text']!r}")
        alone_too_wide = " " not in piece["text"] and width(piece["text"], size) > limit
        if not alone_too_wide and piece["size_px"] != size:
            defects.append(f"drawn below the chosen size: {piece['text']!r} at {piece['size_px']}")
        if piece["size_px"] < min(size, 24):
            defects.append(f"below 24 px: {piece['text']!r}")
    return defects


def _variant(case: dict[str, Any]) -> dict[str, Any]:
    return {
        "caption_editor_style": case["caption_editor_style"],
        "voiceover_caption_font": case["font_family"],
        "voiceover_caption_style": case.get("caption_style", "sentence"),
        "caption_size_px": case["size_px"],
    }


def _timed_cue(text: str, start: float, step: float) -> dict[str, Any]:
    words = text.split()
    return {
        "text": text,
        "start_s": start,
        "end_s": start + step * len(words),
        "words": [
            {"text": w, "start_s": start + i * step, "end_s": start + (i + 0.8) * step}
            for i, w in enumerate(words)
        ],
    }


_CANVASES = {"portrait": (1080, 1920), "landscape": (1920, 1080), "square": (1080, 1080)}


def _document_cases() -> list[dict[str, Any]]:
    from app.pipeline.phone_captions import CaptionGuides

    cases = []
    # Height 0.55 keeps every canvas's line clear of the Kria mark; 0.78 sits level with it on a
    # portrait canvas, where the box narrows to clear the mark (the low default spot).
    for orientation, family, size, alignment, width_frac, x, y in [
        ("portrait", "TikTok Sans", 78, "center", 0.85, None, 0.78),
        ("portrait", "TikTok Sans", 120, "center", 0.85, None, 0.55),
        ("portrait", "Anybody", 120, "left", 0.68, None, 0.55),
        ("portrait", "Inter", 160, "right", 0.68, None, 0.55),
        ("landscape", "TikTok Sans", 120, "center", 0.85, None, 0.55),
        ("square", "Montserrat Bold", 96, "left", 0.68, None, 0.55),
        # Dragged right of centre: the box keeps inside the frame (2 x (0.97 - 0.8) of the width).
        ("portrait", "TikTok Sans", 96, "center", 0.85, 0.8, 0.55),
    ]:
        style = {
            "alignment": alignment,
            "position_x_frac": CaptionGuides.x_for(alignment) if x is None else x,
            "position_y_frac": y,
            "max_width_frac": width_frac,
        }
        name = f"{orientation}-{family.split()[0].lower()}-{size}-{alignment}"
        name += "-by-the-mark" if y == 0.78 else ""
        cases.append(
            {
                "name": name + ("" if x is None else "-dragged"),
                "orientation": orientation,
                "canvas": {"width": _CANVASES[orientation][0], "height": _CANVASES[orientation][1]},
                "font_family": family,
                "size_px": size,
                "caption_editor_style": style,
                "cues": [
                    _timed_cue(_TR_SHORT, 0.0, 0.5),
                    _timed_cue(_EN, 3.0, 0.4),
                    _timed_cue(_TR_LONG_WORD, 9.0, 0.5),
                    {"text": _EN_SHORT, "start_s": 13.0, "end_s": 15.0},
                ],
            }
        )
    # The caption the iPhone editor showed whole while the saved video split it (KRI-1844 phone
    # test, job ba21023b, 2026-12-26): its own look and word times, moved to start at 0.339.
    cases.append(
        {
            "name": "portrait-tiktok-bold-78-kri1844",
            "orientation": "portrait",
            "canvas": {"width": 1080, "height": 1920},
            "font_family": "TikTok Sans Bold",
            "size_px": 78,
            "caption_editor_style": {
                "alignment": "center",
                "position_x_frac": 0.5,
                "position_y_frac": 0.81,
                "max_width_frac": 0.68,
            },
            "cues": [
                {
                    "text": "Ne önemli, ne önemli?",
                    "start_s": 0.339,
                    "end_s": 1.419,
                    "words": [
                        {"text": "Ne", "start_s": 0.339, "end_s": 0.539},
                        {"text": "önemli,", "start_s": 0.539, "end_s": 0.839},
                        {"text": "ne", "start_s": 0.959, "end_s": 1.079},
                        {"text": "önemli?", "start_s": 1.079, "end_s": 1.419},
                    ],
                }
            ],
        }
    )
    return cases


def _sentence_build() -> tuple[int, tuple[str, ...]]:
    """KRI-1955: a build that previews every caption of a sentence at one size."""
    from app.services.client_protocol import (
        CAPTION_PIECES_FEATURE,
        CAPTION_SENTENCE_SIZE_FEATURE,
        CAPTION_SENTENCE_SIZE_PROTOCOL,
    )

    return CAPTION_SENTENCE_SIZE_PROTOCOL, (CAPTION_PIECES_FEATURE, CAPTION_SENTENCE_SIZE_FEATURE)


def _new_build() -> tuple[int, tuple[str, ...]]:
    from app.services.client_protocol import CAPTION_PIECES_FEATURE, CAPTION_PIECES_PROTOCOL

    return CAPTION_PIECES_PROTOCOL, (CAPTION_PIECES_FEATURE,)


def _old_build() -> tuple[int, tuple[str, ...]]:
    protocol, features = _new_build()
    return protocol - 1, features


# KRI-1955, written before the code. Ways a sentence can still change size:
#   S1 its words are drawn at their own fitted sizes (reported: "var" large, "sakatlanıyordum"
#      small);
#   S2 a sentence split over several caption lines shares a size only inside each line;
#   S3 the size leaks into the next sentence, or "3 gün;" / a Greek question mark is misread;
#   S4 a line the creator sized on its own is resized by its neighbours, or resizes them;
#   S5 an unbreakable link (split at 24 px) pulls its whole sentence down to 24 px;
#   S6 a word leaves the frame or a second row appears;
#   S8 a line that is not drawn (hidden, past the end of the video, cut to nothing) counts on one
#      side only, so sizes jump on Save (found in review);
#   S9 a caption box keeps the padding of the size asked for;
#   S10 captions of one font in two scripts are measured in two faces on one side only, so a
#      sentence changes size (and face) on Save; or no face draws both and only one side falls back;
#   S11 the words of Word by Word are shown at other times than previewed, or several at once;
#   S7 the preview and the saved video pick different sizes, or an older build's captions change.
_SENTENCE_CUES: list[dict[str, Any]] = [
    _timed_cue("O sezon çok var", 0.0, 0.5),
    _timed_cue("ama sürekli sakatlanıyordum.", 2.0, 0.6),
    _timed_cue("Sonra ne oldu?", 4.0, 0.5),
    _timed_cue(f"Bak {_TOKEN} burada!", 6.0, 0.8),
    _timed_cue("Τι έγινε;", 9.0, 0.5),
    _timed_cue("Evet; ama", 10.5, 0.5),
    _timed_cue("inanılmazmışçasına güzeldi.", 12.0, 0.7),
]


# S3: does this caption line end its sentence? Read by the preview's `CaptionLineFit.endsSentence`.
_SENTENCE_ENDS = {
    "Oldu.": True,
    "Ne oldu?!": True,
    "Dedi ki \u201coldu.\u201d": True,
    "(bitti!)": True,
    "Τι έγινε;": True,
    "Τι έγινε\u037e": True,
    "ماذا حدث؟": True,
    "Evet;": False,
    "sezon çok var": False,
    "bekle…": False,
    "ama,": False,
    "...": True,
    "\u201d": False,
}


def _sentence_cases() -> list[dict[str, Any]]:
    cases = []
    for name, family, size, word_by_word in [
        ("sentence-tiktok-bold-240", "TikTok Sans Bold", 240, False),
        ("sentence-anybody-160", "Anybody", 160, False),
        ("sentence-inter-78", "Inter", 78, False),
        ("words-tiktok-bold-240", "TikTok Sans Bold", 240, True),
        ("words-anybody-160", "Anybody", 160, True),
    ]:
        style: dict[str, Any] = {
            "alignment": "center",
            "position_x_frac": 0.5,
            "position_y_frac": 0.55,
            "max_width_frac": 0.68,
        }
        if word_by_word:
            style["highlight_spoken_word"] = True
        cues = [dict(cue) for cue in _SENTENCE_CUES]
        cases.append(
            {
                "name": name,
                "orientation": "portrait",
                "canvas": {"width": 1080, "height": 1920},
                "font_family": family,
                "size_px": size,
                "caption_style": "word" if word_by_word else "sentence",
                "caption_editor_style": style,
                "cues": cues,
            }
        )
        if family == "Anybody":
            # S10: a Cyrillic word inside the first sentence (one face draws every caption), then
            # Hangul and Arabic, which no single face draws.
            mixed = [dict(cue) for cue in cues]
            mixed[0] = _timed_cue("O sezon Москва var", 0.0, 0.5)
            cases.append({**cases[-1], "name": f"{name}-mixed-script", "cues": mixed})
            apart = [dict(cue) for cue in cues]
            apart[2] = _timed_cue("정말 좋아요!", 4.0, 0.5)
            apart[4] = _timed_cue("ماذا حدث؟", 9.0, 0.5)
            cases.append({**cases[-1], "name": f"{name}-no-common-face", "cues": apart})
        if size == 240:
            # S8: the line with the longest word, which also ends its sentence, is hidden, and the
            # last line starts after the video ends.
            hidden = [dict(cue) for cue in cues]
            hidden[1]["hidden_spans"] = [[0.0, 10.0]]
            cases.append(
                {**cases[-1], "name": f"{name}-hidden", "cues": hidden, "duration_s": 12.0}
            )
    return cases


def _compiled_layers(
    case: dict[str, Any], build: tuple[int | None, tuple[str, ...]] | None = None
) -> list[Any]:
    """The caption layers saved for ``case``, for the app build ``build`` (default: one that
    previews one-row pieces; ``None`` protocol: no build)."""
    from app.config import settings
    from app.pipeline.phone_captions import (
        caption_look_from_variant,
        caption_preview_build,
        compile_caption_layers,
    )

    protocol, features = build if build is not None else _new_build()
    look = caption_look_from_variant(_variant(case))
    if case.get("caption_style") == "word":  # what a build that shows one word at a time gets
        look = replace(look, single_word=True)
    if case.get("box"):
        look = replace(look, box_color="#111111")
    # Hangul and Arabic need the script faces every build since protocol 35 ships.
    verified = [*settings.phone_render_verified_features, "scriptFonts"]
    with (
        mock.patch.object(settings, "phone_render_verified_features", verified),
        caption_preview_build(protocol, features),
    ):
        return compile_caption_layers(
            case["cues"],
            canvas_width=case["canvas"]["width"],
            canvas_height=case["canvas"]["height"],
            style=case.get("caption_style", "sentence"),
            look=look,
            timeline_duration_s=case.get("duration_s"),
            single_line=True,
        )


def _layer_summary(layer: Any) -> dict[str, Any]:
    return {
        "id": layer.id,
        "text": " ".join(run.text for run in layer.runs),
        "rows": len({round(run.baseline_y, 2) for run in layer.runs}),
        "size_px": layer.runs[0].font_size,
        "start_s": round(layer.start, 4),
        "end_s": round(layer.end, 4),
    }


def _sentence_layer(layer: Any) -> dict[str, Any]:
    """What the preview must show too: one-row pieces, or one word at a time (`words`)."""
    summary = {
        **_layer_summary(layer),
        "sizes_px": [run.font_size for run in layer.runs],
        "fonts": sorted({run.font_asset_id for run in layer.runs}),
    }
    if layer.karaoke is not None and layer.karaoke.single_word:
        summary["words"] = [
            {"text": run.text, "start_s": round(layer.start + start, 4)}
            for run, start in zip(layer.runs, layer.karaoke.starts, strict=True)
        ]
    return summary


def build_fixture() -> dict[str, Any]:
    pieces = []
    for name, family, size, limit, text in _PIECE_CASES:
        _width, font_file = _width_fn(family, text)
        pieces.append(
            {
                "name": name,
                "font_family": family,
                "font_file": font_file,
                "size_px": size,
                "limit_px": limit,
                "text": text,
                "pieces": _pieces(family, size, limit, text),
            }
        )
    documents = [
        {
            **case,
            "layers": [_layer_summary(layer) for layer in _compiled_layers(case)],
            "kri1570_layers": [
                _layer_summary(layer) for layer in _compiled_layers(case, _old_build())
            ],
            "sentence_layers": [
                _sentence_layer(layer) for layer in _compiled_layers(case, _sentence_build())
            ],
        }
        for case in _document_cases()
    ]
    sentence_documents = [
        {
            **case,
            "sentence_layers": [
                _sentence_layer(layer) for layer in _compiled_layers(case, _sentence_build())
            ],
        }
        for case in _sentence_cases()
    ]
    return {
        "about": (
            "KRI-1778: one-row Talking captions as the server splits them. Generated by "
            "src/apps/api/tests/pipeline/test_caption_single_line_fit.py; do not edit by hand."
        ),
        "generated_on": sys.platform,
        "minimum_size_px": 24,
        "pieces": pieces,
        "documents": documents,
        "sentence_documents": sentence_documents,
        # A list: Swift reads the two Greek question marks as one dictionary key.
        "sentence_ends": [{"text": text, "ends": ends} for text, ends in _SENTENCE_ENDS.items()],
    }


@pytest.fixture(scope="module")
def fresh() -> dict[str, Any]:
    return json.loads(json.dumps(build_fixture()))


@pytest.mark.parametrize("case", _PIECE_CASES, ids=[case[0] for case in _PIECE_CASES])
def test_every_piece_stays_on_one_row_at_the_chosen_size(case) -> None:
    """(1)-(5), (8): each piece fits the box, keeps the size, and no word is lost."""
    _name, family, size, limit, text = case
    pieces = _pieces(family, size, limit, text)
    assert _defects(family, size, limit, text, pieces) == []
    # The places run from the first word to past the last, with no gap or overlap.
    assert pieces[0]["start"] == [0, 0.0]
    assert pieces[-1]["end"] == [len(text.split()), 0.0]
    assert all(a["end"] == b["start"] for a, b in zip(pieces, pieces[1:], strict=False))


def test_the_old_shrinking_rule_is_rejected() -> None:
    """Negative control for (2)/(3): the KRI-1570 rule fits "İstanbul'daki yeni oyuncuyla
    ilgileniyor." at 120 px in the default box by shrinking the whole line; the defect check
    must catch that, and the new rule must not do it."""
    args = ("TikTok Sans", 120, 646, _TR_SHORT)
    old = _old_rule(*args)
    assert old[0]["size_px"] < 120
    assert any("below the chosen size" in d for d in _defects(*args, old))
    # A cue drawn whole at the chosen size (no split) is caught as wider than the box.
    whole = [{"text": _TR_SHORT, "size_px": 120}]
    assert any("wider than the box" in d for d in _defects(*args, whole))
    assert _defects(*args, _pieces(*args)) == []


def test_pieces_reflow_when_font_size_or_box_width_change() -> None:
    """(4): a different look gives a different split, and each split still fits."""
    splits = {
        name: [p["text"] for p in _pieces(family, size, limit, text)]
        for name, family, size, limit, text in _PIECE_CASES
        if text == _TR_SHORT
    }
    assert 1 < len(splits["tr-78-centre"]) < len(splits["tr-120-centre"])
    assert len(splits["tr-120-centre"]) < len(splits["tr-160-centre"])
    assert len(splits["tr-120-mark"]) > len(splits["tr-120-centre"])
    # A Turkish word with a suffix stays whole when it fits.
    assert "İstanbul'daki" in [w for piece in splits["tr-160-centre"] for w in piece.split()]
    english = {
        name: [p["text"] for p in _pieces(family, size, limit, text)]
        for name, family, size, limit, text in _PIECE_CASES
        if text == _EN
    }
    # Same box: another size, or another font at the same size, splits the cue differently.
    assert len(english["en-120-stored"]) > len(english["en-78-stored"])
    assert english["en-anybody-78-stored"] != english["en-78-stored"]
    assert len(english["en-78-landscape"]) < len(english["en-78-stored"])


def test_only_the_too_wide_word_is_drawn_smaller() -> None:
    """(8): at 160 px in the centre box only "İstanbul'daki" is too wide on its own: it shrinks
    alone and its neighbours keep 160 px. In Anybody's very wide face at 160 px in the side box,
    every word too wide on its own shrinks alone, never below 24 px. An unbreakable token is
    split at 24 px, inside the box."""
    pieces = _pieces("TikTok Sans", 160, 912, _TR_SHORT)
    assert [p["text"] for p in pieces if p["size_px"] != 160] == ["İstanbul'daki"]
    assert 24 <= pieces[0]["size_px"] < 160
    width, _file = _width_fn("Anybody", _TR_LONG_WORD)
    for piece in _pieces("Anybody", 160, 596.8, _TR_LONG_WORD):
        if width(piece["text"], 160) > 596.8:
            assert " " not in piece["text"] and 24 <= piece["size_px"] < 160, piece
        else:
            assert piece["size_px"] == 160, piece
    token = _pieces("Montserrat Bold", 96, 400, _TOKEN)
    assert len(token) > 1
    assert "".join(p["text"] for p in token) == _TOKEN
    assert all(p["size_px"] == 24 for p in token)
    # The pieces of one split word share out that word by letters.
    shares = [p["start"][1] for p in token]
    assert shares[0] == 0 and shares == sorted(shares) and all(0 <= s < 1 for s in shares)


@pytest.mark.parametrize("case", _document_cases(), ids=lambda case: case["name"])
def test_saved_video_shows_every_cue_one_row_at_a_time(case: dict[str, Any]) -> None:
    """(1), (3), (5), (6), (7), (9), (11) on the compiled recipe the phone renders."""
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.phone_captions import _caption_font

    layers = _compiled_layers(case)
    width = case["canvas"]["width"]
    size = case["size_px"]
    for cue in case["cues"]:
        mine = sorted(
            (layer for layer in layers if cue["start_s"] <= layer.start < cue["end_s"]),
            key=lambda layer: layer.start,
        )
        assert mine, (case["name"], cue["text"])
        texts = [" ".join(run.text for run in layer.runs) for layer in mine]
        assert " ".join(texts).split() == cue["text"].split() or "".join(texts).replace(
            " ", ""
        ) == cue["text"].replace(" ", "")
        assert mine[0].start == pytest.approx(cue["start_s"])
        assert mine[-1].end == pytest.approx(cue["end_s"])
        assert all(a.end == pytest.approx(b.start) for a, b in zip(mine, mine[1:], strict=False))
        spoken = {w["text"]: w["start_s"] for w in cue.get("words", [])}
        for layer, text in zip(mine[1:], texts[1:], strict=True):
            first = text.split()[0]
            if first in spoken:  # a whole-word piece starts when its first word is spoken
                assert layer.start == pytest.approx(spoken[first]), (case["name"], text)
        for layer, text in zip(mine, texts, strict=True):
            assert len({round(run.baseline_y, 2) for run in layer.runs}) == 1, (case["name"], text)
            if " " in text:
                assert layer.runs[0].font_size == size, (case["name"], text)
            typeface = cloud._resolve_typeface_for_overlay(
                {"font_family": case["font_family"], "text": cue["text"]}
            ).typeface
            for run in layer.runs:
                drawn = cloud._measure_line(_caption_font(typeface, run.font_size), run.text)
                assert -0.5 <= run.x and run.x + drawn <= width + 0.5, (case["name"], run.text)
    # Pieces of a side-aligned cue share its guide edge.
    alignment = case["caption_editor_style"]["alignment"]
    if alignment == "left":
        assert len({round(layer.runs[0].x, 1) for layer in layers}) == 1, case["name"]


def test_fixture_matches_the_caption_compiler(fresh: dict[str, Any]) -> None:
    """(10): the shared fixture the iPhone tests read is what this compiler draws."""
    assert FIXTURE.exists(), "run this module as a script to generate the fixture"
    shared = json.loads(FIXTURE.read_text())
    assert shared["minimum_size_px"] == fresh["minimum_size_px"]
    assert [c["name"] for c in shared["pieces"]] == [c["name"] for c in fresh["pieces"]]
    assert [c["name"] for c in shared["documents"]] == [c["name"] for c in fresh["documents"]]
    for old, new in zip(shared["documents"], fresh["documents"], strict=True):
        for key in ("canvas", "font_family", "size_px", "caption_editor_style", "cues"):
            assert old[key] == new[key], f"{old['name']}/{key} drifted; regenerate"
    # Skia measures through CoreText on macOS and FreeType on Linux, which can move a split, so
    # the exact pieces are pinned only on the platform that generated them.
    if sys.platform == shared["generated_on"]:
        assert shared["pieces"] == fresh["pieces"]
        assert shared["documents"] == fresh["documents"]
        assert shared["sentence_documents"] == fresh["sentence_documents"]


# --- One size per sentence (KRI-1955) ----------------------------------------------------------


# Which cues of `_SENTENCE_CUES` make one sentence.
_SENTENCES = [(0, 1), (2,), (3,), (4,), (5, 6)]


def _sizes_by_sentence(case: dict[str, Any], layers: list[Any]) -> list[dict[str, float]]:
    """Per sentence, the size each of its shown pieces (or words) is drawn at."""
    out = []
    for members in _SENTENCES:
        first, last = case["cues"][members[0]], case["cues"][members[-1]]
        out.append(
            {
                run.text: run.font_size
                for layer in layers
                if first["start_s"] <= layer.start < last["end_s"]
                for run in layer.runs
            }
        )
    return out


def test_captions_of_one_font_are_saved_in_one_face() -> None:
    """S10: a Cyrillic word changes the face of every caption, not only of its own line. A build
    from before this rule keeps its face per line (the negative control)."""
    cases = {case["name"]: case for case in _sentence_cases()}
    for prefix in ("sentence", "words"):
        case = cases[f"{prefix}-anybody-160-mixed-script"]

        def faces(build: tuple[int, tuple[str, ...]], case: dict[str, Any] = case) -> set[str]:
            return {run.font_asset_id for x in _compiled_layers(case, build) for run in x.runs}

        assert len(faces(_sentence_build())) == 1
        assert len(faces(_new_build())) > 1
        apart = cases[f"{prefix}-anybody-160-no-common-face"]
        assert len(faces(_sentence_build(), apart)) > 1


@pytest.mark.parametrize("case", _sentence_cases(), ids=lambda case: case["name"])
def test_word_by_word_shows_one_whole_word_at_its_time(case: dict[str, Any]) -> None:
    """S11: every spoken word once, whole, on its own row, from the moment it is said."""
    if case["caption_style"] != "word":
        pytest.skip("shown in rows, see test_a_sentence_is_drawn_at_one_size")
    end = case.get("duration_s", math.inf)
    spoken = [
        (word["text"], word["start_s"])
        for cue in case["cues"]
        if not cue.get("hidden_spans") and cue["start_s"] < end
        for word in cue["words"]
    ]
    layers = _compiled_layers(case, _sentence_build())
    assert all(layer.karaoke.single_word and layer.karaoke.active_only for layer in layers)
    shown = [
        (word["text"], word["start_s"]) for x in layers for word in _sentence_layer(x)["words"]
    ]
    assert [text for text, _ in shown] == [text for text, _ in spoken]
    assert [at for _, at in shown] == pytest.approx([at for _, at in spoken], abs=0.002)
    for layer, following in zip(layers, layers[1:], strict=False):
        assert layer.end <= following.start + 1e-6, "two lines at once"


def _sentence_defects(case: dict[str, Any], layers: list[Any]) -> list[str]:
    """S1, S2, S5, S6: sentences drawn at several sizes, and anything outside the frame."""
    from app.pipeline import text_overlay_skia as cloud
    from app.pipeline.phone_captions import _caption_font

    defects = []
    for number, sizes in enumerate(_sizes_by_sentence(case, layers)):
        # The parts of the unbreakable link (or the link whole, one word at a time) stand apart.
        words = {text: px for text, px in sizes.items() if text not in _TOKEN}
        if len(set(words.values())) != 1:
            defects.append(f"sentence {number} changes size: {words}")
        if min(words.values()) <= 24:
            defects.append(f"sentence {number} pulled down to the floor")
    everything = " ".join(cue["text"] for cue in case["cues"])

    def drawn_face(run: Any) -> Any:
        for text in (run.text, everything):
            found = cloud._resolve_typeface_for_overlay(
                {"font_family": case["font_family"], "text": text}
            )
            if run.font_asset_id == f"font-{Path(found.file).name}":
                return found.typeface
        raise AssertionError(f"{run.text!r} is drawn in {run.font_asset_id}")

    for layer in layers:
        if case["caption_style"] == "sentence" and len({r.baseline_y for r in layer.runs}) != 1:
            defects.append("two rows")
        for run in layer.runs:
            drawn = cloud._measure_line(_caption_font(drawn_face(run), run.font_size), run.text)
            if run.text != _TOKEN and not (-0.5 <= run.x and run.x + drawn <= 1080.5):
                defects.append(f"outside the frame: {run.text!r}")
    return defects


@pytest.mark.parametrize("case", _sentence_cases(), ids=lambda case: case["name"])
def test_a_sentence_is_drawn_at_one_size(case: dict[str, Any]) -> None:
    """S1-S3, S5, S6, with the build before KRI-1955 as the negative control."""
    layers = _compiled_layers(case, _sentence_build())
    assert _sentence_defects(case, layers) == []
    if case["size_px"] == 240:
        before = _sentence_defects(case, _compiled_layers(case))
        assert any("changes size" in defect for defect in before), "S1: what was reported"
        # S3: sentences keep their own sizes; the short question stays larger than the long one.
        sizes = [max(sizes.values()) for sizes in _sizes_by_sentence(case, layers)]
        assert sizes[1] > sizes[0]


@pytest.mark.parametrize("word_by_word", [False, True], ids=["sentence", "words"])
def test_a_line_that_is_not_drawn_still_sets_its_sentence(word_by_word: bool) -> None:
    """S8: hiding a line, or ending the video before it, changes no other line's size."""
    prefix = "words" if word_by_word else "sentence"
    cases = {case["name"]: case for case in _sentence_cases()}
    whole = cases[f"{prefix}-tiktok-bold-240"]
    cut = cases[f"{prefix}-tiktok-bold-240-hidden"]
    shown = _sizes_by_sentence(whole, _compiled_layers(whole, _sentence_build()))
    left = _sizes_by_sentence(cut, _compiled_layers(cut, _sentence_build()))
    assert "sakatlanıyordum." not in left[0] and "güzeldi." not in left[4]
    for before, after in zip(shown, left, strict=True):
        assert after and after.items() <= before.items()


def test_a_caption_box_is_scaled_for_the_letters_in_it() -> None:
    """S9: the padding follows the size drawn, as the preview's does; older builds keep theirs."""
    case = _sentence_cases()[0]
    case = {**case, "box": True}
    layer = _compiled_layers(case, _sentence_build())[0]
    assert layer.runs[0].font_size < 240
    assert layer.background.radius == pytest.approx(0.35 * layer.runs[0].font_size, abs=0.01)
    assert _compiled_layers(case)[0].background.radius == pytest.approx(0.35 * 240, abs=0.01)


def test_a_line_sized_by_hand_neither_gives_nor_takes_a_size() -> None:
    """S4: "sakatlanıyordum" sized on its own at 60 px leaves its sentence at 240 px, and a short
    line sized at 90 px stays 90 px in a sentence whose long word needs less than 240 px."""
    case = _sentence_cases()[0]

    def sizes(own: dict[int, int]) -> list[dict[str, float]]:
        cues = [{**cue, "id": f"c{i}"} for i, cue in enumerate(case["cues"])]
        for index, px in own.items():
            cues[index]["size_px"] = px
        edited = {**case, "cues": cues}
        return _sizes_by_sentence(edited, _compiled_layers(edited, _sentence_build()))

    shared = set(sizes({})[0].values())
    assert len(shared) == 1 and shared.pop() < 240
    long_line_small = sizes({1: 60})[0]
    assert long_line_small.pop("ama sürekli") == long_line_small.pop("sakatlanıyordum.") == 60
    assert min(long_line_small.values()) > max(sizes({})[0].values())
    short_line_small = sizes({0: 90})[0]
    assert {short_line_small[text] for text in short_line_small if "sezon" in text} == {90}


def test_a_line_ends_its_sentence_where_the_captions_say_so() -> None:
    """S3, on the server; the engine's `CaptionLineFitTests` reads the same table."""
    from app.pipeline.captions import text_ends_sentence

    assert {text: text_ends_sentence(text) for text in _SENTENCE_ENDS} == _SENTENCE_ENDS


def test_only_a_build_that_previews_sentence_sizes_gets_them() -> None:
    """S7: the protocol number and the feature name are both needed."""
    case = _sentence_cases()[0]
    protocol, features = _sentence_build()
    before = [_layer_summary(layer) for layer in _compiled_layers(case)]
    new = [_layer_summary(layer) for layer in _compiled_layers(case, (protocol, features))]
    assert new != before
    for build in ((protocol - 1, features), (protocol, features[:1])):
        assert [_layer_summary(layer) for layer in _compiled_layers(case, build)] == before


# --- The build gate (12)-(16) ------------------------------------------------------------------


def _letters(layers: list[dict[str, Any]]) -> str:
    return "".join(" ".join(layer["text"] for layer in layers).split())


@pytest.mark.parametrize("case", _document_cases(), ids=lambda case: case["name"])
def test_an_older_build_is_saved_todays_captions_unchanged(case: dict[str, Any]) -> None:
    """(12), (13): a build before `CAPTION_PIECES_PROTOCOL`, a build of that number that does not
    name `captionPieces` (another branch's), and no build at all are all saved the KRI-1570
    layers, exactly as main drew them before this change (`kri1570_layers`, pinned on the
    platform that generated the fixture; the words everywhere)."""
    shared = json.loads(FIXTURE.read_text())
    pinned = {doc["name"]: doc for doc in shared["documents"]}[case["name"]]["kri1570_layers"]
    protocol, _features = _new_build()
    for build in (_old_build(), (protocol, ("sceneSets",)), (None, ())):
        got = [_layer_summary(layer) for layer in _compiled_layers(case, build)]
        assert _letters(got) == _letters(pinned), (case["name"], build)
        assert all(layer["rows"] == 1 for layer in got), (case["name"], build)
        if sys.platform == shared["generated_on"]:
            assert got == pinned, (case["name"], build)


def test_the_two_rules_differ_on_these_edits() -> None:
    """Negative control for (12)-(14): on most of these edits the KRI-1570 layers and the pieces
    differ (the old rule shrinks a whole cue, the new one keeps the size), so a gate that always
    picks one rule fails the test above or the saved-video test."""
    cases = _document_cases()
    differ = [
        case["name"]
        for case in cases
        if [_layer_summary(x) for x in _compiled_layers(case)]
        != [_layer_summary(x) for x in _compiled_layers(case, _old_build())]
    ]
    assert len(differ) >= len(cases) - 2, differ
    # The old rule's signature: one shrunk size for the whole long English cue.
    case = next(c for c in cases if c["name"] == "portrait-tiktok-120-center")
    old = [x for x in _compiled_layers(case, _old_build()) if 3.0 <= x.start < 9.0]
    new = [x for x in _compiled_layers(case) if 3.0 <= x.start < 9.0]
    assert len({x.runs[0].font_size for x in old}) == 1 and old[0].runs[0].font_size < 120
    assert all(x.runs[0].font_size == 120 for x in new if len(x.runs) > 1)


def test_only_a_build_that_previews_pieces_gets_them() -> None:
    """(12), (14), (16) as the request middleware records the calling build
    (`X-Kria-Client-Protocol` / `X-Kria-Client-Features`), and a worker's bound build."""
    from app.pipeline.phone_captions import caption_preview_build, one_row_caption_pieces
    from app.services.client_protocol import (
        clear_request_context,
        set_client_features,
        set_client_protocol,
    )

    protocol, (feature,) = _new_build()
    assert one_row_caption_pieces() is False, "a worker acting for no build: KRI-1570"
    for header_protocol, header_features, expected in [
        (None, None, False),  # no app build (the web, a script)
        (protocol - 1, feature, False),  # an older build
        (protocol, "sceneSets,sceneAlpha", False),  # the same number from another branch
        (protocol, f"sceneSets,{feature}", True),
        (protocol + 7, feature, True),
    ]:
        set_client_protocol(header_protocol)
        set_client_features(header_features)
        try:
            assert one_row_caption_pieces() is expected, (header_protocol, header_features)
            # A worker's bound build decides inside its block, and only there.
            with caption_preview_build(protocol - 1, [feature]):
                assert one_row_caption_pieces() is False
            with caption_preview_build(protocol, [feature]):
                assert one_row_caption_pieces() is True
            assert one_row_caption_pieces() is expected
        finally:
            clear_request_context()
    assert one_row_caption_pieces() is False, "one request's build must not reach the next"


def test_a_talking_save_is_grouped_as_the_calling_build_previews_it(monkeypatch) -> None:
    """(12)-(14) through the editor's Save (`prepare_editor_commit` -> the phone Talking recipe):
    an older build is saved one shrunk size per cue, a build that previews pieces is saved
    pieces at the chosen size."""
    from app.services.client_protocol import (
        clear_request_context,
        set_client_features,
        set_client_protocol,
    )
    from app.services.device_render import device_status
    from tests.routes.test_phone_subtitled_editor_commit import phone_job, save

    protocol, (feature,) = _new_build()
    cue = {"text": _EN, "start_s": 0.0, "end_s": 6.0}
    saved: dict[str, list[Any]] = {}
    for name, header in {
        "older": (protocol - 1, feature),
        "same-number-other-branch": (protocol, "sceneSets"),
        "pieces": (protocol, feature),
    }.items():
        job = phone_job(monkeypatch)
        set_client_protocol(header[0])
        set_client_features(header[1])
        try:
            save(job, caption_cues=[cue])
        finally:
            clear_request_context()
        layers = device_status(job, "subtitled").request.recipe.text_layers
        saved[name] = [x for x in layers if x.id.startswith("caption")]
        texts = " ".join(" ".join(run.text for run in x.runs) for x in saved[name])
        assert texts.split() == _EN.split(), name
        assert all(len({round(r.baseline_y, 2) for r in x.runs}) == 1 for x in saved[name]), name
    summary = {
        name: [(" ".join(r.text for r in x.runs), x.runs[0].font_size) for x in layers]
        for name, layers in saved.items()
    }
    assert summary["older"] == summary["same-number-other-branch"]
    old_sizes = {size for _text, size in summary["older"]}
    assert len(old_sizes) == 1, "KRI-1570: one size for the whole cue"
    chosen = max(size for _text, size in summary["pieces"])
    assert old_sizes.pop() < chosen, "the old rule shrinks the cue; the negative control"
    assert all(size == chosen for text, size in summary["pieces"] if " " in text)
    assert len(summary["pieces"]) > len(summary["older"])


@pytest.mark.parametrize(
    ("stamp", "expected"),
    [
        ({}, False),
        ({"creator_client_protocol": "old", "creator_client_features": ["captionPieces"]}, False),
        ({"creator_client_protocol": "new", "creator_client_features": ["sceneSets"]}, False),
        ({"creator_client_protocol": "new", "creator_client_features": ["captionPieces"]}, True),
    ],
    ids=["unstamped", "older-build", "other-branch", "pieces-build"],
)
def test_the_first_talking_plan_is_grouped_for_the_approving_build(
    monkeypatch, stamp: dict[str, Any], expected: bool
) -> None:
    """(15), (16): the phone Talking job runs for the build stamped on the Job when it was
    approved (`creator_client_protocol` / `creator_client_features`), through the real dispatch."""
    from app.pipeline.phone_captions import one_row_caption_pieces
    from app.tasks import generative_build as gb
    from tests.tasks.test_route_shadow_dispatch import _phone

    protocol, _features = _new_build()
    numbers = {"old": protocol - 1, "new": protocol}
    harness = _phone(monkeypatch, edit_format="subtitled", clips=1)
    harness.job.all_candidates.update(
        {
            key: numbers.get(value, value) if isinstance(value, str) else value
            for key, value in stamp.items()
        }
    )
    seen: list[bool] = []
    monkeypatch.setattr(
        gb, "_run_phone_subtitled_job", lambda *_a, **_k: seen.append(one_row_caption_pieces())
    )
    harness.run()
    assert seen == [expected]
    assert one_row_caption_pieces() is False


def test_a_chat_edit_save_is_grouped_for_the_approving_build() -> None:
    """(15): a chat edit is saved by the approval worker (`_claim_approval_dispatch`), which has
    no request: its `prepare_editor_commit` runs inside `caption_preview_build` bound to the build
    recorded on the approval. (The approval runs themselves are Postgres tests, run in CI.)"""
    import ast
    import inspect
    import textwrap

    from app.tasks import kria_runtime

    tree = ast.parse(textwrap.dedent(inspect.getsource(kria_runtime._claim_approval_dispatch)))

    def named(node: ast.AST, name: str) -> bool:
        return isinstance(node, ast.Call) and getattr(node.func, "id", None) == name

    saves = [node for node in ast.walk(tree) if named(node, "prepare_editor_commit")]
    bound = [
        item.context_expr
        for node in ast.walk(tree)
        if isinstance(node, ast.With)
        for item in node.items
        if named(item.context_expr, "caption_preview_build")
    ]
    assert saves and bound
    inside = {
        id(node)
        for block in ast.walk(tree)
        if isinstance(block, ast.With)
        and any(named(item.context_expr, "caption_preview_build") for item in block.items)
        for node in ast.walk(block)
    }
    assert all(id(call) in inside for call in saves)
    source = ast.unparse(bound[0])
    assert "APPROVAL_CLIENT_PROTOCOL_FIELD" in source and "APPROVAL_CLIENT_FEATURES_FIELD" in source


if __name__ == "__main__":  # pragma: no cover - regeneration entry point
    for key, value in {
        "STORAGE_BUCKET": "nova-test",
        "STORAGE_PROVIDER": "gcs",
        "DATABASE_URL": "postgresql://postgres:postgres@localhost:5432/nova_test",
    }.items():
        os.environ.setdefault(key, value)
    FIXTURE.write_text(json.dumps(build_fixture(), indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {FIXTURE}")
