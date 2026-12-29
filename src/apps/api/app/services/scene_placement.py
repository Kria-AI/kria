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

import copy
import dataclasses
import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db_locks import acquire_locked_rows_sync
from app.models import CreationThread, CreatorAgentSession, CreatorEditDraft, Job, PlanItem
from app.pipeline.phone_scene_segments import is_segment_row
from app.services import punchline
from app.services.scene_host import SceneHost, scene_host

BUSY: Literal["busy"] = "busy"
# A word within this of a removal's edges is held by it (the cut is made between words).
_WORD_EPS = 1e-3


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
    host: SceneHost = "talking"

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
    """The creator's open Talking or Voiceover edit of ``item_id`` (`scene_host`). ``lock``
    takes the item and job rows."""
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
    host = scene_host(variant, job)
    if variant is None or host is None:
        raise PlacementRefused("not_editable")
    return Editable(thread, item, job, variant, host)


def _head(db: Session, ed: Editable, *, lock: bool) -> CreatorEditDraft | None:
    statement = select(CreatorEditDraft).where(
        CreatorEditDraft.item_id == ed.item.id,
        CreatorEditDraft.variant_key == ed.variant_key,
        CreatorEditDraft.is_head.is_(True),
    )
    return db.scalar(statement.with_for_update() if lock else statement)


def projected(db: Session, ed: Editable, head: CreatorEditDraft | None = None) -> Any:
    """The edit as a chat turn would see it now: the saved variant with the fresh head over it."""
    head = head if head is not None else _head(db, ed, lock=False)
    return edit_base(
        ed.job,
        ed.variant,
        head if head is not None and head.base_job_id == ed.job.id else None,
        ed.host,
    )


def edit_base(job: Any, variant: dict[str, Any], head: Any, host: SceneHost, **client: Any) -> Any:
    """`resolve_editor_base` with the cards the editor shows (``client``: the phone's unsaved
    state, as it takes it). A never-Saved Voiceover edit keeps its cards in the pinned recipe
    only, and the editor read derives them from it, so a scene draft keeps them and is placed
    around them."""
    from app.services.kria_editor_ops import resolve_editor_base  # noqa: PLC0415
    from app.services.phone_subtitled_editor import (  # noqa: PLC0415
        project_phone_subtitled_editor_sections,
    )

    base = resolve_editor_base(job, variant, head, **client)
    if host == "voiceover" and "media_overlays" not in base.projected:
        rows = (
            project_phone_subtitled_editor_sections(job.assembly_plan or {}, variant) or {}
        ).get("media_overlays")
        base.projected["media_overlays"] = [
            dict(row) for row in rows or [] if isinstance(row, dict)
        ]
    return base


def card_windows(edit: dict[str, Any]) -> list[tuple[float, float]]:
    """Every card's window, on top of the video or full screen: a Save refuses a full-screen card
    that overlaps any other card (``overlay_apply.validate_fullscreen_constraints``)."""
    from app.services.overlay_generation import occupied_intervals  # noqa: PLC0415

    return [
        (float(row["start_s"]), float(row["end_s"]))
        for row in occupied_intervals(edit)
        if row["kind"] == "media_overlays"
    ]


