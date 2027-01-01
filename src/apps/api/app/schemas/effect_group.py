"""The saved record of one generated moment (KRI-1817, docs/pipelines/video-groups.md).

The layers themselves are rows of the editor's own lanes. The record names them, and holds only what
no lane can: the takes, where an effect on a cut sits, the other languages, the footage it was made
from. It never holds a URL or a storage path.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = 1
# A server from before the loop, or from before changes of footage, keeps a record of a version it
# does not know and never edits it.
LOOP_VERSION = 2
FOOTAGE_VERSION = 3
MAX_GROUPS = 200
MAX_TAKES = 40
MAX_SECONDS = 86_400

Id = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^\S+$")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Seconds = Annotated[float, Field(ge=0, le=MAX_SECONDS)]
Share = Annotated[float, Field(ge=0, le=1)]
Amount = Annotated[float, Field(ge=-1, le=1)]
Locale = Annotated[str, Field(pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")]

_ADDRESS_KEY = re.compile(r"(^|_)(url|uri|path)$")
_ADDRESS = re.compile(r"://|^/?(users|dev-user)/")


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Cover(_Part):
    """Plays over the video. The picture's row says when."""

    type: Literal["cover"]
    start_s: Seconds | None = None
    end_s: Seconds | None = None


class Segment(_Part):
    """A part of the video of its own. The picture's row says when."""

    type: Literal["segment"]
    start_s: Seconds | None = None
    end_s: Seconds | None = None


class Cut(_Part):
    """Replaces the picture around a cut and leaves the video's length alone. The cut says when, so
    no second is stored. ``balance`` is the share of the effect that plays before the cut."""

    type: Literal["cut"]
    left_slot_id: Id
    right_slot_id: Id
    duration_s: Annotated[float, Field(gt=0, le=60)]
    balance: Share = 0.5
    bypassed: bool = False


class Loop(_Part):
    """Replaces the end of the last clip, on to the first frame of the video, which is the next
    picture when it plays again (KRI-1831). ``sound`` is the music at both ends, apart from the
    picture."""

    type: Literal["loop"]
    left_slot_id: Id
    right_slot_id: Id
    duration_s: Annotated[float, Field(gt=0, le=60)]
    bypassed: bool = False
    sound: Literal["as_is", "fade"] = "as_is"


class Footage(_Part):
    """Replaces the picture of her footage ``media_id`` from ``start_s`` to ``end_s``, in that
    file's own seconds, wherever the video plays them. ``trim_s`` is the second of the take that
    shows ``start_s``."""

    type: Literal["footage"]
    media_id: Id
    start_s: Seconds
    end_s: Seconds
    trim_s: Seconds = 0.0
    canvas: Literal["portrait", "landscape"]
    bypassed: bool = False

    @model_validator(mode="after")
    def _has_a_length(self) -> Footage:
        if self.end_s <= self.start_s:
            raise ValueError("a change of footage has a length")
        return self


class RowRef(_Part):
    lane: Literal[
        "media_overlays",
        "visual_blocks",
        "phone_timed_cards",
        "timeline_slots",
        "text_elements",
        "motion_scenes",
        "drawings",
        "sound_effects",
        "camera_effects",
    ]
    row_id: Annotated[str, Field(min_length=1, max_length=200)]


class CaptionRef(_Part):
    """Captions by time: a caption row has no id that survives every edit."""

    lane: Literal["caption_cues"]
    start_s: Seconds
    end_s: Seconds


class Framing(_Part):
    zoom: Annotated[float, Field(ge=1, le=10)]
    center_x: Share
    center_y: Share


class Grade(_Part):
    brightness: Amount = 0.0
    contrast: Amount = 0.0
    saturation: Amount = 0.0
    warmth: Amount = 0.0


class TextVariant(_Part):
    """The wording in one language, and the size it needs when that differs from the row's."""

    text: Annotated[str, Field(max_length=2_000)]
    size_px: Annotated[float, Field(gt=0, le=1_000)] | None = None
    max_width_frac: Annotated[float, Field(gt=0, le=1)] | None = None


