"""When a creator's event took place, from their own words and their footage.

Prod thread 88edb12f (2026-12-18): "Last week I went to fenerbahce away against lask in champions
league. Add details from the match and create a vlog." The teams, the competition and the week
name one match, yet the planner asked for its date. ``resolve_relative_window`` turns the creator's
time words ("last week", "geçen hafta", "letzte Woche", "on Saturday", "9 December") and the
footage's capture dates into a window of dates that the research search looks in, so the search
finds the fixture and the creator is never asked for a date the server can look up.

The window is a hint for the search, never a claim shown to the creator, so it is generous. No
creator time zone is stored: a phrase is read for every local date one day either side of the UTC
``today`` and the readings are joined, and a capture date is widened by a day each side. Weeks
start on Monday or Sunday, so both are read. The footage is filmed in the past, so a bare weekday
or "this weekend" is the most recent one, and future words ("tomorrow", "yarın", "morgen", "next
Saturday", "next Saturday, 26 December") give nothing. English, Turkish and German (KRI-1896)
words are read, all against the same rules.

A thread spans days: "last week" sent on 18 December still means that week when she sends one
more edit on 30 December (KRI-1860). Given the messages with the day each was sent, each day's
words are read on that day and the readings joined, so a later message never moves an earlier
one's window, and a thread sent on one day reads exactly as its joined text.

Pure: no clock, no model call. ``today`` is passed in.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.text_fold import loose_text

WindowBasis = Literal["explicit", "relative_phrase", "footage_capture"]

# Footage spread over more than this is a camera roll, not one event.
_MAX_FOOTAGE_SPAN = timedelta(days=31)
_DAY = timedelta(days=1)


class EventWindow(BaseModel):
    """The dates an event lies within. ``phrase`` is the matched rule's label ("last week"),
    the ISO dates for an explicit date, never the creator's text: it is rendered into a prompt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: date
    end: date
    basis: WindowBasis
    phrase: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _ordered(self) -> EventWindow:
        if self.start > self.end:
            raise ValueError("An event window starts before it ends")
        return self


Span = tuple[date, date]


def _week_start(day: date) -> date:
    """The earlier of this week's Monday and Sunday starts."""
    monday = day - timedelta(days=day.weekday())
    sunday = day - timedelta(days=(day.weekday() + 1) % 7)
    return min(monday, sunday)


def _weekday_before(day: date, weekday: int) -> date:
    """The most recent ``weekday`` (Monday = 0) strictly before ``day``."""
    return day - timedelta(days=(day.weekday() - weekday - 1) % 7 + 1)


def _last_weekend(day: date) -> Span:
    saturday = _weekday_before(day, 5)
    if day.weekday() == 6:  # Sunday: yesterday was this weekend's Saturday
        saturday -= timedelta(days=7)
    return saturday, saturday + _DAY


def _this_weekend(day: date) -> Span:
    if day.weekday() == 5:
        return day, day
    if day.weekday() == 6:
        return day - _DAY, day
    saturday = _weekday_before(day, 5)
    return saturday, saturday + _DAY


def _previous_month(day: date) -> Span:
    end = day.replace(day=1) - _DAY
    return end.replace(day=1), end


def _days_ago(n: int) -> Callable[[date], Span]:
    return lambda day: (day - timedelta(days=n), day - timedelta(days=n))


def _weeks_ago(n: int) -> Callable[[date], Span]:
    return lambda day: (day - timedelta(days=7 * n + 3), day - timedelta(days=7 * n - 3))


def _last_weekday(weekday: int) -> Callable[[date], Span]:
    """ "last Tuesday": the most recent one, or the one before it when that one is this week."""

    def span(day: date) -> Span:
        recent = _weekday_before(day, weekday)
        if recent >= _week_start(day):
            return recent - timedelta(days=7), recent
        return recent, recent

    return span


def _on_weekday(weekday: int) -> Callable[[date], Span]:
    """ "on Saturday": the most recent one, today or a week ago when today is that day."""

    def span(day: date) -> Span:
        if day.weekday() == weekday:
            return day - timedelta(days=7), day
        recent = _weekday_before(day, weekday)
        return recent, recent

    return span


@dataclass(frozen=True)
class _Rule:
    label: str
    pattern: re.Pattern[str]
    span: Callable[[re.Match[str]], Callable[[date], Span]]


