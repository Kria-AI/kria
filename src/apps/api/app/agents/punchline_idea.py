"""nova.plan.punchline_idea -- one visual joke for a figurative phrase (KRI-1826).

Text-only. It answers with one nonliteral object and one action, in the creator's language and in
English. The creator approves or edits those fields before any price is asked for. The prompt that
is bought is built here from the fields alone, so nothing rewrites it after the approval.
"""

from __future__ import annotations

import json
from hashlib import sha256
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from app.agents._runtime import Agent, AgentSpec, SchemaError
from app.agents.cutaway_prompt import _LOGO, person_names
from app.pipeline.prompt_loader import load_prompt

MAX_QUOTE_CHARS = 300
MAX_FIELD_CHARS = 120
MAX_WISH_CHARS = 300
# v2: the writer reads what the creator asked to see, from chat.
PROMPT_VERSION = "punchline-idea.v2"


class PunchlineIdeaInput(BaseModel):
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_CHARS)
    context: str = Field(default="", max_length=1200)
    earlier: list[str] = Field(default_factory=list, max_length=20)
    wish: str = Field(default="", max_length=MAX_WISH_CHARS)
    language: str = Field(default="", max_length=8)


class PunchlineIdeaOutput(BaseModel):
    object: str = Field(min_length=1, max_length=MAX_FIELD_CHARS)
    action: str = Field(min_length=1, max_length=MAX_FIELD_CHARS)
    object_en: str = Field(min_length=1, max_length=MAX_FIELD_CHARS)
    action_en: str = Field(min_length=1, max_length=MAX_FIELD_CHARS)


def allowed(quote: str, *fields: str) -> bool:
    """May these fields be drawn? Not when one names a person or a brand."""
    text = ". ".join(fields)
    return not _LOGO.search(text) and not any(person_names(f, quote=quote) for f in fields)


def joke_prompt(thing: str, action: str) -> str:
    """The exact text-to-video prompt of an idea. The look is the approved grass-brain clip's
    (`effect_routing`, effect 10)."""
    return (
        "Locked camera, one continuous shot. Surreal miniature practical set on a dark midnight "
        f"navy slate table. The only object: {thing}. The only action: {action}. Hard side light "
        "casts a long shadow, refined editorial product photography. Object centered, fills 65 "
        "percent of frame width. A playful metaphor, not a real event, no flesh, no people, no "
        "faces, no hands, no logos, no words, no typography."
    )


class PunchlineIdeaAgent(Agent[PunchlineIdeaInput, PunchlineIdeaOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.plan.punchline_idea",
        prompt_id="punchline_idea",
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
    Input = PunchlineIdeaInput
    Output = PunchlineIdeaOutput

    def required_fields(self) -> list[str]:
        return ["object", "action", "object_en", "action_en"]

    def project_input_for_observability(
        self, input_dict: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if not isinstance(input_dict, dict):
            return None
        quote = str(input_dict.get("quote") or "")
        return {
            "language": input_dict.get("language"),
            "quote": {
                "redacted": True,
                "chars": len(quote),
                "sha256": sha256(quote.encode()).hexdigest(),
            },
        }

    def render_prompt(self, input: PunchlineIdeaInput) -> str:  # noqa: A002
        return load_prompt(
            "punchline_idea",
            quote=input.quote,
            context=input.context or "(none)",
            earlier="\n".join(input.earlier) or "(none)",
            wish=input.wish or "(none)",
            language=input.language or "unknown",
        )

    def parse(self, raw_text: str, input: PunchlineIdeaInput) -> PunchlineIdeaOutput:  # noqa: A002
        try:
            data = json.loads(raw_text)
        except (TypeError, ValueError) as exc:
            raise SchemaError(f"punchline_idea: invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise SchemaError("punchline_idea: response is not a JSON object")
        fields = {key: data.get(key) for key in self.required_fields()}
        if not all(isinstance(v, str) and v.strip() for v in fields.values()):
            raise SchemaError("punchline_idea: every field must be text")
        clean = {k: " ".join(v.split()).strip(" .")[:MAX_FIELD_CHARS] for k, v in fields.items()}
        if not allowed(input.quote, *clean.values()):
            raise SchemaError("punchline_idea: the idea names a person or a brand")
        return PunchlineIdeaOutput(**clean)


def write_idea(
    *,
    quote: str,
    context: str = "",
    earlier: list[str] | None = None,
    wish: str = "",
    language: str = "",
    creator_id: str | None = None,
    client: Any = None,
) -> PunchlineIdeaOutput | None:
    """One idea, or None when the model fails or only names people: the creator can write one."""
    from app.agents._model_client import default_client  # noqa: PLC0415
    from app.agents._runtime import RunContext  # noqa: PLC0415

    try:
        return PunchlineIdeaAgent(client or default_client()).run(
            PunchlineIdeaInput(
                quote=quote,
                context=context[:1200],
                earlier=earlier or [],
                wish=wish[:MAX_WISH_CHARS],
                language=language,
            ),
            ctx=RunContext(creator_id=creator_id),
        )
    except Exception:  # noqa: BLE001 - told to the creator as `idea_unavailable`
        return None