class Child(_Part):
    id: Id
    role: Literal[
        "picture", "image", "title", "subtitle", "decoration", "path", "caption", "cue", "grade"
    ]
    ref: Annotated[RowRef | CaptionRef, Field(discriminator="lane")] | None = None
    framing: dict[Literal["portrait", "landscape"], Framing] | None = None
    grade: Grade | None = None
    texts: Annotated[dict[Locale, TextVariant], Field(max_length=8)] | None = None
    held: Annotated[dict[str, Any], Field(max_length=60)] | None = None

    @model_validator(mode="after")
    def _one_home(self) -> Child:
        if (self.role == "grade") != (self.grade is not None):
            raise ValueError("a grade child, and only that, holds a grade")
        if (self.ref is None) != (self.role == "grade") and self.role != "picture":
            raise ValueError("a layer names its row")
        if self.role != "picture" and self.framing is not None:
            raise ValueError("only the picture is framed")
        if self.held is not None and not (
            self.role == "picture" or (self.ref is not None and self.ref.lane == "text_elements")
        ):
            raise ValueError("only the picture and a line of text are set aside")
        if self.held is not None and any(_addresses(self.held)):
            raise ValueError("a held row has no link or path")
        return self


class Source(_Part):
    """Footage the moment stands on, in that file's own seconds. One frame starts where it ends."""

    role: Literal["start_frame", "end_frame", "replaced", "speech"]
    media_id: Id
    start_s: Seconds
    end_s: Seconds
    sha256: Sha256 | None = None
    framing: Framing | None = None


class Original(_Part):
    """The provider's own file."""

    sha256: Sha256
    duration_s: Seconds | None = None
    fps: Annotated[float, Field(gt=0, le=1_000)] | None = None
    width: Annotated[int, Field(gt=0)] | None = None
    height: Annotated[int, Field(gt=0)] | None = None


class Take(_Part):
    """The receipt of one paid clip, written by the server from its operation."""

    id: Id
    state: Literal["accepted", "rejected"]
    asset_id: Id
    sha256: Sha256
    duration_s: Seconds
    original: Original | None = None
    provider: Literal["fal"]
    model: Annotated[str, Field(max_length=200)]
    prompt_version: Annotated[str, Field(max_length=200)] | None = None
    input_sha256: Annotated[list[Sha256], Field(max_length=8)] = Field(default_factory=list)
    approved_digest: Annotated[str, Field(max_length=200)] | None = None
    parent_revision: Annotated[int, Field(ge=0)] | None = None


class EffectGroup(_Part):
    id: Id
    version: Literal[1, 2, 3]
    kind: Literal["speech_overlay", "illustrated_title", "cut_effect", "loop", "footage_change"]
    placement: Annotated[Cover | Segment | Cut | Loop | Footage, Field(discriminator="type")]
    locale: Locale | None = None
    children: Annotated[list[Child], Field(min_length=1, max_length=24)]
    sources: Annotated[list[Source], Field(max_length=8)] = Field(default_factory=list)
    active_take_id: Id | None = None
    takes: Annotated[list[Take], Field(max_length=MAX_TAKES)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _hangs_together(self) -> EffectGroup:
        for rows in (self.children, self.takes):
            if len({row.id for row in rows}) != len(rows):
                raise ValueError("ids repeat")
        pictures = [child for child in self.children if child.role == "picture"]
        if len(pictures) != 1:
            raise ValueError("a group has one picture")
        loops = isinstance(self.placement, Loop)
        if loops != (self.kind == "loop") or loops != (self.version == LOOP_VERSION):
            raise ValueError("a loop, and only that, joins the end to the start")
        if isinstance(self.placement, Cut) != (self.kind == "cut_effect"):
            raise ValueError("a cut effect, and only that, sits on a cut")
        on_footage = isinstance(self.placement, Footage)
        if on_footage != (self.kind == "footage_change") or on_footage != (
            self.version == FOOTAGE_VERSION
        ):
            raise ValueError("a change of footage, and only that, sits on footage")
        if (pictures[0].ref is None) != isinstance(self.placement, Cut | Loop | Footage):
            raise ValueError("the picture is a row, or the take itself on a cut or on footage")
        accepted = {take.id for take in self.takes if take.state == "accepted"}
        if self.active_take_id is not None and self.active_take_id not in accepted:
            raise ValueError("the active take is an accepted one")
        return self


def _addresses(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            if _ADDRESS_KEY.search(str(key)):
                yield str(key)
            yield from _addresses(child)
    elif isinstance(value, list):
        for child in value:
            yield from _addresses(child)
    elif isinstance(value, str) and _ADDRESS.search(value):
        yield value


def without_addresses(row: dict[str, Any]) -> dict[str, Any]:
    """An editor row without where its file is."""
    return {key: value for key, value in row.items() if not any(_addresses({key: value}))}