def _rule(label: str, pattern: str, span: Callable[[date], Span]) -> _Rule:
    return _Rule(label, re.compile(pattern), lambda _m: span)


_NUMBERS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "a couple of": 2,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "bir": 1,
    "iki": 2,
    "uc": 3,
    "dort": 4,
    "bes": 5,
    "alti": 6,
    "yedi": 7,
    "sekiz": 8,
    "dokuz": 9,
    "on": 10,
    "einem": 1,
    "einer": 1,
    "ein": 1,
    "zwei": 2,
    "drei": 3,
    "vier": 4,
    "funf": 5,
    "fuenf": 5,
    "sechs": 6,
    "sieben": 7,
    "acht": 8,
    "neun": 9,
    "zehn": 10,
}
_COUNT = r"(\d{1,2}|" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + ")"


def _count(match: re.Match[str]) -> int:
    # The count group that matched: English and Turkish put it before the unit, German after "vor".
    word = next(group for group in match.groups() if group is not None)
    return int(word) if word.isdigit() else _NUMBERS[word]


_EN_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# Folded (``loose_text``) Turkish names, Monday first. "pazar" is also a market ("Noel pazarı"),
# so a bare Sunday needs "günü" or "geçen".
_TR_DAYS = ("pazartesi", "sali", "carsamba", "persembe", "cuma", "cumartesi", "pazar")
_TR_SUFFIX = r"(?:'?(?:[dt][ae]|ki|y?[ae]))?"
# German names, Monday first; "Sonnabend" is Saturday in the north.
_DE_DAYS = (
    "montag",
    "dienstag",
    "mittwoch",
    "donnerstag",
    "freitag",
    "samstag|sonnabend",
    "sonntag",
)
# "Mittwochabend", "Samstagnachmittag": one word in German.
_DE_DAYTIME = r"(?:abend|nacht|nachmittag|vormittag|morgen|mittag)?"
# letzte/letzten/letzter/letztes, vergangene/vergangenen/... (German adjective endings).
_DE_LAST = r"(?:letzt|vergangen)(?:e|en|er|es|em)?"
_DE_THIS = r"dies(?:e|en|er|es|em)"
# "nächsten Samstag", "am kommenden Mittwochabend", "nächste Woche (am) Samstag", "Samstag
# nächster Woche": still to come, so blanked before the bare-weekday rule reads the day as past.
_DE_NEXT = r"(?:nachst|naechst|kommend)(?:e|en|er|es|em)"
_DE_ANY_DAY = rf"(?:{'|'.join(_DE_DAYS)}){_DE_DAYTIME}"


def _more_days(day: str, daytime: str, conjunction: str) -> str:
    """The rest of a pair or list of days after its first: "next Friday (and Saturday)", "next
    Friday(, Saturday and Sunday)". A comma alone may start a new clause ("next Friday, Saturday
    I was at the match"), so the last day needs a conjunction."""
    return rf"(?:(?:(?:{daytime},\s+{day})+{daytime},?|{daytime})\s+(?:{conjunction})\s+{day})?"


