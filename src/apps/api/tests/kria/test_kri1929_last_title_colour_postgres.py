"""KRI-1929: the last colour she asked for the title is the one the video draws.

Phone test 12 (2026-12-26, the recheck of KRI-1864): she picked a title look, asked for a red
title, later for a yellow one, then "Videoyu baştan yeniden yap". The plan said the title stays
yellow (its strategy carried ``text_color`` #FFD24A) and the remake drew the picked look in its
own cream. The rule that reads her words gives up on a text with two colours, so the colour stayed
in the role-less ``all_text``, which a picked look ignores on purpose (KRI-1024, KRI-1633).

Each link is the real code, as in the KRI-1660 / KRI-1864 tests whose helpers this file reuses: the
choice gate records her tap, the real brief merge folds her messages, approval freezes both, the
real dispatch stamps the job on real PostgreSQL, and the route's real phone writer draws it.

Ways this could go wrong, written before the code, and the guard for each:

F1  the incident: two colours for the title over the chat, and the remake draws neither. In either
    order, the last one is drawn (`test_the_remake_of_this_chat_*`, `test_the_last_colour_wins`).
F2  a colour she took back ("Hayır, onu demedim") is drawn from her old words; or, with an earlier
    colour to go back to, the withdrawn one wins because it is the last one written.
F3  a withdrawn colour is read from the bound request's own "Superseded requirements" block, which
    comes last in the text.
F4  a colour for the captions or labels next to the title's is taken for the title's, or the
    title's colour is painted on every other text.
F5  a look she never picked (an automatic one) outlives her colour ask, "Just the title" and a video
    with no look at all lose it, or a title she typed as two lines does.
F6  a route is forgotten: Montage, Talking and Voiceover each draw it.
F7  Turkish says "başlığı", not "başlık", so the ask is not read as the title's; German has no word
    in the table at all; a colour outside the table (pink) is lost.
F8  her title's own words are read as a colour ("Kırmızı elbise").
F8b a colour of something in the footage, said after the title ("Title: X. Start with the yellow
    tram ... the blue tiles"), is painted on the title.
F8c a title she renamed ("Başlığı Mavi Tur yap", or twice in English) is read as a colour ask.
F9  a one-colour ask draws another shade than before. Which yellow is right is the open owner
    question U1 of PR #2816, so this change must not move it.
F10 two colours for two lines of one title, in one message, become one colour for both.
F11 the chat still offers looks in their own inks after a two-colour ask (KRI-1864 C4 says no), or
    offers them where dispatch would then refuse the pick: both read the same rule.
F13 (review) captions or labels that share the title's colour, or that she names in words the rule
    does not know ("the city names in blue"), lose theirs, or the title gets theirs.
F14 (review) "subtitles", "alt yazı" and "Untertitel" are read as the title, or "the title and
    captions yellow" is only the captions'.
F15 (review) her last colour has no word here ("cream", "navy") and an earlier one is drawn.
F16 (second review) the rule guesses. "The rest of the text white", "title & captions yellow", an
    unknown colour asked for the captions after "make the title bigger", orange captions next to a
    yellow title, a colour taken back that the captions still wear: whatever it cannot tell for
    sure, today's reading stays, and no other text ever loses the colour it has today.
F12 a chat without a brief (older projects) keeps today's reading where nothing better is known.
"""

from __future__ import annotations

import pytest

from app.kria import title_colour
from app.kria.brief import (
    BriefUpdate,
    CreativeBrief,
    apply_updates,
    bind_updates,
    start_fresh_updates,
)
from app.kria.brief_binding import BriefBinding
from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_scene_pick as pick
from app.pipeline.phone_title_look import TITLE_LOOK_ASK_FIELD, _look_params
from app.schemas.phone_text_style import effective_text_rule
from app.services.kria_editor_ops_diff import color_family
from app.services.phone_text_styling import (
    PHONE_TEXT_STYLE_FIELD,
    asked_text_policy,
    requested_style,
)
from app.text_fold import fold_text
from tests.kria import test_kri1660_intro_look_e2e_postgres as talking
from tests.kria import test_kri1660_intro_look_routes_e2e_postgres as routes
from tests.kria.test_kri1660_intro_look_routes_e2e_postgres import _flags  # noqa: F401 - autouse
from tests.kria.test_kri1864_picked_look_keeps_colour_postgres import (
    _fill,
    _her_look_in,
    _no_font_agent,  # noqa: F401 - autouse
    _picked,
)
from tests.tasks.test_unified_montage_dispatch import harness  # noqa: F401 - pytest fixture

