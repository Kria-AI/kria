"""Chat undo on the phone path (KRI-1384): "undo that" puts back what the last chat turn changed.

A committed chat edit turn stores the pre-turn value of every lane it changed: the KRI-442
restore record (``plan_review.build_restore_record``) over every section, on the draft's own
execution (``result["plan_review_before"]``). It is marked undoable from chat (``chat_undo``)
only when replaying it over the turn's own draft gives back exactly the editor the creator had
before the turn (``seal``), so a lane the record cannot restore never becomes a partial undo.

Undo is offered (``undo_point``) only while the head draft is still that turn's draft, built on
the variant's current render, and the editor the turn arrives with still holds what the chat
wrote in every lane and row the undo would restore. A hand edit to one of those, a Save, a
re-plan, another chat turn or an earlier undo (an undo turn stores no record) takes the offer
away. The point rides on the projected variant (``POINT_KEY``, never persisted), so the
snapshot (``history_state``), the copilot's family and the compile all read one value.

The phone shows the result only from protocol ``chat_undo_min_client_protocol``: an older build
keeps a staged chat lane that a newer head returns to the saved value.

KRI-1848: "No, not that. Make the title yellow" is one turn. An undo bundle may carry more ops
after its single, leading ``undo_last_edit``: the last turn's lanes are put back, then the rest
compile on the undone editor, as ONE draft and one receipt ("I undid ... Then: ..."). Either part
failing refuses the whole turn. When the copilot undoes on its own is its call (it undoes only
when the creator clearly rejects the change it just made); this module keeps the offer rule.
"""

from __future__ import annotations

import copy
import dataclasses
from typing import Any

import structlog

from app.kria import plan_review
from app.kria.plan_contract import SCOPABLE_SECTIONS
from app.kria.reply_language import say
from app.routes.generative_jobs import EditorCommitRequest, variant_render_baseline
from app.services import effect_groups
from app.services.kria_editor_ops import (
    CompiledEditorDraft,
    EditorStateReplyError,
    _DraftState,
    _variant_slots,
    _variant_split_sections,
    build_editor_snapshot,
    compile_editor_ops,
    editor_payload_dump,
    merge_editor_draft,
    project_editor_draft,
)
from app.services.kria_editor_ops_diff import (
    EditorDiff,
    describe_diff,
    diff_compiled_state,
    snapshot_before,
)

UNDO_OP = "undo_last_edit"
POINT_KEY = "_kria_chat_undo"
RECORD_KEY = plan_review.restore_result_key()
MARK = "chat_undo"
_ROW_LANES = ("text_elements", "caption_cues")
# Lanes `merge_editor_draft` merges key by key, so restoring one is per key, deletes included.
_KEYED_LANES = ("caption_meta", "mix")
# Keys of a commit payload that are not edits (`kria_editor_ops._NOT_EDIT_KEYS` plus Save
# bookkeeping a compiled payload always carries).
_NOT_LANES = frozenset(
    {
        "base_generation",
        "copilot_receipt_ids",
        "accepted_suggestion_ids",
        "retry_guided_revision",
        "guided_revision",
        "guided_revision_number",
        "editor_state_version",
        "learning_temporary",
        "deletions",
        "sections",
        "remove_music",
        # A record is kept whole under the mark (`seal`), not lane by lane.
        effect_groups.KEY,
    }
)
_MISSING = object()
log = structlog.get_logger()


@dataclasses.dataclass(frozen=True)
class CompiledUndo(CompiledEditorDraft):
    """An undo's compile. ``draft`` is the editor payload it writes: the merge of ``payload``
    over the current draft, minus the keys the record deletes. The commit stores it as is."""

    draft: dict[str, Any] = dataclasses.field(default_factory=dict)
    # KRI-1848: what the undo alone put back, and what the ops after it then changed (None for
    # an undo on its own). ``diff`` is the turn's whole change, current editor -> written draft.
    undone_diff: EditorDiff | None = None
    then_diff: EditorDiff | None = None