# "next Saturday", "next week on Saturday", "Saturday night next week"; in "last Saturday next
# week we ..." the Saturday is past. "this" goes too: "this coming Saturday evening" must not
# leave "this evening" behind.
_EN_NEXT = r"(?:this\s+)?(?:next|coming|upcoming)"
_EN_ANY_DAY = rf"(?:{'|'.join(_EN_DAYS)})(?:'s)?"
_EN_DAYTIME = r"(?:\s+(?:morning|afternoon|evening|night))?"
_EN_COMING_DAYS = _EN_ANY_DAY + _more_days(_EN_ANY_DAY, _EN_DAYTIME, "and|or|&")
# "nächsten Freitag und Samstag", "Freitag Abend und Samstag nächster Woche"; after "letzten" the
# first day is past, as after "last".
_DE_SPACED_DAYTIME = r"(?:\s+(?:abend|nacht|nachmittag|vormittag|morgen|mittag))?"
_DE_COMING_DAYS = _DE_ANY_DAY + _more_days(_DE_ANY_DAY, _DE_SPACED_DAYTIME, "und|oder")
_DE_NOT_LAST = "".join(
    rf"(?<!{stem}{ending} )"
    for stem in ("letzt", "vergangen")
    for ending in ("e", "en", "er", "es", "em")
)
# "gelecek cumartesi", "bir sonraki cumartesi", "önümüzdeki hafta cumartesi", "haftaya cumartesi"
# ("geçen haftaya" is last week). "bu" goes with it, as "this" does: "bu önümüzdeki cumartesi
# akşamı" is not "bu akşam".
_TR_NEXT_STEM = r"(?:bu\s+)?(?:gelecek|onumuzdeki|bir\s+sonraki)"
_TR_WEEK = r"\s+hafta(?:ki|nin|ya)?"
_TR_HAFTAYA = r"(?<!gecen )(?<!gectigimiz )(?<!bu )haftaya"
_TR_NEXT = rf"(?:{_TR_NEXT_STEM}(?:{_TR_WEEK})?|{_TR_HAFTAYA})"
_TR_COMING_WEEK = rf"(?:{_TR_NEXT_STEM}{_TR_WEEK}|{_TR_HAFTAYA})"
# The weekend counts as a day here: "gelecek hafta sonu", "gelecek cuma ve hafta sonu".
_TR_ANY_DAY = rf"(?:(?:{'|'.join(_TR_DAYS)}){_TR_SUFFIX}|hafta\s?sonu\w*)"
_TR_DAYTIME = r"(?:\s+(?:gunu|sabahi|aksami|gecesi))?"
_TR_COMING_DAYS = _TR_ANY_DAY + _more_days(_TR_ANY_DAY, _TR_DAYTIME, r"ve|veya|ya\s+da|ile")
_COMING_WEEKDAY = re.compile(
    rf"\b{_DE_NEXT}\s+(?:woche\s+(?:am\s+)?)?{_DE_COMING_DAYS}\b"
    rf"|{_DE_NOT_LAST}\b{_DE_COMING_DAYS}{_DE_SPACED_DAYTIME}\s+(?:nachster|naechster|kommender)\s+woche\b"
    rf"|\b{_EN_NEXT}\s+(?:week(?:'s)?\s+(?:on\s+)?)?{_EN_COMING_DAYS}\b"
    rf"|(?<!last )(?<!past )(?<!previous )\b{_EN_COMING_DAYS}{_EN_DAYTIME}"
    r"\s+(?:of\s+)?next\s+week\b"
    rf"|\b{_TR_NEXT}\s+{_TR_COMING_DAYS}\b"
)
# What can stand beside a date and make it a coming one: those days, or a coming week or weekend.
# "gelecek" alone is no coming day: "20 Aralık, gelecek ay yine" (next month) dates the past event.
_COMING = re.compile(
    rf"{_COMING_WEEKDAY.pattern}|\b{_EN_NEXT}\s+week(?:end)?\b"
    rf"|\b{_DE_NEXT}\s+woche(?:nende)?\b|\b{_TR_COMING_WEEK}\b"
)
# All that may stand between the two: "next Saturday night, the 26th of December", "next Saturday
# (26 December)", "nächsten Samstag, den 26. Dezember", "next weekend, 26-27 December". Never a
# full stop, unless it ends a dotted date ("am 26.12., nächsten Samstag").
_BESIDE = re.compile(
    rf"(?:{_EN_DAYTIME}|{_DE_SPACED_DAYTIME}|{_TR_DAYTIME})(?:\.(?=,))?[\s,()–-]*"
    r"(?:(?:on\s+)?the\s+|on\s+|am\s+|den\s+)?"
    r"(?:\d{1,2}(?:st|nd|rd|th|\.)?\s*(?:-|–|and|und|ve|to|bis)\s*)?"
)
# The furthest "next week Saturday" is from the day it is said, and a day for the time zone.
_COMING_REACH_DAYS = 15
_LAST = rf"(?:last|this past|past|previous|gecen|gectigimiz|{_DE_LAST})"


def _weekday_before_last(weekday: int) -> Callable[[date], Span]:
    """ "vorletzten Samstag": the one before "last Saturday"."""

    last = _last_weekday(weekday)

    def span(day: date) -> Span:
        start, end = last(day)
        return start - timedelta(days=7), end - timedelta(days=7)

    return span


