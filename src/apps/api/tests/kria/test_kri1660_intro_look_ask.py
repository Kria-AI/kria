"""KRI-1660: the chat asks which intro look a Talking video opens with, before it is made.

Guards for the plan's failure list (written before the code), through the real
`planner._gate_unresolved_choices` (its DB reads stubbed) and the real fit:
1  an old build, the flag off, an unadmitted account or the kill switch sees the ask;
2  options shift between turns and invalidate her tap;
3  the title changes after she picked: a new question, and the old answer reads as none;
6  asked where the worker refuses the look (her own title-look ask, a logo above the title, a
   title she typed as a stack);
7  asked outside a phone Talking edit (montage, narrated, cloud);
8  re-asked, or holding approval;
11 a fit that throws blocks the turn;
plus none is recommended, "Just the title" is last, and a tap records what the stamp needs.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents._schemas.creator_agent import CreativeStrategy, ProposeStrategy
from app.config import settings
from app.kria import planner
from app.kria.brief import CreativeBrief
from app.kria.planner import PlannedKriaTurn
from app.kria.reply_language import reply_language_for
from app.pipeline import intro_look_fit as fit
from app.pipeline import intro_styles
from app.services.choice_questions import (
    CONFLICT_INTRO_LOOK,
    CONTENT_KEY,
    ChoiceCapability,
    intro_look_answer,
    open_conflicts,
    tag_event,
)
from app.services.client_protocol import INTRO_STYLES_PROTOCOL, LANDSCAPE_INTRO_PREVIEW_PROTOCOL

CREATOR = uuid.uuid4()
THREAD = uuid.uuid4()
EN = "the biggest design trend right now"
TR = "bu yılın en büyük tasarım trendi şu an"
SNAPSHOT = {
    "clip_assignments": [{"media_id": "take", "kind": "video", "duration_s": 12.0}],
    "clip_paths": ["users/u/creation-threads/t/analysis-proxy-take.mp4"],
}


@pytest.fixture
def looks_on(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "intro_scene_enabled": True,
        "intro_scene_user_ids": [str(CREATOR)],
        "title_look_enabled": True,
        "informative_text_designs_enabled": True,
        "phone_text_styling_enabled": True,
        "kria_choice_questions_enabled": True,
        "phone_subtitled_rendering_enabled": True,
        "subtitled_archetype_enabled": True,
        "phone_render_verified_features": [
            *settings.phone_render_verified_features,
            "textDesigns",
        ],
    }.items():
        monkeypatch.setattr(settings, key, value)


def _planned(protocol: int | None, **strategy: object) -> PlannedKriaTurn:
    base: dict = {
        "direction": "native",
        "edit_format": "subtitled",
        "audio_strategy": "original_audio",
        "pacing": "balanced",
        "rationale": "Her take with captions.",
        "opening_title": EN,
    }
    plan = planner.adapt_creator_action(
        ProposeStrategy(
            kind="propose_strategy",
            strategy=CreativeStrategy(**{**base, **strategy}),
            summary="A talking video.",
        ),
    )
    return PlannedKriaTurn(
        plan=plan, manifest_hash="a" * 64, context_hash="b" * 64, client_protocol=protocol
    )


def _said(text: str) -> tuple[str, dict]:
    return tag_event("user", {}, "user_message", text)


_REQUEST = "Make a talking video from my take"


async def _gate(
    monkeypatch: pytest.MonkeyPatch,
    *,
    protocol: int | None = INTRO_STYLES_PROTOCOL,
    events: tuple = (),
    snapshot: dict | None = None,
    language: str | None = None,
    **strategy: object,
) -> PlannedKriaTurn:
    monkeypatch.setattr(
        planner, "load_latest_brief", AsyncMock(return_value=CreativeBrief(version=1))
    )
    monkeypatch.setattr(type(settings), "creative_brief_for", lambda _s, _i: True)
    monkeypatch.setattr(type(settings), "brief_binding_for", lambda _s, _i: True)
    monkeypatch.setattr(type(settings), "phone_rendering_for", lambda _s, _i: True)
    history = list(events) or [_said(_REQUEST)]
    monkeypatch.setattr(planner, "_load_thread_events", AsyncMock(return_value=history))
    written = [p.get(CONTENT_KEY) for role, p in history if role == "user" and p.get(CONTENT_KEY)]
    monkeypatch.setattr(
        planner, "_load_raw_creator_request", AsyncMock(return_value="\n".join(written))
    )
    planned = replace(_planned(protocol, **strategy), media_snapshot=snapshot or SNAPSHOT)
    with reply_language_for(language):
        return await planner._gate_unresolved_choices(
            SimpleNamespace(), planned, thread_id=THREAD, creator_id=CREATOR
        )


def _question(result: PlannedKriaTurn) -> dict:
    assert result.plan.turn_value == "question", result.plan.response
    question = result.plan.choice_question
    assert question and question["kind"] == CONFLICT_INTRO_LOOK, question
    return question


def _no_look_question(result: PlannedKriaTurn) -> None:
    question = result.plan.choice_question or {}
    assert question.get("kind") != CONFLICT_INTRO_LOOK, question


def _tapped(question: dict, key: str) -> tuple[str, dict]:
    """Her tap as the app sends it: the option key, and its label as her message."""
    label = next(o["label"] for o in question["options"] if o["key"] == key)
    return tag_event(
        "user",
        {"choice_selection": {"question_id": question["question_id"], "option_key": key}},
        "user_message",
        label,
    )


def _strategy(result: PlannedKriaTurn) -> dict:
    assert result.plan.mode == "act", result.plan.response
    return result.plan.intents[0].arguments["strategy"]


def _asked(question: dict) -> tuple[str, dict]:
    return ("assistant", {"choice_question": question, CONTENT_KEY: "Which look?"})


# -- the ask -----------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(("title", "language"), [(EN, None), (TR, "tr")], ids=["en", "tr"])
async def test_a_talking_draft_is_asked_with_plain_last_and_none_recommended(
    monkeypatch, looks_on, title, language
):
    question = _question(await _gate(monkeypatch, opening_title=title, language=language))
    keys = [option["key"] for option in question["options"]]
    assert 2 <= len(keys) - 1 <= fit.MAX_LOOKS and keys[-1] == fit.PLAIN
    assert len(set(keys)) == len(keys)
    assert not any(option["recommended"] for option in question["options"])
    assert question["allow_free_text"] is False, "the looks are the whole choice"
    plain = question["options"][-1]["label"]
    assert plain == ("Sadece başlık" if language == "tr" else "Just the title")


def _layer_text(preview: dict) -> str:
    return " ".join(run["text"] for layer in preview["text_layers"] for run in layer["runs"])


@pytest.mark.asyncio
@pytest.mark.parametrize(("title", "language"), [(EN, None), (TR, "tr")], ids=["en", "tr"])
async def test_every_tile_draws_her_title_over_her_speaker_take(
    monkeypatch, looks_on, title, language
):
    snapshot = {
        "clip_assignments": [
            {"media_id": "broll", "kind": "video", "duration_s": 6.0},
            {
                "media_id": "take",
                "kind": "video",
                "duration_s": 12.0,
                "analysis": {"understanding": {"people": {"speaks_to_camera": True}}},
            },
        ],
        "clip_paths": ["users/u/analysis-proxy-broll.mp4", "users/u/analysis-proxy-take.mp4"],
    }
    question = _question(
        await _gate(monkeypatch, opening_title=title, language=language, snapshot=snapshot)
    )
    assert question["version"] == 2
    seed = fit.look_seed(THREAD, CREATOR, title)
    looks = {look.key: look for look in fit.fitted_intro_looks(title, seed, language)}

    def capitals(word: str) -> str:
        return word.replace("i", "İ").upper() if language == "tr" else word.upper()

    for option in question["options"]:
        preview = option["preview"]
        assert preview["media_id"] == "take" and preview["media_kind"] == "video"
        assert 0 < preview["at_s"] <= 6.0
        drawn = _layer_text(preview).split()
        assert len(drawn) == len(title.split())
        for shown, word in zip(drawn, title.split(), strict=True):
            assert shown in (word, capitals(word)), (option["key"], shown, word)
        fonts = {run["font_asset_id"] for layer in preview["text_layers"] for run in layer["runs"]}
        assert fonts <= set(preview["fonts"])
        if option["key"] != fit.PLAIN:
            from app.pipeline.canvas import PORTRAIT
            from app.pipeline.intro_styles import preview_layers

            assert (preview["time_s"], preview["text_layers"]) == preview_layers(
                looks[option["key"]].rows, canvas=PORTRAIT
            )[:2]


@pytest.mark.asyncio
async def test_an_older_build_gets_text_cards(monkeypatch, looks_on):
    monkeypatch.setattr(settings, "intro_look_ask_min_client_protocol", INTRO_STYLES_PROTOCOL - 1)
    question = _question(await _gate(monkeypatch, protocol=INTRO_STYLES_PROTOCOL - 1))
    assert question["version"] == 1
    assert not any("preview" in option for option in question["options"])


@pytest.mark.asyncio
async def test_previews_past_the_cap_go_out_as_text_cards(monkeypatch, looks_on):
    from app.kria import text_design_ask

    monkeypatch.setattr(text_design_ask, "MAX_PREVIEWS_BYTES", 1024)
    capped = _question(await _gate(monkeypatch))
    assert capped["version"] == 1 and capped["options"][-1]["key"] == fit.PLAIN


@pytest.mark.asyncio
async def test_a_preview_that_fails_keeps_every_option_as_text(monkeypatch, looks_on):
    from app.kria import intro_look_ask

    def broken(*_args, **_kwargs):
        raise RuntimeError("no plain title")

    monkeypatch.setattr(intro_look_ask, "_plain_rows", broken)
    question = _question(await _gate(monkeypatch))
    assert question["version"] == 1
    assert not any("preview" in option for option in question["options"])


@pytest.mark.asyncio
async def test_two_turns_offer_the_same_looks(monkeypatch, looks_on):
    first = _question(await _gate(monkeypatch))
    fit._fitted.cache_clear()
    second = _question(await _gate(monkeypatch, events=(_said(_REQUEST), _said("hello"))))
    assert first["input_digest"] == second["input_digest"]
    assert [o["key"] for o in first["options"]] == [o["key"] for o in second["options"]]


# -- the answer --------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_tapped_look_records_what_the_stamp_needs(monkeypatch, looks_on):
    question = _question(await _gate(monkeypatch))
    key = question["options"][1]["key"]
    events = (_said(_REQUEST), _asked(question), _tapped(question, key))
    strategy = _strategy(await _gate(monkeypatch, events=events))
    seed = fit.look_seed(THREAD, CREATOR, EN)
    option, detail = intro_look_answer(strategy, title=EN, seed=seed)
    assert option == key
    look = next(look for look in fit.fitted_intro_looks(EN, seed, None) if look.key == key)
    pin = detail.pop(fit.TREATMENT_PINNED)
    assert json.loads(pin) == {"canvas": "portrait", "language": None}
    assert detail == look.detail()
    assert fit.creator_stamp(EN, seed, option, detail) is not None


@pytest.mark.asyncio
async def test_just_the_title_records_plain(monkeypatch, looks_on):
    question = _question(await _gate(monkeypatch))
    events = (_said(_REQUEST), _asked(question), _tapped(question, fit.PLAIN))
    strategy = _strategy(await _gate(monkeypatch, events=events))
    option, detail = intro_look_answer(strategy, title=EN, seed=fit.look_seed(THREAD, CREATOR, EN))
    assert option == fit.PLAIN and set(detail) == {fit.TREATMENT_PINNED}
    assert fit.read_pin(detail)["row"]["font_family"], "the tile's own style, to be drawn again"


@pytest.mark.asyncio
@pytest.mark.parametrize("option", [0, -1], ids=["look", "just_the_title"])
async def test_a_card_without_tiles_pins_nothing(monkeypatch, looks_on, option):
    """No tile was shown, so there is no picture to hold the video to: today's answer."""
    question = _question(await _gate(monkeypatch))
    question = {k: v for k, v in question.items() if k != "treatment_pins"}
    key = question["options"][option]["key"]
    events = (_said(_REQUEST), _asked(question), _tapped(question, key))
    strategy = _strategy(await _gate(monkeypatch, events=events))
    _key, detail = intro_look_answer(strategy, title=EN, seed=fit.look_seed(THREAD, CREATOR, EN))
    assert _key == key and fit.TREATMENT_PINNED not in detail


