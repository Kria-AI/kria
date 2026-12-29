"""KRI-1925: a chat caption height over an already saved one, through the real Save and reopen.

The captions' height is stored twice: lane-wide (``y_frac`` / ``caption_margin_v``) and inside the
look (``appearance`` / ``caption_editor_style.position_y_frac``), which the iPhone Editor and the
renderers read first. A chat move that reaches only one of them is lost on Save or on reopen.

``src/apps/ios/Tests/Fixtures/KRI1925CaptionHeights.json`` ties the two sides together.
``ChatDraftStagingTests`` opens ``saved``, stages ``chat``, must Save exactly ``sent``, and
reopens on ``reopened``. This file holds the server to the same rows: it answers ``saved``, the
chat's ops compile to ``chat``, and a Save of ``sent`` is answered as ``reopened`` and drawn at
``shown_y``.

Failure modes:

- H1  the lane-wide height is stored, the look keeps its old one: the reopened Editor jumps back.
- H2  both heights arrive and differ: the look's own, explicit height must win. The iPhone sends
      the two apart after the creator places every caption by hand; ``clash`` is such a Save.
- H3  the Save drops the rest of the saved look (alignment, width, outline colour, size).

KRI-1942, ``later_moves``: the unsaved draft already holds a height in its look, so a later
lane-wide move is hidden behind it and the chat still says "Done".

- H4  a second chat move, or one after a hand edit, leaves the look's older height in the draft.
- H5  "every line to 0.5", then a lane-wide 0.7, in two messages or in one: 0.5 stays.
- H6  moving the look's height drops the rest of the unsaved look, or a line's own height.
- H7  the reply names the one move twice.
- H8  "undo that" no longer brings back the draft from before the move.
- H10 the reply judges what the draft already held as this turn's change: a line's own height
      reads as a wrong destination, its own size as a size that was asked for.
- H11 the undo reply names two places for one move.
- H12 one line's change, or a new outline, drops the rest of the unsaved look, and with it the
      height every other caption is drawn at.
- H13 a nudge after a lane-wide move in the same message steps from the saved height.
- H9  the two heights of a draft read differently depending on the order of their keys.
"""

import copy
import json
from pathlib import Path

import pytest

from app.agents._schemas.text_element import TextElement
from app.pipeline.guided_story import _apply_guided_caption_meta, compile_guided_runtime_plan
from app.routes import generative_jobs as gj
from app.services import kria_editor_undo
from app.services.kria_editor_ops import (
    compile_editor_ops,
    editor_payload_dump,
    merge_editor_draft,
    project_editor_draft,
)
from app.services.kria_editor_ops_diff import describe_diff
from tests.routes.test_editor_commit import _arm, _narrated_guided_job
from tests.routes.test_phone_caption_chat_move import _assert_anchored_at, _variant, caption_job

FIXTURE = json.loads(
    (
        Path(__file__).resolve().parents[5]
        / "src/apps/ios/Tests/Fixtures/KRI1925CaptionHeights.json"
    ).read_text()
)
CASES = {case["name"]: case for case in FIXTURE["cases"]}


class _Video:
    """One rendered video, saved and read the way the Editor does it."""

    def __init__(self, monkeypatch, kind: str):
        self.kind = kind
        if kind == "talking":
            self.job, self.variant_id = caption_job(monkeypatch), "subtitled"
        else:
            _arm(monkeypatch)
            monkeypatch.setattr(gj.settings, "guided_story_editor_v2_enabled", True)
            monkeypatch.setattr(gj, "_TEXT_ELEMENTS_ENABLED", True)
            self.job, self.variant_id = _narrated_guided_job(), "song_text"
        self.rendered = copy.deepcopy(self.job.assembly_plan)

    def save(self, caption_meta: dict) -> None:
        variant = _variant(self.job)
        revision = gj._guided_v2_revision(self.job, variant)
        gj.prepare_editor_commit(
            self.job,
            self.variant_id,
            gj.EditorCommitRequest(
                caption_meta=caption_meta,
                base_generation=gj.variant_render_baseline(variant)
                or (revision or {}).get("base_generation"),
                guided_revision_number=revision["revision_number"] if revision else None,
            ),
            user_id="owner",
            plan_item_id="item",
        )

    def answered(self, like: dict) -> dict:
        """The fields of ``like`` as the server answers them to a phone that opens the video."""
        variant = gj._variants_for_response(self.job)[0]
        return {key: variant.get(key) for key in like}

    def assert_saves_as(self, case: dict) -> None:
        self.save(case["sent"])
        reopened = case["reopened"][self.kind]
        assert self.answered(reopened) == reopened
        self.assert_drawn_at(case["shown_y"])

    def assert_drawn_at(self, y_frac: float) -> None:
        if self.kind == "talking":
            _assert_anchored_at(self.job, y_frac)
            return
        runtime = compile_guided_runtime_plan(
            self.rendered["guided_story_execution_plan"],
            self.rendered["guided_edit"],
            _variant(self.job)["guided_edit_revision"],
        )
        rows, _hidden = _apply_guided_caption_meta(
            [TextElement.model_validate(row) for row in runtime["text_elements"]],
            runtime["editor_caption_meta"],
        )
        heights = {
            row.y_frac for row in rows if (row.source_params or {}).get("source") == "caption_cue"
        }
        assert heights == {y_frac}


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("kind", ["guided", "talking"])
def test_a_chat_height_over_a_saved_one_survives_save_and_reopen(monkeypatch, kind, name):
    case, saved, video = CASES[name], FIXTURE["saved"][kind], _Video(monkeypatch, kind)
    # The Editor's Save sends one caption_meta shape for both kinds of video.
    video.save(FIXTURE["saved"]["guided"]["caption_meta"])
    assert video.answered(saved) == saved
    video.assert_drawn_at(0.8)

    draft = compile_editor_ops(video.job, _variant(video.job), case["chat_ops"]).payload
    assert editor_payload_dump(draft)["caption_meta"] == case["chat"]

    video.assert_saves_as(case)


