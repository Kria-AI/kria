"""KRI-1844 PR C: a chat caption move never lands the captions on her face.

Thread 2ca58f36 (Talk to Camera, TestFlight 2236): "Hayır aşağı değil, altyazıları biraz yukarı
taşı" moved every caption from 0.76 to 0.62 (`patch_caption_line {all: true,
position_y_frac: 0.62}`), and the preview showed the captions on the speaker's face. The faces
were sampled when the video was made, then dropped, so a chat move could not see them.

Failure modes, written before the code:

G1  A chat move whose block overlaps a face the video was made with is applied as asked (the
    incident: 0.76 -> 0.62 onto the chin).
G2  The guard overshoots: it jumps past the face, or back to where the captions were, instead of
    stopping just short of the face on the way the creator asked.
G3  The guard stops the captions but the reply says nothing, so "moved up" reads as done.
G4  Generation never keeps the faces it sampled, so the guard has nothing to check.
G5  A spot the creator named ("put the captions in the middle") is overridden (KRI-1177: a named
    spot wins).
G6  A video made before faces were kept (no stored faces) refuses or changes a move.
G7  A move that stays clear of the face (or goes away from it) is changed or annotated.
G8  The kept face list grows with every sample instead of staying a few hundred bytes.
G9  (review) A stored style key with no value (None) crashes the turn instead of being read as
    the look's own value.
"""

from __future__ import annotations

import pytest

from app.pipeline import text_overlay_skia as cloud
from app.pipeline.phone_captions import caption_ink_box
from app.routes import generative_jobs as gj
from app.services.kria_editor_ops import compile_editor_ops
from app.services.phone_text_styling import (
    CAPTION_FACE_BOXES_FIELD,
    generation_style_fields,
    phone_text_policy_scope,
)
from tests.routes.test_phone_caption_chat_move import (
    _CANVAS_H,
    _FONT,
    _caption_layers,
    _variant,
    caption_job,
)

# A talking head on the 9:16 canvas, chin at 0.58: the incident's 0.62 block meets it.
_FACE = [0.30, 0.30, 0.70, 0.58]
_START_Y = 0.76
_INCIDENT_MOVE = [{"op": "patch_caption_line", "all": True, "position_y_frac": 0.62}]


def _job(monkeypatch, *, faces=True):
    job = caption_job(monkeypatch)
    variant = _variant(job)
    variant["caption_editor_style"] = {
        **variant["caption_editor_style"],
        "alignment": "center",
        "position_x_frac": 0.5,
        "position_y_frac": _START_Y,
    }
    if faces:
        variant[CAPTION_FACE_BOXES_FIELD] = {"version": 1, "boxes": [_FACE]}
    return job


def _moved_y(compiled) -> float:
    return compiled.payload.caption_meta.appearance.position_y_frac


def _ink_top(layers) -> float:
    typeface = cloud._resolve_typeface_for_overlay({"font_family": _FONT}).typeface
    boxes = [caption_ink_box(run, typeface) for layer in layers for run in layer.runs]
    return min(box[1] for box in boxes if box is not None)


def test_a_chat_move_does_not_put_captions_on_a_face(monkeypatch):
    """G1 + G2 + G3, end to end: the incident's move, through Save to the phone recipe."""
    job = _job(monkeypatch)

    compiled = compile_editor_ops(job, _variant(job), _INCIDENT_MOVE)

    y = _moved_y(compiled)
    assert 0.62 < y < _START_Y, f"moved up, stopped short of the face (G1/G2); got {y}"
    assert compiled.notices, "the reply must say why the captions stopped (G3)"
    assert all("_" not in notice for notice in compiled.notices), compiled.notices

    gj.prepare_editor_commit(job, "subtitled", compiled.payload, user_id="owner", plan_item_id="i")
    layers = _caption_layers(job)
    ink_top = _ink_top(layers)
    assert ink_top >= _FACE[3] * _CANVAS_H, (
        f"caption ink starts at {ink_top:.0f} px, on the face that ends at {_FACE[3] * _CANVAS_H}"
    )
    # Just short of the face: no more than a line of air between chin and captions (G2).
    assert ink_top - _FACE[3] * _CANVAS_H < 0.06 * _CANVAS_H


