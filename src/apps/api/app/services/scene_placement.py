"""A made scene goes into the creator's draft as a full-screen card, and comes out again (KRI-1723).

The draft is the reversible layer. A placement and a removal are each one new head revision,
built on the base a chat turn edits (``resolve_editor_base``) and compiled by the same
``add_overlay`` / ``remove_overlay`` ops, so the creator's own Undo, Save and every later turn see
an ordinary draft. Nothing renders here: the creator's Save renders on the phone.

A placement is keyed on the scene's asset: a card that already shows it IS the placement, so a
repeated poll never stacks a second card. A removal is keyed on the card id and changes nothing
once the card is gone. While a turn or an approval is in flight the draft is left alone
(``BUSY``): a new head under a planning turn would throw that turn back to plan again.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db_locks import acquire_locked_rows_sync
from app.models import CreationThread, CreatorAgentSession, CreatorEditDraft, Job, PlanItem
from app.services.overlay_apply import validate_fullscreen_constraints

BUSY: Literal["busy"] = "busy"


class PlacementRefused(Exception):
    """``code``: ``not_editable`` (no phone Talking edit to place on) or ``placement_refused``
    (the editor refused the card, for example a full-screen card already holds that window) or
    ``scene_gone`` (the card a change replaces was taken out or shows something else)."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


@dataclass(frozen=True)
class Editable:
    thread: CreationThread
    item: PlanItem
    job: Job
    variant: dict[str, Any]

    @property
    def variant_key(self) -> str:
        return str(self.variant["variant_id"])


def _variant(db: Session, thread: CreationThread, job: Job) -> dict[str, Any] | None:
    """The variant a draft of this thread edits, chosen as ``drafts._target`` chooses it."""
    variants = [v for v in (job.assembly_plan or {}).get("variants") or [] if isinstance(v, dict)]
    preferred = [str((thread.state or {}).get("selected_variant_id") or "").strip()]
    session = (
        db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
        if thread.active_creator_agent_session_id is not None
        else None
    )
    if session is not None and session.target_job_id == job.id:
        preferred.append(str(session.target_variant_id or ""))
    for key in preferred:
        for variant in variants:
            if key and str(variant.get("variant_id")) == key:
                return variant
    return variants[0] if len(variants) == 1 else None


def editable(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, lock: bool) -> Editable:
    """The creator's open Talking edit of ``item_id``. ``lock`` takes the item and job rows."""
    from app.services.phone_subtitled_editor import (
        is_phone_subtitled_editor_variant,  # noqa: PLC0415
    )

    thread = db.scalar(
        select(CreationThread)
        .where(
            CreationThread.creator_id == owner_id,
            CreationThread.active_plan_item_id == item_id,
            CreationThread.runtime_version == 2,
            CreationThread.status == "active",
        )
        .order_by(CreationThread.updated_at.desc())
        .limit(1)
    )
    item = (
        acquire_locked_rows_sync(db, {PlanItem: item_id})[PlanItem]
        if lock
        else db.get(PlanItem, item_id)
    )
    if thread is None or item is None or item.current_job_id is None:
        raise PlacementRefused("not_editable")
    job = (
        acquire_locked_rows_sync(db, {Job: item.current_job_id})[Job]
        if lock
        else db.get(Job, item.current_job_id)
    )
    if job is None or job.user_id != owner_id or job.content_plan_item_id != item.id:
        raise PlacementRefused("not_editable")
    variant = _variant(db, thread, job)
    if variant is None or not is_phone_subtitled_editor_variant(variant):
        raise PlacementRefused("not_editable")
    return Editable(thread, item, job, variant)


def _head(db: Session, ed: Editable, *, lock: bool) -> CreatorEditDraft | None:
    statement = select(CreatorEditDraft).where(
        CreatorEditDraft.item_id == ed.item.id,
        CreatorEditDraft.variant_key == ed.variant_key,
        CreatorEditDraft.is_head.is_(True),
    )
    return db.scalar(statement.with_for_update() if lock else statement)


