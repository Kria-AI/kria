"""Chat copilot continues on the editor's CURRENT UNSAVED state (no DB).

Product rule: the creator never has to save mid-flow. The turn body may carry
``editor_state``; ONE resolver (``resolve_editor_base``) decides what the planner
snapshot AND the draft compile build on (client state > fresh head > saved variant).
"""

from __future__ import annotations

import copy
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.kria import planner
from app.kria.api_schemas import EDITOR_STATE_MAX_BYTES, EditorStateIn, SubmitTurnBody
from app.kria.runtime import request_digest
from app.services import kria_editor_ops as ops
from app.services.kria_editor_ops import (
    EditorStateStaleError,
    compile_editor_ops,
    merge_editor_draft,
    resolve_editor_base,
)
from tests.kria.test_stale_head_draft import _head, _job, _planner_db, _variant
from tests.services._guided_timeline_fixtures import (
    arm_guided,
    guided_bars,
    guided_job,
    guided_revision,
)


def _state(lanes: dict | None = None, *, base: str = "G2", sid: str = "cs-1") -> EditorStateIn:
    return EditorStateIn.model_validate(
        {"base_generation": base, "client_state_id": sid, "lanes": lanes or {}}
    )


def _bars(variant: dict) -> dict:
    return {row["id"]: row for row in variant["text_elements"]}


# --- contract -------------------------------------------------------------------


def _body(**extra) -> dict:  # noqa: ANN003
    return {"message": "hi", "client_event_id": "e1", "expected_thread_revision": 0, **extra}


def test_empty_lanes_are_valid_and_old_clients_send_no_state() -> None:
    assert SubmitTurnBody(**_body()).editor_state is None
    state = SubmitTurnBody(
        **_body(editor_state={"base_generation": "", "client_state_id": "c", "lanes": {}})
    ).editor_state
    assert state is not None and state.version == 1
    # Present-but-empty lanes serialise as authoritative-empty, not as absent.
    assert state.model_dump(mode="json", exclude_unset=True, exclude_none=True)["lanes"] == {}


@pytest.mark.parametrize(
    "field,value",
    [
        ("copilot_receipt_ids", [str(uuid.uuid4())]),
        ("accepted_suggestion_ids", ["a"]),
        ("retry_guided_revision", True),
        ("guided_revision", {"x": 1}),
        ("guided_revision_number", 2),
    ],
)
def test_save_only_fields_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError, match="Save-only"):
        _state({field: value})


def test_unknown_envelope_keys_and_bad_version_are_rejected() -> None:
    with pytest.raises(ValidationError):
        EditorStateIn.model_validate(
            {"base_generation": "g", "client_state_id": "c", "lanes": {}, "extra": 1}
        )
    with pytest.raises(ValidationError):
        EditorStateIn.model_validate(
            {"version": 2, "base_generation": "g", "client_state_id": "c", "lanes": {}}
        )
    with pytest.raises(ValidationError):
        _state(sid="")
    with pytest.raises(ValidationError):
        _state(sid="x" * 65)


def test_size_cap_and_lane_caps() -> None:
    big = [{"id": f"t{i}", "text": "x" * 2000} for i in range(150)]
    assert len(json.dumps(big)) > EDITOR_STATE_MAX_BYTES
    with pytest.raises(ValidationError, match="at most"):
        _state({"text_elements": big})
    for lane in ("text_elements", "caption_cues", "motion_scenes", "camera_effects"):
        with pytest.raises(ValidationError):
            _state({lane: [{"id": str(i)} for i in range(201)]})


def test_added_clip_carries_its_media_identity_through_the_projection(monkeypatch) -> None:
    """A clip added in the editor is not in the persisted sources; the row names it."""
    job_id = str(uuid.uuid4())
    revision = guided_revision(job_id, count=2)
    job, variant = guided_job(revision, guided_bars(revision), job_id)
    arm_guided(monkeypatch, revision)
    rows = [
        {"slot_id": "s1", "clip_index": 0, "in_s": 0.0, "duration_s": 2.0},
        {"slot_id": "s2", "clip_index": 1, "in_s": 0.0, "duration_s": 2.0},
        {
            "slot_id": None,
            "clip_index": 7,
            "in_s": 0.0,
            "duration_s": 3.0,
            "media_id": "m-new",
            "media_kind": "video",
            "source_duration_s": 9.0,
        },
    ]
    state = _state({"timeline_slots": rows}, base="gen-1")
    base = resolve_editor_base(job, variant, None, state)
    added = base.projected["guided_draft_slots"][-1]
    assert added["media_id"] == "m-new"
    assert added["source_duration_s"] == 9.0
    assert added.get("slot_id") is None  # Save assigns the permanent placement ID


