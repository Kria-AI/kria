"""What may be written into a generated moment, and its takes (KRI-1817).

A take is one finished `GeneratedMediaOperation`. The group keeps a receipt of it, always written
from the row, so the moment can be rebuilt after the provider's link has expired. A finished take
changes no draft by itself: it is a candidate until `accept_take`. Accepting, rejecting and taking
out are each one draft revision, which Undo takes back, and nothing here can reach the provider.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable, Iterable, Iterator
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.models import GeneratedMediaOperation, PlanItemAsset
from app.pipeline.phone_scene_segments import is_segment_row
from app.schemas.effect_group import MAX_GROUPS, MAX_TAKES, EffectGroup, Take, without_addresses
from app.services import effect_groups
from app.services.effect_groups import Group
from app.services.scene_placement import BUSY


class GroupRefused(ValueError):
    """``code``: ``effect_group_invalid``, ``effect_group_version`` (a newer server wrote it),
    ``effect_group_foreign_media`` (a take, checksum or footage that is not this post's),
    ``effect_group_missing``, ``effect_groups_disabled``, ``take_unavailable`` (not finished, or
    deleted from Visuals), ``take_is_active``, ``too_many_takes`` or ``picture_unsupported`` (no
    card to swap: a scene that is a part of the video, or a row of another lane)."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def take_receipt(operation: GeneratedMediaOperation) -> dict[str, Any]:
    note = operation.request_metadata or {}
    ordered = note.get("effect_group") or note.get("cutaway") or {}
    made = note.get("provider_result") or {}
    original = operation.original_sha256 and {
        "sha256": operation.original_sha256,
        **{key: made.get(key) or None for key in ("fps", "width", "height")},
        "duration_s": made.get("duration") or None,
    }
    return Take(
        id=str(operation.id),
        state="accepted",
        asset_id=str(operation.asset_id),
        sha256=operation.content_sha256,
        duration_s=operation.duration_s,
        original=original or None,
        provider="fal",
        model=operation.model,
        prompt_version=ordered.get("prompt_version"),
        input_sha256=ordered.get("input_sha256") or [],
        approved_digest=operation.approved_digest,
        parent_revision=ordered.get("parent_revision"),
    ).model_dump(mode="json", exclude_none=True)


def _finished(owner_id: uuid.UUID, item_id: uuid.UUID, ids: Iterable[str]) -> Any:
    """The finished takes of this creator's post among ``ids``."""
    return _made(owner_id, item_id, ids).where(GeneratedMediaOperation.asset_id.is_not(None))


def _made(owner_id: uuid.UUID, item_id: uuid.UUID, ids: Iterable[str]) -> Any:
    """The same with those whose Visual the creator deleted since."""
    return select(GeneratedMediaOperation).where(
        GeneratedMediaOperation.id.in_(_uuids(ids)),
        GeneratedMediaOperation.user_id == owner_id,
        GeneratedMediaOperation.plan_item_id == item_id,
        GeneratedMediaOperation.capability == "video",
        GeneratedMediaOperation.state == "ready",
        # KRI-1830: a transition that jumps is kept as a receipt and never plays.
        GeneratedMediaOperation.request_metadata["inspection"]["failed"].astext.is_(None),
    )


def _uuids(values: Iterable[str]) -> list[uuid.UUID]:
    found = []
    for value in values:
        try:
            found.append(uuid.UUID(value))
        except ValueError:
            continue
    return found


# ── A client's own list ─────────────────────────────────────────────────────────


async def written_groups(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    job: Any,
    stored: list[Group],
    sent: Any,
    supported: bool,
) -> list[Group]:
    """The groups a client's write leaves in the edit. ``sent`` is None when it did not name them.
    A build that cannot draw groups keeps the ones there, whatever it echoes."""
    if sent is None or not supported or not settings.effect_groups_for(owner_id):
        return stored
    return await admitted_groups(
        db, owner_id=owner_id, item_id=item_id, job=job, stored=stored, sent=sent
    )


async def admitted_groups(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    job: Any,
    stored: list[Group],
    sent: Any,
) -> list[Group]:
    """``sent`` as it may be stored. What was already stored stays the server's: a take keeps its
    facts and is never dropped, and a record of a later version is not edited."""
    before = {group.get("id"): group for group in stored}
    if not isinstance(sent, list) or len(sent) > MAX_GROUPS:
        raise GroupRefused("effect_group_invalid")
    groups = [_read(raw, before) for raw in sent]
    if len({group["id"] for group in groups}) != len(groups):
        raise GroupRefused("effect_group_invalid")
    changed = [group for group in groups if effect_groups.known(group)]
    if _share_a_row(changed):
        raise GroupRefused("effect_group_invalid")

    new_takes = {
        take["id"]
        for group in changed
        for take in group["takes"]
        if take["id"] not in _by_id(before.get(group["id"]))
    }
    operations = await db.scalars(_made(owner_id, item_id, new_takes)) if new_takes else ()
    receipts = {
        str(operation.id): take_receipt(operation) if operation.asset_id is not None else None
        for operation in operations
    }
    for group in changed:
        _own_takes(group, _by_id(before.get(group["id"])), receipts)

    unknown = {
        source["media_id"]
        for group in changed
        for source in group["sources"]
        if source not in (before.get(group["id"]) or {}).get("sources", [])
    } - set(_media_ids(job.assembly_plan if job is not None else None))
    if unknown:
        visuals = await db.scalars(
            select(PlanItemAsset.id).where(
                PlanItemAsset.id.in_(_uuids(unknown)),
                PlanItemAsset.user_id == owner_id,
                PlanItemAsset.plan_item_id == item_id,
            )
        )
        if unknown - {str(asset_id) for asset_id in visuals}:
            raise GroupRefused("effect_group_foreign_media")
    return [_checked(group) if effect_groups.known(group) else group for group in groups]


def _share_a_row(groups: list[Group]) -> bool:
    """Two moments over one row could not be changed or undone apart."""
    named = [
        {(ref["lane"], ref["row_id"]) for child in group["children"] if (ref := _row_ref(child))}
        for group in groups
    ]
    return len(set().union(*named)) != sum(map(len, named))


def _row_ref(child: dict[str, Any]) -> dict[str, Any] | None:
    ref = child.get("ref") or {}
    return ref if "row_id" in ref else None


def _read(raw: Any, before: dict[Any, Group]) -> Group:
    old = before.get(raw.get("id")) if isinstance(raw, dict) else None
    if old is not None and not effect_groups.known(old):
        if raw != old:
            raise GroupRefused("effect_group_version")
        return old
    return _checked(raw)


def _checked(raw: Any) -> Group:
    try:
        return EffectGroup.model_validate(raw).model_dump(mode="json", exclude_none=True)
    except ValidationError:
        raise GroupRefused("effect_group_invalid") from None


def _by_id(group: Group | None) -> dict[str, dict[str, Any]]:
    return {take["id"]: take for take in (group or {}).get("takes") or []}


def _own_takes(
    group: Group,
    stored: dict[str, dict[str, Any]],
    receipts: dict[str, dict[str, Any] | None],
) -> None:
    """The group's takes as the server knows them. A phone with an older copy may still name one
    that was dropped from a full list, or whose Visual is gone: that one is left out."""
    named = {take["id"]: take for take in group["takes"]}
    active = group.get("active_take_id")
    own = list(stored.values())
    for key, sent in sorted(named.items(), key=lambda item: item[0] != active):
        if key not in stored and key not in receipts:
            raise GroupRefused("effect_group_foreign_media")
        take = stored.get(key) or receipts[key]
        if take is None:
            continue
        if any(take[fact] != sent[fact] for fact in ("asset_id", "sha256")):
            raise GroupRefused("effect_group_foreign_media")
        if key in stored:
            continue
        if len(own) >= MAX_TAKES:
            if key != active:
                continue
            _drop_oldest_rejected(own)
        own.append(take)
    group["takes"] = [
        {**take, "state": named[take["id"]]["state"]} if take["id"] in named else take
        for take in own
    ]
    if active is not None and active not in {take["id"] for take in own}:
        group.pop("active_take_id")


def _media_ids(plan: Any) -> Iterator[str]:
    """Every footage id the edit was admitted with."""
    if isinstance(plan, list):
        for part in plan:
            yield from _media_ids(part)
    elif isinstance(plan, dict):
        for key, part in plan.items():
            if key == "media_id" and isinstance(part, str):
                yield part
            else:
                yield from _media_ids(part)


# ── The moves ───────────────────────────────────────────────────────────────────

# Called with the locked edit before a move writes: a refusal when it was asked of another one.
Check = Callable[["_Open"], None]


def as_opened(edit: Any, draft: Any) -> Any:
    """The edit with ``draft`` over it, as the editor opens it: a lane the phone stored in
    ``sections`` alone counts too, which chat's own projection does not read."""
    from app.services import scene_placement  # noqa: PLC0415

    if draft is not None and draft.base_job_id != edit.job.id:
        draft = None
    base = scene_placement.edit_base(edit.job, edit.variant, draft, edit.host)
    sections = base.prior_payload.get("sections")
    if not isinstance(sections, dict):
        return base
    flat = {key: value for key, value in base.prior_payload.items() if value is not None}
    whole = SimpleNamespace(
        base_job_id=draft.base_job_id,
        draft_revision=draft.draft_revision,
        snapshot_json={**draft.snapshot_json, "editor_payload": {**sections, **flat}},
    )
    opened = scene_placement.edit_base(edit.job, edit.variant, whole, edit.host)
    return opened._replace(prior_payload=base.prior_payload)


class _Open:
    """The creator's edit, locked, with one of its groups to change."""

    def __init__(self, db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, group_id: str) -> None:
        from app.services import scene_placement  # noqa: PLC0415

        if not settings.effect_groups_for(owner_id):
            raise GroupRefused("effect_groups_disabled")
        self.db, self.owner_id, self.item_id = db, owner_id, item_id
        self.edit = scene_placement.editable(db, owner_id, item_id, lock=True)
        self.head = scene_placement._head(db, self.edit, lock=True)
        self.base = as_opened(self.edit, self.head)
        self.groups = copy.deepcopy(self.base.projected.get(effect_groups.KEY) or [])
        group = next((group for group in self.groups if group["id"] == group_id), None)
        if group is None:
            raise GroupRefused("effect_group_missing")
        if not effect_groups.known(group):
            raise GroupRefused("effect_group_version")
        self.group = group
        self.picture = effect_groups.picture(group)

    def cards(self) -> tuple[list[dict[str, Any]], int | None]:
        """The edit's cards, and which one is the picture. A scene that is a part of the video
        cannot be swapped where it is, so it is not taken out here either."""
        ref = self.picture["ref"]
        cards = list(self.base.projected.get("media_overlays") or [])
        index = next((i for i, card in enumerate(cards) if card.get("id") == ref["row_id"]), None)
        if (
            ref["lane"] != "media_overlays"
            or self.group["placement"]["type"] == "segment"
            or (index is not None and is_segment_row(cards[index]))
        ):
            raise GroupRefused("picture_unsupported")
        return cards, index

    def write(
        self,
        en: str,
        tr: str,
        ops: list[dict[str, Any]] | None = None,
        pool: Any = None,
        payload: dict[str, Any] | None = None,
    ) -> Literal["busy"] | None:
        """One draft revision: ``ops`` over the edit, with the groups as they were changed here,
        or ``payload``, which holds its own."""
        from app.kria.drafts import bootstrap_editor_payload  # noqa: PLC0415
        from app.kria.runtime import _thread_say  # noqa: PLC0415
        from app.routes.generative_jobs import variant_render_baseline  # noqa: PLC0415
        from app.services import scene_placement  # noqa: PLC0415
        from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

        edit = self.edit
        if thread_busy(self.db, edit.thread.id):
            self.db.rollback()
            return BUSY
        if payload is None:
            if ops:
                payload = scene_placement._compile(edit, self.base, ops, pool)
            else:
                payload = self.base.prior_payload or bootstrap_editor_payload(
                    edit.job, edit.variant_key, variant_render_baseline(edit.variant)
                )
            payload = effect_groups.with_groups(payload, self.groups, edit.variant)
        label = _thread_say(edit.thread, en=en, tr=tr)
        scene_placement._write(self.db, edit, self.head, payload, label)
        self.db.commit()
        return None


def accept_take(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    take_id: str,
    check: Check | None = None,
) -> Literal["busy"] | None:
    """The group's picture is ``take_id``: a candidate, an earlier take or the one taken out. Its
    row keeps its id, place and layer, and comes back when it was gone. Every other layer, and
    every other group, is left as it is. `scene_placement.PlacementRefused` when the editor cannot
    show the card, for example where another full-screen card already plays."""
    opened = _Open(db, owner_id, item_id, group_id)
    group = opened.group
    take = _the_take(opened, take_id)
    if group.get("active_take_id") == take_id:
        db.rollback()
        return None
    if check is not None:
        check(opened)
    take["state"] = "accepted"
    if opened.picture.get("ref") is None:
        group["active_take_id"] = take_id
        return opened.write("Changed the clip", "Klip değiştirildi")

    from app.services import generated_overlay_pool  # noqa: PLC0415

    cards, index = opened.cards()
    if index is None:
        cards.append(_card_again(group, opened.picture))
        index = len(cards) - 1
        opened.base = opened.base._replace(
            projected={**opened.base.projected, "media_overlays": cards}
        )
    pool = generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(
            db, item_id, owner_id, ids=(uuid.UUID(take["asset_id"]),)
        )
    )
    card, length_s = cards[index], float(take["duration_s"])
    window_s = float(card["end_s"]) - float(card["start_s"])
    trim_s = float(card.get("clip_trim_start_s") or 0.0)
    if trim_s + window_s > length_s:
        trim_s = 0.0
    ops: list[dict[str, Any]] = [
        {
            "op": "replace_overlay_media",
            "overlay_index": index,
            "asset_id": take["asset_id"],
            "trim_start_s": trim_s,
        }
    ]
    if window_s > length_s:
        end_s = round(float(card["start_s"]) + length_s, 3)
        ops.append({"op": "patch_overlay", "overlay_index": index, "patch": {"end_s": end_s}})
    return opened.write("Changed the clip", "Klip değiştirildi", ops, pool)