def _weekday_rules() -> list[_Rule]:
    rules = []
    days = list(zip(_EN_DAYS, _TR_DAYS, _DE_DAYS, strict=True))
    for index, (en, _tr, de) in enumerate(days):
        # Before "last <day>" and the bare day, which would read the most recent one.
        rules.append(
            _rule(
                f"the {en.capitalize()} before last",
                rf"\b(?:am\s+)?vorletzt(?:e|en|er|es|em)?\s+(?:{de}){_DE_DAYTIME}\b",
                _weekday_before_last(index),
            )
        )
    for index, (en, tr, de) in enumerate(days):
        name = en.capitalize()
        rules.append(
            _rule(
                f"last {name}",
                rf"\b(?:am\s+)?{_LAST}\s+(?:{en}|{tr}{_TR_SUFFIX}|(?:{de}){_DE_DAYTIME})\b",
                _last_weekday(index),
            )
        )
    for index, (en, tr, de) in enumerate(days):
        bare_tr = rf"{tr}\s+gunu" if tr == "pazar" else rf"{tr}(?:\s+gunu)?{_TR_SUFFIX}"
        rules.append(
            _rule(
                f"on {en.capitalize()}",
                rf"\b(?:(?:on\s+)?{en}(?:'s)?|{bare_tr}|(?:am\s+)?(?:{de}){_DE_DAYTIME})\b",
                _on_weekday(index),
            )
        )
    return rules


# Longest phrases first: a matched span is blanked before the next rule reads the text, so
# "the day before yesterday" is never also "yesterday" and "geçen hafta sonu" never "geçen hafta".
_RULES: tuple[_Rule, ...] = (
    _rule(
        "the day before yesterday",
        r"\b(?:the\s+)?day\s+before\s+yesterday\b|\b(?:evvelsi|onceki)\s+gun\w*|\bdunden\s+once\b"
        r"|\bvorgestern\w*",
        _days_ago(2),
    ),
    _rule(
        "a few days ago",
        r"\b(?:a\s+)?(?:few|several)\s+days\s+ago\b|\bbirkac\s+gun\s+once\b|\bbir\s+kac\s+gun\s+once\b"
        r"|\bvor\s+(?:ein\s+paar|einigen|wenigen)\s+tagen\b",
        lambda day: (day - timedelta(days=6), day - timedelta(days=2)),
    ),
    _Rule(
        "days ago",
        re.compile(rf"\b{_COUNT}\s+(?:days?\s+ago|gun\s+once)\b|\bvor\s+{_COUNT}\s+tag(?:en)?\b"),
        lambda m: _days_ago(_count(m)),
    ),
    _Rule(
        "weeks ago",
        re.compile(rf"\b{_COUNT}\s+(?:weeks?\s+ago|hafta\s+once)\b|\bvor\s+{_COUNT}\s+wochen?\b"),
        lambda m: _weeks_ago(_count(m)),
    ),
    _rule(
        "last weekend",
        r"\b(?:last|this\s+past|past|previous)\s+weekend\b|\b(?:gecen|gectigimiz)\s+hafta\s?sonu\w*"
        rf"|\b(?:am\s+)?{_DE_LAST}\s+wochenende\b",
        _last_weekend,
    ),
    _rule(
        "this weekend",
        r"\b(?:this|the|over\s+the|at\s+the)\s+weekend\b|\b(?:bu\s+)?hafta\s?sonu\w*"
        rf"|\b(?:am|u(?:e)?bers?|(?:an\s+)?{_DE_THIS})\s+wochenende\b",
        _this_weekend,
    ),
    _rule(
        "the past week",
        r"\b(?:this|the)\s+past\s+week\b",
        lambda day: (day - timedelta(days=7), day),
    ),
    _rule(
        "last week",
        r"\b(?:last|past|previous)\s+week\b|\b(?:gecen|gectigimiz)\s+hafta(?:ki|da|ya)?\b"
        rf"|\b{_DE_LAST}\s+woche\b",
        lambda day: (_week_start(day) - timedelta(days=7), day - _DAY),
    ),
    _rule(
        "this week",
        r"\b(?:earlier\s+)?this\s+week\b|\bbu\s+hafta(?:ki|da)?\b"
        rf"|\b{_DE_THIS}\s+woche\b",
        lambda day: (_week_start(day), day),
    ),
    _rule(
        "last month",
        r"\b(?:last|previous)\s+month\b|\b(?:gecen|gectigimiz)\s+ay(?:ki|da)?\b"
        rf"|\b{_DE_LAST}\s+monats?\b",
        _previous_month,
    ),
    _rule(
        "this month",
        r"\b(?:earlier\s+)?this\s+month\b|\bbu\s+ay(?:ki|da)?\b"
        rf"|\b{_DE_THIS}\s+monats?\b",
        lambda day: (day.replace(day=1), day),
    ),
    _rule(
        "yesterday",
        r"\byesterday\b|\blast\s+night\b|\bdun(?:ku)?\b"
        rf"|\bgestern\b|\bgestrig\w*|\b{_DE_LAST}\s+nacht\b",
        _days_ago(1),
    ),
    _rule(
        "today",
        r"\btoday\b|\btonight\b|\bthis\s+(?:morning|afternoon|evening)\b"
        r"|\bbugun\w*|\bbu\s+(?:sabah|aksam|gece|ogleden\s+sonra)\w*"
        # "heute Morgen" is this morning (blanked with "heute"); "Morgen" alone is tomorrow.
        r"|\bheute(?:\s+(?:morgen|fruh|vormittag|mittag|nachmittag|abend|nacht))?\b|\bheutig\w*",
        _days_ago(0),
    ),
    *_weekday_rules(),
)

