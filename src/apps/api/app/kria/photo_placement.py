from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from app.text_fold import loose_text

if TYPE_CHECKING:
    from app.agents._schemas.creator_agent import ResolvedCreatorManifest
    from app.kria.brief import BriefRequirement, BriefUpdate, CreativeBrief

PhotoPlacement = Literal["overlay", "sequence"]
PHOTO_PLACEMENT_FACT = "photo_placement"

_PHOTOS = r"(?:photos|pictures|images|stills|fotograflar\w*|resimler\w*)"
_VIDEOS = r"(?:videos?|clips?|footage|videolar\w*|klipler\w*)"
_OVERLAY = re.compile(
    rf"\b{_PHOTOS}\b\s+(?:(?:should|must)\s+)?(?:go\s+|appear\s+|be\s+)?"
    rf"(?:on top of|over|overlaid on|as overlays over)\s+(?:(?:the|my)\s+)?{_VIDEOS}\b"
    rf"|\b(?:overlay|superimpose)\s+(?:(?:the|my|all)\s+)*{_PHOTOS}\s+"
    rf"(?:on|over)\s+(?:(?:the|my)\s+)?{_VIDEOS}\b"
    rf"|\b{_PHOTOS}\s+{_VIDEOS}\s+(?:ustune|uzerine)\b"
)
_SEQUENCE = re.compile(
    rf"\b{_PHOTOS}\b\s+(?:(?:should|must)\s+)?(?:go\s+|appear\s+|be\s+)?"
    rf"(?:in\s+)?between\s+(?:(?:the|my)\s+)?{_VIDEOS}\b"
    rf"|\b{_PHOTOS}\s+{_VIDEOS}\s+(?:arasina|aralarina)\b"
)
_NEGATED = re.compile(r"\b(?:not|never|don't|do not|dont|no longer)\b[^,.!?;]*$")
_NEGATED_TR = re.compile(r"\b(?:koyma|ekleme|gosterme|olmasin)\b")
_QUOTED = re.compile(r"""[“"][^”"]*[”"]|(?<!\w)'[^']+'(?!\w)""")
_EXPLICIT_REBUILD = re.compile(
    r"\b(?:redo|remake|recreate|rebuild|regenerate)\s+(?:the\s+|my\s+)?"
    r"(?:whole\s+|entire\s+)?(?:video|edit|montage)\b"
    r"|\b(?:start|make)(?:\s+it)?\s+(?:over|from scratch)\b"
    r"|\b(?:bastan|sifirdan)\s+(?:yap|olustur|hazirla)\w*"
)


def recognize_photo_placement(text: str | None) -> PhotoPlacement | None:
    """Recognize a global photo placement instruction, not a named asset or timed card."""
    folded = loose_text(_QUOTED.sub("", text or ""))
    positives: list[tuple[int, PhotoPlacement]] = []
    for pattern, mode in ((_OVERLAY, "overlay"), (_SEQUENCE, "sequence")):
        for match in pattern.finditer(folded):
            before = folded[max(0, match.start() - 35) : match.start()]
            after = re.split(r"[,.;!?]", folded[match.end() :], maxsplit=1)[0]
            if (
                not _NEGATED.search(before)
                and not _NEGATED_TR.match(after.strip())
                and not re.search(r"\b(?:some|a few|certain|bazi)\s+$", before)
            ):
                positives.append((match.start(), mode))
    return max(positives)[1] if positives else None


def scoped_photo_placement(text: str | None) -> bool:
    return bool(
        recognize_photo_placement(text) and not _EXPLICIT_REBUILD.search(loose_text(text or ""))
    )


def requirement_photo_placement(
    requirement: BriefRequirement | BriefUpdate,
) -> PhotoPlacement | None:
    if requirement.kind != "style" or requirement.scope != "global":
        return None
    value = requirement.facts.get(PHOTO_PLACEMENT_FACT)
    return value if value in ("overlay", "sequence") else None


