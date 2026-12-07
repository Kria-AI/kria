"""SlideCopyAgent replay from a real chat turn to a reviewed, editable Slider draft.

Exercise grounding and claim refusal as well as the slide and evidence bindings.
The model replies are synthetic. They make no factual claims about a real fixture.
"""

import json
import uuid
from types import SimpleNamespace

import pytest

from app.agents._runtime import ModelClient
from app.schemas.slide_post import SlideEdits, SlidePostDraft
from app.services.slide_post_chat_edit import run_slide_post_chat_edit
from tests.services.test_slide_post_chat_edit import USER_ID, _asset, _by_id, _draft, _text


class _SliderReplay(ModelClient):
    """Replay only transport. The actual copilot, search filter, writer, review and compiler run."""

    def __init__(self, ask, topic, fact, url):
        self.ask = ask
        self.topic = topic
        self.fact = fact
        self.url = url
        self.approved = True
        self.calls = []
        self.answer = {
            "lines": [
                {
                    "slide_id": "s1",
                    "text": fact,
                    "evidence_ids": ["fact-0"],
                    "position": "top",
                    "style": "headline",
                }
            ]
        }
        self.first = {
            "intent": "describe",
            "reply": "Look up the topic",
            "ops": [],
            "research_request": {"topic": topic, "request_quote": ask},
        }

    def invoke(self, *, prompt, **kwargs):
        from app.agents._runtime import ModelInvocation
        from app.services.researched_text import evidence_from_response

        self.calls.append(prompt)
        if len(self.calls) == 1:
            value = self.first
        elif prompt.startswith("Research this public topic"):
            assert self.topic in prompt
            assert "private family note" not in prompt
            ns = SimpleNamespace
            grounding = ns(
                web_search_queries=[self.topic],
                grounding_chunks=[ns(web=ns(uri=self.url, title="Official source"))],
                grounding_supports=[ns(segment=ns(text=self.fact), grounding_chunk_indices=[0])],
                search_entry_point=ns(rendered_content="<div>Search attribution</div>"),
            )
            response = ns(candidates=[ns(grounding_metadata=grounding)])
            return ModelInvocation(raw_text=evidence_from_response(response).model_dump_json())
        elif len(self.calls) == 3:
            assert self.fact in prompt and "Search attribution" not in prompt
            value = self.answer
        else:
            assert "Review proposed" in prompt and "Search attribution" not in prompt
            value = {"approved": self.approved, "reason": "Evidence comparison"}
        return ModelInvocation(raw_text=json.dumps(value, ensure_ascii=False))


async def _slider_turn(monkeypatch, replay, *, prepared=False, turns=None):
    from app.agents import _model_client
    from app.kria.reply_language import reply_language_for
    from app.services import researched_text
    from app.services import slide_post_ai_prepared as ai
    from app.services.slide_post_chat_edit import SlidePostChatEditResponse

    monkeypatch.setattr(_model_client, "default_client", lambda: replay)
    monkeypatch.setattr(researched_text, "GroundedGeminiClient", lambda: replay)
    assets = [_asset() for _ in range(11)]
    assets[1].analysis = {"description": "A gallery or gathering. private family note"}
    draft = _draft(
        assets,
        caption="private family note",
        cover_index=2,
        edits={0: SlideEdits(texts=[_text("mine", "My title")])},
    )
    kwargs = dict(
        draft=draft,
        assets_by_id=_by_id(assets),
        message=replay.ask,
        turns=turns or [],
        user_id=USER_ID,
        server_version=draft.version,
    )
    with reply_language_for("tr" if replay.topic == "Truva" else "en"):
        if not prepared:
            return draft, await run_slide_post_chat_edit(**kwargs)
        with pytest.raises(ai.PreparedInput) as pending:
            await run_slide_post_chat_edit(
                **kwargs, paid_execution=ai.PrepareAIExecution(uuid.uuid4())
            )
    assert not replay.calls
    stored = json.loads(
        json.dumps(ai.envelope("chat_edit", pending.value.snapshot), sort_keys=True)
    )
    assert ai.supported("chat_edit", stored)
    return draft, SlidePostChatEditResponse.model_validate(
        await ai.execute_prepared("chat_edit", stored)
    )