def reject_take(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group_id: str,
    take_id: str,
    check: Check | None = None,
) -> Literal["busy"] | None:
    opened = _Open(db, owner_id, item_id, group_id)
    if opened.group.get("active_take_id") == take_id:
        raise GroupRefused("take_is_active")
    take = _the_take(opened, take_id)
    if take["state"] == "rejected":
        db.rollback()
        return None
    if check is not None:
        check(opened)
    take["state"] = "rejected"
    return opened.write("Turned down a clip", "Bir klip reddedildi")


def remove_take(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, group_id: str
) -> Literal["busy"] | None:
    """The group without its picture. The row is set aside in the record, so `accept_take` puts it
    back where it was."""
    opened = _Open(db, owner_id, item_id, group_id)
    if opened.picture.get("ref") is None:
        if opened.group.pop("active_take_id", None) is None:
            db.rollback()
            return None
        return opened.write("Took the clip out", "Klip çıkarıldı")
    cards, index = opened.cards()
    if index is None:
        db.rollback()
        return None
    opened.picture["held"] = set_aside(opened.group, cards[index])
    ops = [{"op": "remove_overlay", "overlay_index": index}]
    return opened.write("Took the clip out", "Klip çıkarıldı", ops)


def _the_take(opened: _Open, take_id: str) -> dict[str, Any]:
    """The group's receipt of ``take_id``, added when the creator had not decided on it yet. Its
    Visual must still be there."""
    takes = opened.group["takes"]
    operation = opened.db.scalar(_finished(opened.owner_id, opened.item_id, [take_id]))
    if operation is None:
        raise GroupRefused("take_unavailable")
    if (stored := next((take for take in takes if take["id"] == take_id), None)) is None:
        if len(takes) >= MAX_TAKES:
            _drop_oldest_rejected(takes)
        stored = take_receipt(operation)
        takes.append(stored)
    return stored