class ChatUndoUnavailable(EditorStateReplyError):
    """The last chat turn can no longer be undone from chat; nothing was changed."""

    def __init__(self, reply: str) -> None:
        super().__init__(reply)
        self.reply = reply


def unavailable_reply() -> str:
    return say(
        en=(
            "I can't undo that from chat: the edit changed after my last change, or that "
            "change can't be put back exactly. Nothing was changed. Use Undo in the editor, "
            "or tell me what to change back."
        ),
        tr=(
            "Bunu sohbetten geri alamıyorum: son değişikliğimden sonra düzenleme değişti ya da "
            "o değişiklik tam olarak geri getirilemiyor. Hiçbir şey değişmedi. Editördeki Geri "
            "Al'ı kullan ya da neyi eski haline getireyim, söyle."
        ),
    )


def is_undo_bundle(ops: list[dict[str, Any]]) -> bool:
    return any(str(op.get("op") or "") == UNDO_OP for op in ops)


def _norm(value: Any) -> Any:  # noqa: ANN401
    """Value equality across JSON round trips: no nulls, no float noise, key order ignored."""
    if isinstance(value, dict):
        return {str(k): _norm(v) for k, v in value.items() if v is not None}
    if isinstance(value, list | tuple):
        return [_norm(v) for v in value]
    if isinstance(value, float):
        return round(value, 6)
    return value


def _edit_lanes(payload: dict[str, Any]) -> set[str]:
    lanes = {key for key in payload if key not in _NOT_LANES}
    if payload.get("remove_music") is True:
        lanes.add("music_track_id")
    return lanes


def _music(payload: dict[str, Any]) -> Any:  # noqa: ANN401
    if payload.get("remove_music") is True:
        return None
    return payload.get("music_track_id", _MISSING)


def _lane(payload: dict[str, Any], lane: str) -> Any:  # noqa: ANN401
    return _music(payload) if lane == "music_track_id" else payload.get(lane, _MISSING)


def _pre_turn(lane: str, prior: dict[str, Any], before: dict[str, Any]) -> Any:  # noqa: ANN401
    """What the creator had in ``lane`` before the turn: their unsaved value, else the saved one."""
    if lane in ("caption_meta", "mix"):
        return {**(before.get(lane) or {}), **(prior.get(lane) or {})}
    mine = _lane(prior, lane)
    return before.get(lane, _MISSING) if mine is _MISSING else mine


def _ordered(rows: list[dict[str, Any]], order: list[str]) -> list[dict[str, Any]]:
    """Rows the record put back return to their pre-turn place; others keep theirs, after."""
    rank = {rid: index for index, rid in enumerate(order)}
    known = sorted(
        (row for row in rows if isinstance(row, dict) and str(row.get("id")) in rank),
        key=lambda row: rank[str(row.get("id"))],
    )
    rest = [row for row in rows if not (isinstance(row, dict) and str(row.get("id")) in rank)]
    return known + rest


def _replay(
    record: dict[str, Any], current: dict[str, Any], base_generation: str
) -> tuple[EditorCommitRequest, dict[str, Any]]:
    """The commit that puts ``record`` back over ``current``, and the draft it writes.

    A commit's None means "leave it", so the merge alone cannot take a ``caption_meta`` or
    ``mix`` key away. A key the record holds as None had no value before the turn, so the
    draft drops it. The merge also keeps every chat song key and never un-removes the song,
    so the record's ``user_song`` (the creator's whole section) replaces the chat's."""
    lanes: dict[str, Any] = {}
    flat = copy.deepcopy(current)
    for section in plan_review.record_sections(record):
        section_lanes, _ = plan_review.restore_section(record, section, flat)
        lanes.update(section_lanes)
        flat.update(section_lanes)
    for lane, ids in ((record.get(MARK) or {}).get("order") or {}).items():
        if isinstance(lanes.get(lane), list):
            lanes[lane] = _ordered(lanes[lane], ids)
    request = EditorCommitRequest.model_validate({"base_generation": base_generation, **lanes})
    restored = editor_payload_dump(request)
    draft = merge_editor_draft(current, restored)
    replaced: dict[str, Any] = {}
    for lane in _KEYED_LANES:
        gone = {k for k, v in (lanes.get(lane) or {}).items() if v is None}
        if gone and isinstance(draft.get(lane), dict):
            replaced[lane] = {k: v for k, v in draft[lane].items() if k not in gone}
    if "user_song" in restored:
        replaced["user_song"] = restored["user_song"]
    for lane, value in replaced.items():
        draft[lane] = value
        if isinstance(draft.get("sections"), dict) and lane in draft["sections"]:
            draft["sections"] = {**draft["sections"], lane: copy.deepcopy(value)}
    if groups := (record.get(MARK) or {}).get("groups"):
        draft = effect_groups.with_groups(draft, copy.deepcopy(groups))
    return request, draft