@dataclass(frozen=True)
class Clock:
    """The scene set's one clock (KRI-1773): the speech clock, the video's seconds with each pause
    (KRI-1715) folded to its point. Up to the first pause it is the video's own clock, and a cover
    never runs across a pause, so a scene's length on it is its length in the video; a pause placed
    while a scene renders moves no window on it.

    Her words are on the original take (``overlay_transcript``). The speaker's cleanup cut
    (``keep``) took seconds out of it, so `words` moves them onto the speech clock once, without
    the ones it removed; the cards and every placement are on the video, and `to_video` and
    `to_speech` cross the pauses."""

    keep: tuple[tuple[float, float], ...]
    pauses: tuple[Any, ...]

    def plays(self, start_s: float, end_s: float) -> bool:
        """Whether the video plays a word said ``start_s``..``end_s`` on the take: not when one
        removal holds it whole (`silence_cut.remap_words`), such as a repeat's first try."""
        if not self.keep:
            return True
        edges = [-math.inf, *(t for segment in self.keep for t in segment), math.inf]
        return not any(
            gap_end - gap_start > _WORD_EPS
            and start_s >= gap_start - _WORD_EPS
            and end_s <= gap_end + _WORD_EPS
            for gap_start, gap_end in zip(edges[::2], edges[1::2], strict=True)
        )

    def speech(self, take_s: float) -> float:
        """A second of the original take on the speech clock; a removed second is its seam."""
        from app.pipeline.phone_scene_segments import cut_time  # noqa: PLC0415

        return cut_time(take_s, self.keep) if self.keep else take_s

    def words(self, words: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
        """``words`` (``text``, ``start_s``, ``end_s`` on the take) the video plays, on the speech
        clock: the scene set never quotes, measures or designs on a word the cut removed."""
        return tuple(
            {**word, "start_s": self.speech(word["start_s"]), "end_s": self.speech(word["end_s"])}
            for word in words
            if self.plays(word["start_s"], word["end_s"])
        )

    def to_video(self, speech_s: float) -> float:
        from app.pipeline.phone_scene_segments import video_time  # noqa: PLC0415

        return video_time(speech_s, self.pauses)

    def to_speech(self, video_s: float) -> float:
        from app.pipeline.phone_scene_segments import take_time  # noqa: PLC0415

        return take_time(video_s, self.pauses)

    def taken(self, windows: list[tuple[float, float]]) -> list[tuple[float, float]]:
        """``windows`` (video seconds) on the speech clock, and each pause as a sliver there: no
        cover may run across a pause."""
        from app.agents.editor_ops_v2.scene_segments import pause_windows  # noqa: PLC0415

        taken = [(self.to_speech(a), self.to_speech(b)) for a, b in windows]
        taken += [
            (self.to_speech(a) - 0.05, self.to_speech(a) + 0.05)
            for a, _ in pause_windows(list(self.pauses))
        ]
        return sorted((max(0.0, a), b) for a, b in taken if b > a)


def clock(ed: Editable, edit: dict[str, Any]) -> Clock:
    from app.agents.editor_ops_v2.scene_segments import edit_pauses  # noqa: PLC0415
    from app.pipeline.phone_subtitled_plan import (  # noqa: PLC0415
        additional_speakers_from_recipe,
        speaker_binding_from_recipe,
    )
    from app.services.phone_editor import _previous_keep_segments  # noqa: PLC0415
    from app.services.phone_sources import (  # noqa: PLC0415
        PHONE_SOURCES_FIELD,
        PhoneSourceBinding,
    )
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415

    if ed.host != "talking":
        # A Voiceover edit's words are already on the video's clock (`scene_host.voiceover_take`)
        # and nothing pauses it; a Montage has no words and its scenes are clips.
        return Clock(keep=(), pauses=())
    plan = ed.job.assembly_plan or {}
    recipe = _pinned_recipe(plan, ed.variant_key)
    keep: tuple[tuple[float, float], ...] = ()
    if recipe is not None:
        bindings = tuple(
            PhoneSourceBinding.model_validate(row) for row in plan.get(PHONE_SOURCES_FIELD) or []
        )
        try:
            speaker = speaker_binding_from_recipe(recipe, bindings)
        except ValueError:
            speaker = None
        # With more than one take the words run on past the first take's kept seconds, which a
        # cut map would clamp: such an edit keeps the take's seconds as they are (no scene pauses
        # it, `blocked_lanes`).
        if speaker is not None and not additional_speakers_from_recipe(recipe, bindings):
            keep = tuple(_previous_keep_segments(recipe, speaker.render_asset().id) or ())
    rows = [r for r in edit.get("media_overlays") or [] if isinstance(r, dict)]
    return Clock(keep=keep, pauses=tuple(edit_pauses(edit, rows)))


def recording(ed: Editable, edit: dict[str, Any]) -> tuple[punchline.Piece, ...]:
    """The parts of a Talking edit's recording the video plays, and when (KRI-1826)."""
    from app.services.phone_sources import (  # noqa: PLC0415
        PHONE_SOURCES_FIELD,
        PhoneSourceBinding,
    )
    from app.services.phone_subtitled_editor import _pinned_recipe  # noqa: PLC0415

    if ed.variant.get("editor_timeline_mode") == "authored":
        plan = ed.job.assembly_plan or {}
        recipe = _pinned_recipe(plan, ed.variant_key)
        sources = plan.get(PHONE_SOURCES_FIELD) or []
        if recipe is None or not sources:
            return ()
        speaker = PhoneSourceBinding.model_validate(sources[0]).render_asset().id
        return punchline.pieces_of_track(recipe, speaker, "authored")
    now = clock(ed, edit)
    return punchline.pieces(now.keep, now.pauses)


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
    """The draft after the chat's own ops. The compiler holds every card the ops touch to the
    Save's own full-screen rule (`overlay_apply.validate_fullscreen_constraints`, KRI-1731), so a
    draft the Save would refuse is never written."""
    from app.services.effect_group_edits import ChildRefused  # noqa: PLC0415
    from app.services.kria_editor_ops import (  # noqa: PLC0415
        KriaEditorOpError,
        compile_editor_ops,
        editor_payload_dump,
        merge_editor_draft,
    )

    try:
        compiled = compile_editor_ops(ed.job, base.projected, ops, pool_assets=pool)
    except ChildRefused:
        raise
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


# Runs in the transaction of a new draft revision, with the card it wrote (None: taken out).
OnWrite = Callable[[dict[str, Any] | None], None]


class SegmentNotPossible(Exception):
    """The take cannot pause for this scene here; place it as a cover instead."""


def place(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    asset_id: uuid.UUID,
    start_s: float,
    end_s: float,
    segment: bool = False,
    clip: bool = False,
    group: str | None = None,
    on_write: OnWrite | None = None,
) -> str | Literal["busy"]:
    """The id of the card that shows ``asset_id``: full screen over ``start_s``..``end_s``, or,
    with ``segment``, as its own part of the video with the take paused at ``start_s``
    (KRI-1715; `SegmentNotPossible` when the edit cannot pause for it). Both are seconds on the
    speech clock (`Clock`), the clock the scene's words were quoted and designed on. ``clip``: the
    asset is a cutaway's take (`services.cutaways`), which chat's own pool does not offer.
    ``group``: the take is a joke of that group (`services.punchline`), and both seconds are the
    video's own."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services import generated_overlay_pool  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    pool = generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(
            db, ed.item.id, owner_id, ids=(asset_id,) if clip else ()
        )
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
    on_video = clock(ed, base.projected)
    if segment:
        op = {
            "op": "add_scene_segment",
            "asset_id": str(asset_id),
            "at_s": on_video.to_video(start_s),
        }
        try:
            payload = _compile(ed, base, [op], pool)
        except PlacementRefused as exc:
            db.rollback()
            raise SegmentNotPossible(str(exc)) from None
    else:
        op = {
            "op": "add_overlay",
            "asset_id": str(asset_id),
            "start_s": start_s if group else on_video.to_video(start_s),
            "end_s": end_s if group else on_video.to_video(end_s),
        }
        payload = _compile(ed, base, [op], pool)
    card = _card_showing(payload, asset.gcs_path)
    if card is None:
        raise PlacementRefused("placement_refused", "the editor did not place the scene")
    if group:
        card["effect_group_id"] = group
    label = (
        _thread_say(ed.thread, en="Added a clip", tr="Klip eklendi")
        if clip
        else _thread_say(ed.thread, en="Added a scene", tr="Sahne eklendi")
    )
    _write(db, ed, head, payload, label)
    if on_write is not None:
        on_write(card)
    db.commit()
    return str(card["id"])


def _placed_clip(ed: Editable, edit: dict[str, Any], key: str) -> bool:
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415

    return any(
        row.get("slot_id") == key and not row.get("removed") for row in _variant_slots(edit, ed.job)
    )


def _scene_binding(db: Session, ed: Editable, asset_id: uuid.UUID) -> Any:
    """The scene's Visuals receipt, made the way the editor's own admission makes one (the
    bytes read back and probed). Slow storage I/O: never under the row locks."""
    from app.database import sync_session  # noqa: PLC0415
    from app.models import PlanItemAsset  # noqa: PLC0415
    from app.services.phone_visuals import bind_phone_visual_assets  # noqa: PLC0415

    asset = db.get(PlanItemAsset, asset_id)
    if (
        asset is None
        or asset.plan_item_id != ed.item.id
        or asset.user_id != ed.job.user_id
        or asset.kind != "video"
    ):
        raise PlacementRefused("placement_refused", "the scene is not in the creator's Visuals")
    pins = {str(asset.id): ("video", asset.gcs_path, str(asset.gcs_generation or ""))}
    try:
        return bind_phone_visual_assets(sync_session, job_id=str(ed.job.id), pins=pins)[0]
    except ValueError as exc:
        raise PlacementRefused("placement_refused", str(exc)) from None


def _admitted(ed: Editable, binding: Any, receipt: dict[str, Any]) -> Editable:
    """The edit with the scene admitted as a scene clip source, written on the locked job."""
    from sqlalchemy.orm.attributes import flag_modified  # noqa: PLC0415

    from app.services.scene_clips import admit  # noqa: PLC0415

    plan = copy.deepcopy(ed.job.assembly_plan or {})
    try:
        variant = admit(ed.job, plan, ed.variant_key, binding, receipt)
    except ValueError as exc:
        raise PlacementRefused("placement_refused", str(exc)) from None
    ed.job.assembly_plan = plan
    flag_modified(ed.job, "assembly_plan")
    return dataclasses.replace(ed, variant=variant)


def place_clip(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, asset_id: uuid.UUID
) -> str | Literal["busy"]:
    """The id of the clip that plays ``asset_id`` in the creator's Montage (KRI-1717): admitted
    as an editor source and inserted whole, in one new draft revision, at the next room
    (`scene_clips.next_index`). A clip that already plays it IS the placement, so a repeated poll
    writes nothing. ``no_room``: every boundary is taken or beside a scene."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services import generated_overlay_pool  # noqa: PLC0415
    from app.services import scene_clips as clips  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415
    from app.services.kria_editor_ops import KriaEditorOpError  # noqa: PLC0415

    key = clips.slot_id(asset_id)
    ed = editable(db, owner_id, item_id, lock=False)
    if _placed_clip(ed, projected(db, ed).projected, key):
        db.rollback()
        return key
    admitted = str(asset_id) in clips.scene_sources(ed.variant)
    binding = None if admitted else _scene_binding(db, ed, asset_id)
    db.rollback()

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    if _placed_clip(ed, base.projected, key):
        db.rollback()
        return key
    pool = generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(db, ed.item.id, owner_id, ids=(asset_id,))
    )
    if (asset := pool.get(str(asset_id))) is None or asset.kind != "scene":
        raise PlacementRefused("placement_refused", "the scene is not in the creator's Visuals")
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    if blocked := clips.blocked_lanes(ed.job, base.projected):
        raise PlacementRefused("placement_refused", f"the video has {', '.join(blocked)}")
    try:
        slots = clips.timeline(ed.job, base.projected)
    except KriaEditorOpError as exc:
        raise PlacementRefused("placement_refused", str(exc)) from None
    scenes = clips.scene_sources(base.projected)
    at = clips.next_index([slot.media_id in scenes for slot in slots])
    if at is None:
        raise PlacementRefused("no_room", "every place for a scene is taken")
    if str(asset_id) not in scenes:
        # Admission rows are append-only, so a scene seen admitted stays admitted.
        at_s = 0.0 if at == 0 else slots[at - 1].end_s
        ed = _admitted(ed, binding, clips.length_receipt(ed, base.projected, at_s, binding))
        base = projected(db, ed, head)
    op = {"op": "add_scene_clip", "asset_id": str(asset_id), "at_index": at}
    payload = _compile(ed, base, [op], pool)
    _write(db, ed, head, payload, _thread_say(ed.thread, en="Added a scene", tr="Sahne eklendi"))
    db.commit()
    return key


