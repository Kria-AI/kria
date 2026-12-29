"""Choose a generated effect, model and prompt from the creator's footage (KRI-1820).

Text only. Suggestions never quote, submit or spend. The versioned registry holds the
eleven prototype endpoints, required inputs, settings and prompt templates from
"fal model routing and 11 tested prompts · v1". A proposal names the intent, source
IDs, time range, visual connection, editable fields, style, duration, template
version, resolved input and a safe fallback.

Live exposure stays behind ``GENERATED_CUTAWAYS_ENABLED``. Paid fal jobs remain
KRI-1818; this module refuses unsupported combinations before any quote.

Access per effect and the reasons a refusal names (KRI-1834) are here too, beside the registry:
docs/pipelines/generated-media-fal.md, "Per-effect access and reasons".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Literal

TEMPLATE_VERSION = "fal-effect-routing.v1"
KRIA_ASPECT_RATIO = "9:16"

HAPPY_WAN_I2V = "alibaba/happy-wan/image-to-video"
HAPPY_WAN_EDIT = "alibaba/happy-wan/edit-video"
HAPPY_WAN_PRIME_T2V = "alibaba/happy-wan/prime/text-to-video"
ELEVENLABS_MUSIC = "elevenlabs/music/v2.5"

PLANNER_INSTRUCTION = (
    "Choose one meaningful moment grounded in the supplied footage or words. "
    "Return its source references, why the connection works, the editable parts, "
    "the treatment and a safe fallback. Prefer a native edit. If evidence is weak, "
    "return no effect. Do not submit a job."
)

EDITABLE_LAYERS = frozenset(
    {
        "title",
        "subtitle",
        "captions",
        "location_tag",
        "pitch_path",
        "numeric_value",
        "voice",
        "music_mix",
        "timing",
        "crop",
        "native_transition",
    }
)

NATIVE_GRAPHIC_KINDS = frozenset({"name", "value", "path", "score", "diagram", "typography"})

_PLACEHOLDER = re.compile(r"\{[A-Za-z0-9_]+\}|\[[A-Z][^\[\]]{0,80}\]")
_FIXTURE_URL = re.compile(r"^fixture://cleared/[A-Za-z0-9._/-]+$")

Intent = Literal[
    "transition",
    "cutaway",
    "intro",
    "instrumental",
    "exact_data",
    "factual_event",
    "native",
]
Evidence = Literal["strong", "weak"]
FallbackKind = Literal[
    "source_edit",
    "native_transition",
    "keep_speaker",
    "native_graphics",
    "retain_audio",
    "none",
]
RouteKind = Literal["generated", "native", "none"]


class UnavailableReason(StrEnum):
    """Why an effect cannot be made for this account. The app reads these names: a refusal keeps
    its code and status and adds one of them as ``reason``."""

    FEATURE_OFF = "feature_off"  # the family's flag
    NOT_INVITED = "not_invited"  # the family's account list
    NEEDS_SCENES = "needs_scenes"  # clips: the scene gate a full-screen clip needs
    EFFECT_OFF = "effect_off"  # GENERATED_EFFECTS_ENABLED_IDS
    UPDATE_APP = "update_app"  # this build cannot draw it; told only when every gate above is open
    BUDGET_OUT = "budget_out"  # a fal budget or the most one request may cost
    DAILY_LIMIT = "daily_limit"  # AI_FAL_DAILY_TAKES_PER_USER


class EffectRoutingRefused(ValueError):
    """``code`` is stable for callers. Suggestions never spend after a refusal."""

    def __init__(self, code: str, message: str, reason: UnavailableReason | None = None) -> None:
        self.code = code
        self.reason = reason
        super().__init__(message)


@dataclass(frozen=True)
class EffectSpec:
    effect_id: str
    slug: str
    family: Literal["two_anchor", "illustrative", "instrumental"]
    endpoint: str
    required_inputs: tuple[str, ...]
    tested_settings: dict[str, Any]
    prompt: str
    editable_fields: tuple[str, ...]
    fallback: FallbackKind
    live_aspect_ratios: tuple[str, ...]
    tested_aspect_ratio: str | None


@dataclass(frozen=True)
class TimeRange:
    start_s: float
    end_s: float


@dataclass(frozen=True)
class EffectAsk:
    intent: Intent
    source_ids: tuple[str, ...]
    time_range: TimeRange
    visual_connection: str
    style: str
    duration_s: float
    language: str = "en"
    brief: str = ""
    spoken_words: str = ""
    evidence: Evidence = "strong"
    creator_footage_fits: bool = False
    exact_data: bool = False
    exact_data_kind: str = ""
    offered_as_factual_evidence: bool = False
    aspect_ratio: str = KRIA_ASPECT_RATIO
    requested_effect_id: str | None = None
    requested_model: str | None = None
    inputs: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class EffectProposal:
    route: RouteKind
    intent: str
    source_ids: tuple[str, ...]
    time_range: TimeRange
    visual_connection: str
    editable_fields: tuple[str, ...]
    style: str
    duration_s: float
    template_version: str
    resolved_input: dict[str, Any] | None
    fallback: dict[str, str]
    effect_id: str | None
    endpoint: str | None
    submitted: bool = False
    paid_generation: bool = False
    language: str = "en"
    brief: str = ""
    reason: str = ""


@dataclass(frozen=True)
class LayerEdit:
    layer: str
    value: str
    paid_generation: bool
    submitted: bool
    proposal: EffectProposal


def _video_settings(duration: int, aspect_ratio: str) -> dict[str, Any]:
    return {
        "duration": duration,
        "resolution": "720p",
        "aspect_ratio": aspect_ratio,
        "audio": False,
    }


# Tested prompts, word for word, from fal model routing and 11 tested prompts · v1.
_PROMPT_01 = (
    "One uninterrupted live-action FPV speed ramp. Accelerate hard forward and slightly "
    "down, aiming directly into the shadowed road tunnel under the central stone arch. "
    "Masonry rushes over the lens with strong natural radial motion blur, deep shade "
    "briefly fills the frame. Shoot out of the far end into bright daylight, now gliding "
    "forward on the sunny marina walkway in the exact end image. Smoothly decelerate. "
    "The architecture stays solid. No cuts, fades, titles or graphic effects."
)
_PROMPT_02 = (
    "Continuous impossible travel shot. Plunge straight into the blue rippling water. "
    "White bubbles streak UP past the lens and fill the frame, catching warm golden "
    "sunlight. Burst through the bubbles into open air above Cappadocia and swoop "
    "backward to reveal the hot air balloon floating in front of the camera. Ease to "
    "the exact final composition. Exhilarating speed in the middle, graceful finish. "
    "Realistic water and sunlight. No dissolves, graphics or extra objects."
)
_PROMPT_03 = (
    "A single continuous cinematic shot in Istanbul. Both ornate white iron gate leaves "
    "swing quickly apart on their side hinges exposing brilliant blue sea behind them. "
    "The camera accelerates forward through the opening, beyond the stone arch and out "
    "over the sunlit Bosphorus, slowing down at ferry deck height facing the distant "
    "waterfront and Galata Tower in the final image. The stone arch remains rigid. "
    "Realistic perspective, fast parallax, no cuts or dissolve."
)
_PROMPT_04 = (
    "An impossible optical match cut in one continuous camera move. Punch in very quickly "
    "toward the small round clock face near the top of the tower, centering it as it gets "
    "huge. A warm amber sun glint expands across the whole lens for a brief instant. Pull "
    "rapidly back from that same glowing golden disc, now the setting sun on the horizon "
    "beyond the sea, easing to a stop in the exact end frame. Photographic realism, smooth "
    "speed ramp. No crossfade, invented text or overlays."
)
_PROMPT_05 = (
    "Continuous fast upward FPV flight through clouds of red smoke over silhouettes of "
    "football fans. The red fog swallows the entire lens for a beat. Blinding white "
    "stadium floodlights shine through the thinning crimson mist, revealing the vast "
    "night football pitch of the last frame. Settle gently into the exact end shot. "
    "Hyperreal cinematic sports documentary, one speed ramp, no hard cuts, no graphics."
)
_PROMPT_06 = (
    "Single continuous macro camera push through the middle of the zero on the fan's "
    "number 10 football shirt. Thread and yellow and dark navy woven fabric fill frame "
    "for a beat, the hole in the zero is an opening onto the green pitch, burst through "
    "it and glide inside the football stadium over the crowd. End on the supplied stadium "
    "view. Extreme parallax, natural motion blur, no cuts, no added graphics."
)
_PROMPT_07 = (
    "Dreamlike Lisbon food travel film, a playful continuous transition. A very fast "
    "dolly push towards the round headlamp on the red tram, the bright circle blooms out "
    "into swirls of delicious vanilla gelato filling frame. Pull back from a macro view "
    "of these creamy white folds to land on the exact ice cream in a hand in the final "
    "frame. Elegant smooth analog film camera, no cuts, no added text or graphics."
)
_PROMPT_08 = (
    "A magical handcrafted Portuguese travel postcard. Zoom straight into the creamy "
    "white gelato, the white surface turns into glossy ivory ceramic hand-painted with "
    "intricate cobalt blue Portuguese azulejo tiles. The blue brush lines form the "
    "outlines of a Lisbon street in perspective. Camera travels into the painting until "
    "it seamlessly becomes the real street in the final image. Playful and very fluid. "
    "No cuts, no titles."
)
_PROMPT_09 = (
    "High-end football boot commercial. Extreme close up tracking sideways at turf level "
    "in a midnight navy floodlit stadium. Only two shins in dark socks and neon citron "
    "football boots below knee, controlling a single white and black football on "
    "dew-soaked real green grass. One clean decisive outside-foot dribble to the right "
    "launches the ball out of frame, wet turf sprays in beautiful ultra slow motion. "
    "Tight focus, rich blacks and silver backlight. One shot. Anonymous athlete, no "
    "faces, no logos or text."
)
_PROMPT_10 = (
    "Top down locked camera. Surreal miniature practical sports design on a dark midnight "
    "navy slate table. A perfect little anatomical human brain sculpture entirely covered "
    "in vivid short green football pitch grass. Timelapse: bright blades of fresh grass "
    "sprout rapidly upwards and thicken on the folds of this little grass brain. White "
    "center circle and halfway line painted on the grass. Hard side light casts a long "
    "shadow, refined editorial product photography. Object centered, fills 65 percent of "
    "frame width. A playful metaphor, no flesh, no people, no words, no typography."
)
_PROMPT_11 = (
    "36 second instrumental stadium anthem for an away fans match-day short film in "
    "London. EXACTLY 120 BPM in 4/4 steady throughout. Start immediately with a sharp "
    "string ostinato, huge stomping terrace drums and a modern punchy breakbeat with "
    "muscular sub bass. At 8 seconds drop into a swaggering bass riff, at 20 seconds "
    "introduce an uplifting grand orchestral countermelody on strings over drum breaks. "
    "Big decisive final hit at second 35, short decay. Dry, close, gritty, stylish UK "
    "sports film, large dynamic contrasts. No vocals or chanting."
)

FAMILY_TEMPLATES = {
    "two_anchor": (
        "{medium_and_style}. Move into {anchor_a_detail}. {texture_or_motion} fills the "
        "frame and forms {anchor_b_geometry}. Travel through it and settle into the "
        "supplied end frame. {pace}. Continuous shot, no titles or added lettering."
    ),
    "illustrative": (
        "{shot_and_lens}. {subject} performs {action} in {setting}. {lighting_and_palette}. "
        "{framing_and_negative_space}. One continuous shot. No text, logos or identifiable "
        "people."
    ),
    "instrumental": (
        "{length} instrumental, {mood}, {tempo_target}, {instrumentation}. At {change_at} "
        "introduce {change}. End at {end_at}. No vocals."
    ),
}

_TWO_ANCHOR_INPUTS = ("prompt", "start_image_url", "end_image_url")
_T2V_INPUTS = ("prompt",)
_MUSIC_INPUTS = ("prompt",)
_TWO_ANCHOR_EDITABLE = ("timing", "crop", "native_transition", "title", "captions")
_ILLUSTRATIVE_EDITABLE = ("timing", "captions", "voice", "title")
_MUSIC_EDITABLE = ("music_mix", "timing", "voice")

EFFECTS: dict[str, EffectSpec] = {
    "01": EffectSpec(
        "01",
        "arch-to-marina",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(2, "9:16"),
        _PROMPT_01,
        _TWO_ANCHOR_EDITABLE,
        "native_transition",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "02": EffectSpec(
        "02",
        "water-to-balloon",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(2, "9:16"),
        _PROMPT_02,
        _TWO_ANCHOR_EDITABLE,
        "native_transition",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "03": EffectSpec(
        "03",
        "palace-to-bosphorus",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(2, "9:16"),
        _PROMPT_03,
        _TWO_ANCHOR_EDITABLE,
        "native_transition",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "04": EffectSpec(
        "04",
        "clock-to-sunset",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(2, "9:16"),
        _PROMPT_04,
        _TWO_ANCHOR_EDITABLE,
        "native_transition",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "05": EffectSpec(
        "05",
        "crowd-smoke-to-stadium",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(2, "9:16"),
        _PROMPT_05,
        _TWO_ANCHOR_EDITABLE,
        "source_edit",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "06": EffectSpec(
        "06",
        "shirt-to-stadium",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(2, "9:16"),
        _PROMPT_06,
        _TWO_ANCHOR_EDITABLE,
        "native_transition",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "07": EffectSpec(
        "07",
        "tram-to-gelato",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(2, "16:9"),
        _PROMPT_07,
        _TWO_ANCHOR_EDITABLE,
        "source_edit",
        (KRIA_ASPECT_RATIO,),
        "16:9",
    ),
    "08": EffectSpec(
        "08",
        "lisbon-illustrated-intro",
        "two_anchor",
        HAPPY_WAN_I2V,
        _TWO_ANCHOR_INPUTS,
        _video_settings(3, "16:9"),
        _PROMPT_08,
        ("title", "subtitle", "location_tag", "timing", "crop"),
        "native_graphics",
        (KRIA_ASPECT_RATIO,),
        "16:9",
    ),
    "09": EffectSpec(
        "09",
        "anonymous-dribble",
        "illustrative",
        HAPPY_WAN_PRIME_T2V,
        _T2V_INPUTS,
        _video_settings(3, "9:16"),
        _PROMPT_09,
        _ILLUSTRATIVE_EDITABLE,
        "keep_speaker",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "10": EffectSpec(
        "10",
        "grass-brain",
        "illustrative",
        HAPPY_WAN_PRIME_T2V,
        _T2V_INPUTS,
        _video_settings(2, "9:16"),
        _PROMPT_10,
        _ILLUSTRATIVE_EDITABLE,
        "keep_speaker",
        (KRIA_ASPECT_RATIO,),
        "9:16",
    ),
    "11": EffectSpec(
        "11",
        "london-away-score",
        "instrumental",
        ELEVENLABS_MUSIC,
        _MUSIC_INPUTS,
        {
            "music_length_ms": 36000,
            "force_instrumental": True,
            "output_format": "mp3_44100_192",
        },
        _PROMPT_11,
        _MUSIC_EDITABLE,
        "retain_audio",
        (),
        None,
    ),
}

_INTENT_DEFAULT_EFFECT = {
    "transition": "01",
    "intro": "08",
    "cutaway": "09",
    "instrumental": "11",
}


def registry() -> dict[str, EffectSpec]:
    return dict(EFFECTS)


def effect_spec(effect_id: str) -> EffectSpec:
    try:
        return EFFECTS[effect_id]
    except KeyError as exc:
        raise EffectRoutingRefused("unknown_effect", "This effect is not in the registry") from exc


def _fallback(kind: FallbackKind, language: str) -> dict[str, str]:
    copy = {
        "source_edit": (
            "Keep the original cut.",
            "Orijinal kesimi koru.",
        ),
        "native_transition": (
            "Use a native transition between the two shots.",
            "İki çekim arasında yerel bir geçiş kullan.",
        ),
        "keep_speaker": (
            "Keep the speaker on screen, or use a structured graphic.",
            "Konuşmacıyı ekranda tut veya yapılandırılmış bir grafik kullan.",
        ),
        "native_graphics": (
            "Draw the name, value or path with native graphics.",
            "Adı, değeri veya yolu yerel grafiklerle çiz.",
        ),
        "retain_audio": (
            "Keep the creator's own audio.",
            "İçerik sahibinin kendi sesini koru.",
        ),
        "none": (
            "Return no effect.",
            "Efekt önerme.",
        ),
    }
    en, tr = copy[kind]
    return {"kind": kind, "reason": tr if language == "tr" else en}


def _reason(language: str, *, en: str, tr: str) -> str:
    return tr if language == "tr" else en


def _contains_placeholder(value: object) -> bool:
    if isinstance(value, str):
        return bool(_PLACEHOLDER.search(value))
    if isinstance(value, Mapping):
        return any(_contains_placeholder(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_placeholder(item) for item in value)
    return False


def _require_fixture_url(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EffectRoutingRefused("missing_input", f"{field} is required")
    if _contains_placeholder(value):
        raise EffectRoutingRefused("unbound_placeholder", f"{field} still holds a placeholder")
    if not _FIXTURE_URL.match(value) and not value.startswith("https://"):
        raise EffectRoutingRefused("invalid_input", f"{field} is not a usable image reference")
    return value


def bind_tested_request(effect_id: str, fixtures: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve one of the 11 tested requests. Placeholders must already be cleared fixtures."""
    spec = effect_spec(effect_id)
    bound = dict(fixtures.get(effect_id) or fixtures)
    payload: dict[str, Any] = {"prompt": spec.prompt, **spec.tested_settings}
    if spec.family == "two_anchor":
        payload["start_image_url"] = _require_fixture_url(
            bound.get("start_image_url"), "start_image_url"
        )
        payload["end_image_url"] = _require_fixture_url(bound.get("end_image_url"), "end_image_url")
    missing = [name for name in spec.required_inputs if not payload.get(name)]
    if missing:
        raise EffectRoutingRefused("missing_input", f"Missing {', '.join(missing)}")
    if _contains_placeholder(payload):
        raise EffectRoutingRefused("unbound_placeholder", "A placeholder is still unbound")
    return {
        "effect_id": spec.effect_id,
        "template_version": TEMPLATE_VERSION,
        "endpoint": spec.endpoint,
        "required_inputs": list(spec.required_inputs),
        "settings": dict(spec.tested_settings),
        "resolved_input": payload,
    }


