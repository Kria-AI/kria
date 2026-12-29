"""Saved joins: the frame pair of an effect, what was decided about it, and its takes (KRI-1817).

`effect_joins` picks frames and rechecks them against local files. This keeps the outcome with the
creator's post. Every change is a new version and names the version it was made from, so two
writers cannot overwrite each other, and Undo is an earlier version saved again.

Rejection of a late take is the one `EffectJoinStore` has: a take belongs to the dependency digest
it was asked for, and nothing here buys or replaces a take by itself. Rows 35-39 of
docs/pipelines/generated-media-fal.md list what can go wrong.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import storage
from app.agents._runtime import RunContext
from app.models import EffectJoin, GeneratedMediaOperation
from app.services.effect_joins import (
    PIXEL_CHANGE_OPTIONS,
    GenerationDecision,
    JoinRecord,
    RemovedJoin,
    dependency_digest,
)
from app.services.effect_routing import HAPPY_WAN_I2V
from app.services.fal_video_jobs import VideoQuote, find_take, quote_video_job, submit_video_job
from app.services.frame_inputs import FrameInput, FrameInputs, FrameRefused, store_frame
from app.services.generated_media import get_generated_operation, owned_item
from app.services.reference_frames import ColorConversion, ExtractedReferenceFrame, Framing

MAX_EARLIER = 100
# Where a frame came from on this machine means nothing on another one.
_LOCAL_FIELDS = ("image_path", "media_path")
_STORAGE_TIMEOUT_S = 5


class JoinRefused(ValueError):
    """``code`` is stable for callers: join_not_found, join_changed, join_removed, frame_changed,
    frame_unusable, take_not_ready or take_of_another_join."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class SavedJoin:
    version: int
    # `image_path` and `media_path` of its frames are empty: `frames` names the stored pictures.
    join: JoinRecord
    frames: FrameInputs
    decision: str | None
    take_id: uuid.UUID | None
    removed: bool
    earlier_versions: tuple[int, ...]