@pytest.mark.asyncio
async def test_a_new_title_after_the_tap_asks_again_and_the_old_answer_is_none(
    monkeypatch, looks_on
):
    question = _question(await _gate(monkeypatch))
    events = (_said(_REQUEST), _asked(question), _tapped(question, question["options"][0]["key"]))
    answered = _strategy(await _gate(monkeypatch, events=events))
    renamed = "my morning routine in five steps"
    again = _question(await _gate(monkeypatch, events=events, opening_title=renamed))
    assert again["input_digest"] != question["input_digest"]
    moved = {**answered, "opening_title": renamed}
    assert (
        intro_look_answer(moved, title=renamed, seed=fit.look_seed(THREAD, CREATOR, renamed))
        is None
    )


@pytest.mark.asyncio
async def test_unanswered_it_is_asked_once_and_never_holds_approval(monkeypatch, looks_on):
    question = _question(await _gate(monkeypatch))
    events = (_said(_REQUEST), _asked(question), _said("just make it"))
    strategy = _strategy(await _gate(monkeypatch, events=events))
    assert intro_look_answer(strategy, title=EN, seed=fit.look_seed(THREAD, CREATOR, EN)) is None
    capability = ChoiceCapability(
        creator_id=CREATOR, client_protocol=INTRO_STYLES_PROTOCOL, thread_id=THREAD
    )
    assert not [
        c
        for c in open_conflicts(strategy, CreativeBrief(version=1), SNAPSHOT, capability)
        if c.kind == CONFLICT_INTRO_LOOK
    ]