def test_digest_excludes_editor_state() -> None:
    plain = SubmitTurnBody(**_body())
    with_state = SubmitTurnBody(
        **_body(editor_state={"base_generation": "a", "client_state_id": "c1", "lanes": {}})
    )
    other = SubmitTurnBody(
        **_body(editor_state={"base_generation": "b", "client_state_id": "c2", "lanes": {}})
    )
    assert request_digest(plain) == request_digest(with_state) == request_digest(other)
    # Old-client digests are unchanged by the new optional field.
    assert request_digest(plain) != request_digest(SubmitTurnBody(**{**_body(), "message": "yo"}))


# --- resolver ---------------------------------------------------------------------


def _moved(**changes) -> dict:  # noqa: ANN003
    rows = copy.deepcopy(_variant()["text_elements"])
    rows[0].update(x_frac=0.55, y_frac=0.12, **changes)
    rows[1]["text"] = "Creator label"
    return {"text_elements": rows}


def test_fresh_state_wins_over_a_fresher_looking_fresh_head() -> None:
    variant = _variant("G2")
    head = _head("G2")  # same generation: a FRESH head full of other edits
    base = resolve_editor_base(_job(variant), variant, head, _state(_moved()))
    assert base.source == "client_state"
    assert _bars(base.projected)["title"]["x_frac"] == 0.55
    assert _bars(base.projected)["label"]["text"] == "Creator label"
    assert "Stale" not in str(base.prior_payload)
    assert base.prior_payload["base_generation"] == "G2"


def test_head_is_ignored_even_for_empty_lanes_once_the_editor_saw_it() -> None:
    variant = _variant("G2")
    seen = _state({}).model_copy(update={"draft_revision": 3})
    base = resolve_editor_base(_job(variant), variant, _head("G2"), seen)
    assert base.source == "client_state"
    assert _bars(base.projected)["label"]["text"] == "Saved label"
    assert "Stale" not in str(base.projected)


def test_precedence_head_then_variant_without_state() -> None:
    variant = _variant("G2")
    head = resolve_editor_base(_job(variant), variant, _head("G2"), None)
    assert head.source == "head" and _bars(head.projected)["label"]["text"] == "Stale label"
    stale_head = resolve_editor_base(_job(variant), variant, _head("G1"), None)
    assert stale_head.source == "variant" and stale_head.prior_payload == {}
    assert _bars(stale_head.projected)["label"]["text"] == "Saved label"


def test_stale_state_is_never_silently_rebased() -> None:
    variant = _variant("G3")
    with pytest.raises(EditorStateStaleError):
        resolve_editor_base(_job(variant), variant, _head("G3"), _state(_moved(), base="G2"))


def test_malformed_lane_falls_back_instead_of_crashing() -> None:
    variant = _variant("G2")
    bad = {
        "base_generation": "G2",
        "client_state_id": "c",
        "lanes": {"timeline_slots": ["not-a-row"]},
    }
    base = resolve_editor_base(_job(variant), variant, _head("G2"), bad)
    assert base.source == "head"
    assert base.fallback_reason and base.fallback_reason.startswith("client_state_unusable")
    base = resolve_editor_base(_job(variant), variant, None, bad)
    assert base.source == "variant" and base.fallback_reason


# --- KRI-1333: a clean state from an editor that never staged the chat head -------------

# What the phone sends with no unsaved edits: Save defaults it always encodes, no lane.
_IOS_CLEAN_LANES = {"remove_music": False, "editor_state_version": 2}


def _chat_head(revision: int = 7, *, base: str = "G2") -> SimpleNamespace:
    """A runtime-v2 chat draft head as a turn stores it: the client's flat lanes merged with
    the chat's edit, no nested ``sections`` (thread 1894f8d0: rev 7 kept one text)."""
    kept = copy.deepcopy(_variant()["text_elements"][:1])
    kept[0]["text"] = "Chat kept one title"
    return SimpleNamespace(
        draft_revision=revision,
        base_generation_id=base,
        snapshot_json={
            "kind": "editor",
            "editor_payload": {
                **_IOS_CLEAN_LANES,
                "base_generation": base,
                "text_elements": kept,
            },
        },
    )


def _seen(revision: int | None) -> EditorStateIn:
    return EditorStateIn.model_validate(
        {
            "base_generation": "G2",
            "client_state_id": "cs-clean",
            "lanes": _IOS_CLEAN_LANES,
            **({"draft_revision": revision} if revision is not None else {}),
        }
    )


