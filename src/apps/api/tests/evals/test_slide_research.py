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
        self.models = []
        self.reservations = []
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
        from app.agents._tool_calls import ToolAnswer, ToolCall
        from app.agents.model_registry import SOL

        self.calls.append(prompt)
        self.models.append(kwargs["model"])
        assert kwargs["model"] == SOL
        if len(self.calls) == 1:
            assert kwargs["tool_request"]
            reply = next(t for t in kwargs["tool_request"].tools if t.name == "reply")
            assert "research_request" in reply.parameters["properties"]
            assert "negative space" in kwargs["tool_request"].system
            calls = [
                ToolCall(
                    id=str(i), name=op["op"], arguments={k: v for k, v in op.items() if k != "op"}
                )
                for i, op in enumerate(self.first["ops"])
            ]
            calls.append(
                ToolCall(
                    id="reply",
                    name="reply",
                    arguments={k: v for k, v in self.first.items() if k != "ops"},
                )
            )
            return ModelInvocation(raw_text=ToolAnswer(provider="openai", calls=calls).envelope())
        elif len(self.calls) == 3:
            assert self.fact in prompt and "Search attribution" not in prompt
            value = self.answer
        else:
            assert "Review proposed" in prompt and "Search attribution" not in prompt
            value = {"approved": self.approved, "reason": "Evidence comparison"}
        return ModelInvocation(raw_text=json.dumps(value, ensure_ascii=False))

    def search(self, *, input, model, **options):
        from app.agents.model_registry import SOL

        assert self.topic in input and "private family note" not in input
        assert model == SOL and not options["store"] and options["max_tool_calls"] == 3
        self.calls.append(input)
        self.models.append(model)
        ns = SimpleNamespace
        text = self.fact + " [source]"
        ref = ns(
            type="url_citation",
            start_index=len(self.fact) + 1,
            end_index=len(text),
            url=self.url,
            title="Official source",
        )
        part = ns(type="output_text", text=text, annotations=[ref] if self.url else [])
        return ns(
            model=model,
            status="completed",
            id="replay",
            usage=ns(input_tokens=100, output_tokens=50, input_tokens_details=None),
            output=[ns(type="web_search_call"), ns(type="message", content=[part])],
        )


def _install_replay(monkeypatch, replay):
    from app.agents import _model_client
    from app.services.slide_post_search import SlideSearchClient

    monkeypatch.setattr(_model_client, "default_client", lambda: replay)
    monkeypatch.setattr(
        "app.services.ai_cost_control.reserve_paid_call", replay.reservations.append
    )
    transport = SimpleNamespace(responses=SimpleNamespace(create=replay.search))
    monkeypatch.setattr(
        SlideSearchClient, "_get", lambda self: SimpleNamespace(with_options=lambda **kw: transport)
    )


async def _slider_turn(monkeypatch, replay, *, prepared=False, turns=None, previous=None):
    from app.kria.reply_language import reply_language_for
    from app.services import slide_post_ai_prepared as ai
    from app.services.slide_post_chat_edit import SlidePostChatEditResponse

    _install_replay(monkeypatch, replay)
    assets = [_asset() for _ in range(11)]
    assets[1].analysis = {"description": "A gallery or gathering. private family note"}
    draft = _draft(
        assets,
        caption="private family note",
        cover_index=2,
        edits={0: SlideEdits(texts=[_text("mine", "My title")])},
    )
    if previous:
        draft = previous
        for asset, slide in zip(assets, draft.slides, strict=True):
            asset.id = slide.asset_id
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
    assert [r.price_version for r in replay.reservations] == [
        None,
        "openai-sol-search-2026-12-08.v1",
        None,
        None,
    ]
    if topic == "Truva":
        assert "Creator chat language: Turkish (tr)" in replay.calls[2]
    staged = SlidePostDraft.model_validate_json(result.draft.model_dump_json())
    assert staged.cover_index == draft.cover_index and staged.caption == draft.caption
    assert staged.slides[:1] + staged.slides[2:] == draft.slides[:1] + draft.slides[2:]
    line = staged.slides[1].edits.effective_texts()[0]
    assert line.text == fact and line.position == "top"
    assert line.research.original_text == fact and line.research.sources[0].url == url
    assert line.research.asset_id == draft.slides[1].asset_id
    assert line.research.search_entry_html == ""
    assert line.font_family == draft.slides[0].edits.effective_texts()[0].font_family
    assert line.size_px == 60