def photo_placement_of(brief: CreativeBrief | None) -> PhotoPlacement | None:
    if brief is None:
        return None
    for requirement in reversed(brief.live()):
        placement = requirement_photo_placement(requirement)
        if placement is not None:
            return placement
    return None


def bind_photo_placement_updates(
    updates: list[BriefUpdate], creator_text: str | None
) -> list[BriefUpdate]:
    """Recover explicit placement when the model repeats it but omits the typed fact."""
    placement = recognize_photo_placement(creator_text)
    if placement is None:
        return updates
    from app.kria.brief import _MAX_DESCRIPTION_CHARS, BriefUpdate

    for index, update in enumerate(updates):
        if update.operation == "remove":
            continue
        if PHOTO_PLACEMENT_FACT in update.facts or (
            update.kind == "style"
            and update.scope == "global"
            and recognize_photo_placement(update.description) is not None
        ):
            updates[index] = update.model_copy(
                update={"facts": {**update.facts, PHOTO_PLACEMENT_FACT: placement}}
            )
            return updates
    return [
        *updates,
        BriefUpdate(
            kind="style",
            scope="global",
            description=(creator_text or "")[:_MAX_DESCRIPTION_CHARS],
            facts={PHOTO_PLACEMENT_FACT: placement},
        ),
    ]


@dataclass(frozen=True)
class PhotoPlacementEvidence:
    expected: frozenset[str]
    overlay_ids: frozenset[str] = frozenset()
    sequence_ids: frozenset[str] = frozenset()
    overlay_available: bool = True
    unavailable_reason: str | None = None
    draft: bool = False


def draft_photo_placement(
    strategy: Mapping[str, Any], manifest: ResolvedCreatorManifest
) -> PhotoPlacementEvidence | None:
    from app.agents._schemas.edit_format import GUIDED_EDIT_FORMATS

    if (strategy.get("edit_format") or manifest.edit_format) not in GUIDED_EDIT_FORMATS:
        return None
    selected = (
        frozenset(str(value) for value in strategy.get("selected_media_ids") or [])
        if strategy.get("media_scope") == "selected"
        else None
    )
    media = [m for m in manifest.media if selected is None or m.media_id in selected]
    expected = frozenset(m.media_id for m in media if m.kind == "image")
    base_video = any(m.kind == "video" and not m.media_id.startswith("asset-") for m in media)
    capability = manifest.capabilities.get("timed_cards")
    return PhotoPlacementEvidence(
        expected=expected,
        overlay_available=bool(
            capability
            and capability.available
            and base_video
            and not manifest.has_voiceover
            and strategy.get("audio_strategy") != "voiceover"
            and strategy.get("render_program") != "native"
        ),
        draft=True,
    )


def _ids(rows: object) -> frozenset[str]:
    if not isinstance(rows, list):
        return frozenset()
    return frozenset(str(row).removeprefix("asset-") for row in rows if isinstance(row, str))


def planned_photo_placement(record: Mapping[str, Any]) -> PhotoPlacementEvidence | None:
    if record.get("photo_placement") not in ("overlay", "sequence"):
        return None
    expected = _ids(record.get("photo_placement_photo_ids"))
    return PhotoPlacementEvidence(
        expected=expected,
        overlay_ids=_ids(record.get("photo_overlay_ids")),
        sequence_ids=expected & _ids(record.get("clip_ids")),
        overlay_available=not bool(record.get("photo_placement_unavailable")),
        unavailable_reason=record.get("photo_placement_unavailable"),
    )


def _window(row: Mapping[str, Any], start_key: str, end_key: str) -> tuple[float, float] | None:
    start, end = row.get(start_key), row.get(end_key)
    if not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        for v in (start, end)
    ):
        return None
    return (float(start), float(end)) if 0 <= start < end else None


