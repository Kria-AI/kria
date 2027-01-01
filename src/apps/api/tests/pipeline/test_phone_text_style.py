"""Regression cases written before the KRI-648 styling implementation.

These exercise real font coverage/measurement and the phone compiler boundary.
"""

from copy import deepcopy

import pytest

from app.pipeline.phone_text_style import resolve_phone_text_style
from app.schemas.phone_text_style import TextStyleRule

pytestmark = pytest.mark.journey("kri-648-phone-text")


def title(text="A slow morning in Lisbon"):
    return dict(
        id="guided-title",
        text=text,
        role="generative_intro",
        start_s=0,
        end_s=3,
        position="custom",
        x_frac=0.5,
        y_frac=0.16,
        font_family="Fraunces",
        size_px=104,
        color="#FFFFFF",
        stroke_width=3,
        shadow_enabled=True,
        alignment="center",
        max_width_frac=0.8,
        effect="static",
    )


def test_default_resolves_without_rewriting_input_or_copy():
    rows = [title()]
    before = deepcopy(rows)
    result = resolve_phone_text_style(rows)
    assert rows == before
    assert result[0]["text"] == before[0]["text"]
    assert result[0]["start_s"] == 0 and result[0]["end_s"] == 3
    assert result[0]["stroke_width"] == 0
    assert result[0]["alignment"] == "left"
    assert result[0]["max_width_frac"] <= 0.68


def test_current_video_overrides_properties_independently():
    result = resolve_phone_text_style(
        [title()],
        preferences={
            "all_text": {"font_family": "Inter", "shadow_enabled": False, "stroke_width": 0},
            "title": {"color": "#FFFF00"},
        },
        requested={"title": {"font_family": "Pacifico", "shadow_enabled": True}},
    )
    assert result[0]["font_family"] == "Pacifico"
    assert result[0]["shadow_enabled"] is True
    assert result[0]["stroke_width"] == 0
    assert result[0]["color"] == "#FFFF00"


def test_limited_font_fallback_preserves_turkish_and_exclusions():
    text = "İstanbul'da güzel bir gün"
    result = resolve_phone_text_style(
        [title(text)],
        preferences={"title": {"favorite_fonts": ["Big Curls"], "excluded_fonts": ["Inter"]}},
    )
    assert result[0]["text"] == text
    assert result[0]["font_family"] not in {"Big Curls", "Inter"}


def test_required_font_with_missing_glyphs_requests_clarification():
    # KRI-785: Turkish letters Big Curls lacks use its glyph-safe partner (the
    # face the cloud and iOS swap to); only text NO bundled face draws declines.
    rows = resolve_phone_text_style(
        [title("İstanbul")], requested={"title": {"font_family": "Big Curls"}}
    )
    assert rows[0]["font_family"] == "Great Vibes"
    with pytest.raises(ValueError, match="draw"):
        resolve_phone_text_style([title("東京")], requested={"title": {"font_family": "Big Curls"}})


def test_off_effects_survive_styled_input_and_role_overrides():
    rows = [
        {**title(), "shadow_enabled": False},
        {**title("Pinned corner"), "id": "guided-pinned-0", "shadow_enabled": False},
    ]
    result = resolve_phone_text_style(
        rows, preferences={"title": {"shadow_enabled": True}, "all_text": {"stroke_width": 0}}
    )
    assert result[0]["shadow_enabled"] is True
    assert result[1]["shadow_enabled"] is False
    assert all(x["stroke_width"] == 0 for x in result)


@pytest.mark.parametrize(
    "text",
    [
        "Lisbon",
        "A slow morning in Lisbon",
        "The best part of Lisbon was getting lost in its beautiful streets",
    ],
)
def test_whole_title_fits_and_clears_watermark(text):
    from app.pipeline.phone_text_style import measure_box

    rows = resolve_phone_text_style([title(text)])
    left, top, right, bottom = measure_box(rows[0])
    assert left >= 0.055 and right <= 0.83
    assert top >= 0.10
    assert bottom < 0.73


def test_preference_rejects_unknown_fonts_and_overlapping_font_sets():
    with pytest.raises(ValueError):
        TextStyleRule(font_family="Unknown font")
    with pytest.raises(ValueError):
        TextStyleRule(favorite_fonts=["Inter"], excluded_fonts=["Inter"])


