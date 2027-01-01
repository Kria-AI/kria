"""Qendresa case 3: "no captions" in the same message moves her text's place and colour to captions.

Her Q3 message: 'Just put this text in the middle for the whole video: "..." Small white text like
TikTok's, no captions and nothing else. ...'. The phone text-style pass reads style words from the
job's request (`schemas.phone_text_style.explicit_text_rule`, read by
`services.phone_text_styling.requested_style`). It filed "in the middle" + "white" under the
CAPTION role because "captions" appears in "no captions", and stripped the strategy's white
`text_color` from `all_text`; her pinned line stayed at the top.

The first four tests are the kit's `test_q3_no_captions_steals_text_style.py`, ported with the same
assertions. The rest are the neighbours from `docs/reviews/no-captions-text-style-failure-modes.md`
(rows D4-D16). Deterministic: pure parser, the deterministic placement pass (Skia measurement, no
model; `selected_fonts={}` = the typography agent's fallback) and the dispatch stamp.
"""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

for key, value in {
    "STORAGE_BUCKET": "nova-test",
    "STORAGE_PROVIDER": "gcs",
    "OPENAI_API_KEY": "sk-test",
    "TOKEN_ENCRYPTION_KEY": "x",
    "DATABASE_URL": "postgresql://localhost:5432/nova_test",
    "ALLOWED_ORIGINS": '["http://localhost:3000"]',
}.items():
    os.environ.setdefault(key, value)

import pytest  # noqa: E402

from app.config import settings  # noqa: E402
from app.kria.brief import BriefRequirement, CreativeBrief  # noqa: E402
from app.kria.brief_binding import BriefBinding, bound_request  # noqa: E402
from app.pipeline.guided_story import compile_execution_plan  # noqa: E402
from app.pipeline.phone_text_style import resolve_phone_text_style  # noqa: E402
from app.pipeline.unified_montage import UnifiedClip, brief_view, plan_unified_montage  # noqa: E402
from app.schemas.phone_text_style import explicit_text_rule  # noqa: E402
from app.services.phone_text_styling import (  # noqa: E402
    PHONE_TEXT_STYLE_FIELD,
    requested_style,
    stamp_phone_text_style,
)

TEXT = "The prompt I run at the end of every Claude session"
PROMPT = (
    f'Just put this text in the middle for the whole video: "{TEXT}". Small white text like '
    "TikTok's, no captions and nothing else. Keep the whole clip, don't cut it. Mute my sound, "
    "I'll add a song on TikTok."
)
HER_TEXT_LOOK = {"position": "middle", "color": "#FFFFFF"}