# -- where it is not asked ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "close",
    ["flag_off", "unadmitted", "kill_switch", "title_look_off", "designs_off"],
)
async def test_not_asked_with_a_gate_closed(monkeypatch, looks_on, close):
    changes = {
        "flag_off": ("intro_scene_enabled", False),
        "unadmitted": ("intro_scene_user_ids", [str(uuid.uuid4())]),
        "kill_switch": ("intro_look_ask_min_client_protocol", 999),
        "title_look_off": ("title_look_enabled", False),
        "designs_off": ("informative_text_designs_enabled", False),
    }
    monkeypatch.setattr(settings, *changes[close])
    _no_look_question(await _gate(monkeypatch))


@pytest.mark.asyncio
async def test_not_asked_from_a_build_before_intro_looks(monkeypatch, looks_on):
    _no_look_question(await _gate(monkeypatch, protocol=INTRO_STYLES_PROTOCOL - 1))
    _no_look_question(await _gate(monkeypatch, protocol=None))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "strategy",
    [
        {"edit_format": "montage", "audio_strategy": "voiceover"},
        {"opening_title": None},
        {"opening_title": "best / coffee / in town"},
        {"opening_title": "routine"},
    ],
    ids=["voiceover_montage", "no_title", "typed_stack", "one_word"],
)
async def test_not_asked_without_a_plain_phone_opening_title(monkeypatch, looks_on, strategy):
    """KRI-1660 all products: narrated and montage are asked too
    (`test_kri1660_intro_look_routes_e2e_postgres`); a voiceover montage has no title look."""
    _no_look_question(await _gate(monkeypatch, **strategy))


