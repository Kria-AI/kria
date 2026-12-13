"""KRI-1658: chat edits a background lane the iPhone editor made of bars, end to end.

After KRI-1656 the editor writes timed windows, an ``own`` layout row in every gap and a media
fill nothing shows. Each test Saves such a lane through the real editor Save (as the app does),
then runs one chat turn with nothing stubbed but the model's JSON: chat base -> snapshot -> the
real parser (`EditCopilotAgent.parse`) -> compile -> the real Save -> the recompiled phone recipe.

Ways this can go wrong, written down before the change:

 1. a picture chat places or moves sits under an ``own`` row, so the creator never sees it;
 2. a span a removed or moved picture gave up is left to the hidden fill, so a placeholder photo
    she never put there shows;
 3. a gap under half a second is left where no ``own`` row fits, and the hidden fill flashes;
 4. "make me small in the corner" strips the ``own`` rows, so the gaps show her in the corner over
    the hidden fill; or it stops clearing a planner's layout per part (KRI-1558);
 5. a plain colour changes only the hidden fill and the reply says it is done;
 6. the colour question can never be answered: "replace them all" is refused again;
 7. the last picture removed leaves a lane of nothing but her own take and a hidden fill;
 8. the Save refuses what the op wrote (a row past the edit, under half a second, a fill whose
    media was never pinned), so the chat turn fails after the reply;
 9. the model is told the hidden placeholder is "current" and calls it her background;
10. a lane that is NOT made of bars (a fill that shows, a tail, a colour) is treated as one;
11. the decision is made on the saved lane, not on what an earlier op of the same reply left;
12. with the sections gate closed (flag off, or an older app build) anything changes: the
    snapshot, the prompt, or what any of the ops writes.
"""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from app.agents import edit_copilot
from app.agents._runtime import ModelClient
from app.agents.edit_copilot import EditCopilotAgent, EditCopilotInput, _format_snapshot
from app.agents.editor_ops_v2 import background as bars
from app.config import settings
from app.kria.reply_language import reply_language_for
from app.routes import generative_jobs as gj
from app.services.client_protocol import clear_request_context
from app.services.kria_editor_ops import (
    KriaEditorOpError,
    build_editor_snapshot,
    compile_editor_ops,
    project_editor_draft,
)
from tests.agents.test_background_bars_parity import assert_lane_is_sound
from tests.pipeline.test_phone_subtitled_plan import _photo_visual
from tests.routes.test_phone_subtitled_editor_commit import save
from tests.routes.test_speaker_background_editor import (
    _background,
    _recipe,
    _variant,
    background_job,
)
from tests.routes.test_speaker_sections_editor import (
    CORNER,
    NEW,
    OLD,
    PHOTO,
    SECOND,
    _open,
    set_client_protocol,
)

THIRD = _photo_visual(
    media_id="photo-3", gcs_path="users/owner/plan/item/pool/photo-3.jpg", generation="79"
)
VISUALS = (PHOTO, SECOND, THIRD)
A, B, C = PHOTO.media_id, SECOND.media_id, THIRD.media_id
POOL = [
    {"id": visual.media_id, "kind": "image", "label": f"photo {n}.jpg"}
    for n, visual in enumerate(VISUALS, start=1)
]
DURATION = 10.0


def _w(media: str, start: float, end: float) -> dict:
    return {
        "media_id": media,
        "kind": "image",
        "source_start_s": 0.0,
        "start_s": start,
        "end_s": end,
    }


def _own(start: float, end: float) -> dict:
    return {"start_s": start, "end_s": end, "layout": "own"}


