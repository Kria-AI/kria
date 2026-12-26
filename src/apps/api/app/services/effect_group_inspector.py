"""What the phone's inspector asks of a generated moment (KRI-1819): its parts, one change to one
part, and the undo of one group. The rules of a change are in `effect_group_edits`, the takes in
`effect_group_takes`. docs/pipelines/video-groups.md, "Changing one part".

Every write says which draft it was made on (`Seen`). It goes through on a newer one while the part
it changes is still as it was there, and is refused when it is not. Nothing here can reach the
provider: a new picture is only pointed at (``new_take``).
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import CreatorEditDraft, GeneratedMediaOperation
from app.pipeline.phone_scene_segments import is_segment_row
from app.services import effect_group_edits as edits
from app.services import effect_group_takes as takes
from app.services import effect_groups, scene_placement
from app.services.effect_group_takes import GroupRefused
from app.services.effect_groups import Group

# How many drafts back a group's last change is looked for. Each is a whole edit to read.
MAX_UNDO_DRAFTS = 60
# A lane whose rows carry the video's own length is never put back by one group's undo.
_OF_THE_VIDEO = frozenset({"timeline_slots", "caption_cues"})


@dataclass(frozen=True)
class Seen:
    """The edit a write was made on, as `read` named it."""

    draft_revision: int | None
    base_generation: str


# ── The inspector ───────────────────────────────────────────────────────────────


def read(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> dict[str, Any]:
    from app.routes.generative_jobs import variant_render_baseline  # noqa: PLC0415

    if not settings.effect_groups_for(owner_id):
        raise GroupRefused("effect_groups_disabled")
    opened = scene_placement.editable(db, owner_id, item_id, lock=False)
    head = scene_placement._head(db, opened, lock=False)
    edit = takes.as_opened(opened, head).projected
    made = _takes_made(db, owner_id, item_id)
    return {
        "draft_revision": head.draft_revision if head is not None else None,
        "base_generation": variant_render_baseline(opened.variant),
        "groups": [
            _group(group, edit, made)
            for group in edit.get(effect_groups.KEY) or []
            if effect_groups.known(group)
        ],
        "locks": locks(opened.job, edit),
    }


def _group(group: Group, edit: dict[str, Any], made: list[GeneratedMediaOperation]) -> dict:
    rows = effect_groups.variant_rows(edit)
    own = {take["id"] for take in group["takes"]}
    # A take belongs to the moment by its receipt, or by the clip one of its takes was made for.
    cutaways = {_cutaway_id(op) for op in made if str(op.id) in own} - {None}
    finished = {str(op.id): op for op in made if op.state == "ready" and op.asset_id is not None}
    listed = [
        {
            "take_id": take["id"],
            "asset_id": take["asset_id"],
            "duration_s": take["duration_s"],
            "state": "active"
            if take["id"] == group.get("active_take_id")
            else "rejected"
            if take["state"] == "rejected"
            else "earlier",
            "available": take["id"] in finished,
        }
        for take in group["takes"]
    ]
    listed += [
        {
            "take_id": key,
            "asset_id": str(op.asset_id),
            "duration_s": op.duration_s,
            "state": "candidate",
            "available": True,
        }
        for key, op in finished.items()
        if key not in own and _cutaway_id(op) in cutaways
    ]
    return {
        "group_id": group["id"],
        "kind": group["kind"],
        "placement": group["placement"],
        "locale": group.get("locale"),
        "active_take_id": group.get("active_take_id"),
        "children": [
            {
                "child_id": child["id"],
                "role": child["role"],
                "lane": (child.get("ref") or {}).get("lane"),
                "row_id": (child.get("ref") or {}).get("row_id"),
                "hidden": child.get("held") is not None,
                "fields": edits.fields(group, child, rows),
            }
            for child in group["children"]
        ],
        "takes": listed,
        "new_take": {"cutaway_id": next(iter(sorted(cutaways)), None)},
    }


def _takes_made(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID
) -> list[GeneratedMediaOperation]:
    return list(
        db.scalars(
            select(GeneratedMediaOperation)
            .where(
                GeneratedMediaOperation.user_id == owner_id,
                GeneratedMediaOperation.plan_item_id == item_id,
                GeneratedMediaOperation.capability == "video",
            )
            .order_by(GeneratedMediaOperation.created_at, GeneratedMediaOperation.id)
        )
    )


def _cutaway_id(operation: GeneratedMediaOperation) -> str | None:
    return ((operation.request_metadata or {}).get("cutaway") or {}).get("id")


def locks(job: Any, edit: dict[str, Any]) -> list[dict[str, Any]]:
    """What plays whole, so a Save, a chat edit and a patch refuse another length of it
    (``length_changed``). Told here so the phone does not offer it; enforced where they are saved
    (`scene_clips.changed_scene_segment`, `phone_scene_segments.segment_inserts`)."""
    from app.routes.generative_jobs import _guided_v2_revision  # noqa: PLC0415
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415
    from app.services.scene_clips import scene_sources  # noqa: PLC0415

    whole = scene_sources(edit)
    media = [
        str(source.get("media_id"))
        for source in ((_guided_v2_revision(job, edit) or {}).get("sources") or [] if whole else [])
    ]
    slots = [
        str(slot["slot_id"])
        for slot in (_variant_slots(edit, job) if whole else [])
        if not slot.get("removed")
        and isinstance(index := slot.get("clip_index"), int)
        and 0 <= index < len(media)
        and media[index] in whole
    ]
    pauses = [str(card["id"]) for card in edit.get("media_overlays") or [] if is_segment_row(card)]
    return [
        {
            "lane": lane,
            "row_id": row_id,
            "refused": ["trim", "split", "speed"],
            "may_move": True,
            "code": "length_changed",
        }
        for lane, ids in (("timeline_slots", slots), ("media_overlays", pauses))
        for row_id in ids
    ]


# ── A write on the edit it was made on ──────────────────────────────────────────


def _part(edit: dict[str, Any], group_id: str, child_id: str | None = None) -> Any:
    """Everything that says what a part of a group is: its record, and its row as a Save would
    store it. ``child_id`` None is the whole group; None back when it is not there."""
    from app.services.kria_editor_undo import _canon, _norm  # noqa: PLC0415

    group = next((g for g in edit.get(effect_groups.KEY) or [] if g.get("id") == group_id), None)
    if group is None:
        return None
    rows = effect_groups.variant_rows(edit)
    parts = {}
    for child in group["children"]:
        if child_id is not None and child["id"] != child_id:
            continue
        row = edits._row(child, rows)
        parts[child["id"]] = (
            _norm(child),
            _canon(child["ref"]["lane"], [row]) if row is not None else None,
            group.get("active_take_id") if child["role"] == "picture" else None,
        )
    if child_id is not None:
        return parts.get(child_id)
    # Where the picture plays is its row's, and which takes were made is nobody's edit.
    states = sorted((take["id"], take["state"]) for take in group["takes"])
    return parts, states, _norm(group["placement"]), group.get("locale")


def _unchanged(opened: Any, seen: Seen, group_id: str, child_id: str | None) -> None:
    """Refuse a write made on an older edit once the part it changes is no longer what it was."""
    from app.routes.generative_jobs import variant_render_baseline  # noqa: PLC0415

    edit, head = opened.edit, opened.head
    if seen.base_generation != variant_render_baseline(edit.variant):
        raise GroupRefused("effect_group_video_changed")
    if seen.draft_revision == (head.draft_revision if head is not None else None):
        return
    draft = None
    if seen.draft_revision is not None:
        draft = opened.db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == edit.item.id,
                CreatorEditDraft.variant_key == edit.variant_key,
                CreatorEditDraft.draft_revision == seen.draft_revision,
                CreatorEditDraft.base_job_id == edit.job.id,
            )
        )
        if draft is None:
            raise GroupRefused("effect_group_revision_unknown")
    then = takes.as_opened(edit, draft).projected
    now = opened.base.projected
    if _part(then, group_id, child_id) != _part(now, group_id, child_id):
        raise GroupRefused("effect_group_child_changed")


# ── The writes ──────────────────────────────────────────────────────────────────


def patch(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    child_id: str,
    seen: Seen,
    patch: dict[str, Any],
) -> Literal["busy"] | None:
    """One change to one part (`effect_group_edits.patch_child`), as one draft revision."""
    opened = takes._Open(db, owner_id, item_id, group_id)
    group, child = edits.find(opened.groups, group_id, child_id)
    rows = effect_groups.variant_rows(opened.base.projected)
    if edits.already(group, child, rows, patch):
        db.rollback()
        return None
    _unchanged(opened, seen, group_id, child_id)
    op = {"op": edits.OP, "group_id": group_id, "child_id": child_id, "patch": patch}
    payload = scene_placement._compile(
        opened.edit, opened.base, [op], hidden_pool(db, owner_id, item_id, opened.groups)
    )
    return opened.write(*edits.summary(child), payload=payload)


def hidden_pool(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, groups: list[Group]
) -> dict[str, Any]:
    """The Visuals the hidden pictures come back from."""
    from app.services import generated_overlay_pool  # noqa: PLC0415

    ids = [uuid.UUID(asset_id) for asset_id in edits.hidden_pictures(groups)]
    if not ids:
        return {}
    return generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(db, item_id, owner_id, ids=ids)
    )


def decide(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    take_id: str,
    seen: Seen,
    accept: bool,
) -> Literal["busy"] | None:
    """Accept, turn down or go back to a take, unless the picture was changed by hand since."""

    def check(opened: Any) -> None:
        _unchanged(opened, seen, group_id, opened.picture["id"])

    act = takes.accept_take if accept else takes.reject_take
    return act(db, owner_id, item_id, group_id=group_id, take_id=take_id, check=check)


def undo(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, group_id: str, seen: Seen
) -> Literal["busy"] | None:
    """Put one group back to how it was before its last change, as a new draft revision. Doing it
    twice puts the change back, as the whole draft's Undo does. The rest of the edit is not read
    from the older draft, so nothing else moves."""
    opened = takes._Open(db, owner_id, item_id, group_id)
    _unchanged(opened, seen, group_id, None)
    now = opened.base.projected
    then = _before_last_change(opened, group_id)
    if then is None:
        raise GroupRefused("effect_group_nothing_to_undo")
    if _clock(opened.edit.job, then) != _clock(opened.edit.job, now):
        raise GroupRefused("effect_group_video_retimed")
    return opened.write(
        "Took back a change to a moment",
        "Bir andaki değişiklik geri alındı",
        payload=_with_group_of(opened, group_id, then, now),
    )


def _before_last_change(opened: Any, group_id: str) -> dict[str, Any] | None:
    """The newest earlier edit of this video in which the group was another. None when there is
    none, or when the group was not there yet: taking a whole moment out is the draft's own Undo."""
    from app.services.kria_editor_ops import fresh_editor_head_payload  # noqa: PLC0415

    edit, draft = opened.edit, opened.head
    now = _part(opened.base.projected, group_id)
    for _ in range(MAX_UNDO_DRAFTS):
        if draft is None or draft.base_job_id != edit.job.id:
            return None
        if not fresh_editor_head_payload(draft, edit.variant, edit.job):
            return None
        draft = (
            opened.db.get(CreatorEditDraft, draft.parent_draft_id)
            if draft.parent_draft_id is not None
            else None
        )
        # Past the first draft of this video, and past a Save, the edit is the saved video.
        then = takes.as_opened(edit, draft).projected
        before = _part(then, group_id)
        if before is None:
            return None
        if before != now:
            return then
    return None


