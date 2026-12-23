"""2026 recap Montage mode (`recap_2026`). Opt-in only.

A recap is a short open, a fast burst of the creator's own photos and videos,
highlight breathers, and a calm settle. Non-recap montages never import the
cut floors from this module.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.pipeline.glossary_pacing import CutNominal
from app.text_fold import upper as text_upper

MODE = "recap_2026"
FPS = 30
FLOOR_S = 0.2
OPEN_LO, OPEN_HI, OPEN_T = 1.5, 2.5, 2.0
BURST_LO, BURST_HI, BURST_T = 0.22, 0.45, 0.33
HIGHLIGHT_LO, HIGHLIGHT_HI, HIGHLIGHT_T = 1.2, 1.8, 1.5
CLOSE_LO, CLOSE_HI, CLOSE_T = 2.0, 2.5, 2.2
FADE_OUT_S = 1.5
# Snapshot ``fast_cuts`` currently cap at 80; motion-runtime slots are 120.
MAX_SLOTS = 80
MAX_SECONDS = 240.0
MONTH_MIN_SPAN_S = 0.8
MAX_HIGHLIGHTS = 5
MAX_AI_BREATHERS = 3
CALLOUT_MAX_CHARS = 28
CALLOUT_MAX_WORDS = 5

MONTHS = {
    "en": (
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ),
    "tr": (
        "Ocak",
        "Şubat",
        "Mart",
        "Nisan",
        "Mayıs",
        "Haziran",
        "Temmuz",
        "Ağustos",
        "Eylül",
        "Ekim",
        "Kasım",
        "Aralık",
    ),
    "de": (
        "Januar",
        "Februar",
        "März",
        "April",
        "Mai",
        "Juni",
        "Juli",
        "August",
        "September",
        "Oktober",
        "November",
        "Dezember",
    ),
}

SUBTITLE = {"en": "recap", "tr": "özetim", "de": "Rückblick"}

DISCLOSURE = {
    ("en", "chronological"): (
        "2026 recap: a quick opening title, fast photo and video cuts month by month, "
        "pauses on your highlights, and a calm ending"
    ),
    ("en", "event_highlight"): (
        "2026 recap: a quick opening title, fast photo and video cuts, "
        "pauses on your highlights, and a calm ending"
    ),
    ("tr", "chronological"): (
        "2026 özeti: kısa bir açılış başlığı, ay ay hızlı fotoğraf ve video geçişleri, "
        "öne çıkan anlarında duraklamalar ve sakin bir final"
    ),
    ("tr", "event_highlight"): (
        "2026 özeti: kısa bir açılış başlığı, hızlı fotoğraf ve video geçişleri, "
        "öne çıkan anlarında duraklamalar ve sakin bir final"
    ),
    ("de", "chronological"): (
        "2026-Rückblick: ein kurzer Titel zum Auftakt, schnelle Foto- und Videowechsel "
        "Monat für Monat, Pausen bei deinen Highlights und ein ruhiges Ende"
    ),
    ("de", "event_highlight"): (
        "2026-Rückblick: ein kurzer Titel zum Auftakt, schnelle Foto- und Videowechsel, "
        "Pausen bei deinen Highlights und ein ruhiges Ende"
    ),
}

_ASK = re.compile(
    r"(?:"
    r"2026\s+recap|year[-\s]?end\s+recap|recap\s+of\s+2026|2026\s+year\s+in\s+review|"
    r"highlights\s+of\s+2026|2026\s+highlights|"
    r"2026\s+özeti|yıl\s+sonu\s+özeti|2026['’]nın\s+en\s+iyi\s+anları|"
    r"2026[-\s]?rückblick|jahresrückblick\s+2026"
    r")",
    re.IGNORECASE,
)
_HIGHLIGHTS_ONLY = re.compile(
    r"(?:highlights\s+of\s+2026|2026\s+highlights|2026['’]nın\s+en\s+iyi\s+anları)",
    re.IGNORECASE,
)
_NAMED_HIGHLIGHT = re.compile(
    r"(?:the\s+)?(.+?)\s+(?:was|were)\s+(?:the\s+|a\s+)?highlight",
    re.IGNORECASE,
)


def recap_ask_in_turn(text: str | None) -> bool:
    return bool(text and _ASK.search(text))


def highlights_only_ask(text: str | None) -> bool:
    return bool(text and _HIGHLIGHTS_ONLY.search(text))


def named_highlights_in_ask(text: str | None) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    for match in _NAMED_HIGHLIGHT.finditer(text):
        words = " ".join(match.group(1).split())
        if words:
            found.append(words)
    return found


def is_recap(strategy: Mapping[str, Any] | None) -> bool:
    return bool(strategy) and strategy.get("montage_mode") == MODE


def language_of(value: object) -> str:
    raw = str(value or "en").lower()
    return raw if raw in MONTHS else "en"


def month_name(month: int, language: str) -> str:
    names = MONTHS[language_of(language)]
    if 1 <= month <= 12:
        return names[month - 1]
    return names[0]


def month_ticker(month: int, language: str) -> str:
    """Month ticker copy: uppercase, with Turkish i/ı rules when the recap is Turkish."""
    lang = language_of(language)
    return text_upper(month_name(month, lang), lang)


def title_lines(language: str, creator_title: str | None = None) -> tuple[str, str]:
    if creator_title and creator_title.strip():
        words = creator_title.strip()
        if "\n" in words:
            first, second = words.split("\n", 1)
            return first.strip() or "2026", second.strip() or SUBTITLE[language_of(language)]
        return words, SUBTITLE[language_of(language)]
    return "2026", SUBTITLE[language_of(language)]


def disclosure_line(language: str, submode: str) -> str:
    key = (
        language_of(language),
        submode if submode in {"chronological", "event_highlight"} else "chronological",
    )
    return DISCLOSURE[key]


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is None:
        return None
    return value


def month_of(capture: datetime | None, zone: str | None) -> int | None:
    taken = _aware(capture)
    if taken is None:
        return None
    if zone:
        try:
            taken = taken.astimezone(ZoneInfo(zone))
        except Exception:
            taken = taken.astimezone(ZoneInfo("UTC"))
    return taken.month


def year_of(capture: datetime | None, zone: str | None) -> int | None:
    taken = _aware(capture)
    if taken is None:
        return None
    if zone:
        try:
            taken = taken.astimezone(ZoneInfo(zone))
        except Exception:
            taken = taken.astimezone(ZoneInfo("UTC"))
    return taken.year


def dated_months(clips: Sequence[Any], zone: str | None) -> set[int]:
    months: set[int] = set()
    for clip in clips:
        month = month_of(getattr(clip, "capture_time", None), zone)
        if month is not None:
            months.add(month)
    return months


def choose_submode(
    clips: Sequence[Any],
    *,
    zone: str | None,
    highlights_only: bool,
) -> str:
    dated = [clip for clip in clips if _aware(getattr(clip, "capture_time", None)) is not None]
    if highlights_only or len(dated) < 2 or len(dated_months(clips, zone)) < 2:
        return "event_highlight"
    return "chronological"


def _fit_role(target: float, lo: float, hi: float, duration: float, *, still: bool) -> CutNominal:
    if duration > 0 and not still:
        duration = math.floor(duration * 1000) / 1000
    cap = duration if duration > 0 and not still else hi
    note = None
    if duration > 0 and not still and duration + 1e-6 < lo:
        note = "clip"
        cap = min(cap, duration)
    nominal = min(target, cap) if cap > 0 else target
    if cap + 1e-9 >= lo:
        nominal = min(max(nominal, lo), cap)
    elif cap > 0:
        nominal = max(FLOOR_S, min(nominal, cap)) if cap >= FLOOR_S else cap
    nominal = max(nominal, min(FLOOR_S, nominal if nominal > 0 else FLOOR_S))
    if nominal < FLOOR_S and (still or duration <= 0 or duration >= FLOOR_S):
        nominal = FLOOR_S
    hi_s = min(hi, cap) if 0 < cap < hi else hi
    lo_s = min(lo, nominal)
    return CutNominal("cut", round(nominal, 3), lo_s, max(hi_s, nominal), note)


def recap_nominals(
    clips: Sequence[Any],
    highlight_ids: Sequence[str],
) -> list[CutNominal]:
    n = len(clips)
    highlights = set(highlight_ids)
    out: list[CutNominal] = []
    for index, clip in enumerate(clips):
        still = getattr(clip, "kind", "video") == "image"
        duration = float(getattr(clip, "duration_s", 0.0) or 0.0)
        media_id = getattr(clip, "media_id", "")
        if n == 1:
            role, target, lo, hi = "open", OPEN_T, OPEN_LO, OPEN_HI
        elif index == 0:
            role, target, lo, hi = "open", OPEN_T, OPEN_LO, OPEN_HI
        elif index == n - 1:
            role, target, lo, hi = "close", CLOSE_T, CLOSE_LO, CLOSE_HI
        elif media_id in highlights:
            role, target, lo, hi = "highlight", HIGHLIGHT_T, HIGHLIGHT_LO, HIGHLIGHT_HI
        else:
            role, target, lo, hi = "burst", BURST_T, BURST_LO, BURST_HI
        fitted = _fit_role(target, lo, hi, duration, still=still)
        out.append(CutNominal(role, fitted.nominal_s, fitted.lo_s, fitted.hi_s, fitted.note))
    return out


def half_beat_grid(beats: Sequence[float]) -> list[float]:
    times = sorted({float(beat) for beat in beats if math.isfinite(float(beat))})
    if len(times) < 2:
        return times
    gaps = [times[i + 1] - times[i] for i in range(len(times) - 1) if times[i + 1] > times[i]]
    if not gaps:
        return times
    ordered = sorted(gaps)
    median = ordered[len(ordered) // 2]
    if median <= 0.45:
        return times
    extra = [(times[i] + times[i + 1]) / 2 for i in range(len(times) - 1)]
    return sorted({*times, *extra})


def full_beats(beats: Sequence[float]) -> list[float]:
    return sorted({float(beat) for beat in beats if math.isfinite(float(beat))})


def early_window_start(clip: Any, duration_s: float) -> float:
    """Cut in two frames before the strongest analysed moment."""
    start = 0.0
    analysis = getattr(clip, "analysis", None)
    moments = analysis.get("best_moments") if isinstance(analysis, Mapping) else None
    best_energy = -1.0
    peak = None
    for moment in moments if isinstance(moments, list) else []:
        if not isinstance(moment, dict):
            continue
        try:
            moment_start = float(moment.get("start_s"))
        except (TypeError, ValueError):
            continue
        energy = moment.get("energy", 0)
        energy_value = float(energy) if isinstance(energy, (int, float)) else 0.0
        if math.isfinite(moment_start) and energy_value > best_energy:
            best_energy = energy_value
            peak = moment_start
            try:
                end = float(moment.get("end_s"))
            except (TypeError, ValueError):
                end = None
            if end is not None and math.isfinite(end) and end > moment_start:
                peak = moment_start + (end - moment_start) * 0.5
    if peak is not None:
        start = peak - (2 / FPS)
    latest = max(0.0, float(getattr(clip, "duration_s", 0.0) or 0.0) - duration_s)
    return round(min(max(0.0, start), latest), 3)


def trim_callout(text: str) -> str:
    words = [part for part in str(text or "").split() if part]
    fillers = {
        "going",
        "to",
        "the",
        "a",
        "an",
        "my",
        "our",
        "was",
        "were",
        "highlight",
        "that",
        "this",
    }
    kept = [word for word in words if word.casefold() not in fillers] or words
    if len(kept) > CALLOUT_MAX_WORDS:
        kept = kept[-CALLOUT_MAX_WORDS:]
    line = " ".join(kept)
    if len(line) > CALLOUT_MAX_CHARS:
        noun = kept[-1] if kept else line
        line = noun[:CALLOUT_MAX_CHARS]
    return line


def _item_score(clip: Any) -> float:
    analysis = getattr(clip, "analysis", None)
    if not isinstance(analysis, Mapping):
        return 0.0
    score = analysis.get("hook_score", 0)
    value = float(score) if isinstance(score, (int, float)) else 0.0
    moments = analysis.get("best_moments")
    if isinstance(moments, list):
        for moment in moments:
            if isinstance(moment, dict) and isinstance(moment.get("energy"), (int, float)):
                value = max(value, float(moment["energy"]))
    return value


def pick_highlight_items(
    clips: Sequence[Any],
    groups: Sequence[Sequence[str]],
) -> list[str]:
    by_id = {getattr(clip, "media_id", ""): clip for clip in clips}
    picked: list[str] = []
    for group in groups:
        members = [by_id[media_id] for media_id in group if media_id in by_id]
        if not members:
            continue
        best = max(members, key=_item_score)
        picked.append(best.media_id)
    return picked


def space_breathers(order: Sequence[str], highlight_ids: Sequence[str]) -> list[str]:
    """Keep at least two burst cuts between breathers; prefer the earlier listed id."""
    index = {media_id: i for i, media_id in enumerate(order)}
    kept: list[str] = []
    for media_id in highlight_ids:
        if media_id not in index:
            continue
        if any(abs(index[media_id] - index[other]) < 3 for other in kept):
            continue
        kept.append(media_id)
    kept.sort(key=lambda media_id: index[media_id])
    return kept


@dataclass
class RecapPlanBits:
    submode: str
    highlight_ids: list[str] = field(default_factory=list)
    callouts: dict[str, str] = field(default_factory=dict)
    ai_breather_ids: list[str] = field(default_factory=list)
    month_by_id: dict[str, int] = field(default_factory=dict)
    omitted_months: list[dict[str, Any]] = field(default_factory=list)
    dropped_ids: list[str] = field(default_factory=list)
    years: list[int] = field(default_factory=list)
    month_timezone_basis: str = "utc"
    opening_swapped: bool = False


def thin_items(
    clips: Sequence[Any],
    *,
    highlight_ids: Sequence[str],
    month_by_id: Mapping[str, int],
    submode: str,
) -> tuple[list[Any], list[str]]:
    items = list(clips)
    if len(items) <= MAX_SLOTS:
        estimate = OPEN_T + CLOSE_T + max(0, len(items) - 2) * BURST_T
        if estimate <= MAX_SECONDS:
            return items, []
    keep = {clips[0].media_id, clips[-1].media_id, *highlight_ids} if clips else set()
    burst = [clip for clip in items if clip.media_id not in keep]
    budget = max(0, MAX_SLOTS - len(keep))
    if len(burst) <= budget:
        return items, []
    if submode == "chronological" and month_by_id:
        buckets: dict[int, list[Any]] = {}
        for clip in burst:
            buckets.setdefault(month_by_id.get(clip.media_id, 0), []).append(clip)
        chosen: list[Any] = []
        keys = sorted(buckets)
        while len(chosen) < budget and any(buckets[key] for key in keys):
            for key in keys:
                if buckets[key] and len(chosen) < budget:
                    chosen.append(buckets[key].pop(0))
        kept_ids = keep | {clip.media_id for clip in chosen}
    else:
        step = len(burst) / budget if budget else len(burst)
        chosen = (
            [burst[min(len(burst) - 1, int(i * step))] for i in range(budget)] if budget else []
        )
        kept_ids = keep | {clip.media_id for clip in chosen}
    kept = [clip for clip in items if clip.media_id in kept_ids]
    dropped = [clip.media_id for clip in items if clip.media_id not in kept_ids]
    return kept, dropped


def assign_months(
    clips: Sequence[Any],
    zone: str | None,
) -> dict[str, int]:
    months: dict[str, int] = {}
    last: int | None = None
    pending: list[str] = []
    for clip in clips:
        month = month_of(getattr(clip, "capture_time", None), zone)
        if month is None:
            pending.append(clip.media_id)
            continue
        for media_id in pending:
            months[media_id] = last or month
        pending = []
        months[clip.media_id] = month
        last = month
    if last is not None:
        for media_id in pending:
            months[media_id] = last
    return months