@pytest.mark.parametrize("seen", [None, 5])
def test_clean_state_that_never_staged_the_chat_head_builds_on_the_head(seen) -> None:  # noqa: ANN001
    variant = _variant("G2")
    base = resolve_editor_base(_job(variant), variant, _chat_head(7), _seen(seen))
    assert base.source == "head", "the unsaved chat edits must not be rebuilt from the video"
    assert [row["text"] for row in base.projected["text_elements"]] == ["Chat kept one title"]


def test_clean_state_that_saw_the_chat_head_is_a_deliberate_discard() -> None:
    variant = _variant("G2")
    base = resolve_editor_base(_job(variant), variant, _chat_head(7), _seen(7))
    assert base.source == "client_state"
    assert _bars(base.projected)["label"]["text"] == "Saved label"


def test_clean_state_stays_authoritative_without_unseen_chat_lanes() -> None:
    variant = _variant("G2")
    bootstrap = SimpleNamespace(
        draft_revision=1,
        base_generation_id="G2",
        snapshot_json={
            "kind": "editor",
            "editor_payload": {"base_generation": "G2", "sections": {}},
        },
    )
    for head in (None, bootstrap, _chat_head(7, base="G1")):
        base = resolve_editor_base(_job(variant), variant, head, _seen(None))
        assert base.source == "client_state", head
        assert _bars(base.projected)["label"]["text"] == "Saved label"


def test_unsaved_lanes_stay_authoritative_over_an_unseen_chat_head() -> None:
    """Narrowed by KRI-1883: a lane the creator EDITED stays theirs over a chat head they never
    staged. An untouched staged lane takes the head's value (``test_kri1883_*`` below)."""
    variant = _variant("G2")
    base = resolve_editor_base(_job(variant), variant, _chat_head(7), _state(_moved()))
    assert base.source == "client_state"
    assert _bars(base.projected)["label"]["text"] == "Creator label"
    # The phone staged revision 5 and then moved the title and renamed the label by hand.
    edited = _staged_state(5, _moved()["text_elements"])
    base = resolve_editor_base(
        _job(variant), variant, _chat_head(7), edited, ops.SeenDraft(_payload(_YELLOW))
    )
    assert base.source == "client_state" and base.fallback_reason is None
    assert _bars(base.projected)["label"]["text"] == "Creator label"


# --- KRI-1883: a state behind the head is rebased onto it, lane by lane -------------------
# Rows pin the failure modes listed in test_kri1883_queued_stale_editor_state_postgres.py.


def _rows(**title: object) -> list[dict]:
    rows = copy.deepcopy(_variant()["text_elements"])
    rows[0].update(title)
    return rows


_YELLOW = _rows(color="#FFD60A")
_WHITE = _rows(color="#FFFFFF")


def _payload(rows: list[dict] | None, **lanes: object) -> dict:
    """A kept chat draft's editor payload (flat commit-shaped lanes, as a turn writes it)."""
    return {
        **_IOS_CLEAN_LANES,
        "base_generation": "G2",
        **({"text_elements": rows} if rows is not None else {}),
        **lanes,
    }


def _draft(revision: int, rows: list[dict] | None, *, base: str = "G2", **lanes: object):  # noqa: ANN202
    payload = {**_payload(rows, **lanes), "base_generation": base}
    return SimpleNamespace(
        draft_revision=revision,
        base_generation_id=base,
        snapshot_json={"kind": "editor", "editor_payload": payload},
    )


def _staged_state(revision: int | None, rows: list[dict] | None, *, queued=False, **lanes):  # noqa: ANN001, ANN003, ANN202
    """What the phone sends after staging chat draft ``revision`` (plus any hand edits)."""
    raw = {
        "base_generation": "G2",
        "client_state_id": "cs-staged",
        "lanes": {
            **_IOS_CLEAN_LANES,
            **({"text_elements": rows} if rows is not None else {}),
            **lanes,
        },
        **({"draft_revision": revision} if revision is not None else {}),
    }
    return ops.parse_editor_state(raw, queued=queued)


def _title(base: ops.EditorBase) -> dict:
    return _bars(base.projected)["title"]


def test_kri1883_an_untouched_lane_takes_the_heads_value() -> None:
    """F1/F2: the phone staged yellow (rev 5); the head is white (rev 7)."""
    variant = _variant("G2")
    state = _staged_state(5, _YELLOW, queued=True)
    base = resolve_editor_base(
        _job(variant), variant, _draft(7, _WHITE), state, ops.SeenDraft(_payload(_YELLOW))
    )
    assert base.source == "client_state", "F7: the speech-cut guard and undo keep their branch"
    assert base.fallback_reason == "client_state_rebased_on_head"
    assert _title(base)["color"] == "#FFFFFF"
    assert base.prior_payload["text_elements"] == _WHITE
    assert base.prior_payload["base_generation"] == "G2"


