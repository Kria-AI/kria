"""Effect, model and prompt choice from creator footage (KRI-1820).

Failure list, written before the code:

  R1  a tested request still holds a placeholder or a private URL
  R2  a missing start or end frame is quoted
  R3  an unsupported aspect ratio is quoted
  R4  a requested model is silently replaced
  R5  exact names, values or paths go to a paid model
  R6  a generated clip is accepted as evidence of a real event
  R7  weak anchors still produce an effect
  R8  creator footage is skipped in favour of generation
  R9  a brief edit submits a job
  R10 an editable-layer change starts paid generation
  R11 a result is stored without template version or resolved input
  R12 a suggestion or test reaches fal or the paid quote path
  R13 Turkish creator copy is dropped
  R14 the live gate offers a proposal while GENERATED_CUTAWAYS_ENABLED is off
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.effect_routing import (
    EFFECTS,
    TEMPLATE_VERSION,
    EffectAsk,
    EffectRoutingRefused,
    TimeRange,
    bind_tested_request,
    edit_brief,
    edit_layer,
    persist_proposal_result,
    propose_effect,
    suggest_effect,
    validate_before_quote,
)

FIXTURES = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures/effect_routing/cleared_frames.json"
    ).read_text()
)
GOLDEN = Path(__file__).resolve().parents[1] / "fixtures/effect_routing/golden"
EFFECT_IDS = tuple(f"{n:02d}" for n in range(1, 12))


def _ask(**overrides) -> EffectAsk:
    values = dict(
        intent="transition",
        source_ids=("clip-a", "clip-b"),
        time_range=TimeRange(1.0, 3.0),
        visual_connection="arch opens onto the marina",
        style="live-action FPV",
        duration_s=2.0,
        requested_effect_id="01",
        inputs=FIXTURES["01"],
    )
    values.update(overrides)
    return EffectAsk(**values)


def _paid_guards():
    boom = AssertionError("paid work during a suggestion or test")
    return (
        patch("app.services.fal_transport.submit", side_effect=boom),
        patch("app.services.fal_video_jobs.quote_video_job", side_effect=boom),
        patch("app.services.fal_video_jobs.submit_video_job", side_effect=boom),
    )


@pytest.fixture(autouse=True)
def _no_paid_work():
    guards = _paid_guards()
    for guard in guards:
        guard.start()
    yield
    for guard in guards:
        guard.stop()


@pytest.mark.parametrize("effect_id", EFFECT_IDS)
def test_snapshot_tested_request_with_cleared_fixtures(effect_id):
    resolved = bind_tested_request(effect_id, FIXTURES)
    golden = json.loads((GOLDEN / f"{effect_id}.json").read_text())
    assert resolved == golden
    assert resolved["template_version"] == TEMPLATE_VERSION
    payload = resolved["resolved_input"]
    assert payload["prompt"] == EFFECTS[effect_id].prompt
    dumped = json.dumps(payload)
    assert "{start_" not in dumped
    assert "[Medium" not in dumped
    assert "{length}" not in dumped
    if effect_id <= "08":
        assert payload["start_image_url"].startswith("fixture://cleared/")
        assert payload["end_image_url"].startswith("fixture://cleared/")
        assert resolved["endpoint"] == "alibaba/happy-wan/image-to-video"
    elif effect_id <= "10":
        assert "start_image_url" not in payload
        assert resolved["endpoint"] == "alibaba/happy-wan/prime/text-to-video"
    else:
        assert resolved["endpoint"] == "elevenlabs/music/v2.5"
        assert payload["force_instrumental"] is True


def test_registry_covers_eleven_effects_and_three_endpoints():
    assert tuple(EFFECTS) == EFFECT_IDS
    assert {spec.endpoint for spec in EFFECTS.values()} == {
        "alibaba/happy-wan/image-to-video",
        "alibaba/happy-wan/prime/text-to-video",
        "elevenlabs/music/v2.5",
    }


def test_missing_inputs_are_refused_before_quote():
    with pytest.raises(EffectRoutingRefused) as refused:
        bind_tested_request("01", {"01": {"start_image_url": "fixture://cleared/01/start-arch"}})
    assert refused.value.code == "missing_input"
    with pytest.raises(EffectRoutingRefused) as refused:
        propose_effect(_ask(inputs={"start_image_url": "fixture://cleared/01/start-arch"}))
    assert refused.value.code == "missing_input"


def test_unsupported_aspect_ratio_is_refused_before_quote():
    with pytest.raises(EffectRoutingRefused) as refused:
        propose_effect(_ask(aspect_ratio="16:9"))
    assert refused.value.code == "unsupported_aspect_ratio"
    with pytest.raises(EffectRoutingRefused) as refused:
        propose_effect(_ask(aspect_ratio="1:1"))
    assert refused.value.code == "unsupported_aspect_ratio"
    payload = bind_tested_request("01", FIXTURES)["resolved_input"]
    with pytest.raises(EffectRoutingRefused) as refused:
        validate_before_quote(
            endpoint=EFFECTS["01"].endpoint,
            payload={**payload, "aspect_ratio": "4:3"},
            aspect_ratio="4:3",
            effect_id="01",
        )
    assert refused.value.code == "unsupported_aspect_ratio"


def test_turkish_text_keeps_creator_copy_and_english_model_prompt():
    proposal = propose_effect(
        _ask(
            language="tr",
            brief="Kemerden marinaya geç",
            spoken_words="Sonra kemerin altından yürüdük.",
        )
    )
    assert proposal.route == "generated"
    assert proposal.language == "tr"
    assert "görüntüsü" in proposal.reason or "kareler" in proposal.reason
    assert proposal.fallback["reason"].startswith("İki çekim")
    assert proposal.resolved_input["payload"]["prompt"] == EFFECTS["01"].prompt
    native = propose_effect(
        _ask(
            language="tr",
            intent="exact_data",
            exact_data=True,
            exact_data_kind="score",
            brief="Skoru 3-1 olarak yaz",
        )
    )
    assert native.route == "native"
    assert native.fallback["kind"] == "native_graphics"
    assert "yerel grafik" in native.reason


def test_exact_data_routes_to_native_graphics():
    for kind, brief in (
        ("name", "Show Galata Tower"),
        ("value", "Show the score 3-1"),
        ("path", "Draw the 4-3-3 passing path"),
    ):
        proposal = propose_effect(_ask(exact_data=True, exact_data_kind=kind, brief=brief))
        assert proposal.route == "native"
        assert proposal.endpoint is None
        assert proposal.resolved_input is None
        assert proposal.fallback["kind"] == "native_graphics"
        assert proposal.paid_generation is False


def test_generated_depiction_offered_as_factual_evidence_is_rejected():
    proposal = propose_effect(
        _ask(
            intent="factual_event",
            offered_as_factual_evidence=True,
            brief="Show the goal I scored",
            requested_effect_id="09",
            inputs={},
        )
    )
    assert proposal.route == "none"
    assert proposal.resolved_input is None
    assert "evidence" in proposal.reason


def test_weak_evidence_returns_no_effect():
    proposal = propose_effect(_ask(evidence="weak", visual_connection=""))
    assert proposal.route == "none"
    assert proposal.effect_id is None
    assert proposal.fallback["kind"] == "none"
    assert proposal.paid_generation is False


def test_creator_footage_is_preferred():
    proposal = propose_effect(_ask(creator_footage_fits=True))
    assert proposal.route == "native"
    assert proposal.fallback["kind"] == "source_edit"
    assert proposal.resolved_input is None


def test_requested_model_is_never_silently_substituted():
    with pytest.raises(EffectRoutingRefused) as refused:
        propose_effect(_ask(requested_model="alibaba/happy-wan/prime/text-to-video"))
    assert refused.value.code == "model_mismatch"
    with pytest.raises(EffectRoutingRefused) as refused:
        validate_before_quote(
            endpoint="alibaba/happy-wan/prime/text-to-video",
            payload=bind_tested_request("01", FIXTURES)["resolved_input"],
            effect_id="01",
        )
    assert refused.value.code == "model_mismatch"


def test_unbound_placeholder_is_refused():
    with pytest.raises(EffectRoutingRefused) as refused:
        bind_tested_request(
            "01",
            {
                "01": {
                    "start_image_url": "{start_image_url}",
                    "end_image_url": "fixture://cleared/01/end-marina",
                }
            },
        )
    assert refused.value.code == "unbound_placeholder"


def test_editing_the_brief_updates_the_proposal_only():
    ask = _ask()
    first = propose_effect(ask, FIXTURES)
    updated = edit_brief(first, "slower finish on the marina", ask=ask, fixtures=FIXTURES)
    assert updated.brief == "slower finish on the marina"
    assert updated.submitted is False
    assert updated.paid_generation is False
    assert updated.template_version == TEMPLATE_VERSION


def test_changing_an_editable_layer_bypasses_paid_generation():
    proposal = propose_effect(_ask())
    edited = edit_layer(proposal, "title", "Marina")
    assert edited.paid_generation is False
    assert edited.submitted is False
    assert edited.proposal.paid_generation is False
    assert edited.layer == "title"


def test_result_persists_template_version_and_resolved_input():
    proposal = propose_effect(_ask())
    stored = persist_proposal_result({"take_id": "take-1", "state": "ready"}, proposal)
    assert stored["template_version"] == TEMPLATE_VERSION
    assert stored["resolved_input"] == proposal.resolved_input
    assert stored["endpoint"] == EFFECTS["01"].endpoint
    none = persist_proposal_result({"take_id": "take-2"}, propose_effect(_ask(evidence="weak")))
    assert none["template_version"] == TEMPLATE_VERSION
    assert none["resolved_input"] is None


def test_live_suggestion_stays_behind_generated_cutaways_flag(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "generated_cutaways_enabled", False)
    monkeypatch.setattr(settings, "generated_cutaways_user_ids", ["*"])
    with pytest.raises(EffectRoutingRefused) as refused:
        suggest_effect("user-1", _ask(), FIXTURES)
    assert refused.value.code == "unavailable"
    monkeypatch.setattr(settings, "generated_cutaways_enabled", True)
    proposal = suggest_effect("user-1", _ask(), FIXTURES)
    assert proposal.route == "generated"
    assert proposal.submitted is False


def test_illustrative_and_instrumental_defaults():
    cutaway = propose_effect(
        _ask(intent="cutaway", requested_effect_id=None, inputs={}, duration_s=3.0)
    )
    assert cutaway.effect_id == "09"
    joke = propose_effect(
        _ask(
            intent="cutaway",
            requested_effect_id=None,
            inputs={},
            brief="visual joke",
            duration_s=2.0,
        )
    )
    assert joke.effect_id == "10"
    music = propose_effect(
        _ask(intent="instrumental", requested_effect_id=None, inputs={}, duration_s=36.0)
    )
    assert music.effect_id == "11"
    assert music.endpoint == "elevenlabs/music/v2.5"
