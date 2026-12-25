"""KRI-1847 PR B: a researched place label stays on the clips that show the place.

Incident: prod thread 205cf2de (2026-12-17, Turkish chat, Montage, design A2). The
"Ollantaytambo" heading and its detail ran from 8.12 s to 16.5 s over three clips: a 1.63 s
mountain road, the stone stairs (5.13 s) and a 1.7 s square. Only the stairs are Ollantaytambo.
T1 (read-only admin GET): `_design_windows` joins a clip shorter than 2 s to its neighbour and
folds a short last clip back into the window before it. The job's story parts had one part for
all clips with no place, so nothing stopped the join. The writer quoted the stairs
(`visual_quote`), and the label was placed over the whole joined window. The label running past
the stairs then blocked every later editor-chat explanation over those clips.

Journey: the draft's snapshot -> `design_windows` -> the writer's answer (recorded shape, no
network) -> `designed_operations` -> the ops the creator approves.

Failure modes written before the fix:
P1  A label whose quote only one clip of a joined window shows still covers every clip of the
    window (the prod shape).
P2  Narrowing makes the label unreadable: the quoted clip alone is shorter than a readable
    window, or too short for the heading and detail together. Then it must keep the window.
P3  A quote that every clip of the window shows is narrowed anyway.
P4  A quote shown by the first and last clip of a window, neither of which reads alone, loses
    the window: the label is cut to one unreadable clip. One label cannot skip the clip between
    them, so it keeps the window, as on main.
P5  The narrowed label keeps the window's media ids, so the binding names clips it is not on.
P6  A running guide (B1) line is moved off its window, so the bare-clip count calls it missing.

Added after review (Tadic, 2026-12-21, "clips 1 and 3 but not 2"):
P7  Clips 1 and 3 of a window show the quote and clip 2 does not: the label still covers clip 2
    although clip 3 reads alone. A label left off one clip that shows the place is fine; a label
    over a clip that is not the place is the incident.
"""

from __future__ import annotations

import pytest

from app.services.researched_text import (
    DesignedCopyOutput,
    ResearchEvidence,
    design_windows,
    designed_operations,
    uncovered_design_windows,
)

REQUEST = "Her yer için kaynaklı bir bilgi ekle"
FACT = "Ollantaytambo is an Inca settlement that has been lived in since the 13th century."
HEADING = "Ollantaytambo"
DETAIL = "Inca settlement lived in since the 13th century"


def _slot(media_id: str, start: float, end: float, seen: str) -> dict:
    return {
        "media_id": media_id,
        "output_start_s": start,
        "output_end_s": end,
        "duration_s": round(end - start, 3),
        "transition_after": "cut",
        "seen": {"text": seen, "provenance": "vision"},
        "visible_text": "",
    }


def _draft(road_s: float = 1.63, stairs_s: float = 5.13, square_s: float = 1.7) -> dict:
    """The prod first render's last three clips, after a titled opening clip."""
    road_end = 3.0 + road_s
    stairs_end = road_end + stairs_s
    end = stairs_end + square_s
    return {
        "slots": [
            _slot("street", 0.0, 3.0, "historic cobblestone street in a town"),
            _slot("road", 3.0, road_end, "mountain landscape and a winding road"),
            _slot("stairs", road_end, stairs_end, "walking up ancient Inca stone stairs"),
            _slot("square", stairs_end, end, "walking around a public historical square"),
        ],
        "text_bars": [
            {
                "id": "guided-title",
                "role": "generative_intro",
                "text": "Kutsal Vadi",
                "start_s": 0.0,
                "end_s": 2.2,
            }
        ],
        "copy_constraints": {},
        "total_duration_s": end,
    }


def _evidence() -> ResearchEvidence:
    return ResearchEvidence.model_validate(
        {
            "facts": [
                {
                    "id": "fact-0",
                    "text": FACT,
                    "sources": [{"title": "Gob", "url": "https://culturacusco.gob.pe/o"}],
                }
            ],
            "retrieved_at": "2026-12-17T12:58:03Z",
            "search_entry_html": "",
        }
    )


def _written(window_id: str, quote: str, *, heading: str = HEADING, text: str = DETAIL):
    return DesignedCopyOutput.model_validate(
        {
            "captions": [
                {
                    "window_id": window_id,
                    "heading": heading,
                    "text": text,
                    "evidence_ids": ["fact-0"],
                    "visual_quote": quote,
                }
            ]
        }
    )


def _only_window(snapshot: dict, design: str = "A2") -> dict:
    windows = design_windows(snapshot, design)
    assert len(windows) == 1, windows
    return windows[0]


