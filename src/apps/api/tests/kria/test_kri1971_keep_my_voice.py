"""KRI-1971: "Keep my voice" on a Talking video was answered "Couldn't do".

Phone test 2026-12-30: one 20.4 s clip, the creator speaking, "Keep my voice and the full length,
don't cut anything." The held first draft said "Couldn't do: Keep my voice", and the finished
video holds the voice. Nothing taught the brief writer how to file the ask, and
`_talking_honest_receipt` answers every `audio` row it does not know with the format's "can't". The
"keep the original camera sound" fact (`source_unchanged`) ended there too.

The saved brief of that run was not available, so which of the two rows it held is not known; both
are covered. The finished half runs the real phone Talking worker and judges the recipe it pinned.

Failure modes written before the fix (each has a test below):
 1. the typed ask is refused on the draft or on the finished video (EN, TR, DE);
 2. "keep the original sound" is refused on a Talking draft or finished video;
 3. a take the finished recipe plays muted is called kept;
 4. a clip known to have no sound track is called kept;
 5. a song under the voice makes "keep my voice" fail, or makes "keep the original sound" pass;
 6. a finished video whose recipe is not known claims something, or says "can't";
 7. a sound ask a Talking video really can't do ("louder voice") stops being refused;
 8. a montage's answer changes;
 9. the switch off changes today's answers or prompts;
10. the fact is taught where it is not read (a montage), or not taught on a Talking edit.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from app.agents.main_creator import VOICE_KEPT_BRIEF_SENTENCE, brief_prompt_section
from app.config import settings
from app.kria.brief import BriefRequirement
from app.kria.brief_checks import build_receipts, plan_facts_from_phone_variant
from app.kria.reply_language import reply_language_for
from app.services import creator_capabilities as capabilities
from app.services.device_render import device_status
from app.tasks import generative_build as gb
from app.tasks import kria_runtime
from tests._prod_profile import apply_prod_profile
from tests.tasks.test_phone_subtitled_narrated_dispatch import _setup_subtitled

TAKE = "analysis-proxy-ios-19710001-DDF4-4334-8AE5-2CB94F898726.mp4"
CANT = "A Talking video can't do this, so it stays as filmed"
KEPT = {"audio_intent": "voice_kept"}
ORIGINAL = {"audio_intent": "source_unchanged"}


def _r(description="Keep my voice.", facts=None):
    return BriefRequirement(
        id="r2", kind="audio", scope="global", description=description, facts=facts or {}
    )


def _manifest(*, edit_format="subtitled", has_audio=None):
    media = {"media_id": TAKE, "kind": "video", "duration_s": 20.4}
    if has_audio is not None:
        media["has_audio"] = has_audio
    return capabilities.resolve_creator_manifest(
        item_id="f0fcb94e-7556-44db-8b0f-d7dff0c0588e",
        edit_format=edit_format,
        media=[media],
        phone_source_media_ids=[TAKE],
        phone_rendering_allowed=True,
    )


def _draft(req, *, language="en", audio="original_audio", edit_format="subtitled", **manifest):
    from app.kria.brief_checks import plan_facts_from_strategy

    strategy = {
        "edit_format": edit_format,
        "audio_strategy": audio,
        "render_program": "native",
        "selected_media_ids": [TAKE],
    }
    facts = plan_facts_from_strategy(
        strategy, manifest=_manifest(edit_format=edit_format, **manifest)
    )
    facts = dataclasses.replace(facts, phone_talking=edit_format == "subtitled")
    with reply_language_for(language):
        (receipt,) = build_receipts([req], facts, include_unchecked=True)
    return receipt


@pytest.fixture
def rendered(monkeypatch):
    """The real phone Talking worker's finished job: (job, variant, its pinned recipe)."""
    words = [
        SimpleNamespace(text=w, start_s=0.3 * i, end_s=0.3 * i + 0.25, confidence=0.9)
        for i, w in enumerate("this is how they built it by hand".split())
    ]
    job, *_ = _setup_subtitled(monkeypatch, transcript_words=words)
    gb._run_generative_job(str(job.id))
    variant = job.assembly_plan["variants"][0]
    return job, variant, device_status(job, "subtitled").request.recipe


def _judge(monkeypatch, rendered, req, *, recipe=None, language="en"):
    job, variant, pinned = rendered
    facts = plan_facts_from_phone_variant(variant)
    if recipe is not None:
        real = device_status(job, "subtitled")
        monkeypatch.setattr(
            "app.services.device_render.device_status",
            lambda *_a, **_k: real.model_copy(
                update={"request": real.request.model_copy(update={"recipe": recipe})}
            ),
        )
    facts = kria_runtime._with_recipe_music(job, variant, facts)
    with reply_language_for(language):
        (receipt,) = build_receipts([req], facts, include_unchecked=True)
    return receipt


def _with_take_volume(recipe, volume):
    tracks = [
        t.model_copy(update={"clips": [c.model_copy(update={"volume": volume}) for c in t.clips]})
        if t.id == "subtitled"
        else t
        for t in recipe.tracks
    ]
    return recipe.model_copy(update={"tracks": tracks})


