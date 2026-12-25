"""nova.plan.cutaway_prompt -- the text-to-video prompt for one spoken passage (KRI-1822).

Text-only. It reads the quoted words and the creator's optional idea and answers with one
English prompt: a passage-specific action, setting and framing. The caller rejects a prompt
that names a title, a logo or a real person and falls back to the fixed template when the
model fails or the prompt cannot be used. Tests replay a hand-written answer; nothing here
calls fal.

``metaphor`` mode (KRI-1826) writes a visual joke for after a setup phrase: one nonliteral
object and one action, no people and no text, plus a one-sentence ``pitch`` in the creator's
language for her tone review. A joke that fails or is rejected is no joke: the literal
template would illustrate the setup, not joke about it.
"""

from __future__ import annotations

import json
import re
from hashlib import sha256
from typing import Any, ClassVar, Literal, NamedTuple

from pydantic import BaseModel, Field

from app.agents._runtime import Agent, AgentSpec, SchemaError
from app.pipeline.prompt_loader import load_prompt
from app.services.cutaways import template_prompt
from app.text_fold import loose_case

MAX_QUOTE_CHARS = 300
MAX_IDEA_CHARS = 300
MAX_PROMPT_CHARS = 800
# v2 (KRI-1826): metaphor mode (prompts/cutaway_metaphor.txt) and the pitch; cover prompts are
# byte-identical to v1.
PROMPT_VERSION = "cutaway-writer.v2"
MAX_PITCH_CHARS = 200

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
# A metaphor shows no one and no writing (KRI-1826): no person, part of one, statue or character,
# and no text in the picture. A negated list ("no person, face or hands, no text") is the
# instruction itself; each later item of the list is bare, so "no people, a man waves" shows a man.
_SOMEONE = (
    r"person|people|persons|man|men|woman|women|boy|boys|girl|girls|child|children|kid|kids|"
    r"someone|somebody|anyone|player|players|crowd|crowds|he|she|his|her|him|they|face|faces|"
    r"hand|hands|finger|fingers|thumb|thumbs|arm|arms|leg|legs|foot|feet|mouth|mouths|lips|"
    r"(?<!bird's )(?<!bird's-)eyes?(?![-\s]level)|body|bodies|silhouette|silhouettes|figure|"
    r"figures|statue|statues|character|characters|humanoid|humanoids"
)
_WRITING = (
    r"text|texts|letter|letters|lettering|word|words|writing|written|spell|spells|spelled|"
    r"spelling|reads|sign|signs|signage|label|labels|banner|banners|speech bubbles?|typography|"
    r"titles?|captions?|subtitles?|headlines?|logos?|watermarks?|brand names?|on-screen text"
)
_SHOWN = re.compile(rf"\b(?:{_SOMEONE}|{_WRITING})\b", re.I)
_ITEM = rf"(?:{_SOMEONE}|{_WRITING})"
_BARE = rf"(?:(?:human|visible|real|other)\s+)*{_ITEM}"
_NEGATED_LIST = re.compile(
    rf"\b(?:no|without|never|not|nor)\s+(?:(?:any|a|an|the)\s+)?{_BARE}"
    rf"(?:\s*(?:,\s*(?:or|and|nor)?|\bor\b|\band\b|\bnor\b)\s*(?:no\s+)?{_BARE})*",
    re.I,
)
# The same check for a pitch in the creator's language: Turkish and German words for someone or for
# writing, with their endings. English is checked by `_SHOWN`.
_SHOWN_ELSEWHERE = re.compile(
    r"\b(?:adam\w*|kad[ıi]n\w*|erkek\w*|k[ıi]z(?:[ıi]|lar\w*)?|[çc]ocu\w*|ki[şs]i\w*|insan\w*|"
    r"oyuncu\w*|y[üu]z(?:[üu]|[üu]n[üu]|ler\w*)?|el(?:i|ini|leri\w*)?|parma\w*|kol(?:u|lar\w*)?|"
    r"bacak\w*|g[öo]z(?:[üu]|ler\w*)?|heykel\w*|karakter\w*|yaz[ıi]\w*|harf\w*|tabela\w*|"
    r"logo\w*|marka\w*|kelime\w*|ba[şs]l[ıi][kğ]\w*|"
    r"mann|m[äa]nner\w*|frau\w*|kind|kinder\w*|mensch\w*|person\w*|junge\w*|m[äa]dchen|"
    r"spieler\w*|gesicht\w*|h[äa]nde?|finger\w*|arme?|beine?|auge\w*|k[öo]rper\w*|statue\w*|"
    r"figur\w*|schrift\w*|buchstabe\w*|wort|w[öo]rter\w*|schild\w*|untertitel\w*|titel\w*)\b",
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
    mode: Literal["cover", "metaphor"] = "cover"


class CutawayPromptOutput(BaseModel):
    prompt: str = Field(default="", max_length=MAX_PROMPT_CHARS)
    pitch: str = Field(default="", max_length=MAX_PITCH_CHARS)


class Joke(NamedTuple):
    """A visual joke ready to offer: the prompt fal gets and the sentence she reviews."""

    prompt: str
    pitch: str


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


def _shows_someone_or_writing(text: str, *, pitch: bool = False) -> bool:
    kept = _NEGATED_LIST.sub(" ", text)
    elsewhere = pitch and _SHOWN_ELSEWHERE.search(kept)
    return bool(_SHOWN.search(kept) or elsewhere or _NAMED.search(kept))


def joke_for(quote: str, written: str | None, pitch: str | None, language: str = "") -> Joke | None:
    """The metaphor, or None when it names a title, a logo or a real person, or shows anyone or
    any writing. She reviews what fal gets in her language: the prompt itself in English, else the
    pitch, which passes the same checks; a pitch that fails them is no joke."""
    cleaned = sanitize_prompt(written or "", quote)
    if not cleaned or _shows_someone_or_writing(cleaned):
        return None
    if language in ("", "en") or language.startswith("en-"):
        return Joke(cleaned, cleaned)
    told = " ".join((pitch or "").split())[:MAX_PITCH_CHARS]
    if not told or _shows_someone_or_writing(told, pitch=True):
        return None
    return Joke(cleaned, told)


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
            "cutaway_metaphor" if input.mode == "metaphor" else "cutaway_prompt",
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
        pitch = data.get("pitch")
        return CutawayPromptOutput(
            prompt=" ".join(prompt.split())[:MAX_PROMPT_CHARS],
            pitch=" ".join(pitch.split())[:MAX_PITCH_CHARS] if isinstance(pitch, str) else "",
        )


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


def write_joke(
    *,
    quote: str,
    idea: str = "",
    language: str = "",
    creator_id: str | None = None,
    client: Any = None,
) -> Joke | None:
    """One metaphor call, checked, or None. Never raises into the offer path."""
    from app.agents._model_client import default_client  # noqa: PLC0415
    from app.agents._runtime import RunContext  # noqa: PLC0415

    try:
        agent = CutawayPromptAgent(client or default_client())
        output = agent.run(
            CutawayPromptInput(quote=quote, idea=idea, language=language, mode="metaphor"),
            ctx=RunContext(creator_id=creator_id),
        )
        return joke_for(quote, output.prompt, output.pitch, language)
    except Exception:  # noqa: BLE001 - no joke is offered; the chat says so
        return None
