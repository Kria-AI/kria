"""nova.compose.transition_ideas: looks at both sides of a cut and writes the camera move that would
carry one shot into the next (KRI-1830, KRI-1831).

Like `nova.compose.scene_frame_check`, production never sends this agent through `Agent.run`:
`app/services/transition_ideas.py` renders the prompt and parses the reply here, and sends the
pictures through the bounded image transport under its own cost reservation. The class exists for
the prompt contract, the replay evals and the admin catalog.

An idea's ``prompt`` is what the paid video model gets, so `parse_reply` is strict about it: a row
that names an unknown cut, is too short to say anything, asks for lettering or cannot be shown to
the creator is dropped on its own. A reply that does not judge every cut once is refused whole.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents._openai_vision import DEFAULT_TIMEOUT_S, VISION_MODEL
from app.agents._prompt_fingerprint import prompt_fingerprint
from app.agents._runtime import Agent, AgentSpec, SchemaError
from app.agents.model_registry import TRANSITION_IDEAS_MODEL
from app.pipeline.prompt_loader import load_prompt
from app.services.ai_cost_control import UsageMeter, calculate_cost_usd

TRANSITION_IDEAS_PROMPT_SOURCES: tuple[str, ...] = (
    "app/agents/transition_ideas.py",
    "prompts/transition_ideas.txt",
)
PROMPT_VERSION = prompt_fingerprint("ti", TRANSITION_IDEAS_PROMPT_SOURCES)
PICTURES_REQUIRED = "frames://transition-ideas"
SCHEMA_VERSION = 1
# Six judged cuts and six ideas in Turkish or German, with the model's own thinking.
MAX_OUTPUT_TOKENS = 6_000
MAX_PAIRS, MAX_IDEAS = 6, 6
# A creator may paste a whole prompt of their own.
MAX_WISH_CHARS = 1000
MAX_TITLE_CHARS, MAX_LINE_CHARS = 60, 200
MIN_PROMPT_CHARS, MAX_PROMPT_CHARS = 120, 1100
LETTERING = re.compile(
    r"\b(titles?|subtitles?|captions?|lettering|typograph\w*|logos?|watermarks?|slogans?|text"
    r"|başlı[kğ]\w*|altyazı\w*|yazı(?:sı|yı|lar\w*)?|metin|logo\w*"
    r"|titel\w*|untertitel\w*|schrift\w*|beschriftung\w*)\b",
    re.IGNORECASE,
)
_LANGUAGES = {"en": "English", "tr": "Turkish", "de": "German"}
_ENDING = (
    "One continuous shot from the supplied first frame to the exact supplied final frame. "
    "No cuts, dissolves, added text, titles or graphics."
)
assert VISION_MODEL == TRANSITION_IDEAS_MODEL, "the bounded transport sends VISION_MODEL only"


class InvalidReply(ValueError):
    """A reply that cannot be used: off schema, or it does not judge every cut once."""


class PairRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair_id: str = Field(pattern=r"^p[0-9]$")
    kind: Literal["cut", "loop"]


class TransitionIdeasInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: str = Field(min_length=2, max_length=8)
    pairs: list[PairRef] = Field(min_length=1, max_length=MAX_PAIRS)
    wish: str = Field(default="", max_length=MAX_WISH_CHARS)
    earlier: list[str] = Field(default_factory=list, max_length=12)
    seconds: int = Field(default=2, ge=2, le=3)


class PairJudgement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair_id: str
    connects: bool
    why: str


class WrittenIdea(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair_id: str
    title: str
    line: str
    prompt: str


class TransitionIdeasOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    pairs: list[PairJudgement]
    ideas: list[WrittenIdea]


def _object(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(fields),
        "properties": fields,
    }


def response_schema(input: TransitionIdeasInput) -> dict[str, Any]:  # noqa: A002
    pair_id = {"type": "string", "enum": [pair.pair_id for pair in input.pairs]}
    words = {"type": "string"}
    judged = _object({"pair_id": pair_id, "connects": {"type": "boolean"}, "why": words})
    parts = ("title", "line", "prompt")
    idea = _object({"pair_id": pair_id, **{part: words for part in parts}})
    return _object(
        {
            "schema_version": {"type": "integer", "enum": [SCHEMA_VERSION]},
            "pairs": {"type": "array", "items": judged},
            "ideas": {"type": "array", "items": idea},
        }
    )


def render_ideas_prompt(input: TransitionIdeasInput) -> str:  # noqa: A002
    alone = len(input.pairs) == 1
    return load_prompt(
        "transition_ideas",
        language=_LANGUAGES.get(input.language, "English"),
        pairs_json="\n".join(
            json.dumps({"id": pair.pair_id, "kind": pair.kind}) for pair in input.pairs
        ),
        wish_json=json.dumps(input.wish, ensure_ascii=False),
        earlier_json=json.dumps(input.earlier, ensure_ascii=False),
        seconds=str(input.seconds),
        max_ideas=str(MAX_IDEAS),
        spread=(
            "Each must use a different bridge."
            if alone
            else "One for each cut at most: choose the cuts where the move would be remembered."
        ),
    )


def clean(value: str, limit: int) -> str:
    """One line of plain words, no longer than the app has room for."""
    kept = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in value)
    kept = " ".join(kept.split())
    if len(kept) <= limit:
        return kept
    return kept[:limit].rsplit(" ", 1)[0].rstrip(" ,;:")


def _usable(idea: WrittenIdea) -> WrittenIdea | None:
    prompt = clean(idea.prompt, len(idea.prompt) + 1)
    # The model is told to leave these out. The one ending below says them once.
    said = [part for part in re.split(r"(?<=[.!?])\s+", prompt) if not part.startswith("No ")]
    prompt = " ".join(said)
    cleaned = WrittenIdea(
        pair_id=idea.pair_id,
        title=clean(idea.title, MAX_TITLE_CHARS),
        line=clean(idea.line, MAX_LINE_CHARS),
        prompt=prompt,
    )
    if not cleaned.title or not cleaned.line:
        return None
    if not MIN_PROMPT_CHARS <= len(prompt) <= MAX_PROMPT_CHARS or LETTERING.search(prompt):
        return None
    return cleaned


def paid_prompt(move: str) -> str:
    """The exact words the video model gets for ``move``."""
    return f"{move} {_ENDING}"


def parse_reply(raw_text: str, input: TransitionIdeasInput) -> TransitionIdeasOutput:  # noqa: A002
    try:
        reply = TransitionIdeasOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise InvalidReply(f"off schema: {exc.error_count()} error(s)") from exc
    asked = [pair.pair_id for pair in input.pairs]
    if sorted(judged.pair_id for judged in reply.pairs) != sorted(asked):
        raise InvalidReply("not every cut is judged once")
    connects = {judged.pair_id for judged in reply.pairs if judged.connects}
    most_each = MAX_IDEAS if len(asked) == 1 else 1
    ideas: list[WrittenIdea] = []
    for written in reply.ideas:
        same = [idea for idea in ideas if idea.pair_id == written.pair_id]
        if written.pair_id not in connects or len(same) >= most_each:
            continue
        idea = _usable(written)
        if idea is not None and idea.prompt not in {other.prompt for other in same}:
            ideas.append(idea)
    if connects and reply.ideas and not ideas:
        raise InvalidReply("no idea can be used")
    pairs = [
        judged.model_copy(update={"why": clean(judged.why, MAX_LINE_CHARS)})
        for judged in reply.pairs
    ]
    return TransitionIdeasOutput(
        schema_version=SCHEMA_VERSION, pairs=pairs, ideas=ideas[:MAX_IDEAS]
    )


def _usd_per_1k(**usage: int) -> float:
    return calculate_cost_usd(VISION_MODEL, UsageMeter(**usage))


class TransitionIdeasAgent(Agent[TransitionIdeasInput, TransitionIdeasOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.compose.transition_ideas",
        prompt_id="transition_ideas",
        prompt_version=PROMPT_VERSION,
        model=TRANSITION_IDEAS_MODEL,
        max_attempts=1,
        timeout_s=DEFAULT_TIMEOUT_S,
        cost_per_1k_input_usd=_usd_per_1k(tokens_in=1000),
        cost_per_1k_output_usd=_usd_per_1k(tokens_out=1000),
        enable_clarification_retries=False,
        schema_retry_limit=0,
    )
    Input = TransitionIdeasInput
    Output = TransitionIdeasOutput
    max_output_tokens: ClassVar[int | None] = MAX_OUTPUT_TOKENS

    def media_uri(self, input: TransitionIdeasInput) -> str | None:  # noqa: A002
        return PICTURES_REQUIRED

    def media_mime(self, input: TransitionIdeasInput) -> str:  # noqa: A002
        return "image/jpeg"

    def render_prompt(self, input: TransitionIdeasInput) -> str:  # noqa: A002
        return render_ideas_prompt(input)

    def parse(self, raw_text: str, input: TransitionIdeasInput) -> TransitionIdeasOutput:  # noqa: A002
        try:
            return parse_reply(raw_text, input)
        except InvalidReply as exc:
            raise SchemaError(f"transition_ideas: {exc}") from exc
