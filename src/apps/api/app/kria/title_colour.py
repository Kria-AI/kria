"""KRI-1929: the colour the creator last asked for the title, when a chat names more than one.

`explicit_text_rule` reads a whole request at once, so two colours ("make the title red", later
"make it yellow") are no colour to it. What is still wanted is already typed, in two halves:

* the plan's ``text_color`` is the planner's reading of the latest colour, in any language, and the
  colour its words promise. It has no role: it may be the captions' colour;
* the brief's requirements say what each ask is about (``scope: title``) and whether it stands.

This puts the halves together where they leave no doubt, and says nothing where they do: then the
caller's own reading stands, as before. The creator's messages only say whose the plan's colour is;
they never bring a colour of their own ("Title: X. Start with the yellow tram"). No shade is chosen
here: an ask gets the colour it would get alone (`phone_text_style.table_colours`), else the plan's.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.kria.brief import BriefRequirement, CreativeBrief, normalize_style_intent
from app.kria.brief_binding import creator_words
from app.kria.copy_catalog import translate
from app.kria.style_asks import _COLOR_WORDS, COLOR_FAMILY_PREFIX, facts_ask
from app.schemas.phone_text_style import (
    TABLE_COLOURS,
    TextPart,
    mask_thing_colours,
    table_colours,
    text_scope,
)
from app.services.kria_editor_ops_diff import color_family
from app.text_fold import loose_words

_TITLE, _ALL = "title", "all_text"
_PALE = 0.25  # saturation: cream #F5E6C8 is 0.18, a soft yellow #FFF0A6 is 0.35
# A colour word before one of these paints something else ("a red background", "siyah bir kutu").
_NOT_THE_TEXT = frozenset(
    "background outline stroke shadow box card frame bar logo arka arkaplan kenarlik golge cerceve "
    "kutu kutuya kutunun bant serit zemin fon hintergrund umriss kontur schatten rahmen".split()
)
# ... and a colour one or two words before one of these is in the footage ("the red car clip").
_FOOTAGE = frozenset(
    "clip clips photo photos picture pictures image images shot shots scene scenes video videos "
    "klip klibin klipte klibi foto fotograf fotografin resim resmin sahne sahnenin bild szene "
    "aufnahme".split()
)
_ARTICLE = "bir"  # Turkish puts it between the colour and the thing


@dataclass(frozen=True)
class TitleColour:
    """``color``: what the title is painted (``None``: she took her colour back).
    ``owns_plan_color``: the plan's role-less ``text_color`` is only ever this ask's."""

    color: str | None
    owns_plan_color: bool = False


@dataclass(frozen=True)
class _Ask:
    """What one message line or one brief requirement says of the title's colour."""

    families: frozenset[str]
    colors: tuple[str, ...] = ()  # the exact colours these words alone are read as
    sure: bool = True  # False: a colour that may be the title's ("the title and captions yellow")
    live: bool = True


@lru_cache(maxsize=1)
def _colour_names() -> Mapping[str, str]:
    """Loose word -> colour family: the brief's own colour words, plus the forms Turkish ("sarıya")
    and German ("gelben") give the chat's word for each colour."""
    names = dict(_COLOR_WORDS)
    for family in ("white black grey red orange yellow green cyan blue purple pink").split():
        english = "turquoise" if family == "cyan" else family
        names.setdefault(english, family)
        for language, endings in (("tr", _turkish_dative), ("de", _german_endings)):
            word = translate(language, english)
            for form in (word, *endings(word)) if word else ():
                names.setdefault("".join(loose_words(form)), family)
    return names


def _turkish_dative(word: str) -> tuple[str, ...]:
    vowels = [letter for letter in word if letter in "aıoueiöü"]
    ending = "a" if vowels and vowels[-1] in "aıou" else "e"
    return (word + ("y" if word[-1] in "aıoueiöü" else "") + ending,)


def _german_endings(word: str) -> tuple[str, ...]:
    return tuple(word + ending for ending in ("e", "en", "er", "es", "em"))


def _colours_said(text: str, *, of_text: bool = True) -> list[str]:
    """The colour family of each colour word in ``text``, in order. ``of_text``: only those that can
    paint text, not a thing behind it or in the footage."""
    if of_text:
        text = mask_thing_colours(text.casefold(), any_language=True)
    words = [word for word in loose_words(text) if word != _ARTICLE]
    return [
        _colour_names()[word]
        for index, word in enumerate(words)
        if word in _colour_names()
        and not (of_text and _NOT_THE_TEXT & {*words[index + 1 : index + 2]})
        and not (of_text and _FOOTAGE & {*words[index + 1 : index + 3]})
    ]


