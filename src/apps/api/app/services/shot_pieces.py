"""A shot of any length, in parts a video model can make.

One request is kept short, so that it costs little when it is lost and its result fits the database.
A longer shot is made in parts side by side, and the finished parts are dissolved into each other
and joined into one clip (`generated_clip.join_clips`), so everything else sees one clip for one
ask. Rows N1 to N9 of docs/pipelines/visual-asks.md.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

import structlog

from app.models import GeneratedMediaOperation
from app.services.editor_limits import MOTION_FPS
from app.services.visual_checks import FACTS

log = structlog.get_logger(__name__)

FPS = MOTION_FPS
LONGEST_S = 15
SHORTEST_S = 2
FADE_FRAMES = 12  # two neighbours share these, and the one turns into the other


@dataclass(frozen=True)
class Piece:
    """``frames`` of the shot from ``start`` on, and the whole seconds that are bought for them."""

    start: int
    frames: int
    seconds: int

    @property
    def start_s(self) -> float:
        return self.start / FPS

    @property
    def covers_s(self) -> float:
        return self.frames / FPS

    def as_json(self) -> list[int]:
        return [self.start, self.frames, self.seconds]


def pieces(
    length_s: float,
    cuts: Iterable[float] = (),
    *,
    longest_s: int = LONGEST_S,
    shortest_s: int = SHORTEST_S,
) -> list[Piece]:
    """The parts of a shot, in order. Neighbours overlap by ``FADE_FRAMES``. ``cuts``: seconds into
    the shot where a seam is welcome, such as a pause between two words; the last one a part can
    reach is used, and without one the parts are about as long as each other."""
    total = math.floor(length_s * FPS + 1e-6)
    most, least = longest_s * FPS, shortest_s * FPS + FADE_FRAMES
    welcome = sorted(round(cut * FPS) for cut in cuts)
    found, start = [], 0
    while total - start > most:
        left = total - start
        reach = range(start + least, min(start + most - FADE_FRAMES, total - least) + 1)
        seam = next((cut for cut in reversed(welcome) if cut in reach), None)
        if seam is None:
            count = math.ceil((left - FADE_FRAMES) / (most - FADE_FRAMES))
            share = (left - FADE_FRAMES) / count + FADE_FRAMES
            frames = min(most, math.ceil(share / FPS) * FPS)  # only whole seconds are sold
        else:
            frames = seam - start + FADE_FRAMES
        found.append((start, frames))
        start += frames - FADE_FRAMES
    found.append((start, total - start))
    return [Piece(at, n, max(shortest_s, math.ceil(n / FPS - 1e-6))) for at, n in found]


def piece_of(operation: GeneratedMediaOperation) -> list[int] | None:
    """Which part of its shot a paid take is. None for a whole one."""
    return (operation.request_metadata.get(FACTS) or {}).get("piece")


def settled(operation: GeneratedMediaOperation) -> None:
    """A part will not change any more, so its shot may be ready to be joined."""
    facts = operation.request_metadata[FACTS]
    enqueue_join(operation.user_id, operation.plan_item_id, facts["ask_id"], facts["tap"])


def enqueue_join(
    owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID | str, tap: int
) -> None:
    from app.tasks.fal_video_jobs import join_visual_ask  # noqa: PLC0415

    _send(join_visual_ask, owner_id, item_id, ask_id, tap)


def enqueue_piece(
    owner_id: uuid.UUID, item_id: uuid.UUID, ask_id: uuid.UUID | str, tap: int, number: int
) -> None:
    from app.tasks.fal_video_jobs import make_visual_ask_piece  # noqa: PLC0415

    _send(make_visual_ask_piece, owner_id, item_id, ask_id, tap, number)


def _send(task, *args) -> None:  # noqa: ANN001, ANN002
    try:
        task.apply_async(args=[str(arg) if isinstance(arg, uuid.UUID) else arg for arg in args])
    except Exception:  # noqa: BLE001 - reading the ask sends it again (row N5)
        log.warning("shot_pieces.dispatch_failed", task=task.name, ask_id=str(args[2]))