def _covered(span: tuple[float, float], windows: list[tuple[float, float]]) -> bool:
    start, end = span
    cursor = start
    for left, right in sorted(windows):
        if right <= cursor:
            continue
        if left > cursor + 1e-3:
            break
        cursor = right
        if cursor >= end - 1e-3:
            return True
    return False


def rendered_photo_placement(
    record: Mapping[str, Any], variant: Mapping[str, Any]
) -> PhotoPlacementEvidence | None:
    planned = planned_photo_placement(record)
    if planned is None:
        return None
    primary = [row for row in variant.get("story_timeline") or [] if isinstance(row, Mapping)]
    windows = [
        window
        for row in primary
        if row.get("kind") == "video" and (window := _window(row, "output_start_s", "output_end_s"))
    ]
    sequence = frozenset(
        str(row["media_id"]).removeprefix("asset-")
        for row in primary
        if row.get("kind") == "image" and row.get("media_id")
    )
    cards = variant.get("phone_timed_cards") or []
    overlays = frozenset(
        str(row["media_id"]).removeprefix("asset-")
        for row in cards
        if isinstance(row, Mapping)
        and row.get("media_id")
        and row.get("kind") == "image"
        and row.get("display_mode", "pip") == "pip"
        and isinstance(row.get("scale"), (int, float))
        and 0 < row["scale"] < 1
        and (span := _window(row, "start_s", "end_s"))
        and _covered(span, windows)
    )
    return PhotoPlacementEvidence(
        expected=planned.expected,
        overlay_ids=overlays,
        sequence_ids=sequence,
    )


PHOTO_DEFAULT_HOLD_FRAMES = 36
PHOTO_MIN_HOLD_FRAMES = 9
PHOTO_FPS = 30


def photo_overlay_hold_of(brief: CreativeBrief | None) -> float | None:
    if brief is None:
        return None
    for req in reversed(brief.live()):
        value = req.facts.get("photo_overlay_hold_s")
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
        ):
            return float(value)
    return None


def schedule_photo_windows(
    requests: Sequence[tuple[str, float | None]],
    *,
    video_windows: Iterable[tuple[float, float]],
    occupied: Iterable[tuple[float, float]] = (),
) -> dict[str, tuple[float, float]]:
    """Allocate whole frame intervals over video, excluding other cards."""
    free: list[tuple[int, int]] = []
    for start, end in sorted(video_windows):
        left = math.ceil(start * PHOTO_FPS - 1e-6)
        right = math.floor(end * PHOTO_FPS + 1e-6)
        if left >= right:
            continue
        if free and left <= free[-1][1]:
            free[-1] = (free[-1][0], max(free[-1][1], right))
        else:
            free.append((left, right))
    for start, end in occupied:
        left = math.floor(start * PHOTO_FPS + 1e-6)
        right = math.ceil(end * PHOTO_FPS - 1e-6)
        remaining = []
        for a, b in free:
            if right <= a or left >= b:
                remaining.append((a, b))
            else:
                if a < left:
                    remaining.append((a, left))
                if right < b:
                    remaining.append((right, b))
        free = remaining
    fixed = [
        (media_id, max(1, round(seconds * PHOTO_FPS)) if seconds is not None else None)
        for media_id, seconds in requests
    ]
    for default in range(PHOTO_DEFAULT_HOLD_FRAMES, PHOTO_MIN_HOLD_FRAMES - 1, -1):
        index = 0
        cursor = free[0][0] if free else 0
        result = {}
        for media_id, count in fixed:
            frames = count if count is not None else default
            while index < len(free) and cursor + frames > free[index][1]:
                index += 1
                if index < len(free):
                    cursor = free[index][0]
            if index == len(free):
                break
            result[media_id] = (cursor / PHOTO_FPS, (cursor + frames) / PHOTO_FPS)
            cursor += frames
        if len(result) == len(fixed):
            return result
    raise ValueError("There isn't enough uninterrupted video to show every requested photo.")