def test_kri1883_a_hand_edit_on_a_lane_the_head_left_alone_survives() -> None:
    """F3: captions and the post title were edited by hand; text was not. Also guards a lane the
    projection never reads (``title``): it must not be mistaken for untouched."""
    variant = _variant("G2")
    cues = [{"id": "c1", "text": "mine", "start_s": 0.0, "end_s": 1.0}]
    state = _staged_state(5, _YELLOW, caption_cues=cues, title="My title")
    base = resolve_editor_base(
        _job(variant), variant, _draft(7, _WHITE), state, ops.SeenDraft(_payload(_YELLOW))
    )
    assert _title(base)["color"] == "#FFFFFF"
    assert base.prior_payload["caption_cues"] == cues
    assert base.prior_payload["title"] == "My title"


def test_kri1883_a_true_conflict_keeps_the_hand_edit() -> None:
    """F4 (D2): the creator moved the title the head also recoloured: theirs wins, whole lane."""
    variant = _variant("G2")
    moved = _rows(color="#FFD60A", x_frac=0.55)
    state = _staged_state(5, moved, queued=True)
    base = resolve_editor_base(
        _job(variant), variant, _draft(7, _WHITE), state, ops.SeenDraft(_payload(_YELLOW))
    )
    assert base.source == "client_state" and base.fallback_reason is None
    assert _title(base)["x_frac"] == 0.55 and _title(base)["color"] == "#FFD60A"


def test_kri1883_a_reencoded_untouched_lane_is_still_untouched() -> None:
    """F10: the phone writes ``role: null`` on a text row it decoded without a role."""
    variant = _variant("G2")
    reencoded = [{**row, "role": None} for row in _YELLOW]
    state = _staged_state(5, reencoded)
    base = resolve_editor_base(
        _job(variant), variant, _draft(7, _WHITE), state, ops.SeenDraft(_payload(_YELLOW))
    )
    assert _title(base)["color"] == "#FFFFFF"


def test_kri1883_a_lane_the_phone_left_at_its_saved_value_is_untouched() -> None:
    """The phone omits a lane equal to the saved video; the kept draft may spell it out."""
    variant = _variant("G2")
    saved = copy.deepcopy(variant["text_elements"])
    state = _staged_state(5, None, title="My title")
    base = resolve_editor_base(
        _job(variant), variant, _draft(7, _WHITE), state, ops.SeenDraft(_payload(saved))
    )
    assert _title(base)["color"] == "#FFFFFF"
    assert base.prior_payload["title"] == "My title"


def test_kri1883_music_track_and_window_move_together() -> None:
    """F11: a hand-moved song window keeps its own track, never the head's track with it."""
    variant = _variant("G2")

    def window(start: float) -> dict:
        return {"start_s": start, "alignment": "preserve_cuts"}

    seen = _payload(_YELLOW, music_track_id="t1", music_window=window(0.0))
    head = _draft(7, _WHITE, music_track_id="t2", music_window=window(1.0))
    moved = _staged_state(5, _YELLOW, music_track_id="t1", music_window=window(4.0))
    base = resolve_editor_base(_job(variant), variant, head, moved, ops.SeenDraft(seen))
    assert base.prior_payload["music_track_id"] == "t1"
    assert base.prior_payload["music_window"] == window(4.0)
    assert _title(base)["color"] == "#FFFFFF"
    untouched = _staged_state(5, _YELLOW, music_track_id="t1", music_window=window(0.0))
    base = resolve_editor_base(_job(variant), variant, head, untouched, ops.SeenDraft(seen))
    assert base.prior_payload["music_track_id"] == "t2"
    assert base.prior_payload["music_window"] == window(1.0)


def test_kri1883_a_lane_only_in_the_bootstrap_sections_is_untouched() -> None:
    """Review: the phone left the post title out (equal to the saved video); the kept draft holds
    it only in its bootstrap ``sections``. The head's chat title must survive the rebase."""
    variant = _variant("G2")
    seen = {**_payload(_YELLOW), "sections": {"title": "Saved title", "text_elements": _WHITE}}
    head = _draft(7, _WHITE, title="Chat title")
    state = _staged_state(5, _YELLOW)
    base = resolve_editor_base(_job(variant), variant, head, state, ops.SeenDraft(seen))
    assert base.prior_payload["title"] == "Chat title"
    assert _title(base)["color"] == "#FFFFFF"


