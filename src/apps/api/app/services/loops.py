"""The loop of a Montage: its last frames lead back to its first picture (KRI-1831).

One record of its own (`schemas.effect_group.Loop`) names the last and the first clip. Everything
about its pictures, price, versions and choice is `transitions.py`, and how it plays is
`phone_loops.resolve_loop`. An opening that already leads from the last shot to the first is
the loop, and then nothing is offered for sale. docs/pipelines/loops.md has the failure list.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import asdict, dataclass
from typing import Any, ClassVar, Literal

from sqlalchemy.orm import Session

from app.kria.recipes_v2 import EditRecipeV2
from app.pipeline.phone_cut_effects import FPS, CutBlocked, _anchor, _covered
from app.pipeline.phone_loops import loop_ends
from app.schemas.effect_group import LOOP_VERSION, MAX_GROUPS
from app.services import effect_groups, transitions
from app.services.cut_effects import CutEffectState, _Edit
from app.services.effect_groups import Group
from app.services.generated_media import owned_item
from app.services.scene_clips import SLOT_PREFIX
from app.services.transition_words import loop_words

EFFECT_IDS = ("08",)
_DURATIONS = (2.0, 1.5, 1.0, 3.0)
# How far past the last picture of the video its opening may start and still go on from it.
_NEXT_FRAMES = 3


@dataclass(frozen=True)
class LoopIdea:
    """What of the last shot to leave from, and what to travel through to the first."""

    detail: str
    motif: str
    version: ClassVar[str] = "loop/1"

    def prompt(self) -> str:
        return (
            f"Travel from the closing {self.detail} through {self.motif} and resolve into the "
            "exact first shot. Match its perspective and direction of motion. One continuous shot, "
            "no cuts, no titles."
        )

    def checked(self, language: str | None) -> LoopIdea:
        return LoopIdea(*transitions.plain_parts((self.detail, self.motif), language))


STARTERS: tuple[tuple[str, LoopIdea], ...] = (
    ("light", LoopIdea("light", "its warm glow")),
    ("water", LoopIdea("water", "rising bubbles")),
    ("fabric", LoopIdea("shirt", "its woven fabric")),
    ("sky", LoopIdea("sky", "thin drifting clouds")),
)


def the_loop(groups: list[Group]) -> Group | None:
    return next((group for group in groups if effect_groups.placed(group) == "loop"), None)


def _open(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool, lock: bool
) -> _Edit:
    owned_item(db, owner_id, item_id)
    return _Edit(db, owner_id, item_id, supported=supported, lock=lock)


def _mine(edit: _Edit) -> Group:
    if (group := the_loop(edit.groups)) is None:
        raise edit.refusal("effect_group_missing")
    return group


def _sides(edit: _Edit, plain: EditRecipeV2) -> dict[str, str]:
    if opening_closes(plain, edit.groups):
        raise edit.refusal("opening_closes_loop")
    try:
        first, last = loop_ends(plain)
    except CutBlocked as exc:
        raise edit.refusal(exc.code) from None
    return {"left_slot_id": last.id, "right_slot_id": first.id}


def opening_closes(plain: EditRecipeV2, groups: list[Group]) -> bool:
    """Whether the generated opening goes on from the video's last picture: it was made from the
    next frame of that shot, uncropped, and still ends on the shot it opens into. An opening made
    from the very last frame would show that frame twice, so it does not count."""
    try:
        first, last = loop_ends(plain)
    except CutBlocked:
        return False
    opened = first.id.startswith(SLOT_PREFIX) or _covered(plain, (), 0, 1) == "full_screen_visual"
    if not opened or last.id.startswith(SLOT_PREFIX):
        return False
    closing = _anchor(plain, last, math.ceil(plain.duration * FPS - 1e-3) - 1)
    if last.source_crop is not None or last.transform != type(last.transform)():
        return False
    for group in groups:
        if effect_groups.placed(group) not in ("cover", "segment"):
            continue
        if group["kind"] != "illustrated_title" or not group.get("active_take_id"):
            continue
        sources = {source["role"]: source for source in group["sources"]}
        start, end = sources.get("start_frame"), sources.get("end_frame")
        if (
            (group["placement"].get("start_s") or 0.0) < 1 / FPS
            and start is not None
            and end is not None
            and end.get("sha256")
            and start["media_id"] == closing.media_id
            and 1 <= round((start["start_s"] - closing.source_s) * FPS) <= _NEXT_FRAMES
            and _uncropped(start.get("framing"))
        ):
            return True
    return False


def _uncropped(framing: dict[str, float] | None) -> bool:
    framing = framing or {"zoom": 1.0, "center_x": 0.5, "center_y": 0.5}
    return framing == {"zoom": 1.0, "center_x": 0.5, "center_y": 0.5}


def loop_options(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool
) -> dict[str, Any]:
    """How long a loop could be, the best connected first. Nothing is made or put in the video.
    ``recommended`` is ``original_end`` when no length connects."""
    edit = _open(db, owner_id, item_id, supported=supported, lock=False)
    compiled = edit.dry_save(edit.groups)
    sides = _sides(edit, compiled.plain)
    placements = [{"type": "loop", **sides, "duration_s": length} for length in _DURATIONS]
    found = transitions.ranked_places(db, edit, compiled, placements)
    return {
        **found,
        "message": loop_words(found["code"], edit.language),
        "recommended": "loop" if found["connects"] else "original_end",
        "starters": [{"id": name, **asdict(idea)} for name, idea in STARTERS],
    }


def put_loop(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    duration_s: float,
    supported: bool,
) -> CutEffectState | Literal["busy"]:
    """A loop between the clips the video ends and starts with now. When there is one already, it
    moves there and keeps its versions, which is how a reorder is answered. The original end plays
    until a version is chosen."""
    edit = _open(db, owner_id, item_id, supported=supported, lock=True)
    sides = _sides(edit, edit.dry_save(edit.groups).plain)
    old = the_loop(edit.groups)
    if old is None and len(edit.groups) >= MAX_GROUPS:
        raise edit.refusal("too_many_groups")
    group = old or {
        "id": f"loop-{uuid.uuid4()}",
        "version": LOOP_VERSION,
        "kind": "loop",
        "placement": {"type": "loop"},
        "children": [{"id": "picture", "role": "picture"}],
    }
    placement = {**group["placement"], **sides, "duration_s": duration_s, "bypassed": False}
    return _store(edit, old, {**group, "placement": placement})


def change_loop(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    duration_s: float | None = None,
    bypassed: bool | None = None,
    sound: Literal["as_is", "fade"] | None = None,
    supported: bool,
) -> CutEffectState | Literal["busy"]:
    """None keeps what is there. Only a new length needs a new version."""
    edit = _open(db, owner_id, item_id, supported=supported, lock=True)
    old = _mine(edit)
    asked = {"duration_s": duration_s, "bypassed": bypassed, "sound": sound}
    asked = {key: value for key, value in asked.items() if value is not None}
    return _store(edit, old, {**old, "placement": {**old["placement"], **asked}})


def _store(edit: _Edit, old: Group | None, raw: Group) -> CutEffectState | Literal["busy"]:
    group = edit.checked(raw)
    state = edit.check(group)
    if group == old:
        edit.db.rollback()
        return state
    if old is None:
        edit.groups.append(group)
    else:
        edit.groups[edit.groups.index(old)] = group
    return edit.write("loop_changed" if old else "loop_added") or state


def remove_loop(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool
) -> Literal["busy"] | None:
    edit = _open(db, owner_id, item_id, supported=supported, lock=True)
    edit.groups.remove(_mine(edit))
    return edit.write("loop_removed")


def loop_id(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool) -> str:
    return _mine(_open(db, owner_id, item_id, supported=supported, lock=False))["id"]


def read_loop(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, supported: bool
) -> dict[str, Any]:
    """The loop with its versions, or none, and what the app needs to play the video twice."""
    edit = _open(db, owner_id, item_id, supported=supported, lock=False)
    compiled = edit.dry_save(edit.groups)
    group = the_loop(edit.groups)
    view = None
    if group is not None:
        view = transitions.read_transition(
            db, owner_id, item_id, group_id=group["id"], supported=supported
        )
        view["sound"] = group["placement"]["sound"]
        for told in (view, *view["takes"]):
            if told["code"]:
                told["message"] = loop_words(told["code"], edit.language)
    length_s = compiled.plain.duration
    begins_s = view["start_s"] if view and view["start_s"] is not None else length_s
    return {
        "loop": view,
        "opening_closes": opening_closes(compiled.plain, edit.groups),
        "has_music": compiled.plain.audio.music_asset_id is not None,
        # Two passes of the same video, back to back: it wraps at `wraps_at_s`.
        "preview": {
            "passes": 2,
            "pass_s": length_s,
            "wraps_at_s": length_s,
            "look_from_s": max(0.0, begins_s - 1.0),
            "look_to_s": length_s + min(length_s, 2.0),
        },
    }