@pytest.mark.asyncio
async def test_not_asked_for_a_cloud_render(monkeypatch, looks_on):
    cloud = {**SNAPSHOT, "clip_paths": ["users/u/creation-threads/t/take.mp4"]}
    _no_look_question(await _gate(monkeypatch, snapshot=cloud))


@pytest.mark.asyncio
async def test_not_asked_when_she_asked_for_the_title_look_herself(monkeypatch, looks_on):
    events = (_said("Make a talking video from my take, make the title red"),)
    _no_look_question(await _gate(monkeypatch, events=events))


@pytest.mark.asyncio
async def test_not_asked_with_a_logo_above_the_title(monkeypatch, looks_on):
    beat = {"anchor": "title", "kind": "logo", "media_id": "logo", "phrase": "title"}
    strategy = _planned(INTRO_STYLES_PROTOCOL).plan.intents[0].arguments["strategy"]
    capability = ChoiceCapability(
        creator_id=CREATOR, client_protocol=INTRO_STYLES_PROTOCOL, thread_id=THREAD
    )
    from app.services.choice_questions import collect_conflicts

    monkeypatch.setattr(type(settings), "phone_rendering_for", lambda _s, _i: True)
    asked = [c.kind for c in collect_conflicts(strategy, None, SNAPSHOT, capability)]
    assert CONFLICT_INTRO_LOOK in asked
    with_logo = {**strategy, "reaction_beats": [beat]}
    asked = [c.kind for c in collect_conflicts(with_logo, None, SNAPSHOT, capability)]
    assert CONFLICT_INTRO_LOOK not in asked