def _clock(job: Any, edit: dict[str, Any]) -> Any:
    """What decides at which second everything plays: the clips and the scenes that pause them."""
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415
    from app.services.kria_editor_undo import _norm  # noqa: PLC0415

    slots = [
        {
            key: slot.get(key)
            for key in ("slot_id", "clip_index", "in_s", "duration_s", "playback_rate")
        }
        for slot in _variant_slots(edit, job)
        if not slot.get("removed")
    ]
    pauses = [
        (card["id"], card["start_s"], card["end_s"])
        for card in edit.get("media_overlays") or []
        if is_segment_row(card)
    ]
    return _norm([slots, sorted(pauses)])


def _with_group_of(
    opened: Any, group_id: str, then: dict[str, Any], now: dict[str, Any]
) -> dict[str, Any]:
    """The current draft with one group's record and rows as they were in ``then``."""
    from app.routes.generative_jobs import (  # noqa: PLC0415
        EditorCommitRequest,
        variant_render_baseline,
    )
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        editor_payload_dump,
        merge_editor_draft,
    )
    from app.services.overlay_apply import validate_fullscreen_constraints  # noqa: PLC0415

    old, new = (
        next(group for group in edit[effect_groups.KEY] if group["id"] == group_id)
        for edit in (then, now)
    )
    named = {
        (ref["lane"], ref["row_id"])
        for group in (old, new)
        for child in group["children"]
        if "row_id" in (ref := child.get("ref") or {}) and ref["lane"] not in _OF_THE_VIDEO
    }
    lanes: dict[str, Any] = {}
    for lane in sorted({lane for lane, _ in named}):
        before = list(effect_groups.variant_rows(then)(lane) or [])
        current = list(effect_groups.variant_rows(now)(lane) or [])
        ids = [row_id for of, row_id in sorted(named) if of == lane]
        restored = _rows_of(ids, before, current)
        if restored == current:
            continue
        lanes[lane] = copy.deepcopy(restored)
    _still_there(opened, old)
    if cards := lanes.get("media_overlays"):
        touched = [card for card in cards if card not in (now.get("media_overlays") or [])]
        try:
            validate_fullscreen_constraints(cards, opened.edit.variant, touched=touched)
        except ValueError as exc:
            raise scene_placement.PlacementRefused("placement_refused", str(exc)) from None
    request = EditorCommitRequest.model_validate(
        {"base_generation": variant_render_baseline(opened.edit.variant), **lanes}
    )
    payload = merge_editor_draft(opened.base.prior_payload, editor_payload_dump(request))
    # A clip accepted since stays known, to go back to. One turned down since is a candidate again.
    made = {take["id"] for take in old["takes"]}
    since = [t for t in new["takes"] if t["id"] not in made and t["state"] == "accepted"]
    record = {**old, "takes": [*old["takes"], *since]}
    groups = [record if group["id"] == group_id else group for group in now[effect_groups.KEY]]
    return effect_groups.with_groups(payload, copy.deepcopy(groups), opened.edit.variant)