@pytest.mark.parametrize(
    "ask,topic,fact,domain",
    [
        (
            "Add some info about the game",
            "Fenerbahçe Shakhtar friendly in Istanbul",
            "A friendly in Istanbul",
            "uefa.com",
        ),
        (
            "Truva hakkında bilgi ekle",
            "Truva",
            "Truva farklı yerleşim katmanları içerir",
            "unesco.org",
        ),
        (
            "Explain the eclipse",
            "solar eclipse",
            "The Moon crosses in front of the Sun",
            "science.nasa.gov",
        ),
        ("Do it", "silk weaving", "Silk comes from cocoons", "si.edu"),
    ],
)
@pytest.mark.parametrize("prepared", [False, True])
async def test_slider_research_stages_cited_text(monkeypatch, ask, topic, fact, domain, prepared):
    url = f"https://{domain}/replay"
    replay = _SliderReplay(ask, topic, fact, url)
    draft, result = await _slider_turn(
        monkeypatch,
        replay,
        prepared=prepared,
        turns=[{"role": "user", "content": f"Add background on {topic}"}],
    )
    assert result.outcome == "edited", result.reply
    assert len(replay.calls) == 4
    if topic == "Truva":
        assert "Creator chat language: Turkish (tr)" in replay.calls[2]
    staged = SlidePostDraft.model_validate_json(result.draft.model_dump_json())
    assert staged.cover_index == draft.cover_index and staged.caption == draft.caption
    assert staged.slides[:1] + staged.slides[2:] == draft.slides[:1] + draft.slides[2:]
    line = staged.slides[1].edits.effective_texts()[0]
    assert line.text == fact and line.position == "top"
    assert line.research.original_text == fact and line.research.sources[0].url == url
    assert line.research.asset_id == draft.slides[1].asset_id
    assert "Search attribution" in line.research.search_entry_html


@pytest.mark.parametrize(
    "bad",
    ["question", "unsupported", "number", "unknown", "duplicate", "wrong subject", "missing fact"],
)
async def test_slider_research_refuses_unproven_edits(monkeypatch, bad):
    replay = _SliderReplay(
        "Tell me about the exhibition",
        "Turner exhibition",
        "Turner painted landscapes",
        "https://si.edu/replay",
    )
    row = replay.answer["lines"][0]
    if bad == "question":
        replay.answer = {"question": "Which museum hosted the exhibition?"}
    elif bad == "unsupported":
        replay.url = "https://unverified.example/blog"
    elif bad == "number":
        row["text"] = "Turner painted 125 landscapes"
    elif bad == "unknown":
        row["slide_id"] = "missing"
    elif bad == "duplicate":
        replay.answer["lines"].append(dict(row))
    elif bad == "missing fact":
        row["evidence_ids"] = ["fact-8"]
    else:
        row["text"] = "Monet painted the cathedral"
        replay.approved = False
    _, result = await _slider_turn(monkeypatch, replay, prepared=True)
    assert result.draft is None and result.outcome == "clarification"
    assert "Research is needed" not in result.reply
    if bad == "question":
        assert "Which museum" in result.reply
    if bad == "wrong subject":
        assert len(replay.calls) == 4
    if bad == "unsupported":
        assert len(replay.calls) == 2


async def test_slider_literal_text_never_searches(monkeypatch):
    replay = _SliderReplay("Write 'Paris' on the second slide", "", "", "")
    replay.first = {
        "intent": "edit",
        "reply": "Added Paris",
        "confidence": 0.95,
        "ops": [{"op": "add_text", "text": "Paris", "slide_id": "s1", "start_s": 1, "end_s": 2}],
    }
    _, result = await _slider_turn(monkeypatch, replay)
    assert result.outcome == "edited" and len(replay.calls) == 1


async def test_slider_research_varies_placement_on_named_slides(monkeypatch):
    replay = _SliderReplay(
        "Explain the eclipse across my slides",
        "solar eclipse",
        "The Moon moves between Earth and the Sun and casts a shadow",
        "https://science.nasa.gov/eclipse",
    )
    replay.answer["lines"][0]["text"] = "The Moon passes between Earth and the Sun"
    replay.answer["lines"].append(
        {
            "slide_id": "s7",
            "text": "Its shadow reaches Earth",
            "evidence_ids": ["fact-0"],
            "position": "bottom",
            "style": "detail",
        }
    )
    _, result = await _slider_turn(monkeypatch, replay, prepared=True)
    assert result.outcome == "edited"
    first, second = [result.draft.slides[i].edits.effective_texts()[0] for i in (1, 7)]
    assert first.position == "top" and second.position == "bottom"
    assert first.size_px > second.size_px
    assert first.research.asset_id != second.research.asset_id
