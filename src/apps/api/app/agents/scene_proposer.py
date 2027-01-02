"""nova.plan.scene_proposer -- scenes a creator could add to a talking video (KRI-1708).

Text-only. It reads the numbered sentences of ONE spoken take (each with its time and whether
a scene could start there), the clip records and the creator's request, and answers with up to
six ideas, best first. An idea names a sentence ``id`` and quotes words from that sentence; it
never writes seconds. The caller (``app.services.scene_ideas``) re-finds the quote in the real
words, derives every time from the matched words, and drops what does not hold.

Nothing routes to this yet.
"""

from __future__ import annotations

import json
from hashlib import sha256
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field, ValidationError

from app.agents._runtime import Agent, AgentSpec, SchemaError
from app.agents._schemas.creator_agent import CREATOR_REQUEST_MAX_CHARS
from app.agents.speech_excerpt_planner import defang
from app.kria.reply_language import prompt_language_line
from app.pipeline.prompt_loader import load_prompt

MAX_SENTENCES = 300
MAX_CLIPS = 12
MAX_PROPOSED = 48  # the prompt asks for six; more come only when she asks for more
MAX_QUOTE_CHARS = 300
MAX_TITLE_CHARS = 60
MAX_SHOWS_CHARS = 200

SceneMode = Literal["cover", "segment"]


class SceneSentenceView(BaseModel):
    id: int = Field(ge=1)
    s: float = Field(ge=0)
    e: float = Field(ge=0)
    text: str = Field(max_length=1200)
    cover: bool
    segment: bool


class SceneProposerInput(BaseModel):
    # The creator's language ("en", "tr", or "" when unknown). The prompt asks for the
    # creator-facing words (title, shows) in it; the quote always stays as spoken.
    language: str = Field(default="", max_length=8)
    request: str = Field(default="", max_length=CREATOR_REQUEST_MAX_CHARS)
    take_s: float = Field(gt=0)
    sentences: list[SceneSentenceView] = Field(min_length=1, max_length=MAX_SENTENCES)
    clips: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_CLIPS)
    # Real photos of named people and places can be shown (scene_photos_enabled).
    photos: bool = False


class ProposedScene(BaseModel):
    # A row with a missing id, quote, title or line is kept as an empty field and dropped by the
    # service with a reason, so one bad row never costs the good ideas beside it a paid retry.
    sentence: int = Field(default=0, ge=0)
    quote: str = Field(default="", max_length=MAX_QUOTE_CHARS)
    title: str = Field(default="", max_length=MAX_TITLE_CHARS)
    shows: str = Field(default="", max_length=MAX_SHOWS_CHARS)
    mode: SceneMode = "cover"
    length_s: float = Field(default=3.0, ge=0)
    # The creator's request names this scene (KRI-1716): the model's reading of her words, so a
    # scene she asked for is made without a pick. The planned open and a chat ask act on it.
    asked: bool = False
    # A real, named person or place this scene shows as a photo (name as spoken in ``quote``).
    # Only set when the input offered photos; the service checks the name against the quote and
    # that exactly one entity has photos.
    photo_name: str = Field(default="", max_length=80)
    # The same name as she said it inside ``quote`` (often only a surname).
    photo_said: str = Field(default="", max_length=80)
    photo_kind: Literal["", "person", "place"] = ""


class SceneProposerOutput(BaseModel):
    ideas: list[ProposedScene] = Field(default_factory=list, max_length=MAX_PROPOSED)


def _clean(value: object, limit: int) -> str:
    return " ".join(defang(value).split())[:limit] if isinstance(value, str) else ""