RED, YELLOW = "#FF0000", "#FFFF00"  # what one ask alone draws today (`explicit_text_rule`)
MODEL_YELLOW, MODEL_RED = "#FFD24A", "#E53935"  # what the planner writes for the same words
PINK = "#FF69B4"

# The messages of thread "test 12", word for word, as approval pinned them.
CHAT = """\
Bu videolardan bir montaj yap. Başlık: Güzel bir gün
Kalın + kalem
Daha eğlenceli yap
Hayır onu demedim. sadece başlığı kırmızı yap
Daha eğlenceli yap
Hayır onu demedim sadece başlığı sarı yap
Başlığı sarı yap
Yeniden yap
Videoyu baştan yeniden yap"""
TITLE = "Güzel bir gün"


# -- her brief, folded by the real merge ----------------------------------------------------------


def _add(description, *, kind="style", scope="title", literal=None, **facts) -> dict:
    return {
        "operation": "add",
        "kind": kind,
        "scope": scope,
        "description": description,
        "literal": literal,
        "facts": facts,
    }


def _change(target: str, description: str) -> dict:
    return {**_add(description), "operation": "change", "target_requirement_id": target}


def _remove(target: str) -> dict:
    return {"operation": "remove", "target_requirement_id": target}


FRESH = "fresh"  # the extractor's typed ``starts_fresh``


def _brief(*turns: list | str) -> CreativeBrief:
    brief = CreativeBrief(version=0)
    for number, turn in enumerate(turns, 1):
        rows = [] if turn == FRESH else [BriefUpdate(**row) for row in turn]
        updates = start_fresh_updates(brief, rows) if turn == FRESH else bind_updates(brief, rows)
        brief = apply_updates(brief, updates, source_turn_id=str(number)).model_copy(
            update={"version": number}
        )
    return brief


def _incident_brief() -> CreativeBrief:
    """The six requirements of the pinned brief, r5 first red and then yellow, all withdrawn by the
    remake."""
    brief = _brief(
        [
            _add("Bu videolardan bir montaj yap.", scope="global", edit_format="montage"),
            _add("Bu videoları kullan.", kind="select", scope="global", all=True),
            _add(None, kind="text", literal=TITLE),
        ],
        [_add("Daha eğlenceli yap", scope="global")],
        [_add("sadece başlığı kırmızı yap")],
        [_add("Daha eğlenceli yap", scope="global")],
        [_change("r5", "başlığı sarı yap")],
        FRESH,
    )
    assert [req.id for req in brief.requirements] == [f"r{n}" for n in range(1, 7)]
    assert not brief.live()
    return brief


# -- F1: the incident, start to finish ------------------------------------------------------------


@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
def test_the_remake_of_this_chat_draws_her_look_in_yellow(monkeypatch, harness, orientation):  # noqa: F811
    monkeypatch.setitem(routes.LANGUAGE, TITLE, "tr")
    monkeypatch.setitem(
        routes.ROUTES["montage"], "request", CHAT.splitlines()[0]
    )  # what the look question was asked on
    user_id, thread_id, item_id, item = routes._seed("montage", orientation)
    chat = routes._run(
        routes._chat(monkeypatch, "montage", user_id, thread_id, item, TITLE, pick_key=1)
    )
    picked = _picked(chat["asked"])
    monkeypatch.setitem(routes.ROUTES["montage"], "request", CHAT)
    strategy = {**chat["strategy"], "text_color": MODEL_YELLOW}
    plan, candidates, owner = routes._dispatch(
        "montage", item_id, thread_id, strategy, orientation=orientation, brief=_incident_brief()
    )
    request = candidates["creator_request"]
    assert request.startswith("Full creator request (chronological):\n" + CHAT)
    assert "- r5: başlığı sarı yap" in request.partition("Superseded requirements")[2]

    # The three that disagreed: what the plan promised, the pinned policy, the drawn title.
    requested = plan[PHONE_TEXT_STYLE_FIELD]["requested"]
    assert color_family(requested["title"]["color"]) == "yellow" == color_family(MODEL_YELLOW)
    assert "all_text" not in requested, "her title's colour is not every text's"
    assert plan[pick.INTRO_SCENE_ASK_FIELD]["look"] == picked
    job = routes._montage(monkeypatch, harness, plan, candidates, owner, orientation=orientation)
    rows, layers = routes._montage_title(job)
    _her_look_in(rows, picked, requested["title"]["color"])
    assert fold_text(" ".join(row["text"] for row in rows)) == fold_text(TITLE)
    words = {fold_text(row["text"]) for row in rows}
    drawn = {
        (round(run.fill.red, 3), round(run.fill.green, 3), round(run.fill.blue, 3))
        for layer in layers
        if fold_text(" ".join(run.text for run in layer.runs)) in words
        for run in layer.runs
    }
    assert drawn == {tuple(round(c, 3) for c in _fill(requested["title"]["color"]))}