def save_join(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join: JoinRecord,
    expected_version: int | None,
) -> SavedJoin:
    """Keep a join `EffectJoinStore` made or rechecked. ``expected_version`` is None for a new one.

    ``join.join_id`` is a UUID. A frame whose picture is already kept needs no local file. The
    decision and take in use stay, and the join is stale until its frames are the decided ones
    again or she decides anew.
    """
    join_id = _uuid(join.join_id)
    row = _find(db, owner_id, item_id, join_id)
    if (row.version if row is not None else None) != expected_version:
        raise JoinRefused("join_changed", "This join was saved meanwhile")
    before = row.record if row is not None else None
    kept = _kept_frames(row)
    db.commit()  # storing pictures holds no connection
    folder = _folder(owner_id, item_id, join_id)
    pictures = {
        side: kept.get(frame.pixel_hash) or _store(folder, frame)
        for side, frame in (("start", join.start), ("end", join.end))
    }
    digest = dependency_digest(join.start, join.end)
    baseline = before["baseline_digest"] if before else join.baseline_digest or digest
    marked = join.stale and digest == join.baseline_digest  # see `_marked`
    record = {
        **(before or {"decision": None, "take_id": None}),
        "start": _frame_json(join.start),
        "end": _frame_json(join.end),
        "start_pts_s": join.start_pts_s,
        "end_pts_s": join.end_pts_s,
        "entry": join.entry,
        "start_range": list(join.start_range),
        "end_range": list(join.end_range),
        "title": join.title,
        "color_grade": join.color_grade,
        "volume": join.volume,
        "risks": list(join.risks),
        "target_aspect": join.target_aspect,
        "dependency_digest": digest,
        "baseline_digest": baseline,
        "stale": marked or digest != baseline,
        "removed": False,
        "frames": {side: asdict(picture) for side, picture in pictures.items()},
    }
    if row is not None:
        return _write(db, row, record, version=expected_version)
    row = EffectJoin(
        id=join_id, user_id=owner_id, plan_item_id=item_id, version=1, record=record, earlier=[]
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if db.get(EffectJoin, join_id) is not None:
            raise JoinRefused("join_changed", "This join was saved meanwhile") from exc
        db.rollback()
        # The post went while the pictures were stored, so no row will ever queue their folder.
        storage.delete_prefix_verified(folder, timeout_s=_STORAGE_TIMEOUT_S)
        raise JoinRefused("join_not_found", "The post of this join is gone") from exc
    return _saved(row)


def load_join(
    db: Session, *, owner_id: uuid.UUID, item_id: uuid.UUID, join_id: uuid.UUID
) -> SavedJoin:
    return _saved(_existing(db, owner_id, item_id, join_id))


def list_joins(db: Session, *, owner_id: uuid.UUID, item_id: uuid.UUID) -> list[SavedJoin]:
    """Every join of the post that is not removed, oldest first."""
    owned_item(db, owner_id, item_id)
    rows = db.scalars(
        select(EffectJoin)
        .where(EffectJoin.user_id == owner_id, EffectJoin.plan_item_id == item_id)
        .order_by(EffectJoin.created_at, EffectJoin.id)
        .execution_options(populate_existing=True)
    )
    return [_saved(row) for row in rows if not row.record["removed"]]


def restore_join(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join_id: uuid.UUID,
    version: int,
    expected_version: int,
) -> SavedJoin:
    """Undo: the frames, decision and take of an earlier version, as a new one. Costs nothing."""
    row = _existing(db, owner_id, item_id, join_id, expected_version)
    found = next((old for old in row.earlier if old["version"] == version), None)
    if found is None:
        raise JoinRefused("join_not_found", "This join has no such version")
    return _write(db, row, found["record"])


def decide_join(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join_id: uuid.UUID,
    decision: str,
    expected_version: int,
) -> SavedJoin:
    """Her answer to a changed join, one of `PIXEL_CHANGE_OPTIONS`. ``quote_replacement`` buys
    nothing and leaves the join stale until its new take is accepted."""
    if decision not in PIXEL_CHANGE_OPTIONS:
        raise ValueError(f"unknown join decision {decision!r}")
    row = _usable(db, owner_id, item_id, join_id, expected_version)
    record = {**row.record, "decision": decision}
    if decision != "quote_replacement":
        record.update(baseline_digest=record["dependency_digest"], stale=False)
    if decision == "clean_cut":
        record["take_id"] = None
    return _write(db, row, record)


def remove_join(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join_id: uuid.UUID,
    expected_version: int,
) -> RemovedJoin:
    """The answer holds both original source ranges. `restore_join` brings the join back."""
    row = _usable(db, owner_id, item_id, join_id, expected_version)
    saved = _write(db, row, {**row.record, "removed": True})
    return RemovedJoin(str(join_id), saved.join.start_range, saved.join.end_range)


def take_payload(saved: SavedJoin, *, prompt: str, seconds: int) -> dict[str, Any]:
    """What is asked for this join. `quote_video_job` refuses what has no price."""
    return {
        "prompt": prompt,
        "duration": seconds,
        "resolution": "720p",
        "aspect_ratio": "16:9" if saved.join.target_aspect > 1 else "9:16",
        "audio": False,
    }


def quote_join_take(saved: SavedJoin, *, prompt: str, seconds: int) -> VideoQuote:
    """Show `estimate_usd`, and send `approved_digest` back with her tap. Look for
    `find_admitted_take(input_digest)` first: the same inputs need no second payment."""
    payload = take_payload(saved, prompt=prompt, seconds=seconds)
    return quote_video_job(HAPPY_WAN_I2V, payload, saved.frames)


def submit_join_take(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join_id: uuid.UUID,
    version: int,
    take_key: str,
    prompt: str,
    seconds: int,
    approved_digest: str,
    ctx: RunContext,
    metadata: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> GeneratedMediaOperation:
    """`submit_video_job` for the join as saved in ``version``, the one she was shown. A repeated
    ``take_key`` returns its take whatever happened to the join since."""
    row = _existing(db, owner_id, item_id, join_id)
    if find_take(db, owner_id=owner_id, take_key=take_key) is None:
        if row.version != version:
            raise JoinRefused("join_changed", "This join changed after it was quoted")
        if row.record["removed"]:
            raise JoinRefused("join_removed", "This join was removed")
    saved = _saved(row)
    asked_for = {
        "id": str(join_id),
        "version": version,
        **{key: row.record[key] for key in ("dependency_digest", "decision", "take_id")},
    }
    return submit_video_job(
        db,
        owner_id=owner_id,
        item_id=item_id,
        take_key=take_key,
        model=HAPPY_WAN_I2V,
        payload=take_payload(saved, prompt=prompt, seconds=seconds),
        approved_digest=approved_digest,
        ctx=ctx,
        metadata={**(metadata or {}), "join": asked_for},
        frames=saved.frames,
        client=client,
    )


def accept_join_take(
    db: Session,
    *,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join_id: uuid.UUID,
    operation_id: uuid.UUID,
    chosen: bool = False,
) -> GenerationDecision:
    """Use a finished take for its join, unless the join moved on.

    Without ``chosen`` it is the arrival of a take: it is used only if the frames, the decision and
    the take in use are still those it was asked for. ``chosen`` is her own pick, of this join's
    take or of one `find_admitted_take` returned: only the pictures must match. Asking twice
    changes nothing.
    """
    operation = get_generated_operation(db, operation_id, owner_id=owner_id, item_id=item_id)
    db.refresh(operation)  # a caller that submitted it here still holds it as it was then
    if operation.capability != "video" or operation.state != "ready" or not operation.asset_id:
        raise JoinRefused("take_not_ready", "This clip is not finished")
    asked_for = operation.request_metadata.get("join") or {}
    if not chosen and asked_for.get("id") != str(join_id):
        raise JoinRefused("take_of_another_join", "This clip was made for another join")
    row = _existing(db, owner_id, item_id, join_id)
    record = row.record
    if record["removed"]:
        return _decision(operation_id, accepted=False)
    if chosen:
        made_from = operation.request_metadata.get("frames")
        fits = _pixels(made_from) == _pixels(record["frames"])
    else:
        fits = asked_for["dependency_digest"] == record["dependency_digest"]
    if not fits:
        return _decision(operation_id, accepted=False, stale=True)
    if record["take_id"] == str(operation_id) and not (chosen and record["stale"]):
        return _decision(operation_id, accepted=True)
    if not chosen and any(asked_for[key] != record[key] for key in ("decision", "take_id")):
        return _decision(operation_id, accepted=False)
    _write(
        db,
        row,
        {
            **record,
            "take_id": str(operation_id),
            "decision": None,
            "baseline_digest": record["dependency_digest"],
            # Only she can say that a reordered join is fine.
            "stale": not chosen and record["stale"] and _marked(record),
        },
    )
    return _decision(operation_id, accepted=True, replaced=record["take_id"] is not None)


def _decision(
    operation_id: uuid.UUID, *, accepted: bool, stale: bool = False, replaced: bool = False
) -> GenerationDecision:
    return GenerationDecision(
        accepted=accepted,
        stale=stale,
        purchase_count=0,
        automatic_purchase=False,
        silent_replacement=False,
        replaced=replaced,
        options=[{"kind": kind} for kind in PIXEL_CHANGE_OPTIONS] if stale else [],
        result_token=str(operation_id),
    )


def _marked(record: dict[str, Any]) -> bool:
    """Stale although its frames are the decided ones, as after a reorder."""
    return record["dependency_digest"] == record["baseline_digest"]


def _pixels(frames: Mapping[str, Any] | None) -> tuple[str, str] | None:
    return frames and (frames["start"]["pixel_hash"], frames["end"]["pixel_hash"])


def _find(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, join_id: uuid.UUID
) -> EffectJoin | None:
    owned_item(db, owner_id, item_id)
    row = db.get(EffectJoin, join_id, populate_existing=True)
    if row is not None and (row.user_id, row.plan_item_id) != (owner_id, item_id):
        raise JoinRefused("join_not_found", "This post has no such join")
    return row


def _existing(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join_id: uuid.UUID,
    expected_version: int | None = None,
) -> EffectJoin:
    row = _find(db, owner_id, item_id, join_id)
    if row is None:
        raise JoinRefused("join_not_found", "This post has no such join")
    if expected_version is not None and row.version != expected_version:
        raise JoinRefused("join_changed", "This join was saved meanwhile")
    return row


def _usable(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    join_id: uuid.UUID,
    expected_version: int,
) -> EffectJoin:
    row = _existing(db, owner_id, item_id, join_id, expected_version)
    if row.record["removed"]:
        raise JoinRefused("join_removed", "This join was removed")
    return row


def _write(
    db: Session, row: EffectJoin, record: dict[str, Any], *, version: int | None = None
) -> SavedJoin:
    """The version is compared in the database, so of two writers one is refused. ``version`` is
    the one ``record`` was made from, for a caller that committed since: ``row`` may be newer."""
    version = version or row.version
    earlier = [*row.earlier, {"version": row.version, "record": row.record}][-MAX_EARLIER:]
    changed = db.execute(
        update(EffectJoin)
        .where(EffectJoin.id == row.id, EffectJoin.version == version)
        .values(version=version + 1, record=record, earlier=earlier)
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        db.rollback()
        raise JoinRefused("join_changed", "This join was saved meanwhile")
    db.commit()
    return _saved(db.get_one(EffectJoin, row.id, populate_existing=True))


def _store(folder: str, frame: ExtractedReferenceFrame) -> FrameInput:
    try:
        picture = store_frame(folder, Path(frame.image_path))
    except (FrameRefused, FileNotFoundError, IsADirectoryError) as exc:
        raise JoinRefused("frame_unusable", "The frame's picture cannot be kept") from exc
    if picture.pixel_hash != frame.pixel_hash:
        raise JoinRefused("frame_changed", "The frame's picture is not the one it names")
    return picture


def _kept_frames(row: EffectJoin | None) -> dict[str, FrameInput]:
    if row is None:
        return {}
    records = [*(old["record"] for old in row.earlier), row.record]
    pictures = (FrameInput(**f) for record in records for f in record["frames"].values())
    return {picture.pixel_hash: picture for picture in pictures}


def _frame_json(frame: ExtractedReferenceFrame) -> dict[str, Any]:
    return {key: value for key, value in asdict(frame).items() if key not in _LOCAL_FIELDS}


def _frame(stored: dict[str, Any]) -> ExtractedReferenceFrame:
    framing = stored["framing"]
    return ExtractedReferenceFrame(
        **{
            **stored,
            "framing": Framing(**framing) if framing else None,
            "color_conversion": ColorConversion(**stored["color_conversion"]),
            **dict.fromkeys(_LOCAL_FIELDS, ""),
        }
    )


def _saved(row: EffectJoin) -> SavedJoin:
    record = row.record
    stale = record["stale"]
    join = JoinRecord(
        join_id=str(row.id),
        start=_frame(record["start"]),
        end=_frame(record["end"]),
        start_range=tuple(record["start_range"]),
        end_range=tuple(record["end_range"]),
        options=[{"kind": kind} for kind in PIXEL_CHANGE_OPTIONS] if stale else [],
        **{
            key: record[key]
            for key in (
                *("start_pts_s", "end_pts_s", "entry", "title", "color_grade", "volume", "stale"),
                *("risks", "dependency_digest", "baseline_digest", "target_aspect"),
            )
        },
    )
    return SavedJoin(
        version=row.version,
        join=join,
        frames=FrameInputs(**{side: FrameInput(**f) for side, f in record["frames"].items()}),
        decision=record["decision"],
        take_id=uuid.UUID(record["take_id"]) if record["take_id"] else None,
        removed=record["removed"],
        earlier_versions=tuple(old["version"] for old in row.earlier),
    )


def _uuid(join_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(join_id)
    except ValueError as exc:
        raise JoinRefused("join_not_found", "A saved join is named by a UUID") from exc


def _folder(owner_id: uuid.UUID, item_id: uuid.UUID, join_id: uuid.UUID) -> str:
    """The shape of a take's folder, which the deletion trigger of migration 0151 queues."""
    return f"users/{owner_id}/plan/{item_id}/pool/{join_id}/"