def validate_before_quote(
    *,
    endpoint: str,
    payload: Mapping[str, Any],
    aspect_ratio: str | None = None,
    effect_id: str | None = None,
) -> None:
    """Refuse unsupported combinations. Never quotes and never substitutes a model."""
    spec = effect_spec(effect_id) if effect_id else None
    if spec is not None and endpoint != spec.endpoint:
        raise EffectRoutingRefused(
            "model_mismatch",
            "The requested model is not the registry model for this effect",
        )
    known = {item.endpoint for item in EFFECTS.values()}
    if endpoint not in known:
        raise EffectRoutingRefused("unknown_model", "This model is not in the registry")
    if spec is None:
        spec = next(item for item in EFFECTS.values() if item.endpoint == endpoint)
    missing = [name for name in spec.required_inputs if not payload.get(name)]
    if spec.family == "two_anchor":
        for field in ("start_image_url", "end_image_url"):
            if not payload.get(field):
                missing.append(field)
    if missing:
        raise EffectRoutingRefused("missing_input", f"Missing {', '.join(dict.fromkeys(missing))}")
    if _contains_placeholder(payload):
        raise EffectRoutingRefused("unbound_placeholder", "A placeholder is still unbound")
    if spec.family != "instrumental":
        ratio = aspect_ratio or str(payload.get("aspect_ratio") or "")
        if ratio not in spec.live_aspect_ratios:
            raise EffectRoutingRefused(
                "unsupported_aspect_ratio",
                "This aspect ratio is not supported for a Kria effect",
            )
        if payload.get("audio") is not False:
            raise EffectRoutingRefused("unsupported_input", "Generated video stays silent")
        if payload.get("resolution") != "720p":
            raise EffectRoutingRefused("unsupported_input", "Only 720p is registered")
    elif payload.get("force_instrumental") is not True:
        raise EffectRoutingRefused("unsupported_input", "The score must stay instrumental")