@pytest.mark.asyncio
async def test_a_fit_that_throws_asks_nothing_and_the_turn_goes_on(monkeypatch, looks_on):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no skia")

    monkeypatch.setattr(intro_styles, "fit_looks", broken)
    fit._fitted.cache_clear()
    result = await _gate(monkeypatch, opening_title="a title nobody fitted yet")
    fit._fitted.cache_clear()
    _no_look_question(result)
    assert result.plan.mode == "act"


# -- KRI-1912: the model hears what a tap is ---------------------------------------------------


def test_only_a_tap_on_the_look_card_is_told_to_the_model(looks_on):
    """The tap reaches the model as the bare label ("Serif + script"), which it read as a font
    ask: the draft said the title would use one font instead of the pair she had picked."""
    from app.agents.main_creator import MainCreatorAgent, MainCreatorInput
    from app.services.choice_questions import picks_intro_look
    from tests.kria.test_de1_narrated_holds import _de1_visuals_manifest

    question = {
        "question_id": "q-1",
        "kind": CONFLICT_INTRO_LOOK,
        "options": [
            {"key": "script_serif", "label": "Serif + script"},
            {"key": fit.PLAIN, "label": "x"},
        ],
    }
    tap = _tapped(question, "script_serif")
    assert picks_intro_look([_said(_REQUEST), _asked(question), tap])
    assert not picks_intro_look([_said(_REQUEST), _asked(question), _said("Serif + script")])
    other = {**question, "kind": "story_context"}
    assert not picks_intro_look([_said(_REQUEST), _asked(other), tap])

    agent = MainCreatorAgent(model_client=None)
    plain = MainCreatorInput(
        user_message="Serif + script", capability_manifest=_de1_visuals_manifest()
    )
    assert "picked_intro_look" not in plain.model_dump()
    told = agent.render_prompt(plain.model_copy(update={"picked_intro_look": True}))
    assert told.startswith(agent.render_prompt(plain).rstrip("\n"))
    assert "PICKED TITLE LOOK" in told and "not a font request" in told


# -- the iOS UI fixture is what the server sends -----------------------------------------------

_IOS_FIXTURES = Path(__file__).resolve().parents[3] / "ios/Tests/Fixtures"
_IOS_FIXTURE = _IOS_FIXTURES / "KRI1660IntroLook.json"
# KRI-1660 all products: the same card for a montage, whose tiles sit over her first clip.
_IOS_MONTAGE_FIXTURE = _IOS_FIXTURES / "KRI1660IntroLookMontage.json"
_IOS_LANDSCAPE_FIXTURE = _IOS_FIXTURES / "KRI1660IntroLookLandscapeMontage.json"
_MONTAGE = {"edit_format": "montage", "audio_strategy": "licensed_music"}


def _ios_fixture(monkeypatch: pytest.MonkeyPatch, *, landscape=False, **draft: object) -> dict:
    """What `IntroLookAskUITests` serves through `DesignPickerUITestFixture`, all from the server's
    own code: the intro-look question as the collector and previews build it for the app's
    fixture project (one fixture clip on the phone, an English chat, ``draft`` over the Talking
    draft), its plain text, and each option's title rows."""
    from app.kria.intro_look_ask import _plain_rows, with_intro_previews
    from app.services.choice_questions import (
        build_choice_question,
        choice_question_text,
        collect_conflicts,
        intro_look_offer,
    )

    monkeypatch.setattr(type(settings), "phone_rendering_for", lambda _s, _i: True)
    snapshot = {
        "clip_assignments": [{"media_id": "fixture-clip", "kind": "video", "duration_s": 8.0}],
        "clip_paths": ["users/u/analysis-proxy-fixture-clip.mp4"],
    }
    if landscape:
        snapshot["clip_assignments"][0]["upload_contract"] = {
            "proxy": {"original": {"width": 1920, "height": 1080}}
        }
    capability = ChoiceCapability(
        creator_id="fixture-creator",
        client_protocol=LANDSCAPE_INTRO_PREVIEW_PROTOCOL if landscape else INTRO_STYLES_PROTOCOL,
        creator_request=_REQUEST,
        thread_id="fixture-thread",
    )
    strategy = _planned(INTRO_STYLES_PROTOCOL, **draft).plan.intents[0].arguments["strategy"]
    monkeypatch.setattr(settings, "intro_scene_user_ids", ["fixture-creator"])
    with reply_language_for("en"):
        [choice] = [
            c
            for c in collect_conflicts(strategy, None, snapshot, capability)
            if c.kind == CONFLICT_INTRO_LOOK
        ]
        candidate = choice.candidate()
        question = with_intro_previews(
            build_choice_question(candidate, question_id="intro-look-q-fixture"),
            strategy=strategy,
            media_snapshot=snapshot,
            capability=capability,
        )
        text = choice_question_text(candidate)
        offer = intro_look_offer(strategy, snapshot, capability)
    rows = {look.key: list(look.rows) for look in offer.looks}
    rows[fit.PLAIN] = _plain_rows(offer, strategy)
    return {"question": question, "text": text, "editor_rows": rows}