def _real_lyric_row():
    from app.pipeline.lyric_injector import build_lyric_seed_elements

    cache = {
        "source": "lrclib_synced+whisper",
        "lines": [
            {
                "text": "Hello world",
                "start_s": 0.5,
                "end_s": 1.5,
                "words": [
                    {"text": "Hello", "start_s": 0.5, "end_s": 1.0},
                    {"text": "world", "start_s": 1.0, "end_s": 1.5},
                ],
            },
            {"text": "Goodbye now", "start_s": 2.0, "end_s": 3.0, "words": []},
            {"text": "One more", "start_s": 3.5, "end_s": 4.5, "words": []},
            {"text": "Last line", "start_s": 5.0, "end_s": 6.0, "words": []},
        ],
    }
    rows = build_lyric_seed_elements(cache, 0.0, 10.0, {"enabled": True})
    return next(row for row in rows if row["id"] == "lyr-L3")


def test_template_lyric_row_takes_the_lyric_preference_not_the_title_one():
    """Runs the real style pass: the lyric preference colours the row, the title one does not."""
    row = _real_lyric_row()
    assert row["role"] == "lyric_line" and row["source_params"]["source"] == "lyric_seed"
    (resolved,) = resolve_phone_text_style(
        [row], preferences={"lyric": {"color": "#FFFF00"}, "title": {"color": "#FF0000"}}
    )
    assert resolved["color"] == "#FFFF00"
    assert resolved["source_params"]["phone_text_style_version"] == 1


def test_template_lyric_row_resolves_with_no_saved_preference():
    """The style pass measures a lyric row (the burn path drops lyric lines by default)."""
    (resolved,) = resolve_phone_text_style([_real_lyric_row()])
    assert resolved["size_px"] and 0 <= resolved["y_frac"] <= 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": "x1"},
        {"id": "x1", "role": "generative_intro", "source_params": {"source": "lyric_seed"}},
        {"id": "x1", "role": "lyric_line", "source_params": {}},
        {"id": "lyr-L3", "role": "generative_intro", "source_params": {}},
    ],
)
def test_each_lyric_signal_alone_classifies_as_lyric(overrides):
    from app.pipeline.phone_text_style import text_role

    base = {"id": "x1", "role": "generative_intro", "source_params": {}}
    row = {**base, **overrides}
    expected = "title" if overrides == {"id": "x1"} else "lyric"
    assert text_role(row) == expected


def test_a_plan_authored_shadow_does_not_beat_the_account_default():
    result = resolve_phone_text_style([title()])
    assert result[0]["shadow_enabled"] is False


def test_an_explicit_ask_for_a_shadow_wins_over_the_default():
    by_preference = resolve_phone_text_style(
        [title()], preferences={"title": {"shadow_enabled": True}}
    )
    by_request = resolve_phone_text_style(
        [{**title(), "shadow_enabled": False}], requested={"all_text": {"shadow_enabled": True}}
    )
    assert by_preference[0]["shadow_enabled"] is True
    assert by_request[0]["shadow_enabled"] is True


def test_a_shadow_the_creator_added_in_the_editor_survives():
    row = title()
    row["source_params"] = {"creator_style_fields": ["shadow_enabled"]}
    assert resolve_phone_text_style([row])[0]["shadow_enabled"] is True


def test_explicit_shadow_off_still_beats_the_rows_own_shadow():
    off_by_preference = resolve_phone_text_style(
        [title()], preferences={"title": {"shadow_enabled": False}}
    )
    off_by_request = resolve_phone_text_style(
        [title()], requested={"all_text": {"shadow_enabled": False}}
    )
    assert off_by_preference[0]["shadow_enabled"] is False
    assert off_by_request[0]["shadow_enabled"] is False


@pytest.mark.parametrize("own", [None, False])
def test_rows_without_a_shadow_stay_without_one(own):
    row = {**title(), "shadow_enabled": own}
    assert resolve_phone_text_style([row])[0]["shadow_enabled"] is False
    missing = {k: v for k, v in title().items() if k != "shadow_enabled"}
    assert resolve_phone_text_style([missing])[0]["shadow_enabled"] is False


# No role keeps a shadow its writer authored: the account default says no shadow, and only the
# creator's own ask (chat request, saved preference) or an editor edit turns one on.
AUTHORED_SHADOW_ROWS = {
    "title": {},
    "pinned": {"id": "guided-pinned-0", "x_frac": 0.92, "y_frac": 0.12, "alignment": "right"},
    "pin_prefix": {"id": "pin-1", "x_frac": 0.92, "y_frac": 0.12, "alignment": "right"},
    "guided_label": {"id": "guided-label-1"},
    "speech_montage_label": {"id": "clip-label-0"},
    "caption": {"id": "caption-0"},
    "song_caption": {"id": "song-caption-0"},
}


