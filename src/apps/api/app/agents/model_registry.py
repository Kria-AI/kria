"""The one table of model facts: provider, thinking levels, the degrade ladder and token price.

Every module that needs a fact about a model reads it here, and no other module spells a
non-Gemini model name (``tests/agents/test_model_registry_sentinel.py``). A name resolves to
the registered entry it starts with, longest first, so a provider-reported version such as
``gemini-3.1-pro-preview-0915`` or a dated snapshot keeps its family's price. An unregistered
``gemini`` name gets the most expensive Google rate, so a new alias cannot under-reserve.
Requested non-Google models must match their entry exactly (``exact_spec``).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, NamedTuple

Provider = Literal["google", "openai", "anthropic"]

SOL = "gpt-6.1-sol"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
# Registered 2027-01-02. Luna runs the brief extractor; no default uses the others yet.
SOL_62 = "gpt-6.2-sol"
LUNA = "gpt-6-luna"
SONNET_56 = "claude-sonnet-5-6"
OPUS_56 = "claude-opus-5-6"
HAIKU = "claude-haiku-5-5"

# Named here so no other module spells them. Whisper and the generated-media models settle a
# fixed or per-minute cost instead of token rates; ``audio_minute_usd`` prices Whisper. The
# caption correction and translation default is a registered token-priced text model.
WHISPER = "whisper-1"
CAPTION_CORRECTION = "gpt-4o"
IMAGE_MODEL = "gpt-image-2.5-sunburst"
NARRATION_MODEL = "gpt-realtime-2.1-mini"

# Every thinking-level word any provider uses, lightest first.
_EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max")


class Rates(NamedTuple):
    """USD per one million tokens."""

    input: Decimal
    output: Decimal
    cached: Decimal


@dataclass(frozen=True, slots=True)
class TokenPrice:
    standard: Rates
    # (prompt tokens above which, the rates then).
    long_context: tuple[int, Rates] | None = None
    # (uncached, cached) rates that replace the text input rates for audio prompt tokens.
    audio_input: tuple[Decimal, Decimal] | None = None
    # Replaces the output rate for video output tokens.
    video_output: Decimal | None = None
    # (5-minute, 1-hour) TTL cache-write rates added on top of the input rate.
    cache_write_surcharge: tuple[Decimal, Decimal] | None = None
    # The same two rates once ``long_context`` applies; None = the standard surcharge.
    long_cache_write_surcharge: tuple[Decimal, Decimal] | None = None
    # USD per grounded search request (charged at the paid tier even when free quota exists).
    grounded_search_usd: Decimal | None = None

    def rates(self, prompt_tokens: int) -> Rates:
        if self.long_context is not None and prompt_tokens > self.long_context[0]:
            return self.long_context[1]
        return self.standard

    def write_surcharge(self, prompt_tokens: int) -> tuple[Decimal, Decimal] | None:
        if (
            self.long_cache_write_surcharge is not None
            and self.long_context is not None
            and prompt_tokens > self.long_context[0]
        ):
            return self.long_cache_write_surcharge
        return self.cache_write_surcharge


@dataclass(frozen=True, slots=True)
class ModelSpec:
    name: str
    provider: Provider
    # Thinking levels the provider accepts; empty = the model takes no named level.
    efforts: tuple[str, ...]
    # Heaviest to lightest. A provider deadline steps one rung down on the same model; an
    # output truncation, and a fallback model after a deadline, run on the last rung.
    effort_ladder: tuple[str, ...]
    price: TokenPrice
    # Accepts the runtime's uploaded-media reference (a Gemini File API URI).
    supports_media: bool
    # Read by typed tool calling (KRI-1393).
    supports_tools: bool


def _r(i: str, o: str, c: str) -> Rates:
    return Rates(Decimal(i), Decimal(o), Decimal(c))


# USD per minute of audio, for models billed by duration. Not in ``_SPECS``: an entry there
# would route Whisper to the text providers (``provider_of``), and it takes audio, not a prompt.
# OpenAI's Whisper page, verified 2026-10-11.
_AUDIO_MINUTE_USD = {WHISPER: Decimal("0.006")}

_GOOGLE_CEILING = TokenPrice(_r("4.00", "18.00", "0.40"))
_GEMINI3_EFFORTS = ("minimal", "low", "medium", "high")
_GEMINI3_LADDER = ("high", "medium", "low")
_GROUNDED = Decimal("0.035")


_ANTHROPIC_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _text(
    name: str,
    provider: Provider,
    price: TokenPrice,
    efforts: tuple[str, ...] = _ANTHROPIC_EFFORTS,
) -> ModelSpec:
    return ModelSpec(name, provider, efforts, tuple(reversed(efforts)), price, False, True)


def _w(short: str, long: str) -> tuple[Decimal, Decimal]:
    return Decimal(short), Decimal(long)


def _gemini3(name: str, price: TokenPrice, efforts: tuple[str, ...] = _GEMINI3_EFFORTS):
    return ModelSpec(name, "google", efforts, _GEMINI3_LADDER, price, True, True)


def _gemini(name: str, price: TokenPrice, *, tools: bool = True) -> ModelSpec:
    return ModelSpec(name, "google", (), (), price, True, tools)


# Gemini rates: the official Developer API paid tier, 2026-09-04. 3.6 and 3.8 Flash were re-read
# on 2027-01-02, when their introductory rate had ended. 3.7 Flash is deprecated and off the
# price page: Google routes it to 3.8, so it carries 3.8's rate (its own is not published).
# OpenAI and Anthropic rates: the providers' price pages, 2026-11-02. gpt-4o ($2.50 / $10.00 /
# $1.25 cached per million tokens) is the published list rate, added 2026-11-13 and still to be
# confirmed against the price page; reservations for it carry ``openai_metering.PRICE_VERSION``,
# so the intent-review preregistration that pins ``ai_cost_control.PRICE_VERSION`` stays valid.
# A change to a rate already here needs a new ``ai_cost_control.price_version_for_model`` table
# version (Gemini has its own).
_FLASH_2027 = TokenPrice(_r("1.50", "7.50", "0.15"))
# OpenAI and Anthropic price and model pages, 2027-01-02, versioned apart from the older rows
# (``ai_cost_control.price_version_for_model``). OpenAI publishes no accepted-effort list for
# gpt-6.2-sol beyond refusing "none"; the four registered here were each accepted by a live call.
# Luna also takes "none", which no agent asks for. Cache surcharges are (5 min or 30 min, 1 h or
# 12 h).
MODELS_2027_01 = frozenset({SOL_62, LUNA, SONNET_56, OPUS_56, HAIKU})
_SPECS = (
    _text(
        SOL_62,
        "openai",
        TokenPrice(
            _r("2", "10", ".10"),
            long_context=(272_000, _r("4", "15", ".20")),
            cache_write_surcharge=_w(".5", "3"),
            long_cache_write_surcharge=_w("1", "6"),
            grounded_search_usd=Decimal(".01"),
        ),
        efforts=("low", "medium", "high", "xhigh"),
    ),
    _text(
        LUNA,
        "openai",
        TokenPrice(
            _r(".10", ".50", ".01"),
            long_context=(272_000, _r(".20", ".75", ".02")),
            cache_write_surcharge=_w(".025", ".15"),
            long_cache_write_surcharge=_w(".05", ".30"),
            grounded_search_usd=Decimal(".01"),
        ),
    ),
    _text(
        SONNET_56,
        "anthropic",
        TokenPrice(_r("2", "10", ".10"), cache_write_surcharge=_w(".5", "2")),
    ),
    _text(
        OPUS_56,
        "anthropic",
        TokenPrice(_r("4", "20", ".20"), cache_write_surcharge=_w("1", "4")),
    ),
    _text(
        HAIKU,
        "anthropic",
        TokenPrice(
            _r(".10", ".50", ".01"),
            long_context=(100_000, _r(".50", "2.50", ".05")),
            cache_write_surcharge=_w(".025", ".10"),
            long_cache_write_surcharge=_w(".125", ".50"),
        ),
    ),
    ModelSpec(
        SOL,
        "openai",
        ("low", "medium", "high", "xhigh"),
        ("xhigh", "high", "medium", "low"),
        TokenPrice(
            _r("2", "10", ".10"),
            long_context=(272_000, _r("4", "15", ".20")),
            grounded_search_usd=Decimal(".01"),
        ),
        supports_media=False,
        supports_tools=True,
    ),
    ModelSpec(
        SONNET,
        "anthropic",
        ("low", "medium", "high", "xhigh", "max"),
        ("max", "xhigh", "high", "medium", "low"),
        TokenPrice(_r("2", "10", ".10"), cache_write_surcharge=(Decimal(".5"), Decimal("2"))),
        supports_media=False,
        supports_tools=True,
    ),
    # Anthropic standard API pricing, verified 2026-12-06. Cache writes add to base input.
    ModelSpec(
        OPUS,
        "anthropic",
        ("low", "medium", "high", "xhigh", "max"),
        ("max", "xhigh", "high", "medium", "low"),
        TokenPrice(_r("4", "20", ".20"), cache_write_surcharge=(Decimal("1"), Decimal("4"))),
        supports_media=False,
        supports_tools=True,
    ),
    ModelSpec(
        CAPTION_CORRECTION,
        "openai",
        (),
        (),
        TokenPrice(_r("2.50", "10.00", "1.25")),
        supports_media=False,
        supports_tools=False,
    ),
    _gemini3(
        "gemini-3.1-pro",
        TokenPrice(
            _r("2.00", "12.00", "0.20"), long_context=(200_000, _r("4.00", "18.00", "0.40"))
        ),
        efforts=("low", "medium", "high"),
    ),
    _gemini3("gemini-3.8-flash", _FLASH_2027, efforts=("low", "medium", "high")),
    _gemini3("gemini-3.7-flash", _FLASH_2027, efforts=("low", "medium", "high")),
    _gemini3("gemini-3.6-flash", _FLASH_2027),
    _gemini3("gemini-3.5-flash", TokenPrice(_r("1.50", "9.00", "0.15"))),
    # Google Developer API Standard, verified 2026-11-29. Audio uses the same rates.
    _gemini3("gemini-3.5-flash-lite", TokenPrice(_r("0.30", "2.50", "0.03"))),
    _gemini3("gemini-3-flash", TokenPrice(_r("0.50", "3.00", "0.05"))),
    _gemini3("gemini-3", _GOOGLE_CEILING),
    _gemini(
        "gemini-2.5-pro",
        TokenPrice(
            _r("1.25", "10.00", "0.125"),
            long_context=(200_000, _r("2.50", "15.00", "0.25")),
            grounded_search_usd=_GROUNDED,
        ),
    ),
    _gemini(
        "gemini-2.5-flash-lite",
        TokenPrice(
            _r("0.10", "0.40", "0.01"),
            audio_input=(Decimal("0.30"), Decimal("0.03")),
            grounded_search_usd=_GROUNDED,
        ),
    ),
    _gemini(
        "gemini-2.5-flash",
        TokenPrice(
            _r("0.30", "2.50", "0.03"),
            audio_input=(Decimal("1.00"), Decimal("0.10")),
            grounded_search_usd=_GROUNDED,
        ),
    ),
    _gemini(
        "gemini-2.5",
        TokenPrice(_GOOGLE_CEILING.standard, grounded_search_usd=_GROUNDED),
        tools=False,
    ),
    _gemini(
        "gemini-omni-flash",
        TokenPrice(_r("1.50", "9.00", "1.50"), video_output=Decimal("17.50")),
        tools=False,
    ),
    _gemini("gemini", _GOOGLE_CEILING, tools=False),
)
_BY_LENGTH = sorted(_SPECS, key=lambda spec: len(spec.name), reverse=True)


def model_spec(name: str | None) -> ModelSpec | None:
    """The entry a requested or provider-reported model name belongs to, or None."""

    lowered = (name or "").strip().lower()
    return next((spec for spec in _BY_LENGTH if lowered.startswith(spec.name)), None)


def exact_spec(name: str) -> ModelSpec | None:
    """The entry registered under exactly this name (a configured non-Google model)."""

    return next((spec for spec in _SPECS if spec.name == name), None)


# The model a non-Google Main Creator or copilot falls back to on a provider failure (KRI-1385,
# KRI-1393). Both answers are idempotent proposals, so another provider may answer after an
# outage, a spend cap or an unknown outcome at the first.
PLANNING_FALLBACK = "gemini-3.1-pro-preview"

# The model of every editor agent that answers in plain JSON with no tool-call path: the slide-post
# chat edit and its prepared executor, creation text composition, and the research writers and
# reviewer. Sonnet returned invalid JSON as the copilot in the October pilot, so these stay on
# Gemini and EDIT_COPILOT_MODEL moves only the chat turn (KRI-1384). Must be a Google model
# (tests/agents/test_copilot_model_scope.py).
JSON_COPILOT_MODEL = "gemini-3.1-pro-preview"

# New scenes, prompt changes and repairs share the same designer. The comparison CLI
# can still request the earlier models explicitly.
SCENE_DESIGNER_MODEL = OPUS
SCENE_DESIGNER_CANDIDATES = (
    SCENE_DESIGNER_MODEL,
    "gemini-3.1-pro-preview",
    "gemini-3.6-flash",
    SONNET,
    SOL,
)
# The frame check (KRI-1718) looks at three frames of a made scene through the bounded image
# transport, which sends only `_openai_vision.VISION_MODEL`.
SCENE_FRAME_CHECK_MODEL = SOL
TRANSITION_IDEAS_MODEL = SOL


def cross_provider_fallback(name: str) -> tuple[str, ...]:
    """The fallback chain a planning agent configured on ``name`` gets: none on Google."""

    return () if provider_of(name) == "google" else (PLANNING_FALLBACK,)


def audio_minute_usd(name: str) -> Decimal | None:
    """USD per audio minute for a duration-priced model (Whisper), or None."""

    return _AUDIO_MINUTE_USD.get((name or "").strip().lower())


def provider_of(name: str | None) -> Provider | None:
    spec = model_spec(name)
    return spec.provider if spec is not None else None


def light_effort(name: str) -> str | None:
    """The level an agent with a ``thinking_budget`` runs at on OpenAI or Anthropic.

    Neither takes a token budget, and without a level both would think at their default. None
    for Google, which keeps the budget, and for a model with no named levels.
    """

    spec = model_spec(name)
    if spec is None or spec.provider == "google" or not spec.effort_ladder:
        return None
    return spec.effort_ladder[-1]


def supported_effort(name: str, level: str | None) -> str | None:
    """``level`` in this model's vocabulary: unchanged when accepted, else the closest lighter one.

    A fallback model inherits the primary's configured level, which can be a word it does not
    take (Sol's "xhigh" on Gemini). A model without named levels gets ``level`` unchanged.
    """

    spec = model_spec(name)
    if level is None or spec is None or not spec.efforts:
        return level
    wanted = level.strip().lower()
    if wanted in spec.efforts:
        return wanted
    rank = _EFFORT_ORDER.index(wanted) if wanted in _EFFORT_ORDER else len(_EFFORT_ORDER)
    lighter = [e for e in spec.efforts if _EFFORT_ORDER.index(e) < rank]
    return lighter[-1] if lighter else spec.efforts[0]