def _switch(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    # Written to the instance dict so the test also runs (red) before the setting exists.
    monkeypatch.setitem(settings.__dict__, "text_style_segment_role_enabled", on)


# ------------------------------------------------------------ the kit tests (ported, same asserts)


def test_middle_and_white_style_her_text_not_the_captions() -> None:
    requested = requested_style({}, PROMPT)
    text_rule = requested.get("all_text", {})
    assert text_rule.get("position") == "middle" and text_rule.get("color") == "#FFFFFF", (
        f"requested_style filed her text's look as {requested}"
    )


def test_strategy_white_text_colour_survives_a_no_captions_ask() -> None:
    requested = requested_style({"text_color": "#FFFFFF"}, PROMPT)
    assert requested.get("all_text", {}).get("color") == "#FFFFFF", (
        f"the strategy's white text_color was dropped: {requested}"
    )


def test_her_pinned_line_lands_centred_in_the_middle_band() -> None:
    clip = UnifiedClip(
        media_id="clip-1",
        proxy_path="users/u/analysis-proxy-clip-1.mp4",
        generation="1",
        duration_s=11.0,
        width=1080,
        height=1920,
        analysis={"best_moments": []},
    )
    strategy = {
        "edit_format": "montage",
        "audio_strategy": "licensed_music",
        "direction": "fast_montage",
        # The nearest corner the Main Creator can pick for "in the middle" (corners only).
        "pinned_texts": [{"text": TEXT, "corner": "top_center"}],
        "text_color": "#FFFFFF",
    }
    plan = plan_unified_montage([clip], brief_view(None), strategy=strategy)
    rows = compile_execution_plan(plan.guided_edit(), track=None)["text_elements"]
    styled = resolve_phone_text_style(
        rows,
        preferences={"all_text": {}},
        requested=requested_style(strategy, PROMPT),
        selected_fonts={},
    )
    pin = next(row for row in styled if row["id"] == "guided-pinned-0")
    # answer_key.json Q3 rule text_place: centred x 0.4-0.6 at 0.25-0.65 height.
    assert 0.4 <= pin["x_frac"] <= 0.6 and 0.25 <= pin["y_frac"] <= 0.65, (
        f"her line sits at x={pin['x_frac']} y={pin['y_frac']} (asked: the middle)"
    )
    assert pin["color"] == "#FFFFFF", f"her line is {pin['color']} (asked: white)"


def test_control_without_the_caption_word_the_line_is_centred_and_white() -> None:
    requested = requested_style({}, PROMPT.replace("no captions and nothing else", "nothing else"))
    assert requested == {"all_text": {"position": "middle", "color": "#FFFFFF"}}


# ------------------------------------------------------------------- neighbours (failure modes)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # D4: plain "text" words right after the caption words describe the captions.
        (
            "Captions word by word, black bold text in a light grey box near the bottom.",
            ("caption", {"color": "#000000"}),
        ),
        # D4b (review): plain "text" words in a later sentence describe the role named before
        # them, as before this fix.
        ("Make the title bold. The text should be white.", ("title", {"color": "#FFFFFF"})),
        ("Captions please. Make the text yellow.", ("caption", {"color": "#FFFF00"})),
        (
            "Captions with no outline. White text.",
            ("caption", {"color": "#FFFFFF", "stroke_width": 0}),
        ),
        # D5: the caption segment holds a place word, so the plain colour before it follows it.
        ("White text, captions in the middle", ("caption", HER_TEXT_LOOK)),
        # D8: a shadow word is read from the whole message; its role is unknown -> nothing.
        ("Small white text in the middle, no captions, no shadows", None),
        # D9: a role word inside her quoted line is her text, not a role.
        ('Put "My captions diary" in the middle in white', ("all_text", HER_TEXT_LOOK)),
        # D10: Turkish, "put this text in the middle, white, no subtitles".
        ("Bu yazıyı ortaya koy, beyaz olsun, altyazı olmasın.", ("all_text", HER_TEXT_LOOK)),
        # D1 on the parser itself.
        (PROMPT, ("all_text", HER_TEXT_LOOK)),
    ],
)
def test_style_words_follow_the_text_they_sit_next_to(text, expected) -> None:
    assert explicit_text_rule(text) == expected


def test_switch_off_is_the_old_whole_message_role(monkeypatch) -> None:
    """D16: TEXT_STYLE_SEGMENT_ROLE_ENABLED=false files her look under captions, as before."""
    _switch(monkeypatch, False)
    assert explicit_text_rule(PROMPT) == ("caption", HER_TEXT_LOOK)
    assert requested_style({"text_color": "#FFFFFF"}, PROMPT) == {"caption": HER_TEXT_LOOK}


# ------------------------------------------------------- the typed "captions off" fact (D6/D7/D12)


def _stamped(monkeypatch, request: str, captions: str | None) -> dict:
    monkeypatch.setattr(settings, "phone_text_styling_enabled", True)
    facts = {"captions": captions} if captions else {}
    brief = CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(
                id="r1", kind="style", scope="global", description=request, facts=facts
            )
        ],
    )
    job = SimpleNamespace(
        assembly_plan={
            "creator_brief_binding": BriefBinding.create(uuid.uuid4(), brief).model_dump(
                mode="json"
            )
        },
        all_candidates={"creator_request": request, "creator_strategy": {}},
    )
    stamp_phone_text_style(job)
    return job.assembly_plan[PHONE_TEXT_STYLE_FIELD]["requested"]


@pytest.mark.parametrize(
    "request_text",
    [
        # D6: the caption words come first, so the words alone hand her look to the captions.
        "No captions, white text in the middle.",
        "No captions. White text in the middle.",
        # D7: one segment names both.
        "White text in the middle with no captions.",
    ],
)
def test_a_brief_with_captions_off_gives_the_look_to_her_text(monkeypatch, request_text) -> None:
    assert _stamped(monkeypatch, request_text, "off") == {"all_text": HER_TEXT_LOOK}


