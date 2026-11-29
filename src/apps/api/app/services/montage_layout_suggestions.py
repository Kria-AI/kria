"""Conservative, read-only layout recommendations for visual montage moments.

The scorer deliberately returns no recommendation unless callers provide grounded
story and per-occurrence visual evidence. It neither writes a draft nor invents
media identities, so the native client can preview, apply, or dismiss it safely.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MontageLayout = Literal["postcards", "three_way_split", "contact_sheet_reveal"]
_SHORT_INTERVAL_S = 1.5


class TimelineOccurrence(BaseModel):
    """One already-rendered timeline occurrence, never a source asset selector."""

    occurrence_id: str = Field(min_length=1, max_length=128)
    media_id: str | None = None
    media_kind: Literal["image", "video"]
    duration_s: float = Field(gt=0.0)
    output_start_s: float = Field(ge=0.0)
    visual_grounded: bool = False


class MontageLayoutContext(BaseModel):
    """The evidence required before presenting a visual-only layout card."""

    occurrences: list[TimelineOccurrence] = Field(default_factory=list)
    story_grounded: bool = False
    audio_led: bool = False
    has_voiceover: bool = False
    has_captions: bool = False
    spoken_edit: bool = False


class MontageLayoutRecommendation(BaseModel):
    """A preview-only placement proposal bound to current timeline occurrences."""

    layout: MontageLayout
    anchor_slot_id: str = Field(min_length=1, max_length=128)
    source_slot_ids: tuple[str, str, str]
    start_s: float = Field(ge=0.0)
    duration_s: float = Field(gt=0.0)
    is_advisory: Literal[True] = True


def recommend_montage_layout(
    context: MontageLayoutContext,
) -> MontageLayoutRecommendation | None:
    """Return one grounded visual-layout idea, or decline without changing the timeline."""
    if (
        not context.story_grounded
        or context.audio_led
        or context.has_voiceover
        or context.has_captions
        or context.spoken_edit
    ):
        return None

    candidates: list[TimelineOccurrence] = []
    seen_occurrence_ids: set[str] = set()
    seen_media_ids: set[str] = set()
    for occurrence in context.occurrences:
        if (
            occurrence.occurrence_id in seen_occurrence_ids
            or occurrence.media_id in seen_media_ids
            or occurrence.duration_s < _SHORT_INTERVAL_S
            or not occurrence.visual_grounded
        ):
            continue
        seen_occurrence_ids.add(occurrence.occurrence_id)
        if occurrence.media_id is not None:
            seen_media_ids.add(occurrence.media_id)
        candidates.append(occurrence)
    if len(candidates) < 3:
        return None

    selected = candidates[:3]
    layout = _layout_for(selected)
    source_slot_ids = tuple(occurrence.occurrence_id for occurrence in selected)
    return MontageLayoutRecommendation(
        layout=layout,
        anchor_slot_id=source_slot_ids[0],
        source_slot_ids=source_slot_ids,  # type: ignore[arg-type]
        start_s=selected[0].output_start_s,
        duration_s=_SHORT_INTERVAL_S,
    )


def _layout_for(occurrences: list[TimelineOccurrence]) -> MontageLayout:
    image_count = sum(occurrence.media_kind == "image" for occurrence in occurrences)
    if image_count == 0:
        return "three_way_split"
    if image_count >= 2:
        return "postcards"
    return "contact_sheet_reveal"
