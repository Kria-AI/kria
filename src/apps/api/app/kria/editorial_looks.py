"""One set of role treatments for the optional cards and the approved phone job."""

from __future__ import annotations

import copy
import json
import logging

from app.agents._schemas.edit_format import NARRATED_EDIT_FORMATS
from app.kria.reply_language import say
from app.schemas.phone_text_style import TextStyleRule, effective_text_rule
from app.services.creator_execution_contract import requests_guided_voiceover

log = logging.getLogger(__name__)

# Keep positions automatic unless a label belongs in the margin. The existing phone
# resolver still measures the type, fits the line and protects the caption lane.
LOOKS = {
    "caption": {
        "ink": (
            ("Outlined", "Konturlu"),
            TextStyleRule(
                font_family="TikTok Sans Bold",
                color="#FFFFFF",
                stroke_width=4,
                shadow_enabled=False,
            ),
        ),
        "quiet": (
            ("Soft white", "Kırık beyaz"),
            TextStyleRule(
                font_family="Hanken Grotesk", color="#FFFCF3", stroke_width=0, shadow_enabled=True
            ),
        ),
        "space": (
            ("Around the speaker", "Konuşmacının çevresinde"),
            TextStyleRule(font_family="TikTok Sans Bold", color="#FFFFFF", stroke_width=0),
        ),
        "mixed": (
            ("Selective emphasis", "Seçici vurgu"),
            TextStyleRule(font_family="TikTok Sans Bold", color="#FFFFFF", stroke_width=0),
        ),
        "scatter": (
            ("Scattered words", "Dağınık kelimeler"),
            TextStyleRule(font_family="TikTok Sans Bold", color="#FFFFFF", stroke_width=0),
        ),
        "cascade": (
            ("Stepped lines", "Basamaklı satırlar"),
            TextStyleRule(font_family="Inter Medium", color="#FFE79B", stroke_width=0),
        ),
        "headline": (
            ("Big emphasis", "Büyük vurgu"),
            TextStyleRule(font_family="Instrument Serif", color="#FFFCF3", stroke_width=0),
        ),
        "butter": (
            ("Butter yellow", "Açık sarı"),
            TextStyleRule(
                font_family="Inter Medium", color="#FFE79B", stroke_width=1, shadow_enabled=True
            ),
        ),
    },
    "label": {
        "index": (
            ("Italic index", "İtalik liste"),
            TextStyleRule(
                font_family="Instrument Serif Italic",
                color="#FFFCF3",
                position="middle",
                shadow_enabled=True,
            ),
        ),
        "margin": (
            ("Margin note", "Kenar notu"),
            TextStyleRule(
                font_family="Patrick Hand",
                color="#FFF2B4",
                position="top_left",
                shadow_enabled=True,
            ),
        ),
        "credit": (
            ("Small credit", "Künye"),
            TextStyleRule(
                font_family="DM Sans", color="#FFFFFF", position="bottom_left", shadow_enabled=True
            ),
        ),
    },
}
PROGRESSIVE_CAPTIONS = ("mixed", "scatter", "cascade", "headline")
MOVING_CAPTIONS = ("space", *PROGRESSIVE_CAPTIONS)
KINDS = {f"{role}_look": role for role in LOOKS}


def default_key(role, strategy):
    if role == "caption":
        from app.config import settings

        if strategy.get("split_screen"):
            return "ink"
        return "mixed" if settings.caption_legibility_enabled else "quiet"
    return "index" if len(strategy.get("shot_labels") or []) > 1 else "credit"


def digest(role, strategy):
    from app.services.choice_questions import _digest

    return _digest(
        role,
        strategy.get("edit_format"),
        strategy.get("shot_labels") if role == "label" else strategy.get("caption_style") or "auto",
    )


def roles(strategy):
    if (
        (
            strategy.get("edit_format") == "subtitled"
            or strategy.get("edit_format") in NARRATED_EDIT_FORMATS
        )
        and not requests_guided_voiceover(strategy)
        and strategy.get("caption_style", "auto") == "auto"
    ):
        yield "caption"
    if strategy.get("shot_labels"):
        yield "label"


def apply_looks(stamp, strategy, *, offer_cards=True, preserve_captions=False):
    for role in roles(strategy):
        if not offer_cards and role != "caption":
            continue
        if role == "caption" and (preserve_captions or stamp.get("caption_ask")):
            continue
        requested = stamp["requested"]
        saved = stamp["preferences"]
        key = next(
            (
                answer.get("option")
                for answer in strategy.get("choice_answers") or []
                if offer_cards
                and answer.get("kind") == f"{role}_look"
                and answer.get("input_digest") == digest(role, strategy)
            ),
            None,
        )
        # Speech cadence is independent of the optional look cards. When spatial
        # sampling is unavailable, the same rhythm plays in the regular lane.
        if (
            role == "caption"
            and key is None
            and not strategy.get("split_screen")
            and not effective_text_rule(saved, requested, role)
        ):
            key = "mixed"
        if not offer_cards and key is None:
            continue
        if (
            role == "caption"
            and key in MOVING_CAPTIONS
            and not strategy.get("split_screen")
            and not effective_text_rule(saved, requested, role).get("position")
        ):
            stamp["caption_placement"] = key
        picked = key in LOOKS[role]
        rule = LOOKS[role][key if picked else default_key(role, strategy)][1].values()
        protected = effective_text_rule({} if picked else saved, requested, role)
        if (
            protected.get("automatic_font")
            or protected.get("favorite_fonts")
            or rule.get("font_family") in protected.get("excluded_fonts", [])
        ):
            rule.pop("font_family", None)
        additions = {k: v for k, v in rule.items() if k not in protected}
        if additions:
            requested.setdefault(role, {}).update(additions)