# -- F1, F6, F7: every route, every language, either order ----------------------------------------

_SAID = {
    "en": ("Make the title red", "Now make the title yellow"),
    "tr": ("Başlığı kırmızı yap", "Başlığı sarı yap"),
    "de": ("Mach den Titel rot", "Mach den Titel gelb"),
}


def _two_colours(language: str, last: str) -> tuple[str, CreativeBrief, str]:
    """Her two messages with ``last`` said last, the brief they leave and the planner's colour."""
    red, yellow = _SAID[language]
    first, then = (red, yellow) if last == "yellow" else (yellow, red)
    brief = _brief([_add(first)], [_change("r1", then)])
    return f"{first}\n{then}", brief, MODEL_YELLOW if last == "yellow" else MODEL_RED


def _title_colours(rows: list[dict]) -> set[str | None]:
    return {color_family(row["color"]) for row in rows}


@pytest.mark.parametrize("last", ["yellow", "red"])
@pytest.mark.parametrize("language", ["en", "tr", "de"])
@pytest.mark.parametrize("route", ["montage", "narrated", "talking"])
def test_the_last_colour_wins(monkeypatch, harness, route, language, last):  # noqa: F811
    said, brief, model = _two_colours(language, last)
    if route == "talking":
        user_id, thread_id, item_id, item = talking._seed(talking.EN)
        chat = talking._run(
            talking._chat(monkeypatch, user_id, thread_id, item, talking.EN, pick_key=1)
        )
        plan, candidates = talking._dispatch(
            item_id,
            thread_id,
            {**chat["strategy"], "text_color": model},
            request=f"{talking.REQUEST}\n{said}",
            brief=brief,
        )
        from tests.tasks.test_intro_scene_worker import _title_rows

        rows = _title_rows(talking._rendered(monkeypatch, plan, candidates))
    else:
        user_id, thread_id, item_id, item = routes._seed(route)
        chat = routes._run(
            routes._chat(monkeypatch, route, user_id, thread_id, item, routes.EN, pick_key=1)
        )
        shape = routes.ROUTES[route]
        monkeypatch.setitem(shape, "request", f"{shape['request']}\n{said}")
        plan, candidates, owner = routes._dispatch(
            route, item_id, thread_id, {**chat["strategy"], "text_color": model}, brief=brief
        )
        if route == "montage":
            rows, _ = routes._montage_title(
                routes._montage(monkeypatch, harness, plan, candidates, owner)
            )
        else:
            rows, _ = routes._narrated_title(routes._narrated(monkeypatch, plan, candidates, owner))
    assert plan[pick.INTRO_SCENE_ASK_FIELD]["look"] == _picked(chat["asked"])
    asked = plan[PHONE_TEXT_STYLE_FIELD]["requested"]["title"]["color"]
    assert color_family(asked) == last
    _her_look_in(rows, _picked(chat["asked"]), asked)


# -- F2, F3: a colour she took back ---------------------------------------------------------------


def _montage_policy(monkeypatch, said: str, brief: CreativeBrief, *, pick_key=1, **strategy):
    """One dispatched Montage of ``said``: ``(plan, candidates, owner, picked look)``."""
    user_id, thread_id, item_id, item = routes._seed("montage")
    chat = routes._run(
        routes._chat(monkeypatch, "montage", user_id, thread_id, item, routes.EN, pick_key=pick_key)
    )
    monkeypatch.setitem(
        routes.ROUTES["montage"], "request", f"{routes.ROUTES['montage']['request']}\n{said}"
    )
    plan, candidates, owner = routes._dispatch(
        "montage", item_id, thread_id, {**chat["strategy"], **strategy}, brief=brief
    )
    return plan, candidates, owner, chat


