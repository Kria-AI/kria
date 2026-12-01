"""KRI-1660: the intro looks asked in chat, and the stamp a tapped look becomes.

Guards for the plan's failure list (written before the code):
2  options shift between turns and invalidate her tap: the same inputs give the same looks
   after the memo is gone (a new process);
9  the tile differs from the render: a look's stamp, through the worker's own
   `fit_intro_scene` on the same typical speaker, draws exactly the tile's rows, EN and TR;
10 Turkish breaks: a Turkish title's rows carry ``text_language: tr``;
11 a failing fit throws into the turn: it gives no looks;
plus a font she excluded drops only its pairs (every other look stays as it was), and an
answer this build cannot read for her title stamps nothing.
"""

from __future__ import annotations

from functools import partial

import pytest

from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_scene as scene_mod
from app.pipeline import intro_scene_pick as pick
from app.pipeline import intro_styles as styles
from app.pipeline.canvas import LANDSCAPE, PORTRAIT

EN = "the biggest design trend right now"
TR = "bu yılın en büyük tasarım trendi şu an"
CASES = [(EN, None), (TR, "tr")]


def _drawn(rows):
    keys = ("text", "font_family", "size_px", "x_frac", "y_frac", "color", "effect", "start_s")
    return [tuple(row.get(key) for key in keys) for row in rows]


@pytest.mark.parametrize(("title", "language"), CASES, ids=["en", "tr"])
def test_the_same_inputs_offer_the_same_looks_in_a_new_process(title, language):
    seed = fit.look_seed("thread", "user", title)
    first = fit.fitted_intro_looks(title, seed, language)
    fit._fitted.cache_clear()
    again = fit.fitted_intro_looks(title, seed, language)
    assert len(first) >= 2
    assert [(look.key, look.detail()) for look in again] == [
        (look.key, look.detail()) for look in first
    ]
    assert [_drawn(look.rows) for look in again] == [_drawn(look.rows) for look in first]


@pytest.mark.parametrize(("title", "language"), CASES, ids=["en", "tr"])
def test_a_tapped_look_renders_as_its_tile_on_the_same_speaker(title, language):
    seed = fit.look_seed("thread", "user", title)
    looks = fit.fitted_intro_looks(title, seed, language)
    evidence = styles.Evidence(
        face=scene_mod.__getattr__("TYPICAL_FACE"),
        face_source="typical",
        zones=styles._TOP_BAND_ZONES,
    )
    for look in looks:
        stamp = fit.creator_stamp(title, seed, look.key, look.detail())
        assert stamp is not None and stamp["source"] == "creator"
        rows, receipt, info = pick.fit_intro_scene(
            stamp,
            title,
            canvas=PORTRAIT,
            timeline_duration_s=60.0,
            duration_s=None,
            language=language,
            place=styles.place_with(evidence, PORTRAIT),
        )
        assert rows is not None, info
        assert info["chosen"] == {
            "candidate": 0,
            "font_pair": look.key,
            "zone": look.zone,
            "ink": look.ink,
            "source": "creator",
        }
        assert _drawn(rows) == _drawn(look.rows)
        assert " ".join(row["text"] for row in rows) == title
        if language == "tr":
            assert {row.get("text_language") for row in rows} == {"tr"}


def test_v1_looks_are_plain_looks():
    seed = fit.look_seed("thread", "user", EN)
    for look in fit.fitted_intro_looks(EN, seed, None):
        assert look.entrance != "pen"
        stamp = fit.creator_stamp(EN, seed, look.key, look.detail())
        [candidate] = stamp["candidates"]
        assert not {"sound", "sound_cue", "arrangement"} & set(candidate)


def test_an_excluded_font_drops_only_its_pairs():
    seed = fit.look_seed("thread", "user", EN)
    every = fit.fitted_intro_looks(EN, seed, None)
    family = scene_mod.FONT_PAIRS[every[0].key].solid.family.casefold()
    kept = fit.fitted_intro_looks(EN, seed, None, {family})
    assert kept and all(not pick.pair_uses_font(look.key, {family}) for look in kept)
    unchanged = {look.key: look.detail() for look in every}
    for look in kept:
        if look.key in unchanged:
            assert look.detail() == unchanged[look.key]


def test_a_failing_fit_offers_nothing(monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no skia here")

    monkeypatch.setattr(styles, "fit_looks", broken)
    fit._fitted.cache_clear()
    assert fit.fitted_intro_looks(EN, "seed-x", None) == ()
    fit._fitted.cache_clear()


def test_an_answer_for_another_title_stamps_nothing():
    seed = fit.look_seed("thread", "user", EN)
    look = fit.fitted_intro_looks(EN, seed, None)[0]
    assert fit.creator_stamp("a much shorter title", seed, look.key, look.detail()) is None
    assert fit.creator_stamp(EN, seed, look.key, {**look.detail(), "zone": "under_chin"}) is None
    assert fit.creator_stamp(EN, seed, "no_such_pair", look.detail()) is None


@pytest.mark.parametrize(("title", "language"), CASES, ids=["en", "tr"])
def test_landscape_montage_tiles_and_render_keep_the_words(title, language):
    seed = fit.look_seed("thread", "user", title)
    looks = fit.fitted_intro_looks(title, seed, language, family="montage", canvas=LANDSCAPE)
    assert len(looks) >= 2
    for look in looks:
        stamp = fit.creator_stamp(title, seed, look.key, look.detail())
        rows, receipt, info = pick.fit_intro_scene(
            stamp,
            title,
            canvas=LANDSCAPE,
            timeline_duration_s=60,
            duration_s=None,
            language=language,
            place=styles.place_with(fit.ask_evidence("montage"), LANDSCAPE),
        )
        assert rows is not None, info
        assert scene_mod.placement_is_clean(receipt)
        assert " ".join(row["text"] for row in rows) == title
        assert _drawn(rows) == _drawn(look.rows)


@pytest.mark.parametrize(
    "title,seed,language",
    [(EN, "seed-12", None), (TR, "3b227ca2f8116983", "tr")],
    ids=["english-menu", "turkish-landscape-regression"],
)
def test_offered_talking_styles_can_draw_on_either_canvas(title, seed, language):
    looks = fit.fitted_intro_looks(title, seed, language)
    assert len(looks) >= 2
    placements = (
        (PORTRAIT, styles.place_with(fit.ask_evidence("talking"), PORTRAIT)),
        (LANDSCAPE, partial(scene_mod.place_on_typical_face, canvas=LANDSCAPE)),
    )
    for look in looks:
        stamp = fit.creator_stamp(title, seed, look.key, look.detail())
        assert stamp is not None
        for canvas, place in placements:
            rows, _, info = pick.fit_intro_scene(
                stamp,
                title,
                canvas=canvas,
                timeline_duration_s=60,
                duration_s=None,
                language=language,
                place=place,
            )
            assert rows is not None, (look.key, canvas, info)
            assert " ".join(row["text"] for row in rows) == title
            assert info["chosen"]["font_pair"] == look.key
