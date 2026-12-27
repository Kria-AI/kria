"""Are two written words forms of one word? English, Turkish and German, no I/O (KRI-1822).

Words are compared as `text_fold.loose_text` writes them ("şehrin" is "sehrin", "Häuser" is
"hauser"). A word is cut into a root and an ending of its language, and two words are one when they
share a root: "moved" and "moving", "şehir" and "şehrin", "Haus" and "Häuser". Words that only begin
alike are not: "star" and "start", "kale" and "kalın".
The caller says the language when it can tell: with German endings "plan" would be "plane".

It knows endings, not words, so a rare form is missed and a few pairs are wrongly one.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

_VOWELS = "aeiou"
_MIN_ROOT = 3

# A root is kept with how it was found. A bare word and a noun ending are "n"; a verb ending is "v",
# so the German "Start" is not "Star" with a "-t". "weak" is a noun ending of one or two letters:
# two of those on a three-letter root prove nothing ("kale", "kalın").
_Root = tuple[str, str]


def _groups(text: str) -> dict[str, str]:
    """Every form -> its first form."""
    rows = [row.split() for row in text.split(",")]
    return {form: row[0] for row in rows for form in row}


_IRREGULAR = {
    "en": _groups(
        "woman women, man men, child children, foot feet, tooth teeth, mouse mice, goose geese, "
        "run ran, win won, eat ate eaten, make made, take took taken, give gave given, "
        "see saw seen, drink drank drunk, sing sang sung, swim swam swum, drive drove driven, "
        "ride rode ridden, write wrote written, fly flew flown flies, fall fell fallen, "
        "throw threw thrown, break broke broken, buy bought, bring brought, catch caught, "
        "teach taught, build built, hold held, stand stood, sit sat, sleep slept, lose lost, "
        "hide hid hidden, grow grew grown, wear wore worn, blow blew blown, draw drew drawn, "
        "shoot shot, sell sold, tell told, feed fed, meet met, keep kept, sweep swept, "
        "speak spoke spoken, steal stole stolen, choose chose chosen, begin began begun"
    ),
    "de": _groups(
        "essen isst ass assen gegessen, trinken trank tranken getrunken, "
        "gehen ging gingen gegangen, laufen lief liefen, singen sang sangen gesungen, "
        "schwimmen schwamm schwammen geschwommen, schiessen schoss schossen geschossen, "
        "gewinnen gewann gewannen gewonnen, werfen wirft warf warfen geworfen, "
        "fahren fuhr fuhren, fliegen flog flogen geflogen, springen sprang sprangen gesprungen, "
        "schneiden schnitt schnitten geschnitten, lesen liest las lasen, "
        "schreiben schrieb schrieben geschrieben, sehen sieht sah sahen, "
        "nehmen nimmt nahm nahmen genommen, geben gibt gab gaben, halten hielt hielten, "
        "fallen fiel fielen, tragen trug trugen, finden fand fanden gefunden, "
        "steigen stieg stiegen gestiegen, heben hob hoben gehoben, stehen stand gestanden, "
        "sitzen sass sassen gesessen, schlafen schlief schliefen, waschen wusch wuschen, "
        "brechen bricht brach brachen gebrochen, treffen trifft traf trafen getroffen, "
        "sprechen spricht sprach sprachen gesprochen, helfen hilft half halfen geholfen, "
        "bringen brachte brachten gebracht, reiten ritt ritten geritten"
    ),
    "tr": {},
}


def _has_vowel(root: str) -> bool:
    return any(ch in _VOWELS + "y" for ch in root)


def _english(word: str) -> Iterable[_Root]:
    if word.endswith("ies") and len(word) > 4:
        yield word[:-3] + "y", "n"
    elif word.endswith("ves"):
        yield word[:-3] + "f", "n"
        yield word[:-3] + "fe", "n"
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        yield word[:-1], "n"
        if word.endswith(("ses", "xes", "zes", "ches", "shes", "oes")):
            yield word[:-2], "n"
    if word.endswith("ied"):
        yield word[:-3] + "y", "n"
    for ending in ("ing", "ed"):
        root = word.removesuffix(ending)
        if root == word or word.endswith("eed") or len(root) < 2 or not _has_vowel(root):
            continue
        doubled = len(root) > 3 and root[-1] == root[-2] and root[-1] not in _VOWELS
        # "staring" is "stare": of "star" it would be "starring".
        needs_double = (
            sum(ch in _VOWELS for ch in root) == 1
            and root[-1] not in _VOWELS + "wxy"
            and root[-2] in _VOWELS
        )
        if doubled:
            yield root[:-1], "n"
        if not needs_double:
            yield root, "n"
        yield root + "e", "n"


_GERMAN_NOUN = ("ern", "ens", "en", "er", "es", "em", "e", "n", "s")
_GERMAN_VERB = (
    *("en", "e", "n", "t", "st", "et", "est", "te", "ten", "ete", "eten"),
    *("end", "ende", "enden", "ender", "endes", "endem"),
)


def _german(word: str) -> Iterable[_Root]:
    for ending in _GERMAN_NOUN:
        if word.endswith(ending):
            yield word[: -len(ending)], "n"
    for ending in _GERMAN_VERB:
        if word.endswith(ending):
            root = word[: -len(ending)]
            yield root, "v"
            if root.startswith("ge") and ending in ("t", "et", "en"):
                yield root[2:], "v"  # "gekocht"


_TURKISH_CASE = r"[yn]?[iuae]|n?[dt][ae]n?|n?[iu]n|y?l[ae]"
_TURKISH_NOUN = re.compile(
    rf"(?:l[ae]r)?(?:[iu]?[mn](?:[iu]z)?|s?[iu])?(?:{_TURKISH_CASE})?(?:ki)?"
)
_TURKISH_STRONG = re.compile(r"l[ae]r|n?[dt][ae]|y?l[ae]$|[iu]?[mn][iu]z")
_TURKISH_VERB = re.compile(
    r"[iu]?yor(?:um|sun|uz|lar)?(?:d[iu].*)?"
    r"|[dt][iu](?:[mnk]|n[iu]z|l[ae]r)?"
    r"|m[iu]s(?:[iu]m|[iu]z|l[ae]r)?"
    r"|[dt][iu][gk](?:[iu](?:m|n|m[iu]z|n[iu]z)?)?"
    r"|y?[ae]c[ae][kg](?:[iu].*|l[ae]r)?"
    r"|y?[ae]n(?:l[ae]r)?(?:[iu]n?)?"
    r"|m[ae]k|m[ae](?:s[iu](?:n[iu])?|y[iuae])?"
    r"|[aeiu]?r(?:l[ae]r|[iu]m|[iu]z|ken|k[ae]n)?"
    r"|y?[ae]r[ae]k|y?[iu]p|y?[iu]nc[ae]"
)
_SOFT = {"g": "k", "b": "p", "d": "t"}


def _turkish(word: str) -> Iterable[_Root]:
    for at in range(_MIN_ROOT, len(word)):
        root, ending = word[:at], word[at:]
        if not _has_vowel(root):
            continue
        kinds = []
        if _TURKISH_NOUN.fullmatch(ending):
            kinds.append("n" if _TURKISH_STRONG.match(ending) else "weak")
        if _TURKISH_VERB.fullmatch(ending):
            kinds.append("v")
        for kind in kinds:
            yield root, kind
            if ending[0] not in _VOWELS:
                continue
            if root[-1] in _SOFT:
                yield root[:-1] + _SOFT[root[-1]], kind  # "rengi" is "renk"
            if kind != "v" and root[-1] not in _VOWELS and root[-2] not in _VOWELS:
                yield root[:-1] + "i" + root[-1], kind  # "sehrin" is "sehir"
                yield root[:-1] + "u" + root[-1], kind
            if ending[1:].startswith("yor"):
                yield root + "a", "v"  # "oynuyor" is "oyna"
                yield root + "e", "v"


_ENDINGS = {"en": _english, "tr": _turkish, "de": _german}


@lru_cache(maxsize=4096)
def _roots(word: str, language: str) -> frozenset[_Root]:
    found = {(word, "bare")}
    found.update(r for r in _ENDINGS[language](word) if len(r[0]) >= _MIN_ROOT)
    if lemma := _IRREGULAR[language].get(word):
        found.add((lemma, "bare"))
        found.update(r for r in _ENDINGS[language](lemma) if len(r[0]) >= _MIN_ROOT)
    return frozenset(found)


def _agree(root: str, one: str, other: str) -> bool:
    if "v" in (one, other):
        return one == other
    return not (one == other == "weak" and len(root) == _MIN_ROOT)


def same_word(a: str, b: str, languages: Iterable[str]) -> bool:
    """Both folded by `text_fold.loose_text`."""
    return a == b or any(
        x == y and _agree(x, one, other)
        for language in languages
        for x, one in _roots(a, language)
        for y, other in _roots(b, language)
    )