# What the editor writes after: tap A (one bar over the video), tap B at 5 s, tap C at 8 s, then
# pull A's end back to 3 s. 3-5 s shows her own take; the fill is A, hidden.
EDITOR = {
    "media_id": A,
    "kind": "image",
    "source_start_s": 0.0,
    "windows": [_w(A, 0.0, 3.0), _w(B, 5.0, 8.0), _w(C, 8.0, DURATION)],
    "layout_windows": [_own(3.0, 5.0)],
}
# The planner's layout per part (KRI-1558): her own take first and last, pictures between.
PLANNED = {
    "media_id": A,
    "kind": "image",
    "source_start_s": 0.0,
    "windows": [_w(A, 2.0, 5.0), _w(B, 5.0, 8.0)],
    "layout_windows": [
        _own(0.0, 2.0),
        {"start_s": 2.0, "end_s": 5.0, "layout": "small", "speaker_frame": CORNER},
        {"start_s": 5.0, "end_s": 8.0, "layout": "picture"},
        _own(8.0, DURATION),
    ],
}


@pytest.fixture(autouse=True)
def _request_context():
    clear_request_context()
    yield
    clear_request_context()


def bars_job(monkeypatch, lane: dict | None = EDITOR, *, colour: bool = False, focus: bool = False):
    """A phone Talking edit whose lane the editor Saved (protocol 59, sections open)."""
    job = background_job(monkeypatch, background=_background(PHOTO), pinned=VISUALS)
    _variant(job)["output_url"] = "https://storage.example/out.mp4"
    job.all_candidates = {}
    _open(monkeypatch)
    if colour:
        monkeypatch.setattr(
            settings,
            "phone_render_verified_features",
            [*settings.phone_render_verified_features, "speakerBackgroundColor"],
        )
    if focus:
        monkeypatch.setattr(settings, "background_focus_enabled", True)
        monkeypatch.setattr(
            settings,
            "phone_render_verified_features",
            [*settings.phone_render_verified_features, "backgroundFocus"],
        )
    set_client_protocol(NEW)
    if lane is not None:
        save(job, speaker_background=copy.deepcopy(lane))
    assert _variant(job)["duration_s"] == DURATION
    return job


def _snapshot(job) -> dict:
    base = project_editor_draft(_variant(job), {}, job)
    return build_editor_snapshot(job, base, clip_context={"background_pool": POOL})


def chat(job, *ops: dict, say: str = "change my background"):
    """One chat turn: the model answered ``ops``. Returns (parsed reply, compiled draft | None)."""
    base = project_editor_draft(_variant(job), {}, job)
    snapshot = build_editor_snapshot(job, base, clip_context={"background_pool": POOL})
    raw = json.dumps(
        {
            "intent": "edit",
            "ops": list(ops),
            "confidence": 0.95,
            "reply": "Done.",
            "claimed_ops": [op["op"] for op in ops],
        }
    )
    parsed = EditCopilotAgent(ModelClient()).parse(
        raw, EditCopilotInput(utterance=say, variant_snapshot=snapshot)
    )
    compiled = compile_editor_ops(job, base, parsed.ops) if parsed.ops else None
    return parsed, compiled


def commit(job, compiled) -> dict | None:
    """The real Save of a chat draft; returns the lane the variant now carries."""
    payload = compiled.payload.model_copy(
        update={"base_generation": gj.variant_render_baseline(_variant(job))}
    )
    gj.prepare_editor_commit(job, "subtitled", payload, user_id="owner", plan_item_id="item")
    return _variant(job).get("speaker_background")


def _spans(rows) -> list[tuple]:
    return [(row["media_id"], row["start_s"], row["end_s"]) for row in rows or ()]


def _layouts(lane: dict) -> list[tuple]:
    return [(r["start_s"], r["end_s"], r["layout"]) for r in lane.get("layout_windows", [])]


def _drawn(job) -> tuple[list[tuple], list[tuple]]:
    """What the phone recipe draws: (windows, layout windows) in output seconds."""
    layer = _recipe(job).speaker_background
    return (
        [(w.start, w.end) for w in layer.windows or ()],
        [(w.start, w.end, w.layout) for w in layer.layout_windows or ()],
    )


# ------------------------------------------------------------- 9. what the model is told


def test_the_model_is_told_the_fill_is_hidden_only_on_a_lane_made_of_bars(monkeypatch):
    job = bars_job(monkeypatch)
    snapshot = _snapshot(job)
    assert snapshot["background"]["fill_hidden"] is True
    prompt = _format_snapshot(snapshot)
    assert 'fill_hidden: yes: nothing shows "current"' in prompt
    assert "fill_hidden" in edit_copilot._with_v2_fragments("PROMPT", snapshot)