def _choose_effect(ask: EffectAsk) -> EffectSpec:
    if ask.requested_effect_id:
        spec = effect_spec(ask.requested_effect_id)
    elif ask.intent in _INTENT_DEFAULT_EFFECT:
        spec = effect_spec(_INTENT_DEFAULT_EFFECT[ask.intent])
        if ask.intent == "cutaway" and "joke" in ask.brief.lower():
            spec = effect_spec("10")
        if ask.intent == "cutaway" and "şaka" in ask.brief.lower():
            spec = effect_spec("10")
    else:
        raise EffectRoutingRefused("no_effect", "No generated effect fits this ask")
    if ask.requested_model and ask.requested_model != spec.endpoint:
        raise EffectRoutingRefused(
            "model_mismatch",
            "The requested model is not the registry model for this effect",
        )
    return spec


def _native_proposal(ask: EffectAsk, *, route: RouteKind, fallback: FallbackKind, reason: str):
    return EffectProposal(
        route=route,
        intent=ask.intent,
        source_ids=ask.source_ids,
        time_range=ask.time_range,
        visual_connection=ask.visual_connection,
        editable_fields=tuple(sorted(EDITABLE_LAYERS)),
        style=ask.style,
        duration_s=ask.duration_s,
        template_version=TEMPLATE_VERSION,
        resolved_input=None,
        fallback=_fallback(fallback, ask.language),
        effect_id=None,
        endpoint=None,
        language=ask.language,
        brief=ask.brief,
        reason=reason,
    )