def test_a_colour_she_took_back_is_not_drawn(monkeypatch, harness):  # noqa: F811
    """The planner carries no colour and the brief's ask was removed: her look keeps its own ink."""
    plan, candidates, owner, chat = _montage_policy(
        monkeypatch,
        "Başlığı sarı yap\nHayır, onu demedim",
        _brief([_add("Başlığı sarı yap"), _add("Daha hızlı kes", scope="global")], [_remove("r1")]),
    )
    assert pick.asked_title_color(plan[PHONE_TEXT_STYLE_FIELD]) is None
    rows, _ = routes._montage_title(routes._montage(monkeypatch, harness, plan, candidates, owner))
    assert len(rows) >= 2
    # A look's own ink may be a yellow; a colour of hers is marked on every line it paints.
    assert not [row for row in rows if (_look_params(row) or {}).get(pick.COLOUR_ASKED_PARAM)]


@pytest.mark.parametrize(
    "brief",
    [
        _brief([_add("Başlığı kırmızı yap")], [_change("r1", "Başlığı sarı yap")], [_remove("r1")]),
        _brief(
            [_add("Başlığı kırmızı yap")],
            [_change("r1", "Başlığı sarı yap")],
            [_change("r1", "Başlığı kırmızı yap")],
        ),
        # The withdrawn yellow is the last colour in the bound request's text.
        _brief([_add("Başlığı kırmızı yap")], [_add("Başlığı sarı yap")], [_remove("r2")]),
    ],
    ids=["removed", "changed_back", "second_ask_removed"],
)
def test_a_colour_she_took_back_leaves_the_one_before_it(monkeypatch, harness, brief):  # noqa: F811
    plan, candidates, owner, chat = _montage_policy(
        monkeypatch,
        "Başlığı kırmızı yap\nBaşlığı sarı yap\nHayır, onu demedim",
        brief,
        text_color=MODEL_RED,
    )
    asked = plan[PHONE_TEXT_STYLE_FIELD]["requested"]["title"]["color"]
    assert color_family(asked) == "red"
    rows, _ = routes._montage_title(routes._montage(monkeypatch, harness, plan, candidates, owner))
    assert all(_look_params(row)[pick.COLOUR_ASKED_PARAM] for row in rows)
    _her_look_in(rows, _picked(chat["asked"]), asked)


# -- F4: a colour for other text ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "model"),
    [
        ("Make the title yellow, captions white", MODEL_YELLOW),
        ("Make the title yellow, captions white", "#FFFFFF"),
        ("Captions in white. Make the title yellow", MODEL_YELLOW),
        ("Make the labels blue\nMake the title yellow", "#0000FF"),
        ("Altyazılar beyaz olsun\nBaşlığı sarı yap", MODEL_YELLOW),
        ("Başlığı sarı yap\nEtiketler mavi olsun", MODEL_YELLOW),
    ],
)
def test_the_title_gets_its_own_colour_next_to_other_text(monkeypatch, said, model):
    plan, *_ = _montage_policy(
        monkeypatch, said, _brief([_add(said, scope="global")]), text_color=model
    )
    requested = plan[PHONE_TEXT_STYLE_FIELD]["requested"]
    assert color_family(requested["title"]["color"]) == "yellow"
    # The other text keeps what one reading of the whole text gives it today.
    assert requested["all_text"]["color"] == model


@pytest.mark.parametrize(
    "said",
    [
        "Make the captions yellow",
        "Altyazıları sarı yap",
        "Make the labels red\nmake the labels blue",
    ],
)
def test_a_colour_for_other_text_is_not_the_titles(monkeypatch, said):
    plan, *_ = _montage_policy(
        monkeypatch, said, _brief([_add(said, scope="global")]), text_color=MODEL_YELLOW
    )
    assert pick.asked_title_color(plan[PHONE_TEXT_STYLE_FIELD]) is None


# -- F5: the other looks --------------------------------------------------------------------------


def test_just_the_title_takes_the_last_colour(monkeypatch, harness):  # noqa: F811
    said, brief, model = _two_colours("tr", "yellow")
    plan, candidates, owner, _chat = _montage_policy(
        monkeypatch, said, brief, pick_key=fit.PLAIN, text_color=model
    )
    rows, _ = routes._montage_title(routes._montage(monkeypatch, harness, plan, candidates, owner))
    assert len(rows) == 1 and _title_colours(rows) == {"yellow"}


def test_a_video_with_no_look_takes_the_last_colour(monkeypatch, harness):  # noqa: F811
    said, brief, model = _two_colours("tr", "red")
    monkeypatch.setattr(routes.settings, "intro_look_ask_min_client_protocol", 999)
    plan, candidates, owner, chat = _montage_policy(
        monkeypatch, said, brief, pick_key=None, text_color=model
    )
    assert pick.INTRO_SCENE_ASK_FIELD not in plan
    rows, _ = routes._montage_title(routes._montage(monkeypatch, harness, plan, candidates, owner))
    assert len(rows) == 1 and _title_colours(rows) == {"red"}