def _canon(lane: str, value: Any) -> Any:  # noqa: ANN401
    """``value`` as the Save would persist it: through the commit schema, defaults filled in.

    Pre-turn rows read off the variant lack defaults the replayed (validated) rows carry, so
    raw equality calls an exact restore different. A value the schema rejects compares raw."""
    if value is _MISSING:
        return _MISSING
    try:
        dumped = editor_payload_dump(
            EditorCommitRequest.model_validate({"base_generation": "", lane: value})
        )
    except Exception:  # noqa: BLE001 - not a commit value; raw equality decides
        return _norm(value)
    return _norm(dumped.get(lane))


def _same(lane: str, want: Any, got: Any) -> bool:  # noqa: ANN401
    """``got`` holds the creator's pre-turn ``want`` (for a keyed lane: every key ``want`` has)."""
    if want is _MISSING or got is _MISSING:
        return False
    if lane in _KEYED_LANES and isinstance(want, dict):
        got = {k: got.get(k) for k in want} if isinstance(got, dict) else got
    return _canon(lane, want) == _canon(lane, got)


def _groups(job: Any, saved: dict[str, Any], payload: dict[str, Any]) -> list[Any]:  # noqa: ANN401
    """The moments of the edit whose draft is ``payload``, as its rows tell them."""
    if not effect_groups.standing(payload, saved):
        return []
    edit = project_editor_draft(saved, effect_groups.whole_edit(payload), job)
    return _norm(
        effect_groups.settled(edit.get(effect_groups.KEY) or [], effect_groups.variant_rows(edit))
    )


def _visible(
    job: Any,  # noqa: ANN401
    saved: dict[str, Any],
    payload: dict[str, Any],
    *,
    clock: bool = True,
) -> Any:  # noqa: ANN401
    """The editor as the copilot sees it with ``payload`` over the saved variant; without
    ``clock``, everything but when each clip plays and how long the video is."""
    edit = project_editor_draft(saved, effect_groups.whole_edit(payload), job)
    seen = build_editor_snapshot(job, edit)
    if not clock:
        for key in ("total_duration_s", "remaining_duration_s"):
            seen.pop(key, None)
        for slot in seen["slots"]:
            slot.pop("output_start_s", None)
            slot.pop("output_end_s", None)
    return _norm(seen)