def _placed(snapshot: dict, quote: str, **kwargs) -> list[dict]:
    window = _only_window(snapshot)
    ops, _missing = designed_operations(
        _written(window["id"], quote, **kwargs), _evidence(), snapshot, REQUEST, "A2"
    )
    return [op for op in ops if op.get("op") == "add_text"]


def _spans(ops: list[dict]) -> list[tuple[float, float]]:
    return [(op["start_s"], op["end_s"]) for op in ops]


def test_the_prod_window_joins_three_clips():
    """The precondition the fix rests on: road, stairs and square are one window."""
    window = _only_window(_draft())
    assert window["media_ids"] == ["road", "stairs", "square"]


def test_a_place_label_stays_on_the_clip_that_shows_the_place():
    """P1, P5: the stairs are quoted, so heading and detail sit on the stairs only."""
    snapshot = _draft()
    stairs = next(slot for slot in snapshot["slots"] if slot["media_id"] == "stairs")

    ops = _placed(snapshot, "ancient Inca stone stairs")

    assert [op["text"] for op in ops] == [HEADING, DETAIL]
    assert set(_spans(ops)) == {(stairs["output_start_s"], stairs["output_end_s"])}
    assert {tuple(op["research"]["media_ids"]) for op in ops} == {("stairs",)}


@pytest.mark.parametrize(
    "stairs_s,detail",
    [
        (1.9, "Inca settlement"),  # the quoted clip alone is shorter than a readable window
        (2.4, DETAIL),  # readable alone, but not for the heading and detail together
    ],
)
def test_a_label_too_long_for_its_clip_keeps_the_window(stairs_s, detail):
    """P2."""
    snapshot = _draft(road_s=1.0, stairs_s=stairs_s, square_s=1.0)
    window = _only_window(snapshot)

    ops = _placed(snapshot, "ancient Inca stone stairs", text=detail)

    assert set(_spans(ops)) == {(window["start_s"], window["end_s"])}


def test_a_quote_every_clip_shows_keeps_the_window():
    """P3: every clip of the window shows the quoted words."""
    snapshot = _draft()
    for slot in snapshot["slots"][1:]:
        slot["seen"]["text"] = "Inca terraces of Ollantaytambo seen from below"
    window = _only_window(snapshot)

    ops = _placed(snapshot, "Inca terraces of Ollantaytambo")

    assert set(_spans(ops)) == {(window["start_s"], window["end_s"])}


def test_a_quote_on_the_first_and_last_clip_keeps_both():
    """P4: neither quoting clip (1.63 s, 1.7 s) reads alone, and one label cannot skip the stairs
    between them, so it keeps the window, as on main."""
    snapshot = _draft()
    snapshot["slots"][1]["seen"]["text"] = "the Inca fortress walls above the road"
    snapshot["slots"][3]["seen"]["text"] = "the Inca fortress walls from the square"
    window = _only_window(snapshot)

    ops = _placed(snapshot, "Inca fortress walls")

    assert set(_spans(ops)) == {(window["start_s"], window["end_s"])}


def test_a_label_skips_the_clip_between_its_quotes_when_one_side_reads_alone():
    """P7, P5: road and square show the walls, the path between them does not. The square reads
    alone, so heading and detail sit on the square and never on the path."""
    snapshot = _draft(road_s=0.8, stairs_s=0.8, square_s=4.5)
    snapshot["slots"][1]["seen"]["text"] = "the Inca fortress walls above the road"
    snapshot["slots"][2]["seen"]["text"] = "walking up a dirt path"
    snapshot["slots"][3]["seen"]["text"] = "the Inca fortress walls from the square"
    assert _only_window(snapshot)["media_ids"] == ["road", "stairs", "square"]
    square = snapshot["slots"][3]

    ops = _placed(snapshot, "Inca fortress walls")

    assert [op["text"] for op in ops] == [HEADING, DETAIL]
    assert set(_spans(ops)) == {(square["output_start_s"], square["output_end_s"])}
    assert {tuple(op["research"]["media_ids"]) for op in ops} == {("square",)}


def test_a_guide_line_keeps_its_window():
    """P6: B1 lines are one per window; the bare-clip count reads windows as offered."""
    snapshot = _draft()
    windows = design_windows(snapshot, "B1")
    written = DesignedCopyOutput.model_validate(
        {
            "captions": [
                {
                    "window_id": row["id"],
                    "text": "Inca settlement",
                    "evidence_ids": ["fact-0"],
                    "visual_quote": row["seen"][0]["text"][:12],
                }
                for row in windows
            ]
        }
    )

    ops, missing = designed_operations(written, _evidence(), snapshot, REQUEST, "B1")

    assert missing == []
    assert uncovered_design_windows(ops, snapshot) == []