# Per month: English names, then the folded Turkish one.
_MONTH_NAMES = (
    (("january", "jan"), "ocak"),
    (("february", "feb"), "subat"),
    (("march", "mar"), "mart"),
    (("april", "apr"), "nisan"),
    (("may",), "mayis"),
    (("june", "jun"), "haziran"),
    (("july", "jul"), "temmuz"),
    (("august", "aug"), "agustos"),
    (("september", "sept", "sep"), "eylul"),
    (("october", "oct"), "ekim"),
    (("november", "nov"), "kasim"),
    (("december", "dec"), "aralik"),
)
# Folded German names (KRI-1896) not already English; German writes the day first ("9. Dezember").
_GERMAN_MONTHS = (
    ("januar", "jan"),
    ("februar",),
    ("marz", "maerz"),
    (),
    ("mai",),
    ("juni",),
    ("juli",),
    (),
    (),
    ("oktober", "okt"),
    (),
    ("dezember", "dez"),
)
_MONTHS = {
    name: number
    for number, ((english, turkish), german) in enumerate(
        zip(_MONTH_NAMES, _GERMAN_MONTHS, strict=True), start=1
    )
    for name in (*english, turkish, *german)
}


def _alternation(names: Iterable[str]) -> str:
    return "(" + "|".join(sorted(names, key=len, reverse=True)) + ")"


_ORDINAL = r"(?:st|nd|rd|th)?"
# "9." is German for "9th".
_DAY_ORDINAL = r"(?:st|nd|rd|th|\.)?"
_YEAR = r"(?:,?\s+(\d{4}))?"
# "I now am 12.5 kg lighter", "den 10.5 km Lauf": an amount, not a day and month. "in" (inches)
# and "mi" (miles) are left out: "am 9.12 in Istanbul" is a date, and "Mi" is Wednesday.
_UNIT = (
    r"(?:%|(?:kg|kilos?|kilograms?|kilogramm|lbs?|pounds?|pfund|km|kilomet(?:er|re)s?|cm|mm|m"
    r"|met(?:er|re)s?|miles?|meilen|ft|feet|foot|inch(?:es)?|percent|prozent)\b)"
)
# (pattern, group order of year/month/day); month groups are names, the rest digits. Turkish
# writes the day first ("9 Aralık"), and "Ekim 2 gol" is "my team, 2 goals", so a month name
# comes first only in English.
_DATES: tuple[tuple[re.Pattern[str], tuple[int, int, int]], ...] = (
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), (1, 2, 3)),
    (re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b"), (3, 2, 1)),
    # German day and month without a year ("am 9.12.", "vom 9.12", "den 9.12."), only after a
    # German date word: a bare "1.2." ends "version 1.2." as often as it is a date, and an
    # explicit date overrides the creator's own time words. "I am 5.11" is English, and a number
    # with a unit is an amount. The empty group is the year.
    (
        re.compile(
            r"(?<!\bi\s)\b(?:am|vom|den)\s+(\d{1,2})\.(\d{1,2})()\b(?!\.\d)"
            rf"(?!\s*{_UNIT})"
        ),
        (3, 2, 1),
    ),
    (
        re.compile(
            rf"\b(\d{{1,2}}){_DAY_ORDINAL}\s+(?:of\s+)?{_alternation(_MONTHS)}\b\.?(?:'\w+)?{_YEAR}"
        ),
        (3, 2, 1),
    ),
    (
        re.compile(
            rf"\b{_alternation(n for english, _ in _MONTH_NAMES for n in english)}\.?\s+"
            rf"(\d{{1,2}}){_ORDINAL}\b{_YEAR}"
        ),
        (3, 1, 2),
    ),
)