@pytest.mark.parametrize(
    "lane",
    [
        {"media_id": A, "kind": "image", "source_start_s": 0.0},
        # A chat-made sequence with a tail the fill shows in.
        {"media_id": A, "kind": "image", "source_start_s": 0.0, "windows": [_w(B, 0.0, 6.0)]},
        # Small in a corner over a stretch with no window: the fill shows behind her there.
        {
            "media_id": A,
            "kind": "image",
            "source_start_s": 0.0,
            "windows": [_w(B, 0.0, 6.0)],
            "layout_windows": [
                {"start_s": 6.0, "end_s": DURATION, "layout": "small", "speaker_frame": CORNER}
            ],
        },
    ],
    ids=["fill alone", "a tail", "small over the fill"],
)
def test_a_lane_whose_fill_shows_is_not_made_of_bars_and_the_ops_are_as_before(monkeypatch, lane):
    job = bars_job(monkeypatch, lane)
    snapshot = _snapshot(job)
    assert "fill_hidden" not in snapshot["background"]
    assert "fill_hidden" not in _format_snapshot(snapshot)
    if not lane.get("windows"):
        return
    # 10: removing the picture leaves the fill showing, as it always did (no `own` row added).
    _, compiled = chat(job, {"op": "remove_background_window", "window_index": 1})
    saved = commit(job, compiled)
    assert "windows" not in saved
    assert saved.get("layout_windows") == lane.get("layout_windows")


# ------------------------------------------------------------- 2, 7. removing a picture


def test_removing_a_picture_shows_her_own_take_there_and_the_save_draws_it(monkeypatch):
    job = bars_job(monkeypatch)
    parsed, compiled = chat(job, {"op": "remove_background_window", "window_index": 2})
    assert parsed.outcome == "proposed"
    assert compiled.changes == ["Took that picture away"]
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(A, 0.0, 3.0), (C, 8.0, DURATION)]
    assert _layouts(saved) == [(3.0, 8.0, "own")], "the gap before it and its span are one row"
    assert_lane_is_sound(saved, DURATION)
    assert _drawn(job) == ([(0.0, 3.0), (8.0, DURATION)], [(3.0, 8.0, "own")])


def test_removing_a_picture_over_a_planner_row_still_shows_her_own_take(monkeypatch):
    job = bars_job(monkeypatch, PLANNED)
    _, compiled = chat(job, {"op": "remove_background_window", "window_index": 1})
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(B, 5.0, 8.0)]
    assert _layouts(saved) == [(0.0, 5.0, "own"), (5.0, 8.0, "picture"), (8.0, DURATION, "own")]
    assert saved["media_id"] == B, "the hidden fill keeps a picture that still shows"
    assert_lane_is_sound(saved, DURATION)


def test_removing_the_last_picture_removes_the_background(monkeypatch):
    job = bars_job(monkeypatch)
    for _ in range(2):
        _, compiled = chat(job, {"op": "remove_background_window", "window_index": 1})
        assert_lane_is_sound(commit(job, compiled), DURATION)
    _, compiled = chat(job, {"op": "remove_background_window", "window_index": 1})
    assert compiled.changes == ["Took the last picture away, so nothing is behind you now"]
    assert "speaker_background" in compiled.payload.model_fields_set
    assert compiled.payload.speaker_background is None
    assert commit(job, compiled) is None
    assert _recipe(job).speaker_background is None


# ------------------------------------------------------------- 1, 2, 3. moving a picture


def test_moving_a_picture_frees_and_covers_the_right_spans(monkeypatch):
    job = bars_job(monkeypatch)
    # B (5-8 s) starts a second earlier, into her own take, and ends a second earlier.
    parsed, compiled = chat(
        job, {"op": "retime_background_window", "window_index": 2, "start_s": 4, "end_s": 7}
    )
    assert parsed.outcome == "proposed"
    assert compiled.changes == ["Moved that picture to 4s-7s"]
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(A, 0.0, 3.0), (B, 4.0, 7.0), (C, 8.0, DURATION)]
    assert _layouts(saved) == [(3.0, 4.0, "own"), (7.0, 8.0, "own")]
    assert_lane_is_sound(saved, DURATION)
    assert _drawn(job)[1] == [(3.0, 4.0, "own"), (7.0, 8.0, "own")]


