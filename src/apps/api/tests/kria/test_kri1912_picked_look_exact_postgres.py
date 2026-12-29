"""KRI-1912: the intro look she picked is what gets made, exactly as its tile showed it.

The ruling: a picked look is drawn as its tile (font, fill, outline, shadow, size, position), with
no added outline and no other ink, even where it reads worse on bright footage. "Just the title"
is a tile too. Looks Kria picks on her own keep their legibility passes.

Each link is the real code, through the KRI-1660 helpers this file reuses: the planner's choice
gate draws the tiles and records her tap, approval freezes it, the real dispatch stamps the job on
real PostgreSQL, and the route's real phone writer compiles the recipe the phone draws. What is
compared is the compiled layers, never the rows: an outline also swaps the shadow, which a row
comparison cannot see.

Ways this could go wrong, written before the code, and the guard for each:

E1 the render changes the tile. The ink pass picks another colour or the legibility pass adds an
   outline (bright footage); the placement shrinks or moves the title off a face (busy footage);
   nothing fits and the plain title is drawn instead. Every offered option x every asking route x
   bright, dark and busy footage, portrait and landscape: the same layers.
E2 the tile itself lies: the landscape tile draws an outline no look has. No tile carries one.
E3 "Just the title" is restyled at render (another font, a fill from her frames, an outline). It
   is an option like the others in E1.
E4 a later compile or a Save treats the title again: the title passes run on the drawn rows are
   the identity, and a phone Save of the edit keeps the layers.
E5 a new generation of the same draft loses the guarantee: the answer carries it, so a second
   dispatch draws the same layers.
E6 her later ask is swallowed: a colour asked after the pick colours the look and "Just the
   title"; a font or outline ask restyles "Just the title".
E7 the guarantee leaks to looks she did not pick: an answer without the marker (every answer
   recorded before this change), a delegated "you choose" and an automatic editorial pick are
   stamped without it and still get the ink and the outline.
E8 the video is made in another shape than the tile: the size and spot are fitted again and
   nothing else changes.
E9 the title no longer moves, so the captions are drawn through it: they move or wait.
E10 the words differ: an English title on a Turkish video is drawn with Turkish capitals because
   the render reads the spoken language and the tile read the chat's.
E11 the finished video says her look did not fit when it was drawn as picked.
E12 "Try intro styles" on the finished video stages rows that a Save draws differently.

Found while writing the fix:

E13 a colour typed between the tap and the approval drops her answer from the draft.
E14 the letters are spaced differently: the style pass's kerning mark is lost with the row's params.
E15 the look cannot stand (she asked for no text on faces and one fills the frame): the plain title
   comes back and the narrated captions are drawn through it.
E16 the title's window is shorter than a look's usual hold: it is still drawn as the tile.
E17 the title is said to have no clear spot when none was looked for.
A montage label on the title's spot, and her ask to keep text off faces, may move it: guarded in
`tests/pipeline/test_intro_look_fit.py`. The "one font" reply: `test_kri1660_intro_look_ask.py`.
"""

from __future__ import annotations

import copy
import uuid
from types import SimpleNamespace

import pytest

from app.agents._schemas.creator_agent import CreativeStrategy
from app.cli.intro_styles_fixtures import flag_overrides
from app.config import settings
from app.kria.brief_checks import PlanFacts, _receipt, _title_face_facts, _with_title_face
from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_scene_pick as pick
from app.pipeline import intro_styles as styles
from app.pipeline import phone_narrated_plan as narrated
from app.pipeline.canvas import LANDSCAPE, PORTRAIT
from app.pipeline.phone_text_style import measure_box
from app.pipeline.phone_title_look import TITLE_LOOK_PARAM
from app.pipeline.render_geometry import NormalizedBox, ProtectedRegion
from app.services.choice_questions import CONFLICT_INTRO_LOOK, CONTENT_KEY, tag_event
from app.services.device_render import device_status
from app.services.phone_text_styling import PHONE_TEXT_STYLE_FIELD
from app.text_fold import fold_text
from tests.kria import test_kri1660_intro_look_e2e_postgres as talking
from tests.kria import test_kri1660_intro_look_routes_e2e_postgres as routes
from tests.kria.test_kri1660_intro_look_routes_e2e_postgres import (  # noqa: F401 - fixtures
    _flags,
    harness,
    song_harness,
)

