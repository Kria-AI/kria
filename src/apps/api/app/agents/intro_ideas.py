"""nova.compose.intro_ideas: looks at the creator's footage and writes the illustrated opening of
the video: which object it starts on, the drawing it turns into and the words over it (KRI-1828).

Like `nova.compose.transition_ideas`, production never sends this agent through `Agent.run`:
`app/services/intro_ideas.py` renders the prompt and parses the reply here, and sends the pictures
through the bounded image transport. The class exists for the prompt contract, the replay evals and
the admin catalog.

``prompt`` is what the paid video model gets. The words on screen are never a part of it.
"""

from __future__ import annotations

import json
import re
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents._openai_vision import DEFAULT_TIMEOUT_S
from app.agents._prompt_fingerprint import prompt_fingerprint
from app.agents._runtime import Agent, AgentSpec, SchemaError
from app.agents.model_registry import TRANSITION_IDEAS_MODEL
from app.agents.transition_ideas import (
    LETTERING,
    MAX_LINE_CHARS,
    MAX_PROMPT_CHARS,
    MAX_TITLE_CHARS,
    MAX_WISH_CHARS,
    MIN_PROMPT_CHARS,
    PICTURES_REQUIRED,
    InvalidReply,
    clean,
)
from app.pipeline.prompt_loader import load_prompt
from app.services.ai_cost_control import UsageMeter, calculate_cost_usd

INTRO_IDEAS_PROMPT_SOURCES: tuple[str, ...] = (
    "app/agents/intro_ideas.py",
    "prompts/intro_ideas.txt",
)
PROMPT_VERSION = prompt_fingerprint("ii", INTRO_IDEAS_PROMPT_SOURCES)
SCHEMA_VERSION = 1
MAX_OUTPUT_TOKENS = 6_000
MAX_PICTURES, MAX_IDEAS = 6, 4
MAX_WORDS_CHARS = 60
MAX_ZOOM = 3.0
_LANGUAGES = {"en": "English", "tr": "Turkish", "de": "German"}


class IntroIdeasInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=2, max_length=8)
    pictures: list[str] = Field(min_length=1, max_length=MAX_PICTURES)
    about: list[str] = Field(default_factory=list, max_length=4)
    wish: str = Field(default="", max_length=MAX_WISH_CHARS)
    earlier: list[str] = Field(default_factory=list, max_length=12)


class WrittenIntro(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    picture_id: str
    name: str
    line: str
    prompt: str
    zoom: float
    center_x: float
    center_y: float
    title: str
    subtitle: str


class IntroIdeasOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    ideas: list[WrittenIntro]


def _object(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(fields),
        "properties": fields,
    }


def response_schema(input: IntroIdeasInput) -> dict[str, Any]:  # noqa: A002
    words, number = {"type": "string"}, {"type": "number"}
    idea = _object(
        {
            "picture_id": {"type": "string", "enum": list(input.pictures)},
            **{key: words for key in ("name", "line", "prompt")},
            **{key: number for key in ("zoom", "center_x", "center_y")},
            **{key: words for key in ("title", "subtitle")},
        }
    )
    return _object(
        {
            "schema_version": {"type": "integer", "enum": [SCHEMA_VERSION]},
            "ideas": {"type": "array", "items": idea},
        }
    )


def render_intro_prompt(input: IntroIdeasInput) -> str:  # noqa: A002
    return load_prompt(
        "intro_ideas",
        language=_LANGUAGES.get(input.language, "English"),
        pictures_json="\n".join(json.dumps({"id": picture}) for picture in input.pictures),
        about_json=json.dumps(input.about, ensure_ascii=False),
        wish_json=json.dumps(input.wish, ensure_ascii=False),
        earlier_json=json.dumps(input.earlier, ensure_ascii=False),
        max_ideas=str(MAX_IDEAS),
    )


def _within(value: float, low: float, high: float) -> float:
    return round(min(max(value, low), high), 4)


def _usable(idea: WrittenIntro) -> WrittenIntro | None:
    prompt = clean(idea.prompt, len(idea.prompt) + 1)
    # The model is told to leave these out. `paid_prompt` says them once.
    said = [part for part in re.split(r"(?<=[.!?])\s+", prompt) if not part.startswith("No ")]
    prompt = " ".join(said)
    cleaned = WrittenIntro(
        picture_id=idea.picture_id,
        name=clean(idea.name, MAX_TITLE_CHARS),
        line=clean(idea.line, MAX_LINE_CHARS),
        prompt=prompt,
        zoom=_within(idea.zoom, 1.0, MAX_ZOOM),
        center_x=_within(idea.center_x, 0.0, 1.0),
        center_y=_within(idea.center_y, 0.0, 1.0),
        title=clean(idea.title, MAX_WORDS_CHARS),
        subtitle=clean(idea.subtitle, MAX_WORDS_CHARS),
    )
    if not cleaned.name or not cleaned.line or not cleaned.title:
        return None
    if not MIN_PROMPT_CHARS <= len(prompt) <= MAX_PROMPT_CHARS or LETTERING.search(prompt):
        return None
    return cleaned


def parse_reply(raw_text: str, input: IntroIdeasInput) -> IntroIdeasOutput:  # noqa: A002
    """An idea that cannot be used is dropped on its own. A reply with nothing left is refused."""
    try:
        reply = IntroIdeasOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise InvalidReply(f"off schema: {exc.error_count()} error(s)") from exc
    ideas: list[WrittenIntro] = []
    for written in reply.ideas:
        if written.picture_id not in input.pictures:
            continue
        idea = _usable(written)
        if idea is not None and idea.prompt not in {other.prompt for other in ideas}:
            ideas.append(idea)
    if reply.ideas and not ideas:
        raise InvalidReply("no idea can be used")
    return IntroIdeasOutput(schema_version=SCHEMA_VERSION, ideas=ideas[:MAX_IDEAS])


def _usd_per_1k(**usage: int) -> float:
    return calculate_cost_usd(TRANSITION_IDEAS_MODEL, UsageMeter(**usage))


class IntroIdeasAgent(Agent[IntroIdeasInput, IntroIdeasOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.compose.intro_ideas",
        prompt_id="intro_ideas",
        prompt_version=PROMPT_VERSION,
        model=TRANSITION_IDEAS_MODEL,
        max_attempts=1,
        timeout_s=DEFAULT_TIMEOUT_S,
        cost_per_1k_input_usd=_usd_per_1k(tokens_in=1000),
        cost_per_1k_output_usd=_usd_per_1k(tokens_out=1000),
        enable_clarification_retries=False,
        schema_retry_limit=0,
    )
    Input = IntroIdeasInput
    Output = IntroIdeasOutput
    max_output_tokens: ClassVar[int | None] = MAX_OUTPUT_TOKENS

    def media_uri(self, input: IntroIdeasInput) -> str | None:  # noqa: A002
        return PICTURES_REQUIRED

    def media_mime(self, input: IntroIdeasInput) -> str:  # noqa: A002
        return "image/jpeg"

    def render_prompt(self, input: IntroIdeasInput) -> str:  # noqa: A002
        return render_intro_prompt(input)

    def parse(self, raw_text: str, input: IntroIdeasInput) -> IntroIdeasOutput:  # noqa: A002
        try:
            return parse_reply(raw_text, input)
        except InvalidReply as exc:
            raise SchemaError(f"intro_ideas: {exc}") from exc
