"""The two things a scene set cannot do itself: find ideas, and make (and place) one scene.

`scene_set.py` owns the thread event, the phases and every idempotency rule. It reaches the rest of
the product only through this seam, so the idea proposer (KRI-1708), the scene designer (KRI-1707)
and the scene asset kind with its render task (KRI-1706) plug in without the set knowing them.

Until a backend is registered every scene route is a 404 and the capability is false: a flag
turned on by mistake cannot show a card that has nothing behind it.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.services.scene_ideas import SceneIdeas

MadeState = Literal["ready", "making", "failed", "unknown"]


class ScenesNotOffered(Exception):
    """``propose_ideas`` for an item that cannot take a scene (not a phone Talking edit, or no
    full-screen video card for the account). A refusal, not a failure: the server open and a
    chat ask write nothing and say so, and the open route answers 502. Any other proposer
    failure still opens a set with no ideas on the open route and on a chat ask."""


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
    # Generated pictures she agreed to on the card (KRI-1714); 0: none may be made.
    pictures: int = 0
    # KRI-1731: an own row's ``start_s``/``length_s`` were booked for this attempt by the set
    # (``choose_window``, under its lock, before the design): the make designs and places there.
    window_booked: bool = False
    requested_s: float | None = None
    # (name, kind) of a real person or place the idea shows as a photo (``scene_photos``).
    photo: tuple[str, str] | None = None


@dataclass(frozen=True)
class SceneMade:
    """One attempt's outcome. ``making`` is an operation still in flight: the phone repeats the
    make route to poll it. ``failed`` released its reservation (safe to retry); ``unknown`` may
    have been paid and is never made again. ``placement_id`` names the reversible draft change
    that ``undo_scene`` takes back. ``start_s``/``length_s`` is where the scene plays on the set's
    clock (the video's speech clock, KRI-1773; the clip's own seconds before the first video)
    once the maker chose it (an own row has no window until then); the set keeps it, so
    every later poll places the scene over the passage it was designed for. ``pictures_made``
    and ``pictures_note`` say how many generated pictures the scene draws and, when one it asked
    for is missing, why (KRI-1714). ``frames`` and ``frames_codes`` say what the frame check did
    (KRI-1732). ``waits_for_video`` (with ``making``): the scene is made and the thread has no
    video to place it on yet; polling cannot move it on, the first render or the render-ready
    open does (KRI-1716)."""

    state: MadeState
    operation_id: uuid.UUID | None = None
    placement_id: str | None = None
    failure_code: str | None = None
    start_s: float | None = None
    length_s: float | None = None
    pictures_made: int = 0
    pictures_note: str | None = None
    # KRI-1732: what the frame check did to the scene that is shown (``pass``, ``remade``,
    # ``fallback``, ``unchecked``), and the codes behind it; None for a scene made without one.
    frames: str | None = None
    frames_codes: tuple[str, ...] = ()
    waits_for_video: bool = False
    # KRI-1741: placed as a clip of a Montage. A card's id does not say it: a Talking cover made
    # before its video is ``scene-<id>`` too.
    clip: bool = False
    previous_length_s: float | None = None
    # KRI-1870: where in its file the earlier scene started when a change replaced it (the
    # card's ``clip_trim_start_s``), for its Undo; None when it was never trimmed.
    previous_trim_start_s: float | None = None


ChangeKind = Literal["prompt", "again", "words"]


@dataclass(frozen=True)
class SceneChange:
    """A new scene for a placed one (KRI-1713). ``prompt`` and ``again`` design it again for the
    words under the card's window as it is now; ``words`` renders the stored document with
    ``words`` (key, text) set, with no model. The card ``card_id`` keeps its window and shows the
    new scene once it is ready."""

    kind: ChangeKind
    card_id: str
    from_operation_id: uuid.UUID
    prompt: str
    prompt_by_creator: bool
    title: str
    words: tuple[tuple[str, str], ...] = ()
    pictures: int = 0
    previous_prompt: str = ""
    alpha_supported: bool = False


class ChangeRefused(Exception):
    """Undo of a change cannot be done: ``scene_gone`` (the card was taken out or shows
    something else) or ``placement_refused``."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class SceneBackend(Protocol):
    def propose_ideas(self, *, owner_id: uuid.UUID, item_id: uuid.UUID, request: str) -> SceneIdeas:
        """Text only, nothing rendered. Sync and slow: called off the event loop. May raise;
        ``ScenesNotOffered`` when the item cannot take a scene."""
        ...

    def preview_scene(
        self,
        *,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        prompt: str,
        event_id: uuid.UUID,
        length_s: float | None = None,
        faces: Sequence[Sequence[float]] = (),
        light: Sequence[Sequence[Sequence[int]]] = (),
        graphic: bool = False,
    ) -> SceneMade:
        """Design and render a library asset without writing a draft."""
        ...

    def make_scene(
        self, *, owner_id: uuid.UUID, item_id: uuid.UUID, spec: SceneSpec, event_id: uuid.UUID
    ) -> SceneMade:
        """Make one scene and place it as a reversible draft. Sync and slow. ``event_id`` is
        derived from (set, scene, attempt): a repeat finds the first operation instead of paying
        again. Never raises: a refusal is a ``failed`` result."""
        ...

    def choose_window(
        self,
        *,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        taken: tuple[tuple[float, float], ...],
        requested_s: float | None = None,
    ) -> tuple[float, float] | str | None:
        """Where an own prompt would play now (KRI-1731): ``(start_s, length_s)`` on the set's
        clock, the first free sentence clear of every card and of ``taken`` (the windows the
        thread's other scenes being made hold); else the failure code (``no_room``, a
        placement refusal). None when the backend places own scenes itself (a Montage clip).
        Sync, quick and model-free: the set calls it while it holds the thread lock, so it only
        reads and never takes that lock."""
        ...

    def undo_scene(self, *, owner_id: uuid.UUID, item_id: uuid.UUID, placement_id: str) -> None:
        """Take the placed scene back out of the draft. Idempotent. Raises when it cannot."""
        ...

    def scene_doc(
        self, *, owner_id: uuid.UUID, item_id: uuid.UUID, operation_id: uuid.UUID
    ) -> dict[str, Any]:
        """The checked document a made scene was rendered from. Raises ``LookupError``."""
        ...

    def change_scene(
        self, *, owner_id: uuid.UUID, item_id: uuid.UUID, change: SceneChange, event_id: uuid.UUID
    ) -> SceneMade:
        """Make the new scene and show it in the card. Polls like ``make_scene``: ``event_id``
        is derived from the change, so a repeat follows its operation. Never raises."""
        ...

    def undo_change(
        self,
        *,
        owner_id: uuid.UUID,
        item_id: uuid.UUID,
        card_id: str,
        from_operation_id: uuid.UUID,
        to_operation_id: uuid.UUID,
        restore_length_s: float | None = None,
        restore_trim_start_s: float | None = None,
    ) -> None:
        """The card shows the earlier scene again, from ``restore_trim_start_s`` into its file
        (KRI-1870) and ``restore_length_s`` long when given. Idempotent. Raises
        ``ChangeRefused``, or anything else when it cannot right now."""
        ...


_backend: SceneBackend | None = None


def register_backend(backend: SceneBackend | None) -> None:
    global _backend
    _backend = backend


def backend() -> SceneBackend | None:
    return _backend