def _drop_oldest_rejected(takes: list[dict[str, Any]]) -> None:
    """Room for one more. A rejected take holds no file, and `accept_take` can write its receipt
    again from the operation."""
    for index, take in enumerate(takes):
        if take["state"] == "rejected":
            del takes[index]
            return
    raise GroupRefused("too_many_takes")


def set_aside(group: Group, card: dict[str, Any]) -> dict[str, Any]:
    """The picture's row as the record keeps it, with the Visual of the take it showed."""
    shown = next((t for t in group["takes"] if t["id"] == group.get("active_take_id")), None)
    kept = without_addresses({key: value for key, value in card.items() if key != "asset_id"})
    return {**kept, "asset_id": shown["asset_id"]} if shown else kept


def _card_again(group: Group, picture: dict[str, Any]) -> dict[str, Any]:
    """The picture's row as it was set aside, or full screen where the group last played."""
    placement = group["placement"]
    if picture.get("held") is None and placement.get("end_s") is None:
        raise GroupRefused("picture_unsupported")
    row = picture.get("held") or {
        "display_mode": "fullscreen",
        "start_s": placement["start_s"],
        "end_s": placement["end_s"],
    }
    row = {key: value for key, value in row.items() if key != "asset_id"}
    return {**row, "id": picture["ref"]["row_id"], "kind": "video", "src_gcs_path": ""}