def _find(row_id: str, rows: list[Any]) -> dict[str, Any] | None:
    return next((row for row in rows if isinstance(row, dict) and row.get("id") == row_id), None)


def _rows_of(ids: list[str], before: list[Any], current: list[Any]) -> list[Any]:
    """``current`` with the rows ``ids`` as they were ``before``. One that comes back goes above the
    row it was above, because their order is which one is on top."""
    rows = []
    for row in current:
        if not (isinstance(row, dict) and row.get("id") in ids):
            rows.append(row)
        elif (was := _find(row["id"], before)) is not None:
            rows.append(was)
    for index, was in enumerate(before):
        if not isinstance(was, dict) or was.get("id") not in ids or _find(was["id"], rows):
            continue
        under = next(
            (
                rows.index(kept)
                for row in reversed(before[:index])
                if isinstance(row, dict) and (kept := _find(row.get("id"), rows)) is not None
            ),
            -1,
        )
        rows.insert(under + 1, was)
    return rows


def _still_there(opened: Any, old: Group) -> None:
    """The clip the older picture shows was not deleted from Visuals since."""
    take_id = old.get("active_take_id")
    if take_id is None or take_id == opened.group.get("active_take_id"):
        return
    found = opened.db.scalar(takes._finished(opened.owner_id, opened.item_id, [take_id]))
    if found is None:
        raise GroupRefused("take_unavailable")
