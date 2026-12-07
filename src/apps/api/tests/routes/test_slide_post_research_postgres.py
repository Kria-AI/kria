"""Slider research through the actual admission, delivery, save and reopen routes.

A reply alone isn't success. Check the stored slide identity and attribution before
and after a second, unrelated turn. Replay only provider transport and the broker.
"""

from app.agents import _model_client
from app.config import settings
from app.schemas.slide_post import SlidePostDraft
from app.services import researched_text
from tests.evals.test_slide_research import _SliderReplay
from tests.routes.test_slide_post_ai_key_order_postgres import (  # noqa: F401
    _chat,
    _flags,
    _save_body,
    _stored,
    client,
    photos_only,
    seeded,
)


def test_research_survives_slider_request_delivery_and_save(client, photos_only, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "slide_post_ai_recovery_enabled", True)
    monkeypatch.setattr(settings, "text_appearance_enabled", True)
    monkeypatch.setattr(
        "app.tasks.slide_post_ai_delivery.execute_slide_post_ai_request.delay", lambda *_: None
    )
    replay = _SliderReplay(
        "Explain the tides on slide two",
        "ocean tides",
        "The Moon's gravity contributes to the tides",
        "https://oceanservice.noaa.gov/replay",
    )
    monkeypatch.setattr(_model_client, "default_client", lambda: replay)
    monkeypatch.setattr(researched_text, "GroundedGeminiClient", lambda: replay)
    original = _stored(photos_only)
    _, receipt = _chat(client, photos_only, replay.ask, expected_version=1)
    assert receipt["status"] == "completed"
    assert receipt["result"]["outcome"] == "edited"
    assert _stored(photos_only) == original
    staged = SlidePostDraft.model_validate(receipt["result"]["draft"])
    path = f"/plan-items/{photos_only.item_id}/slide-post"
    saved = client.put(path, json=_save_body(staged, expected_version=1))
    assert saved.status_code == 200, saved.text
    reopened = SlidePostDraft.model_validate(client.get(path).json()["draft"])
    assert reopened.slides == staged.slides
    line = reopened.slides[1].edits.effective_texts()[0]
    assert line.text == replay.fact
    assert line.research.asset_id == original.slides[1].asset_id
    assert line.research.sources[0].url == replay.url
    assert len(replay.calls) == 4
    replay.calls.clear()
    replay.first = {
        "intent": "edit",
        "confidence": 0.9,
        "reply": "Add a title",
        "ops": [{"op": "add_text", "slide_id": "s0", "start_s": 0, "end_s": 1, "text": "A walk"}],
    }
    _, second = _chat(client, photos_only, "Title the first slide A walk", expected_version=2)
    assert second["status"] == "completed"
    assert second["result"]["outcome"] == "edited"
    assert len(replay.calls) == 1
    updated = SlidePostDraft.model_validate(second["result"]["draft"])
    assert updated.slides[1:] == reopened.slides[1:]
    assert updated.slides[0].edits.effective_texts()[0].research is None
