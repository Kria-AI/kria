"""Account text rules; stored in the existing versioned direction ledger."""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TextStyleRole = Literal["all_text", "title", "label", "pinned", "caption", "lyric"]
TEXT_STYLE_ROLES = ("all_text", "title", "label", "pinned", "caption", "lyric")
TEXT_STYLE_KEYS = frozenset(f"text_style_{role}" for role in TEXT_STYLE_ROLES)
PHONE_TEXT_STYLE_VERSION = 1
CURATED_PHONE_FONTS = (
    "Alte Haas Grotesk",
    "Big Curls",
    "Hanken Grotesk",
    "Inter",
    "Inter Tight",
    "Montserrat",
    "Montserrat Bold",
    "Nunito ExtraBold",
    "Pacifico",
    "Permanent Marker",
    "Poppins Bold",
    "Satisfy",
    "TikTok Sans Bold",
    "Unbounded",
    "Inter Medium",
)
CAPTION_PREFERRED_FONT = "TikTok Sans Bold"
DEFAULT_STROKE_WIDTH = 0
DEFAULT_SHADOW_ENABLED = False

# Named looks a creator-confirmed line can carry (``PinnedText.look``). Read-only on purpose:
# callers copy (``dict(TIKTOK_TEXT_LOOK)``) and then apply their own overrides.
CLIP_TEXT_LOOKS = ("tiktok",)
# Qendresa item 21, measured on her videos: TikTok Sans Bold, white, 56 px on a 1080x1920
# canvas, wrapping at 0.72 of the width, with a faint soft shadow (the authored shadow paint
# at opacity 0.2).
TIKTOK_TEXT_LOOK = MappingProxyType(
    {
        "font_family": "TikTok Sans Bold",
        "color": "#FFFFFF",
        "size_px": 56,
        "max_width_frac": 0.72,
        "shadow_enabled": True,
        "shadow_color": "#000000",
        "shadow_opacity": 0.2,
        "stroke_width": 0,
        "alignment": "center",
    }
)


class TextStyleRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    font_family: str | None = None
    automatic_font: bool | None = None
    favorite_fonts: list[str] = Field(default_factory=list, max_length=52)
    excluded_fonts: list[str] = Field(default_factory=list, max_length=52)
    position: (
        Literal["top_left", "top", "top_right", "middle", "bottom_left", "bottom", "bottom_right"]
        | None
    ) = None
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    stroke_width: float | None = Field(default=None, ge=0, le=20, allow_inf_nan=False)
    shadow_enabled: bool | None = None

    @field_validator("font_family", "favorite_fonts", "excluded_fonts")
    @classmethod
    def supported_fonts(cls, value):
        from app.agents._schemas.text_element import _ALLOWED_FONTS

        names = [value] if isinstance(value, str) else value or []
        if any(name not in _ALLOWED_FONTS for name in names):
            raise ValueError("Choose a supported bundled font")
        return list(dict.fromkeys(names)) if isinstance(value, list) else value

    @model_validator(mode="after")
    def consistent_fonts(self):
        if self.automatic_font is True and self.font_family is not None:
            raise ValueError("Choose automatic selection or one required font")
        if set(self.favorite_fonts) & set(self.excluded_fonts):
            raise ValueError("A favorite font cannot also be excluded")
        if self.font_family in self.excluded_fonts:
            raise ValueError("A required font cannot also be excluded")
        return self

    def values(self) -> dict:
        return self.model_dump(exclude_none=True, exclude_defaults=True)


def preferences_from_direction(typed: dict) -> dict[str, dict]:
    return {
        role: TextStyleRule.model_validate(typed[f"text_style_{role}"]).values()
        for role in TEXT_STYLE_ROLES
        if f"text_style_{role}" in typed
    }