_ROW_LOOK = (
    "id",
    "text",
    "font_family",
    "color",
    "stroke_width",
    "stroke_color",
    "shadow_enabled",
)


def _shape(fixture: dict) -> dict:
    """What the app reads, without the floats Skia lays out differently on macOS and Linux. The
    ink, the outline and the shadow are not laid out, so they are held (KRI-1912)."""
    question = fixture["question"]
    return {
        "text": fixture["text"],
        "kind": question["kind"],
        "allow_free_text": question["allow_free_text"],
        "version": question["version"],
        "question_id": question["question_id"],
        "options": [
            {
                "key": option["key"],
                "label": option["label"],
                "recommended": option["recommended"],
                "media_id": option["preview"]["media_id"],
                "orientation": option["preview"].get("output_orientation", "portrait"),
                "fonts": sorted(option["preview"]["fonts"].values()),
                "layers": [
                    {
                        "text": " ".join(run["text"] for run in layer["runs"]),
                        "runs": [
                            {
                                "fill": run["fill"],
                                "stroke": run.get("stroke"),
                                "stroke_width": run["stroke_width"],
                                "shadow": run.get("blur_layers"),
                            }
                            for run in layer["runs"]
                        ],
                    }
                    for layer in option["preview"]["text_layers"]
                ],
            }
            for option in question["options"]
        ],
        "editor_rows": {
            key: [{k: row.get(k) for k in _ROW_LOOK} for row in rows]
            for key, rows in fixture["editor_rows"].items()
        },
    }


@pytest.mark.parametrize(
    ("path", "draft"),
    [
        (_IOS_FIXTURE, {}),
        (_IOS_MONTAGE_FIXTURE, _MONTAGE),
        (_IOS_LANDSCAPE_FIXTURE, {**_MONTAGE, "landscape": True}),
    ],
    ids=["talking", "montage", "landscape-montage"],
)
def test_the_ios_ui_fixture_is_what_the_server_sends(monkeypatch, looks_on, path, draft):
    fresh = _ios_fixture(monkeypatch, **draft)
    keys = [option["key"] for option in fresh["question"]["options"]]
    assert fresh["question"]["version"] == 2 and keys[-1] == fit.PLAIN
    if path.exists() and not _regenerate():
        stored = json.loads(path.read_text())
        assert _shape(stored) == _shape(fresh), (
            "regenerate: KRI1660_REGENERATE=1 pytest tests/kria/test_kri1660_intro_look_ask.py"
        )
        return
    path.write_text(json.dumps(fresh, indent=1, ensure_ascii=False) + "\n")
    if not _regenerate():
        pytest.fail(f"wrote {path}; commit it")


def _regenerate() -> bool:
    return os.environ.get("KRI1660_REGENERATE") == "1"


@pytest.mark.asyncio
async def test_landscape_montage_old_build_gets_the_same_choices_without_wrong_shape_stills(
    monkeypatch, looks_on
):
    snapshot = {
        "clip_assignments": [
            {
                "media_id": "fixture-clip",
                "kind": "video",
                "duration_s": 8.0,
                "upload_contract": {"proxy": {"original": {"width": 1920, "height": 1080}}},
            }
        ],
        "clip_paths": ["users/u/analysis-proxy-fixture-clip.mp4"],
    }
    old = _question(await _gate(monkeypatch, protocol=64, snapshot=snapshot, **_MONTAGE))
    new = _question(
        await _gate(
            monkeypatch, protocol=LANDSCAPE_INTRO_PREVIEW_PROTOCOL, snapshot=snapshot, **_MONTAGE
        )
    )
    assert old["version"] == 1 and new["version"] == 2
    assert [option["key"] for option in old["options"]] == [
        option["key"] for option in new["options"]
    ]
    assert all("preview" not in option for option in old["options"])
    assert all(option["preview"]["output_orientation"] == "landscape" for option in new["options"])
    assert new["options"][-1]["key"] == fit.PLAIN
    assert "treatment_pins" not in old and set(new["treatment_pins"]) == {
        option["key"] for option in new["options"]
    }
    # KRI-1912: the render adds no outline to a picked look, so its tile shows none.
    assert all(
        run["stroke_width"] == 0
        for option in new["options"]
        for layer in option["preview"]["text_layers"]
        for run in layer["runs"]
    )