@pytest.mark.parametrize("name", sorted(AUTHORED_SHADOW_ROWS))
def test_no_row_keeps_an_authored_shadow(name):
    row = {**title("Day 1"), "size_px": 60, **AUTHORED_SHADOW_ROWS[name]}
    assert row["shadow_enabled"] is True
    (resolved,) = resolve_phone_text_style([row])
    assert resolved["shadow_enabled"] is False
    assert resolved["size_px"] == 60


# --- KRI-1968: a text on its own box is read against the box, not the footage -----------------
# The incident: the closing tag of a Talk to Camera video is built #111111 on a #C5F82A box; over
# dark stone the pass made it white, 1.25:1 on that box.

_LIME = "#C5F82A"


def _grey(*levels):
    """One flat grey 108x192 sample per level, back to back over the three seconds."""
    step = 3 / len(levels)
    return [
        {"start_s": i * step, "end_s": (i + 1) * step, "pixels": bytes([level]) * (108 * 192)}
        for i, level in enumerate(levels)
    ]


def _closing_tag(**changes):
    from app.pipeline.phone_subtitled_title import talking_closing_element

    row = talking_closing_element("Sence bunu nasıl yaptılar?", start_s=0.0, end_s=3.0)
    assert row is not None and row["background_color"] == _LIME
    return {**row, **changes}


def _on_box(row):
    from app.pipeline.caption_legibility import contrast_ratio, relative_luminance

    return contrast_ratio(
        relative_luminance(row["color"]), relative_luminance(row["background_color"])
    )


@pytest.mark.parametrize(
    "levels",
    [(20,), (70,), (110,), (150,), (235,), (20, 235)],
    ids=["black", "dark-stone", "mid", "mid-light", "light", "dark-then-light"],
)
def test_the_closing_tag_keeps_its_dark_letters_on_any_footage(levels):
    (styled,) = resolve_phone_text_style([_closing_tag()], background_frames=_grey(*levels))
    assert (styled["color"], styled["background_color"]) == ("#111111", _LIME)
    assert _on_box(styled) >= 4.5


@pytest.mark.parametrize(
    ("color", "box", "expected"),
    [
        ("#FFFFFF", _LIME, "#000000"),  # a tag the pass turned white before, styled again
        ("#111111", "#1A1A1A", "#FFFFFF"),
        (None, "#1A1A1A", "#FFFFFF"),
        ("#FFD84D", "#1A1A1A", "#FFD84D"),  # readable as it is: the design stays
    ],
    ids=["white-on-lime", "dark-on-dark", "no-colour", "yellow-on-dark"],
)
def test_letters_that_cannot_be_read_on_their_box_turn_black_or_white(color, box, expected):
    row = _closing_tag(color=color, background_color=box)
    for level in (20, 235):
        (styled,) = resolve_phone_text_style([row], background_frames=_grey(level))
        assert styled["color"] == expected
        assert _on_box(styled) >= 4.5


@pytest.mark.parametrize(
    "frames",
    [None, [], [{**_grey(20)[0], "start_s": 8.0, "end_s": 9.0}]],
    ids=["none", "empty", "sampled-elsewhere"],
)
def test_the_box_rule_needs_no_footage_sample(frames):
    """Sampling can fail or miss the row's window: the box is known all the same."""
    (tag,) = resolve_phone_text_style([_closing_tag()], background_frames=frames)
    (white,) = resolve_phone_text_style([_closing_tag(color="#FFFFFF")], background_frames=frames)
    assert (tag["color"], white["color"]) == ("#111111", "#000000")
    # Without a box and without a sample there is nothing to judge against: the row's own colour.
    for color in ("#FFFFFF", "#111111"):
        row = _closing_tag(color=color)
        del row["background_color"]
        (plain,) = resolve_phone_text_style([row], background_frames=frames)
        assert plain["color"] == color


def test_a_text_without_a_box_still_takes_its_colour_from_the_footage():
    row = {k: v for k, v in _closing_tag().items() if k != "background_color"}
    (on_dark,) = resolve_phone_text_style([row], background_frames=_grey(20))
    (on_light,) = resolve_phone_text_style([row], background_frames=_grey(235))
    assert (on_dark["color"], on_light["color"]) == ("#FFFFFF", "#000000")


