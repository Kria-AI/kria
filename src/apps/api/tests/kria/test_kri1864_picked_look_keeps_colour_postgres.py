"""KRI-1864 (Emir, 2026-12-19: "A"): a title look she picked survives her title colour ask, drawn
in her colour.

TestFlight 2240: she picked a title look in the chat (two lines, two fonts, at the top), asked for
a yellow title, then said "Yeniden yap". The remake drew one plain yellow line in another font at
the lower left: the KRI-1660 rule turned her picked look off for any colour ask for the title.
Emir chose A: she asked for a colour, not a new look, so she gets her look in her colour.

Each link is the real code, as in the KRI-1660 tests whose helpers this file reuses: the planner's
choice gate records her tap, approval freezes it, the real dispatch stamps the job on real
PostgreSQL from the request it is made from, and the route's real phone writer draws it (Talking:
`_run_generative_job`; Montage: the unified planner and the guided writer).

Ways this could go wrong, written before the code, and the guard for each:

C1 her picked look is still dropped by a colour ask (the incident): a pick plus "make the title
   red/yellow" in the request the job is made from is stamped (``source: creator``) and drawn in
   the picked pair's faces, on Talking and on Montage.
C2 the look is drawn in its own ink, so her colour is lost: every look line is her colour, in the
   editor's rows and in what the phone draws (the recipe's fill).
C3 a later pass takes her colour back: on light footage the legibility pass leaves her lines as
   she asked for them (``skipped: creator_styled``, no outline drawn on them), and the ink pass,
   run again on drawn rows without her colour, keeps it.
C4 the change reaches past a look she picked: a font ask still keeps the plain title (the KRI-1660
   test `test_her_answer_stamps_nothing_where_the_worker_would_not_draw_it` now asks for a font);
   the automatic look an editorial account gets still gives way to her colour; the chat still
   offers no looks after a colour ask, because its tiles are drawn in the look's own inks
   (`test_not_asked_when_she_asked_for_the_title_look_herself`, unchanged).
C5 a colour she set on one look line in the editor is overwritten by the asked colour: hers wins.
C6 a job with no colour ask draws differently: the ink pass without her colour is the old pass
   (the KRI-1660 `test_every_other_answer_*` and ink tests, unchanged).
"""

from __future__ import annotations

import pytest

from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_scene as scene_mod
from app.pipeline import intro_scene_pick as pick
from app.pipeline.canvas import PORTRAIT
from app.pipeline.phone_title_look import TITLE_LOOK_PARAM
from app.services.choice_questions import CONFLICT_INTRO_LOOK
from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD
from app.text_fold import fold_text
from tests.kria import test_kri1660_intro_look_e2e_postgres as talking
from tests.kria import test_kri1660_intro_look_routes_e2e_postgres as routes
from tests.kria.test_kri1660_intro_look_routes_e2e_postgres import _flags  # noqa: F401 - autouse
from tests.tasks.test_unified_montage_dispatch import harness  # noqa: F401 - pytest fixture

RED = "#FF0000"
YELLOW = "#FFFF00"


@pytest.fixture(autouse=True)
def _no_font_agent(monkeypatch):
    from app.services import phone_text_styling

    monkeypatch.setattr(phone_text_styling, "select_fonts", lambda *_a, **_k: {})


def _picked(question: dict, index: int = 1) -> str:
    assert question["kind"] == CONFLICT_INTRO_LOOK
    return [o for o in question["options"] if o["key"] != fit.PLAIN][index]["key"]


def _her_look_in(rows: list[dict], picked: str, colour: str) -> None:
    pair = scene_mod.FONT_PAIRS[picked]
    assert len(rows) >= 2, "her look was drawn, not one plain line"
    assert {row["font_family"] for row in rows} <= {pair.solid.family, pair.accent.family}
    assert {str(row["color"]).upper() for row in rows} == {colour}, "every line is her colour"


def _fill(colour: str) -> tuple[float, float, float]:
    return tuple(int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))


# -- C1, C2: her look, in her colour -----------------------------------------------------------


def test_a_talking_look_she_picked_is_drawn_in_the_colour_she_asked_for(monkeypatch):
    from tests.tasks.test_intro_scene_worker import _title_rows

    title = talking.EN
    user_id, thread_id, item_id, item = talking._seed(title)
    chat = talking._run(talking._chat(monkeypatch, user_id, thread_id, item, title, pick_key=1))
    picked = _picked(chat["asked"])
    plan, candidates = talking._dispatch(
        item_id, thread_id, chat["strategy"], request=f"{talking.REQUEST}, make the title red"
    )
    assert plan[PHONE_TEXT_STYLE_FIELD]["requested"]["title"]["color"] == RED
    stamp = plan[pick.INTRO_SCENE_ASK_FIELD]
    assert stamp["source"] == "creator" and stamp["look"] == picked

    job = talking._rendered(monkeypatch, plan, candidates)
    rows = _title_rows(job)
    _her_look_in(rows, picked, RED)
    assert " ".join(row["text"] for row in rows) == title
    receipt = job.assembly_plan["variants"][0]["opening_title_placement"]
    assert receipt["intro_scene"]["font_pair"] == picked


