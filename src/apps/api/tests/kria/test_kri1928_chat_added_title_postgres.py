"""KRI-1928: a title the creator adds in chat is "the title" in every later request.

TestFlight 2273, 2026-12-26, a Montage whose first video had no title: "Videoya başlık ekle: Güzel
bir gün" added the text and the creator saved the video with it. The next message, "Daha eğlenceli
yap", was refused whole: "Bir başlık bulamadım, bu yüzden hiçbir şeyi değiştirmedim."

Failure modes, written before the code:

T1  The added title is free text to the next turn, so every step aimed at the title finds none.
T2  It counts right after the turn but not after Save (the phone or the Save drops the mark), or
    the Save refuses the row. The confirmed-title path (KRI-1560) wrote ``role: "title"``, which
    the Save refuses with a 422.
T3  Restyle, animate, reword, move, split word by word or remove works once and then loses it:
    the row is moved or split and stops being the title.
T4  Undo of any of those does not bring back exactly the row that was there.
T5  Rows saved before the fix carry no mark and stay broken; or the rule for them is so wide that
    a corner text, a note at the bottom, a closing text or one of several captions becomes one.
T6  A video with Kria's own title and a text added in chat: "make the title red" recolours both,
    or a rewrite writes the same words twice.
T7  The model sets the mark on a text that is no title (a clip label, a spoken text, a caption, a
    second title). There is never more than one title.
T8  The readers disagree: the editor, the prompt's ``selector_group``, the chips, the finished
    video's checks, the frame review and "all titles" must name the same row.
T9  An open request changes nothing because one of its steps finds no title: the other steps apply
    and the reply names the one left out. With no other step, the question stays. A correction
    ("no, not that, do X") stays all or nothing.
T10 The slide post, where every free text also has a ``kria-`` id, gets a title.
T11 A text nobody marked is only a guess at a title: it may be the one caption she added. "The
    captions" and "the other texts" reached it before the fix and must still reach it.
T12 One answer adds the title and styles it: the style step finds no title yet and is left out.
T13 Every other step is refused by the compiler, and the missing title is never mentioned.
T14 A title she picks from Kria's list replaces the words of an old caption taken for the title.

The only fakes are the copilot model (its JSON goes through the real parser on the real snapshot)
and the render. `_echo` rebuilds what the iPhone's `NativeEditorDocument` sends, and `_save` runs
the Save's own `prepare_editor_commit`.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput, _guided_title_index
from app.database import engine as async_engine
from app.database import sync_session
from app.kria.brief_checks import _text_style_rows
from app.models import CreatorAgentSession, Job
from app.routes import generative_jobs as gj
from app.services.kria_editor_ops import build_editor_snapshot
from app.services.kria_editor_ops_text import (
    bars_from_variant,
    classify,
    resolve_selector,
    title_bar_ids,
)
from app.services.suggestions.context import editable_title_bar
from tests.kria.test_chat_undo_postgres import (  # noqa: F401 - fixtures
    UNDO,
    Copilot,
    _flags,
    _head,
    _record,
    _reply,
    _say,
    copilot,
)
from tests.kria.test_kri1848_montage_undo_postgres import (  # noqa: F401 - fixtures
    ANIMATE,
    BUILD_2273,
    FLASHES,
    FUN,
    RED,
    _clean,
    _echo,
    montage,
)

ADD_TITLE = "Videoya başlık ekle: Güzel bir gün"
WORDS = "Güzel bir gün"
# What the copilot answered in the thread, with and without the step this fix teaches it.
ADDED = {"op": "add_text", "text": WORDS, "start_s": 0.0, "end_s": 3.0, "style_from": "title"}
ADDED_AS_TITLE = {**ADDED, "as_title": True}
TITLE = {"group": "title"}


@pytest.fixture
def untitled(montage: tuple[Any, Any, Any]) -> tuple[Any, Any, Any]:  # noqa: F811
    """The same finished Montage without an opening title (its clip labels stay)."""
    user_id, thread_id, job_id = montage
    with sync_session() as db:
        job = db.get(Job, job_id)
        plan = copy.deepcopy(job.assembly_plan)
        for holder in (plan["guided_story_execution_plan"], plan["variants"][0]):
            holder["text_elements"] = [
                row for row in holder["text_elements"] if row["id"] != "guided-title"
            ]
        job.assembly_plan = plan
        db.commit()
    return user_id, thread_id, job_id


def _texts(draft: dict[str, Any]) -> list[dict[str, Any]]:
    return draft["snap"]["editor_payload"]["text_elements"]


def _added(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The chat-added rows, in time order."""
    rows = [row for row in rows if str(row["id"]).startswith("kria-") and not row.get("removed")]
    return sorted(rows, key=lambda row: row["start_s"])