def test_a_move_that_would_leave_a_sliver_is_taken_up_by_the_neighbour_or_refused(monkeypatch):
    job = bars_job(monkeypatch)
    # C starts 0.3 s later: B, right before it, keeps showing until C starts.
    _, compiled = chat(
        job, {"op": "retime_background_window", "window_index": 3, "start_s": 8.3, "end_s": 10}
    )
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(A, 0.0, 3.0), (B, 5.0, 8.3), (C, 8.3, DURATION)]
    assert_lane_is_sound(saved, DURATION)
    # B's end pulled in by 0.2 s: no row can show her for that long, so nothing may change.
    with pytest.raises(KriaEditorOpError, match="shorter than half a second"):
        chat(job, {"op": "retime_background_window", "window_index": 2, "end_s": 8.1})


# ------------------------------------------------------------- 1, 8. a new sequence


def test_a_sequence_takes_her_own_take_off_the_spans_its_pictures_cover(monkeypatch):
    job = bars_job(monkeypatch)
    parsed, compiled = chat(job, {"op": "set_background_sequence", "asset_ids": [B, C]})
    assert parsed.outcome == "proposed"
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(B, 0.0, 5.0), (C, 5.0, DURATION)]
    assert "layout_windows" not in saved, "no picture is left under her own take"
    assert saved["media_id"] == B, "8: the hidden fill names a picture a window shows (pinned)"
    assert_lane_is_sound(saved, DURATION)
    assert _drawn(job) == ([(0.0, 5.0), (5.0, DURATION)], [])


def test_a_sequence_rewrites_only_her_own_take_on_a_lane_laid_out_per_part(monkeypatch):
    job = bars_job(monkeypatch, PLANNED)
    _, compiled = chat(job, {"op": "set_background_sequence", "asset_ids": [B, C]})
    saved = commit(job, compiled)
    assert _spans(saved["windows"]) == [(B, 0.0, 5.0), (C, 5.0, DURATION)]
    # The parts drawn small and as the picture alone keep their layout; her own take, which
    # would hide the new pictures at the start and the end, is gone.
    assert _layouts(saved) == [(2.0, 5.0, "small"), (5.0, 8.0, "picture")]
    assert_lane_is_sound(saved, DURATION)


# ------------------------------------------------------------- 4. the corner


def test_the_corner_keeps_her_own_take_in_the_gaps(monkeypatch):
    job = bars_job(monkeypatch)
    parsed, compiled = chat(job, {"op": "set_speaker_frame", "preset": "small_bottom_right"})
    assert parsed.outcome == "proposed"
    saved = commit(job, compiled)
    assert saved["speaker_frame"] == CORNER
    assert _layouts(saved) == [(3.0, 5.0, "own")]
    assert _spans(saved["windows"]) == _spans(EDITOR["windows"])
    assert_lane_is_sound(saved, DURATION)
    layer = _recipe(job).speaker_background
    assert layer.speaker_frame.model_dump() == CORNER
    assert _drawn(job)[1] == [(3.0, 5.0, "own")]
    # The same ask again is a plain "already there", not a second change.
    with pytest.raises(KriaEditorOpError, match="already there"):
        chat(job, {"op": "set_speaker_frame", "preset": "small_bottom_right"})


def test_the_corner_replaces_the_layout_per_part_but_not_the_parts_with_no_picture(monkeypatch):
    """KRI-1558: "keep me in the corner the whole time" on the planner's sections replaces the
    parts drawn small or as the picture alone with the one corner. The parts the planner left as
    her own video (no picture behind her) stay that way, like a gap trimmed in the editor: the
    two cannot be told apart, and a corner there would show her over the hidden fill."""
    job = bars_job(monkeypatch, PLANNED)
    _, compiled = chat(job, {"op": "set_speaker_frame", "preset": "small_bottom_right"})
    saved = commit(job, compiled)
    assert saved["speaker_frame"] == CORNER
    assert _layouts(saved) == [(0.0, 2.0, "own"), (8.0, DURATION, "own")]
    assert_lane_is_sound(saved, DURATION)