def _caption_preview(key, text, rule):
    from app.pipeline.canvas import PORTRAIT
    from app.pipeline.phone_captions import PhoneCaptionLook, _base_overlay
    from app.pipeline.portable_text_layout import compile_text_overlay
    from app.pipeline.scattered_captions import targets

    phrases = [text]
    points = [(0.5, 0.22 if key == "space" else 0.73, 56)]
    words = text.split()
    if key == "mixed" and len(words) >= 3:
        phrases = [" ".join(words[:-2]), words[-2], words[-1]]
        points = [(0.37, 0.19, 70), (0.61, 0.242, 76), (0.37, 0.305, 114)]
    elif key in PROGRESSIVE_CAPTIONS and len(words) >= 2:
        mid = len(words) // 2
        phrases = [" ".join(words[:mid]), " ".join(words[mid:])]
        points = targets(key, 0, 2)
    layers, fonts = [], {}
    for i, (phrase, (x, y, size)) in enumerate(zip(phrases, points, strict=True)):
        # Keep the fixed sample inside the card, even in longer translations.
        size = min(size, int(850 / max(len(phrase), 1)))
        x = max(0.05 + len(phrase) * size / 3300, min(0.95 - len(phrase) * size / 3300, x))
        look = PhoneCaptionLook(
            font_family=rule["font_family"],
            text_size_px=size,
            text_color=rule["color"],
            outline_px=rule["stroke_width"],
            shadow_enabled=rule.get("shadow_enabled", True),
            position_x_frac=x,
            position_y_frac=y,
            max_width_frac=min(0.84, 2 * min(x - 0.045, 0.955 - x)),
            shape_text=True,
        )
        overlay = _base_overlay({"text": phrase, "start_s": 0, "end_s": 4}, look)
        layer, font = compile_text_overlay(overlay, layer_id=f"preview-{i}", canvas=PORTRAIT)
        layers.append(layer.model_dump(mode="json", exclude_none=True))
        if font is not None:
            fonts[font.id] = font.catalog_id
    return layers, fonts


def with_look_previews(question, snapshot, strategy):
    from app.kria import text_design_ask as preview

    frame = preview._frame(snapshot)
    if not frame:
        return question
    role = KINDS[question["kind"]]
    text = (
        (strategy.get("shot_labels") or [""])[0]
        if role == "label"
        else say(en="It started right here.", tr="Her şey burada başladı.")
    )
    result = copy.deepcopy(question)
    try:
        for option in result["options"]:
            key = option["key"]
            rule = LOOKS[role][key][1].values()
            if role == "caption":
                layers, fonts = _caption_preview(key, text, rule)
            else:
                layers, fonts = preview._compiled_layers(
                    [
                        {
                            "id": "preview-label",
                            "text": text,
                            "start_s": 0,
                            "end_s": 4,
                            "role": "generative_intro",
                            "effect": "static",
                            "position": "bottom",
                            "size_px": 74,
                        }
                    ],
                    requested={role: rule},
                )
            if not layers:
                return question
            option["preview"] = {
                **frame,
                "time_s": preview._PREVIEW_TIME_S,
                "text_layers": layers,
                "fonts": fonts,
            }
    except Exception:
        log.exception("editorial_preview_failed")
        return question
    if len(json.dumps(result["options"]).encode()) > preview.MAX_PREVIEWS_BYTES:
        return question
    result["version"] = preview.PREVIEW_VERSION
    return result


def ordered_intros(looks, family):
    preferred = (
        ("serif_italic", "script_serif") if family == "montage" else ("grotesk_pen", "grotesk_hand")
    )
    return tuple(
        sorted(
            looks,
            key=lambda look: preferred.index(look.key) if look.key in preferred else len(preferred),
        )
    )


def with_panel_previews(question, effects):
    """Read the same ordered media ids the selected split will consume."""
    from app.kria.text_design_ask import PREVIEW_VERSION

    result = copy.deepcopy(question)
    for option in result["options"]:
        key = option["key"]
        panels = effects["pair" if key == "single" else key]["strategy"]["split_screen"]["panels"]
        ids = [p["media_id"] for p in panels]
        option["preview"] = {"panel_ids": ids[:1] if key == "single" else ids}
    result["version"] = PREVIEW_VERSION
    return result