def projected(db: Session, ed: Editable, head: CreatorEditDraft | None = None) -> Any:
    """The edit as a chat turn would see it now: the saved variant with the fresh head over it."""
    from app.services.kria_editor_ops import resolve_editor_base  # noqa: PLC0415

    head = head if head is not None else _head(db, ed, lock=False)
    return resolve_editor_base(
        ed.job, ed.variant, head if head is not None and head.base_job_id == ed.job.id else None
    )


def card_windows(edit: dict[str, Any]) -> list[tuple[float, float]]:
    """Every card's window, on top of the video or full screen: a Save refuses a full-screen card
    that overlaps any other card (``overlay_apply.validate_fullscreen_constraints``)."""
    from app.services.overlay_generation import occupied_intervals  # noqa: PLC0415

    return [
        (float(row["start_s"]), float(row["end_s"]))
        for row in occupied_intervals(edit)
        if row["kind"] == "media_overlays"
    ]


def _write(
    db: Session, ed: Editable, head: CreatorEditDraft | None, payload: dict, change: str
) -> None:
    from app.kria.drafts import KriaDraftDocument, canonical_snapshot  # noqa: PLC0415
    from app.routes.generative_jobs import variant_render_baseline  # noqa: PLC0415

    # A server write keeps the head's authoritative brief fields, as a client Draft PUT must.
    kept = (head.snapshot_json or {}) if head is not None else {}
    document = KriaDraftDocument(
        kind="editor",
        intent=change,
        edit_format=str(ed.item.edit_format or "montage"),
        editor_payload=payload,
        changes=[change],
        brief_binding=kept.get("brief_binding"),
        brief_coverage=kept.get("brief_coverage"),
        prepared_collection_story=kept.get("prepared_collection_story"),
    )
    snapshot, snapshot_hash = canonical_snapshot(document)
    revision = db.scalar(
        select(func.coalesce(func.max(CreatorEditDraft.draft_revision), -1)).where(
            CreatorEditDraft.item_id == ed.item.id,
            CreatorEditDraft.variant_key == ed.variant_key,
        )
    )
    if head is not None:
        head.is_head = False
        db.flush()
    db.add(
        CreatorEditDraft(
            creator_id=ed.thread.creator_id,
            thread_id=ed.thread.id,
            item_id=ed.item.id,
            variant_key=ed.variant_key,
            base_job_id=ed.job.id,
            base_generation_id=variant_render_baseline(ed.variant) or None,
            draft_revision=int(revision) + 1,
            parent_draft_id=head.id if head is not None else None,
            snapshot_json=snapshot,
            snapshot_hash=snapshot_hash,
            is_head=True,
        )
    )
    db.flush()


def _compile(ed: Editable, base: Any, ops: list[dict], pool: Any = None) -> dict:
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        compile_editor_ops,
        editor_payload_dump,
        merge_editor_draft,
    )

    try:
        compiled = compile_editor_ops(ed.job, base.projected, ops, pool_assets=pool)
    except KriaEditorOpError as exc:
        raise PlacementRefused("placement_refused", str(exc)) from None
    return merge_editor_draft(base.prior_payload, editor_payload_dump(compiled.payload))


def _card_showing(edit: dict[str, Any], path: str) -> dict[str, Any] | None:
    return next(
        (
            row
            for row in edit.get("media_overlays") or []
            if isinstance(row, dict) and row.get("src_gcs_path") == path
        ),
        None,
    )