# ------------------------------------------------- the review's flow: a gap survives framing

# Emir's review (Tadic, #prs 2026-12-06): "trim a gap, reframe elsewhere, Save/reopen, then make
# a separate framing request in chat. The gap must still show the original footage."
CUSTOM = {"width_fraction": 0.5, "x_fraction": 0.3, "y_fraction": 0.6}
# The editor's lane after the creator trims A back to 3 s (3-5 s is her own take) and then drags
# herself small to a spot of her own while B plays (a `small` row with that frame over 5-8 s).
REFRAMED = EDITOR | {
    "layout_windows": [
        _own(3.0, 5.0),
        {"start_s": 5.0, "end_s": 8.0, "layout": "small", "speaker_frame": CUSTOM},
    ]
}
GAP = (3.0, 5.0, "own")


def editor_save(job, lane: dict) -> None:
    """A later Save from the editor: the lane the app sends, on the baseline it last loaded."""
    gj.prepare_editor_commit(
        job,
        "subtitled",
        gj.EditorCommitRequest(
            base_generation=gj.variant_render_baseline(_variant(job)),
            speaker_background=copy.deepcopy(lane),
        ),
        user_id="owner",
        plan_item_id="item",
    )


def _reopened(job) -> dict:
    """The lane the editor loads when the project is opened again, rebuilt from the pinned phone
    recipe alone (the saved row removed first), so it is what the Save really kept."""
    from app.services.phone_subtitled_editor import (  # noqa: PLC0415
        PHONE_SUBTITLED_EDITOR_LANES_FIELD,
        project_phone_subtitled_editor_sections,
    )

    variant = copy.deepcopy(_variant(job))
    for key in ("speaker_background", PHONE_SUBTITLED_EDITOR_LANES_FIELD):
        variant.pop(key, None)
    return project_phone_subtitled_editor_sections(job.assembly_plan, variant)["speaker_background"]


@pytest.mark.parametrize(
    ("said", "op"),
    [
        (
            "make me small in the bottom right",
            {"op": "set_speaker_frame", "preset": "small_bottom_right"},
        ),
        ("put me bottom left instead", {"op": "set_speaker_frame", "preset": "small_bottom_left"}),
        ("put me back full screen", {"op": "clear_speaker_frame"}),
        ("zoom the pictures in a bit", {"op": "set_background_focus", "zoom": 1.5}),
    ],
    ids=["corner", "another corner", "full screen again", "zoom the pictures"],
)
def test_a_trimmed_gap_survives_a_reframe_a_save_a_reopen_and_a_chat_framing_ask(
    monkeypatch, said, op
):
    # 1. Trim a gap in the editor and Save.
    job = bars_job(monkeypatch, focus=True)
    assert GAP in _layouts(_variant(job)["speaker_background"])
    # 2. Reframe elsewhere in the editor and Save again.
    editor_save(job, REFRAMED)
    # 3. Reopen: the saved lane and the one rebuilt from the recipe both still have the gap.
    assert _layouts(_variant(job)["speaker_background"]) == [GAP, (5.0, 8.0, "small")]
    assert _layouts(_reopened(job)) == [GAP, (5.0, 8.0, "small")]
    assert GAP in _drawn(job)[1]
    # 4. A separate framing request in chat, through the real parser, compile and Save.
    parsed, compiled = chat(job, op, say=said)
    assert parsed.outcome == "proposed", parsed.reply
    saved = commit(job, compiled)
    # The gap still shows the original footage: saved, reopened, and in what the phone draws.
    assert GAP in _layouts(saved), saved.get("layout_windows")
    assert GAP in _layouts(_reopened(job))
    assert GAP in _drawn(job)[1]
    assert _spans(saved["windows"]) == _spans(EDITOR["windows"]), "no picture moved into the gap"
    assert_lane_is_sound(saved, DURATION)
    # And the ask itself was done.
    if op["op"] == "set_speaker_frame":
        from app.kria.portable_speaker_background import SPEAKER_FRAME_PRESETS  # noqa: PLC0415

        assert saved["speaker_frame"] == SPEAKER_FRAME_PRESETS[op["preset"]]
        assert _layouts(saved) == [GAP], "the one corner replaces the frame she set by hand"
    elif op["op"] == "clear_speaker_frame":
        assert "speaker_frame" not in saved and _layouts(saved) == [GAP]
    else:
        assert all(window["focus"]["zoom"] == 1.5 for window in saved["windows"])
        assert _layouts(saved) == [GAP, (5.0, 8.0, "small")]


