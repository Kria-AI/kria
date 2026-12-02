"""The look a generated scene is designed in: the edit's own (KRI-1731).

A scene plays full screen while her captions keep running, so it is designed in what her captions
show: their face, their ink, and the colour that lights the spoken word as the one accent. The
edit is read as a chat turn sees it now (the saved Talking or Voiceover variant with the fresh
draft over it), so a caption change she has not saved yet wins. ``caption_look_from_variant`` is
the one reading of those fields, the same one the phone's Save compiles her captions with.

- The face is passed as hers. The designer's face menu (`scene_design_rules.SCENE_FONTS`) decides
  what draws it: a face with no passing scene render yet (TikTok Sans) is set in Inter.
- A word is lit by a word caption or by Highlight spoken word, never by a sentence caption or
  with the highlight turned off: only a lit word gives the scene an accent.
- A colour that is not ``#RRGGBB`` is the captions' own default, as on her video.
- An ink that reads better on a light ground than on the scene's deep default gets the warm
  white background, so even the model-free fallback needs no ink flip.
- Captions turned off show nothing to match: the default look.

The remake and fallback of a failed frame look keep the look the first design was asked in (it
is stored with the frame check's ask), so one scene is never two looks.

Failure list and tests: ``tests/routes/test_scene_make_kri1731.py`` (L1 to L10).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import structlog

from app.agents.scene_designer import FALLBACK_BACKGROUND, WARM_WHITE, SceneLook

log = structlog.get_logger()

# A draft's caption change as the editor projection writes it (`caption_<key>`), by the name a
# Save stores it under, which `caption_look_from_variant` reads.
_DRAFT_TO_SAVED = {
    "caption_font": "voiceover_caption_font",
    "caption_color": "caption_text_color",
    "caption_style": "voiceover_caption_style",
}


def edit_look(edit: Mapping[str, Any]) -> SceneLook:
    """The scene look of ``edit`` (a projected Talking or Voiceover edit). Never raises: an edit
    whose captions cannot be read is designed in the default look."""
    from app.pipeline.phone_captions import caption_look_from_variant  # noqa: PLC0415
    from app.pipeline.scene_doc import contrast_ratio, relative_luminance  # noqa: PLC0415

    fields = dict(edit)
    for draft, saved in _DRAFT_TO_SAVED.items():
        value = edit.get(draft)
        if isinstance(value, str) and value.strip():
            fields[saved] = value.strip()
    try:
        captions = caption_look_from_variant(fields)
    except (TypeError, ValueError):
        log.warning("scene_look_unreadable", exc_info=True)
        return SceneLook()
    if not captions.captions_enabled:
        return SceneLook()
    highlight = captions.highlight_spoken_word
    lit = (
        (fields.get("voiceover_caption_style") == "word" or highlight is True)
        and highlight is not False
        and not (captions.dim_words and highlight is None)
    )
    ink = captions.text_color
    on_ink = relative_luminance(ink)
    deep = contrast_ratio(on_ink, relative_luminance(FALLBACK_BACKGROUND))
    light = contrast_ratio(on_ink, relative_luminance(WARM_WHITE))
    return SceneLook(
        font=captions.font_family,
        ink=ink,
        accent=captions.highlight_color if lit and captions.highlight_color != ink else None,
        background=None if deep >= light else WARM_WHITE,
    )


__all__ = ["edit_look"]