@pytest.mark.parametrize("sampled", [True, False], ids=["sampled", "no-sample"])
@pytest.mark.parametrize("how", ["request", "preference", "editor"])
def test_the_creators_own_colour_wins_on_a_box_too(how, sampled):
    row, rules = _closing_tag(), {}
    if how == "editor":
        source = {**row["source_params"], "creator_style_fields": ["color"]}
        row = {**row, "color": "#FFFFFF", "source_params": source}
    else:
        key = "requested" if how == "request" else "preferences"
        rules = {key: {"title": {"color": "#FFFFFF"}}}
    frames = _grey(70) if sampled else None
    (styled,) = resolve_phone_text_style([row], background_frames=frames, **rules)
    assert styled["color"] == "#FFFFFF"


# --- KRI-1982 / KRI-1958: one automatic colour and one text family per video ------------------
# The incidents: a montage asked for no colour came out with one label black on a bright pavement
# and another white, in a second font; a lyric caption turned black half way through a sentence
# over a night stadium.

_DARK, _BRIGHT = 20, 235


def _windows(*levels, step=1.0):
    """One flat grey sample per window of ``step`` seconds; a pair splits a window top/bottom."""
    frames = []
    for index, level in enumerate(levels):
        if isinstance(level, tuple):
            pixels = bytes([level[0]]) * (108 * 96) + bytes([level[1]]) * (108 * 96)
        else:
            pixels = bytes([level]) * (108 * 192)
        frames.append({"start_s": index * step, "end_s": (index + 1) * step, "pixels": pixels})
    return frames


def _text(row_id, text, window, *, font="Fraunces", y=0.16, **changes):
    return {
        **title(text),
        "id": row_id,
        "start_s": float(window),
        "end_s": float(window + 1),
        "y_frac": y,
        "font_family": font,
        "size_px": 60,
        "stroke_width": 0,
        "shadow_enabled": False,
        **changes,
    }


def _montage_texts():
    """Title, two clip labels (a writer's own font on each) and the closing line."""
    return [
        _text("guided-title", "Our week in Argentina", 0),
        _text("guided-label-1", "Buenos Aires", 1, font="Montserrat", y=0.7),
        _text("guided-label-2", "Michelin 2024 ve 2025", 2, font="Montserrat", y=0.7),
        _text("guided-closing", "See you soon", 3),
    ]


def _lyrics():
    """One caption, one row per word, as the song writer builds it."""
    return [
        _text(f"song-caption-{index}", word, index, font="TikTok Sans Bold", y=0.68)
        for index, word in enumerate(["I", "follow", "you", "I", "I"])
    ]


def _shadowed(row):
    return row.get("shadow_enabled") is True


def test_a_montage_with_no_asked_colour_gets_one_colour_for_every_text():
    frames = _windows(_DARK, _BRIGHT, _DARK, _DARK)
    rows = resolve_phone_text_style(_montage_texts(), background_frames=frames)
    assert {row["color"] for row in rows} == {"#FFFFFF"}
    # One label sits on a bright pavement: the whole set takes the soft shadow.
    assert all(_shadowed(row) and row["shadow_color"] == "#000000" for row in rows)


def test_a_montage_on_mostly_bright_footage_is_black_for_every_text():
    frames = _windows(_BRIGHT, _BRIGHT, _BRIGHT, _DARK)
    rows = resolve_phone_text_style(_montage_texts(), background_frames=frames)
    assert {row["color"] for row in rows} == {"#000000"}
    assert all(_shadowed(row) and row["shadow_color"] == "#FFFFFF" for row in rows)


def test_a_lyric_caption_keeps_one_colour_over_a_night_stadium():
    frames = _windows(_DARK, _DARK, _DARK, _BRIGHT, _BRIGHT)
    rows = resolve_phone_text_style(_lyrics(), background_frames=frames)
    assert {row["color"] for row in rows} == {"#FFFFFF"}
    assert all(map(_shadowed, rows))


def test_a_mixed_frame_takes_white_or_black_never_grey():
    # The same second shows a dark shot and a bright one: mid grey would read better than both.
    rows = resolve_phone_text_style(
        [_text("guided-title", "Harbour", 0)],
        background_frames=[*_windows(_DARK), *_windows(_BRIGHT)],
    )
    assert rows[0]["color"] in {"#FFFFFF", "#000000"}
    assert _shadowed(rows[0])


