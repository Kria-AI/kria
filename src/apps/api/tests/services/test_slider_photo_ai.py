"""Photo-only Slider routing, replay and recovery through the actual executor."""

import uuid

import pytest

from app.agents._runtime import ModelInvocation, ProviderOutcomeUnknownError, TransientError
from app.agents._tool_calls import ToolAnswer, ToolCall
from app.agents.model_registry import SOL, SONNET
from app.services import slide_post_ai_prepared as ai
from app.services.slide_post_chat_edit import run_slide_post_chat_edit
from tests.services.test_slide_post_chat_edit import USER_ID, _asset, _by_id, _draft


def test_still_analysis_sends_one_bounded_photo_and_records_its_provider(tmp_path, monkeypatch):
    from PIL import Image

    from app.agents._openai_vision import (
        OpenAIVisionClient,
        VisionResult,
        VisionUsage,
        validate_frames,
    )
    from app.services.media_library_analysis import _spec
    from app.tasks.autoplace import analyze_pool_image

    path = tmp_path / "photo.png"
    Image.new("RGB", (1024, 2048)).save(path)
    calls = []

    def vision(self, prompt, frames, schema, **kwargs):
        validate_frames(frames)
        assert len(frames) == 1 and "negative space" in prompt
        assert set(schema["properties"]) == set(schema["required"])
        calls.append(1)
        return VisionResult(
            '{"subject":"pitch","description":"dark sky above the pitch"}',
            "test",
            "completed",
            VisionUsage(120, 40),
            SOL,
        )

    monkeypatch.setattr(OpenAIVisionClient, "invoke_images", vision)
    monkeypatch.setattr("app.services.ai_cost_control.reserve_paid_call", lambda request: None)
    analysis, aspect, dims, _ = analyze_pool_image(str(path), "test", slider_photo=True)
    assert calls == [1] and analysis["subject"] == "pitch"
    assert aspect == 0.5 and dims == (1024, 2048)
    assert _spec("image", "slider_photo")[1] == SOL
    assert _spec("image", None)[1] != SOL


async def _prepare():
    assets = [_asset() for _ in range(11)]
    draft = _draft(assets)
    with pytest.raises(ai.PreparedInput) as pending:
        await run_slide_post_chat_edit(
            draft=draft,
            assets_by_id=_by_id(assets),
            message="I want a text on each photo. Make them smaller and nicer",
            turns=[],
            user_id=USER_ID,
            server_version=draft.version,
            paid_execution=ai.PrepareAIExecution(uuid.uuid4()),
        )
    return ai.envelope("chat_edit", pending.value.snapshot)


@pytest.mark.parametrize("failure", ["outage", "unknown", "fallback", "rejected"])
async def test_slider_recovers_without_replaying_uncertain_calls(monkeypatch, failure):
    calls = []

    class Replay:
        def invoke(self, *, model, tool_request=None, **kwargs):
            calls.append(model)
            if failure == "unknown":
                raise ProviderOutcomeUnknownError("response lost")
            if failure == "rejected":
                from app.agents._text_providers import _translate

                error = RuntimeError("bad request")
                error.status_code = 400
                raise _translate(error)
            if model == SOL or failure == "outage":
                raise TransientError("provider unavailable")
            assert "add_text" in {tool.name for tool in tool_request.tools}
            answer = ToolAnswer(
                provider="anthropic",
                calls=[
                    ToolCall(
                        id="1",
                        name="add_text",
                        arguments={"text": "Match day", "slide_id": "s0", "start_s": 0, "end_s": 1},
                    ),
                    ToolCall(
                        id="2",
                        name="reply",
                        arguments={"intent": "edit", "reply": "Added", "confidence": 1},
                    ),
                ],
            )
            return ModelInvocation(raw_text=answer.envelope())

    monkeypatch.setattr("app.agents._model_client.default_client", Replay)
    monkeypatch.setattr("app.services.ai_cost_control.reserve_paid_call", lambda request: None)
    prepared = await _prepare()
    assert prepared["manifest"]["spec"]["model"] == SOL
    if failure == "unknown":
        with pytest.raises(ProviderOutcomeUnknownError):
            await ai.execute_prepared("chat_edit", prepared)
        assert calls == [SOL]
        return
    result = await ai.execute_prepared("chat_edit", prepared)
    if failure == "rejected":
        assert calls == [SOL]
        assert result["outcome"] == "failed" and not result["retryable"]
        return
    assert calls == [SOL, SONNET]
    if failure == "outage":
        assert result["outcome"] == "failed" and result["retryable"]
        assert result["draft"] is None and result["base_version"] == 3
    else:
        assert result["outcome"] == "edited", result
        title = result["draft"]["slides"][0]["edits"]["texts"][0]
        assert title["font_family"] == "DM Sans" and title["size_px"] <= 60


@pytest.mark.parametrize("kind", ["image", "video"])
async def test_proposal_and_chat_agree_on_media_routing(monkeypatch, kind):
    from app.agents.model_registry import provider_of
    from app.services.slide_post_compose import propose_slide_post_draft
    from tests.services.test_slide_post_compose import _asset as pool_asset
    from tests.services.test_slide_post_compose import _item

    assets = [pool_asset("image"), pool_asset(kind)]
    with pytest.raises(ai.PreparedInput) as pending:
        await propose_slide_post_draft(
            item=_item(),
            assets=assets,
            previous_version=0,
            platform_profile="instagram_carousel",
            paid_execution=ai.PrepareAIExecution(uuid.uuid4()),
        )
    prepared = ai.envelope("propose", pending.value.snapshot)
    spec = prepared["manifest"]["spec"]
    from app.schemas.slide_post import SlidePostDraft
    from app.services.slide_post_agents import chat_agent

    draft = SlidePostDraft.model_validate(prepared["snapshot"]["fallback"])
    chat = chat_agent(None, draft).spec
    if kind == "video":
        assert provider_of(spec["model"]) == provider_of(chat.model) == "google"
        return
    assert spec["model"] == chat.model == SOL
    calls = []

    class Replay:
        def invoke(self, *, model, **kwargs):
            calls.append(model)
            raise TransientError("unavailable")

    monkeypatch.setattr("app.agents._model_client.default_client", Replay)
    monkeypatch.setattr("app.services.ai_cost_control.reserve_paid_call", lambda request: None)
    result = await ai.execute_prepared("propose", prepared)
    assert calls == [SOL, SONNET] and result["fallback_used"]
    assert SlidePostDraft.model_validate(result["draft"]) == draft