def _card_index(edit: dict[str, Any], card_id: str) -> int | None:
    rows = edit.get("media_overlays") or []
    return next(
        (i for i, row in enumerate(rows) if isinstance(row, dict) and row.get("id") == card_id),
        None,
    )


def card_window(
    db: Session, owner_id: uuid.UUID, item_id: uuid.UUID, *, card_id: str
) -> tuple[float, float, str, float | None]:
    """Where the card plays now, on the speech clock (`Clock`: the clock of the words it shows and
    of the scene designed for them), the file it shows and where in that file it starts (its
    ``clip_trim_start_s``, None when never trimmed), as the creator last left it in the draft
    (KRI-1713, KRI-1870). A scene that plays as its own part (KRI-1715) cannot be changed in
    place, so it is refused before anything is paid for: the swap would desync the pause from the
    new scene's length. A scene clip of a Montage (KRI-1717) is refused the same way: every later
    clip and the song would move with a new length."""
    ed = editable(db, owner_id, item_id, lock=False)
    if ed.host == "montage":
        raise PlacementRefused(
            "placement_refused", "a scene that is a clip of the video is not changed"
        )
    edit = projected(db, ed).projected
    index = _card_index(edit, card_id)
    if index is None:
        raise PlacementRefused("scene_gone", "the scene is no longer in the edit")
    card = edit["media_overlays"][index]
    if is_segment_row(card):
        raise PlacementRefused("placement_refused", "a scene that pauses the take is not changed")
    on_speech = clock(ed, edit)
    trim = card.get("clip_trim_start_s")
    return (
        on_speech.to_speech(float(card["start_s"])),
        on_speech.to_speech(float(card["end_s"])),
        str(card.get("src_gcs_path") or ""),
        float(trim) if trim is not None else None,
    )