def test_a_tie_is_white_and_a_row_with_no_sample_follows_the_set():
    rows = [
        _text("guided-title", "Night", 0),
        _text("guided-closing", "Day", 1),
        _text("guided-label-1", "Unsampled", 7, y=0.7, color="#FF0000"),
    ]
    styled = resolve_phone_text_style(rows, background_frames=_windows(_DARK, _BRIGHT))
    assert {row["color"] for row in styled} == {"#FFFFFF"}
    assert all(map(_shadowed, styled))
    unsampled = resolve_phone_text_style(rows, background_frames=None)
    assert [row["color"] for row in unsampled] == ["#FFFFFF", "#FFFFFF", "#FF0000"]
    assert not any(map(_shadowed, unsampled))


def test_a_tie_between_two_weak_fills_goes_to_the_one_that_still_reads():
    # Neither fill reaches 4.5:1 over this hold, but black keeps about 4:1 and white about 1:1.
    rows = resolve_phone_text_style(
        [_text("guided-title", "Harbour", 0)],
        background_frames=[*_windows(107), *_windows(_BRIGHT)],
    )
    assert rows[0]["color"] == "#000000"
    assert _shadowed(rows[0]) and rows[0]["shadow_color"] == "#FFFFFF"


def test_a_readable_set_gets_no_shadow():
    rows = resolve_phone_text_style(
        _montage_texts(), background_frames=_windows(_DARK, _DARK, _DARK, _DARK)
    )
    assert {row["color"] for row in rows} == {"#FFFFFF"}
    assert not any(map(_shadowed, rows))
    assert not any("shadow_color" in row for row in rows)


def test_a_creator_colour_stays_and_does_not_join_the_set():
    frames = _windows(_DARK, _BRIGHT, _DARK, _DARK)
    asked = resolve_phone_text_style(
        _montage_texts(), requested={"label": {"color": "#FFFF00"}}, background_frames=frames
    )
    assert [row["color"] for row in asked] == ["#FFFFFF", "#FFFF00", "#FFFF00", "#FFFFFF"]
    assert not any(map(_shadowed, asked))
    rows = _montage_texts()
    rows[1] = {**rows[1], "color": "#FF0000", "source_params": {"creator_style_fields": ["color"]}}
    edited = resolve_phone_text_style(rows, background_frames=frames)
    assert edited[1]["color"] == "#FF0000" and not _shadowed(edited[1])


@pytest.mark.parametrize("how", ["preference", "request", "editor"])
def test_a_shadow_the_creator_decided_about_is_never_added(how):
    rows, rules = _montage_texts(), {}
    if how == "editor":
        rows[1]["source_params"] = {"creator_style_fields": ["shadow_enabled"]}
    else:
        key = "preferences" if how == "preference" else "requested"
        rules = {key: {"label": {"shadow_enabled": False}}}
    styled = resolve_phone_text_style(
        rows, background_frames=_windows(_DARK, _BRIGHT, _DARK, _DARK), **rules
    )
    assert not _shadowed(styled[1])
    assert _shadowed(styled[0]) and _shadowed(styled[3])


def test_a_second_pass_keeps_or_drops_the_shadow_this_pass_added():
    mixed = _windows(_DARK, _BRIGHT, _DARK, _DARK)
    once = resolve_phone_text_style(_montage_texts(), background_frames=mixed)
    assert resolve_phone_text_style(once, background_frames=mixed) == once
    # The footage changed (a swapped clip) and every line now reads: the shadow goes.
    dark = resolve_phone_text_style(once, background_frames=_windows(_DARK, _DARK, _DARK, _DARK))
    assert not any(map(_shadowed, dark))
    assert not any("shadow_color" in row or "shadow_opacity" in row for row in dark)
    assert not any("legibility" in row["source_params"] for row in dark)


def test_the_soft_shadow_survives_to_the_overlay_and_needs_no_design_paint():
    from app.agents._schemas.text_element import TextElement
    from app.pipeline.generative_overlays import build_overlays_from_text_elements

    (row, *_rest) = resolve_phone_text_style(
        _montage_texts(), background_frames=_windows(_DARK, _BRIGHT, _DARK, _DARK)
    )
    (overlay,) = build_overlays_from_text_elements(
        [TextElement.model_validate(row)], video_duration_s=4.0, independent_box_alignment=True
    )
    assert overlay["shadow_enabled"] is True and overlay["shadow_color"] == "#000000"
    assert overlay.get("shadow_blur") is None and "scrim" not in overlay