class SceneProposerAgent(Agent[SceneProposerInput, SceneProposerOutput]):
    spec: ClassVar[AgentSpec] = AgentSpec(
        name="nova.plan.scene_proposer",
        prompt_id="scene_proposer",
        prompt_version="2026-12-23-scenes-v7",
        model="gemini-2.5-flash",
        cost_per_1k_input_usd=0.000075,
        cost_per_1k_output_usd=0.0003,
        thinking_budget=1024,
        max_attempts=2,
        backoff_s=(1.0,),
        timeout_s=45.0,
        # The transcript, the request and the clip records are the creator's private text.
        sensitive_io=True,
    )
    Input = SceneProposerInput
    Output = SceneProposerOutput

    def required_fields(self) -> list[str]:
        return []

    def project_input_for_observability(
        self, input_dict: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if not isinstance(input_dict, dict):
            return None
        request = str(input_dict.get("request") or "")
        return {
            "language": input_dict.get("language"),
            "take_s": input_dict.get("take_s"),
            "request": {
                "redacted": True,
                "chars": len(request),
                "sha256": sha256(request.encode()).hexdigest(),
            },
            "sentences": len(input_dict.get("sentences") or []),
            "clips": len(input_dict.get("clips") or []),
        }

    def render_prompt(self, input: SceneProposerInput) -> str:  # noqa: A002
        lines = [
            f"{s.id} | {s.s:g}-{s.e:g} | {'yes' if s.cover else 'no'} | "
            f"{'yes' if s.segment else 'no'} | {defang(s.text)}"
            for s in input.sentences
        ]
        prompt = load_prompt(
            "scene_proposer",
            request=defang(input.request) or "(none)",
            language=input.language or "unknown",
            take_s=f"{input.take_s:g}",
            clips=json.dumps(input.clips, ensure_ascii=False) if input.clips else "(none)",
            photos=PHOTOS_ON if input.photos else PHOTOS_OFF,
            sentences="\n".join(lines),
        )
        line = prompt_language_line(input.language)
        return prompt + ("\n" + line if line else "")

    def parse(self, raw_text: str, input: SceneProposerInput) -> SceneProposerOutput:  # noqa: A002, ARG002
        try:
            data = json.loads(raw_text)
        except (TypeError, ValueError) as exc:
            raise SchemaError(f"scene_proposer: invalid JSON — {exc}") from exc
        if not isinstance(data, dict):
            raise SchemaError("scene_proposer: response is not a JSON object")
        rows = data.get("ideas") or []
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise SchemaError("scene_proposer: ideas must be a list of objects")
        ideas: list[ProposedScene] = []
        try:
            for row in rows[:MAX_PROPOSED]:
                ideas.append(
                    ProposedScene.model_validate(
                        {
                            "sentence": _sentence(row.get("sentence")),
                            "quote": _clean(row.get("quote"), MAX_QUOTE_CHARS),
                            "title": _clean(row.get("title"), MAX_TITLE_CHARS),
                            "shows": _clean(row.get("shows"), MAX_SHOWS_CHARS),
                            "mode": row.get("mode") if row.get("mode") == "segment" else "cover",
                            "length_s": _length(row.get("length_s")),
                            "asked": row.get("asked") is True,
                            **_photo(row.get("photo"), input.photos),
                        }
                    )
                )
        except ValidationError as exc:
            raise SchemaError(f"scene_proposer: invalid idea — {exc}") from exc
        return SceneProposerOutput(ideas=ideas)

    def schema_clarification(self) -> str:
        return (
            "\n\nReturn ONLY the JSON object. Every idea needs a sentence id copied from the "
            "transcript, a quote copied word for word from that sentence, a title and one line "
            'on what is shown. Return {"ideas": []} when nothing in the talk is worth showing.'
        )

    def refusal_clarification(self) -> str:
        return self.schema_clarification()


PHOTOS_ON = (
    "Real photos are available. When a passage is about ONE real, notable person or place "
    "(their qualities, value, career, a fact about them), prefer a scene that shows their photo "
    "with their name and the few facts she states, and say so in `shows`. Set `photo` "
    'to {"name": "<their full name>", "said": "<the name exactly as she said it, inside '
    'quote>", "kind": "person" or "place"}. `name` is the full name only when her words '
    "(the sport, the club, the topic) leave no doubt who she means; otherwise it equals `said`. "
    "Never for a group, a team, a brand, a made-up or private person, or anything that is not a "
    "named person or place."
)
PHOTOS_OFF = "Real photos are not available. Never set `photo`."


def _photo(value: object, offered: bool) -> dict[str, str]:
    """The photo the model named, only when photos are offered and it is a name and a kind."""
    if not offered or not isinstance(value, dict):
        return {}
    name = _clean(value.get("name"), 80)
    said = _clean(value.get("said"), 80) or name
    kind = value.get("kind")
    if not (name and kind in ("person", "place")):
        return {}
    return {"photo_name": name, "photo_said": said, "photo_kind": kind}


def _sentence(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _length(value: object) -> float:
    """A length the model got wrong (missing, text, negative) is the default, not a failed run;
    the service clamps whatever remains to the scene range."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 3.0
    return number if number == number and number >= 0 else 3.0


__all__ = [
    "MAX_PROPOSED",
    "MAX_SENTENCES",
    "ProposedScene",
    "SceneMode",
    "SceneProposerAgent",
    "SceneProposerInput",
    "SceneProposerOutput",
    "SceneSentenceView",
]