@pytest.mark.parametrize("kind", ["guided", "talking"])
def test_an_explicit_look_height_beats_the_lane_wide_one(monkeypatch, kind):
    video = _Video(monkeypatch, kind)
    video.save(FIXTURE["cases"][0]["sent"])
    video.assert_saves_as(FIXTURE["clash"])


LATER = {case["name"]: case for case in FIXTURE["later_moves"]}


def _turn(video: _Video, draft: dict, ops: list[dict]):
    """One chat turn over the unsaved ``draft``: its compile and the draft it leaves."""
    projected = project_editor_draft(_variant(video.job), draft, video.job)
    compiled = compile_editor_ops(video.job, projected, ops)
    return compiled, merge_editor_draft(draft, editor_payload_dump(compiled.payload))


def _unsaved(meta: dict | None) -> dict:
    return {"base_generation": "g1", **({"caption_meta": copy.deepcopy(meta)} if meta else {})}


@pytest.mark.parametrize("name", LATER)
@pytest.mark.parametrize("kind", ["guided", "talking"])
def test_a_later_lane_wide_height_replaces_the_older_unsaved_one(monkeypatch, kind, name):
    """H4, H5, H7."""
    case, video = LATER[name], _Video(monkeypatch, kind)
    video.save(FIXTURE["saved"]["guided"]["caption_meta"])

    draft = _unsaved(case["unsaved"])
    for ops in case["chat_turns"]:
        compiled, draft = _turn(video, draft, ops)
    assert draft["caption_meta"] == case["chat"]
    assert len(describe_diff(compiled.diff.entries)) == 1

    video.assert_saves_as(case)


@pytest.mark.parametrize("kind", ["guided", "talking"])
def test_a_later_height_keeps_the_rest_of_the_unsaved_look(monkeypatch, kind):
    """H6."""
    video = _Video(monkeypatch, kind)
    look = {
        "position_x_frac": 0.3,
        "position_y_frac": 0.8,
        "max_width_frac": 0.5,
        "stroke_color": "#445566",
        "line_overrides": {"line": {"position_y_frac": 0.2}},
    }
    before = _unsaved({"y_frac": 0.8, "size_px": 80, "color": "#ABCDEF", "appearance": look})
    _, after = _turn(video, before, [{"op": "set_caption_meta", "patch": {"y_frac": 0.4}}])
    expected = {**before["caption_meta"], "y_frac": 0.4, "font_set": False}
    assert after["caption_meta"] == {**expected, "appearance": {**look, "position_y_frac": 0.4}}


@pytest.mark.parametrize(
    "unsaved",
    [
        {"y_frac": 0.6, "appearance": {"position_y_frac": 0.6, "stroke_color": "#445566"}},
        {"y_frac": 0.8, "appearance": {"position_y_frac": 0.5}},
        {"appearance": {"position_y_frac": 0.5}},
    ],
    ids=["same", "apart", "look-only"],
)
@pytest.mark.parametrize("kind", ["guided", "talking"])
def test_undoing_a_later_height_brings_back_the_draft_before_it(monkeypatch, kind, unsaved):
    """H8."""
    video = _Video(monkeypatch, kind)
    saved, prior = _variant(video.job), _unsaved(unsaved)
    compiled, written = _turn(video, prior, [{"op": "set_caption_meta", "patch": {"y_frac": 0.4}}])
    record = kria_editor_undo.chat_record(
        editor_payload_dump(compiled.payload), compiled.before, turn_id="t", base_job_id="j"
    )
    sealed = kria_editor_undo.seal(
        record,
        job=video.job,
        saved=saved,
        prior=prior,
        written=written,
        before=compiled.before,
        changes=compiled.changes,
    )
    assert sealed is not None
    _, undone = kria_editor_undo._replay(sealed, written, "g1")  # noqa: SLF001
    assert undone["caption_meta"]["appearance"] == unsaved["appearance"]
    assert undone["caption_meta"].get("y_frac") == unsaved.get("y_frac")