def _folded_lines(said: str) -> str:
    """``loose_text`` of each line, so a clause can be told to end with its message."""
    return "\n".join(loose_text(line) for line in said.splitlines())


# "Last year on 26 December, next Saturday again": the creator names the past year, so the date is
# not the coming one. The cue counts only in the date's own clause and line (each message is a
# line): "last year we lost, 26 December, next Saturday, we play again" is still to come.
_DE_PAST = r"(?:letzt|vergangen|vorig)(?:e|en|er|es|em)"
_LAST_YEAR = (
    r"\b(?:(?:last|past|previous)\s+year(?:'s)?|(?:gecen|gectigimiz)\s+(?:yil|sene)\w*"
    rf"|{_DE_PAST}\s+jahr(?:e?s)?|vorjahr\w*)\b"
)
_YEAR_BEFORE_LAST = (
    r"\b(?:year\s+before\s+last|evvelki\s+(?:yil|sene)\w*"
    r"|vorletzt(?:e|en|er|es|em)\s+jahr(?:e?s)?)\b"
)
_YEARS_AGO = (
    rf"\b{_COUNT}\s+(?:years?\s+ago|(?:yil|sene)\s+(?:once|evvel)\w*)\b"
    rf"|\bvor\s+{_COUNT}\s+jahr(?:en)?\b"
)
_SOME_YEARS_AGO = (
    r"\byears\s+ago\b|\b(?:bir\s?kac\s+(?:yil|sene)|(?:yil|sene)lar)\s+(?:once|evvel)\w*"
    r"|\bvor\s+(?:ein\s+paar\s+|einigen\s+|wenigen\s+|vielen\s+)?jahren\b"
)
_LAST_SEASON = (
    r"\b(?:(?:last|past|previous)\s+season(?:'s)?|(?:gecen|gectigimiz)\s+sezon\w*"
    rf"|{_DE_PAST}\s+(?:saison|spielzeit))\b"
)
# "2024/25" is a season. A bare number is a year only with a word that says so ("in 2025", "im
# Jahr 2025", "2025 yılında", "2025 haben wir"), or right beside the date ("2025 am 26. Dezember"):
# "the 2025 champions" dates nothing.
_SEASON_YEAR = r"\b((?:19|20)\d{2})\s?[/-]\s?(?:\d{4}|\d{2})\b"
_CUED_YEAR = (
    r"\b(?:in|of|during|year|jahre?s?)\s+((?:19|20)\d{2})\b"
    r"|\b((?:19|20)\d{2})(?:\s+(?:yil|sene)\w*|'?[dt][ae](?:ki)?|\s+(?:haben?|hat|hatten?|war(?:en)?|wurden?|fand))\b"
)
# "The 2025 final was on 26 December", "2025 finali 26 Aralık'taydı": an event named by its year
# and told in the past tense. "The 2025 final is on ..." may still be to come.
_PAST_EVENT_YEAR = (
    r"\b((?:19|20)\d{2})(?:er)?\s+(?:\w+\s+){0,2}(?:"
    r"(?:finals?|match|game|derby)\s+(?:was(?:\s+(?:played|held))?|took\s+place)(?=\s+on\b)"
    r"|\w*(?:finale|spiel|derby)\s+(?:war|fand)(?=\s+am\b)"
    r"|(?:final|mac|derbi)\w*"
    r"(?=\s+\d{1,2}\s+[a-z]+(?:'?[dt]aydi|(?:'?[dt]a)?\s+(?:oynandi|yapildi))\b))"
)
_BARE_YEAR = r"(?<![\d.,])(?<!since )(?<!seit )\b((?:19|20)\d{2})\b"


def _season_year(start: int, month: int) -> int:
    """The calendar year of ``month`` in the season that starts in the summer of ``start``."""
    return start if month >= 7 else start + 1


