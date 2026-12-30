"""nova.compose.visual_check: looks at a finished picture change beside the footage it was made from
and says whether a creator should see it (docs/pipelines/visual-asks.md, rows C1 to C11).

Like `nova.compose.visual_ideas`, production never sends this agent through `Agent.run`:
`app/services/visual_checks.py` renders the prompt and parses the reply here, and sends the pictures
through the bounded image transport.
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
from app.agents.transition_ideas import LETTERING, PICTURES_REQUIRED, InvalidReply, clean
from app.pipeline.prompt_loader import load_prompt
from app.services.ai_cost_control import UsageMeter, calculate_cost_usd

VISUAL_CHECK_PROMPT_SOURCES: tuple[str, ...] = (
    "app/agents/visual_check.py",
    "prompts/visual_check.txt",
)
PROMPT_VERSION = prompt_fingerprint("vc", VISUAL_CHECK_PROMPT_SOURCES)
SCHEMA_VERSION = 1
MAX_OUTPUT_TOKENS = 3_000
MIN_AGAIN_CHARS, MAX_AGAIN_CHARS = 60, 1200
MAX_SEEN_CHARS = 300
_ONE_SHOT = "One continuous shot"
_ENDING = f"{_ONE_SHOT}, no added text or logos."
Fault = Literal["not_seen", "wrong", "spread", "people", "cartoon", "broken"]
FAULTS: tuple[str, ...] = Fault.__args__
_PICTURES = {
    "change_clip": (
        "Each picture shows the same moment twice: BEFORE is the creator's own footage, AFTER is "
        "the generated clip. The pictures are in the order of the clip."
    ),
    "new_clip": (
        "Each picture shows one moment of the generated clip, in the order of the clip. There is "
        'no footage to compare it with, so it can not have the fault "spread".'
    ),
}


class VisualCheckInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["change_clip", "new_clip"]
    request: str = Field(max_length=400)
    prompt: str = Field(min_length=1, max_length=MAX_AGAIN_CHARS)
    seconds: float = Field(gt=0)


class VisualCheckOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    faults: list[Fault]
    seen: str
    # The request for another try. Empty: the first one is used again.
    again: str


RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "faults", "seen", "again"],
    "properties": {
        "schema_version": {"type": "integer", "enum": [SCHEMA_VERSION]},
        "faults": {"type": "array", "items": {"type": "string", "enum": list(FAULTS)}},
        "seen": {"type": "string"},
        "again": {"type": "string"},
    },
}


def render_check_prompt(input: VisualCheckInput) -> str:  # noqa: A002
    return load_prompt(
        "visual_check",
        pictures=_PICTURES[input.kind],
        request_json=json.dumps(input.request, ensure_ascii=False),
        prompt_json=json.dumps(input.prompt, ensure_ascii=False),
        seconds=f"{input.seconds:.1f}",
    )


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", clean(text, len(text) + 1))


def _usable(again: str, before: str) -> str:
    """The new request, or nothing when it cannot be sent. Only its new sentences can ask for
    writing: the old request may say "no added text"."""
    said, old = _sentences(again), set(_sentences(before))
    if len(" ".join(said)) < MIN_AGAIN_CHARS:
        return ""
    if any(LETTERING.search(part) for part in said if part not in old):
        return ""
    if not any(LETTERING.search(part) for part in said):
        # A real reply left the words about text out (row C11), so they are not the model's to keep.
        said = [part for part in said if part.rstrip(".!") != _ONE_SHOT] + [_ENDING]
    whole = " ".join(said)
    return whole if len(whole) <= MAX_AGAIN_CHARS else ""


def parse_reply(raw_text: str, input: VisualCheckInput) -> VisualCheckOutput:  # noqa: A002
    try:
        reply = VisualCheckOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise InvalidReply(f"off schema: {exc.error_count()} error(s)") from exc
    faults = [f for f in dict.fromkeys(reply.faults) if (input.kind, f) != ("new_clip", "spread")]
    return VisualCheckOutput(
        schema_version=SCHEMA_VERSION,
        faults=faults,
        seen=clean(reply.seen, MAX_SEEN_CHARS),
        again=_usable(reply.again, input.prompt) if faults else "",
    )


def _usd_per_1k(**usage: int) -> float:
    return calculate_cost_usd(TRANSITION_IDEAS_MODEL, UsageMeter(**usage))


class VisualCheckAgent(Agent[VisualCheckInput, VisualCheckOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.compose.visual_check",
        prompt_id="visual_check",
        prompt_version=PROMPT_VERSION,
        model=TRANSITION_IDEAS_MODEL,
        max_attempts=1,
        timeout_s=DEFAULT_TIMEOUT_S,
        cost_per_1k_input_usd=_usd_per_1k(tokens_in=1000),
        cost_per_1k_output_usd=_usd_per_1k(tokens_out=1000),
        enable_clarification_retries=False,
        schema_retry_limit=0,
    )
    Input = VisualCheckInput
    Output = VisualCheckOutput
    max_output_tokens: ClassVar[int | None] = MAX_OUTPUT_TOKENS

    def media_uri(self, input: VisualCheckInput) -> str | None:  # noqa: A002
        return PICTURES_REQUIRED

    def media_mime(self, input: VisualCheckInput) -> str:  # noqa: A002
        return "image/jpeg"

    def render_prompt(self, input: VisualCheckInput) -> str:  # noqa: A002
        return render_check_prompt(input)

    def parse(self, raw_text: str, input: VisualCheckInput) -> VisualCheckOutput:  # noqa: A002
        try:
            return parse_reply(raw_text, input)
        except InvalidReply as exc:
            raise SchemaError(f"visual_check: {exc}") from exc
