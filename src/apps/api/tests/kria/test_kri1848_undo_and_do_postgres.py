"""KRI-1848 PR C: "No, not that. Only make the title yellow" is one turn: undo, then the change.

Rule (U1, Yasin, 2026-12-19, Tadic's narrower version): Kria undoes its last change on its own
only when the creator clearly rejects that change and no later changes would be lost. The second
half is the existing undo offer (KRI-1384: the head is still that turn's draft and the editor
still holds what it wrote); the first is the copilot's reading, told in the prompt. No word
matching decides it (KRI-667).

Failure modes, written before the code:

C1  "undo + change" is refused as "Undo has to be its own request", so the wrong guess stays and
    the creator must send two messages. Must compile as ONE draft: the last turn's lanes put
    back, then the change applied on top.
C2  The change touches the row the undo restores (the ticket's title): the undo must restore the
    whole row (font, the shadow the 12-18 comment saw left behind) and the change must still
    land on it.
C3  Undo not first, or twice in one bundle: order is the meaning ("undo, then"), so it is
    refused and nothing is written.
C4  The undo went stale between planning and commit (a hand edit on what the chat changed): the
    whole bundle is refused with the honest "I can't undo that" reply. The change alone would
    leave the wrong guess under it, which is the bug.
C5  The change after the undo is invalid on the undone editor: the whole bundle is refused.
C6  The receipt claims only the undo, or only the change: it names both ("I undid ... Then: ...").
C7  The undo+change turn becomes undoable and a later "undo" walks back past the creator's
    correction: an undo turn stores no restore record (KRI-1384 F4), so nothing chains.
C8  The prompt still tells the copilot to emit undo alone, or gives it a word list.
C10 (Tadic, #2863) The copilot's own preflight (its parser, or its per-op compile check) drops
    the change, so only the undo reaches the commit and the edit changes halfway. A bundled
    correction is all or nothing there too: the draft stays as it was. An undo asked for on its
    own still works afterwards.
C11 (Tadic, #2863, the mirror) The preflight drops the leading undo (it is not on offer: a hand
    edit on the guessed title, or a build too old for chat undo) and keeps the change: the
    change alone lands on top of the wrong guess (C4's bug). Nothing is written; the reply says
    the last change can't be undone from chat, so the new one wasn't made either.
C12 (Tadic, #2863) A follow-up the preflight judges "already done" on the pre-undo editor (the
    5 s start trim, a text look) is dropped silently; the undo then takes it away and only the
    other change lands. The follow-ups are judged on the undone editor (the compile), and any
    follow-up the preflight still drops refuses the whole correction.

The only fakes are the copilot model (its JSON answers go through the real parser on the real
snapshot) and the render queue; planner, compiler, drafts and locks run for real.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput
from app.database import engine as async_engine
from tests.kria.test_chat_undo_postgres import (  # noqa: F401 - fixtures
    PHONE,
    UNDO,
    UNDONE,
    Copilot,
    _drafts,
    _flags,
    _force,
    _head,
    _hook,
    _record,
    _reply,
    _say,
    _seed_job,
    _seed_runtime_project,
    _staged,
    copilot,
)
from tests.kria.test_editor_state_turns_postgres import HOOK

# The wrong guess: a font change with a shadow (the 12-18 comment saw a shadow left behind).
GUESS = {
    "op": "patch_text_style",
    "bar_index": 0,
    "patch": {"font_family": "Bebas Neue", "shadow_enabled": True},
}
YELLOW = {"op": "patch_text_style", "bar_index": 0, "patch": {"color": "#FFD600"}}


def _start() -> tuple[Any, Any]:
    user_id, thread_id, session_id = _seed_runtime_project()
    _seed_job(user_id, session_id)
    return user_id, thread_id


@pytest.mark.asyncio
async def test_undo_and_a_new_change_compile_as_one_draft(copilot: Copilot) -> None:  # noqa: F811
    user_id, thread_id = _start()
    copilot.answers = {
        "Change the title look": [GUESS],
        "No, not that. Make it yellow": [UNDO, YELLOW],
    }
    try:
        await _say(user_id, thread_id, "Change the title look")
        guess = _head(thread_id)
        assert _hook(guess)["font_family"] == "Bebas Neue"

        await _say(user_id, thread_id, "No, not that. Make it yellow", _staged(guess, sid="s1"))
        assert copilot.snapshots["No, not that. Make it yellow"]["history_state"] == {
            "can_undo_last_turn": True
        }
        done = _head(thread_id)
        assert done["rev"] > guess["rev"] and done["gen"] == guess["gen"], "C1: a new draft"
        hook = _hook(done)
        assert hook["font_family"] == HOOK["font_family"], "C2: the guess is undone"
        assert not hook.get("shadow_enabled"), "C2: its shadow too"
        assert hook["color"] == "#FFD600", "C2: the change landed on the undone row"
        receipt = _reply(thread_id)
        assert receipt.event_type == "draft_applied"
        assert receipt.content.startswith("I undid my last change"), receipt.content
        # KRI-1845 PR A: a colour is said as a word, never its code.
        assert "Then: Colour → yellow on the title" in receipt.content, "C6"
        assert "#FFD600" not in receipt.content
        assert _record(done["id"]) is None, "C7: never chains"
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("ops", [[YELLOW, UNDO], [UNDO, UNDO, YELLOW]], ids=["last", "twice"])
async def test_undo_must_come_first_and_once(copilot: Copilot, monkeypatch, ops) -> None:  # noqa: F811
    user_id, thread_id = _start()
    copilot.answers = {"Change the title look": [GUESS]}
    try:
        await _say(user_id, thread_id, "Change the title look")
        guess = _head(thread_id)
        _force(monkeypatch, ops)
        await _say(user_id, thread_id, "No, not that. Make it yellow", _staged(guess, sid="s1"))
        assert _head(thread_id)["id"] == guess["id"], "C3: nothing was written"
        reply = _reply(thread_id)
        assert reply.event_type == "assistant_response"
        assert "Nothing was changed" in reply.content, reply.content
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_a_stale_undo_takes_the_change_with_it(copilot: Copilot, monkeypatch) -> None:  # noqa: F811
    user_id, thread_id = _start()
    copilot.answers = {"Change the title look": [GUESS]}
    try:
        await _say(user_id, thread_id, "Change the title look")
        guess = _head(thread_id)
        moved = [{**_hook(guess), "x_frac": 0.2}]
        _force(monkeypatch, [UNDO, YELLOW])
        await _say(
            user_id,
            thread_id,
            "No, not that. Make it yellow",
            _staged(guess, sid="s1", edit={"text_elements": moved}),
        )
        assert _head(thread_id)["id"] == guess["id"], "C4: nothing was written"
        reply = _reply(thread_id)
        assert reply.event_type == "assistant_response" and reply.content.startswith(UNDONE)
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_an_invalid_change_after_the_undo_refuses_the_whole_turn(
    copilot: Copilot,  # noqa: F811
    monkeypatch,
) -> None:
    user_id, thread_id = _start()
    copilot.answers = {"Change the title look": [GUESS]}
    try:
        await _say(user_id, thread_id, "Change the title look")
        guess = _head(thread_id)
        drafts = len(_drafts(thread_id))
        _force(monkeypatch, [UNDO, {**YELLOW, "bar_index": 9}])
        await _say(user_id, thread_id, "No, not that. Make it yellow", _staged(guess, sid="s1"))
        assert len(_drafts(thread_id)) == drafts, "C5: nothing was written"
        assert _head(thread_id)["id"] == guess["id"]
    finally:
        await async_engine.dispose()


def test_the_prompt_says_undo_first_then_the_change_only_on_a_clear_rejection() -> None:
    snapshot = {
        "allowed_op_families": ["text", "style", "history"],
        "history_state": {"can_undo_last_turn": True},
        "text_bars": [],
        "slots": [],
    }
    prompt = EditCopilotAgent(None).render_prompt(
        EditCopilotInput(utterance="x", prior_turns=[], variant_snapshot=snapshot)
    )
    undo_rule = prompt.split("undo_last_edit reverses", 1)[1].split("\n\n", 1)[0]
    assert "ALONE" not in undo_rule and "FIRST op" in undo_rule, "C8"
    assert "CORRECTIONS" in prompt and "undo_last_edit FIRST" in prompt, "C8"


def test_a_part_the_copilot_dropped_is_said_in_the_undo_receipt() -> None:
    """C5b: the copilot's per-op check (KRI-1387) keeps the undo and drops a change the editor
    refuses, as an unmet request. The undo receipt used to replace every note, so the dropped
    change vanished silently; it now says that part was not done, in the chat's language."""
    from app.kria.reply_language import reply_language_for
    from app.services.kria_editor_undo import CompiledUndo, undo_reply

    compiled = CompiledUndo(payload={}, changes=["Undid: Font → Bebas Neue on the title"])
    unmet = [{"request": "make the title huge", "reason": "too large"}]
    assert undo_reply(compiled, unmet).endswith("I didn't do this part: make the title huge.")
    with reply_language_for("tr"):
        assert "Bu kısmı yapmadım: make the title huge." in undo_reply(compiled, unmet)
    assert "didn't do" not in undo_reply(compiled)


