"""nova.plan.cutaway_prompt -- the text-to-video prompt for one spoken passage (KRI-1822).

Text-only. It reads the quoted words and the creator's optional idea and answers with one
English prompt: a passage-specific action, setting and framing. The caller rejects a prompt
that names a title, a logo or a real person and falls back to the fixed template when the
model fails or the prompt cannot be used. Tests replay a hand-written answer; nothing here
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
from app.text_fold import loose_case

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
    r"lewandowski|de bruyne|vinicius|bellingham|lebron|james|güler|guler|"
    r"arda güler|arda guler)\b",
    re.I,
)
_TITLEISH = re.compile(r"\b(title|caption|subtitle|headline)\b", re.I)
_NEGATED = re.compile(
    r"\b(?:no|without|never|not)\s+(?:[\w'-]+\s+){0,3}"
    r"(?:logos?|watermarks?|brand names?|titles?|captions?|subtitles?|headlines?|"
    r"on-screen text|jersey numbers?|nike|adidas|puma|uefa|fifa)\b",
    re.I,
)
_WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", re.UNICODE)
_APOSTROPHE = re.compile("'")
_SUFFIX = re.compile("['-]")
_POSSESSIVE = re.compile("'s$")
_COMMON = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "when",
        "then",
        "this",
        "that",
        "these",
        "those",
        "with",
        "from",
        "into",
        "over",
        "under",
        "after",
        "before",
        "close",
        "one",
        "any",
        "no",
        "not",
        "natural",
        "vertical",
        "realistic",
        "cinematic",
        "continuous",
        "shot",
        "anonymous",
        "person",
        "people",
        "face",
        "faces",
        "light",
        "framing",
        "camera",
        "slow",
        "wide",
        "medium",
        "tracking",
        "i",
        "was",
        "were",
        "in",
        "on",
        "at",
        "to",
        "of",
        "for",
        "my",
        "me",
        "we",
        "our",
        "you",
        "your",
    }
)


class CutawayPromptInput(BaseModel):
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_CHARS)
    idea: str = Field(default="", max_length=MAX_IDEA_CHARS)
    language: str = Field(default="", max_length=8)


class CutawayPromptOutput(BaseModel):
    prompt: str = Field(default="", max_length=MAX_PROMPT_CHARS)


def _tokens(text: str) -> list[str]:
    return _WORD.findall(text)


def _name_keys(text: str, *, split: re.Pattern[str]) -> set[str]:
    """Each capitalised word, whole and without its suffix, as compared with another name."""
    keys: set[str] = set()
    for word in _tokens(text):
        if word[:1].isupper():
            folded = loose_case(word).replace("’", "'")
            keys.update((folded, split.split(folded)[0], _POSSESSIVE.sub("", folded)))
    return {key for key in keys if len(key) >= 3 and key not in _COMMON}


def person_names(text: str, *, quote: str = "") -> list[str]:
    """Real-person names in ``text``: known names, multi-word capitals, quote names."""
    found: list[str] = []
    for match in _NAMED.finditer(text):
        found.append(match.group(0))
    words = _tokens(text)
    for first, second in zip(words, words[1:], strict=False):
        if (
            first[:1].isupper()
            and second[:1].isupper()
            and first.lower() not in _COMMON
            and second.lower() not in _COMMON
        ):
            found.append(f"{first} {second}")
    names = _name_keys(quote, split=_APOSTROPHE) & _name_keys(text, split=_SUFFIX)
    found.extend(sorted(names))
    return found


def _requested_mark(pattern: re.Pattern[str], text: str) -> bool:
    cleaned = _NEGATED.sub(" ", text)
    return pattern.search(cleaned) is not None


def sanitize_prompt(prompt: str, quote: str) -> str:
    """Keep a clean prompt. Empty when it names a title, a logo or a real person."""
    text = " ".join(prompt.split())
    if not text:
        return ""
    if _requested_mark(_LOGO, text) or _requested_mark(_TITLEISH, text):
        return ""
    if person_names(text, quote=quote) or person_names(quote):
        # A name in the quote is allowed only when the prompt itself does not repeat it.
        if person_names(text, quote=quote):
            return ""
    if len(text) < 40:
        return ""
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
    creator_id: str | None = None,
    client: Any = None,
) -> str:
    """One writer call, sanitized, or the template. Never raises into the offer path."""
    from app.agents._model_client import default_client  # noqa: PLC0415
    from app.agents._runtime import RunContext  # noqa: PLC0415

    try:
        agent = CutawayPromptAgent(client or default_client())
        output = agent.run(
            CutawayPromptInput(quote=quote, idea=idea, language=language),
            ctx=RunContext(creator_id=creator_id),
        )
        return prompt_for(quote, output.prompt)
    except Exception:  # noqa: BLE001 - the offer still goes out with the template
        return template_prompt(quote)
