"""KRI-1844 PR A: "move the captions up a little" moves them up a little, says so, and a move
against the asked way is not applied.

Thread 2ca58f36 (Talk to Camera, TestFlight 2236): "altyazıları biraz yukarı taşı" sent
`patch_caption_line {all: true, position_y_frac: 0.76}` from 0.86, a correct small move up, and
the reply said "Altyazılar alt konuma taşındı, ama istediğin bu değil" ("moved to the bottom, but
that isn't what you asked for"). The wording names the band the captions ended in, and the brief
writer had typed the nudge as a caption spot, so the spot check called the move wrong. The
creator read it as a move down. The model also had no way to say "a little": it had to guess an
absolute height.

Failure modes, written before the code:

N1  A relative ask has no relative field, so the model guesses an absolute y (FM1).
N2  The server adds the step the wrong way (up is a smaller y).
N3  A step past the edge is applied as asked (off the 0.10-0.90 range), or a step that cannot
    move at all claims a change (FM2).
N4  A step on one line moves every line, or is measured from the shared height instead of the
    line's own (`test_kri1394_chat_ops::test_c8`, through the real parser).
N5  A move up that stays in the bottom band is announced as a move "to the bottom" (F2).
N6  A move that does reach a new band loses its band wording.
N7  A move against the way the brief asked (its typed caption spot lies above and the captions
    go down) is applied and only labelled afterwards (F3, D4).
N8  The direction check fires on a move toward the asked spot, or on one already inside it.
N9  A nudge is judged against the spot the brief writer typed for it ("biraz yukarı" typed as
    "middle"), so a correct small move reads "isn't what you asked for".
N10 A nudge away from the typed spot is called done.
N11 An absolute y and a step in one op: the server silently picks one.
N12 The new wording reaches a Turkish chat in English, or names a raw field.
N13 (with PR C's face guard) A step whose brief also typed a spot ("biraz yukarı" typed as
    "middle") counts as a named spot, so it skips the face guard and lands on her face. Only a
    named absolute height wins over the face (KRI-1177).
"""

from __future__ import annotations

import pytest

from app.kria.reply_language import reply_language_for
from app.routes import generative_jobs as gj
from app.services.kria_editor_ops import KriaEditorOpError, compile_editor_ops
from app.services.kria_editor_ops_diff import describe_diff
from tests.kria.kri1563_ledger_cases import run_case
from tests.routes.test_phone_caption_chat_move import (
    _assert_anchored_at,
    _variant,
    caption_job,
)

_INCIDENT_START_Y = 0.86


def _job(monkeypatch, *, y: float = _INCIDENT_START_Y):
    job = caption_job(monkeypatch)
    variant = _variant(job)
    variant["caption_editor_style"] = {
        **variant["caption_editor_style"],
        "alignment": "center",
        "position_x_frac": 0.5,
        "position_y_frac": y,
    }
    return job


def _nudge(delta: float, **target) -> list[dict]:
    return [{"op": "patch_caption_line", **(target or {"all": True}), "position_y_delta": delta}]


def _moved_y(compiled) -> float:
    return compiled.payload.caption_meta.appearance.position_y_frac


def test_a_little_up_moves_captions_up_by_one_step(monkeypatch):
    """N1 + N2, end to end: a step of 5% up lands 5% higher in the phone recipe after Save."""
    job = _job(monkeypatch)

    compiled = compile_editor_ops(job, _variant(job), _nudge(-0.05))

    assert _moved_y(compiled) == pytest.approx(_INCIDENT_START_Y - 0.05)
    gj.prepare_editor_commit(job, "subtitled", compiled.payload, user_id="owner", plan_item_id="i")
    _assert_anchored_at(job, _INCIDENT_START_Y - 0.05)


def test_a_step_past_the_edge_stops_at_the_edge_and_a_step_at_it_changes_nothing(monkeypatch):
    """N3: the step is clamped to the phone's 0.10-0.90 range; at the edge it is refused in
    plain words, so the reply never claims a move that did not happen."""
    near = _job(monkeypatch, y=0.12)
    assert _moved_y(compile_editor_ops(near, _variant(near), _nudge(-0.05))) == pytest.approx(0.10)

    at_edge = _job(monkeypatch, y=0.10)
    with pytest.raises(KriaEditorOpError) as refused:
        compile_editor_ops(at_edge, _variant(at_edge), _nudge(-0.05))
    assert "high" in str(refused.value)
    assert "_" not in str(refused.value)


def test_a_step_and_an_absolute_height_together_are_refused(monkeypatch):
    """N11: the op says one thing about the height, never two."""
    job = _job(monkeypatch)
    op = [
        {"op": "patch_caption_line", "all": True, "position_y_frac": 0.5, "position_y_delta": 0.05}
    ]

    with pytest.raises(KriaEditorOpError):
        compile_editor_ops(job, _variant(job), op)