_TEXT_SUBJECT = re.compile(
    r"\b(?:texts?|titles?|captions?|subtitles?|labels?|lyrics?|pinned)\b"
    r"|altyaz[ıi]|başl[ıi]k|yaz[ıi]|etiket"
)
_OTHER_SUBJECT = re.compile(
    r"\b(?:me|myself|i'm|i am|my face|the speaker|ben|beni|benim|bana)\b"
    r"|\b(?:photo|picture|image|video|clip|card|logo|sticker|background|backdrop)\w*"
    r"|\b(?:fotoğraf|resim|resm|video|kart|arka plan)"
)
# A colour word before one of these paints something else, not the text.
_NOT_TEXT_COLOUR = "background|outline|stroke|shadow|box|card|frame|bar|logo|arka plan"
# The text roles a message can style, each with the words that name it.
_ROLE_WORDS = (
    ("title", r"\btitles?\b|başlık"),
    ("caption", r"\bcaptions?\b|altyazı"),
    ("label", r"\blabels?\b|etiket"),
    ("pinned", r"\bpinned\b"),
    ("lyric", r"\blyrics?\b"),
)
# The same roles in every way the chat's languages name them (`text_scope(any_language=True)`,
# KRI-1929): Turkish "başlığı" is the title as an object, and subtitles are captions, not a title.
# `explicit_text_rule` keeps the shorter list, which also reads saved preferences.
_ROLE_WORDS_ANY_LANGUAGE = (
    ("title", r"\btitles?\b|\btitel\w*|başl[ıi][kğ]"),
    ("caption", r"\b(?:captions?|subtitles?)\b|\balt ?yaz[ıi]|\buntertitel\w*"),
    ("label", r"\blabels?\b|etiket|\bbeschriftung\w*"),
    ("pinned", r"\bpinned\b"),
    ("lyric", r"\blyrics?\b"),
)
_PLACES = (
    ("lower left", "bottom_left"),
    ("bottom left", "bottom_left"),
    ("upper left", "top_left"),
    ("top left", "top_left"),
    ("lower right", "bottom_right"),
    ("bottom right", "bottom_right"),
    ("upper right", "top_right"),
    ("top right", "top_right"),
    ("sol alt", "bottom_left"),
    ("sol üst", "top_left"),
    ("in the middle", "middle"),
    ("in the center", "middle"),
    ("in the centre", "middle"),
    ("ortada", "middle"),
    ("ortaya", "middle"),
)
_COLOURS = (
    ("white|beyaz", "#FFFFFF"),
    ("black|siyah", "#000000"),
    ("yellow|sar[ıi]", "#FFFF00"),
    ("red|k[ıi]rm[ıi]z[ıi]", "#FF0000"),
    ("blue|mavi", "#0000FF"),
)
# What a segment is about when it names no text role: on-screen text in general, or not text.
_ALL_TEXT, _OTHER = "all_text", "other"


def _roles_named(text: str, words=_ROLE_WORDS) -> list[str]:
    return [role for role, pattern in words if re.search(pattern, text)]


def _subject(part: str, words=_ROLE_WORDS) -> str | None:
    """The text role one segment names, "mixed" for several, ``_ALL_TEXT`` for plain text words,
    ``_OTHER`` for the speaker or another object, None for no subject."""
    if roles := _roles_named(part, words):
        return roles[0] if len(roles) == 1 else "mixed"
    if _TEXT_SUBJECT.search(part):
        return _ALL_TEXT
    return _OTHER if _OTHER_SUBJECT.search(part) else None