def _plan_family(plan_color: Any) -> str | None:
    """The plan's colour family. A pale tint ("cream") is no colour word known here: its hue alone
    would read as yellow or orange."""
    family = color_family(plan_color)
    if family in (None, "white", "black", "grey"):
        return family
    levels = [int(plan_color[start : start + 2], 16) for start in (1, 3, 5)]
    return family if 1 - min(levels) / max(levels) >= _PALE else "pale"


def _title_ask(text: str, *, about_title: bool = False, live: bool = True) -> _Ask | None:
    """What one line says of the title's colour, or ``None`` when it says nothing of it.
    ``about_title``: the brief says the whole line is about the title."""
    coloured = [
        (part.names, _colours_said(part.text), table_colours(part.text))
        for part in _parts(text, about_title=about_title)
    ]
    coloured = [row for row in coloured if row[1]]
    own = [row for row in coloured if row[0] == (_TITLE,)]
    if about_title and not own:
        own = [row for row in coloured if row[0] in ((), (_ALL,))]
    if own:
        return _Ask(
            frozenset(family for _names, families, _colors in own for family in families),
            tuple(color for _names, _families, colors in own for color in colors),
            live=live,
        )
    # A colour for plain text, or for other text in a line that names the title too, may be the
    # title's. One that names no text ("Title: X. Start with the yellow tram") is not.
    names_title = about_title or any(_TITLE in part.names for part in _parts(text))
    unsure = [row for row in coloured if row[0] == (_ALL,) or (row[0] and names_title)]
    families = frozenset(family for row in unsure for family in row[1])
    return _Ask(families, sure=False, live=live) if families else None


def _parts(text: str, *, about_title: bool = False) -> list[TextPart]:
    return text_scope(text.casefold(), subject=_TITLE if about_title else None, any_language=True)


def _typed_ask(req: BriefRequirement) -> _Ask | None:
    """The colour the extractor typed on a requirement that may be the title's, else ``None``."""
    target, value = _TITLE if req.scope == _TITLE else None, None
    if req.kind == "style" and (intent := normalize_style_intent(req.facts.get("style_intent"))):
        value = next((row["value"] for row in intent["set"] if row["field"] == "color"), None)
        target = intent.get("target") or target
    value = value or (facts_ask(req.facts) or {}).get("color")
    if value is None or target not in (_TITLE, _ALL):
        return None
    if value.startswith(COLOR_FAMILY_PREFIX):
        family, colors = value[len(COLOR_FAMILY_PREFIX) :], ()
    else:
        family, colors = color_family(value), (value,)
    return _Ask(frozenset({family}), colors, target == _TITLE, req.live) if family else None


def _requirement_ask(req: BriefRequirement, wording: str) -> _Ask | None:
    if req.kind not in ("style", "text"):
        return None
    if typed := _typed_ask(req):
        return typed
    if req.kind == "text" or not req.description:
        return None
    said = _without(wording, req.description)
    return _title_ask(said, about_title=req.scope == _TITLE, live=req.live)


def _without(wording: str, text: str) -> str:
    """Casefolded ``text`` less her title: its own words are not an ask ("Kırmızı elbise")."""
    text = text.casefold()
    start = text.find(wording) if wording else -1
    around = text[max(start - 1, 0) : start] + text[start + len(wording) :][:1]
    if start < 0 or any(letter.isalnum() for letter in around):
        return text
    return f"{text[:start]} {text[start + len(wording) :]}"


def _said_beside(family: str, words: str, brief: CreativeBrief | None) -> bool:
    """She said ``family`` of anything but the title: other text, or a thing in the footage."""

    def beside(text: str) -> bool:
        in_title = [
            said
            for part in _parts(text)
            if part.names == (_TITLE,)
            for said in _colours_said(part.text)
        ]
        return _colours_said(text, of_text=False).count(family) > in_title.count(family)

    return beside(words) or any(beside(req.description) for req in _other_styles(brief))


def _other_styles(brief: CreativeBrief | None) -> list[BriefRequirement]:
    """The standing style asks that are not typed as the title's."""
    return [
        req
        for req in (brief.live() if brief is not None else ())
        if req.kind == "style"
        and req.scope != _TITLE
        and req.description
        and "edit_format" not in req.facts
    ]


