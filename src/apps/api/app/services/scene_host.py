"""The edits a generated scene can land on, and the words its ideas quote (KRI-1717).

* ``talking`` (a phone ``subtitled`` edit): the take's own words (``overlay_transcript``); a
  scene covers them or pauses the take (KRI-1715).
* ``voiceover`` (a phone ``narrated`` edit): her recorded voiceover's words, persisted by the
  render as ``narration_words`` on the voiceover's own clock. A scene only covers them: the voice
  keeps running under it, so nothing pauses and the video keeps its length.

A Voiceover edit made before its words were kept (or with the scene switch off when it was
made) has no words: it gets no ideas and an own prompt finds no room. Nothing is transcribed
again here, and the caption cues are never read: they may be translated, dropped or edited.
"""

from __future__ import annotations

from typing import Any, Literal

SceneHost = Literal["talking", "voiceover"]

NARRATION_WORDS_FIELD = "narration_words"
_NARRATION_TRACK = "narration"


def scene_host(variant: Any) -> SceneHost | None:
    """What a scene can do on ``variant``, or None when it cannot take one. A Voiceover edit
    needs its editor lanes, because the creator's Save is what renders the scene's card."""
    from app.services.phone_rollout import phone_voiceover_editor_lanes_supported  # noqa: PLC0415
    from app.services.phone_subtitled_editor import (  # noqa: PLC0415
        is_phone_subtitled_editor_variant,
    )

    if not isinstance(variant, dict):
        return None
    if is_phone_subtitled_editor_variant(variant):
        return "talking"
    if (
        variant.get("render_destination") == "device"
        and variant.get("resolved_archetype") == "narrated"
        and phone_voiceover_editor_lanes_supported(require_client=False)
    ):
        return "voiceover"
    return None


def narration_word_rows(words: Any) -> list[dict[str, Any]]:
    """The render's words as the variant keeps them, on the voiceover's own clock."""
    return [
        {"word": w.text, "start_s": float(w.start_s), "end_s": float(w.end_s)}
        for w in words
        if str(w.text).strip()
    ]


def voiceover_take(plan: dict[str, Any], variant: dict[str, Any]) -> tuple[tuple[dict, ...], float]:
    """Her words on the video's clock, ``{text, start_s, end_s}``, and the video's length.

    The pinned recipe says where the voice plays: its clip starts at ``timeline_start`` and
    plays ``source_duration`` seconds of the recording from ``source_start``. A timeline Save
    that shortened the video cut the voice there too, so a word it no longer plays is left out.
    """
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415
    from app.services.transcript_source import validated_words  # noqa: PLC0415

    recipe = _pinned_recipe(plan, str(variant.get("variant_id") or ""))
    if recipe is None:
        return (), 0.0
    voice = next(
        (clip for track in recipe.tracks if track.id == _NARRATION_TRACK for clip in track.clips),
        None,
    )
    words = validated_words(variant.get(NARRATION_WORDS_FIELD)) or []
    video_s = float(recipe.duration)
    if voice is None or not words:
        return (), video_s
    first = float(voice.source_start)
    last = first + float(voice.source_duration)
    shift = float(voice.timeline_start) - first
    placed = tuple(
        {
            "text": w["word"],
            "start_s": round(w["start_s"] + shift, 3),
            "end_s": round(min(w["end_s"], last) + shift, 3),
        }
        for w in words
        if first <= w["start_s"] < last and w["start_s"] + shift < video_s
    )
    return placed, video_s
