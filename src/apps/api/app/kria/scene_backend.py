"""The two things a scene set cannot do itself: find ideas, and make (and place) one scene.

`scene_set.py` owns the thread event, the phases and every idempotency rule. It reaches the rest of
the product only through this seam, so the idea proposer (KRI-1708), the scene designer (KRI-1707)
and the scene asset kind with its render task (KRI-1706) plug in without the set knowing them.

Until a backend is registered every scene route is a 404 and the capability is false: a flag
turned on by mistake cannot show a card that has nothing behind it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

from app.services.scene_ideas import SceneIdeas

MadeState = Literal["ready", "making", "failed", "unknown"]


class ScenesNotOffered(Exception):
    """``propose_ideas`` for an item that cannot take a scene (not a phone Talking edit, or no
    full-screen video card for the account). A refusal, not a failure: the server open writes
    nothing and says so, the open route answers like any proposer failure."""


@dataclass(frozen=True)
class SceneSpec:
    """What to make. ``own`` rows are the creator's own prompt: no passage, so no times.

    ``prompt_by_creator`` is false while the prompt is still the idea's line as Kria wrote it:
    the designer then grounds figures in her quoted words only, never in that line."""

    title: str
    prompt: str
    mode: Literal["cover", "segment"]
    quote: str
    start_s: float | None
    length_s: float | None
    own: bool
    prompt_by_creator: bool


@dataclass(frozen=True)
class SceneMade:
    """One attempt's outcome. ``making`` is an operation still in flight: the phone repeats the
    make route to poll it. ``failed`` released its reservation (safe to retry); ``unknown`` may
    have been paid and is never made again. ``placement_id`` names the reversible draft change
    that ``undo_scene`` takes back. ``start_s``/``length_s`` is where the scene plays on the take
    clock once the maker chose it (an own row has no window until then); the set keeps it, so
    every later poll places the scene over the passage it was designed for."""

    state: MadeState
    operation_id: uuid.UUID | None = None
    placement_id: str | None = None
    failure_code: str | None = None
    start_s: float | None = None
    length_s: float | None = None


class SceneBackend(Protocol):
    def propose_ideas(self, *, owner_id: uuid.UUID, item_id: uuid.UUID, request: str) -> SceneIdeas:
        """Text only, nothing rendered. Sync and slow: called off the event loop. May raise;
        ``ScenesNotOffered`` when the item cannot take a scene."""
        ...

    def make_scene(
        self, *, owner_id: uuid.UUID, item_id: uuid.UUID, spec: SceneSpec, event_id: uuid.UUID
    ) -> SceneMade:
        """Make one scene and place it as a reversible draft. Sync and slow. ``event_id`` is
        derived from (set, scene, attempt): a repeat finds the first operation instead of paying
        again. Never raises: a refusal is a ``failed`` result."""
        ...

    def undo_scene(self, *, owner_id: uuid.UUID, item_id: uuid.UUID, placement_id: str) -> None:
        """Take the placed scene back out of the draft. Idempotent. Raises when it cannot."""
        ...


_backend: SceneBackend | None = None


def register_backend(backend: SceneBackend | None) -> None:
    global _backend
    _backend = backend


def backend() -> SceneBackend | None:
    return _backend
