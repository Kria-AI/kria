"""Looks at a finished picture change before a creator sees it, and says when to make it once more.
The failure list is rows C1 to C10 of docs/pipelines/visual-asks.md.

The worker calls `look` before a take is ready, so its note (``request_metadata["look"]``) is there
in the same commit. `visual_asks.remake` makes the second one.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from PIL import Image, ImageDraw, ImageFont

from app.agents._openai_vision import MAX_IMAGE_BYTES
from app.agents._runtime import RunContext
from app.agents.transition_ideas import InvalidReply
from app.agents.visual_check import (
    MAX_OUTPUT_TOKENS,
    PROMPT_VERSION,
    RESPONSE_SCHEMA,
    VisualCheckInput,
    VisualCheckOutput,
    parse_reply,
    render_check_prompt,
)
from app.config import settings
from app.models import GeneratedMediaOperation
from app.pipeline import boundary_pictures
from app.services.bounded_media_review import MediaReviewRequest, invoke_bounded_media_review
from app.services.clip_inputs import ClipInput, load_clip

log = structlog.get_logger(__name__)

FACTS = "visual_ask"  # on the paid operation: what it was made for
FIELD = "look"
# In front of the words when the video model gets the preview too (`visual_previews.py`). The check
# does not see that picture (row W11).
FOLLOWS = "Change Video 1 so that it looks like Image 1: "
# How much later the shot starts in the footage of a take than in the take itself (row J7).
SENT_TRIM = "sent_trim_s"
# Looking is paid from the budget of the ideas (`transition_ideas.FEATURE`).
_FEATURE = "transition_ideas"
_MAX_CALL_USD = 0.20
_TIMEOUT_S = 40.0
# The first, middle and last part of what the video shows.
_MOMENTS = (0.05, 0.5, 0.95)
_SHORT_SIDE, _STRIP, _GUTTER = 432, 44, 16
# A lost message is sent again after the first, and nobody waits for a second clip after the last.
_ASK_AGAIN_AFTER, _GIVE_UP_AFTER = timedelta(minutes=2), timedelta(minutes=10)


def look(operation: GeneratedMediaOperation, copy: Path) -> dict[str, Any]:
    """The note to keep on a picture change, none for any other clip. The clip is paid for, so a
    look that fails says `unverified` and never fails the take."""
    facts = operation.request_metadata.get(FACTS)
    if not facts or not settings.visual_checks_enabled:
        return {}
    try:
        found = _look(operation, facts, copy)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "visual_check.failed", operation_id=str(operation.id), error_class=type(exc).__name__
        )
        found = None
    note: dict[str, Any] = {"verdict": "unverified", "faults": [], "version": PROMPT_VERSION}
    if found is not None:
        note |= {"verdict": "bad" if found.faults else "good", "faults": found.faults}
        note |= {"seen": found.seen}
    if note["verdict"] == "bad":
        # Only the first one is made again. ``at``: when the wait for the second began.
        first = "remake_of" not in facts
        note |= {"again": found.again, "remake": "due" if first else "done"}
        note |= {"at": datetime.now(UTC).isoformat()}
    log.info(
        "visual_check.looked",
        operation_id=str(operation.id),
        verdict=note["verdict"],
        faults=note["faults"],
    )
    return {FIELD: note}


def _look(
    operation: GeneratedMediaOperation, facts: dict[str, Any], copy: Path
) -> VisualCheckOutput | None:
    metadata = operation.request_metadata
    moments = [facts["trim_s"] + facts["covers_s"] * part for part in _MOMENTS]
    sent = [now + facts.get(SENT_TRIM, 0.0) for now in moments]  # row J7
    before = None
    if source := metadata.get("source"):
        piece = copy.with_name("before.mp4")
        piece.write_bytes(load_clip(operation.user_id, operation.plan_item_id, ClipInput(**source)))
        before = boundary_pictures.read_frames(piece, sent)
    after = boundary_pictures.read_frames(copy, moments)
    sheets = [
        _sheet([("AFTER", new)] if before is None else [("BEFORE", before[n]), ("AFTER", new)])
        for n, new in enumerate(after)
    ]
    asked = VisualCheckInput(
        kind="new_clip" if before is None else "change_clip",
        request=str(facts.get("request") or "")[:400],
        prompt=metadata["payload"]["prompt"].removeprefix(FOLLOWS),
        seconds=facts["covers_s"],
    )
    result = invoke_bounded_media_review(
        MediaReviewRequest(
            prompt=render_check_prompt(asked),
            frames=tuple(jpeg for jpeg, _ in sheets),
            frame_dims=tuple(size for _, size in sheets),
            response_schema=RESPONSE_SCHEMA,
            idempotency_key=f"visual_check:{operation.id}",
            run_context=RunContext(
                creator_id=str(operation.user_id), plan_item_id=str(operation.plan_item_id)
            ),
            max_usd=_MAX_CALL_USD,
            prompt_version=PROMPT_VERSION,
            timeout_s=_TIMEOUT_S,
            feature=_FEATURE,
            capability=_FEATURE,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
    )
    if result.status != "ok" or result.raw_text is None:
        log.warning("visual_check.not_looked", status=result.status, detail=result.detail)
        return None
    try:
        return parse_reply(result.raw_text, asked)
    except InvalidReply as exc:
        log.warning("visual_check.reply_refused", reason=str(exc))
        return None


def _sheet(tiles: list[tuple[str, Any]]) -> tuple[bytes, tuple[int, int]]:
    """The same moment before and after, side by side, or one above the other when they are wide."""
    pictures = []
    for _, frame in tiles:
        picture = Image.fromarray(frame)
        scale = _SHORT_SIDE / min(picture.size)
        size = (round(picture.width * scale), round(picture.height * scale))
        pictures.append(picture.resize(size, Image.LANCZOS))
    width, height = pictures[-1].size
    step = (width + _GUTTER, 0) if height > width else (0, height + _STRIP)
    last = len(tiles) - 1
    sheet = Image.new("RGB", (width + last * step[0], height + _STRIP + last * step[1]), "white")
    draw, font = ImageDraw.Draw(sheet), ImageFont.load_default(size=32)
    for n, ((name, _), picture) in enumerate(zip(tiles, pictures, strict=True)):
        left, top = n * step[0], n * step[1]
        draw.text((left + 8, top + 2), name, fill="black", font=font)
        sheet.paste(picture.resize((width, height)), (left, top + _STRIP))
    for quality in (82, 70, 58, 46, 30):
        out = io.BytesIO()
        sheet.save(out, format="JPEG", quality=quality)
        if out.tell() <= MAX_IMAGE_BYTES:
            break
    return out.getvalue(), sheet.size


# ── What the note says ──────────────────────────────────────────────────────────


def _note(take: GeneratedMediaOperation) -> dict[str, Any]:
    return take.request_metadata.get(FIELD) or {}


def faults(take: GeneratedMediaOperation) -> int:
    """How many the look found. 0 when nobody could look: the creator then judges it herself."""
    return len(_note(take).get("faults") or ())


def of_parts(takes: list[GeneratedMediaOperation]) -> dict[str, Any]:
    """The note of a clip that was joined from ``takes``, each of which was looked at."""
    notes = [note for take in takes if (note := _note(take))]
    if not notes:
        return {}
    found = [fault for note in notes for fault in note.get("faults") or ()]
    verdicts = {note["verdict"] for note in notes}
    verdict = next((v for v in ("bad", "unverified") if v in verdicts), "good")
    return {FIELD: {"verdict": verdict, "faults": found, "version": PROMPT_VERSION}}


def again(take: GeneratedMediaOperation) -> str | None:
    return _note(take).get("again") or None


def _waited(take: GeneratedMediaOperation) -> timedelta:
    return datetime.now(UTC) - datetime.fromisoformat(_note(take)["at"])


def remake_is_due(take: GeneratedMediaOperation) -> bool:
    return _note(take).get("remake") == "due" and _waited(take) < _GIVE_UP_AFTER


def message_was_lost(take: GeneratedMediaOperation) -> bool:
    return remake_is_due(take) and _waited(take) > _ASK_AGAIN_AFTER


def give_up(take: GeneratedMediaOperation) -> None:
    """There is no second one, so the creator gets to see this one."""
    note = {**_note(take), "remake": "refused"}
    take.request_metadata = {**take.request_metadata, FIELD: note}


def enqueue_remake(take: GeneratedMediaOperation) -> None:
    from app.tasks.fal_video_jobs import remake_visual_ask  # noqa: PLC0415

    try:
        remake_visual_ask.apply_async(args=[str(take.id)])
    except Exception:  # noqa: BLE001 - reading the ask sends it again (row C5)
        log.warning("visual_check.dispatch_failed", operation_id=str(take.id))