@pytest.mark.parametrize(
    ("language", "small_up", "to_bottom", "to_middle"),
    [
        (
            "en",
            "Moved the captions up a little",
            "Moved the captions to the bottom",
            "Moved the captions to the middle",
        ),
        (
            "tr",
            "Altyazılar biraz yukarı taşındı",
            "Altyazılar alt konuma taşındı",
            "Altyazılar orta konuma taşındı",
        ),
    ],
)
def test_a_small_move_is_described_as_a_small_move(
    monkeypatch, language, small_up, to_bottom, to_middle
):
    """N5 + N6 + N12: the incident's own op (0.86 -> 0.76, both in the bottom band) and the
    nudge read as a small move up; a move that reaches the middle keeps its band words."""

    def phrases(ops):
        job = _job(monkeypatch)
        with reply_language_for(language):
            return describe_diff(compile_editor_ops(job, _variant(job), ops).diff.entries)

    incident = phrases([{"op": "patch_caption_line", "all": True, "position_y_frac": 0.76}])
    assert incident == [small_up]
    assert to_bottom not in incident
    assert phrases(_nudge(-0.05)) == [small_up]
    assert phrases([{"op": "patch_caption_line", "all": True, "position_y_frac": 0.5}]) == [
        to_middle
    ]


@pytest.mark.parametrize(
    "ops",
    [
        [{"op": "patch_caption_line", "all": True, "position_y_frac": 0.88}],
        _nudge(0.05),
        [{"op": "set_caption_meta", "patch": {"y_frac": 0.88}}],
    ],
    ids=["absolute", "nudge", "lane_height"],
)
def test_a_move_against_the_asked_direction_is_not_applied(monkeypatch, ops):
    """N7: the brief typed "top" this turn and the captions sit at 0.76: a move down is refused
    before anything is written, in words that say which way was asked."""
    job = _job(monkeypatch, y=0.76)

    with pytest.raises(KriaEditorOpError) as refused:
        compile_editor_ops(job, _variant(job), ops, caption_spot="top")

    reason = str(refused.value)
    assert "lower" in reason and "higher" in reason, reason
    assert "_" not in reason


@pytest.mark.parametrize(
    ("spot", "start_y", "ops"),
    [
        ("middle", 0.86, _nudge(-0.05)),
        ("middle", 0.86, [{"op": "patch_caption_line", "all": True, "position_y_frac": 0.5}]),
        ("bottom", 0.86, _nudge(-0.05)),
        ("bottom", 0.86, [{"op": "set_caption_meta", "patch": {"y_frac": 0.80}}]),
    ],
    ids=["nudge_toward", "absolute_toward", "inside_spot", "inside_spot_lane"],
)
def test_a_move_toward_or_inside_the_asked_spot_is_applied(monkeypatch, spot, start_y, ops):
    """N8: only a move that goes away from a spot the captions are not in is refused."""
    job = _job(monkeypatch, y=start_y)

    compiled = compile_editor_ops(job, _variant(job), ops, caption_spot=spot)

    assert "caption_meta" in compiled.payload.model_dump(exclude_none=True)


def _ledger_case(delta: float) -> dict:
    return {
        "id": "kri1844-nudge",
        "language": "tr",
        "harness": "talking",
        "requirements": [
            {
                "id": "r2",
                "kind": "style",
                "description": "altyazıları biraz yukarı taşı",
                # What the brief writer typed for the nudge in thread 2ca58f36.
                "facts": {"caption_position": "middle"},
            }
        ],
        "ops": _nudge(delta),
        "expect": {},
    }


def test_a_nudge_does_not_become_a_caption_slot(monkeypatch):
    """N9 + N10: a nudge toward the typed spot is done and says so; a nudge away is not."""
    toward = run_case(_ledger_case(-0.05), monkeypatch).receipts["r2"]
    assert toward.status == "met", toward
    assert "Altyazılar biraz yukarı taşındı" in toward.reason
    assert "istediğin bu değil" not in toward.reason

    away = run_case(_ledger_case(0.05), monkeypatch).receipts["r2"]
    assert away.status != "met", away


def test_the_runtime_reads_the_spot_this_turn_typed():
    """N7 wiring: the compile gets the spot from this turn's typed brief facts only; a
    requirement with no spot and two different spots name none."""
    from app.kria.brief import BriefUpdate
    from app.tasks.kria_runtime import _typed_caption_spot

    top = BriefUpdate(
        kind="style",
        scope="global",
        description="captions at the top",
        facts={"caption_position": "top"},
    )
    plain = BriefUpdate(
        kind="style", scope="global", description="bigger captions", facts={"caption_size": "large"}
    )
    middle = BriefUpdate(
        kind="style", scope="global", description="middle", facts={"caption_position": "middle"}
    )

    assert _typed_caption_spot((top, plain)) == "top"
    assert _typed_caption_spot((plain,)) is None
    assert _typed_caption_spot((top, middle)) is None


def test_a_step_is_no_named_spot_and_still_stops_before_the_face(monkeypatch):
    """N13: the brief typed "middle" for "biraz yukarı", and the step would reach the chin."""
    from app.services.phone_text_styling import CAPTION_FACE_BOXES_FIELD
    from tests.routes.test_kri1844_caption_face_guard import _FACE, _START_Y

    job = _job(monkeypatch, y=_START_Y)
    variant = _variant(job)
    variant[CAPTION_FACE_BOXES_FIELD] = {"version": 1, "boxes": [_FACE]}

    compiled = compile_editor_ops(
        job, variant, _nudge(-0.15), caption_spot_named=True, caption_spot="middle"
    )

    y = _moved_y(compiled)
    assert _START_Y - 0.15 < y < _START_Y, f"moved up, stopped short of the face; got {y}"
    assert compiled.notices, "the reply says why the captions stopped"