# KRI-1982: a colour word right before a noun describes that thing ("the two red plaques",
# "kırmızı plaketli klip"). It paints text only at the end of a phrase ("title in red") or before
# a text word, a function word or a painting verb, optionally past type words ("white bold text").
# Any other word there is the thing it describes. A lost ask is cheap (the plan's own colour still
# applies); a thing's colour painted on her title is not.
_MASK_COLOURS = "|".join(words for words, _color in _COLOURS) + (
    "|green|orange|purple|pink|grey|gray|cyan|turquoise|yeşil|turuncu|mor|pembe|gri"
)
# German colour words carry an ending only when they stand before a noun ("die roten Türen").
_GERMAN_ATTRIBUTIVE = "(?:rot|gelb|weiß|weiss|schwarz|blau|grün)(?:e|en|er|es|em)"
_TYPE_WORDS = frozenset(
    "bold italic thin thick heavy small big large huge tiny clean simple plain soft bright neon "
    "pure pale vivid solid semi sans serif handwritten cursive capital uppercase lowercase all "
    "caps tiktok style styled colour color colored coloured renkli kalın italik ince küçük büyük "
    "fette fetten kursive großen kleinen".split()
)
_TEXT_NOUN = re.compile(
    r"texts?|titles?|captions?|subtitles?|labels?|lyrics?|pinned|fonts?|letters?|lettering|words?"
    r"|writing|typeface|type|heading|ones?|\d+(?:s|sec|px|pt)"
    r"|(?:yaz[ıi]|altyaz[ıi]|başl[ıi][kğ]|etiket|harf|met[i]?n|font)\w*"
    r"|(?:schrift|text|titel|untertitel|farbe|beschriftung)\w*|buchstaben"
)
# Words that cannot be the thing a colour describes.
_NOT_A_NOUN = frozenset(
    "in on at with for from to of over under above below by near like behind across along through "
    "throughout during until till before after between around and or but so as than while when "
    "where because if then instead too also only again now please thanks though not no without "
    "the a an this that these those it its they them i we you my our your every each is are be "
    "was will would should could can must might may look looks work works "
    "olsun olsa olmalı olmalıdır olur olsunlar olabilir olacak olmasın yap yapın yapar yapalım "
    "yapılsın yapabilir yapsana çevir değiştir kullan kullanalım istiyorum istiyoruz kalsın "
    "gözüksün görünsün dönsün ve ama ile gibi lütfen bir de da değil mi mı mu mü renk rengi "
    "renginde renkte renkle tonunda olarak "
    "und mit auf für von aber bitte sein machen statt ist soll".split()
)
_NEXT_WORD = re.compile(r"[\s-]*(\w+)")
# A brief line's typed header, as `kria.brief._render_requirement` writes it (casefolded).
_BRIEF_LINE = re.compile(r"- \[[^\]]*\] \[(\w+)/([^\]]*)\] ?")
_TEXT_KINDS = ("text", "style", "text_sequence")


def _colour_chain(any_language: bool) -> re.Pattern:
    """One colour word, or several describing one thing ("red, white and blue")."""
    names = f"{_MASK_COLOURS}|{_GERMAN_ATTRIBUTIVE}" if any_language else _MASK_COLOURS
    colour = rf"\b(?:{names})\b"
    join = r"(?:\s+(?:and|or|ve|und)\s+|\s*[&-]\s*|\s+)"
    listed = rf"(?:{colour}\s*,\s*(?=(?:{colour}\s*,\s*)*{colour}\s+(?:and|or|ve|und)\s+{colour}))*"
    return re.compile(rf"{listed}{colour}(?:{join}{colour})*")


def _describes_a_thing(after: str) -> bool:
    """Whether the words ``after`` a colour say it is a thing's, not the text's."""
    from app.agents._schemas.text_element import _ALLOWED_FONTS

    fonts = tuple(font.casefold() for font in _ALLOWED_FONTS)
    while True:
        after = after.lstrip(" \t-")
        if font := next((f for f in fonts if re.match(rf"{re.escape(f)}(?!\w)", after)), None):
            after = after[len(font) :]
            continue
        found = _NEXT_WORD.match(after)
        if found is None:
            return False
        word = found.group(1)
        if word not in _TYPE_WORDS:
            return word not in _NOT_A_NOUN and not _TEXT_NOUN.fullmatch(word)
        after = after[found.end() :]


def mask_thing_colours(text: str, *, any_language: bool = False) -> str:
    """A casefolded sentence less the colour words that describe things in the footage."""
    return _colour_chain(any_language).sub(
        lambda found: " " if _describes_a_thing(found.string[found.end() :]) else found.group(),
        text,
    )