def propose_effect(ask: EffectAsk, fixtures: Mapping[str, Any] | None = None) -> EffectProposal:
    """Return a validated proposal. Never submits a job or quotes a price."""
    if ask.time_range.end_s < ask.time_range.start_s:
        raise EffectRoutingRefused("invalid_input", "The time range ends before it starts")
    if ask.creator_footage_fits:
        return _native_proposal(
            ask,
            route="native",
            fallback="source_edit",
            reason=_reason(
                ask.language,
                en="Creator footage already covers this moment.",
                tr="Bu anı içerik sahibinin görüntüsü zaten karşılıyor.",
            ),
        )
    if ask.exact_data or ask.exact_data_kind in NATIVE_GRAPHIC_KINDS or ask.intent == "exact_data":
        return _native_proposal(
            ask,
            route="native",
            fallback="native_graphics",
            reason=_reason(
                ask.language,
                en="Exact names, values and paths stay in native graphics.",
                tr="Kesin adlar, değerler ve yollar yerel grafiklerde kalır.",
            ),
        )
    if ask.offered_as_factual_evidence or ask.intent == "factual_event":
        return _native_proposal(
            ask,
            route="none",
            fallback="source_edit",
            reason=_reason(
                ask.language,
                en="A generated depiction cannot stand as evidence of an actual event.",
                tr="Üretilmiş bir görüntü gerçek bir olayın kanıtı olamaz.",
            ),
        )
    if ask.evidence == "weak" or ask.intent == "native":
        return _native_proposal(
            ask,
            route="none",
            fallback="none",
            reason=_reason(
                ask.language,
                en="The anchors are too weak, so the original cut stays.",
                tr="Bağlantılar zayıf, bu yüzden orijinal kesim kalır.",
            ),
        )

    spec = _choose_effect(ask)
    bound = dict(ask.inputs or {})
    if fixtures:
        bound = {**dict(fixtures.get(spec.effect_id) or {}), **bound}
    payload: dict[str, Any] = {"prompt": spec.prompt, **spec.tested_settings}
    if spec.family != "instrumental":
        payload["aspect_ratio"] = ask.aspect_ratio
        payload["duration"] = (
            int(ask.duration_s) if ask.duration_s in (2, 3) else payload["duration"]
        )
    if spec.family == "two_anchor":
        payload["start_image_url"] = bound.get("start_image_url")
        payload["end_image_url"] = bound.get("end_image_url")
    validate_before_quote(
        endpoint=spec.endpoint,
        payload=payload,
        aspect_ratio=ask.aspect_ratio if spec.family != "instrumental" else None,
        effect_id=spec.effect_id,
    )
    duration_s = (
        payload["music_length_ms"] / 1000 if spec.family == "instrumental" else payload["duration"]
    )
    return EffectProposal(
        route="generated",
        intent=ask.intent,
        source_ids=ask.source_ids,
        time_range=ask.time_range,
        visual_connection=ask.visual_connection,
        editable_fields=spec.editable_fields,
        style=ask.style,
        duration_s=float(duration_s),
        template_version=TEMPLATE_VERSION,
        resolved_input={"endpoint": spec.endpoint, "payload": payload},
        fallback=_fallback(spec.fallback, ask.language),
        effect_id=spec.effect_id,
        endpoint=spec.endpoint,
        language=ask.language,
        brief=ask.brief,
        reason=_reason(
            ask.language,
            en="The supplied frames or words support this treatment.",
            tr="Verilen kareler veya sözler bu işlemi destekliyor.",
        ),
    )