@pytest.mark.parametrize(
    "bad",
    [
        "question",
        "unsupported",
        "uncited",
        "number",
        "unknown",
        "duplicate",
        "wrong subject",
        "missing fact",
    ],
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
    elif bad == "uncited":
        replay.url = None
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


@pytest.mark.parametrize("leave_clear", [False, True])
async def test_follow_up_extends_four_lines_without_rewriting_them(monkeypatch, leave_clear):
    from app.services.slide_post_chat_edit import _bars_and_meta

    topic = "Fenerbahçe Shakhtar fixture"
    facts = [
        "The teams arrived",
        "The players warmed up",
        "Kickoff",
        "The first chance",
        "An early save",
        "Half time",
        "A substitution",
        "The winner",
        "Stoppage time",
        "Final whistle",
        "The supporters stayed",
    ]

    def replay(ask):
        return _SliderReplay(ask, topic, ". ".join(facts), "https://uefa.com/replay")

    def line(i):
        return dict(
            slide_id=f"s{i}",
            text=facts[i],
            evidence_ids=["fact-0"],
            position="bottom",
            style="detail",
            alignment="left",
        )

    first = replay("Add information about the game")
    old = [1, 3, 7, 9]
    first.answer = {"lines": [line(i) for i in old]}
    _, initial = await _slider_turn(monkeypatch, first, prepared=True)
    draft = initial.draft
    draft.slides[0].edits = None
    _, meta = _bars_and_meta(draft)
    follow = replay("I want a text on each photo. Make them smaller and nicer")
    follow.answer = {
        "smaller": True,
        "restyles": [
            dict(bar_id=k, style="italic", position="top", alignment="right", ink="butter")
            for k in meta
        ],
        "lines": [line(i) for i in range(10 if leave_clear else 11) if i not in old],
        "skipped": ["s10"] if leave_clear else [],
    }
    _, result = await _slider_turn(
        monkeypatch,
        follow,
        prepared=True,
        previous=draft,
        turns=[{"role": "user", "content": first.ask}],
    )
    assert result.outcome == "edited", result.reply
    for i, slide in enumerate(result.draft.slides):
        if leave_clear and i == 10:
            assert slide == draft.slides[i]
            continue
        (el,) = slide.edits.effective_texts()
        assert el.text == facts[i] and el.size_px < 44
        if i in old:
            assert el.research == draft.slides[i].edits.effective_texts()[0].research
            assert (el.position, el.color) == ("top", "#FFE79B")
        else:
            assert el.alignment == "left"
        assert el.font_family == draft.slides[1].edits.effective_texts()[0].font_family


@pytest.mark.parametrize("existing", [None, "Fraunces"])
async def test_photo_captions_share_one_font_across_partial_and_conflicting_styles(
    monkeypatch, existing
):
    replay = _SliderReplay("Write short captions for photos two to four", "", "", "")
    draft = _draft(
        [_asset() for _ in range(11)],
        edits={0: SlideEdits(texts=[_text("mine", "My title", font_family=existing)])}
        if existing
        else {},
    )
    replay.first = {
        "intent": "edit",
        "reply": "Added",
        "confidence": 1,
        "ops": [
            dict(op="add_text", slide_id=f"s{i}", text=text, start_s=i, end_s=i + 1, patch=patch)
            for i, (text, patch) in enumerate(
                [
                    ("In London", {"font_family": "Patrick Hand", "size_px": 42}),
                    ("Fener played Shakhtar", {"font_family": "Instrument Serif"}),
                    ("We won", {"alignment": "right"}),
                ],
                1,
            )
        ],
    }
    _, result = await _slider_turn(monkeypatch, replay, previous=draft, prepared=True)
    assert result.outcome == "edited", result.reply
    assert result.draft.slides[0] == draft.slides[0]
    lines = [s.edits.effective_texts()[0] for s in result.draft.slides[1:4]]
    assert {el.font_family for el in lines} == {existing or "DM Sans"}
    assert lines[0].size_px == 42 and lines[2].alignment == "right"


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