def _named_year(match: re.Match[str]) -> int:
    return int(next(group for group in match.groups() if group is not None))


# (pattern, the year it gives a date in ``month`` said on ``today``); of two that end together the
# first wins, so "two years ago" is never just "years ago" and "in 2025" never the bare number.
_YEAR_CUES: tuple[tuple[re.Pattern[str], Callable[[re.Match[str], date, int], int]], ...] = (
    (re.compile(_LAST_YEAR), lambda _m, today, _month: today.year - 1),
    (re.compile(_YEAR_BEFORE_LAST), lambda _m, today, _month: today.year - 2),
    (re.compile(_YEARS_AGO), lambda m, today, _month: today.year - _count(m)),
    # No number of years: the most recent past one, as for any date without a year.
    (re.compile(_SOME_YEARS_AGO), lambda _m, today, _month: today.year - 1),
    (
        re.compile(_LAST_SEASON),
        lambda _m, today, month: _season_year(today.year - (2 if today.month < 7 else 1), month),
    ),
    (re.compile(_SEASON_YEAR), lambda m, _today, month: _season_year(_named_year(m), month)),
    (re.compile(_CUED_YEAR), lambda m, _today, _month: _named_year(m)),
    (re.compile(_PAST_EVENT_YEAR), lambda m, _today, _month: _named_year(m)),
    (re.compile(_BARE_YEAR), lambda m, _today, _month: _named_year(m)),
)
_SAME_CLAUSE = re.compile(r",?[^.,;:!?\n]*")
_YEAR_AFTER = re.compile(r"[^\S\n]+(?:(?:of|in|im|des|the|back)\s+)*")


def _without_dated_years(text: str) -> str:
    """``text`` with every date that has its own year blanked: that year is no other date's."""
    for pattern, (y, _m, _d) in _DATES:
        text = pattern.sub(
            lambda hit, y=y: " " * len(hit.group(0)) if hit.group(y) else hit.group(0), text
        )
    return text


def _past_year(text: str, match: re.Match[str], month: int, today: date) -> int | None:
    """The past year the creator puts this date in ("last year on 26 December", "26 Aralık iki yıl
    önce"), or ``None``. The cue nearest before the date decides."""
    start = _YEAR_AFTER.match(text, match.end())
    cues = [
        (cue.end(), -rank, read(cue, today, month), pattern.pattern == _BARE_YEAR)
        for rank, (pattern, read) in enumerate(_YEAR_CUES)
        for cue in pattern.finditer(text)
        if cue.end() <= match.start()
        or (
            pattern.pattern != _BARE_YEAR
            and start is not None
            and match.end() < cue.start() <= start.end()
        )
    ]
    year = None
    for end, _rank, named, bare in sorted(cues, reverse=True):
        if end > match.start():
            year = named
            break
        between = text[end : match.start()]
        if not _SAME_CLAUSE.fullmatch(between) or _COMING.search(between):
            break
        if bare and not _BESIDE.fullmatch(between):
            continue
        year = named
        break
    return year if year is not None and date(year, month, 1) < today.replace(day=1) else None


def _is_coming(text: str, match: re.Match[str], month: int, day: int, today: date) -> bool:
    """Whether a date without a year is the coming day named beside it ("next Saturday, 26
    December"). A date that is not about to come ("next Saturday, 9 December was ...") is past."""
    ahead = (today + timedelta(days=n) for n in range(1, _COMING_REACH_DAYS + 1))
    if (month, day) not in {(soon.month, soon.day) for soon in ahead}:
        return False
    return any(
        _BESIDE.fullmatch(text, coming.end(), match.start())
        if coming.end() <= match.start()
        else _BESIDE.fullmatch(text, match.end(), coming.start())
        for coming in _COMING.finditer(text)
        if coming.end() <= match.start() or match.end() <= coming.start()
    )