def test_the_gap_check_notices_a_lane_whose_gap_was_lost(monkeypatch):
    """The negative control of the flow above: the lane the corner op wrote before this fix (every
    layout row stripped) fails the same checks."""
    job = bars_job(monkeypatch)
    editor_save(job, REFRAMED)
    lost = {k: v for k, v in REFRAMED.items() if k != "layout_windows"} | {"speaker_frame": CORNER}
    editor_save(job, lost)
    assert GAP not in _layouts(_variant(job)["speaker_background"])
    assert GAP not in _drawn(job)[1]
    with pytest.raises(AssertionError, match="hidden fill shows"):
        assert_lane_is_sound(lost, DURATION)


# ------------------------------------------------------------- 5, 6, 11. a plain colour


def test_a_colour_on_a_lane_of_bars_asks_where_instead_of_changing_what_nobody_sees(monkeypatch):
    job = bars_job(monkeypatch, colour=True)
    assert _snapshot(job)["background"]["color_available"] is True
    before = copy.deepcopy(_variant(job)["speaker_background"])
    parsed, compiled = chat(job, {"op": "set_background_color", "color": "white"})
    assert parsed.outcome == "clarification" and parsed.needs_clarification
    assert parsed.ops == [] and compiled is None
    assert parsed.reply == bars.FILL_HIDDEN_QUESTION
    assert "replace all of them" in parsed.reply
    assert _variant(job)["speaker_background"] == before
    with reply_language_for("tr"):
        turkish, _ = chat(job, {"op": "set_background_color", "color": "beyaz"})
    assert turkish.reply == bars.FILL_HIDDEN_QUESTION_TR


def test_the_answer_replace_them_all_puts_the_colour_behind_the_whole_video(monkeypatch):
    job = bars_job(monkeypatch, colour=True)
    parsed, compiled = chat(
        job,
        {"op": "remove_background"},
        {"op": "set_background_color", "color": "white"},
        say="replace all of them",
    )
    assert parsed.outcome == "proposed"
    assert [op["op"] for op in parsed.ops] == ["remove_background", "set_background_color"]
    assert commit(job, compiled) == {"kind": "color", "color": "#FFFFFF"}
    layer = _recipe(job).speaker_background
    assert layer.uses_color and layer.color == "#FFFFFF"
    assert not layer.windows and not layer.layout_windows


def test_a_colour_after_an_op_that_made_the_lane_bars_is_refused_in_the_same_words(monkeypatch):
    """11: the parser saw a lane whose fill showed; the first op hid it (a sequence tiles the
    video), so the colour is judged on what that op left, not on the saved lane."""
    fill_only = {"media_id": A, "kind": "image", "source_start_s": 0.0}
    job = bars_job(monkeypatch, fill_only, colour=True)
    assert "fill_hidden" not in _snapshot(job)["background"]
    with pytest.raises(KriaEditorOpError, match="has nowhere to show"):
        chat(
            job,
            {"op": "set_background_sequence", "asset_ids": [B, C]},
            {"op": "set_background_color", "color": "white"},
        )


