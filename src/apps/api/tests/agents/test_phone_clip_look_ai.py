"""Chat puts Golden Hour on the video clips of a phone edit (KRI-1996), through the real parser
and the real compiler.

Failure modes, one test each:
- the ask is still refused on a phone edit whose gate is open, or reaches the wrong clips;
- a look the phone cannot draw (olive film) is accepted or silently swapped;
- "every clip" puts a look on a photo, which the renderer refuses, or fails the whole ask;
- a tilted clip takes a look its Save refuses;
- an ask that changes nothing reports success;
- a closed gate changes the snapshot or the prompt, or lets an op that skips the parser through;
- a cloud edit loses its six looks or learns the phone's rule.
"""

from __future__ import annotations

import pytest

from app.agents import editor_ops_v2 as v2
from app.services.kria_editor_ops import KriaEditorOpError
from tests.agents.test_clip_dim_ai import _compile, _parse, _said, _snapshot, _three_clips

OPEN = {
    "text_elements": True,
    "timeline": True,
    "clips": {"looks": {"editable": True, "reason": None}},
}
CLOSED = {
    "text_elements": True,
    "timeline": True,
    "clips": {"looks": {"editable": False, "reason": "phone_edit_unsupported"}},
}
NO_ENTRY = {"text_elements": True, "timeline": True, "clips": {}}


def _phone_clips(**first) -> dict:
    """a.mp4 (video), b.jpg and c.png (photos) on a phone edit; ``first`` patches the video."""
    variant = _three_clips()
    variant["render_destination"] = "device"
    variant["ai_timeline"]["slots"][0].update(first)
    return variant


def _look(selector: dict, look: str) -> dict:
    return {"op": "patch_slots", "selector": selector, "patch": {"look_preset": look}}


def _looks(rows: list[dict]) -> list[str]:
    return [row.get("look_preset") or "none" for row in rows]


def test_golden_hour_reaches_the_video_clip_and_comes_off_again(monkeypatch):
    variant = _phone_clips()
    op = _look({"media_kind": "video"}, "golden_hour")
    parsed = _parse(_snapshot(monkeypatch, variant, OPEN), op, utterance="golden hour please")
    assert parsed.ops == [op]
    draft, rows = _compile(monkeypatch, variant, *parsed.ops)
    assert _looks(rows) == ["golden_hour", "none", "none"]
    assert _said(draft) == ["Changed the look of clip 1"]

    graded = _phone_clips(look_preset="golden_hour")
    off = _look({"slot_indexes": [0]}, "none")
    _, rows = _compile(monkeypatch, graded, *_parse(_snapshot(monkeypatch, graded, OPEN), off).ops)
    assert _looks(rows) == ["none", "none", "none"]


def test_another_look_is_refused_by_name_of_the_one_that_works(monkeypatch):
    variant = _phone_clips()
    op = _look({"media_kind": "video"}, "olive_film")
    parsed = _parse(_snapshot(monkeypatch, variant, OPEN), op, reply="Gave it an olive film look.")
    assert parsed.ops == []
    assert "Golden Hour is the only look" in parsed.reply
    assert "olive" not in parsed.reply
    with pytest.raises(KriaEditorOpError, match="only look"):
        _compile(monkeypatch, variant, op)


def test_every_clip_grades_the_videos_and_names_only_them(monkeypatch):
    variant = _phone_clips()
    _snapshot(monkeypatch, variant, OPEN)
    draft, rows = _compile(monkeypatch, variant, _look({"all": True}, "golden_hour"))
    assert _looks(rows) == ["golden_hour", "none", "none"]
    assert _said(draft) == ["Changed the look of clip 1"]
    with pytest.raises(KriaEditorOpError, match="not photos"):
        _compile(monkeypatch, variant, _look({"media_kind": "image"}, "golden_hour"))


def test_a_tilted_clip_is_refused_with_the_way_out(monkeypatch):
    variant = _phone_clips(tilt={"rotation_deg": 10.0})
    _snapshot(monkeypatch, variant, OPEN)
    with pytest.raises(KriaEditorOpError, match="Straighten it first"):
        _compile(monkeypatch, variant, _look({"slot_indexes": [0]}, "golden_hour"))


def test_an_ask_that_changes_nothing_says_so(monkeypatch):
    graded = _phone_clips(look_preset="golden_hour")
    _snapshot(monkeypatch, graded, OPEN)
    with pytest.raises(KriaEditorOpError, match="already have Golden Hour"):
        _compile(monkeypatch, graded, _look({"slot_indexes": [0]}, "golden_hour"))
    with pytest.raises(KriaEditorOpError, match="no look to remove"):
        _compile(monkeypatch, _phone_clips(), _look({"slot_indexes": [0]}, "none"))


@pytest.mark.parametrize("caps", [CLOSED, NO_ENTRY])
def test_a_closed_gate_keeps_the_phone_edit_as_it_was(monkeypatch, caps):
    variant = _phone_clips()
    snapshot = _snapshot(monkeypatch, variant, caps)
    assert snapshot["timeline_patch_capabilities"]["look_preset"] is False
    assert "golden_hour_only" not in snapshot["timeline_patch_capabilities"]
    assert "CLIP LOOK" not in v2.family_fragments(snapshot)
    op = _look({"slot_indexes": [0]}, "golden_hour")
    assert _parse(snapshot, op).ops == []
    with pytest.raises(KriaEditorOpError, match="Looks are not available"):
        _compile(monkeypatch, variant, op)


def test_a_cloud_edit_keeps_its_six_looks(monkeypatch):
    variant = _three_clips()
    snapshot = _snapshot(monkeypatch, variant, OPEN)
    assert "golden_hour_only" not in snapshot["timeline_patch_capabilities"]
    assert "CLIP LOOK" not in v2.family_fragments(snapshot)
    op = _look({"all": True}, "olive_film")
    assert _parse(snapshot, op).ops == [op]
    _, rows = _compile(monkeypatch, variant, op)
    assert _looks(rows) == ["olive_film"] * 3