@pytest.mark.parametrize("keys", [("y_frac", "appearance"), ("appearance", "y_frac")])
def test_the_looks_height_is_read_whatever_order_the_draft_holds_the_two(monkeypatch, keys):
    """H9."""
    video = _Video(monkeypatch, "talking")
    heights = {"y_frac": 0.8, "appearance": {"position_y_frac": 0.5}}
    draft = _unsaved({key: heights[key] for key in keys})
    projected = project_editor_draft(_variant(video.job), draft, video.job)
    assert projected["caption_editor_style"]["position_y_frac"] == 0.5


def _look(**own) -> dict:
    return {"position_y_frac": 0.8, "max_width_frac": 0.5, "stroke_color": "#445566", **own}


@pytest.mark.parametrize("own", [{"position_y_frac": 0.2}, {"size_px": 90}], ids=["place", "size"])
def test_the_reply_is_judged_on_the_move_alone(monkeypatch, own):
    """H10."""
    video = _Video(monkeypatch, "talking")
    draft = _unsaved({"y_frac": 0.8, "appearance": _look(line_overrides={"line": own})})
    compiled, _ = _turn(video, draft, [{"op": "set_caption_meta", "patch": {"y_frac": 0.5}}])
    entries = [entry for entry in compiled.diff.entries if entry.lane == "caption_meta"]
    assert [(entry.field, entry.targets[0].after) for entry in entries] == [("y_frac", 0.5)]


def test_two_different_heights_read_as_the_one_that_is_drawn(monkeypatch):
    """H11: what an Undo puts back when the look's height and the lane-wide one were apart."""
    video = _Video(monkeypatch, "talking")
    draft = _unsaved({"y_frac": 0.85, "appearance": {"position_y_frac": 0.7}})
    both = {"y_frac": 0.85, "appearance": {"position_y_frac": 0.5}}
    compiled, _ = _turn(video, draft, [{"op": "set_caption_meta", "patch": both}])
    entries = [entry for entry in compiled.diff.entries if entry.lane == "caption_meta"]
    assert [entry.field for entry in entries] == ["appearance"]
    assert entries[0].targets[0].after == {"position_y_frac": 0.5}


@pytest.mark.parametrize(
    ("op", "change"),
    [
        (
            {"op": "patch_caption_line", "cue_id": "line", "size_px": 60},
            {"line_overrides": {"line": {"size_px": 60}}},
        ),
        (
            {"op": "set_caption_meta", "patch": {"appearance": {"stroke_color": "#112233"}}},
            {"stroke_color": "#112233"},
        ),
    ],
    ids=["one line", "outline"],
)
@pytest.mark.parametrize("then_move", [False, True])
def test_another_look_change_keeps_the_unsaved_look(monkeypatch, op, change, then_move):
    """H12."""
    video = _Video(monkeypatch, "talking")
    _variant(video.job)["caption_cues"][0]["id"] = "line"
    draft = _unsaved({"y_frac": 0.8, "appearance": _look(position_y_frac=0.5)})
    ops = [op, *([{"op": "set_caption_meta", "patch": {"y_frac": 0.4}}] if then_move else [])]
    compiled, after = _turn(video, draft, ops)
    expected = _look(position_y_frac=0.4 if then_move else 0.5, **change)
    assert after["caption_meta"]["appearance"] == expected
    told = {entry.field: entry.targets[0].after for entry in compiled.diff.entries}
    assert told["appearance"] == change


def test_a_nudge_steps_from_the_move_before_it(monkeypatch):
    """H13."""
    video = _Video(monkeypatch, "talking")
    video.save(FIXTURE["saved"]["guided"]["caption_meta"])
    ops = [
        {"op": "set_caption_meta", "patch": {"y_frac": 0.4}},
        {"op": "patch_caption_line", "all": True, "position_y_delta": 0.05},
    ]
    _, after = _turn(video, _unsaved(None), ops)
    assert after["caption_meta"]["appearance"]["position_y_frac"] == pytest.approx(0.45)
