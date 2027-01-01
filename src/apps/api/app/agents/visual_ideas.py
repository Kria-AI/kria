"""nova.compose.visual_ideas: looks at the shots of a Montage and writes finished ideas for changing
one of them, or for a shot the creator never filmed (docs/pipelines/visual-asks.md).

Like `nova.compose.transition_ideas`, production never sends this agent through `Agent.run`:
`app/services/visual_ideas.py` renders the prompt and parses the reply here, and sends the pictures
through the bounded image transport. The class exists for the prompt contract, the replay evals and
the admin catalog. What good taste means is in ``prompts/visual_ideas.txt``.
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
    MAX_TITLE_CHARS,
    MAX_WISH_CHARS,
    PICTURES_REQUIRED,
    InvalidReply,
    clean,
)
from app.pipeline.prompt_loader import load_prompt
from app.services.ai_cost_control import UsageMeter, calculate_cost_usd

VISUAL_IDEAS_PROMPT_SOURCES: tuple[str, ...] = (
    "app/agents/visual_ideas.py",
    "prompts/visual_ideas.txt",
)
PROMPT_VERSION = prompt_fingerprint("vi", VISUAL_IDEAS_PROMPT_SOURCES)
SCHEMA_VERSION = 1
MAX_OUTPUT_TOKENS = 6_000
MAX_SHOTS, MAX_IDEAS, MAX_FOR_ONE = 12, 6, 3
_FOCUS = {
    False: "The creator left the choice of the shots to you.",
    True: (
        "The creator picked this one shot. Give 3 ideas for it that are clearly different from "
        "each other, so that there is a choice. Give fewer when the shot does "
        "not hold three good ones."
    ),
}
MIN_PROMPT_CHARS, MAX_PROMPT_CHARS = 60, 900
_LANGUAGES = {"en": "English", "tr": "Turkish", "de": "German"}
_ENDING = {
    "change_clip": (
        "Keep the camera movement, the framing, the timing and everything else in Video 1 as it "
        "is, and the people with their faces, bodies and clothes. One continuous shot, no added "
        "text or logos."
    ),
    "new_clip": "One continuous shot, no cuts, no added text or logos.",
}

Kind = Literal["change_clip", "new_clip"]


class ShotRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    seconds: float
    photo: bool = False
    can: list[Kind] = Field(min_length=1)


class VisualIdeasInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=2, max_length=8)
    shots: list[ShotRef] = Field(min_length=1, max_length=MAX_SHOTS)
    about: list[str] = Field(default_factory=list, max_length=4)
    wish: str = Field(default="", max_length=MAX_WISH_CHARS)
    earlier: list[str] = Field(default_factory=list, max_length=12)
    unwanted: list[str] = Field(default_factory=list, max_length=12)
    # The creator picked the one shot, so it gets several ideas.
    one_shot: bool = False

    @property
    def most(self) -> int:
        return MAX_FOR_ONE if self.one_shot else MAX_IDEAS


class WrittenVisual(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    kind: Kind
    title: str
    line: str
    why: str
    prompt: str


class VisualIdeasOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    ideas: list[WrittenVisual]


def _object(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(fields),
        "properties": fields,
    }


def response_schema(input: VisualIdeasInput) -> dict[str, Any]:  # noqa: A002
    kinds = sorted({kind for shot in input.shots for kind in shot.can})
    idea = _object(
        {
            "shot_id": {"type": "string", "enum": [shot.shot_id for shot in input.shots]},
            "kind": {"type": "string", "enum": kinds},
            **{key: {"type": "string"} for key in ("title", "line", "why", "prompt")},
        }
    )
    return _object(
        {
            "schema_version": {"type": "integer", "enum": [SCHEMA_VERSION]},
            "ideas": {"type": "array", "items": idea},
        }
    )


def render_visual_prompt(input: VisualIdeasInput) -> str:  # noqa: A002
    shots = (
        {"id": shot.shot_id, "seconds": shot.seconds, "photo": shot.photo, "can": shot.can}
        for shot in input.shots
    )
    return load_prompt(
        "visual_ideas",
        language=_LANGUAGES.get(input.language, "English"),
        shots_json="\n".join(json.dumps(shot) for shot in shots),
        about_json=json.dumps(input.about, ensure_ascii=False),
        wish_json=json.dumps(input.wish, ensure_ascii=False),
        earlier_json=json.dumps(input.earlier, ensure_ascii=False),
        unwanted_json=json.dumps(input.unwanted, ensure_ascii=False),
        focus=_FOCUS[input.one_shot],
        max_ideas=str(input.most),
        each_for="all for this shot" if input.one_shot else "each for a different shot",
    )


def paid_prompt(kind: Kind, change: str) -> str:
    """The exact words the video model gets for ``change``."""
    ended = change if change.endswith((".", "!", "?")) else f"{change}."
    return f"{ended} {_ENDING[kind]}"


def _usable(idea: WrittenVisual) -> WrittenVisual | None:
    prompt = clean(idea.prompt, len(idea.prompt) + 1)
    # The model is told to leave these out. `paid_prompt` says them once.
    said = [part for part in re.split(r"(?<=[.!?])\s+", prompt) if not part.startswith("No ")]
    prompt = " ".join(said)
    cleaned = WrittenVisual(
        shot_id=idea.shot_id,
        kind=idea.kind,
        title=clean(idea.title, MAX_TITLE_CHARS),
        line=clean(idea.line, MAX_LINE_CHARS),
        why=clean(idea.why, MAX_LINE_CHARS),
        prompt=prompt,
    )
    if not (cleaned.title and cleaned.line and cleaned.why):
        return None
    if not MIN_PROMPT_CHARS <= len(prompt) <= MAX_PROMPT_CHARS or LETTERING.search(prompt):
        return None
    return cleaned


def parse_reply(raw_text: str, input: VisualIdeasInput) -> VisualIdeasOutput:  # noqa: A002
    """An idea that cannot be used is dropped on its own. A reply with nothing left is refused."""
    try:
        reply = VisualIdeasOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise InvalidReply(f"off schema: {exc.error_count()} error(s)") from exc
    can = {shot.shot_id: shot.can for shot in input.shots}
    ideas: dict[str, WrittenVisual] = {}
    for written in reply.ideas:
        # One idea for a shot, or several with their own names for the one she picked.
        named = written.title.casefold() if input.one_shot else written.shot_id
        if named in ideas or written.kind not in can.get(written.shot_id, ()):
            continue
        idea = _usable(written)
        if idea is not None:
            ideas[named] = idea
    if reply.ideas and not ideas:
        raise InvalidReply("no idea can be used")
    return VisualIdeasOutput(
        schema_version=SCHEMA_VERSION, ideas=list(ideas.values())[: input.most]
    )


def _usd_per_1k(**usage: int) -> float:
    return calculate_cost_usd(TRANSITION_IDEAS_MODEL, UsageMeter(**usage))


class VisualIdeasAgent(Agent[VisualIdeasInput, VisualIdeasOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.compose.visual_ideas",
        prompt_id="visual_ideas",
        prompt_version=PROMPT_VERSION,
        model=TRANSITION_IDEAS_MODEL,
        max_attempts=1,
        timeout_s=DEFAULT_TIMEOUT_S,
        cost_per_1k_input_usd=_usd_per_1k(tokens_in=1000),
        cost_per_1k_output_usd=_usd_per_1k(tokens_out=1000),
        enable_clarification_retries=False,
        schema_retry_limit=0,
    )
    Input = VisualIdeasInput
    Output = VisualIdeasOutput
    max_output_tokens: ClassVar[int | None] = MAX_OUTPUT_TOKENS

    def media_uri(self, input: VisualIdeasInput) -> str | None:  # noqa: A002
        return PICTURES_REQUIRED

    def media_mime(self, input: VisualIdeasInput) -> str:  # noqa: A002
        return "image/jpeg"

    def render_prompt(self, input: VisualIdeasInput) -> str:  # noqa: A002
        return render_visual_prompt(input)

    def parse(self, raw_text: str, input: VisualIdeasInput) -> VisualIdeasOutput:  # noqa: A002
        try:
            return parse_reply(raw_text, input)
        except InvalidReply as exc:
            raise SchemaError(f"visual_ideas: {exc}") from exc