def test_a_brief_with_captions_on_keeps_the_caption_look(monkeypatch) -> None:
    """D12 negative control: captions on (or no caption fact) keeps the caption rule."""
    request = "No captions, white text in the middle."
    assert _stamped(monkeypatch, request, "on") == {"caption": HER_TEXT_LOOK}
    assert _stamped(monkeypatch, request, None) == {"caption": HER_TEXT_LOOK}


def test_switch_off_skips_the_typed_backstop(monkeypatch) -> None:
    _switch(monkeypatch, False)
    request = "No captions, white text in the middle."
    assert _stamped(monkeypatch, request, "off") == {"caption": HER_TEXT_LOOK}


# ------------------------------------------- KRI-1982 / KRI-1967: colour words of things in footage
#
# Ways this can fail, written before the code.
# False colour or role:
#  F1 a thing's colour ("two red plaques") from a brief line, with "title" carried from above;
#  F2 the same in her own words with no "clip" in the sentence ("On the two red plaques, ...");
#  F3 Turkish ("kırmızı plaketli klip", "siyah arabanın olduğu klip"), German ("roten Tür");
#  F4 coordinated colours before one noun ("black and white photo", "red, white and blue flag");
#  F5 the typed header `[text/per_clip]` itself read as text words, or its line taking "title";
#  F6 a place filed under a title she refused (KRI-1967), whichever line says so first.
# Lost real ask:
#  L1 colour at the end of a phrase ("title in red", "make the title red", "kırmızı olsun");
#  L2 colour before a text word, with type words between ("white bold text", "beyaz yazı");
#  L3 colour before a preposition or adverb ("white in the middle", "yellow please");
#  L4 a follow-up naming no subject ("Make it yellow");
#  L5 a brief-only request, where the header is the only thing saying the line is about text;
#  L6 a title-scoped brief line ("[style/title] ... red") no longer reaching the title;
#  L7 a text colour beside a thing's colour in one message.

KRI1982_TITLE = "Bu ızgarayı özel yapan ne?"
KRI1982_WORDS = (
    f"Make a montage. Title at the top: “{KRI1982_TITLE}” in the first 2 seconds. On the clip with "
    "the Don Julio window, write “Buenos Aires”. On the clip with the two red plaques, write "
    "“Michelin 2024 ve 2025”. End with the text “Rezervasyonu unutma”."
)
KRI1967_WORDS = (
    "On the top left, write “Cristo Redentor” from 5s to 9s, and under it “Rio de Janeiro, "
    "Brasil”, also from 5s to 9s. No opening title and no closing text."
)


def _req(number: int, kind: str, scope: str, description: str, literal=None, **facts):
    return BriefRequirement(
        id=f"r{number}",
        kind=kind,
        scope=scope,
        description=description,
        literal=literal,
        facts=facts,
    )


def _kri1982_brief() -> CreativeBrief:
    return CreativeBrief(
        version=1,
        requirements=[
            _req(1, "style", "global", "Make a montage", edit_format="montage"),
            _req(2, "text", "title", "Title at the top in the first 2 seconds", KRI1982_TITLE),
            _req(9, "text", "per_clip", "On the clip with the Don Julio window", "Buenos Aires"),
            _req(
                10,
                "text",
                "per_clip",
                "On the clip with the two red plaques",
                "Michelin 2024 ve 2025",
            ),
            _req(11, "text", "global", "End with the text", "Rezervasyonu unutma"),
        ],
    )


def _kri1967_brief(*, refusal_first: bool = False) -> CreativeBrief:
    rows = [
        _req(
            5,
            "text",
            "global",
            "On the top left from 5s to 9s.",
            "Cristo Redentor",
            end_s=9,
            heading_level=1,
            position="top_left",
            stack_id="location",
            start_s=5,
        ),
        _req(7, "text", "title", "No opening title.", title="off"),
    ]
    return CreativeBrief(version=1, requirements=rows[::-1] if refusal_first else rows)