@pytest.mark.parametrize("revision", [5, None])
def test_kri1883_a_missing_seen_draft_pauses_a_queued_turn_that_differs_from_the_head(
    revision,  # noqa: ANN001
) -> None:
    """F5 (D1, #2872 review): the seen draft's body was pruned (rev 5) or the build sent no
    revision, so a lane that differs from the head may be a hand edit or the earlier turn's
    change. A queued turn pauses and asks rather than guess; one whose lanes all match the
    head builds on it; a turn that did not wait keeps the phone's state."""
    variant = _variant("G2")
    job, head = _job(variant), _draft(7, _WHITE)
    caption = [{"text": "Matcha, my way.", "start_s": 0.0, "end_s": 1.5}]
    for differs in (
        _staged_state(revision, _YELLOW, queued=True),
        _staged_state(revision, _WHITE, queued=True, caption_cues=caption),
        _staged_state(revision, _WHITE, queued=True, deletions=[{"kind": "clip", "id": "s0"}]),
    ):
        with pytest.raises(ops.EditorStateUnsavedEditsError) as paused:
            resolve_editor_base(job, variant, head, differs, ops.SeenDraft(None))
        assert paused.value.reply == ops.EDITOR_STATE_UNSAVED_REPLY
    matches = _staged_state(revision, _WHITE, queued=True)
    base = resolve_editor_base(job, variant, head, matches, ops.SeenDraft(None))
    assert base.source == "head"
    assert base.fallback_reason == "client_state_seen_draft_missing"
    assert _title(base)["color"] == "#FFFFFF"
    # A turn that did not wait keeps today's behaviour: the phone's state.
    sent = _staged_state(revision, _YELLOW)
    base = resolve_editor_base(job, variant, head, sent, ops.SeenDraft(None))
    assert base.source == "client_state" and base.fallback_reason is None
    assert _title(base)["color"] == "#FFD60A"


def test_kri1883_a_state_that_staged_the_head_is_byte_identical() -> None:
    """F8: same revision as the head; the seen draft (even a stray one) changes nothing."""
    variant = _variant("G2")
    state = _staged_state(7, _YELLOW, queued=True)
    legacy = resolve_editor_base(_job(variant), variant, _draft(7, _WHITE), state)
    for seen in (None, ops.SeenDraft(_payload(_YELLOW)), ops.SeenDraft(None)):
        base = resolve_editor_base(_job(variant), variant, _draft(7, _WHITE), state, seen)
        assert json.dumps(base, sort_keys=True, default=str) == json.dumps(
            legacy, sort_keys=True, default=str
        )
    assert legacy.source == "client_state" and legacy.fallback_reason is None
    assert _title(legacy)["color"] == "#FFD60A"


def test_kri1883_a_head_from_an_older_render_is_not_rebased_onto() -> None:
    """F12: the head was built on another render; the phone's state stays authoritative."""
    variant = _variant("G2")
    state = _staged_state(5, _YELLOW, queued=True)
    base = resolve_editor_base(
        _job(variant), variant, _draft(7, _WHITE, base="G1"), state, ops.SeenDraft(None)
    )
    assert base.source == "client_state" and _title(base)["color"] == "#FFD60A"


def test_parse_editor_state_tolerates_garbage() -> None:
    assert ops.parse_editor_state(None) is None
    assert ops.parse_editor_state({"nope": 1}) is None
    # Explicit nulls / Save defaults serialised by a naive client are tolerated.
    assert ops.parse_editor_state(_state().model_dump(mode="json")) is not None
    assert ops.editor_state_has_lanes(_state({"text_elements": []})) is True
    assert ops.editor_state_has_lanes(_state({})) is False


# --- planner snapshot ---------------------------------------------------------------


async def _planner_target(monkeypatch, head, state, *, generation="G2", status="ready"):  # noqa: ANN001, ANN202
    variant = _variant(generation)
    variant["render_status"] = status
    job = _job(variant)
    item = SimpleNamespace(id=uuid.uuid4(), current_job_id=job.id)
    session = SimpleNamespace(
        id=uuid.uuid4(),
        plan_item_id=item.id,
        target_job_id=job.id,
        target_variant_id="v1",
        target_generation_id="G1",
    )
    monkeypatch.setattr(planner, "_copilot_clip_context", AsyncMock(return_value=None))
    monkeypatch.setattr(
        planner,
        "build_editor_snapshot",
        lambda _job, v, **_k: {"allowed_op_families": ["text"], "text_bars": v["text_elements"]},
    )
    kwargs = {"editor_state": state} if state is not None else {}
    return await planner._load_editor_target(
        _planner_db(head, session, job), thread_id=uuid.uuid4(), item=item, **kwargs
    )