def test_an_undo_bundle_keeps_the_pool_and_preserve_text(monkeypatch) -> None:
    """C9: the ops after an undo compile with the same pool assets (a picture of hers),
    preserve_text and creator's message as any other bundle, or "no, not that, use my photo" is
    refused and "no, 12% down" goes to the named top (KRI-1994)."""
    from app.services import kria_editor_ops, kria_editor_undo

    seen: dict[str, Any] = {}
    monkeypatch.setattr(kria_editor_undo, "compile_undo", lambda *a, **kw: seen.update(kw))
    pool = {"asset-1": object()}
    words = "No, not that. 12% down"
    kria_editor_ops.compile_editor_ops(
        object(),
        {},
        [UNDO, YELLOW],
        preserve_text=True,
        pool_assets=pool,
        creator_words=words,
    )
    assert seen == {"preserve_text": True, "pool_assets": pool, "creator_words": words}


# C10: the follow-up names a title that exists only before the undo (the guess added it), so the
# parser accepts it and the per-op compile check, which applies the undo first, refuses it.
ADDED = {"op": "add_text", "text": "Wrong guess", "start_s": 3.0, "end_s": 5.0}
ON_ADDED = {"op": "patch_text_style", "bar_index": 1, "patch": {"color": "#FFD600"}}
NO_SUCH_BAR = {"op": "patch_text_style", "bar_index": 9, "patch": {"color": "#FFD600"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("guess", "change"),
    [(GUESS, NO_SUCH_BAR), (ADDED, ON_ADDED)],
    ids=["parser_drops_it", "compile_check_drops_it"],
)
async def test_a_correction_whose_change_the_preflight_drops_changes_nothing(
    copilot: Copilot,  # noqa: F811
    guess: dict[str, Any],
    change: dict[str, Any],
) -> None:
    user_id, thread_id = _start()
    copilot.answers = {
        "Change the title": [guess],
        "No, not that. Make it yellow": [UNDO, change],
        "Undo that": [UNDO],
    }
    try:
        await _say(user_id, thread_id, "Change the title")
        made = _head(thread_id)
        drafts = len(_drafts(thread_id))

        await _say(user_id, thread_id, "No, not that. Make it yellow", _staged(made, sid="s1"))
        assert copilot.snapshots["No, not that. Make it yellow"]["history_state"] == {
            "can_undo_last_turn": True
        }
        assert _head(thread_id)["id"] == made["id"], "C10: the guess was not undone halfway"
        assert len(_drafts(thread_id)) <= drafts + 1, "at most the phone's own staged draft"
        assert _head(thread_id)["snap"]["editor_payload"] == made["snap"]["editor_payload"]
        reply = _reply(thread_id)
        assert reply.event_type != "draft_applied", reply.content
        assert reply.content.startswith(
            "I couldn't make that change, so I left everything as it was, my last change included."
        ), reply.content

        # An undo asked for on its own still works: the correction took nothing away.
        await _say(user_id, thread_id, "Undo that", _staged(made, sid="s2"))
        undone = _head(thread_id)
        assert undone["id"] != made["id"]
        assert _reply(thread_id).content.startswith("I undid my last change")
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["hand_edit_since", "old_build"])
async def test_a_correction_whose_undo_the_preflight_drops_writes_nothing(
    copilot: Copilot,  # noqa: F811
    case: str,
) -> None:
    user_id, thread_id = _start()
    copilot.answers = {
        "Change the title look": [GUESS],
        "No, not that. Make it yellow": [UNDO, YELLOW],
    }
    try:
        await _say(user_id, thread_id, "Change the title look")
        guess = _head(thread_id)
        protocol: int | None = PHONE
        if case == "hand_edit_since":  # KRI-1384 F1: the offer is gone
            state = _staged(
                guess, sid="s1", edit={"text_elements": [{**_hook(guess), "x_frac": 0.2}]}
            )
        else:  # KRI-1384 F11: no chat undo below protocol 50
            state, protocol = _staged(guess, sid="s1"), PHONE - 1
        drafts = len(_drafts(thread_id))

        await _say(user_id, thread_id, "No, not that. Make it yellow", state, protocol=protocol)
        assert "history_state" not in copilot.snapshots["No, not that. Make it yellow"], case
        assert len(_drafts(thread_id)) == drafts, "C11: the change was not written alone"
        assert _hook(_head(thread_id))["color"] == HOOK["color"]
        reply = _reply(thread_id)
        assert reply.event_type != "draft_applied", reply.content
        assert reply.content.startswith("I can't undo my last change from chat right now"), (
            reply.content
        )
    finally:
        await async_engine.dispose()


