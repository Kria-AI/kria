"""nova.compose.scene_frame_check: is the text in three frames of a made scene readable, and does
the scene show the idea it was made for? (KRI-1718)

Like `nova.kria.intent_review`, production never sends this agent through `Agent.run`:
`app/services/scene_frame_check.check_scene_frames` renders the prompt and parses the reply here
but sends the frames through `OpenAIVisionClient` under an explicit cost reservation, because the
dispatcher rejects media on purpose. The class exists for the prompt contract, the replay evals and
the admin catalog, and declares that it needs frames so a dispatcher call is refused.

The reply is closed: ids the server issued and codes from `PROBLEM_CODES`, nothing that reaches a
screen. `parse_reply` refuses a reply that contradicts itself (``readable: true`` beside an
unreadable-text problem), cites an id that was not issued, or lists a problem twice; the caller
treats a refused reply as "not checked", never as a pass or a fail. Of a reply it accepts, only
the problems `counted` keeps decide the look.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents._openai_vision import DEFAULT_TIMEOUT_S, MAX_OUTPUT_TOKENS, VISION_MODEL
from app.agents._prompt_fingerprint import prompt_fingerprint
from app.agents._runtime import Agent, AgentSpec, SchemaError
from app.agents.model_registry import SCENE_FRAME_CHECK_MODEL
from app.pipeline.prompt_loader import load_prompt
from app.services.ai_cost_control import UsageMeter, calculate_cost_usd

SCENE_FRAME_CHECK_PROMPT_SOURCES: tuple[str, ...] = (
    "app/agents/scene_frame_check.py",
    "prompts/scene_frame_check.txt",
)
PROMPT_VERSION = prompt_fingerprint("sfc", SCENE_FRAME_CHECK_PROMPT_SOURCES)
FRAMES_REQUIRED = "frames://scene-frame-check"
SCHEMA_VERSION = 1
MAX_IDEA_CHARS = 600
READING_CODES = ("unreadable_text", "cut_off_text", "missing_text")
PROBLEM_CODES = (*READING_CODES, "off_idea", "blank_frame", "render_glitch")
ProblemCode = Literal[
    "unreadable_text", "cut_off_text", "missing_text", "off_idea", "blank_frame", "render_glitch"
]
assert VISION_MODEL == SCENE_FRAME_CHECK_MODEL, "the bounded transport sends VISION_MODEL only"


class InvalidReply(ValueError):
    """A reply that cannot be judged: off-schema, self-contradicting, or citing unissued ids."""


class FrameRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frame_id: str = Field(pattern=r"^f[0-9]$")
    frame: int = Field(ge=0)
    t_s: float = Field(ge=0)


class TextRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text_id: str = Field(min_length=1, max_length=120)
    shown: str = Field(min_length=1, max_length=160)
    frame_ids: list[str]


class SceneFrameCheckInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=2, max_length=8)
    idea: str = Field(min_length=1)
    frames: list[FrameRef] = Field(min_length=1, max_length=3)
    texts: list[TextRef] = Field(default_factory=list, max_length=24)


class Problem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: ProblemCode
    frame_id: str
    text_id: str | None


class SceneFrameCheckOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    readable: bool
    matches_idea: bool
    problems: list[Problem]


def counted(reply: SceneFrameCheckOutput, input: SceneFrameCheckInput) -> tuple[Problem, ...]:  # noqa: A002
    """The problems that answer what was asked. A text is asked about only in the frames it is
    listed for: in another frame it may still be coming in (fading, sliding, drawing, counting),
    and the first frame lands mid-entrance by design, so a report about it there is not a fail."""
    asked = {(text.text_id, frame_id) for text in input.texts for frame_id in text.frame_ids}
    return tuple(
        problem
        for problem in reply.problems
        if problem.code not in READING_CODES or (problem.text_id, problem.frame_id) in asked
    )


def response_schema(input: SceneFrameCheckInput) -> dict[str, Any]:  # noqa: A002
    """Strict schema sent with the call, closed over exactly the ids that were issued."""
    text_ids = [text.text_id for text in input.texts]
    problem = {
        "type": "object",
        "additionalProperties": False,
        "required": ["code", "frame_id", "text_id"],
        "properties": {
            "code": {"type": "string", "enum": list(PROBLEM_CODES)},
            "frame_id": {"type": "string", "enum": [f.frame_id for f in input.frames]},
            "text_id": {"type": ["string", "null"], "enum": [*text_ids, None]},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "readable", "matches_idea", "problems"],
        "properties": {
            "schema_version": {"type": "integer", "enum": [SCHEMA_VERSION]},
            "readable": {"type": "boolean"},
            "matches_idea": {"type": "boolean"},
            "problems": {"type": "array", "items": problem},
        },
    }


def _line(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def render_check_prompt(input: SceneFrameCheckInput, *, edited: bool = False) -> str:  # noqa: A002
    return load_prompt(
        "scene_frame_check",
        language=input.language,
        idea_json=json.dumps(input.idea[:MAX_IDEA_CHARS], ensure_ascii=False),
        edit_rules=(
            "Check every requested visible detail in the edited idea, including the end. "
            "Mark off_idea for an omitted detail even when the subject matches. Judge only "
            "what the samples can show. Transparent areas appear on a neutral matte.\n\n"
            if edited
            else ""
        ),
        texts_json="\n".join(
            _line({"id": t.text_id, "text": t.shown, "frames": t.frame_ids}) for t in input.texts
        )
        or "(this scene draws no text)",
        frames_json="\n".join(
            _line({"id": f.frame_id, "t_s": round(f.t_s, 2)}) for f in input.frames
        ),
        problem_codes=", ".join(f'"{code}"' for code in PROBLEM_CODES),
    )


def parse_reply(raw_text: str, input: SceneFrameCheckInput) -> SceneFrameCheckOutput:  # noqa: A002
    try:
        reply = SceneFrameCheckOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise InvalidReply(f"off schema: {exc.error_count()} error(s)") from exc
    frame_ids = {f.frame_id for f in input.frames}
    text_frames = {t.text_id: set(t.frame_ids) for t in input.texts}
    seen: set[tuple[str, str, str | None]] = set()
    for problem in reply.problems:
        key = (problem.code, problem.frame_id, problem.text_id)
        if key in seen:
            raise InvalidReply(f"problem listed twice: {key}")
        seen.add(key)
        if problem.frame_id not in frame_ids:
            raise InvalidReply(f"unissued frame id {problem.frame_id!r}")
        about_text = problem.code in READING_CODES
        if about_text != (problem.text_id is not None):
            raise InvalidReply(f"{problem.code} {'needs' if about_text else 'takes no'} text_id")
        if about_text and problem.text_id not in text_frames:
            raise InvalidReply(f"unissued text id {problem.text_id!r}")
    codes = {problem.code for problem in reply.problems}
    if reply.readable == bool(codes & set(READING_CODES)):
        raise InvalidReply("readable contradicts its problems")
    if reply.matches_idea == ("off_idea" in codes):
        raise InvalidReply("matches_idea contradicts its problems")
    return reply


def _usd_per_1k(**usage: int) -> float:
    return calculate_cost_usd(VISION_MODEL, UsageMeter(**usage))


class SceneFrameCheckAgent(Agent[SceneFrameCheckInput, SceneFrameCheckOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.compose.scene_frame_check",
        prompt_id="scene_frame_check",
        prompt_version=PROMPT_VERSION,
        model=SCENE_FRAME_CHECK_MODEL,
        max_attempts=1,
        timeout_s=DEFAULT_TIMEOUT_S,
        cost_per_1k_input_usd=_usd_per_1k(tokens_in=1000),
        cost_per_1k_output_usd=_usd_per_1k(tokens_out=1000),
        enable_clarification_retries=False,
        schema_retry_limit=0,
    )
    Input = SceneFrameCheckInput
    Output = SceneFrameCheckOutput
    max_output_tokens: ClassVar[int | None] = MAX_OUTPUT_TOKENS

    def media_uri(self, input: SceneFrameCheckInput) -> str | None:  # noqa: A002
        return FRAMES_REQUIRED

    def media_mime(self, input: SceneFrameCheckInput) -> str:  # noqa: A002
        return "image/jpeg"

    def render_prompt(self, input: SceneFrameCheckInput) -> str:  # noqa: A002
        return render_check_prompt(input)

    def parse(self, raw_text: str, input: SceneFrameCheckInput) -> SceneFrameCheckOutput:  # noqa: A002
        try:
            return parse_reply(raw_text, input)
        except InvalidReply as exc:
            raise SchemaError(f"scene_frame_check: {exc}") from exc


__all__ = [
    "PROBLEM_CODES",
    "PROMPT_VERSION",
    "SCENE_FRAME_CHECK_PROMPT_SOURCES",
    "InvalidReply",
    "SceneFrameCheckAgent",
    "SceneFrameCheckInput",
    "SceneFrameCheckOutput",
    "counted",
    "parse_reply",
    "render_check_prompt",
    "response_schema",
]