class TextPart(NamedTuple):
    """One part of a message about on-screen text (`text_scope`)."""

    text: str
    role: str
    line: int
    names: tuple[str, ...]  # the roles its own words name; empty: it only follows a part that does


def text_scope(
    text: str, subject: str | None = None, *, any_language: bool = False
) -> list[TextPart]:
    """The parts of a casefolded message about on-screen text, each with the text role it is
    about: a place or colour counts only there. ``subject`` is the role the message is already
    known to be about; ``any_language`` reads `_ROLE_WORDS_ANY_LANGUAGE`, and then plain text words
    are never a named role's ("the title yellow, the rest of the text white").

    Sentences split into segments (commas, colons, "and"); a segment naming no subject
    follows the subject before it, or the first one after it, and a sentence naming none
    follows the last one ("Captions in white. I'd like them in the middle"). A quoted string
    is text. Plain text words after a named role describe that role ("Captions word by word,
    black bold text ...", "Make the title bold. The text should be white"); only plain text
    named before any role is all text ("Small white text, no captions").

    A rendered brief line is read under its own typed header, never the role of the line above:
    a title line is about the title, another text line about text, the rest about nothing until
    their words say so (KRI-1982). Colour words that describe things are dropped
    (`mask_thing_colours`)."""
    scope = []
    carried = named = subject
    roles = tuple(role for role, _pattern in _ROLE_WORDS)
    words = _ROLE_WORDS_ANY_LANGUAGE if any_language else _ROLE_WORDS
    joins = "and|ve|but|ama|und|aber" if any_language else "and|ve|but|ama"
    text = re.sub(r'"[^"]*"|“[^”]*”', " text ", text)
    sentences = (
        (line, header if index == 0 else None, sentence)
        for line, row in enumerate(text.split("\n"))
        for header in (_BRIEF_LINE.match(row),)
        for index, sentence in enumerate(
            re.split(r"[.!?;…]+(?=\s|$)", row[header.end() :] if header else row)
        )
    )
    for line, header, sentence in sentences:
        if header is not None:
            kind_of_line, typed = header.groups()
            named = typed if typed in roles and kind_of_line in _TEXT_KINDS else None
            carried = named or (_ALL_TEXT if kind_of_line in _TEXT_KINDS else None)
        sentence = mask_thing_colours(sentence, any_language=any_language)
        segments = re.split(rf"[,:]|\s(?:{joins})\s", sentence)
        kinds = [_subject(part, words) for part in segments]
        kind = next((k for k in kinds if k), carried)
        for part, own in zip(segments, kinds, strict=True):
            if own == _ALL_TEXT and named is not None and not any_language:
                own = named
            elif own not in (None, _OTHER, _ALL_TEXT):
                named = own
            kind = own or kind
            if kind not in (None, _OTHER):
                names = _roles_named(part, words) or [_ALL_TEXT] * (own == _ALL_TEXT)
                scope.append(TextPart(part, kind, line, tuple(names)))
        carried = kind
    return scope


def _styled_role(named: str, owners: set[str], *, whole_message_values: bool) -> str | None:
    """The role a rule styles. ``named`` is the one role word anywhere in the message (or
    ``_ALL_TEXT``); ``owners`` are the roles of the segments holding its place / colour words.

    Qendresa case 3: a role named only where no place or colour sits ("Small white text in the
    middle, no captions") is not the styled role; the words style all text. Outline, shadow and
    font words are read from the whole message, so with any of them the role is unknown."""
    if named == _ALL_TEXT or not owners or named in owners:
        return named
    return None if whole_message_values else _ALL_TEXT


TABLE_COLOURS = tuple(color for _words, color in _COLOURS)


def table_colours(part: str) -> list[str]:
    """The table's colours one casefolded part of a message paints its text with."""
    return [
        color
        for words, color in _COLOURS
        if re.search(rf"\b(?:{words})\b(?!\s+(?:{_NOT_TEXT_COLOUR}))", part)
    ]