def test_an_automatic_look_still_gives_way_to_her_colour(monkeypatch):
    """KRI-1864 C4, now for two colours as well: she never chose that look."""
    said, brief, model = _two_colours("en", "yellow")
    strategy = {"text_color": model, "opening_title": TITLE}
    policy = {"requested": requested_style(strategy, said, brief=brief)}
    assert pick.has_text_ask(policy) and not pick.has_look_ask(policy)


def test_a_two_line_title_takes_the_last_colour(monkeypatch):
    said, brief, model = _two_colours("tr", "yellow")
    plan, *_ = _montage_policy(
        monkeypatch, said, brief, text_color=model, opening_title="Güzel / bir gün"
    )
    assert color_family(plan[TITLE_LOOK_ASK_FIELD]["rule"]["color"]) == "yellow"


# -- F7, F8, F9, F10, F12: the reading, in the chat's own shapes ----------------------------------


def _title_colour(strategy: dict, said: str, brief: CreativeBrief | None = None) -> str | None:
    """What dispatch pins for ``said``: the bound request, superseded block and all."""
    request = said
    if brief is not None:
        request = BriefBinding.create("t", brief, full_creator_request=said).creator_request
    asked = requested_style({"opening_title": TITLE, **strategy}, request, brief=brief)
    return pick.asked_title_color({"requested": asked})


@pytest.mark.parametrize(
    ("said", "model"),
    [
        ("Make the title pink", PINK),
        ("Başlığı pembe yap", PINK),
        ("Mach den Titel rosa", PINK),
        ("Bitte einen rosafarbenen Titel, also den Titel in Rosa", PINK),
        ("Mach den Titel grün", "#2E7D32"),
        ("Başlığı turuncuya çevir", "#FF9800"),
        ("Make the title gold", "#FFD700"),
    ],
)
def test_a_colour_the_word_table_does_not_know_is_the_planners(said, model):
    assert _title_colour({"text_color": model}, said, _brief([_add(said)])) == model


@pytest.mark.parametrize("said", ["Başlığı sarı yap", "Başlığı sarıya çevir", "BAŞLIĞI SARI YAP"])
def test_the_usual_turkish_form_is_the_title(said):
    drawn = _title_colour({"text_color": MODEL_YELLOW}, said, _brief([_add(said)]))
    assert color_family(drawn) == "yellow"


def test_a_colour_word_in_her_title_is_not_an_ask():
    said = "Başlık: Kırmızı elbise\nBaşlığı sarı yap"
    strategy = {"opening_title": "Kırmızı elbise", "text_color": MODEL_YELLOW}
    brief = _brief([_add(None, kind="text", literal="Kırmızı elbise")], [_add("Başlığı sarı yap")])
    assert color_family(_title_colour(strategy, said, brief)) == "yellow"
    assert color_family(_title_colour(strategy, said)) == "yellow"


LISBON = (
    'Lisbon weekend recap. Title: "48h in Lisbon 🇵🇹". Start with the yellow tram and end on the '
    "sunset at the viewpoint. Put a short place label on these shots: Alfama, LX Factory, Belém "
    "Tower, Time Out Market, Pink Street. Use the two photos (the pastéis de nata and the blue "
    "tiles) somewhere in the middle."
)
MEROPE = (
    'Başlık: "Kolombiya tatlısı". Caro\'nun elinde siyah tepsiyle geldiği klip ilk olsun; beyaz '
    "tabağı gösteren klip en sonda."
)


@pytest.mark.parametrize("said", [LISBON, MEROPE])
@pytest.mark.parametrize("briefed", [True, False])
def test_a_colour_in_the_footage_is_not_the_titles(said, briefed):
    asked = _add(said[:300], scope="global")  # a requirement's own length limit
    assert _title_colour({}, said, _brief([asked]) if briefed else None) is None
    if said == LISBON:
        # Asked for later, beside the same footage.
        both = f"{said}\nMake the title red"
        later = _brief([asked], [_add("Make the title red")])
        assert _title_colour({"text_color": MODEL_RED}, both, later if briefed else None) == RED