@pytest.mark.parametrize("fails", [False, True], ids=["picked", "pick-unavailable"])
def test_title_labels_and_closing_share_one_family(fails):
    texts = _montage_texts()
    for row in texts:
        row.pop("font_family")
    rows = resolve_phone_text_style(
        texts,
        selected_fonts=None if fails else {"title": "Pacifico", "label": "Montserrat"},
        initial_creation=True,
    )
    # "Our week in Argentina" is four words: a script face does not suit it, the label's does.
    assert len({row["font_family"] for row in rows}) == 1
    assert rows[0]["font_family"] == ("Instrument Serif Italic" if fails else "Montserrat")


def test_a_short_title_keeps_its_script_face_for_the_labels():
    rows = [_text("guided-title", "Buenos Aires", 0), _text("guided-label-1", "La Boca", 1, y=0.7)]
    styled = resolve_phone_text_style(
        rows, selected_fonts={"title": "Pacifico", "label": "Montserrat"}
    )
    assert {row["font_family"] for row in styled} == {"Pacifico"}


def test_a_title_face_that_cannot_draw_a_label_yields_to_the_labels_face():
    # Big Curls has no Turkish ş / ğ, so the title's face cannot draw the label.
    rows = [_text("guided-title", "Istanbul", 0), _text("guided-label-1", "Beşiktaş", 1, y=0.7)]
    styled = resolve_phone_text_style(
        rows, selected_fonts={"title": "Big Curls", "label": "Montserrat"}
    )
    assert {row["font_family"] for row in styled} == {"Montserrat"}


@pytest.mark.parametrize(
    "rules",
    [
        {"requested": {"label": {"font_family": "Inter"}}},
        {"preferences": {"label": {"font_family": "Inter"}}},
        {"preferences": {"label": {"favorite_fonts": ["Inter"]}}},
    ],
    ids=["asked", "saved", "favourite"],
)
def test_a_role_with_its_own_font_keeps_it(rules):
    styled = resolve_phone_text_style(
        _montage_texts(), selected_fonts={"title": "Nunito ExtraBold"}, **rules
    )
    assert [row["font_family"] for row in styled] == [
        "Nunito ExtraBold",
        "Inter",
        "Inter",
        "Nunito ExtraBold",
    ]


def test_a_later_styling_call_follows_the_family_already_picked():
    from app.services import phone_text_styling as styling

    title = _text("guided-title", "Buenos Aires", 0)
    label = _text("guided-label-1", "La Boca", 1, y=0.7)
    policy = {"version": 1, "selection_calls": 2, "selected_fonts": {"title": "Montserrat"}}

    @styling.phone_text_generation
    def writer(job_id, snapshot):
        return [
            *styling.generation_style_rows([title], job_id=job_id),
            *styling.generation_style_rows([label], job_id=job_id),
        ]

    styled = writer("3930c822", {styling.PHONE_TEXT_STYLE_FIELD: policy})
    assert [row["font_family"] for row in styled] == ["Montserrat", "Montserrat"]


def test_a_role_keeps_its_own_pick_over_another_roles_on_a_restyle():
    (row,) = resolve_phone_text_style(
        [_text("guided-label-1", "La Boca", 1, y=0.7)],
        selected_fonts={"title": "Montserrat", "label": "Pacifico"},
    )
    assert row["font_family"] == "Pacifico"


def test_an_earlier_script_face_is_not_followed_by_a_long_label():
    (row,) = resolve_phone_text_style(
        [_text("guided-label-1", "The old harbour of La Boca", 1, y=0.7)],
        selected_fonts={"title": "Pacifico"},
    )
    assert row["font_family"] != "Pacifico"


def test_captions_and_lyrics_keep_their_own_face():
    rows = [*_montage_texts(), *_lyrics()]
    styled = resolve_phone_text_style(
        rows,
        selected_fonts={
            "title": "Nunito ExtraBold",
            "label": "Montserrat",
            "lyric": "TikTok Sans Bold",
        },
    )
    assert {row["font_family"] for row in styled[:4]} == {"Nunito ExtraBold"}
    assert {row["font_family"] for row in styled[4:]} == {"TikTok Sans Bold"}