@pytest.mark.asyncio
async def test_planner_snapshot_is_the_clients_current_state(monkeypatch) -> None:
    target = await _planner_target(monkeypatch, _head("G2"), _state(_moved()))
    bars = {row["id"]: row for row in target.snapshot["text_bars"]}
    assert bars["title"]["x_frac"] == 0.55 and bars["label"]["text"] == "Creator label"


@pytest.mark.asyncio
async def test_planner_stale_state_is_a_guarded_miss_with_the_recovery_reply(monkeypatch) -> None:
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        target = await _planner_target(monkeypatch, None, _state(_moved(), base="G1"))
    assert target is None
    assert planner._editor_target_miss.get() == "editor_state_stale"
    assert planner._editor_target_miss_guarded()
    assert [e["reason"] for e in logs if e["event"] == "kria_editor_target_unavailable"] == [
        "editor_state_stale"
    ]
    reply = planner._editor_target_recovery(SimpleNamespace(manifest_hash="m", context_hash="c"))
    assert reply.plan.turn_value == "recovery"
    assert reply.plan.response == "Your video changed — reopen the editor and try again."


@pytest.mark.asyncio
async def test_render_in_flight_guard_is_skipped_only_for_a_fresh_state(monkeypatch) -> None:
    # No state: the guard stays.
    assert await _planner_target(monkeypatch, None, None, status="rendering") is None
    assert planner._editor_target_miss.get() == "render_in_flight"
    # Fresh state: the snapshot reads only editable lanes, so it can answer.
    target = await _planner_target(monkeypatch, None, _state(_moved()), status="rendering")
    assert target is not None
    # A state built on an older render is still refused.
    assert (
        await _planner_target(monkeypatch, None, _state(_moved(), base="G1"), status="rendering")
        is None
    )
    assert planner._editor_target_miss.get() == "editor_state_stale"


@pytest.mark.asyncio
async def test_speech_cut_with_unsaved_lanes_gets_the_honest_reply(monkeypatch) -> None:
    target = planner._EditorTarget(job_id=uuid.uuid4(), snapshot={}, conversation=[], variant={})
    monkeypatch.setattr(planner, "_load_editor_target", AsyncMock(return_value=target))
    reply = SimpleNamespace(
        ops=[{"op": "apply_speech_cut_candidate", "candidate_id": "c"}],
        outcome="ok",
        reply="cutting",
    )
    monkeypatch.setattr(planner, "run_copilot_turn", AsyncMock(return_value=reply))
    db = SimpleNamespace(rollback=AsyncMock())
    item = SimpleNamespace(id=uuid.uuid4())

    with_lanes = await planner._plan_editor_revision(
        db,
        thread_id=uuid.uuid4(),
        item=item,
        user_message="cut silences",
        editor_state=_state({"text_elements": []}),
    )
    assert with_lanes.mode == "respond" and with_lanes.turn_value == "recovery"
    assert with_lanes.response == "Save your edits first, then I can cut the silences."
    # No unsaved edits (empty lanes) or no state: today's behaviour (a render plan).
    for state in (_state({}), None):
        kw = {"editor_state": state} if state is not None else {}
        plan = await planner._plan_editor_revision(
            db, thread_id=uuid.uuid4(), item=item, user_message="cut silences", **kw
        )
        assert plan.mode == "act"


@pytest.mark.asyncio
async def test_no_state_calls_stay_byte_identical(monkeypatch) -> None:
    """`_load_editor_target` is only handed `editor_state` when there is one."""
    seen: list[dict] = []

    async def load(_db, **kwargs):  # noqa: ANN001, ANN202
        seen.append(kwargs)
        return None

    monkeypatch.setattr(planner, "_load_editor_target", load)
    db = SimpleNamespace(rollback=AsyncMock())
    item = SimpleNamespace(id=uuid.uuid4())
    await planner._plan_editor_revision(db, thread_id=uuid.uuid4(), item=item, user_message="x")
    assert "editor_state" not in seen[0]


# --- the incident, at the API level ---------------------------------------------------


@pytest.fixture
def guided(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "kria_guided_timeline_ops", True, raising=False)
    job_id = str(uuid.uuid4())
    revision = guided_revision(job_id)
    job, variant = guided_job(revision, guided_bars(revision), job_id)
    arm_guided(monkeypatch, revision)
    return job, variant, revision


def _incident_state(variant: dict) -> EditorStateIn:
    """Creator moved the title, edited label m1 and delayed label m2 -- never saved."""
    rows = copy.deepcopy(variant["text_elements"])
    by_id = {row["id"]: row for row in rows}
    by_id["guided-title"].update(x_frac=0.62, y_frac=0.09, size_px=110)
    by_id["clip-label-media-m1"]["text"] = "Rooftop at golden hour"
    by_id["clip-label-media-m2"]["start_s"] = 4.6
    return _state({"text_elements": rows}, base="gen-1", sid="incident")


