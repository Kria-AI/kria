"""KRI-1848 point 2 on a rendered Montage: "No, I didn't mean that. Only make the title red".

TestFlight 2273, thread 8e71ddd0, 2026-12-26: "Daha eğlenceli yap" animated the title and put a
flash after three clips; the correction in the next message only recoloured the title, and the
animation, the flashes and the shorter video stayed without a word. #2863's own tests passed: their
video has no clip rows, or authored ones, and their phone echoes the draft byte for byte.

Failure modes, written before the code:

M1  The first chat edit of a Montage's clips stores no undo record. The undo puts back the same
    clip rows, but the check compared two readings of them: a Montage whose clips were never
    edited reads its clip clock and length off the finished video (planned seconds, the end logo
    included), rows written out read them off the frame grid. No real change, yet "not exact".
M2  The phone sends the staged rows back with the clip's file facts on them (`source_duration_s`,
    media id and kind). Those are not edits; the undo offer must survive them.
M3  The phone sends removed clips after the ones that play (`clips + tombstones`), so an undo of
    "remove the second clip" reads as a hand reorder.
M4  A real hand edit of a clip row after the chat turn still takes the undo away (KRI-1384 F1):
    a trim, a reorder, a restored clip.
M5  A turn whose undo would lose something the creator can see is still not offered.
M6  Undo not on offer and the creator rejects the change just made: the prompt told the copilot to
    make the new change on its own and "say what stays", and the receipt then dropped that
    sentence. The copilot leads with the undo either way; the parse refuses the pair whole.
M7  The receipt names the first four changes it took back and drops the rest without a word.

The only fakes are the copilot model (its JSON goes through the real parser on the real snapshot)
and the render queue. `_echo` rebuilds what the iPhone's `NativeEditorDocument` sends.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.config import settings
from app.database import engine as async_engine
from app.database import sync_session
from app.models import CreatorAgentSession, Job, SoundEffect
from app.routes import generative_jobs as gj
from app.services.phone_rollout import PHONE_GUIDED_SFX_FEATURES
from tests.kria.test_chat_undo_postgres import (  # noqa: F401 - fixtures
    UNDO,
    Copilot,
    _flags,
    _head,
    _record,
    _reply,
    _say,
    _seed_job,
    _seed_runtime_project,
    copilot,
)
from tests.routes._editor_save_matrix import guided_phone_job

BUILD_2273 = 79
FUN = "Daha eğlenceli yap"
NO_ONLY_RED = "Hayır, onu demedim. Sadece başlığı kırmızı yap"
# What the copilot answered in the thread (turns 2399cddc and 3595f031).
FLASHES = {
    "op": "patch_slots",
    "selector": {"slot_indexes": [0, 1, 2]},
    "patch": {"transition_after": "flash", "transition_duration_s": 0.2},
}
FLASHES_OF_THREE = {**FLASHES, "selector": {"slot_indexes": [0, 1]}}
ANIMATE = {
    "op": "patch_text",
    "selector": {"group": "title"},
    "patch": {
        "animation_phases": {
            "entrance": "elasticCondensed",
            "exit": "fade",
            "loop": "bounce",
            "speed": 1,
        }
    },
}
RED = {"op": "patch_text", "selector": {"group": "title"}, "patch": {"color": "#FF0000"}}
REMOVE_SECOND = {"op": "remove_clip", "slot_index": 1}


@pytest.fixture
def montage(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    """A finished phone Montage nobody has edited: cuts off the frame grid, end logo counted."""
    monkeypatch.setattr(settings, "GENERATIVE_TIMELINE_EDITOR_ENABLED", True)
    monkeypatch.setattr(settings, "caption_animation_enabled", True)
    user_id, thread_id, session_id = _seed_runtime_project()
    job_id = _seed_job(user_id, session_id)
    phone, saved, _ = guided_phone_job(monkeypatch, clip_s=3.25)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, "clipTransitions"],
    )
    saved["render_status"] = "ready"
    saved["video_path"] = "generative-jobs/test/output.mp4"
    saved["brand_tail_s"] = 1.6
    saved["duration_s"] = float(saved["duration_s"]) + 1.6
    with sync_session() as db:
        job = db.get(Job, job_id)
        session = db.get(CreatorAgentSession, session_id)
        job.mode = "content_plan"
        job.assembly_plan = phone.assembly_plan
        job.all_candidates = phone.all_candidates
        session.target_variant_id = "guided_story"
        session.target_generation_id = "first"
        db.commit()
    return user_id, thread_id, job_id


def _saved_rows(job_id: Any) -> list[dict[str, Any]]:
    """The clip rows the editor opens with (`GET .../timeline`)."""
    with sync_session() as db:
        job = db.get(Job, job_id)
        return gj.dispatch_get_timeline(job, "guided_story", sign_url=lambda *_: "")["slots"]


def _clean(sid: str) -> dict[str, Any]:
    """An editor nobody touched: the phone always encodes ``remove_music``."""
    return {"base_generation": "first", "client_state_id": sid, "lanes": {"remove_music": False}}


def _echo(head: dict[str, Any], job_id: Any, sid: str) -> dict[str, Any]:
    """The editor state an iPhone sends after staging ``head`` and touching nothing.

    `NativeEditorDocument`: a staged clip row is laid over the editor's own richer row
    (`mergedTimeline`), clips are written before removed ones (`clips + tombstones`), and the
    fields a slot always has are encoded even when empty (`encodeSlot`)."""
    payload = head["snap"]["editor_payload"]
    lanes = {"remove_music": False, "text_elements": copy.deepcopy(payload["text_elements"])}
    if payload.get("timeline_slots") is not None:
        own = {row["slot_id"]: row for row in _saved_rows(job_id)}
        rows = []
        for staged in payload["timeline_slots"]:
            row = {**own.get(staged["slot_id"], {}), **staged}
            for key in ("duration_beats", "transition_duration_s", "parent_segment_id"):
                row.setdefault(key, None)
            rows.append({**row, "media_kind": "video"})
        lanes["timeline_slots"] = [r for r in rows if not r.get("removed")] + [
            r for r in rows if r.get("removed")
        ]
    return {
        "base_generation": "first",
        "client_state_id": sid,
        "draft_revision": head["rev"],
        "lanes": json.loads(json.dumps(lanes)),
    }


def _title(draft: dict[str, Any]) -> dict[str, Any]:
    rows = draft["snap"]["editor_payload"]["text_elements"]
    return next(row for row in rows if row["id"] == "guided-title")


def _cuts(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [
        (r["slot_id"], r["in_s"], r["duration_s"], r["transition_after"], bool(r.get("removed")))
        for r in rows
    ]


def _playing(draft: dict[str, Any]) -> list[tuple[Any, ...]]:
    rows = draft["snap"]["editor_payload"]["timeline_slots"]
    return [cut for cut in _cuts(rows) if not cut[-1]]


@pytest.mark.asyncio
async def test_the_rejected_change_is_undone_and_the_title_made_red_in_one_turn(
    copilot: Copilot,  # noqa: F811
    montage: tuple[Any, Any, Any],
) -> None:
    user_id, thread_id, job_id = montage
    before = _cuts(_saved_rows(job_id))
    copilot.answers = {FUN: [FLASHES, ANIMATE], NO_ONLY_RED: [UNDO, RED]}
    try:
        await _say(user_id, thread_id, FUN, _clean("s0"), protocol=BUILD_2273)
        fun = _head(thread_id)
        rows = fun["snap"]["editor_payload"]["timeline_slots"]
        assert [r["transition_after"] for r in rows] == ["flash", "flash", "flash", "cut"]
        assert _title(fun)["animation_phases"]["entrance"] == "elasticCondensed"
        assert _record(fun["id"]) is not None, "M1: the first clip edit can be undone from chat"

        await _say(user_id, thread_id, NO_ONLY_RED, _echo(fun, job_id, "s1"), protocol=BUILD_2273)
        assert copilot.snapshots[NO_ONLY_RED].get("history_state") == {
            "can_undo_last_turn": True
        }, "M2: the phone's own echo is not a hand edit"
        done = _head(thread_id)
        assert _cuts(done["snap"]["editor_payload"]["timeline_slots"]) == before, "no flash left"
        title = _title(done)
        assert title["color"] == "#FF0000"
        assert (title.get("animation_phases") or {}).get("entrance") != "elasticCondensed"
        assert (title.get("animation_phases") or {}).get("loop") != "bounce"
        reply = _reply(thread_id)
        assert reply.event_type == "draft_applied"
        assert reply.content.startswith("I undid my last change ("), reply.content
        assert "Then: " in reply.content and "red" in reply.content, reply.content
    finally:
        await async_engine.dispose()


# TestFlight 2273, thread 8e71ddd0: the undone turn changed the title four times over and added
# three sound effects. The receipt named the title and stopped after four.
BUSY_TITLE = {
    "op": "patch_text",
    "selector": {"group": "title"},
    "patch": {"color": "#FFD600", "font_family": "Bebas Neue", "size_px": 150, "position": "top"},
}
POPS = [
    {"op": "add_sfx", "effect_id": "undo-pop", "at_s": at, "gain": 1.0} for at in (0.5, 2.0, 4.0)
]


@pytest.fixture
def pop_in_the_library(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(settings, "sound_effects_enabled", True)
    monkeypatch.setattr(settings, "phone_guided_sfx_enabled", True)
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        [*settings.phone_render_verified_features, *PHONE_GUIDED_SFX_FEATURES],
    )
    with sync_session() as db:
        db.merge(
            SoundEffect(
                id="undo-pop",
                name="Pop",
                audio_gcs_path="sound-effects/undo-pop/audio.m4a",
                duration_s=0.4,
                status="ready",
                published_at=datetime.now(UTC),
            )
        )
        db.commit()
    yield
    with sync_session() as db:
        db.delete(db.get(SoundEffect, "undo-pop"))
        db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("then", [[], [RED]], ids=["undo_alone", "undo_and_red"])
async def test_the_receipt_names_every_change_the_undo_took_back(
    copilot: Copilot,  # noqa: F811
    montage: tuple[Any, Any, Any],
    pop_in_the_library: None,
    then: list[dict[str, Any]],
) -> None:
    """M7: a receipt that stops after four changes says nothing of the rest."""
    user_id, thread_id, job_id = montage
    copilot.answers = {FUN: [BUSY_TITLE, FLASHES, *POPS], NO_ONLY_RED: [UNDO, *then]}
    try:
        await _say(user_id, thread_id, FUN, _clean("s0"), protocol=BUILD_2273)
        fun = _head(thread_id)
        assert len(fun["snap"]["editor_payload"]["sound_effects"]) == 3, _reply(thread_id).content

        state = _echo(fun, job_id, "s1")
        state["lanes"]["sound_effects"] = fun["snap"]["editor_payload"]["sound_effects"]
        await _say(user_id, thread_id, NO_ONLY_RED, state, protocol=BUILD_2273)
        done = _head(thread_id)
        assert not done["snap"]["editor_payload"].get("sound_effects")
        undone = _reply(thread_id).content.partition("Then: ")[0]
        assert "transition" in undone, undone
        assert "3 sound effects" in undone, undone
    finally:
        await async_engine.dispose()


# M1: every way chat can touch a clip as the FIRST edit of a Montage, then "undo that".
_FIRST_EDITS = {
    "flash": [FLASHES],
    "remove": [REMOVE_SECOND],
    "reorder": [{"op": "reorder_clip", "from_index": 0, "to_index": 2}],
    "trim": [{"op": "set_clip_duration", "slot_index": 1, "duration_s": 2.0}],
    "remove_and_title": [REMOVE_SECOND, RED],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_FIRST_EDITS))
async def test_the_first_clip_edit_of_a_montage_is_undone_exactly(
    copilot: Copilot,  # noqa: F811
    montage: tuple[Any, Any, Any],
    name: str,
) -> None:
    user_id, thread_id, job_id = montage
    before = _cuts(_saved_rows(job_id))
    copilot.answers = {"Change my clips": _FIRST_EDITS[name], "Undo that": [UNDO]}
    try:
        await _say(user_id, thread_id, "Change my clips", _clean("s0"), protocol=BUILD_2273)
        made = _head(thread_id)
        assert _cuts(made["snap"]["editor_payload"]["timeline_slots"]) != before
        assert _record(made["id"]) is not None, "M1"

        await _say(user_id, thread_id, "Undo that", _echo(made, job_id, "s1"), protocol=BUILD_2273)
        assert copilot.snapshots["Undo that"].get("history_state") == {
            "can_undo_last_turn": True
        }, "M2/M3: the phone's own echo is not a hand edit"
        undone = _head(thread_id)
        assert undone["rev"] > made["rev"]
        assert _cuts(undone["snap"]["editor_payload"]["timeline_slots"]) == before
        assert _title(undone).get("color") != "#FF0000"
        assert _reply(thread_id).content.startswith("I undid my last change")
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_a_correction_takes_back_only_the_last_of_two_clip_edits(
    copilot: Copilot,  # noqa: F811
    montage: tuple[Any, Any, Any],
) -> None:
    """The second edit starts from the rows the phone sent back, removed clip last."""
    user_id, thread_id, job_id = montage
    copilot.answers = {
        "Drop the second clip": [REMOVE_SECOND],
        FUN: [FLASHES_OF_THREE, ANIMATE],
        NO_ONLY_RED: [UNDO, RED],
    }
    try:
        await _say(user_id, thread_id, "Drop the second clip", _clean("s0"), protocol=BUILD_2273)
        dropped = _head(thread_id)
        kept = _playing(dropped)
        assert len(kept) == 3
        await _say(user_id, thread_id, FUN, _echo(dropped, job_id, "s1"), protocol=BUILD_2273)
        fun = _head(thread_id)
        assert _playing(fun) != kept, _reply(thread_id).content
        await _say(user_id, thread_id, NO_ONLY_RED, _echo(fun, job_id, "s2"), protocol=BUILD_2273)
        done = _head(thread_id)
        assert _playing(done) == kept, _reply(thread_id).content
        assert _title(done)["color"] == "#FF0000"
        assert _reply(thread_id).content.startswith("I undid my last change (")
    finally:
        await async_engine.dispose()


def _trimmed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows[0]["duration_s"] = 2.0
    return rows


def _swapped(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [rows[1], rows[0], *rows[2:]]


def _restored(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**row, "removed": False} for row in rows]


def _cut_again(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows[0].update(transition_after="crossfade", transition_duration_s=0.3)
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize("by_hand", [_trimmed, _swapped, _restored, _cut_again])
async def test_a_clip_edited_by_hand_since_takes_the_whole_correction_away(
    copilot: Copilot,  # noqa: F811
    montage: tuple[Any, Any, Any],
    by_hand: Any,
) -> None:
    """M4 + M6: the undo would overwrite the hand edit, so it is not on offer, and the change
    does not land on top of the rejected one either. The reply says both."""
    user_id, thread_id, job_id = montage
    copilot.answers = {"Drop the second clip": [REMOVE_SECOND], NO_ONLY_RED: [UNDO, RED]}
    try:
        await _say(user_id, thread_id, "Drop the second clip", _clean("s0"), protocol=BUILD_2273)
        made = _head(thread_id)
        state = _echo(made, job_id, "s1")
        state["lanes"]["timeline_slots"] = by_hand(state["lanes"]["timeline_slots"])

        await _say(user_id, thread_id, NO_ONLY_RED, state, protocol=BUILD_2273)
        assert "history_state" not in copilot.snapshots[NO_ONLY_RED], "M4"
        assert _head(thread_id)["rev"] == made["rev"], "M6: nothing was applied"
        assert _reply(thread_id).content.startswith(
            "I can't undo my last change from chat right now, so I left everything as it was"
        ), _reply(thread_id).content
    finally:
        await async_engine.dispose()


def test_a_clip_setting_put_back_to_its_default_by_hand_is_an_edit() -> None:
    """M4: the saved video has the flash and chat kept it; the creator set it to a cut. Dropping
    defaults before comparing (as KRI-1883's compare does) reads that as untouched."""
    from app.services.kria_editor_undo import _unedited

    row = {"slot_id": "a", "clip_index": 0, "in_s": 0.0, "duration_s": 3.0}
    wrote = {"timeline_slots": [{**row, "transition_after": "flash", "removed": False}]}
    echo = {"timeline_slots": [{**wrote["timeline_slots"][0], "source_duration_s": 6.0}]}
    by_hand = {"timeline_slots": [{**row, "transition_after": "cut", "removed": False}]}
    assert _unedited("timeline_slots", echo, wrote)
    assert not _unedited("timeline_slots", by_hand, wrote)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["undo_not_on_offer", "change_lost"])