def edit_brief(
    proposal: EffectProposal,
    brief: str,
    *,
    ask: EffectAsk,
    fixtures: Mapping[str, Any] | None = None,
) -> EffectProposal:
    """Editing the brief updates the proposal only. Nothing is submitted."""
    updated = propose_effect(replace(ask, brief=brief), fixtures)
    return replace(updated, submitted=False, paid_generation=False, brief=brief)


def edit_layer(proposal: EffectProposal, layer: str, value: str) -> LayerEdit:
    """Changing an editable layer bypasses paid generation."""
    if layer not in EDITABLE_LAYERS and layer not in proposal.editable_fields:
        raise EffectRoutingRefused("unknown_layer", "This layer is not editable")
    native = replace(
        proposal,
        route="native",
        paid_generation=False,
        submitted=False,
        resolved_input=proposal.resolved_input,
        reason=f"Edited {layer} without a new generation.",
    )
    return LayerEdit(
        layer=layer,
        value=value,
        paid_generation=False,
        submitted=False,
        proposal=native,
    )


def persist_proposal_result(result: Mapping[str, Any], proposal: EffectProposal) -> dict[str, Any]:
    """Keep template version and resolved input with the result record."""
    stamped = dict(result)
    stamped["template_version"] = proposal.template_version
    stamped["resolved_input"] = proposal.resolved_input
    stamped["endpoint"] = proposal.endpoint
    stamped["effect_id"] = proposal.effect_id
    stamped["fallback"] = proposal.fallback
    return stamped