def test_incident_replay_make_it_15_seconds_keeps_every_unsaved_edit(guided) -> None:
    job, variant, _rev = guided
    base = resolve_editor_base(job, variant, None, _incident_state(variant))
    compiled = compile_editor_ops(
        job,
        base.projected,
        [{"op": "set_total_duration", "target_s": 15, "strategy": "proportional"}],
    )
    staged = merge_editor_draft(
        base.prior_payload, compiled.payload.model_dump(mode="json", exclude_none=True)
    )
    bars = {row["id"]: row for row in staged["text_elements"]}
    assert (bars["guided-title"]["x_frac"], bars["guided-title"]["y_frac"]) == (0.62, 0.09)
    assert bars["guided-title"]["size_px"] == 110
    assert bars["clip-label-media-m1"]["text"] == "Rooftop at golden hour"
    # The delayed label did not snap back to its segment's exact start (4.0 -> 7.5
    # after the stretch): it is still delayed relative to the segment it follows.
    segments = {s.slot_id: s for s in compiled.payload.timeline_slots}
    assert sum(s.duration_s for s in compiled.payload.timeline_slots) == pytest.approx(
        15.0, abs=0.01
    )
    assert bars["clip-label-media-m2"]["start_s"] > 7.5 + 1e-3
    assert segments  # timeline really changed
    assert staged["base_generation"] == "gen-1"


def test_incident_rebase_reads_old_segments_from_the_clients_timeline(guided, monkeypatch) -> None:
    """The user shortened clip 1 in the (unsaved) editor; 'set_total_duration 15' must
    rebase text against THAT timeline, not the saved one."""
    job, variant, _rev = guided
    saved_rows = ops._variant_slots(variant, job)
    client_rows = copy.deepcopy(saved_rows)
    client_rows[0]["duration_s"] = 1.0  # trimmed in the editor, unsaved
    state = _state({"timeline_slots": client_rows}, base="gen-1", sid="tl")
    base = resolve_editor_base(job, variant, None, state)

    import app.services.kria_editor_timeline as timeline

    captured: dict = {}
    real = timeline.rebase_guided_text

    def spy(editor_state, guided_rev, *, text_timing="follow"):  # noqa: ANN001, ANN202
        captured["initial"] = copy.deepcopy(editor_state.initial_slots)
        captured["text_timing"] = text_timing
        return real(editor_state, guided_rev, text_timing=text_timing)

    monkeypatch.setattr(timeline, "rebase_guided_text", spy)
    compile_editor_ops(
        job,
        base.projected,
        [{"op": "set_total_duration", "target_s": 15, "strategy": "proportional"}],
    )
    assert captured["text_timing"] == "preserve_absolute"
    first = captured["initial"][0]
    assert first["duration_s"] == 1.0  # CLIENT timeline, not the saved 2.0
    assert first["output_end_s"] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_planner_snapshot_goes_through_the_resolver(monkeypatch) -> None:
    calls: list[object] = []
    real = planner.resolve_editor_base

    def spy(job, variant, head, state=None, seen=None):  # noqa: ANN001, ANN202
        calls.append(state)
        return real(job, variant, head, state, seen)

    monkeypatch.setattr(planner, "resolve_editor_base", spy)
    state = _state(_moved())
    assert await _planner_target(monkeypatch, None, state) is not None
    assert calls == [state]


@pytest.mark.asyncio
async def test_unsupported_editor_refusal_offers_a_redo_that_routes_to_a_replan(
    monkeypatch,
) -> None:
    """A re-sent request on a limited draft got a dead-end refusal (KRI-473)."""
    target = planner._EditorTarget(job_id=uuid.uuid4(), snapshot={}, conversation=[], variant={})
    monkeypatch.setattr(planner, "_load_editor_target", AsyncMock(return_value=target))
    refusal = "That kind of edit isn't available for this draft yet."
    reply = SimpleNamespace(ops=[], outcome="unsupported", reply=refusal)
    monkeypatch.setattr(planner, "run_copilot_turn", AsyncMock(return_value=reply))
    db = SimpleNamespace(rollback=AsyncMock())
    item = SimpleNamespace(id=uuid.uuid4())

    plan = await planner._plan_editor_revision(
        db, thread_id=uuid.uuid4(), item=item, user_message="same prompt again but longer"
    )
    assert plan.mode == "respond" and plan.turn_value == "recovery"
    assert plan.response.startswith(refusal) and '"redo"' in plan.response

    # Other refusals (and a reply that already carries the offer) are not touched.
    for outcome in ("failed", "stale", "no_effect"):
        reply.outcome = outcome
        plan = await planner._plan_editor_revision(
            db, thread_id=uuid.uuid4(), item=item, user_message="x"
        )
        assert plan.response == refusal
    reply.outcome, reply.reply = "unsupported", plan.response + planner._REDO_OFFER
    plan = await planner._plan_editor_revision(
        db, thread_id=uuid.uuid4(), item=item, user_message="x"
    )
    assert plan.response.count('"redo"') == 1