def place(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    asset_id: uuid.UUID,
    start_s: float,
    end_s: float,
) -> str | Literal["busy"]:
    """The id of the full-screen card that shows ``asset_id`` over ``start_s``..``end_s``."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services import generated_overlay_pool  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    pool = generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(db, ed.item.id, owner_id)
    )
    asset = pool.get(str(asset_id))
    if asset is None:
        raise PlacementRefused("placement_refused", "the scene is not in the creator's Visuals")
    placed = _card_showing(base.projected, asset.gcs_path)
    if placed is not None:
        db.rollback()
        return str(placed["id"])
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    op = {"op": "add_overlay", "asset_id": str(asset_id), "start_s": start_s, "end_s": end_s}
    payload = _compile(ed, base, [op], pool)
    card = _card_showing(payload, asset.gcs_path)
    if card is None:
        raise PlacementRefused("placement_refused", "the editor did not place the scene")
    try:
        # The chat compiler checks full-screen cards only against each other; the Save checks
        # them against every card. A draft the Save would refuse is never written.
        validate_fullscreen_constraints(
            [SimpleNamespace(**row) for row in payload.get("media_overlays") or []], ed.variant
        )
    except ValueError as exc:
        raise PlacementRefused("placement_refused", str(exc)) from None
    _write(db, ed, head, payload, _thread_say(ed.thread, en="Added a scene", tr="Sahne eklendi"))
    db.commit()
    return str(card["id"])


def _card_index(edit: dict[str, Any], card_id: str) -> int | None:
    rows = edit.get("media_overlays") or []
    return next(
        (i for i, row in enumerate(rows) if isinstance(row, dict) and row.get("id") == card_id),
        None,
    )


def card_window(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, card_id: str
) -> tuple[float, float, str]:
    """Where the card plays now and the file it shows, as the creator last left it in the draft
    (KRI-1713)."""
    ed = editable(db, owner_id, item_id, lock=False)
    edit = projected(db, ed).projected
    index = _card_index(edit, card_id)
    if index is None:
        raise PlacementRefused("scene_gone", "the scene is no longer in the edit")
    card = edit["media_overlays"][index]
    return float(card["start_s"]), float(card["end_s"]), str(card.get("src_gcs_path") or "")


def replace(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    card_id: str,
    from_asset_id: uuid.UUID,
    to_asset_id: uuid.UUID,
    undo: bool = False,
) -> str | Literal["busy"]:
    """The card ``card_id`` shows ``to_asset_id`` instead of ``from_asset_id`` in its own window
    (KRI-1713). A card that already shows it is the replacement, so a repeated poll writes
    nothing; a card gone or showing anything else is refused (``scene_gone``)."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services import generated_overlay_pool  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    pool = generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(
            db, ed.item.id, owner_id, ids=(from_asset_id, to_asset_id)
        )
    )
    before, after = pool.get(str(from_asset_id)), pool.get(str(to_asset_id))
    if after is None:
        raise PlacementRefused("placement_refused", "the scene is not in the creator's Visuals")
    index = _card_index(base.projected, card_id)
    shown = (
        base.projected["media_overlays"][index].get("src_gcs_path") if index is not None else None
    )
    if shown == after.gcs_path:
        db.rollback()
        return card_id
    if index is None or before is None or shown != before.gcs_path:
        raise PlacementRefused("scene_gone", "the scene is no longer in the edit")
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    op = {"op": "replace_overlay_media", "overlay_index": index, "asset_id": str(to_asset_id)}
    payload = _compile(ed, base, [op], pool)
    try:
        validate_fullscreen_constraints(
            [SimpleNamespace(**row) for row in payload.get("media_overlays") or []], ed.variant
        )
    except ValueError as exc:
        raise PlacementRefused("placement_refused", str(exc)) from None
    label = (
        _thread_say(ed.thread, en="Brought back the earlier scene", tr="Önceki sahne geri geldi")
        if undo
        else _thread_say(ed.thread, en="Changed the scene", tr="Sahne değiştirildi")
    )
    _write(db, ed, head, payload, label)
    db.commit()
    return card_id


def remove(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, card_id: str
) -> None | Literal["busy"]:
    """Take the card out of the draft. A card that is already gone changes nothing."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    index = _card_index(base.projected, card_id)
    if index is None:
        db.rollback()
        return None
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    payload = _compile(ed, base, [{"op": "remove_overlay", "overlay_index": index}])
    _write(
        db, ed, head, payload, _thread_say(ed.thread, en="Took the scene out", tr="Sahne çıkarıldı")
    )
    db.commit()
    return None