def _save(thread_id: Any, job_id: Any) -> dict[str, Any]:
    """The creator taps Save on what chat staged and the new video is ready. Returns an editor
    nobody touched since, on the new video."""
    payload = _head(thread_id)["snap"]["editor_payload"]
    with sync_session() as db:
        job = db.get(Job, job_id)
        plan = copy.deepcopy(job.assembly_plan)
        scratch = SimpleNamespace(
            **{key: getattr(job, key) for key in ("id", "user_id", "status", "current_phase")},
            mode=job.mode,
            all_candidates=copy.deepcopy(job.all_candidates),
            assembly_plan=plan,
        )
        body = gj.EditorCommitRequest.model_validate(json.loads(json.dumps(payload)))
        gj.prepare_editor_commit(scratch, "guided_story", body)
        saved = scratch.assembly_plan["variants"][0]
        generation = gj.variant_render_baseline(saved)
        saved["render_status"] = "ready"
        job.assembly_plan = scratch.assembly_plan
        db.query(CreatorAgentSession).filter(CreatorAgentSession.target_job_id == job_id).update(
            {"target_generation_id": generation}
        )
        db.commit()
    return {**_clean(f"saved-{uuid.uuid4().hex[:6]}"), "base_generation": generation}


def _kinds(job_id: Any) -> dict[str, str]:
    with sync_session() as db:
        job = db.get(Job, job_id)
        return classify(bars_from_variant(job, job.assembly_plan["variants"][0]))


# ------------------------------------------------------------------ the two turns


@pytest.mark.asyncio
@pytest.mark.parametrize("added", [ADDED_AS_TITLE, ADDED], ids=["marked", "as_saved_in_prod"])
@pytest.mark.parametrize("saved", [True, False], ids=["after_save", "before_save"])
async def test_the_two_turns_of_the_real_thread_end_with_a_changed_video(
    copilot: Copilot,  # noqa: F811
    untitled: tuple[Any, Any, Any],
    added: dict[str, Any],
    saved: bool,
) -> None:
    """T1 + T2 + T5: "daha eğlenceli yap" animates the title she added and puts the flashes."""
    user_id, thread_id, job_id = untitled
    copilot.answers = {ADD_TITLE: [added], FUN: [ANIMATE, FLASHES]}
    try:
        await _say(user_id, thread_id, ADD_TITLE, _clean("s0"), protocol=BUILD_2273)
        first = _head(thread_id)
        (row,) = _added(_texts(first))
        assert row["text"] == WORDS
        state = _save(thread_id, job_id) if saved else _echo(first, job_id, "s1")

        await _say(user_id, thread_id, FUN, state, protocol=BUILD_2273)
        after = _head(thread_id)
        assert after["rev"] > first["rev"], _reply(thread_id).content
        (row,) = _added(_texts(after))
        assert row["animation_phases"]["entrance"] == "elasticCondensed"
        assert row["text"] == WORDS
        cuts = [r["transition_after"] for r in after["snap"]["editor_payload"]["timeline_slots"]]
        assert "flash" in cuts
        reply = _reply(thread_id)
        assert reply.event_type == "draft_applied"
        assert "bulamadım" not in reply.content and "couldn't" not in reply.content, reply.content
    finally:
        await async_engine.dispose()


