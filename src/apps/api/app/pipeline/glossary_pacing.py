"""Phase 1 montage pacing curves. Flag off leaves cut lengths untouched.

Curves read bands from the glossary and fall back to the compiled defaults when
the file cannot load. Section analysis is not on the montage strategy, so
``clustered_burst`` is selected only by an explicit creator ask in Phase 1.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.pipeline.glossary import term_params

MIN_VIDEO_CUT_S = 0.4
_HOURGLASS = {
    "open_hold_s": (5.0, 6.0),
    "open_target_s": 5.5,
    "middle_cut_s": (1.0, 1.5),
    "middle_target_s": 1.2,
    "close_hold_s": (2.0, 2.5),
    "close_target_s": 2.2,
    "still_cap_s": 3.0,
}
_CLUSTERED = {
    "hold_s": (3.0, 5.0),
    "hold_target_s": 4.0,
    "burst_cut_s": (0.8, 1.2),
    "burst_target_s": 1.0,
    "still_cap_s": 3.0,
}
_STEADY = {"cut_s": (1.0, 1.4), "cut_target_s": 1.2}

FAST_DISCLOSURE = ("the cuts follow a fast pace", "kesimler hızlı tempoda")
FAST_DIRECTION = ("it is cut as a fast montage", "hızlı bir montaj olarak kesiliyor")
HOURGLASS_DISCLOSURE = (
    "the cuts open long, tighten in the middle, and settle at the end",
    "kesimler uzun açılıyor, ortada sıkılaşıyor ve sonda yerleşiyor",
)
PHRASE_DISCLOSURE = (
    "the cuts follow the song in short phrases",
    "kesimler şarkıyı kısa cümlelerle izliyor",
)


@dataclass(frozen=True)
class CutNominal:
    role: str
    nominal_s: float
    lo_s: float
    hi_s: float
    note: str | None = None


def _pair(params: dict, key: str, default: tuple[float, float]) -> tuple[float, float]:
    raw = params.get(key, default)
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        return float(raw[0]), float(raw[1])
    return default


def _num(params: dict, key: str, default: float) -> float:
    raw = params.get(key, default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _fit(
    target: float, lo: float, hi: float, duration: float, *, still: bool, still_cap: float
) -> CutNominal:
    # The snapshot stores clip length in whole milliseconds. A 0.298333s clip
    # is 0.298s there, and a curve target that keeps the extra fraction fails
    # the capacity check by that remainder.
    if duration > 0 and not still:
        duration = math.floor(duration * 1000) / 1000
    cap = duration if duration > 0 else hi
    note = None
    if still:
        cap = min(cap, still_cap)
        if target > still_cap + 1e-9:
            note = "still"
    if duration > 0 and duration + 1e-6 < lo:
        note = note or "clip"
        cap = min(cap, duration)
    nominal = min(target, cap)
    if cap + 1e-9 >= lo:
        nominal = min(max(nominal, lo), cap)
    hi_s = min(hi, cap) if cap < hi else hi
    lo_s = min(lo, nominal)
    return CutNominal("cut", nominal, lo_s, max(hi_s, nominal), note)


def hourglass_nominals(clips: Sequence[Any]) -> list[CutNominal]:
    params = term_params("hourglass_pacing")
    open_lo, open_hi = _pair(params, "open_hold_s", _HOURGLASS["open_hold_s"])
    mid_lo, mid_hi = _pair(params, "middle_cut_s", _HOURGLASS["middle_cut_s"])
    close_lo, close_hi = _pair(params, "close_hold_s", _HOURGLASS["close_hold_s"])
    open_t = _num(params, "open_target_s", _HOURGLASS["open_target_s"])
    mid_t = _num(params, "middle_target_s", _HOURGLASS["middle_target_s"])
    close_t = _num(params, "close_target_s", _HOURGLASS["close_target_s"])
    still_cap = _num(params, "still_cap_s", _HOURGLASS["still_cap_s"])
    n = len(clips)
    close_n = 2 if n >= 6 else 1
    out: list[CutNominal] = []
    for index, clip in enumerate(clips):
        still = getattr(clip, "kind", "video") == "image"
        duration = float(getattr(clip, "duration_s", 0.0) or 0.0)
        if index == 0:
            role, target, lo, hi = "open", open_t, open_lo, open_hi
        elif index >= n - close_n:
            role, target, lo, hi = "close", close_t, close_lo, close_hi
        else:
            role, target, lo, hi = "middle", mid_t, mid_lo, mid_hi
        fitted = _fit(target, lo, hi, duration, still=still, still_cap=still_cap)
        out.append(
            CutNominal(
                role,
                fitted.nominal_s,
                fitted.lo_s,
                fitted.hi_s,
                fitted.note if role == "open" or fitted.note == "clip" else None,
            )
        )
    return out


def _cluster_roles(n: int) -> list[str]:
    """Start on a hold, bursts of 4–6 (prefer 5), and always end on a hold."""
    if n < 2:
        return ["hold"] * n
    roles: list[str] = ["hold"]
    remaining = n - 1
    while remaining > 1:
        room = remaining - 1
        burst = min(5, room)
        if burst < 4:
            roles.extend(["hold"] * room)
            remaining = 1
            break
        roles.extend(["burst"] * burst)
        remaining -= burst
        if remaining > 1:
            roles.append("hold")
            remaining -= 1
    roles.append("hold")
    if len(roles) != n:
        roles = (roles + ["hold"] * n)[:n]
        roles[0] = "hold"
        roles[-1] = "hold"
    return roles


def clustered_nominals(clips: Sequence[Any]) -> list[CutNominal]:
    params = term_params("clustered_burst")
    hold_lo, hold_hi = _pair(params, "hold_s", _CLUSTERED["hold_s"])
    burst_lo, burst_hi = _pair(params, "burst_cut_s", _CLUSTERED["burst_cut_s"])
    hold_t = _num(params, "hold_target_s", _CLUSTERED["hold_target_s"])
    burst_t = _num(params, "burst_target_s", _CLUSTERED["burst_target_s"])
    still_cap = _num(params, "still_cap_s", _CLUSTERED["still_cap_s"])
    roles = _cluster_roles(len(clips))
    out: list[CutNominal] = []
    for role, clip in zip(roles, clips, strict=True):
        still = getattr(clip, "kind", "video") == "image"
        duration = float(getattr(clip, "duration_s", 0.0) or 0.0)
        if role == "hold":
            fitted = _fit(hold_t, hold_lo, hold_hi, duration, still=still, still_cap=still_cap)
        else:
            fitted = _fit(burst_t, burst_lo, burst_hi, duration, still=still, still_cap=still_cap)
        out.append(CutNominal(role, fitted.nominal_s, fitted.lo_s, fitted.hi_s, fitted.note))
    return out


def steady_nominals(clips: Sequence[Any]) -> list[CutNominal]:
    params = term_params("phrase_synced_cut")
    lo, hi = _pair(params, "cut_s", _STEADY["cut_s"])
    target = _num(params, "cut_target_s", _STEADY["cut_target_s"])
    out: list[CutNominal] = []
    for clip in clips:
        duration = float(getattr(clip, "duration_s", 0.0) or 0.0)
        still = getattr(clip, "kind", "video") == "image"
        if 0 < duration < MIN_VIDEO_CUT_S and not still:
            duration = math.floor(duration * 1000) / 1000
            out.append(CutNominal("phrase", duration, duration, duration, "clip"))
            continue
        fitted = _fit(target, lo, hi, duration, still=still, still_cap=3.0)
        # Keep the 1.0–1.4s band so beat snap can move a boundary onto a beat.
        # Collapsing hi to the 1.2s nominal leaves every cut pinned and unsnapped.
        out.append(
            CutNominal(
                "phrase",
                fitted.nominal_s,
                fitted.lo_s,
                fitted.hi_s,
                fitted.note,
            )
        )
    return out


def nominals_for(
    curve_id: str,
    clips: Sequence[Any],
    *,
    highlight_ids: Sequence[str] = (),
) -> list[CutNominal]:
    if curve_id == "hourglass":
        return hourglass_nominals(clips)
    if curve_id == "clustered_burst":
        return clustered_nominals(clips)
    if curve_id == "steady_phrase":
        return steady_nominals(clips)
    if curve_id == "recap_2026":
        from app.pipeline.recap_2026 import recap_nominals  # noqa: PLC0415

        return recap_nominals(clips, highlight_ids)
    raise ValueError(curve_id)


def explicit_burst_ask(strategy: dict | None) -> bool:
    """The planner pins ``pacing_curve`` before approval. The worker reads that pin."""
    if not strategy:
        return False
    return strategy.get("pacing_curve") == "clustered_burst"


def select_pacing_curve(
    *,
    enabled: bool,
    n: int,
    song: bool,
    creator_pace: bool,
    creator_length: bool,
    approved_windows: bool,
    holds: bool,
    labels: bool,
    cadence: bool,
    story: bool,
    spoken: bool,
    freezes: bool,
    clip_speed: bool,
    explicit_burst: bool,
    recap: bool = False,
    recap_creator_labels: bool = False,
) -> tuple[str | None, str | None]:
    """Return ``(curve_id, skip_reason)``. A skip leaves every cut length as on main."""
    if recap:
        # Recap text is mode-owned, so month and highlight labels do not count as
        # creator labels. Explicit creator pace, length, holds, cadence and order
        # still win. The recap curve also runs on a song.
        if not enabled:
            return None, "flag_off"
        if approved_windows:
            return None, "approved_windows"
        if creator_length:
            return None, "creator_length"
        if holds or freezes:
            return None, "creator_holds"
        if recap_creator_labels:
            return None, "labels"
        if cadence:
            return None, "montage_cadence"
        if creator_pace:
            return None, "creator_pace"
        if story:
            return None, "story_direction"
        if spoken:
            return None, "spoken_holds"
        if clip_speed:
            return None, "clip_speed"
        return "recap_2026", None
    if not enabled:
        return None, "flag_off"
    if approved_windows:
        return None, "approved_windows"
    if creator_length:
        return None, "creator_length"
    if holds or freezes:
        return None, "creator_holds"
    if labels:
        return None, "labels"
    if cadence:
        return None, "montage_cadence"
    if creator_pace:
        return None, "creator_pace"
    if story:
        return None, "story_direction"
    if spoken:
        return None, "spoken_holds"
    if clip_speed:
        return None, "clip_speed"
    if song:
        return "steady_phrase", None
    if explicit_burst and n >= 6:
        return "clustered_burst", None
    if n >= 6:
        return "hourglass", None
    return None, "too_few_cuts"


def disclosure_pair(
    strategy: dict | None, *, song: bool = False
) -> tuple[tuple[str, str], tuple[str, str]]:
    """EN/TR (pacing, direction) instead-lines. Fast wording stays when the curve would not run."""
    from app.config import settings  # noqa: PLC0415
    from app.services.length_policy import effective_pace, story_direction  # noqa: PLC0415

    data = strategy or {}
    if data.get("montage_mode") == "recap_2026":
        from app.kria.reply_language import current_reply_language  # noqa: PLC0415
        from app.pipeline.recap_2026 import disclosure_line  # noqa: PLC0415

        submode = str(data.get("recap_submode") or "chronological")
        language = current_reply_language() or "en"
        line = disclosure_line(language, submode)
        pair = (line, line)
        return pair, pair
    clip_count = data.get("clip_count")
    spoken = data.get("spoken_order") if isinstance(data.get("spoken_order"), dict) else {}
    skipped = (
        not settings.glossary_pacing_curves_enabled
        or effective_pace(data) is not None
        or bool(data.get("target_duration_requested") or data.get("creator_duration_s"))
        or story_direction(data) is not None
        or bool(data.get("montage_cadence") or data.get("mixed_media_timing"))
        or bool(data.get("shot_labels") or data.get("labels"))
        or bool(data.get("hold_requirements") or data.get("holds"))
        or bool(data.get("approved_windows"))
        or bool(data.get("freezes") or data.get("clip_speed") or data.get("clip_speeds"))
        or bool(
            spoken.get("roles")
            or spoken.get("opening")
            or spoken.get("quiet_close")
            or data.get("spoken_seats")
        )
    )
    on_song = (
        song
        or data.get("audio_strategy") in {"user_song", "song"}
        or bool(data.get("has_user_song"))
    )
    # Songs keep steady-phrase cuts at any length. Silent curves, including a
    # clustered-burst pin, need at least six cuts.
    if not skipped and not on_song and isinstance(clip_count, int) and clip_count < 6:
        skipped = True
    if skipped:
        return FAST_DISCLOSURE, FAST_DIRECTION
    if on_song:
        return PHRASE_DISCLOSURE, PHRASE_DISCLOSURE
    return HOURGLASS_DISCLOSURE, HOURGLASS_DISCLOSURE


def curve_disclosure_strategy(
    strategy: dict | None,
    requirements: Sequence[Any] | None = None,
    media: dict | None = None,
) -> dict:
    """Copy the strategy and mark the skips the montage planner would take."""
    from app.kria.asset_holds import hold_seconds  # noqa: PLC0415

    data = dict(strategy or {})
    live = [req for req in requirements or () if getattr(req, "live", True)]
    if any(hold_seconds(req) is not None for req in live):
        data["holds"] = True
    from app.kria.freeze_ask import live_freezes  # noqa: PLC0415
    from app.kria.speed_ask import live_speeds  # noqa: PLC0415

    typed = [req for req in live if hasattr(req, "kind") and hasattr(req, "facts")]
    if typed and live_freezes(typed):
        data["freezes"] = True
    if typed and live_speeds(typed):
        data["clip_speed"] = True
    if any(
        getattr(req, "kind", None) == "text" and getattr(req, "scope", None) == "per_clip"
        for req in live
    ):
        data["labels"] = True
    snapshot = media or {}
    plan = snapshot.get("length_plan") if isinstance(snapshot.get("length_plan"), dict) else {}
    windows = plan.get("windows") if isinstance(plan, dict) else None
    if isinstance(windows, list) and windows:
        data["approved_windows"] = True
    spoken = plan.get("spoken_order") if isinstance(plan, dict) else None
    if isinstance(spoken, dict):
        data["spoken_order"] = spoken
    rows = snapshot.get("clip_assignments")
    if isinstance(rows, list) and rows:
        data["clip_count"] = len(rows)
    elif data.get("media_scope") == "selected" and isinstance(data.get("selected_media_ids"), list):
        data["clip_count"] = len(data["selected_media_ids"])
    return data