def test_the_lane_wide_height_move_is_guarded_too(monkeypatch):
    """G1 for the other chat op that moves every caption (`set_caption_meta.y_frac`)."""
    job = _job(monkeypatch)
    move = [{"op": "set_caption_meta", "patch": {"y_frac": 0.62}}]

    compiled = compile_editor_ops(job, _variant(job), move)

    y = compiled.payload.caption_meta.y_frac
    assert 0.62 < y < _START_Y, y
    assert compiled.notices


def test_a_named_spot_still_wins_over_the_face(monkeypatch):
    """G5: "put the captions in the middle" lands in the middle (KRI-1177)."""
    job = _job(monkeypatch)
    move = [{"op": "patch_caption_line", "all": True, "position_y_frac": 0.5}]

    compiled = compile_editor_ops(job, _variant(job), move, caption_spot_named=True)

    assert _moved_y(compiled) == pytest.approx(0.5)
    assert not compiled.notices


def test_a_video_without_kept_faces_moves_as_asked(monkeypatch):
    """G6: older videos keep today's behaviour (a known gap: they can still reach the face)."""
    job = _job(monkeypatch, faces=False)

    compiled = compile_editor_ops(job, _variant(job), _INCIDENT_MOVE)

    assert _moved_y(compiled) == pytest.approx(0.62)
    assert not compiled.notices


@pytest.mark.parametrize("target", [0.70, 0.84])
def test_a_move_clear_of_the_face_is_untouched(monkeypatch, target):
    """G7: a little up that stays under the chin, and a move down, are applied as asked."""
    job = _job(monkeypatch)
    move = [{"op": "patch_caption_line", "all": True, "position_y_frac": target}]

    compiled = compile_editor_ops(job, _variant(job), move)

    assert _moved_y(compiled) == pytest.approx(target)
    assert not compiled.notices


@pytest.mark.parametrize(
    "move",
    [
        _INCIDENT_MOVE,
        [{"op": "set_caption_meta", "patch": {"y_frac": 0.62}}],
    ],
)
def test_a_style_with_empty_values_is_still_guarded(monkeypatch, move):
    """G9: a stored style that holds a key with no value (None) reads the look's value; the
    move is guarded, never a crash of the turn."""
    job = _job(monkeypatch)
    variant = _variant(job)
    variant["caption_editor_style"] = {
        **variant["caption_editor_style"],
        "position_x_frac": None,
        "size_px": None,
    }

    compiled = compile_editor_ops(job, variant, move)

    assert compiled.notices


def test_generation_keeps_the_faces_it_sampled_small():
    """G4 + G8: the drawn faces are kept on the variant, rounded and capped."""
    faces = [
        {"start_s": i * 0.5, "end_s": i * 0.5 + 0.5, "box": (0.3011, 0.3004, 0.7023, 0.5801)}
        for i in range(400)
    ] + [
        {"start_s": 0.0, "end_s": 1.0, "box": (0.05 + 0.01 * i, 0.2, 0.25 + 0.01 * i, 0.4)}
        for i in range(60)
    ]
    with phone_text_policy_scope({"_face_boxes": faces}):
        fields = generation_style_fields()

    kept = fields[CAPTION_FACE_BOXES_FIELD]
    assert kept["version"] == 1
    # Widened outward onto the 0.01 grid, never shrunk onto her face.
    assert [0.3, 0.3, 0.71, 0.59] in kept["boxes"]
    assert len(kept["boxes"]) <= 32
    assert len(str(kept)) < 2000


def test_generation_without_faces_adds_no_field():
    """G4 control: nothing sampled, nothing kept (every other variant keeps its exact fields)."""
    with phone_text_policy_scope({"_face_boxes": []}):
        fields = generation_style_fields()

    assert CAPTION_FACE_BOXES_FIELD not in fields