def _worn_by_other_text(family: str, brief: CreativeBrief | None) -> bool:
    """A standing ask gives ``family`` to captions, labels or each shot's text by name."""
    return any(
        req.scope != "global"
        and family in _colours_said(req.description)
        or any(
            part.names and not set(part.names) & {_TITLE, _ALL}
            for part in _parts(req.description)
            if family in _colours_said(part.text)
        )
        for req in _other_styles(brief)
    )


def _names_other_text(words: str, brief: CreativeBrief | None) -> bool:
    """She asked anything of captions, labels, each shot's text or all of it: a colour may be
    theirs. (`text_scope` leaves the word "text" for a quoted string, such as her title.)"""
    texts = [words, *(req.description for req in _other_styles(brief))]
    return any(req.scope != "global" for req in _other_styles(brief)) or any(
        set(part.names) - {_TITLE} and part.text.strip() != "text"
        for text in texts
        for part in _parts(text)
    )


def _newest_is_unread(brief: CreativeBrief | None, after: int) -> bool:
    """Every standing style ask after requirement ``after`` is the title's and names no colour this
    module knows ("make it navy"): with nothing else to explain it, the plan's colour is theirs."""
    newer = [
        req
        for req in (brief.requirements[after + 1 :] if brief is not None else ())
        if req.live
        and req.kind == "style"
        and "edit_format" not in req.facts
        and not _colours_said(req.description or "")
    ]
    return bool(newer) and all(req.scope == _TITLE for req in newer)


def last_title_colour(
    strategy: Mapping[str, Any], request: str, brief: CreativeBrief | None = None
) -> TitleColour | None:
    """The title's colour from the plan, the pinned ``brief`` and the bound ``request``, or ``None``
    when they do not say for sure whose colour it is (the caller's own reading then stands)."""
    from app.pipeline.phone_title_look import split_title_lines  # noqa: PLC0415

    title = str(strategy.get("opening_title") or "")
    wording = title.casefold().strip()
    words = _without(wording, creator_words(request))
    said = [ask for line in words.split("\n") if (ask := _title_ask(line))]
    typed = {
        index: ask
        for index, req in enumerate(brief.requirements if brief is not None else ())
        if (ask := _requirement_ask(req, wording))
    }
    known = {family for ask in (*typed.values(), *said) if ask.sure for family in ask.families}
    if not known:
        return None

    plan_color = strategy.get("text_color")
    planned = _plan_family(plan_color)
    if planned == "orange" and "yellow" in known and not _said_beside(planned, words, brief):
        planned = "yellow" if "orange" not in known else planned  # a planner's amber
    beside = planned is not None and _said_beside(planned, words, brief)
    from_brief = any(ask.sure for ask in typed.values())
    asks = list(typed.items()) if from_brief else list(enumerate(said))
    live = [row for row in asks if row[1].live]
    index, last = (live or asks)[-1]
    if not last.sure or (len(last.families) > 1 and split_title_lines(title) is not None):
        return None  # one colour per typed title line is `phone_title_look`'s to read

    took_back = from_brief and not live and bool(brief and brief.live())
    if planned is None:
        return TitleColour(None) if took_back else None
    if not beside and (planned not in known or len(known) > 1):
        if _newest_is_unread(brief, index if from_brief and live else -1):
            return TitleColour(plan_color)
    if (planned in last.families and (live or not beside)) or (planned in known and not beside):
        family = planned
    elif took_back:
        return TitleColour(None)
    elif live and len(last.families) == 1 and _worn_by_other_text(planned, brief):
        [family] = last.families
    else:
        return None
    color = _shade(
        family, [ask for _index, ask in asks], plan_color if family == planned else None, beside
    )
    if color is None:
        return None
    owns = family == planned and not beside and not _names_other_text(words, brief)
    return TitleColour(color, owns_plan_color=owns)


def _shade(family: str, asks: list[_Ask], plan_color: str | None, beside: bool) -> str | None:
    """The exact colour of the last ask for ``family``: the one its own words are read as, else the
    plan's, else the table's. The plan's first where other text wears it too (``beside``)."""
    ask = next((ask for ask in reversed(asks) if family in ask.families), None)
    said = [color for color in (ask.colors if ask else ()) if color_family(color) == family]
    table = [color for color in TABLE_COLOURS if color_family(color) == family]
    shades = [*said[-1:], plan_color, *table]
    if beside and plan_color is not None:
        shades.insert(0, plan_color)
    return next((color for color in shades if color is not None), None)