# C12: a rendered two-clip timeline. Rendered rows keep their output clock, so after the guess
# trims clip 1 away the editor still shows clip 2 starting at 5 s.
CLIPS = [
    {
        "slot_id": slot_id,
        "clip_index": index,
        "source_gcs_path": f"users/test/{slot_id}.mp4",
        "source_duration_s": 10.0,
        "in_s": 0.0,
        "duration_s": length,
        "duration_beats": None,
        "order": index,
        "output_start_s": start,
        "output_end_s": start + length,
    }
    for index, (slot_id, start, length) in enumerate([("a", 0.0, 5.0), ("b", 5.0, 6.0)])
]
TRIM = {"op": "trim_output_start", "start_s": 5.0}
SHADOW = {
    "op": "patch_text_appearance",
    "selector": {"scope": "editable_text", "quantifier": "all"},
    "patch": {"shadow_enabled": True},
    "text_appearance_version": 1,
}
FONT = {"op": "patch_text_style", "bar_index": 0, "patch": {"font_family": "Bebas Neue"}}


def _start_with_clips(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    import json

    from app.config import settings
    from app.database import sync_session
    from app.models import Job

    monkeypatch.setattr(settings, "GENERATIVE_TIMELINE_EDITOR_ENABLED", True)
    monkeypatch.setattr(settings, "text_appearance_enabled", True)
    user_id, thread_id, session_id = _seed_runtime_project()
    job_id = _seed_job(user_id, session_id)
    with sync_session() as db:
        job = db.get(Job, job_id, with_for_update=True)
        plan = json.loads(json.dumps(job.assembly_plan))
        variant = plan["variants"][0]
        variant["editor_timeline_mode"] = "authored"
        variant["ai_timeline"] = {"slots": json.loads(json.dumps(CLIPS))}
        variant["user_timeline"] = {"slots": json.loads(json.dumps(CLIPS))}
        job.assembly_plan = plan
        job.all_candidates = {"clip_paths": ["users/test/a.mp4", "users/test/b.mp4"]}
        db.commit()
    return user_id, thread_id


def _phone(head: dict[str, Any], sid: str) -> dict[str, Any]:
    """The iPhone editor after staging ``head``: every lane the chat wrote."""
    payload = head["snap"]["editor_payload"]
    return {
        "base_generation": "generation-1",
        "client_state_id": sid,
        "draft_revision": head["rev"],
        "lanes": {k: payload[k] for k in ("text_elements", "timeline_slots") if k in payload},
    }


def _removed(head: dict[str, Any]) -> dict[str, bool]:
    rows = head["snap"]["editor_payload"].get("timeline_slots") or []
    return {row["slot_id"]: bool(row.get("removed")) for row in rows}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("guess", "keep"),
    [([TRIM, FONT], TRIM), ([SHADOW, FONT], SHADOW)],
    ids=["keep_the_trim", "keep_the_text_look"],
)
async def test_a_follow_up_already_true_before_the_undo_is_kept_after_it(
    copilot: Copilot,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    guess: list[dict[str, Any]],
    keep: dict[str, Any],
) -> None:
    user_id, thread_id = _start_with_clips(monkeypatch)
    ask = "No, not the font. Keep the rest and make the title yellow"
    copilot.answers = {"Tighten it up": guess, ask: [UNDO, keep, YELLOW]}
    try:
        await _say(user_id, thread_id, "Tighten it up")
        made = _head(thread_id)
        assert _hook(made)["font_family"] == "Bebas Neue"
        if keep is TRIM:
            assert _removed(made) == {"a": True, "b": False}
            assert copilot.snapshots.get(ask) is None

        await _say(user_id, thread_id, ask, _phone(made, "s1"))
        assert copilot.snapshots[ask]["history_state"] == {"can_undo_last_turn": True}
        done = _head(thread_id)
        hook = _hook(done)
        assert hook["font_family"] == HOOK["font_family"], "the font guess is undone"
        assert hook["color"] == "#FFD600", "the new change landed"
        if keep is TRIM:
            assert _removed(done) == {"a": True, "b": False}, "C12: the 5 s trim stays"
        else:
            assert hook.get("shadow_enabled") is True, "C12: the shadow stays"
        assert _reply(thread_id).content.startswith("I undid my last change"), _reply(
            thread_id
        ).content
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_a_follow_up_the_preflight_still_calls_already_done_refuses_the_correction(
    copilot: Copilot,  # noqa: F811
) -> None:
    """C12, the rest: rewrite_text decides "already reads that" while it resolves its selector
    on the pre-undo editor, and drops itself without a rejection. The undo would then put the
    old words back under "keep the new words", so the whole correction changes nothing."""
    user_id, thread_id = _start()
    words = {"op": "edit_text", "bar_index": 0, "text": "New matcha hook"}
    keep = {"op": "rewrite_text", "selector": {"group": "all"}, "text": "New matcha hook"}
    ask = "No, not the font. Keep the new words and make it yellow"
    copilot.answers = {"Punch up the title": [words, FONT], ask: [UNDO, keep, YELLOW]}
    try:
        await _say(user_id, thread_id, "Punch up the title")
        made = _head(thread_id)
        assert _hook(made)["text"] == "New matcha hook"
        drafts = len(_drafts(thread_id))

        await _say(user_id, thread_id, ask, _staged(made, sid="s1"))
        assert copilot.snapshots[ask]["history_state"] == {"can_undo_last_turn": True}
        assert len(_drafts(thread_id)) == drafts, "C12: nothing written"
        assert _hook(_head(thread_id))["text"] == "New matcha hook"
        reply = _reply(thread_id)
        assert reply.content.startswith(
            "I couldn't make that change, so I left everything as it was, my last change included."
        ), reply.content
    finally:
        await async_engine.dispose()
