"""Three scenes from one real prod thread (2026-12-16), as stored.

Failure modes, written before the rules:
- a line drawn across a text node in a colour that cannot be read against the text (a yellow
  strike line over a white "€150M" counter): the drawn-text check refuses it only at render, the
  retry repeats it and the scene fails for good, so the checker must name it first;
- a scene that is only the spoken words in one face at one size, which is what the captions already
  show, must be refused as plain captions;
- the good scene of the same thread (varied faces and sizes, a rule between rows) must pass both.
Controls: the same strike line in a colour that reads on the text passes.
"""

import copy
import json
from pathlib import Path

from app.pipeline import scene_design_rules as rules
from app.pipeline.scene_doc import check_scene_doc

FIXTURES = Path(__file__).parents[1] / "fixtures" / "scene_prod_2026_12_16"


def _doc(name: str):
    check = check_scene_doc(json.loads((FIXTURES / f"{name}.json").read_text()))
    assert check.doc is not None, check.issues
    return check.doc


def _codes(issues) -> list[str]:
    return [i.code for i in issues]


def test_a_line_across_text_it_cannot_be_read_against_is_named_before_the_render():
    issues = rules.line_over_text_issues(_doc("strike_over_figure"))
    assert _codes(issues) == ["line_over_text"]
    assert "fig" in issues[0].message and "strike" in issues[0].message


def test_the_same_strike_in_a_colour_that_reads_on_the_figure_passes():
    raw = json.loads((FIXTURES / "strike_over_figure.json").read_text())
    fixed = copy.deepcopy(raw)
    next(n for n in fixed["nodes"] if n["id"] == "strike")["color"] = "#000000"
    check = check_scene_doc(fixed)
    assert check.doc is not None
    assert rules.line_over_text_issues(check.doc) == []


def test_the_spoken_words_in_one_face_at_one_size_are_refused_as_plain_captions():
    assert _codes(rules.plain_caption_issues(_doc("caption_echo"))) == ["plain_captions"]


def test_the_good_scene_of_the_same_thread_passes_both_rules():
    doc = _doc("good_list")
    assert rules.plain_caption_issues(doc) == []
    assert rules.line_over_text_issues(doc) == []