# ------------------------------------------------------------------ every title edit

_EDITS: dict[str, dict[str, Any]] = {
    "restyle": RED,
    "animate": ANIMATE,
    "reword": {"op": "rewrite_text", "selector": TITLE, "text": "Harika bir gün"},
    "move": {"op": "patch_text", "selector": TITLE, "patch": {"position": "bottom"}},
    "retime": {"op": "set_texts_timing", "selector": TITLE, "start_s": 1.0, "end_s": 4.0},
    "split": {
        "op": "replace_text_sequence",
        "selector": TITLE,
        "segments": ["Güzel", "bir", "gün"],
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("added", [ADDED_AS_TITLE, ADDED], ids=["marked", "as_saved_in_prod"])
@pytest.mark.parametrize("name", sorted(_EDITS))
async def test_every_title_edit_reaches_it_and_leaves_it_the_title(
    copilot: Copilot,  # noqa: F811
    untitled: tuple[Any, Any, Any],
    name: str,
    added: dict[str, Any],
) -> None:
    """T3 + T4: after any edit, saved, it is still the title; undo gives back the row she had."""
    user_id, thread_id, job_id = untitled
    recolour = {"op": "patch_text", "selector": TITLE, "patch": {"color": "#00FF00"}}
    copilot.answers = {
        ADD_TITLE: [added],
        "Change the title": [_EDITS[name]],
        "Undo that": [UNDO],
        "Change the title again": [_EDITS[name]],
        "Make the title green": [recolour],
    }
    say = lambda message, state: _say(  # noqa: E731
        user_id, thread_id, message, state, protocol=BUILD_2273
    )
    try:
        await say(ADD_TITLE, _clean("s0"))
        state = _save(thread_id, job_id)
        (before,) = _added(_saved_texts(job_id))

        await say("Change the title", state)
        changed = _head(thread_id)
        rows = _added(_texts(changed))
        assert rows and rows != [before], _reply(thread_id).content
        assert _record(changed["id"]) is not None, "T4: chat can undo it"

        on_new_video = {"base_generation": state["base_generation"]}
        await say("Undo that", {**_echo(changed, job_id, "s2"), **on_new_video})
        undone = _head(thread_id)
        assert [_look(row) for row in _added(_texts(undone))] == [_look(before)], "T4"

        await say("Change the title again", {**_echo(undone, job_id, "s3"), **on_new_video})
        state = _save(thread_id, job_id)
        titles = {i for i, kind in _kinds(job_id).items() if kind == "title"}
        assert titles == {row["id"] for row in _added(_saved_texts(job_id))}, "T3"

        await say("Make the title green", state)
        assert {row["color"] for row in _added(_texts(_head(thread_id)))} == {"#00FF00"}
    finally:
        await async_engine.dispose()


def _saved_texts(job_id: Any) -> list[dict[str, Any]]:
    with sync_session() as db:
        return copy.deepcopy(db.get(Job, job_id).assembly_plan["variants"][0]["text_elements"])


def _look(row: dict[str, Any]) -> dict[str, Any]:
    """What a viewer sees of a text."""
    keys = ("text", "start_s", "end_s", "color", "position", "x_frac", "y_frac", "size_px")
    phases = row.get("animation_phases") or {}
    moving = {k: v for k, v in phases.items() if v not in (None, "none", "static")}
    return {**{key: row.get(key) for key in keys}, "phases": moving}


@pytest.mark.asyncio
async def test_removing_it_leaves_no_title_and_undo_brings_it_back(
    copilot: Copilot,  # noqa: F811
    untitled: tuple[Any, Any, Any],
) -> None:
    user_id, thread_id, job_id = untitled
    remove = {"op": "remove_texts", "selector": TITLE}
    copilot.answers = {ADD_TITLE: [ADDED_AS_TITLE], "Remove the title": [remove], "Undo": [UNDO]}
    try:
        await _say(user_id, thread_id, ADD_TITLE, _clean("s0"), protocol=BUILD_2273)
        state = _save(thread_id, job_id)
        await _say(user_id, thread_id, "Remove the title", state, protocol=BUILD_2273)
        removed = _head(thread_id)
        assert _added(_texts(removed)) == []
        labels = [r["id"] for r in _texts(removed) if not r.get("removed")]
        assert labels and all(i.startswith("clip-label-") for i in labels), "only the title went"

        echo = {**_echo(removed, job_id, "s2"), "base_generation": state["base_generation"]}
        await _say(user_id, thread_id, "Undo", echo, protocol=BUILD_2273)
        (back,) = _added(_texts(_head(thread_id)))
        assert back["text"] == WORDS
        assert title_bar_ids({"text_bars": [back]}) == {back["id"]}
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_with_kria_s_own_title_the_added_text_is_left_alone(
    copilot: Copilot,  # noqa: F811
    montage: tuple[Any, Any, Any],  # noqa: F811
) -> None:
    """T6: one title. The mark on the second text waits until Kria's title is gone."""
    user_id, thread_id, job_id = montage
    rewrite = {"op": "rewrite_text", "selector": TITLE, "text": "Yeni başlık"}
    copilot.answers = {
        ADD_TITLE: [ADDED_AS_TITLE],
        "New title": [rewrite, RED],
        "Remove the title": [{"op": "remove_texts", "selector": TITLE}],
        "Red": [RED],
    }
    try:
        await _say(user_id, thread_id, ADD_TITLE, _clean("s0"), protocol=BUILD_2273)
        state = _save(thread_id, job_id)
        await _say(user_id, thread_id, "New title", state, protocol=BUILD_2273)
        rows = {row["id"]: row for row in _texts(_head(thread_id))}
        (added,) = _added(list(rows.values()))
        assert (rows["guided-title"]["text"], rows["guided-title"]["color"]) == (
            "Yeni başlık",
            "#FF0000",
        )
        assert added["text"] == WORDS and added["color"] != "#FF0000"

        state = _save(thread_id, job_id)
        await _say(user_id, thread_id, "Remove the title", state, protocol=BUILD_2273)
        (added,) = _added(_texts(_head(thread_id)))
        state = _save(thread_id, job_id)
        await _say(user_id, thread_id, "Red", state, protocol=BUILD_2273)
        (added,) = _added(_texts(_head(thread_id)))
        assert (added["text"], added["color"]) == (WORDS, "#FF0000")
    finally:
        await async_engine.dispose()


# ------------------------------------------------------------------ an open request


@pytest.mark.asyncio
async def test_an_open_request_does_what_it_can_and_names_the_missing_title(
    copilot: Copilot,  # noqa: F811
    untitled: tuple[Any, Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T9: no title at all. The flashes go in; the reply says the title step did not."""
    user_id, thread_id, _ = untitled
    copilot.answers = {FUN: [ANIMATE, FLASHES]}
    repairs: list[Any] = []
    monkeypatch.setattr(copilot, "run", _no_repair(copilot, repairs))
    try:
        await _say(user_id, thread_id, FUN, _clean("s0"), protocol=BUILD_2273)
        cuts = _head(thread_id)["snap"]["editor_payload"]["timeline_slots"]
        assert [row["transition_after"] for row in cuts][:3] == ["flash"] * 3
        reply = _reply(thread_id)
        assert reply.event_type == "draft_applied"
        assert "başlık" in reply.content or "title" in reply.content, reply.content
        assert "changed nothing" not in reply.content
        assert repairs, "the model was told the video has no title"
        assert "title" in repairs[0].rejected[0].note
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_a_title_step_alone_still_asks_which_text(
    copilot: Copilot,  # noqa: F811
    untitled: tuple[Any, Any, Any],
) -> None:
    user_id, thread_id, _ = untitled
    copilot.answers = {"Make the title red": [RED]}
    try:
        await _say(user_id, thread_id, "Make the title red", _clean("s0"), protocol=BUILD_2273)
        reply = _reply(thread_id)
        assert reply.content.startswith("I couldn't find a title, so I changed nothing.")
        assert "Which text did you mean?" in reply.content
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_a_correction_with_a_missing_title_still_changes_nothing(
    copilot: Copilot,  # noqa: F811
    untitled: tuple[Any, Any, Any],
) -> None:
    """T9: "no, not that, only the title red" is all or nothing (KRI-1848)."""
    user_id, thread_id, job_id = untitled
    copilot.answers = {FUN: [FLASHES], "No, only the title red": [UNDO, RED]}
    try:
        await _say(user_id, thread_id, FUN, _clean("s0"), protocol=BUILD_2273)
        made = _head(thread_id)
        state = _echo(made, job_id, "s1")
        await _say(user_id, thread_id, "No, only the title red", state, protocol=BUILD_2273)
        assert _head(thread_id)["rev"] == made["rev"], _reply(thread_id).content
        assert "changed nothing" in _reply(thread_id).content
    finally:
        await async_engine.dispose()


@pytest.mark.asyncio
async def test_a_title_added_and_styled_in_one_answer_gets_its_look(
    copilot: Copilot,  # noqa: F811
    untitled: tuple[Any, Any, Any],
) -> None:
    """T12: the style step names a title that only this answer adds."""
    user_id, thread_id, _ = untitled
    copilot.answers = {ADD_TITLE: [ADDED_AS_TITLE, RED]}
    try:
        await _say(user_id, thread_id, ADD_TITLE, _clean("s0"), protocol=BUILD_2273)
        (added,) = _added(_texts(_head(thread_id)))
        assert (added["text"], added["color"]) == (WORDS, "#FF0000")
        assert "mümkün olmadı" not in _reply(thread_id).content, _reply(thread_id).content
    finally:
        await async_engine.dispose()


def test_other_steps_on_a_title_added_in_the_same_answer_are_told_the_truth(
    untitled: tuple[Any, Any, Any],
) -> None:
    """T12: a step that can't be folded into the new text doesn't claim there is no title."""
    retime = {"op": "set_texts_timing", "selector": TITLE, "start_s": 0.0, "end_s": 2.0}
    out = _parsed(untitled, [ADDED_AS_TITLE, retime])
    assert [op["op"] for op in out.ops] == ["add_text"]
    assert "there isn't" not in out.reply and "only just added" in str(out.not_applied), (
        out.not_applied
    )


def test_a_missing_title_is_named_when_the_editor_refuses_every_other_step(
    untitled: tuple[Any, Any, Any],
) -> None:
    """T13: nothing survives, and both steps are still accounted for."""
    out = _parsed(untitled, [RED, FLASHES], refuse="not in this video")
    assert out.ops == []
    assert "there isn't a title in this edit" in str(out.not_applied), out.not_applied


def _parsed(video: tuple[Any, Any, Any], ops: list[dict[str, Any]], refuse: str = "") -> Any:
    with sync_session() as db:
        job = db.get(Job, video[2])
        snapshot = build_editor_snapshot(job, job.assembly_plan["variants"][0])
    agent = EditCopilotAgent(None)
    if refuse:
        agent.compile_check = lambda drafts: ([], [(op, refuse) for op in drafts])
    answer = {"intent": "edit", "confidence": 0.95, "needs_clarification": False, "reply": "Done."}
    return agent.parse(
        json.dumps({**answer, "ops": ops}),
        EditCopilotInput(utterance="x", prior_turns=[], variant_snapshot=snapshot),
    )


def test_a_picked_title_never_writes_over_a_text_that_is_only_a_guess() -> None:
    """T14: the lone old text may be her caption; the title she picks is added beside it."""
    from app.kria.planner import _with_settled_title

    def ops(row: dict[str, Any]) -> list[Any]:
        variant = {"variant_id": "v", "resolved_archetype": "montage", "text_elements": [row]}
        job = SimpleNamespace(
            id=uuid.uuid4(), mode="generative", assembly_plan={"variants": [variant]}
        )
        picked = SimpleNamespace(approved="Roma")
        return _with_settled_title([], picked, build_editor_snapshot(job, variant))

    assert [op["op"] for op in ops(_row())] == ["add_text"]
    assert [op["op"] for op in ops(_marked())] == ["edit_text"]
    assert _guided_title_index({"text_bars": [_row()]}) is None, "set_title"
    assert _guided_title_index({"text_bars": [_marked()]}) == 0


def _no_repair(model: Copilot, asked: list[Any]) -> Any:
    """The model's repair round answers with nothing: the step stays undone."""

    def run(agent: EditCopilotAgent, input: Any, **_: Any) -> Any:  # noqa: ANN401
        if input.repair is None:
            return Copilot.run(model, agent, input)
        asked.append(input.repair)
        answer = {"intent": "edit", "confidence": 0.95, "needs_clarification": False}
        return agent.parse(json.dumps({**answer, "reply": "Done.", "ops": []}), input)

    return run


# ------------------------------------------------------------------ who is the title

HEX = "0123456789abcdef0123456789abcdef"


def _row(bar_id: str = f"kria-{HEX}", **extra: Any) -> dict[str, Any]:
    row = {
        "id": bar_id,
        "text": WORDS,
        "start_s": 0.0,
        "end_s": 3.0,
        "role": "generative_intro",
        "position": "middle",
        "alignment": "center",
        "effect": "static",
        "font_family": "Inter",
        "size_px": 72,
        "color": "#FFFFFF",
    }
    return {**row, **extra}


def _marked(**extra: Any) -> dict[str, Any]:
    return _row(**extra, source_params={"asked_title": True})


OTHER = f"kria-{HEX[::-1]}"
GUIDED = _row("guided-title", text="Weekend")
# name -> (rows, the ids that are the title)
_WHO: dict[str, tuple[list[dict[str, Any]], set[str]]] = {
    "marked": ([_marked()], {f"kria-{HEX}"}),
    "marked_moved_late_and_to_a_corner": (
        [_marked(start_s=2.0, position="custom", x_frac=0.08, y_frac=0.1, alignment="left")],
        {f"kria-{HEX}"},
    ),
    "marked_with_a_caption_from_chat": (
        [_marked(), _row(OTHER, start_s=4.0, end_s=6.0)],
        {f"kria-{HEX}"},
    ),
    "two_marked": ([_marked(), _marked(bar_id=OTHER, start_s=5.0)], {f"kria-{HEX}"}),
    "marked_beside_kria_s_title": ([GUIDED, _marked()], {"guided-title"}),
    # A note she put on the opening by hand (an iPhone id) is only a guess at a title.
    "marked_beside_a_hand_added_note": (
        [_row("5F0A1C2E-0000-4000-8000-000000000001", text="@kafe"), _marked()],
        {f"kria-{HEX}"},
    ),
    # Kria's own intro whose id is a bare hex (`TextElement.id`) stays the title.
    "marked_beside_kria_s_intro_without_a_title_id": (
        [_row(HEX, text="Weekend"), _marked()],
        {HEX},
    ),
    "marked_after_kria_s_title_was_removed": (
        [{**GUIDED, "removed": True}, _marked()],
        {f"kria-{HEX}"},
    ),
    "marked_clip_label": ([_marked(bar_id="clip-label-media-m1")], set()),
    "marked_spoken_text": ([_marked(bar_id="spoken-text-r3")], set()),
    # T5: rows without the mark, all from before the fix.
    "old_opening_text": ([_row()], {f"kria-{HEX}"}),
    "old_corner_text": (
        [_row(position="custom", x_frac=0.08, y_frac=0.12, alignment="left")],
        set(),
    ),
    "old_note_at_the_bottom": ([_row(position="bottom")], set()),
    "old_text_later_in_the_video": ([_row(start_s=0.6)], set()),
    "old_closing_text": ([_row(start_s=20.0, end_s=22.0)], set()),
    "old_captions_one_per_shot": ([_row(), _row(OTHER, start_s=3.0, end_s=6.0)], set()),
    "old_beside_kria_s_title": ([GUIDED, _row()], {"guided-title"}),
    "old_beside_clip_labels": (
        [_row("clip-label-media-m1", position="bottom"), _row()],
        {f"kria-{HEX}"},
    ),
    # T10: a slide post's free text (`slide_post_chat_edit._bar_row`).
    "slide_post_text": ([_row(f"kria-{HEX}:t1")], set()),
}


@pytest.mark.parametrize("name", sorted(_WHO))
def test_who_is_the_title_and_every_reader_agrees(name: str) -> None:
    """T5-T8 and T10: the editor's compiler, its snapshot, the prompt, the chips, the checks on
    the finished video and "all titles" name the same rows."""
    rows, titles = copy.deepcopy(_WHO[name])
    variant = {"variant_id": "v", "resolved_archetype": "montage", "text_elements": rows}
    job = SimpleNamespace(id=uuid.uuid4(), mode="generative", assembly_plan={"variants": [variant]})

    def named(kinds: dict[str, str]) -> set[str]:
        return {bar_id for bar_id, kind in kinds.items() if kind == "title"}

    assert named(classify(bars_from_variant(job, variant))) == titles, "the compiler"
    snapshot = build_editor_snapshot(job, variant)
    assert set(title_bar_ids(snapshot)) == titles, "the snapshot"
    live = {r["id"] for r in rows if not r.get("removed")}
    assert {r.id for r in _text_style_rows(rows) if r.kind == "title"} == titles & live, "checks"
    chip = editable_title_bar(SimpleNamespace(snapshot=snapshot))
    assert ({chip[1]["id"]} if chip else set()) == titles, "the chips"
    prompt = EditCopilotAgent(None).render_prompt(
        EditCopilotInput(utterance="x", prior_turns=[], variant_snapshot=snapshot)
    )
    listed = re.findall(r"^(\d+)\. selector_group='title'", prompt, re.MULTILINE)
    assert {snapshot["text_bars"][int(i)]["id"] for i in listed} == titles, "the prompt"


@pytest.mark.parametrize("group", ["title", "free", "labels", "all"])
@pytest.mark.parametrize("marked", [False, True], ids=["old_row", "marked"])
def test_an_old_row_still_answers_to_what_reached_it_before(marked: bool, group: str) -> None:
    """T11: a guess at the title adds a name and takes none away; a marked one is the title."""
    later = _row("5F0A1C2E-0000-4000-8000-000000000001", start_s=5.0, end_s=7.0, text="@kafe")
    rows = [_marked() if marked else _row(), later]
    variant = {"variant_id": "v", "resolved_archetype": "montage", "text_elements": rows}
    job = SimpleNamespace(id=uuid.uuid4(), mode="generative", assembly_plan={"variants": [variant]})
    reached = resolve_selector(bars_from_variant(job, variant), {"group": group})
    hers, hand = f"kria-{HEX}", later["id"]
    assert (
        reached
        == {
            "title": [hers],
            "free": [hand] if marked else [hers, hand],
            "labels": [] if marked else [hers],
            "all": [hers, hand],
        }[group]
    )


def test_a_mark_that_is_not_true_or_false_is_refused(
    untitled: tuple[Any, Any, Any],
) -> None:
    from app.agents.edit_copilot import _parse_op, _ParseState

    _, _, job_id = untitled
    with sync_session() as db:
        job = db.get(Job, job_id)
        snapshot = build_editor_snapshot(job, job.assembly_plan["variants"][0])
    state = _ParseState(confidence=1.0)
    assert _parse_op({**ADDED, "as_title": "yes"}, snapshot, state) is None
    assert state.rejection_reasons[0]["reason"] == "invalid_value"
    parsed = _parse_op(ADDED_AS_TITLE, snapshot, _ParseState(confidence=1.0))
    assert parsed is not None and parsed["as_title"] is True
    label = {**ADDED_AS_TITLE, "clip_id": "m1"}
    parsed = _parse_op(label, snapshot, _ParseState(confidence=1.0))
    assert parsed is None or "as_title" not in parsed, "T7: a clip's label is not the title"