def replace(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    card_id: str,
    from_asset_id: uuid.UUID | None,
    to_asset_id: uuid.UUID,
    length_s: float | None = None,
    undo: bool = False,
    clip: bool = False,
    from_path: str | None = None,
    trim_start_s: float | None = None,
    group: str | None = None,
    on_write: OnWrite | None = None,
) -> str | Literal["busy"]:
    """The card ``card_id`` shows ``to_asset_id`` instead of ``from_asset_id`` in its own window
    (KRI-1713). A card that already shows it is the replacement, so a repeated poll writes
    nothing; a card gone or showing anything else is refused (``scene_gone``). ``from_path`` names
    the file instead, for a clip whose Visual may be deleted. ``trim_start_s`` is where in its
    video the card starts, the beginning when not given (0 is the beginning too: it cannot keep
    a trim the card had)."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services import generated_overlay_pool  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    pool = generated_overlay_pool.pool_by_asset_id(
        generated_overlay_pool.load_pool_sync(
            db, ed.item.id, owner_id, ids=tuple(filter(None, (from_asset_id, to_asset_id)))
        )
    )
    before, after = pool.get(str(from_asset_id)), pool.get(str(to_asset_id))
    expected = from_path or (before.gcs_path if before else None)
    if after is None:
        raise PlacementRefused("placement_refused", "the scene is not in the creator's Visuals")
    index = _card_index(base.projected, card_id)
    shown = (
        base.projected["media_overlays"][index].get("src_gcs_path") if index is not None else None
    )
    if shown == after.gcs_path:
        db.rollback()
        return card_id
    if index is None or expected is None or shown != expected:
        raise PlacementRefused("scene_gone", "the scene is no longer in the edit")
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    ops = [{"op": "replace_overlay_media", "overlay_index": index, "asset_id": str(to_asset_id)}]
    if trim_start_s:
        ops[0]["trim_start_s"] = trim_start_s
    if length_s is not None:
        start = float(base.projected["media_overlays"][index]["start_s"])
        ops.append(
            {
                "op": "patch_overlay",
                "overlay_index": index,
                "patch": {"end_s": round(start + length_s, 3)},
            }
        )
    payload = _compile(ed, base, ops, pool)
    if group:
        payload["media_overlays"][index]["effect_group_id"] = group
    if clip:
        label = (
            _thread_say(ed.thread, en="Brought back the earlier clip", tr="Önceki klip geri geldi")
            if undo
            else _thread_say(ed.thread, en="Changed the clip", tr="Klip değiştirildi")
        )
    else:
        label = (
            _thread_say(
                ed.thread, en="Brought back the earlier scene", tr="Önceki sahne geri geldi"
            )
            if undo
            else _thread_say(ed.thread, en="Changed the scene", tr="Sahne değiştirildi")
        )
    _write(db, ed, head, payload, label)
    if on_write is not None:
        on_write(payload["media_overlays"][index])
    db.commit()
    return card_id


def remove(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    card_id: str,
    clip: bool = False,
    group: str | None = None,
    on_write: OnWrite | None = None,
) -> None | Literal["busy"]:
    """Take the card (on a Montage, the scene's clip) out of the draft, with the cue sound of its
    ``group``. A card that is already gone changes nothing."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415
    from app.services.kria_editor_ops import _variant_slots  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    if ed.host == "montage":
        slots = _variant_slots(base.projected, ed.job)
        index = next(
            (
                i
                for i, row in enumerate(slots)
                if row.get("slot_id") == card_id and not row.get("removed")
            ),
            None,
        )
        op = {"op": "remove_clip", "slot_index": index}
    else:
        index = _card_index(base.projected, card_id)
        op = {"op": "remove_overlay", "overlay_index": index}
    if index is None:
        db.rollback()
        return None
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    payload = _compile(ed, base, [op, *_without_cue(ed, base.projected, group)])
    label = (
        _thread_say(ed.thread, en="Took the clip out", tr="Klip çıkarıldı")
        if clip
        else _thread_say(ed.thread, en="Took the scene out", tr="Sahne çıkarıldı")
    )
    _write(db, ed, head, payload, label)
    if on_write is not None:
        on_write(None)
    db.commit()
    return None


def _anchors(ed: Editable) -> dict[str, Any]:
    return (ed.job.assembly_plan or {}).get(punchline.FIELD) or {}


def _without_cue(ed: Editable, edit: dict[str, Any], group: str | None) -> list[dict[str, Any]]:
    """The ops that take out the sounds of ``group``, last first so no index moves."""
    rows = edit.get("sound_effects") or []
    anchors = _anchors(ed) if group else {}
    return [
        {"op": "remove_sfx", "sfx_index": i}
        for i in reversed(range(len(rows)))
        if group
        and punchline.cue_group(rows[i].get("effect_group_id"), rows[i].get("id"), anchors) == group
    ]


def set_cue(
    db: Session,
    owner_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    group: str,
    sound_effect_id: str | None,
) -> None | Literal["busy"]:
    """The cue sound of a joke's card, in place of the one it had; None takes it out. It is an
    ordinary sound of the edit: the creator moves, mutes or removes it without touching the clip."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    ops = _without_cue(ed, base.projected, group)
    if sound_effect_id is not None:
        card = next(
            (
                row
                for row in base.projected.get("media_overlays") or []
                if isinstance(row, dict) and row.get("effect_group_id") == group
            ),
            None,
        )
        if card is None:
            raise PlacementRefused("scene_gone", "the clip is no longer in the edit")
        ops.append(
            {"op": "add_sfx", "effect_id": sound_effect_id, "at_s": card["start_s"], "gain": 1.0}
        )
    if not ops:
        db.rollback()
        return None
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    payload = _compile(ed, base, ops)
    if sound_effect_id is not None:
        cue = payload["sound_effects"][-1]
        cue["effect_group_id"] = group
        _remember_cue(ed.job, group, cue["id"])
        label = _thread_say(ed.thread, en="Added a sound", tr="Ses eklendi")
    else:
        label = _thread_say(ed.thread, en="Took the sound out", tr="Ses çıkarıldı")
    _write(db, ed, head, payload, label)
    db.commit()
    return None


def _remember_cue(job: Job, group: str, cue_id: str) -> None:
    """Every cue the joke had: the draft's own Undo can bring an earlier one back."""
    plan = copy.deepcopy(job.assembly_plan or {})
    anchor = (plan.get(punchline.FIELD) or {}).get(group)
    if anchor is not None:
        anchor["cues"] = [*(anchor.get("cues") or []), cue_id]
        job.assembly_plan = plan


def settle_jokes(db: Session, owner_id: uuid.UUID, item_id: uuid.UUID) -> None | Literal["busy"]:
    """Every joke of the draft inside its room, or out (`punchline.settle`), as a Save would leave
    it. A draft with an unsaved cut waits for that Save: only it knows the new cut."""
    from app.kria.runtime import _thread_say  # noqa: PLC0415
    from app.services.intent_review_fence import thread_busy  # noqa: PLC0415
    from app.services.kria_editor_ops import merge_editor_draft  # noqa: PLC0415

    ed = editable(db, owner_id, item_id, lock=True)
    head = _head(db, ed, lock=True)
    base = projected(db, ed, head)
    edit = base.projected
    if (base.prior_payload or {}).get("timeline_slots"):
        db.rollback()
        return None
    overlays, sounds, changed = punchline.settle_rows(
        edit.get("media_overlays") or [],
        edit.get("sound_effects") or [],
        anchors=_anchors(ed),
        words=punchline.transcript(edit.get("overlay_transcript")),
        cut=recording(ed, edit),
    )
    if not changed:
        db.rollback()
        return None
    if thread_busy(db, ed.thread.id):
        db.rollback()
        return BUSY
    lanes: dict[str, Any] = {"media_overlays": overlays}
    if edit.get("sound_effects"):
        lanes["sound_effects"] = sounds
    payload = merge_editor_draft(base.prior_payload or {}, lanes)
    label = _thread_say(ed.thread, en="Fitted the clip to the words", tr="Klip sözlere uyduruldu")
    _write(db, ed, head, payload, label)
    db.commit()
    return None