@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
def test_a_montage_remake_keeps_her_look_in_her_yellow(monkeypatch, harness, orientation):  # noqa: F811
    """The TestFlight 2240 remake: her answer rides on the strategy, the yellow ask is in the
    request the remake is made from, and the light top of her clips would swallow yellow."""
    title = routes.EN
    user_id, thread_id, item_id, item = routes._seed("montage", orientation)
    chat = routes._run(
        routes._chat(monkeypatch, "montage", user_id, thread_id, item, title, pick_key=1)
    )
    picked = _picked(chat["asked"])
    monkeypatch.setitem(
        routes.ROUTES["montage"], "request", "Make a montage from my day, make the title yellow"
    )
    plan, candidates, owner = routes._dispatch(
        "montage", item_id, thread_id, chat["strategy"], orientation=orientation
    )
    assert plan[PHONE_TEXT_STYLE_FIELD]["requested"]["title"]["color"] == YELLOW
    assert plan[pick.INTRO_SCENE_ASK_FIELD]["look"] == picked

    job = routes._montage(
        monkeypatch,
        harness,
        plan,
        candidates,
        owner,
        frames=[routes._LIGHT_TOP],
        orientation=orientation,
    )
    rows, layers = routes._montage_title(job)
    assert [row["id"] for row in rows] == [
        "guided-title",
        *(f"guided-title-line-{n}" for n in range(2, len(rows) + 1)),
    ]
    _her_look_in(rows, picked, YELLOW)
    assert " ".join(row["text"] for row in rows) == title
    variant = job.assembly_plan["variants"][0]
    assert variant[pick.INTRO_LOOK_FIT_FIELD]["intro_scene"]["font_pair"] == picked
    # C2: the phone draws her colour, not the look's ink.
    words = {fold_text(row["text"]) for row in rows}
    drawn = [
        run.fill
        for layer in layers
        if fold_text(" ".join(run.text for run in layer.runs)) in words
        for run in layer.runs
    ]
    assert drawn, "the recipe draws her look's lines"
    assert {(round(f.red, 3), round(f.green, 3), round(f.blue, 3)) for f in drawn} == {
        tuple(round(c, 3) for c in _fill(YELLOW))
    }
    # C3: yellow on a light top reads badly, but it is her colour: no outline is drawn on it.
    legibility = variant["title_legibility"]
    assert [line["id"] for line in legibility["lines"]] == [row["id"] for row in rows]
    assert any(line.get("skipped") == "creator_styled" for line in legibility["lines"])
    assert not any(line["treated"] for line in legibility["lines"])
    assert not any(row.get("stroke_color") for row in rows)


# -- C3, C5, C6: the ink pass ------------------------------------------------------------------


def _scene_rows() -> list[dict]:
    from tests.pipeline.test_intro_scene_pick import _scene_rows as fitted

    return fitted()


def _light_frames():
    from app.pipeline import caption_legibility as legibility

    return [legibility.GreyFrame(bytes([235]) * (270 * 480), 270, 480, 0.0, 30.0)]


def test_her_colour_is_every_scene_line_and_a_later_ink_pass_keeps_it():
    rows = _scene_rows()
    out = pick.intro_ink_pass(rows, _light_frames(), canvas=PORTRAIT, color=YELLOW)
    assert {row["color"] for row in out} == {YELLOW}
    assert all(row["source_params"][TITLE_LOOK_PARAM].get("colour_asked") for row in out)
    again = pick.intro_ink_pass(out, _light_frames(), canvas=PORTRAIT)
    assert {row["color"] for row in again} == {YELLOW}


def test_a_line_she_recoloured_in_the_editor_keeps_her_edit():
    from app.pipeline.informative_text import record_creator_edits

    rows = _scene_rows()
    edited = [dict(row, source_params=dict(row["source_params"])) for row in rows]
    edited[0]["color"] = "#FF00AA"
    record_creator_edits(rows, edited)
    out = pick.intro_ink_pass(edited, _light_frames(), canvas=PORTRAIT, color=YELLOW)
    assert out[0]["color"] == "#FF00AA"
    assert {row["color"] for row in out[1:]} == {YELLOW}


def test_without_her_colour_the_ink_pass_is_the_old_one():
    rows = _scene_rows()
    assert pick.intro_ink_pass(rows, _light_frames(), canvas=PORTRAIT, color=None) == (
        pick.intro_ink_pass(rows, _light_frames(), canvas=PORTRAIT)
    )


# -- C4: only a look she picked, and only a colour ask ---------------------------------------


def _gate(policy: dict, *, picked: bool) -> bool:
    from tests.pipeline.test_intro_scene_pick import POLICY

    return pick.intro_look_applies(
        route="talking",
        user_id=talking.EN,  # any id: the switches are opened below
        title=talking.EN,
        policy={**POLICY, **policy},
        strategy={},
        client_protocol=10_000,
        picked=picked,
    )


@pytest.mark.parametrize(
    ("asked", "picked", "applies"),
    [
        ({"color": RED}, True, True),  # C1: her look, in her colour
        ({"color": RED}, False, False),  # C4: an automatic look gives way to her colour
        ({"font_family": "Anton"}, True, False),  # C4: a font ask keeps the plain title
        ({"stroke_width": 3}, True, False),
        ({"shadow_enabled": False}, True, False),
        ({"color": RED, "font_family": "Anton"}, True, False),
        ({}, False, True),
    ],
)
def test_only_a_picked_look_outlives_only_a_colour_ask(monkeypatch, asked, picked, applies):
    from app.config import settings

    monkeypatch.setattr(type(settings), "intro_scene_for", lambda _s, _u: True)
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", 1)
    requested = {"requested": {"title": asked}} if asked else {}
    assert _gate(requested, picked=picked) is applies
    assert pick.asked_title_color(requested) == asked.get("color")