@pytest.mark.parametrize(
    ("said", "model"),
    [
        ("Put the title on a black box and make the title yellow", MODEL_YELLOW),
        ("Başlığın arkasına siyah bir kutu koy\nBaşlığı sarı yap", MODEL_YELLOW),
        ("Make the title yellow\nMake the title bigger", MODEL_YELLOW),
    ],
)
@pytest.mark.parametrize("briefed", [True, False])
def test_what_else_she_says_about_the_title_leaves_its_colour(said, model, briefed):
    turns = [[_add(row)] for row in said.split("\n")]
    brief = _brief(*turns) if briefed else None
    assert color_family(_title_colour({"text_color": model}, said, brief)) == "yellow"


NAVY, BLUE, CREAM = "#1A237E", "#1E40FF", "#F5E6C8"
_YELLOW_TITLE = _add("Make the title yellow")
_RED_TITLE = _add("Make the title red")


def _drawn(said: str, brief: CreativeBrief | None, model: str | None, title: str = TITLE):
    """``(title, captions, labels)``: the colour each text of the video is pinned to."""
    request = said
    if brief is not None:
        request = BriefBinding.create("t", brief, full_creator_request=said).creator_request
    asked = requested_style({"opening_title": title, "text_color": model}, request, brief=brief)
    return tuple(
        effective_text_rule({}, asked, role).get("color") for role in ("title", "caption", "label")
    )


@pytest.mark.parametrize(
    ("turns", "model", "title", "captions", "labels"),
    [
        # Other text wears the title's colour too.
        ([_YELLOW_TITLE, _add("Make the captions yellow too", scope="global")], MODEL_YELLOW)
        + (MODEL_YELLOW, MODEL_YELLOW, None),
        ([_add("Make the captions yellow", scope="global"), _YELLOW_TITLE], MODEL_YELLOW)
        + (MODEL_YELLOW, MODEL_YELLOW, None),
        ([_add("Başlığı sarı yap"), _add("Altyazıları da sarı yap", scope="global")], MODEL_YELLOW)
        + (MODEL_YELLOW, MODEL_YELLOW, None),
        ([_RED_TITLE, _add("Make the title and captions yellow", scope="global")], MODEL_YELLOW)
        + (MODEL_YELLOW, MODEL_YELLOW, None),
        (
            [_add("Başlığı kırmızı yap"), _add("Başlığı ve altyazıları sarı yap", scope="global")],
            MODEL_YELLOW,
        )
        + (MODEL_YELLOW, MODEL_YELLOW, None),
        # Other text wears another one, in words the title rule does not know.
        ([_YELLOW_TITLE, _add("Put the city names in blue", scope="per_clip")], BLUE)
        + (YELLOW, None, BLUE),
        (
            [_add("Başlığı sarı yap"), _add("Şehir isimleri beyaz olsun", scope="per_clip")],
            "#FFFFFF",
        )
        + (YELLOW, None, "#FFFFFF"),
        (
            [_add("Mach den Titel rot"), _add("Mach die Untertitel gelb", scope="global")],
            MODEL_YELLOW,
        )
        + (RED, MODEL_YELLOW, None),
        ([_RED_TITLE, _add("Make the subtitles yellow", scope="global")], MODEL_YELLOW)
        + (RED, MODEL_YELLOW, None),
        ([_add("Başlığı kırmızı yap"), _add("Alt yazıları sarı yap", scope="global")], MODEL_YELLOW)
        + (RED, MODEL_YELLOW, None),
        # Her last colour is one no word list here knows.
        ([_RED_TITLE, _add("Make the title navy")], NAVY) + (NAVY, None, None),
        ([_RED_TITLE, _YELLOW_TITLE, _add("Make the title cream")], CREAM) + (CREAM, None, None),
        ([_add("Başlığı kırmızı yap"), _add("Başlığı lacivert yap")], NAVY) + (NAVY, None, None),
        ([_YELLOW_TITLE, _add("Make the title cream")], CREAM) + (CREAM, None, None),
        # The title's last ask is not a colour, and its colour is one.
        ([_YELLOW_TITLE, _add("Make the title bigger")], MODEL_YELLOW) + (YELLOW, None, None),
    ],
)
def test_every_text_keeps_its_own_last_colour(turns, model, title, captions, labels):
    said = "\n".join(turn["description"] for turn in turns)
    drawn = _drawn(said, _brief(*([turn] for turn in turns)), model)
    assert drawn[0] == title
    assert captions is None or drawn[1] == captions
    assert labels is None or drawn[2] == labels


ORANGE = "#FF9800"