@pytest.mark.asyncio
async def test_intro_look_tap_does_not_create_a_second_title_requirement(monkeypatch, looks_on):
    from app.kria.brief import BriefRequirement, BriefUpdate, apply_updates
    from app.kria.brief_checks import build_receipts, plan_facts_from_strategy
    from app.services.choice_questions import answers_intro_look_card

    brief = CreativeBrief(
        version=1,
        requirements=[
            BriefRequirement(id="r1", kind="text", scope="title", literal=EN, description="title")
        ],
    )
    echo = BriefUpdate(kind="text", scope="title", description="Style the approved opening title")
    question = _question(await _gate(monkeypatch))
    for option in question["options"]:
        events = (_said(_REQUEST), _asked(question), _tapped(question, option["key"]))
        strategy = _strategy(await _gate(monkeypatch, events=events))
        facts = plan_facts_from_strategy(strategy)
        unfiltered = apply_updates(brief, (echo,), source_turn_id="look")
        unfiltered_receipts = build_receipts(unfiltered.live(), facts, include_unchecked=True)
        assert [receipt.status for receipt in unfiltered_receipts] == ["met", "partial"]
        assert "where this draft's title came from" in unfiltered_receipts[1].full_reason

        assert answers_intro_look_card(events)
        updates = ()
        effective = apply_updates(brief, updates, source_turn_id="look")
        receipts = build_receipts(effective.live(), facts)
        wrong = plan_facts_from_strategy({**strategy, "opening_title": "Unapproved wording"})
        missing = plan_facts_from_strategy({**strategy, "opening_title": None})
        assert build_receipts(effective.live(), wrong)[0].status != "met"
        assert build_receipts(effective.live(), missing)[0].status != "met"
        assert len(effective.live()) == 1
        assert effective.live()[0].literal == EN
        assert [receipt.status for receipt in receipts] == ["met"]

        assert not answers_intro_look_card((*events, _said("Change the title")))
        superseding = {**question, "question_id": "new-question"}
        stale = (_asked(question), _asked(superseding), _tapped(question, option["key"]))
        assert not answers_intro_look_card(stale)


@pytest.mark.parametrize(
    ("edit_format", "spoken", "chat", "expected"),
    [
        ("subtitled", "tr", "en", "tr"),
        ("subtitled", "en", "tr", None),
        ("subtitled", None, "tr", "tr"),
        # The montage's render reads no language (`_guided_creator_look`), so nor does its tile.
        ("montage", "tr", "tr", None),
    ],
)
async def test_kri1911_the_tile_capitalises_in_the_videos_language(
    monkeypatch, looks_on, edit_format, spoken, chat, expected
):
    """A caps face sets a dotted İ by the title's language. The tile read the chat's; the render
    reads the speech, so the two could spell the same title differently."""
    from app.services.choice_questions import ChoiceCapability, intro_look_offer

    monkeypatch.setattr(type(settings), "phone_rendering_for", lambda _s, _i: True)
    speech = {"has_speech": True, "transcript": "…", "language": spoken}
    take = {
        "media_id": "take-1",
        "kind": "video",
        "analysis": {"understanding": {"speech": speech if spoken else {"has_speech": False}}},
    }
    snapshot = {"clip_paths": ["users/u/analysis-proxy-take-1.mp4"], "clip_assignments": [take]}
    draft = _planned(
        INTRO_STYLES_PROTOCOL, opening_title="Yeni trendi dene", edit_format=edit_format
    )
    capability = ChoiceCapability(
        creator_id=CREATOR,
        client_protocol=INTRO_STYLES_PROTOCOL,
        creator_request=_REQUEST,
        thread_id="fixture-thread",
    )
    with reply_language_for(chat):
        offer = intro_look_offer(draft.plan.intents[0].arguments["strategy"], snapshot, capability)
    assert offer is not None and offer.language == expected