def _with_song(recipe):
    take = next(t for t in recipe.tracks if t.id == "subtitled")
    song = take.model_copy(
        update={
            "id": "music-bed",
            "kind": "audio",
            "role": "music",
            "clips": [c.model_copy(update={"id": "song", "volume": 0.4}) for c in take.clips[:1]],
        }
    )
    return recipe.model_copy(update={"tracks": [*recipe.tracks, song]})


@pytest.mark.parametrize("facts", [KEPT, ORIGINAL], ids=["voice", "original-sound"])
@pytest.mark.parametrize("language", ["en", "tr", "de"])
def test_it_is_done_on_the_draft(monkeypatch, facts, language):
    apply_prod_profile(monkeypatch)
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    receipt = _draft(_r(facts=facts), language=language)
    assert (receipt.status, receipt.verification) == ("met", "checked"), receipt


@pytest.mark.parametrize("facts", [KEPT, ORIGINAL], ids=["voice", "original-sound"])
@pytest.mark.parametrize("language", ["en", "tr", "de"])
def test_it_is_done_on_the_finished_video(monkeypatch, rendered, facts, language):
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True)
    receipt = _judge(monkeypatch, rendered, _r(facts=facts), language=language)
    assert (receipt.status, receipt.verification) == ("met", "checked"), receipt


@pytest.mark.parametrize("facts", [KEPT, ORIGINAL], ids=["voice", "original-sound"])
def test_a_muted_take_is_never_called_kept(monkeypatch, rendered, facts):
    receipt = _judge(
        monkeypatch, rendered, _r(facts=facts), recipe=_with_take_volume(rendered[2], 0)
    )
    assert receipt.status != "met" and receipt.verification == "checked"
    assert receipt.reason == "The clips' own sound is off in this video"


def test_a_clip_with_no_sound_track_is_never_called_kept(monkeypatch):
    apply_prod_profile(monkeypatch)
    assert _draft(_r(facts=KEPT), has_audio=True).status == "met"
    assert _draft(_r(facts=KEPT), has_audio=False).status != "met"


def test_a_song_leaves_the_voice_kept_but_not_the_original_sound_alone(monkeypatch, rendered):
    recipe = _with_song(rendered[2])
    voice = _judge(monkeypatch, rendered, _r(facts=KEPT), recipe=recipe)
    assert voice.status == "met"
    original = _judge(monkeypatch, rendered, _r(facts=ORIGINAL), recipe=recipe)
    assert original.status == "partial"
    assert original.reason == "The clips' own sound plays, but other sound plays over it"


@pytest.mark.parametrize("facts", [KEPT, ORIGINAL], ids=["voice", "original-sound"])
def test_an_unknown_recipe_claims_nothing(rendered, facts):
    (receipt,) = build_receipts(
        [_r(facts=facts)], plan_facts_from_phone_variant(rendered[1]), include_unchecked=True
    )
    assert receipt.verification == "unchecked" and receipt.reason != CANT


@pytest.mark.parametrize("facts", [{}, {"louder_voice": True}])
def test_a_sound_ask_talking_cannot_do_is_still_refused(monkeypatch, rendered, facts):
    apply_prod_profile(monkeypatch)
    ask = _r("Louder voice.", facts)
    assert _draft(ask).reason == CANT
    assert _judge(monkeypatch, rendered, ask).reason == CANT


def test_a_montage_is_not_judged_by_this(monkeypatch):
    apply_prod_profile(monkeypatch)
    for facts in (KEPT, ORIGINAL):
        on = _draft(_r(facts=facts), edit_format="montage", audio="licensed_music")
        monkeypatch.setattr(settings, "voice_kept_ask_enabled", False)
        off = _draft(_r(facts=facts), edit_format="montage", audio="licensed_music")
        monkeypatch.setattr(settings, "voice_kept_ask_enabled", True)
        assert on == off and on.status != "met"


def test_the_switch_off_keeps_todays_refusal(monkeypatch, rendered):
    apply_prod_profile(monkeypatch)
    monkeypatch.setattr(settings, "voice_kept_ask_enabled", False)
    for facts in (KEPT, ORIGINAL):
        assert _draft(_r(facts=facts)).reason == CANT
        assert _judge(monkeypatch, rendered, _r(facts=facts)).reason == CANT


def test_the_fact_is_taught_on_talking_edits_only(monkeypatch):
    from app.agents.main_creator import voice_kept_taught

    apply_prod_profile(monkeypatch)
    assert voice_kept_taught(_manifest())
    assert not voice_kept_taught(_manifest(edit_format="montage"))
    assert brief_prompt_section(voice_kept_open=True).count(VOICE_KEPT_BRIEF_SENTENCE) == 1
    assert VOICE_KEPT_BRIEF_SENTENCE not in brief_prompt_section()
    monkeypatch.setattr(settings, "voice_kept_ask_enabled", False)
    assert not voice_kept_taught(_manifest())
