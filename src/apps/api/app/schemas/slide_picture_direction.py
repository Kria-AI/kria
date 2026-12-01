"""Review-only picture suggestions for the native Slider editor."""

from __future__ import annotations

import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.text_fold import loose_words


class ProposedSlidePicture(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    slide_id: str = Field(min_length=1, max_length=64)
    subject: str = Field(min_length=1, max_length=650)


class ProposedSlidePictureDirection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    request_quote: str = Field(min_length=1, max_length=240)
    style: str = Field(min_length=1, max_length=300)
    slides: list[ProposedSlidePicture] = Field(min_length=1, max_length=4)


class SlidePicture(ProposedSlidePicture):
    source_asset_id: UUID = Field(strict=False)


class SlidePictureDirection(BaseModel):
    style: str
    slides: list[SlidePicture]


_EXPLICIT_IMAGE = re.compile(
    r"\b(?:(?:generate|create)\s|make\s+(?!(?:the|these|them|my|our|existing)\b))"
    r".{0,100}\b(?:images?|pictures?)\b"
)
_IMAGE_NEGATION = re.compile(r"\b(?:not|never|don t|dont|no)\b")
_ALTERNATIVE_SLIDES = re.compile(r"\b\d{1,2} or (?:slides? )?\d{1,2}\b")
_NAMED_SLIDES = re.compile(r"\bslides? (\d{1,2}(?:(?: and)? (?:slides? )?\d{1,2})*)\b")


def requests_picture_direction(utterance: str) -> bool:
    return bool(_EXPLICIT_IMAGE.search(" ".join(loose_words(utterance))))


def parse_picture_direction(
    raw: object, utterance: str, snapshot: dict
) -> ProposedSlidePictureDirection | None:
    """A suggestion must quote the user and target only the slides they named."""
    if snapshot.get("surface") != "slide_post" or snapshot.get("picture_direction_version") != 1:
        return None
    try:
        direction = ProposedSlidePictureDirection.model_validate(raw)
    except ValidationError:
        return None
    words = " ".join(loose_words(direction.request_quote))
    whole = " ".join(loose_words(utterance))
    if (
        not words
        or f" {words} " not in f" {whole} "
        or not requests_picture_direction(direction.request_quote)
        or _IMAGE_NEGATION.search(whole)
        or _ALTERNATIVE_SLIDES.search(words)
    ):
        return None
    named = {int(n) for match in _NAMED_SLIDES.findall(words) for n in re.findall(r"\d+", match)}
    slots = snapshot.get("slots", [])
    if not isinstance(slots, list) or not all(isinstance(slot, dict) for slot in slots):
        return None
    if not named or len(named) > 4 or not all(1 <= index <= len(slots) for index in named):
        return None
    proposed = [row.slide_id for row in direction.slides]
    if len(set(proposed)) != len(proposed) or set(proposed) != {
        slots[index - 1].get("media_id") for index in named
    }:
        return None
    return direction