def test_a_bad_colour_or_a_closed_colour_gate_answers_as_before(monkeypatch):
    job = bars_job(monkeypatch)  # the colour gate is closed
    parsed, _ = chat(job, {"op": "set_background_color", "color": "white"})
    assert parsed.outcome != "clarification"
    assert "plain colour" in parsed.reply and parsed.reply != bars.FILL_HIDDEN_QUESTION
    job = bars_job(monkeypatch, colour=True)
    parsed, _ = chat(job, {"op": "set_background_color", "color": "mauve-ish"})
    assert parsed.outcome != "clarification"
    assert "isn't a colour I can use" in parsed.reply


# ------------------------------------------------------------- 12. the gate closed

# sha256 of everything a chat turn reads and writes on the EDITOR lane with the sections gate
# closed (`_closed_gate_record`), computed on origin/main c89a2ca66 before this change. Closing
# it by the flag or by an older app build gives the same record.
CLOSED_GATE_SHA256 = "caded7c7cfd2487fb9ab2e58e9c070e7c05adfe226345aabc637f4f2ce49ad99"


def _closed_gate_record(job) -> dict:
    snapshot = _snapshot(job)
    # Only what this lane owns, so a later change to another lane's snapshot or prompt does not
    # move the pin: the BACKGROUND section, its block of the prompt, and what the ops write.
    prompt = edit_copilot._with_v2_fragments(_format_snapshot(snapshot), snapshot)
    block = prompt.split("\nBACKGROUND BEHIND THE SPEAKER", 1)[1].split("\n\n", 1)[0]
    record: dict = {
        "background": snapshot["background"],
        "families": sorted(f for f in snapshot["allowed_op_families"] if "background" in f),
        "prompt_block": block,
        "teaches_sections": "THE SPEAKER'S PLACE PER PART" in prompt,
    }
    for name, ops in {
        "sequence": [{"op": "set_background_sequence", "asset_ids": [B, C]}],
        "corner": [{"op": "set_speaker_frame", "preset": "small_bottom_right"}],
        "colour": [{"op": "set_background_color", "color": "white"}],
        "remove": [{"op": "remove_background_window", "window_index": 2}],
        "retime": [{"op": "retime_background_window", "window_index": 2, "end_s": 7}],
    }.items():
        parsed, compiled = chat(job, *ops)
        record[name] = {
            "outcome": parsed.outcome,
            "reply": parsed.reply,
            "rejections": parsed.rejection_reasons,
            "changes": compiled.changes if compiled else None,
            "document": (
                compiled.payload.speaker_background.model_dump(exclude_none=True)
                if compiled and compiled.payload.speaker_background is not None
                else None
            ),
        }
    return record


def _close(monkeypatch, how: str) -> None:
    if how == "flag_off":
        monkeypatch.setattr(settings, "speaker_sections_enabled", False)
    else:
        set_client_protocol(OLD)


def _digest(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, default=str).encode()).hexdigest()


@pytest.mark.parametrize("how", ["flag_off", "old_build"])
def test_gate_closed_is_byte_identical_to_before(monkeypatch, how):
    job = bars_job(monkeypatch, colour=True)
    _close(monkeypatch, how)
    # The lane-of-bars rules are not even consulted while the gate is closed.
    monkeypatch.setattr(bars, "is_bars_shaped", lambda *_: pytest.fail("consulted"))
    record = _closed_gate_record(job)
    assert "fill_hidden" not in json.dumps(record)
    # What the ops did before this change, spelled out: the sequence and the colour keep every
    # layout row, the corner strips them, and the two section ops are not offered at all.
    assert record["sequence"]["document"]["layout_windows"] == EDITOR["layout_windows"]
    assert record["colour"]["document"]["layout_windows"] == EDITOR["layout_windows"]
    assert record["colour"]["document"]["windows"] == EDITOR["windows"]
    assert "layout_windows" not in record["corner"]["document"]
    assert record["remove"]["document"] is None and record["retime"]["document"] is None
    assert _digest(record) == CLOSED_GATE_SHA256


def test_the_closed_gate_digest_notices_a_changed_op(monkeypatch):
    """The negative control of the pin: with the gate open the same record is different."""
    job = bars_job(monkeypatch, colour=True)
    assert _digest(_closed_gate_record(job)) != CLOSED_GATE_SHA256