def explicit_text_rule(instruction: str) -> tuple[str, dict] | None:
    """Only executable styling words. The caller decides durable vs local scope."""
    from app.agents._schemas.text_element import _ALLOWED_FONTS
    from app.config import settings

    text = instruction.casefold()
    roles = _roles_named(text)
    if len(roles) > 1:
        return None
    role = roles[0] if roles else _ALL_TEXT
    values = {}
    if re.search(
        r"\b(no|without|never (?:add|use)) (?:text )?(?:outlines?|strokes?)\b"
        r"|kenarlık (?:olmasın|yok)",
        text,
    ):
        values["stroke_width"] = 0
    if re.search(
        r"\b(no|without|never (?:add|use)) (?:text )?shadows?\b|gölge (?:olmasın|yok)", text
    ) or re.search(r"\b(no|without) outlines? (?:or|and) shadows?\b", text):
        values["shadow_enabled"] = False
    if re.search(r"\b(add|use|with) (?:text )?outlines?\b", text) and "stroke_width" not in values:
        values["stroke_width"] = 2
    if re.search(r"\b(add|use|with) (?:text )?shadows?\b", text) and "shadow_enabled" not in values:
        values["shadow_enabled"] = True
    # Each place and colour, with the role of the text segment it sits in.
    scope = text_scope(text)
    places = [
        (position, part.role)
        for part in scope
        for phrase, position in _PLACES
        if phrase in part.text
    ]
    if len({position for position, _ in places}) == 1:
        values["position"] = places[0][0]
    remaining = text
    fonts = []
    for font in sorted(_ALLOWED_FONTS, key=len, reverse=True):
        pattern = rf"(?<!\w){re.escape(font.casefold())}(?!\w)"
        if re.search(pattern, remaining):
            fonts.append(font)
            remaining = re.sub(pattern, "", remaining)
    font_cue = re.search(r"\bfonts?\b|typeface|yazı tipi", text) or any(
        re.search(
            rf"\b(?:use|choose|select|set|kullan)\s+(?:the\s+)?{re.escape(font.casefold())}"
            r"(?=\s+(?:for|on|as|and|with|without|\d)|\s*[,.;!]|\s*$)",
            text,
        )
        for font in fonts
    )
    if fonts and font_cue:
        if re.search(r"\bnever use|\bexclude|\bdon't use|asla", text):
            values["excluded_fonts"] = fonts
        elif re.search(r"\bfavou?rites?\b", text):
            values["favorite_fonts"] = fonts
        elif len(fonts) == 1:
            values["font_family"] = fonts[0]
    colors = [(color, part.role) for part in scope for color in table_colours(part.text)]
    if len({color for color, _ in colors}) == 1:
        values["color"] = colors[0][0]
    if not values:
        return None
    if settings.text_style_segment_role_enabled:
        role = _styled_role(
            role,
            {owner for _, owner in places + colors},
            whole_message_values=bool(values.keys() - {"position", "color"}),
        )
        if role is None:
            return None
    return role, TextStyleRule.model_validate(values).values()


def effective_text_rule(preferences: dict, requested: dict, role: str) -> dict:
    values = {}
    for source in (
        preferences.get("all_text", {}),
        preferences.get(role, {}),
        requested.get("all_text", {}),
        requested.get(role, {}),
    ):
        values.update(source)
        if source.get("automatic_font") is True:
            values.pop("font_family", None)
        if source.get("font_family"):
            values["automatic_font"] = False
            values["excluded_fonts"] = [
                font for font in values.get("excluded_fonts", []) if font != source["font_family"]
            ]
        if "favorite_fonts" in source:
            values["excluded_fonts"] = [
                font
                for font in values.get("excluded_fonts", [])
                if font not in source["favorite_fonts"]
            ]
        if "excluded_fonts" in source:
            values["favorite_fonts"] = [
                font
                for font in values.get("favorite_fonts", [])
                if font not in source["excluded_fonts"]
            ]
        if (
            "excluded_fonts" in source
            and values.get("font_family") in source["excluded_fonts"]
            and not source.get("font_family")
        ):
            values.pop("font_family", None)
    return TextStyleRule.model_validate(values).values()
