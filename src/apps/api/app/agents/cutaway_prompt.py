"""nova.plan.cutaway_prompt -- the text-to-video prompt for one spoken passage (KRI-1822).

Text-only. It reads the quoted words and the creator's optional idea and answers with one
English prompt: a passage-specific action, setting and framing. The caller sanitizes the
answer (titles, logos, named players) and falls back to the fixed template when the model
fails or the sanitizer empties the prompt. Tests replay a hand-written answer; nothing here
calls fal.
"""

from __future__ import annotations

import json
import re
from hashlib import sha256
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from app.agents._runtime import Agent, AgentSpec, SchemaError
from app.pipeline.prompt_loader import load_prompt
from app.services.cutaways import template_prompt

MAX_QUOTE_CHARS = 300
MAX_IDEA_CHARS = 300
MAX_PROMPT_CHARS = 800
PROMPT_VERSION = "cutaway-writer.v1"

_LOGO = re.compile(
    r"\b(logos?|watermarks?|brand names?|title cards?|on-screen text|jersey numbers?|"
    r"nike|adidas|puma|uefa|fifa)\b",
    re.I,
)
_NAMED = re.compile(
    r"\b(messi|ronaldo|mbappe|mbappé|neymar|haaland|salah|kane|benzema|modric|"
    r"lewandowski|de bruyne|vinicius|bellingham)\b",
    re.I,
)
_TITLEISH = re.compile(r"\b(title|caption|subtitle|headline)\b", re.I)


class CutawayPromptInput(BaseModel):
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_CHARS)
    idea: str = Field(default="", max_length=MAX_IDEA_CHARS)
    language: str = Field(default="", max_length=8)


class CutawayPromptOutput(BaseModel):
    prompt: str = Field(default="", max_length=MAX_PROMPT_CHARS)


def sanitize_prompt(prompt: str, quote: str) -> str:
    """Drop titles, logos and named-player attributions. Empty when nothing usable remains."""
    text = " ".join(prompt.split())
    if not text:
        return ""
    text = _LOGO.sub("", text)
    text = _NAMED.sub("an anonymous athlete", text)
    text = _TITLEISH.sub("", text)
    text = " ".join(text.split())
    if len(text) < 40:
        return ""
    lowered = text.lower()
    if any(token in lowered for token in ("logo", "watermark", "nike", "adidas")):
        return ""
    if _NAMED.search(text):
        return ""
    # A prompt that only repeats the quote is not a passage-specific shot.
    if text.strip(" .") == quote.strip():
        return ""
    return text[:MAX_PROMPT_CHARS]


def prompt_for(quote: str, written: str | None) -> str:
    """The stored or written prompt, or the fixed template when the writer cannot be used."""
    cleaned = sanitize_prompt(written or "", quote)
    return cleaned or template_prompt(quote)


class CutawayPromptAgent(Agent[CutawayPromptInput, CutawayPromptOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.plan.cutaway_prompt",
        prompt_id="cutaway_prompt",
        prompt_version=PROMPT_VERSION,
        model="gemini-2.5-flash",
        cost_per_1k_input_usd=0.000075,
        cost_per_1k_output_usd=0.0003,
        thinking_budget=512,
        max_attempts=2,
        backoff_s=(1.0,),
        timeout_s=30.0,
        sensitive_io=True,
    )
    Input = CutawayPromptInput
    Output = CutawayPromptOutput

    def required_fields(self) -> list[str]:
        return ["prompt"]

    def project_input_for_observability(
        self, input_dict: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if not isinstance(input_dict, dict):
            return None
        quote = str(input_dict.get("quote") or "")
        idea = str(input_dict.get("idea") or "")
        return {
            "language": input_dict.get("language"),
            "quote": {
                "redacted": True,
                "chars": len(quote),
                "sha256": sha256(quote.encode()).hexdigest(),
            },
            "idea": {
                "redacted": True,
                "chars": len(idea),
                "sha256": sha256(idea.encode()).hexdigest(),
            },
        }

    def render_prompt(self, input: CutawayPromptInput) -> str:  # noqa: A002
        return load_prompt(
            "cutaway_prompt",
            quote=input.quote,
            idea=input.idea or "(none)",
            language=input.language or "unknown",
        )

    def parse(self, raw_text: str, input: CutawayPromptInput) -> CutawayPromptOutput:  # noqa: A002, ARG002
        try:
            data = json.loads(raw_text)
        except (TypeError, ValueError) as exc:
            raise SchemaError(f"cutaway_prompt: invalid JSON — {exc}") from exc
        if not isinstance(data, dict):
            raise SchemaError("cutaway_prompt: response is not a JSON object")
        prompt = data.get("prompt")
        if not isinstance(prompt, str):
            raise SchemaError("cutaway_prompt: prompt must be a string")
        return CutawayPromptOutput(prompt=" ".join(prompt.split())[:MAX_PROMPT_CHARS])


def write_prompt(
    *,
    quote: str,
    idea: str = "",
    language: str = "",
    client: Any = None,
) -> str:
    """One writer call, sanitized, or the template. Never raises into the offer path."""
    from app.agents._model_client import default_client  # noqa: PLC0415
    from app.agents._runtime import RunContext  # noqa: PLC0415

    try:
        agent = CutawayPromptAgent(client or default_client())
        output = agent.run(
            CutawayPromptInput(quote=quote, idea=idea, language=language),
            ctx=RunContext(),
        )
        return prompt_for(quote, output.prompt)
    except Exception:  # noqa: BLE001 - the offer still goes out with the template
        return template_prompt(quote)