def test_kri1982_red_plaques_do_not_colour_her_title() -> None:
    brief = _kri1982_brief()
    request = bound_request(brief, full_creator_request=KRI1982_WORDS)
    assert "- [r10] [text/per_clip] On the clip with the two red plaques" in request
    strategy = {"opening_title": KRI1982_TITLE}
    assert explicit_text_rule(request) is None
    assert explicit_text_rule(bound_request(brief)) is None
    assert requested_style(strategy, request, brief=brief) == {}


@pytest.mark.parametrize("refusal_first", [False, True])
def test_kri1967_the_place_is_not_a_refused_titles(refusal_first) -> None:
    brief = _kri1967_brief(refusal_first=refusal_first)
    request = bound_request(brief, full_creator_request=KRI1967_WORDS)
    assert requested_style({}, request, brief=brief) == {"all_text": {"position": "top_left"}}


def test_kri1967_a_refused_title_said_first_takes_no_place() -> None:
    brief = _kri1967_brief(refusal_first=True)
    words = "No opening title. On the top left, write “Cristo Redentor”."
    request = bound_request(brief, full_creator_request=words)
    assert requested_style({}, request, brief=brief) == {"all_text": {"position": "top_left"}}


@pytest.mark.parametrize(
    "text",
    [
        "Title: Lunch. On the two red plaques, write “Michelin”.",
        "Make a title. Over the yellow tram, write “Lisbon”.",
        "Write “Lisbon” next to the red door.",
        "Start with the black and white photo, then write “Hi”.",
        "Show the red, white and blue flag and write “Vive”.",
        "On the red-brick wall write “Hi”.",
        "Başlık: Öğle yemeği. Kırmızı plaketli klipte “Michelin” yaz.",
        "Siyah arabanın olduğu klipte “Hızlı” yaz.",
        "Kırmızı ve beyaz çizgili tentede “Açık” yaz.",
    ],
)
def test_a_things_colour_is_never_a_text_colour(text) -> None:
    found = explicit_text_rule(text)
    assert found is None or "color" not in found[1], found


@pytest.mark.parametrize(
    ("text", "role", "color"),
    [
        ("title in red", "title", "#FF0000"),
        ("make the title red", "title", "#FF0000"),
        ("Make the title red like the plaques.", "title", "#FF0000"),
        ("başlık kırmızı olsun", "title", "#FF0000"),
        ("Bu yazıyı sarı yap", "all_text", "#FFFF00"),
        ("Captions in white. I'd like them in the middle", "caption", "#FFFFFF"),
        ("Make the title bold. The text should be white", "title", "#FFFFFF"),
        ("small white text, no captions", "all_text", "#FFFFFF"),
        ("white bold text", "all_text", "#FFFFFF"),
        ("white TikTok-style handwritten text", "all_text", "#FFFFFF"),
        ("beyaz yazı", "all_text", "#FFFFFF"),
        ("Yazılar beyaz renkte olsun", "all_text", "#FFFFFF"),
        ("Title: Lunch. Make it yellow", "title", "#FFFF00"),
        ("Yellow please, for the title", "title", "#FFFF00"),
        ("Title in white on the clip with the two red plaques", "title", "#FFFFFF"),
    ],
)
def test_a_real_colour_ask_still_works(text, role, color) -> None:
    found = explicit_text_rule(text)
    assert found is not None and (found[0], found[1].get("color")) == (role, color), found


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (_req(3, "style", "title", "Red"), ("title", {"color": "#FF0000"})),
        (_req(3, "style", "title", "Kırmızı olsun"), ("title", {"color": "#FF0000"})),
        (_req(3, "style", "global", "White, in the middle"), ("all_text", HER_TEXT_LOOK)),
        (
            _req(3, "text", "global", "In the middle", "Merhaba"),
            ("all_text", {"position": "middle"}),
        ),
    ],
)
def test_a_brief_only_request_reads_each_lines_typed_header(row, expected) -> None:
    brief = CreativeBrief(version=1, requirements=[row])
    assert explicit_text_rule(bound_request(brief)) == expected