def family_unavailable(user_id: object, family: str) -> UnavailableReason | None:
    """The family's flag, then its account list: 01 to 10 are clips, 11 the instrumental."""
    from app.config import settings

    name = "instrumentals" if family == "instrumental" else "cutaways"
    if not getattr(settings, f"generated_{name}_enabled"):
        return UnavailableReason.FEATURE_OFF
    if not getattr(settings, f"generated_{name}_for")(user_id):
        return UnavailableReason.NOT_INVITED
    return None


def listed(effect_ids: Iterable[str]) -> UnavailableReason | None:
    """``EFFECT_OFF`` unless GENERATED_EFFECTS_ENABLED_IDS allows one of ``effect_ids``."""
    from app.config import settings

    if any(map(settings.generated_effect_enabled, effect_ids)):
        return None
    return UnavailableReason.EFFECT_OFF


def budget_reason(ledger_refusal: Mapping[str, Any] | None) -> UnavailableReason:
    """A ``budget_unavailable`` refusal, by the ledger scope that refused it."""
    from app.services.ai_cost_control import FAL_DAILY_SCOPE

    scope = (ledger_refusal or {}).get("scope")
    return (
        UnavailableReason.DAILY_LIMIT if scope == FAL_DAILY_SCOPE else UnavailableReason.BUDGET_OUT
    )


def suggest_effect(
    user_id: object,
    ask: EffectAsk,
    fixtures: Mapping[str, Any] | None = None,
) -> EffectProposal:
    """Live suggestion gate. Off accounts get no proposal and nothing is spent. Every suggestion
    stays behind the clip flag; the effect it proposes must also be listed."""
    reason = family_unavailable(user_id, "illustrative")
    if reason is None:
        proposal = propose_effect(ask, fixtures)
        if proposal.effect_id is None:
            return proposal
        reason = listed([proposal.effect_id])
        if reason is None:
            return proposal
    raise EffectRoutingRefused("unavailable", "Generated effects are not available", reason)