@pytest.mark.parametrize(
    ("turns", "model"),
    [
        ([("Make the title red", "title"), ("Make the title & captions yellow", "global")], None),
        ([("Make the title red", "title"), ("Title/captions in yellow please", "global")], None),
        (
            [
                ("Make the title red", "title"),
                ("Make the title text and the captions yellow", "global"),
            ],
        )
        + (None,),
        (
            [("Başlığı kırmızı yap", "title"), ("Başlığı da altyazıları da sarı yap", "global")],
            None,
        ),
        ([("Make the title red", "title"), ("Make all the text yellow", "global")], None),
        ([("Make the title red. Now make it yellow", "title")], None),
        ([("Make the title red", "title"), ("Now make it yellow", "global")], None),
        (
            [
                ("Make the title red", "title"),
                ("I like the title, captions should be yellow", "global"),
            ],
        )
        + (None,),
        (
            [
                ("Make the title red", "title"),
                ("Make the title bigger", "title"),
                ("Make the captions cream", "global"),
            ],
            CREAM,
        ),
        (
            [
                ("Make the title red", "title"),
                ("Put the title at the top", "title"),
                ("Put the city names in navy", "per_clip"),
            ],
            NAVY,
        ),
        ([("Make the title yellow", "title"), ("Make the captions orange", "global")], ORANGE),
        ([("Mach den Titel gelb", "title"), ("Mach die Untertitel orange", "global")], ORANGE),
        ([("Make the title yellow", "title"), ("Make the captions cream", "global")], CREAM),
        ([("Make the title green", "title"), ("Put the city names in blue", "per_clip")], BLUE),
        # A pale tint is not her yellow, and a thing in the footage is not her title's colour.
        ([("Başlığı sarı yap", "title"), ("Şehir isimleri krem olsun", "per_clip")], CREAM),
        ([("Make the title orange", "title"), ("The rest of the text in cream", "global")], CREAM),
        (
            [
                ("Make the title and captions yellow", "global"),
                ("Show the title over the red car clip", "title"),
            ],
            None,
        ),
        ([("Make the title yellow and the rest of the text white", "global")], "#FFFFFF"),
        ([("Make the title yellow, the other text white", "title")], "#FFFFFF"),
        ([("Başlığı sarı, diğer yazıları beyaz yap", "global")], "#FFFFFF"),
        ([("Mach den Titel gelb und den restlichen Text weiß", "global")], "#FFFFFF"),
        ([("Make the title yellow", "title"), ("Make the rest of the text white", "global")],)
        + ("#FFFFFF",),
    ],
)
@pytest.mark.parametrize("briefed", [True, False])
def test_no_other_text_loses_the_colour_it_has_today(turns, model, briefed):
    """Captions and labels are drawn in what one reading of the whole text gives them, and the title
    is never painted in a colour that is only another text's."""
    model = model or MODEL_YELLOW
    said = "\n".join(text for text, _scope in turns)
    brief = _brief(*([_add(text, scope=scope)] for text, scope in turns)) if briefed else None
    title, captions, labels = _drawn(said, brief, model)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(title_colour, "last_title_colour", lambda *_args: None)
        today = _drawn(said, brief, model)
    assert (captions, labels) == today[1:]
    if "car clip" in said:
        assert title == today[0]
    if title != today[0]:
        assert title in {YELLOW, RED}, "only a colour she asked for the title in so many words"


@pytest.mark.parametrize("after", [None, FRESH])
def test_a_title_colour_she_took_back_stays_away_beside_the_same_captions(after):
    said = "Make the title yellow\nMake the captions yellow\nPut the title back to normal"
    captions = _add("Make the captions yellow", scope="global")
    brief = _brief([_YELLOW_TITLE], [captions], [_remove("r1")], *([after] if after else []))
    asked = requested_style({"opening_title": TITLE, "text_color": MODEL_YELLOW}, said, brief=brief)
    assert pick.asked_title_color({"requested": asked}) is None
    assert asked["all_text"]["color"] == MODEL_YELLOW


def test_a_title_colour_she_took_back_is_not_replaced_by_the_labels():
    said = "Make the title red\nNo, put the title back to normal\nPut the city names in blue"
    names = _add("Put the city names in blue", scope="per_clip")
    brief = _brief([_RED_TITLE], [_remove("r1")], [names])
    asked = requested_style({"opening_title": TITLE, "text_color": BLUE}, said, brief=brief)
    assert pick.asked_title_color({"requested": asked}) is None
    assert asked["all_text"]["color"] == BLUE