def test_unsaved_restored_clip_reorder_remains_saveable(monkeypatch) -> None:
    """Restore -> chat move/trim -> real Save validation must retain new-slot semantics."""
    from app.routes.generative_jobs import resolve_timeline_slots_for_edit
    from tests.routes.test_generative_timeline import _arm, _timeline_job

    _arm(monkeypatch)
    job = _timeline_job(beat_grid=[])
    variant = job.assembly_plan["variants"][0]
    variant["render_generation_id"] = "G2"
    rows = [
        {"slot_id": "s1", "clip_index": 0, "in_s": 0.0, "duration_s": 3.0},
        {"slot_id": None, "clip_index": 1, "in_s": 0.0, "duration_s": 3.0},
    ]
    base = resolve_editor_base(job, variant, None, _state({"timeline_slots": rows}))
    compiled = compile_editor_ops(
        job,
        base.projected,
        [
            {"op": "reorder_clip", "from_index": 1, "to_index": 0},
            {"op": "set_clip_in", "slot_index": 1, "in_s": 1.8667},
            {"op": "set_clip_duration", "slot_index": 1, "duration_s": 2.5},
        ],
    )
    saved = resolve_timeline_slots_for_edit(job, variant, compiled.payload.timeline_slots)
    assert [row["clip_index"] for row in saved] == [1, 0]
    assert saved[0]["in_s"] == pytest.approx(1.8667)
    assert saved[0]["duration_s"] == pytest.approx(2.5)
    assert saved[0]["slot_id"] not in {"s1", "s2"}


def test_a_legacy_minted_chat_id_is_a_new_placement_at_save(monkeypatch) -> None:
    """KRI-773: `cs-<state>-<n>` ids (minted by chat before #1698, still inside stored drafts) are
    never real slots. Save reads them as new placements instead of refusing 409 forever."""
    from app.routes.generative_jobs import resolve_timeline_slots_for_edit
    from tests.routes.test_generative_timeline import _arm, _timeline_job

    _arm(monkeypatch)
    job = _timeline_job(beat_grid=[])
    variant = job.assembly_plan["variants"][0]
    variant["render_generation_id"] = "G2"
    base = resolve_editor_base(
        job,
        variant,
        None,
        _state(
            {
                "timeline_slots": [
                    {"slot_id": "cs-cs-1-1", "clip_index": 1, "in_s": 0.0, "duration_s": 3.0}
                ]
            }
        ),
    )
    compiled = compile_editor_ops(
        job,
        base.projected,
        [{"op": "set_clip_duration", "slot_index": 0, "duration_s": 2.5}],
    )
    saved = resolve_timeline_slots_for_edit(job, variant, compiled.payload.timeline_slots)
    assert saved[0]["slot_id"] and not saved[0]["slot_id"].startswith("cs-")


@pytest.mark.parametrize("slot_id", ["unknown-slot", "unified-cut-99", "cs-", "cs-abc"])
def test_chat_does_not_relabel_unknown_existing_slot_as_new(monkeypatch, slot_id) -> None:
    from fastapi import HTTPException

    from app.routes.generative_jobs import resolve_timeline_slots_for_edit
    from tests.routes.test_generative_timeline import _arm, _timeline_job

    _arm(monkeypatch)
    job = _timeline_job(beat_grid=[])
    variant = job.assembly_plan["variants"][0]
    variant["render_generation_id"] = "G2"
    base = resolve_editor_base(
        job,
        variant,
        None,
        _state(
            {
                "timeline_slots": [
                    {"slot_id": slot_id, "clip_index": 1, "in_s": 0.0, "duration_s": 3.0},
                ]
            }
        ),
    )
    compiled = compile_editor_ops(
        job,
        base.projected,
        [
            {"op": "set_clip_duration", "slot_index": 0, "duration_s": 2.5},
        ],
    )
    with pytest.raises(HTTPException) as error:
        resolve_timeline_slots_for_edit(job, variant, compiled.payload.timeline_slots)
    assert error.value.detail["code"] == "TIMELINE_STALE"
