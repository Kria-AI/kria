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
- H2  both heights arrive and differ: the look's own, explicit height must win. The iPhone puts
      it in ``y_frac`` too before it saves, so ``clash`` sends the server the difference itself.
- H3  the Save drops the rest of the saved look (alignment, width, outline colour, size).
"""

import copy
import json
from pathlib import Path

import pytest

from app.agents._schemas.text_element import TextElement
from app.pipeline.guided_story import _apply_guided_caption_meta, compile_guided_runtime_plan
from app.routes import generative_jobs as gj
from app.services.kria_editor_ops import compile_editor_ops, editor_payload_dump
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