def test_a_changed_colour_no_word_list_knows_replaces_the_first():
    said = "Make the title red\nMake it navy"
    brief = _brief([_RED_TITLE], [_change("r1", "Make the title navy")])
    assert _drawn(said, brief, NAVY)[0] == NAVY


@pytest.mark.parametrize(
    ("said", "title"),
    [
        ("Bir montaj yap\nBaşlığı Mavi Tur yap", "Mavi Tur"),
        ("Make the title Red Dress\nActually make the title Blue Ocean", "Blue Ocean"),
        ("Başlığın arkasına siyah bir kutu koy", TITLE),
        ("Başlığı kırmızı arabalı klibin üstüne koy", TITLE),
    ],
)
@pytest.mark.parametrize("briefed", [True, False])
def test_words_about_the_title_that_are_no_colour_ask_paint_nothing(said, title, briefed):
    brief = _brief([_add(None, kind="text", literal=title)]) if briefed else None
    asked = requested_style({"opening_title": title}, said, brief=brief)
    assert pick.asked_title_color({"requested": asked}) is None


def test_turkish_words_for_the_title_leave_white_captions_white():
    said = "Başlığı büyüt\nAltyazılar beyaz olsun"
    assert requested_style({"opening_title": TITLE}, said)["caption"]["color"] == "#FFFFFF"


@pytest.mark.parametrize(
    ("said", "today"),
    [
        ("Başlık: Güzel bir gün\nBaşlığı sarı yap", YELLOW),
        ("Make the title yellow", YELLOW),
        ("Make the title soft yellow", YELLOW),
        ("Title in red please", RED),
    ],
)
@pytest.mark.parametrize("briefed", [True, False])
def test_one_colour_keeps_the_shade_it_has_today(said, today, briefed):
    """U1 (PR #2816) is still open: this change moves no single ask to another yellow."""
    brief = _brief([_add(said)]) if briefed else None
    model = {YELLOW: "#FFF0A6", RED: MODEL_RED}[today]
    assert _title_colour({"text_color": model}, said, brief) == today


def test_two_colours_get_the_shade_one_ask_alone_gets():
    said, brief, model = _two_colours("tr", "yellow")
    alone = _title_colour({"text_color": model}, _SAID["tr"][1], _brief([_add(_SAID["tr"][1])]))
    assert _title_colour({"text_color": model}, said, brief) == alone


@pytest.mark.parametrize("briefed", [True, False])
def test_two_colours_for_two_title_lines_are_not_one(briefed):
    said = "Make the first title line red and the second title line yellow"
    strategy = {"opening_title": "Güzel / bir gün", "text_color": MODEL_RED}
    assert _title_colour(strategy, said, _brief([_add(said)]) if briefed else None) is None


@pytest.mark.parametrize(
    ("said", "model", "family"),
    [
        ("Make the title red\nMake the title yellow", MODEL_YELLOW, "yellow"),
        ("Make the title yellow\nMake the title red", MODEL_RED, "red"),
        # Her words alone bring no colour the plan does not hold: today's reading stands.
        ("Make the title red\nMake the title yellow", None, None),
        # She took the last one back and the planner went back to the first.
        ("Make the title red\nMake the title yellow\nNo, I didn't mean that", MODEL_RED, "red"),
        ("Make the title blue. Captions in white", "#FFFFFF", None),
        ("Make me a montage", MODEL_YELLOW, None),
    ],
)
def test_without_a_brief_her_own_words_say_whose_colour_it_is(said, model, family):
    strategy = {"text_color": model} if model else {}
    assert color_family(_title_colour(strategy, said)) == family


# -- F11: the chat's gate reads the same rule -----------------------------------------------------


def test_the_chat_and_dispatch_read_one_rule(monkeypatch):
    """After two title colours the chat offers no looks (its tiles have their own inks), as after
    one; the pick she made before keeps standing at dispatch."""
    said, brief, model = _two_colours("tr", "yellow")
    user_id, thread_id, _item_id, item = routes._seed("montage")
    shape = routes.ROUTES["montage"]
    monkeypatch.setitem(shape, "request", f"{shape['request']}\n{said}")
    chat = routes._run(
        routes._chat(
            monkeypatch,
            "montage",
            user_id,
            thread_id,
            item,
            routes.EN,
            pick_key=None,
            brief=brief,
            text_color=model,
        )
    )
    assert chat["asked"] is None or chat["asked"]["kind"] != "intro_look"
    policy = asked_text_policy({"text_color": model}, said, client_protocol=10_000, brief=brief)
    assert color_family(pick.asked_title_color(policy)) == "yellow"