def chat_record(
    data: dict[str, Any],
    before: dict[str, Any],
    *,
    turn_id: str,
    base_job_id: str,
    timeline_rebase: dict[str, tuple[Any, Any]] | None = None,
    clip_bar_ids: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """The KRI-442 restore record of an unscoped turn: every section it changed. None when it
    cannot be built: the edit still commits, it just cannot be undone from chat."""
    try:
        return plan_review.build_restore_record(
            data,
            before,
            list(SCOPABLE_SECTIONS),
            turn_id=turn_id,
            base_job_id=base_job_id,
            timeline_rebase=timeline_rebase,
            clip_bar_ids=clip_bar_ids,
        )
    except Exception:  # noqa: BLE001 - undo is optional; the chat edit must never fail on it
        log.warning("kria_chat_undo_record_failed", turn_id=turn_id, exc_info=True)
        return None


def seal(
    record: dict[str, Any] | None,
    *,
    job: Any,  # noqa: ANN401
    saved: dict[str, Any],
    prior: dict[str, Any],
    written: dict[str, Any],
    before: dict[str, Any],
    changes: list[str],
) -> dict[str, Any] | None:
    """``record`` marked undoable from chat, or None when undoing it would not be exact.

    ``prior`` is the flat editor payload the turn was built on, ``written`` the draft it
    committed and ``before`` the compiler's pre-op lanes. The check replays the undo exactly as
    the compile will (``_replay``) over ``written`` and requires every lane the turn changed, as
    the Save would persist it, and the editor as the copilot sees it, to equal what the creator
    had before. A turn that changed no lane has nothing to undo.
    """
    if not isinstance(record, dict):
        return None
    try:
        groups = _groups(job, saved, prior)
        moment = groups != _groups(job, saved, written)
    except Exception:  # noqa: BLE001 - undo is optional; the chat edit must never fail on it
        return None
    if not (moment or plan_review.record_sections(record)):
        return None
    lanes = _edit_lanes(
        {
            k: v
            for k, v in written.items()
            if k not in prior or _norm(prior[k]) != _norm(v) or k == "remove_music"
        }
    )
    if not moment and all(
        _same(lane, _pre_turn(lane, prior, before), _lane(written, lane)) for lane in lanes
    ):
        return None
    order = {
        lane: [str(row.get("id")) for row in pre if isinstance(row, dict)]
        for lane in _ROW_LANES
        if lane in lanes and isinstance(pre := _pre_turn(lane, prior, before), list)
    }
    mark = {"v": 1, "changes": list(changes)[:3], "order": order}
    if moment:
        mark["groups"] = copy.deepcopy(effect_groups.standing(prior, saved))
    marked = {**record, MARK: mark}
    try:
        _, undone = _replay(marked, written, str(written.get("base_generation") or ""))
    except Exception:  # noqa: BLE001 - an unreplayable record is simply not offered
        return None
    if not all(_same(lane, _pre_turn(lane, prior, before), _lane(undone, lane)) for lane in lanes):
        return None
    # KRI-1848: clips nobody has edited have no rows in the draft, so their times and the length
    # are read off the finished video (planned seconds, the end logo counted). The undo writes the
    # same clips out as rows, which are timed on the frame grid. The rows are compared above; the
    # two clocks never agree, and that is not a difference the creator can see.
    clock = "timeline_slots" not in lanes or prior.get("timeline_slots") is not None
    try:
        if _visible(job, saved, undone, clock=clock) != _visible(job, saved, prior, clock=clock):
            return None
        if moment and _groups(job, saved, undone) != groups:
            return None
    except Exception:  # noqa: BLE001
        return None
    return marked


def _unedited(lane: str, current: dict[str, Any], written: dict[str, Any]) -> bool:
    """``lane`` still holds what the chat turn wrote, as the phone sends it back.

    KRI-1848: the phone lays the chat's clip rows over its own and lists removed clips after the
    ones that play, so they return with file facts on them (``source_duration_s``) and maybe in
    another order. Neither is an edit, so clip rows compare as the Save would persist them, with
    defaults filled in: a flash set back to a cut by hand is an edit.
    """
    mine, wrote = _lane(current, lane), _lane(written, lane)
    if _norm(mine) == _norm(wrote):
        return True
    if lane != "timeline_slots" or not (isinstance(mine, list) and isinstance(wrote, list)):
        return False
    return _canon(lane, _removed_last(mine)) == _canon(lane, _removed_last(wrote))


def _removed_last(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: bool(row.get("removed")))


def _untouched(record: dict[str, Any], current: dict[str, Any], written: dict[str, Any]) -> bool:
    """Every lane and row the undo would restore still holds what the chat turn wrote."""
    if (record.get(MARK) or {}).get("groups") and _norm(
        effect_groups.payload_groups(current)
    ) != _norm(effect_groups.payload_groups(written)):
        return False
    for lanes in (record.get("sections") or {}).values():
        for lane, spec in lanes.items():
            if "rows" in spec:
                mine = plan_review._row_map(current.get(lane))  # noqa: SLF001
                wrote = plan_review._row_map(written.get(lane))  # noqa: SLF001
                if mine is None or wrote is None:
                    return False
                if any(_norm(mine.get(rid)) != _norm(wrote.get(rid)) for rid in spec["rows"]):
                    return False
            elif lane in ("caption_meta", "mix") and set(spec) == {"value"}:
                mine, wrote = current.get(lane) or {}, written.get(lane) or {}
                if any(_norm(mine.get(k)) != _norm(wrote.get(k)) for k in spec["value"]):
                    return False
            elif not _unedited(lane, current, written):
                return False
    return True


def undo_point(
    head: Any,  # noqa: ANN401
    result: dict[str, Any] | None,
    *,
    job: Any,  # noqa: ANN401
    variant: dict[str, Any],
    source: str,
    prior: dict[str, Any],
    client_state: Any,  # noqa: ANN401
    client_protocol: int | None,
) -> dict[str, Any] | None:
    """What an undo of the last chat turn would restore, or None when it is not on offer.

    ``variant`` is the saved render; ``source``/``prior`` are the turn's ``EditorBase``: the head
    draft, or the editor's unsaved state (``client_state``) over the saved render. The head must
    be the chat turn's own draft on this render; an editor state must have staged that very draft
    and still hold what it wrote.
    """
    from app.config import settings  # noqa: PLC0415
    from app.kria.editor_head import payload_current  # noqa: PLC0415

    if client_protocol is None or client_protocol < settings.chat_undo_min_client_protocol:
        return None
    record = (result or {}).get(RECORD_KEY) if isinstance(result, dict) else None
    if (
        head is None
        or not isinstance(record, dict)
        or not isinstance(record.get(MARK), dict)
        or head.base_job_id != job.id
        or not payload_current(job, variant, head)
        or source not in ("head", "client_state")
    ):
        return None
    written = ((head.snapshot_json or {}).get("editor_payload")) or {}
    if not isinstance(written, dict):
        return None
    if source == "client_state" and (
        getattr(client_state, "draft_revision", None) != head.draft_revision
        or not _untouched(record, prior, written)
    ):
        return None
    return {
        "turn_id": record.get("turn_id"),
        "record": copy.deepcopy(record),
        "current": copy.deepcopy(prior),
        "changes": list(record[MARK].get("changes") or []),
    }


def attach(projected: dict[str, Any], point: dict[str, Any] | None) -> None:
    if point is not None:
        projected[POINT_KEY] = point


def available(variant: dict[str, Any]) -> bool:
    return isinstance(variant.get(POINT_KEY), dict)


def _state(job: Any, projected: dict[str, Any]) -> _DraftState:  # noqa: ANN401
    from app.agents._schemas.text_element import resolve_narrated_storyboard_rows  # noqa: PLC0415

    def rows(key: str) -> list[dict[str, Any]]:
        return copy.deepcopy([r for r in projected.get(key) or [] if isinstance(r, dict)])

    text = copy.deepcopy(
        [
            r
            for r in resolve_narrated_storyboard_rows(projected.get("text_elements"))
            if isinstance(r, dict)
        ]
    )
    return _DraftState(
        job=job,
        variant=projected,
        text=text,
        text_bars=list(text),
        captions=rows("caption_cues"),
        camera_effects=rows("camera_effects"),
        sound_effects=rows("sound_effects"),
        slots=_variant_slots(projected, job),
        base_generation=variant_render_baseline(projected),
        media_overlays=rows("media_overlays"),
        phone_timed_cards=rows("phone_timed_cards"),
        split_screen_sections=_variant_split_sections(projected),
        effect_groups=copy.deepcopy(projected.get(effect_groups.KEY) or []),
    )


def _diff(
    job: Any,  # noqa: ANN401
    variant: dict[str, Any],
    data: dict[str, Any],
    request: EditorCommitRequest,
    draft: dict[str, Any],
) -> tuple[EditorDiff, list[dict[str, Any]]]:
    from app.services.kria_editor_ops_text import compute_text_diff  # noqa: PLC0415

    after = _state(job, project_editor_draft(variant, data, job))
    after.changed = set(_edit_lanes(data))
    after.effect_groups = copy.deepcopy(effect_groups.standing(draft, variant))
    if request.mix is not None:
        after.mix_level = request.mix.music_level
        after.original_level = request.mix.original_level
    after.music_track_id = request.music_track_id
    after.remove_music = request.remove_music
    after.title = request.title
    if request.caption_meta is not None:
        after.caption_patch = {
            k: v
            for k, v in request.caption_meta.model_dump(exclude_none=True).items()
            if k != "font_set"
        }
    text_diff = compute_text_diff(job, variant, after.text) if "text_elements" in data else []
    try:
        diff = diff_compiled_state(
            job, variant, snapshot_before(_state(job, variant)), after, text_diff, [UNDO_OP]
        )
    except Exception:  # noqa: BLE001 - receipts only; never block the undo
        diff = EditorDiff(unavailable=True)
    return diff, text_diff


def compile_undo(
    job: Any,  # noqa: ANN401
    variant: dict[str, Any],
    ops: list[dict[str, Any]],
    *,
    preserve_text: bool = False,
    pool_assets: Any = None,  # noqa: ANN401
    creator_words: str = "",
) -> CompiledEditorDraft:
    """The draft that puts back the last chat turn's lanes over the editor's current state, then
    applies the ops after the undo, if any (KRI-1848)."""
    rest = ops[1:]
    if str(ops[0].get("op") or "") != UNDO_OP or is_undo_bundle(rest):
        raise ChatUndoUnavailable(
            say(
                en="An undo has to come first, and only once. Nothing was changed.",
                tr="Geri alma en başta ve yalnızca bir kez olmalı. Hiçbir şey değişmedi.",
            )
        )
    point = variant.get(POINT_KEY)
    if not isinstance(point, dict):
        raise ChatUndoUnavailable(unavailable_reply())
    request, draft = _replay(point["record"], point["current"], variant_render_baseline(variant))
    data = editor_payload_dump(request)
    lanes = sorted(_edit_lanes(data))
    if not lanes and not point["record"][MARK].get("groups"):
        raise ChatUndoUnavailable(unavailable_reply())
    diff, text_diff = _diff(job, variant, data, request, draft)
    undone = "; ".join(point.get("changes") or []) or say(
        en="your last change", tr="son değişikliğin"
    )
    changes = [say(en="Undid: {what}", tr="Geri alındı: {what}", what=undone)]
    if not rest:
        return CompiledUndo(
            payload=request,
            changes=changes,
            text_diff=text_diff,
            diff=diff,
            before=_before(point["current"], lanes),
            draft=draft,
        )
    # The rest compile on the editor as the undo leaves it; a refusal there refuses the turn.
    undone_variant = project_editor_draft(
        {k: v for k, v in variant.items() if k != POINT_KEY}, effect_groups.whole_edit(draft), job
    )
    then = compile_editor_ops(
        job,
        undone_variant,
        rest,
        preserve_text=preserve_text,
        pool_assets=pool_assets,
        creator_words=creator_words,
    )
    if not isinstance(then.payload, EditorCommitRequest):
        raise ChatUndoUnavailable(
            say(
                en="That change can't follow an undo in the same message. Nothing was changed.",
                tr="Bu değişiklik aynı mesajda bir geri almanın ardından yapılamıyor. "
                "Hiçbir şey değişmedi.",
            )
        )
    then_data = editor_payload_dump(then.payload)
    written = merge_editor_draft(draft, then_data)
    combined = merge_editor_draft(data, then_data)
    # An undo turn is never section-scoped (`plan_review.NEVER_IN_SCOPE`), so the merge's
    # sections overlay is draft bookkeeping, not part of the commit.
    combined.pop("sections", None)
    payload = EditorCommitRequest.model_validate(combined)
    total, total_text = _diff(job, variant, editor_payload_dump(payload), payload, written)
    return CompiledUndo(
        payload=payload,
        changes=[*changes, *then.changes],
        text_diff=total_text,
        diff=total,
        before=_before(point["current"], sorted({*lanes, *_edit_lanes(then_data)})),
        timeline_rebase=then.timeline_rebase,
        canonical_duration_s=then.canonical_duration_s,
        draft=written,
        undone_diff=diff,
        then_diff=then.diff,
    )


def _before(current: dict[str, Any], lanes: list[str]) -> dict[str, Any]:
    out = {}
    for lane in lanes:
        value = _lane(current, lane)
        out[lane] = None if value is _MISSING else copy.deepcopy(value)
    return out


_UNDO_REPLY = "I undid my last change ({what}). Save when you're happy with it."
_UNDO_REPLY_TR = "Son değişikliğimi geri aldım ({what}). Memnun kaldığında kaydet."
_UNDO_THEN_REPLY = "I undid my last change ({what}). Then: {then}. Save when you're happy with it."
_UNDO_THEN_REPLY_TR = (
    "Son değişikliğimi geri aldım ({what}). Ardından: {then}. Memnun kaldığında kaydet."
)


def _phrases(diff: EditorDiff | None) -> list[str]:
    if diff is None or diff.unavailable:
        return []
    # KRI-1848: every change is named; the default stops after four and says nothing of the rest.
    return describe_diff(diff.entries, live_text_count=diff.live_text_count, limit=None)


def undo_reply(compiled: CompiledEditorDraft, unmet: list[dict[str, Any]] | tuple[()] = ()) -> str:
    """The receipt of an undo turn: what it put back, in the diff's words when it has them, then
    what the ops after the undo changed (KRI-1848), and any part of the ask that was not done."""
    undone = compiled.undone_diff if isinstance(compiled, CompiledUndo) else None
    phrases = _phrases(undone if undone is not None else compiled.diff)
    then_diff = compiled.then_diff if isinstance(compiled, CompiledUndo) else None
    what = "; ".join(phrases) if phrases else "; ".join(compiled.changes[:1])
    if then_diff is None:
        text = say(en=_UNDO_REPLY, tr=_UNDO_REPLY_TR, what=what)
    else:
        then = "; ".join(_phrases(then_diff)) or "; ".join(compiled.changes[1:])
        text = say(en=_UNDO_THEN_REPLY, tr=_UNDO_THEN_REPLY_TR, what=what, then=then)
    # KRI-1848: an ask the copilot dropped (a refused op) is said, never silently lost.
    for item in list(unmet)[:3]:
        request = " ".join(str(item.get("request") or "").split())[:160]
        if request:
            text += "\n" + say(
                en="I didn't do this part: {request}.",
                tr="Bu kısmı yapmadım: {request}.",
                request=request,
            )
    return text


def is_undo_receipt(text: str) -> bool:
    """Whether a stored reply is an undo turn's receipt (`undo_reply`), in any reply language."""
    from app.kria.copy_catalog import translate  # noqa: PLC0415
    from app.kria.reply_language import CATALOG_REPLY_LANGUAGES  # noqa: PLC0415

    templates = {
        _UNDO_REPLY,
        _UNDO_REPLY_TR,
        _UNDO_THEN_REPLY,
        _UNDO_THEN_REPLY_TR,
        *(translate(language, _UNDO_REPLY) for language in CATALOG_REPLY_LANGUAGES),
        *(translate(language, _UNDO_THEN_REPLY) for language in CATALOG_REPLY_LANGUAGES),
    }
    return any(template and text.startswith(template.split("{what}")[0]) for template in templates)
