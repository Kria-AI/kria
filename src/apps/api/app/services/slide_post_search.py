"""Public-topic search for photo posts. Only provider annotations can create links."""

import json
from dataclasses import replace
from datetime import UTC, datetime

from pydantic import ValidationError

from app.agents._runtime import ModelInvocation, ProviderOutcomeUnknownError, TerminalSchemaError
from app.agents._text_providers import OpenAITextClient, _translate
from app.agents.model_registry import SOL
from app.schemas.research import ResearchSource
from app.services.researched_text import GroundedResearchAgent, ResearchUnavailable


def _cited_facts(response):
    facts = []
    for item in response.output:
        if item.type != "message":
            continue
        for part in item.content:
            if part.type != "output_text":
                continue
            lines = {}
            for ref in part.annotations:
                if ref.type != "url_citation" or not 0 <= ref.start_index < ref.end_index <= len(
                    part.text
                ):
                    continue
                start = part.text.rfind("\n", 0, ref.start_index) + 1
                if "\n" in part.text[ref.start_index : ref.end_index]:
                    continue
                try:
                    source = ResearchSource(url=ref.url, title=ref.title)
                except ValidationError:
                    continue
                text, sources = lines.setdefault(
                    start, (part.text[start : ref.start_index].strip(), {})
                )
                sources[source.url] = source.model_dump()
            for text, sources in lines.values():
                if text and len(text) <= 3000 and len(facts) < 30:
                    facts.append(
                        {
                            "id": f"fact-{len(facts)}",
                            "text": text,
                            "sources": list(sources.values())[:8],
                        }
                    )
    return facts


class SlideSearchClient(OpenAITextClient):
    def invoke(self, *, model, prompt, timeout_s, max_output_tokens, **kwargs):
        try:
            response = (
                self._get()
                .with_options(max_retries=0)
                .responses.create(
                    model=model,
                    input=prompt,
                    store=False,
                    reasoning={"effort": "low"},
                    tools=[{"type": "web_search"}],
                    tool_choice="required",
                    max_tool_calls=3,
                    max_output_tokens=max_output_tokens,
                    timeout=timeout_s,
                )
            )
        except Exception as exc:
            raise _translate(exc) from exc
        usage = response.usage
        if usage is None:
            raise ProviderOutcomeUnknownError("Missing search usage")
        searches = sum(item.type == "web_search_call" for item in response.output)
        thoughts = (
            getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", 0) or 0
        )
        facts = _cited_facts(response) if searches and response.status == "completed" else []
        return ModelInvocation(
            raw_text=json.dumps(
                {
                    "facts": facts,
                    "retrieved_at": datetime.now(UTC).isoformat(),
                    "search_entry_html": "",
                }
            ),
            model_used=response.model,
            provider_request_id=response.id,
            tokens_in=usage.input_tokens,
            tokens_out=max(0, usage.output_tokens - thoughts),
            tokens_thoughts=thoughts,
            tokens_cached=getattr(usage.input_tokens_details, "cached_tokens", 0) or 0,
            token_details={"grounded_search_requests": searches},
        )


class SlideSearchAgent(GroundedResearchAgent):
    tool_price_version = "openai-sol-search-2026-12-08.v1"
    spec = replace(
        GroundedResearchAgent.spec,
        model=SOL,
        thinking_budget=None,
        thinking_level="low",
        prompt_version="slider-search-v1",
        sensitive_io=True,
        max_tool_cost_usd=0.03,
    )

    def render_prompt(self, input):
        return super().render_prompt(input).replace("Google Search", "web search") + (
            "\nWrite one short factual claim per line with inline citations at the end of "
            "that line. No headings. Give distinct details covering the lead-up, event, "
            "result and significance where relevant. Omit unsupported claims."
        )


def photo_facts(request, *, utterance, ctx):
    request.authorize(utterance)
    try:
        return SlideSearchAgent(SlideSearchClient()).run(request, ctx=ctx)
    except TerminalSchemaError as exc:
        raise ResearchUnavailable("Search returned no usable primary evidence") from exc