async def test_a_refused_correction_is_not_asked_again_in_halves(
    copilot: Copilot,  # noqa: F811
    montage: tuple[Any, Any, Any],
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    """M6: a repair round (KRI-1387) re-asks for the rejected op alone. Its answer is no longer
    an undo with a change, so the new change landed on top of the rejected one."""
    user_id, thread_id, job_id = montage
    asked: list[Any] = []

    def run(agent: EditCopilotAgent, input: Any, **_: Any) -> Any:  # noqa: ANN401
        if input.repair is None:
            return Copilot.run(copilot, agent, input)
        asked.append(input.repair)
        answer = {"intent": "edit", "confidence": 0.95, "needs_clarification": False}
        ops = [{**RED, "repairs": "r1"}]
        return agent.parse(json.dumps({**answer, "reply": "Done.", "ops": ops}), input)

    monkeypatch.setattr(copilot, "run", run)
    wrong = {**RED, "patch": {"color": "not a colour"}}
    change = RED if first == "undo_not_on_offer" else wrong
    copilot.answers = {"Drop the second clip": [REMOVE_SECOND], NO_ONLY_RED: [UNDO, change]}
    try:
        await _say(user_id, thread_id, "Drop the second clip", _clean("s0"), protocol=BUILD_2273)
        made = _head(thread_id)
        state = _echo(made, job_id, "s1")
        if first == "undo_not_on_offer":
            state["lanes"]["timeline_slots"] = _trimmed(state["lanes"]["timeline_slots"])
        await _say(user_id, thread_id, NO_ONLY_RED, state, protocol=BUILD_2273)
        assert _head(thread_id)["rev"] == made["rev"], _reply(thread_id).content
        assert "left everything as it was" in _reply(thread_id).content, _reply(thread_id).content
        assert not asked
    finally:
        await async_engine.dispose()


def _seal_first_edit(job_id: Any, damage: Any = None) -> dict[str, Any] | None:
    """`seal` on the thread's first turn over the real job, with its record damaged or not."""
    from app.services import kria_editor_undo as undo
    from app.services.kria_editor_ops import (
        compile_editor_ops,
        editor_payload_dump,
        merge_editor_draft,
        resolve_editor_base,
    )

    animate = {**ANIMATE, "target_ids": ["guided-title"], "expected_count": 1}
    with sync_session() as db:
        job = db.get(Job, job_id)
        saved = job.assembly_plan["variants"][0]
        base = resolve_editor_base(job, saved, None)
        compiled = compile_editor_ops(job, base.projected, [FLASHES, animate])
        data = editor_payload_dump(compiled.payload)
        record = undo.chat_record(
            data,
            compiled.before,
            turn_id="t",
            base_job_id=str(job_id),
            timeline_rebase=compiled.timeline_rebase,
        )
        assert record is not None
        if damage is not None:
            damage(record)
        return undo.seal(
            record,
            job=job,
            saved=saved,
            prior=base.prior_payload,
            written=merge_editor_draft(base.prior_payload, data),
            before=compiled.before,
            changes=compiled.changes,
        )


def _slot_rows(record: dict[str, Any]) -> list[dict[str, Any]]:
    return next(
        lanes["timeline_slots"]["value"]
        for lanes in record["sections"].values()
        if "timeline_slots" in lanes
    )


def _loses_a_cut(record: dict[str, Any]) -> None:
    _slot_rows(record)[0]["transition_after"] = "flash"


def _loses_a_moment(record: dict[str, Any]) -> None:
    _slot_rows(record)[1]["in_s"] += 0.5


def _loses_a_clip(record: dict[str, Any]) -> None:
    _slot_rows(record).pop()


@pytest.mark.parametrize("damage", [_loses_a_cut, _loses_a_moment, _loses_a_clip])
def test_an_undo_that_would_lose_something_is_still_not_offered(
    montage: tuple[Any, Any, Any], damage: Any
) -> None:
    _, _, job_id = montage
    assert _seal_first_edit(job_id) is not None, "the exact record is offered"
    assert _seal_first_edit(job_id, damage) is None, "M5"


def test_the_prompt_never_keeps_a_rejected_change_silently() -> None:
    """M6: the copilot asks for both and the parse refuses them whole (``correction_no_undo``)."""
    snapshot = {"allowed_op_families": ["text", "clip"], "text_bars": [], "slots": []}
    prompt = EditCopilotAgent(None).render_prompt(
        EditCopilotInput(utterance="x", prior_turns=[], variant_snapshot=snapshot)
    )
    rule = prompt.split("CORRECTIONS:", 1)[1].split("\n", 1)[0]
    assert "undo_last_edit FIRST" in rule
    assert "HISTORY STATE is absent" in rule and "refuses them together" in rule