@pytest.mark.parametrize(
    "row",
    [
        _req(3, "select", "global", "The one where the wall is red"),
        _req(3, "order", "global", "End where the sky turns yellow"),
        _req(3, "audio", "global", "Play it when the light is red"),
    ],
)
def test_a_line_that_is_not_about_text_does_not_inherit_the_title(row) -> None:
    brief = CreativeBrief(version=1, requirements=[_req(2, "text", "title", "Title", "Lunch"), row])
    assert explicit_text_rule(bound_request(brief)) is None


def test_a_things_colour_is_not_the_titles_last_colour() -> None:
    words = "Title: Lunch. Start on the green door."
    requested = requested_style({"opening_title": "Lunch", "text_color": "#00FF00"}, words)
    assert "title" not in requested, requested


# A clause that names the text is no evidence on its own, so these read as on main.
@pytest.mark.parametrize(
    "words",
    [
        "Put the title over the red car.",
        "Titel: Mittag. Den Titel \u00fcber der roten T\u00fcr zeigen.",
    ],
)
def test_a_colour_in_a_clause_that_names_the_title_still_counts(words) -> None:
    requested = requested_style({"opening_title": "Lunch", "text_color": "#FF0000"}, words)
    assert requested["title"]["color"] == "#FF0000", requested


# ------------------------------------ KRI-1982 follow-up: only positive evidence drops a colour
# The creator's colour wins unless her words show it is a thing's. Each row is what origin/main
# reads; an unknown word after a colour is no evidence.


@pytest.mark.parametrize(
    ("text", "role", "color"),
    [
        ("White opening title.", "title", "#FFFFFF"),
        ("White main title.", "title", "#FFFFFF"),
        ("White end title.", "title", "#FFFFFF"),
        ("White intro text.", "all_text", "#FFFFFF"),
        ("White overlay text.", "all_text", "#FFFFFF"),
        ("White drop shadow text.", "all_text", "#FFFFFF"),
        ("Add a white hook text at the start.", "all_text", "#FFFFFF"),
        ("White location labels please.", "label", "#FFFFFF"),
        ("White day labels.", "label", "#FFFFFF"),
        ("I want white lower-third labels.", "label", "#FFFFFF"),
        ("Put a white location label on each clip.", "label", "#FFFFFF"),
        ("Yellow karaoke captions.", "caption", "#FFFF00"),
        ("White minimalist captions.", "caption", "#FFFFFF"),
        ("White modern font for the captions.", "caption", "#FFFFFF"),
        ("Add yellow day captions.", "caption", "#FFFF00"),
        ("Make the title yellow here.", "title", "#FFFF00"),
        ("Make the title yellow everywhere.", "title", "#FFFF00"),
        ("Red headline at the top, title in the middle.", "title", "#FF0000"),
        ("Add text. I want a white version.", "all_text", "#FFFFFF"),
        ("Add text with a white design.", "all_text", "#FFFFFF"),
        ("Text for each place, a white lower third.", "all_text", "#FFFFFF"),
        ("Add text. End with a red CTA.", "all_text", "#FF0000"),
        ("Başlık kırmızı yaz", "title", "#FF0000"),
        ("Yazıyı beyaz renge çevir", "all_text", "#FFFFFF"),
        ("Yazılar sarı kullanılsın", "all_text", "#FFFF00"),
    ],
)
def test_an_unknown_word_after_a_colour_does_not_drop_the_ask(text, role, color) -> None:
    found = explicit_text_rule(text)
    assert found is not None and (found[0], found[1].get("color")) == (role, color), found


def test_two_turkish_colours_for_two_texts_are_both_still_heard() -> None:
    # Two colours are no one colour, as on main: neither is silently dropped.
    assert explicit_text_rule("yazılar beyaz, başlık kırmızı yazsın") is None


@pytest.mark.parametrize(
    ("words", "plan", "color"),
    [
        ("Make the title red.\nActually make the title yellow here.", "#FFFF00", "#FFFF00"),
        ("Make the title white.\nNow make the title red everywhere.", "#FF0000", "#FF0000"),
    ],
)
def test_the_last_title_colour_survives_the_word_after_it(words, plan, color) -> None:
    requested = requested_style({"opening_title": "Rome", "text_color": plan}, words)
    assert requested.get("title", {}).get("color") == color, requested