EN = talking.EN
VARIANT = {
    "talking": "subtitled",
    "narrated": "narrated",
    "montage": "guided_story",
    "lipsync": "guided_story",
    "song": "guided_story",
}
SIZE = 108 * 192
# One grey frame per kind, and a face where the title sits for the busy one.
FOOTAGE = {
    "bright": (bytes([240]) * SIZE, None),
    "dark": (bytes([12]) * SIZE, None),
    "busy": (
        bytes(240 if (x // 9 + y // 9) % 2 else 12 for y in range(192) for x in range(108)),
        (0.2, 0.04, 0.8, 0.5),
    ),
}


@pytest.fixture(autouse=True)
def _no_font_agent(monkeypatch):
    from app.services import phone_text_styling

    monkeypatch.setattr(phone_text_styling, "select_fonts", lambda *_a, **_k: {})


@pytest.fixture(autouse=True)
def _seeded(monkeypatch):
    """The real seed is the thread's random id: which looks are offered would change per run."""
    monkeypatch.setattr(fit, "look_seed", lambda *_: "seed-1")


@pytest.fixture
def world(monkeypatch, harness, song_harness):  # noqa: F811
    return SimpleNamespace(patch=monkeypatch, montage=harness, song=song_harness)


# -- one journey: ask, tap, approve, render --------------------------------------------------


def _ask(world, route: str, orientation: str = "portrait", title: str = EN) -> SimpleNamespace:
    if route == "talking":
        ids = talking._seed(title)
        gate = lambda tap: talking._run(  # noqa: E731
            talking._chat(world.patch, ids[0], ids[1], ids[3], title, pick_key=tap)
        )
    else:
        ids = routes._seed(route, orientation)
        gate = lambda tap: routes._run(  # noqa: E731
            routes._chat(world.patch, route, ids[0], ids[1], ids[3], title, pick_key=tap)
        )
    question = gate(None)["asked"]
    assert question["kind"] == CONFLICT_INTRO_LOOK and question["version"] == 2
    return SimpleNamespace(
        route=route,
        orientation=orientation,
        title=title,
        ids=ids,
        tap=gate,
        question=question,
        options=question["options"],
    )


def _tap(asked, option: dict) -> dict:
    """The approved draft after she taps ``option``."""
    looks = [o["key"] for o in asked.options if o["key"] != fit.PLAIN]
    tap = fit.PLAIN if option["key"] == fit.PLAIN else looks.index(option["key"])
    return asked.tap(tap)["strategy"]


def _approved(world, asked, options, **extra) -> list[tuple[dict, tuple]]:
    """Each option tapped and dispatched. All of them before any is filmed: the writers' harnesses
    change the switches the chat and the dispatch read."""
    return [(o, _approve(world, asked, _tap(asked, o), **extra)) for o in options]


def _approve(world, asked, strategy: dict, *, request: str = "", orientation: str | None = None):
    """The real dispatch, as a new generation of the same draft every time it is called."""
    from app.database import sync_session
    from app.models import PlanItem

    _user, thread_id, item_id, _item = asked.ids
    with sync_session() as db:
        db.get(PlanItem, item_id).current_job_id = None
        db.commit()
    shape = orientation or asked.orientation
    if asked.route == "talking":
        plan, candidates = talking._dispatch(
            item_id,
            thread_id,
            strategy,
            shape={"output_orientation": shape, "landscape_fit": "fill"},
            request=f"{talking.REQUEST}{request}",
        )
        return plan, candidates, None
    base = routes.ROUTES[asked.route]
    with world.patch.context() as patched:
        patched.setitem(
            routes.ROUTES, asked.route, {**base, "request": f"{base['request']}{request}"}
        )
        return routes._dispatch(asked.route, item_id, thread_id, strategy, orientation=shape)


def _film(world, asked, approved, footage: str = "dark", *, orientation: str | None = None):
    """The route's real writer over the dispatched pins, on this footage."""
    plan, candidates, owner = approved
    pixels, face = FOOTAGE[footage]
    shape = orientation or asked.orientation
    if asked.route == "talking":
        plan = copy.deepcopy(plan)
        plan[PHONE_TEXT_STYLE_FIELD] = {
            **plan[PHONE_TEXT_STYLE_FIELD],
            "_environment_sampled": True,
            "_face_boxes": [],
            "_background_frames": [{"start_s": 0.0, "end_s": 60.0, "pixels": pixels}],
        }
        faces = [ProtectedRegion(0.0, 1e6, NormalizedBox(*face), kind="face")] if face else []
        return talking._rendered(world.patch, plan, candidates, tuple(faces))
    if asked.route == "narrated":
        boxes = [{"box": face, "start_s": 0.0, "end_s": 60.0, "kind": "face"}] if face else []
        return routes._narrated(world.patch, plan, candidates, owner, boxes, [pixels])
    faces = [face] if face else []
    if asked.route == "montage":
        return routes._montage(
            world.patch, world.montage, plan, candidates, owner, faces, [pixels], orientation=shape
        )
    return routes._lipsync(
        world.patch,
        world.song,
        plan,
        candidates,
        owner,
        routes.ROUTES[asked.route]["song_sync"],
        shape,
        faces=faces,
        frames=[pixels],
    )


def _drawn_rows(job, route: str) -> list[dict]:
    variant = job.assembly_plan["variants"][0]
    from app.pipeline.title_family import title_family_of

    rows = variant.get("narrated_title_text_elements") if route == "narrated" else None
    return [r for r in rows or variant["text_elements"] if title_family_of(r["id"])]


# -- what a layer looks like -------------------------------------------------------------------


def _look_of(layer: dict, fonts: dict[str, str]) -> dict:
    """Everything the phone draws of a layer but its clock and its name: the font file, size,
    glyphs, fill, outline, shadow, spot and entrance."""
    shape = {k: v for k, v in layer.items() if k not in ("id", "start", "end")}
    shape["runs"] = [
        {**run, "font_asset_id": fonts.get(run["font_asset_id"], run["font_asset_id"])}
        for run in layer["runs"]
    ]
    return shape


def _words(layer: dict) -> str:
    return fold_text(" ".join(run["text"] for run in layer["runs"]))


def _tile(option: dict) -> list[dict]:
    preview = option["preview"]
    return [_look_of(layer, preview["fonts"]) for layer in preview["text_layers"]]


def _made(job, route: str, tile: list[dict]) -> list[dict]:
    """The recipe's title layers, in the tile's order: what the phone draws of her words."""
    recipe = device_status(job, VARIANT[route]).request.recipe.model_dump(
        mode="json", exclude_none=True
    )
    fonts = {
        a["id"]: a["catalog_id"]
        for a in recipe["asset_manifest"]["assets"]
        if a.get("catalog") == "font"
    }
    wanted = {_words(layer) for layer in tile}
    return [
        _look_of(layer, fonts)
        for layer in recipe["text_layers"]
        if not layer["id"].startswith("caption") and _words(layer) in wanted
    ]


def _summary(layers: list[dict]) -> list[tuple]:
    """The short form a failing comparison prints."""
    out = []
    for layer in layers:
        run = layer["runs"][0]
        out.append(
            (
                run["font_asset_id"],
                run["font_size"],
                tuple(round(run["fill"][c], 3) for c in ("red", "green", "blue")),
                round(run["stroke_width"], 2),
                tuple(b["sigma"] for b in run.get("blur_layers") or []),
                (round(layer["anchor_x"]), round(layer["anchor_y"])),
            )
        )
    return out


def _assert_exact(made: list[dict], tile: list[dict], where: object) -> None:
    assert _summary(made) == _summary(tile), where
    assert made == tile, where


ASKED = [
    ("talking", "portrait"),
    ("narrated", "portrait"),
    ("montage", "portrait"),
    ("montage", "landscape"),
    ("lipsync", "portrait"),
    ("lipsync", "landscape"),
    ("song", "portrait"),
    ("song", "landscape"),
]


# -- E1, E2, E3, E4: the tile is the video -------------------------------------------------------


# Between them these offer every font pair each format can offer (`test_the_seeds_offer_every...`).
SEEDS = ("seed-0", "seed-1", "seed-3")


@pytest.mark.parametrize(
    ("family", "canvas"),
    [
        ("talking", PORTRAIT),
        ("narrated", PORTRAIT),
        ("montage", PORTRAIT),
        ("montage", LANDSCAPE),
    ],
    ids=["talking", "narrated", "montage", "montage-landscape"],
)
def test_the_seeds_offer_every_font_pair_a_format_can_offer(family, canvas):
    def offered(seeds):
        return {
            look.key
            for seed in seeds
            for look in fit.fitted_intro_looks(EN, seed, None, family=family, canvas=canvas)
        }

    assert offered(SEEDS) == offered([f"seed-{i}" for i in range(16)])


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("footage", FOOTAGE)
@pytest.mark.parametrize(("route", "orientation"), ASKED)
def test_every_tile_is_what_the_phone_draws(world, route, orientation, footage, seed):
    world.patch.setattr(fit, "look_seed", lambda *_: seed)
    asked = _ask(world, route, orientation)
    assert len(asked.options) >= 3 and asked.options[-1]["key"] == fit.PLAIN
    wrong = {}
    for option, approved in _approved(world, asked, asked.options):
        tile = _tile(option)
        assert all(run["stroke_width"] == 0 for layer in tile for run in layer["runs"]), "E2"
        job = _film(world, asked, approved, footage)
        made = _made(job, route, tile)
        if made != tile:
            wrong[option["key"]] = {"tile": _summary(tile), "made": _summary(made)}
    assert not wrong


@pytest.mark.parametrize("route", ["talking", "narrated", "montage", "lipsync"])
def test_a_save_and_a_second_compile_keep_the_picked_title(world, route):
    from app.routes import generative_jobs as gj
    from app.services import phone_text_styling as styling
    from app.tasks import generative_build as gb

    asked = _ask(world, route)
    pixels, _face = FOOTAGE["bright"]
    for option, approved in _approved(world, asked, (asked.options[0], asked.options[-1])):
        tile = _tile(option)
        job = _film(world, asked, approved, "bright")
        rows = _drawn_rows(job, route)
        for key, value in flag_overrides().items():
            if key == "phone_render_verified_features":
                value = sorted({*value, *settings.phone_render_verified_features})
            if not key.startswith("intro_scene"):
                world.patch.setattr(settings, key, value)

        policy = {
            **(job.assembly_plan.get(PHONE_TEXT_STYLE_FIELD) or {}),
            "_environment_sampled": True,
            "_background_frames": [{"start_s": 0.0, "end_s": 60.0, "pixels": pixels}],
        }
        with styling.phone_text_policy_scope(policy):
            again = gb._protected_style_rows(
                copy.deepcopy(rows), job_id=str(job.id), protected=None, canvas=PORTRAIT
            )
        assert again == rows, (route, option["key"], "a later compile changed the title")

        scratch = styles.detach(job)
        vid = VARIANT[route]
        variant = scratch.assembly_plan["variants"][0]
        revision = gj._guided_v2_revision(scratch, variant)
        elements = (revision or variant).get("text_elements") or rows
        gj.prepare_editor_commit(
            scratch,
            vid,
            gj.EditorCommitRequest(
                base_generation=gj.variant_render_baseline(variant),
                text_elements=copy.deepcopy(elements),
                **({"guided_revision_number": revision["revision_number"]} if revision else {}),
            ),
        )
        _assert_exact(_made(scratch, route, tile), tile, (route, option["key"], "after Save"))


# -- E5: every new generation --------------------------------------------------------------------


@pytest.mark.parametrize("route", ["talking", "montage"])
def test_a_new_generation_of_the_draft_draws_the_same_title(world, route):
    asked = _ask(world, route)
    again = []
    for option in (asked.options[1], asked.options[-1]):
        strategy = _tap(asked, option)
        first = _approve(world, asked, strategy)
        second = _approve(world, asked, strategy)
        assert first[0]["creator_generation_id"] != second[0]["creator_generation_id"]
        assert first[0][pick.INTRO_SCENE_ASK_FIELD] == second[0][pick.INTRO_SCENE_ASK_FIELD]
        again.append((_tile(option), second))
    for tile, approved in again:
        _assert_exact(_made(_film(world, asked, approved, "bright"), route, tile), tile, route)


# -- E6: what she asks for later -----------------------------------------------------------------

RED = {"red": 1.0, "green": 0.0, "blue": 0.0}


def _fills(layers: list[dict]) -> list[dict]:
    return [{c: round(run["fill"][c], 3) for c in RED} for layer in layers for run in layer["runs"]]


def _without_fill(layers: list[dict]) -> list[dict]:
    out = copy.deepcopy(layers)
    for layer in out:
        for run in layer["runs"]:
            del run["fill"]
    return out


@pytest.mark.parametrize("route", ["talking", "narrated", "montage"])
def test_a_colour_asked_after_the_pick_colours_the_picked_title(world, route):
    asked = _ask(world, route)
    ends = (asked.options[0], asked.options[-1])
    for option, approved in _approved(world, asked, ends, request=", make the title red"):
        tile = _tile(option)
        made = _made(_film(world, asked, approved, "bright"), route, tile)
        assert made and all(fill == RED for fill in _fills(made)), (route, option["key"])
        assert _without_fill(made) == _without_fill(tile), (route, option["key"])


@pytest.mark.parametrize("ends", [0, -1], ids=["look", "just_the_title"])
@pytest.mark.parametrize("route", ["talking", "narrated", "montage"])
def test_a_colour_typed_after_the_tap_keeps_the_pick(world, route, ends):
    """She taps, then types a colour before she approves: her answer is still on the draft."""
    asked = _ask(world, route)
    option = asked.options[ends]
    user_id, thread_id, _item_id, item = asked.ids
    module, args = (talking, ()) if route == "talking" else (routes, (route,))
    request = talking.REQUEST if route == "talking" else routes.ROUTES[route]["request"]
    events = [
        talking._said(request),
        ("assistant", {"choice_question": asked.question, CONTENT_KEY: "Which look?"}),
        tag_event(
            "user",
            {
                "choice_selection": {
                    "question_id": asked.question["question_id"],
                    "option_key": option["key"],
                }
            },
            "user_message",
            option["label"],
        ),
        talking._said("make the title red"),
    ]
    turn = talking._run(
        module._gate(world.patch, *args, user_id, thread_id, item, asked.title, events)
    )
    assert turn.plan.mode == "act", turn.plan.response
    strategy = CreativeStrategy.model_validate(
        turn.plan.intents[0].arguments["strategy"]
    ).model_dump(mode="json", exclude_none=True)
    assert strategy["choice_answers"] == _tap(asked, option)["choice_answers"]
    approved = _approve(world, asked, strategy, request=", make the title red")
    tile = _tile(option)
    made = _made(_film(world, asked, approved, "bright"), route, tile)
    assert made and all(fill == RED for fill in _fills(made))
    assert _without_fill(made) == _without_fill(tile)


@pytest.mark.parametrize("route", ["talking", "narrated", "montage"])
def test_a_font_asked_after_the_pick_is_drawn(world, route):
    """A font ask drops a two-font look for the plain title in that font (KRI-1864's ruling)."""
    asked = _ask(world, route)
    ends = (asked.options[0], asked.options[-1])
    for option, approved in _approved(world, asked, ends, request=", use Anton for the title"):
        assert approved[0][PHONE_TEXT_STYLE_FIELD]["requested"]["title"]["font_family"] == "Anton"
        [row] = _drawn_rows(_film(world, asked, approved), route)
        assert row["font_family"] == "Anton", (route, option["key"])


def test_an_outline_asked_after_the_pick_is_drawn_on_just_the_title(world):
    asked = _ask(world, "narrated")
    option = asked.options[-1]
    plan, candidates, owner = _approve(world, asked, _tap(asked, option))
    policy = copy.deepcopy(plan[PHONE_TEXT_STYLE_FIELD])
    policy["requested"] = {**(policy.get("requested") or {}), "title": {"stroke_width": 6}}
    tile = _tile(option)
    job = _film(world, asked, ({**plan, PHONE_TEXT_STYLE_FIELD: policy}, candidates, owner))
    [title] = _made(job, "narrated", tile)
    assert all(run["stroke_width"] > 0 for run in title["runs"])
    assert _fills([title]) == _fills(tile)
    [row] = _drawn_rows(job, "narrated")
    assert row["stroke_width"] == 6


# -- E7: looks she did not pick ------------------------------------------------------------------


@pytest.mark.parametrize("arm", ["older_answer", "delegated"])
def test_a_look_she_did_not_pin_keeps_the_legibility_passes(world, arm):
    asked = _ask(world, "narrated")
    strategy = _tap(asked, asked.options[0])
    if arm == "older_answer":
        strategy = talking.without_tile(strategy)
    else:
        for row in strategy["choice_answers"]:
            row["source"] = "creator_delegated"
    approved = _approve(world, asked, strategy)
    stamp = approved[0][pick.INTRO_SCENE_ASK_FIELD]
    assert stamp["source"] == "creator" and "treatment_pinned" not in stamp
    rows = _drawn_rows(_film(world, asked, approved, "busy"), "narrated")
    assert not any("treatment_pinned" in r["source_params"].get(TITLE_LOOK_PARAM, {}) for r in rows)
    assert any(row.get("stroke_color") for row in rows), "unreadable on busy footage: outlined"


def test_an_older_just_the_title_answer_stamps_nothing(world):
    asked = _ask(world, "narrated")
    plan, _candidates, _owner = _approve(
        world, asked, talking.without_tile(_tap(asked, asked.options[-1]))
    )
    assert pick.INTRO_SCENE_ASK_FIELD not in plan


def test_an_automatic_editorial_pick_is_not_pinned(world):
    world.patch.setattr(type(settings), "editorial_layouts_for", lambda *_a: True)
    ids = routes._seed("narrated")
    strategy = routes._draft("narrated", EN)
    plan, _candidates, _owner = routes._dispatch("narrated", ids[2], ids[1], strategy)
    stamp = plan[pick.INTRO_SCENE_ASK_FIELD]
    assert stamp["source"] == "creator" and "treatment_pinned" not in stamp


# -- E8: another shape than the tile's -----------------------------------------------------------


def _kept(layers: list[dict]) -> list[tuple]:
    """What another canvas shape may not change: her words, the faces, the inks, the entrance."""
    return [
        (
            _words(layer),
            [(r["font_asset_id"], r["fill"], r["stroke_width"]) for r in layer["runs"][:1]],
            bool(layer["runs"][0].get("blur_layers")),
            layer.get("effect"),
        )
        for layer in layers
    ]


@pytest.mark.parametrize(
    ("route", "asked_shape", "made_shape"),
    [
        ("talking", "portrait", "landscape"),
        ("montage", "portrait", "landscape"),
        ("montage", "landscape", "portrait"),
        ("lipsync", "landscape", "portrait"),
    ],
)
def test_another_shape_refits_the_size_and_spot_only(world, route, asked_shape, made_shape):
    asked = _ask(world, route, asked_shape)
    canvas = LANDSCAPE if made_shape == "landscape" else PORTRAIT
    for option, approved in _approved(world, asked, asked.options, orientation=made_shape):
        job = _film(world, asked, approved, "bright", orientation=made_shape)
        recipe = device_status(job, VARIANT[route]).request.recipe
        assert (recipe.canvas.width, recipe.canvas.height) == (canvas.width, canvas.height)
        tile = _tile(option)
        made = _made(job, route, tile)
        assert _kept(made) == _kept(tile), (route, option["key"])


# -- E9: the captions give way -------------------------------------------------------------------


@pytest.mark.parametrize("route", ["talking", "narrated"])
def test_the_captions_give_way_to_a_picked_title(world, route):
    """She asked for her captions at the top, where the tile put the title."""
    asked = _ask(world, route)
    option = asked.options[0]
    approved = _approve(world, asked, _tap(asked, option), request=", put the captions at the top")
    job = _film(world, asked, approved, "dark")
    tile = _tile(option)
    _assert_exact(_made(job, route, tile), tile, route)
    recipe = device_status(job, VARIANT[route]).request.recipe
    end = max(float(row["end_s"]) for row in _drawn_rows(job, route))
    title = [styles.layer_box(layer, PORTRAIT) for layer in _title_layers(recipe, tile)]
    captions = [
        styles.layer_box(layer.model_dump(mode="json"), PORTRAIT)
        for layer in recipe.text_layers
        if layer.id.startswith("caption") and float(layer.start) < end
    ]
    for box in title:
        for caption in captions:
            assert box.coverage_by(caption) <= 0.02, "a caption is drawn through her title"


@pytest.mark.parametrize("spot", ["at the top", "in the middle", "at the bottom"])
@pytest.mark.parametrize("readable", [True, False])
def test_captions_keep_off_the_plain_title_that_replaces_a_look_with_no_room(world, spot, readable):
    asked = _ask(world, "narrated")
    option = asked.options[0]
    approved = _approve(world, asked, _tap(asked, option), request=f", put the captions {spot}")
    if not readable:
        world.patch.setattr(narrated, "_readable_title", lambda: False)
    world.patch.setattr(pick, "asks_text_kept_clear", lambda _plan: True)
    world.patch.setitem(FOOTAGE, "dark", (FOOTAGE["dark"][0], (0.01, 0.01, 0.99, 0.99)))
    job = _film(world, asked, approved, "dark")
    [row] = _drawn_rows(job, "narrated")
    title = NormalizedBox(*measure_box(row, PORTRAIT))
    recipe = device_status(job, "narrated").request.recipe
    captions = [
        styles.layer_box(layer.model_dump(mode="json"), PORTRAIT)
        for layer in recipe.text_layers
        if layer.id.startswith("caption") and float(layer.start) < float(row["end_s"])
    ]
    assert captions and all(title.coverage_by(caption) <= 0.02 for caption in captions)


def test_a_title_on_screen_for_less_than_the_usual_hold_is_still_the_tile():
    for look in fit.fitted_intro_looks(EN, "seed-1", None, family="montage"):
        stamp = fit.creator_stamp(EN, "seed-1", look.key, look.detail())
        rows = fit.tile_rows(stamp, EN, family="montage", canvas=PORTRAIT, language=None, end_s=0.8)
        timed = ("start_s", "end_s")
        assert [{k: v for k, v in r.items() if k not in timed} for r in rows] == [
            {k: v for k, v in r.items() if k not in timed} for r in look.rows
        ]
        assert all(0.0 <= r["start_s"] < r["end_s"] == 0.8 for r in rows)


def _title_layers(recipe, tile: list[dict]) -> list[dict]:
    wanted = {_words(layer) for layer in tile}
    return [
        layer
        for layer in (row.model_dump(mode="json") for row in recipe.text_layers)
        if not layer["id"].startswith("caption") and _words(layer) in wanted
    ]


# -- E10: her words ------------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["talking", "narrated"])
def test_the_spoken_language_does_not_change_the_picked_letters(world, route):
    """An English title with every dotted i, on a video spoken in Turkish."""
    title = "this is the biggest gift idea"
    asked = _ask(world, route, title=title)
    world.patch.setitem(talking.LANGUAGE, title, "tr")
    world.patch.setitem(routes.LANGUAGE, title, "tr")
    approved = [(o, _approve(world, asked, _spoken_tr(world, asked, o))) for o in asked.options]
    for option, job in approved:
        tile = _tile(option)
        _assert_exact(_made(_film(world, asked, job), route, tile), tile, (route, option["key"]))


def _spoken_tr(world, asked, option: dict) -> dict:
    """Her tap in the chat's own (English) words: only the render is told the video is Turkish."""
    with world.patch.context() as patched:
        patched.delitem(talking.LANGUAGE, asked.title)
        patched.delitem(routes.LANGUAGE, asked.title)
        return _tap(asked, option)


# -- E11: what the finished video says -----------------------------------------------------------


@pytest.mark.parametrize("route", ["talking", "narrated", "montage"])
def test_a_picked_look_is_drawn_over_a_face_and_nothing_says_it_did_not_fit(world, route):
    asked = _ask(world, route)
    world.patch.setitem(FOOTAGE, "busy", (FOOTAGE["busy"][0], (0.01, 0.01, 0.99, 0.99)))
    option = asked.options[0]
    job = _film(world, asked, _approve(world, asked, _tap(asked, option)), "busy")
    tile = _tile(option)
    _assert_exact(_made(job, route, tile), tile, route)
    assert routes.UNFIT not in routes._reply(world.patch, job)
    if route == "talking":
        receipt = job.assembly_plan["variants"][0]["opening_title_placement"]
        assert receipt["face_collision"] is True, "the receipt says where the title really is"
        assert receipt["status"] == "kept"
        title = SimpleNamespace(id="r1", scope="title")
        said = [
            _with_title_face(title, PlanFacts(**_title_face_facts(v)), _receipt(title, "met", "ok"))
            for v in (
                {"opening_title_placement": receipt},
                {"opening_title_placement": {**receipt, "status": "no_space"}},
            )
        ]
        assert [r.status for r in said] == ["partial", "partial"]
        assert "the look you picked" in said[0].reason and "couldn't find" in said[1].reason


# -- E12: "Try intro styles" on the finished video -----------------------------------------------


@pytest.mark.parametrize("route", ["talking", "narrated", "montage"])
def test_a_style_tried_on_a_saved_edit_is_saved_as_previewed(monkeypatch, route):
    from app.cli import intro_styles_fixtures as fx
    from app.routes import generative_jobs as gj

    for key, value in fx.flag_overrides().items():
        monkeypatch.setattr(settings, key, value)
    job, vid, rows = fx.BUILDERS[route](fx.EN_TITLE, job_id=uuid.UUID(int=1633))
    offer = styles.build_offer(styles.detach(job), vid, rows, "first")
    assert offer["available"]
    for option in offer["options"]:
        tile = _tile(option)
        scratch = styles.detach(job)
        revision = gj._guided_v2_revision(scratch, scratch.assembly_plan["variants"][0])
        gj.prepare_editor_commit(
            scratch,
            vid,
            gj.EditorCommitRequest(
                base_generation="first",
                text_elements=copy.deepcopy(option["rows"]),
                **({"guided_revision_number": revision["revision_number"]} if revision else {}),
            ),
        )
        monkeypatch.setitem(VARIANT, route, vid)
        _assert_exact(_made(scratch, route, tile), tile, (route, option["key"]))