def _explicit_dates(text: str, today: date) -> tuple[list[date], str]:
    """The dates in ``text`` (lines kept), and ``text`` with them blanked. A coming date is
    blanked only: like every future word it gives no window."""
    found: list[date] = []
    said = text  # Blanking keeps every position, so matches index into this too.
    cues = _without_dated_years(text)
    for pattern, (y, m, d) in _DATES:
        for match in pattern.finditer(text):
            month_raw = match.group(m)
            month = int(month_raw) if month_raw.isdigit() else _MONTHS[month_raw]
            year_raw = match.group(y)
            try:
                past = None if year_raw else _past_year(cues, match, month, today)
                settled = bool(year_raw) or past is not None
                year = int(year_raw) if year_raw else past or today.year
                day = date(year, month, int(match.group(d)))
                if not settled and _is_coming(said, match, month, day.day, today):
                    continue
                if not settled and day > today + _DAY:
                    # No year: the most recent one (footage is filmed in the past).
                    day = day.replace(year=today.year - 1)
            except ValueError:
                continue
            found.append(day)
        text = pattern.sub(lambda hit: " " * len(hit.group(0)), text)
    return found, text


def _relative(text: str, today: date) -> tuple[list[Span], list[str]]:
    spans: list[Span] = []
    labels: list[str] = []
    text = _COMING_WEEKDAY.sub(lambda hit: " " * len(hit.group(0)), text)
    for rule in _RULES:
        for match in rule.pattern.finditer(text):
            reading = rule.span(match)
            spans.extend(reading(today + timedelta(days=shift)) for shift in (-1, 0, 1))
            label = (
                f"{_count(match)} {rule.label}"
                if rule.label in ("days ago", "weeks ago")
                else rule.label
            )
            if label not in labels:
                labels.append(label)
        text = rule.pattern.sub(lambda hit: " " * len(hit.group(0)), text)
    return spans, labels


def _texts_by_day(messages: Sequence[tuple[str, date]]) -> list[tuple[str, date]]:
    """Each day's messages as one text (a date typed over two messages still reads), days in the
    order first sent."""
    by_day: dict[date, list[str]] = {}
    for text, day in messages:
        by_day.setdefault(day, []).append(text)
    return [("\n".join(texts), day) for day, texts in by_day.items()]


def _footage(times: Iterable[datetime], today: date) -> Span | None:
    days = sorted(
        moment.astimezone(UTC).date()
        for moment in times
        if moment.tzinfo is not None and moment.astimezone(UTC).date() <= today + _DAY
    )
    if not days or days[-1] - days[0] > _MAX_FOOTAGE_SPAN:
        return None
    return days[0] - _DAY, days[-1] + _DAY


def resolve_relative_window(
    utterance: str,
    today: date,
    clip_capture_times: Sequence[datetime] | None = None,
    dated_messages: Sequence[tuple[str, date]] | None = None,
) -> EventWindow | None:
    """The dates the creator's event lies within, or ``None`` when nothing dates it.

    An explicit date in the creator's words wins. Otherwise footage capture dates are the
    stronger source: they narrow the creator's time words when the two overlap and date the
    event alone when they do not. Time words alone give the window when there is no usable
    footage.

    ``dated_messages`` is ``utterance`` as the messages it joins, each with the UTC day it was
    sent: a message's words are read on its own day, not on ``today`` (the newest message's
    day, which still bounds the footage). Without them ``utterance`` is read on ``today``, and
    words read against a later day (a thread resumed days after "last week") no longer point at
    the event; the footage still does.
    """
    readings: list[tuple[str, date]] = []
    explicit: list[date] = []
    for said, day in _texts_by_day(dated_messages) if dated_messages else [(utterance, today)]:
        found, rest = _explicit_dates(_folded_lines(said or ""), day)
        explicit.extend(found)
        readings.append((rest.replace("\n", " "), day))
    if explicit:
        return EventWindow(
            start=min(explicit),
            end=max(explicit),
            basis="explicit",
            phrase=", ".join(sorted({day.isoformat() for day in explicit})),
        )
    spans: list[Span] = []
    labels: list[str] = []
    for rest, day in readings:
        read, named = _relative(rest, day)
        spans.extend(read)
        labels += [label for label in named if label not in labels]
    words = (
        EventWindow(
            start=min(start for start, _ in spans),
            end=max(end for _, end in spans),
            basis="relative_phrase",
            phrase=", ".join(labels),
        )
        if spans
        else None
    )
    filmed = _footage(clip_capture_times or (), today)
    if filmed is None:
        return words
    if words is not None and filmed[0] <= words.end and words.start <= filmed[1]:
        return EventWindow(
            start=max(filmed[0], words.start),
            end=min(filmed[1], words.end),
            basis="footage_capture",
            phrase=words.phrase,
        )
    return EventWindow(start=filmed[0], end=filmed[1], basis="footage_capture")
