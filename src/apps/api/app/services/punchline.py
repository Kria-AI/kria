"""Where a joke clip may play: after its words begin, and gone when the speaker reacts (KRI-1826).

A joke's card carries ``effect_group_id`` = ``punchline:<cutaway id>``, and so does its cue sound.
The anchor of that group is on the job, ``assembly_plan["punchlines"]``: the approved words, and the
second of the recording where the reaction starts, with the files and sound ids that are the joke's
(``paths``, ``cards``, ``cues``). Everything here is pure. It reads the anchor, the
transcript and the cut as they are now, so the same answer holds on the draft and at a Save.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

import structlog

from app.text_fold import same_spoken_words, spoken_words

log = structlog.get_logger(__name__)

FIELD = "punchlines"
_PREFIX = "punchline:"
CLIP_S = 2.0
MIN_S = 1.5
SAME_PLACE_S = 1.0  # a word this far away on the recording was said another time
PAUSE_S = 0.3
LATEST_REACTION_S = 3.0  # after the last word
PLACE_TAKEN = "place_taken"  # there is room for the clip, but her other cards fill it
_EPS = 1e-3
_SEAM_S = 0.05  # an arranged clip's length is rounded to a frame


def group_of(cutaway_id: object) -> str:
    return f"{_PREFIX}{cutaway_id}"


def is_group(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_PREFIX)


def spoken_runs(quote: str, words: Sequence[str]) -> list[tuple[int, int]]:
    """First and last index in ``words`` of every place that says ``quote``. One word compares as
    `same_spoken_words` does: "4-3-3," is "433"."""
    keys = [key for key in ("".join(spoken_words(w)) for w in quote.split()) if key]
    said = [(i, key) for i, w in enumerate(words) if (key := "".join(spoken_words(w)))]
    size = len(keys)
    return [
        (said[at][0], said[at + size - 1][0])
        for at in range(len(said) - size + 1)
        if size and same_spoken_words([key for _, key in said[at : at + size]], keys)
    ]


class Piece(NamedTuple):
    """Seconds ``start_s``..``end_s`` of the recording, which the video plays from ``video_s``."""

    start_s: float
    end_s: float
    video_s: float


def pieces(keep: Sequence[tuple[float, float]] | None, pauses: Sequence[Any]) -> tuple[Piece, ...]:
    """The recording as the video plays it: its cut, split where a scene pauses it."""
    out: list[Piece] = []
    cut = 0.0
    points = sorted(pauses, key=lambda p: p.at_take_s)
    held = 0.0
    for start, end in keep or [(0.0, math.inf)]:
        at = start
        while points and points[0].at_take_s < cut + (end - at) - _EPS:
            pause = points.pop(0)
            split = at + max(0.0, pause.at_take_s - cut)
            if split > at:
                out.append(Piece(at, split, cut + held))
                cut += split - at
                at = split
            held += pause.duration_s
        out.append(Piece(at, end, cut + held))
        cut += end - at
    return tuple(out)


def pieces_of_track(recipe: Any, asset_id: str, track_id: str) -> tuple[Piece, ...]:
    """The same from a compiled recipe, for an edit whose clips the creator arranged. A clip at
    another speed has no plain second of the recording, so it plays none of it here."""
    clips = [
        clip
        for track in recipe.tracks
        if track.id == track_id
        for clip in track.clips
        if clip.source_asset_id == asset_id and clip.rate == 1
    ]
    return tuple(
        Piece(c.source_start, c.source_start + c.source_duration, c.timeline_start)
        for c in sorted(clips, key=lambda c: c.timeline_start)
    )


@dataclass(frozen=True)
class Room:
    """The seconds of the video a joke may use, or why it may use none."""

    earliest_s: float = 0.0
    latest_s: float = 0.0
    reason: str | None = None


def phrase(
    words: Sequence[Mapping[str, Any]], quote: str, near_s: float, cut: Sequence[Piece] = ()
) -> tuple[int, int] | None:
    """The first and last word (indexes in ``words``) of ``quote`` where it was said near
    ``near_s``. With ``cut``, only words the video still plays count."""
    heard = [
        (i, w)
        for i, w in enumerate(words)
        if not cut
        or any(
            min(float(w["end_s"]), p.end_s) - max(float(w["start_s"]), p.start_s) > _EPS
            for p in cut
        )
    ]
    places = [
        (heard[a][0], heard[b][0]) for a, b in spoken_runs(quote, [w["text"] for _, w in heard])
    ]
    near = min(places, key=lambda p: abs(float(words[p[0]]["start_s"]) - near_s), default=None)
    if near is None or abs(float(words[near[0]]["start_s"]) - near_s) > SAME_PLACE_S:
        return None
    return near


def reaction(words: Sequence[Mapping[str, Any]], last: int) -> tuple[float, str]:
    """The second of the recording where the speaker's reaction starts, and what says so: the
    silence after the last word (``pause``), or the word's end alone (``words``)."""
    end = float(words[last]["end_s"])
    after = float(words[last + 1]["start_s"]) if last + 1 < len(words) else math.inf
    return end, "pause" if after - end >= PAUSE_S - _EPS else "words"


def room(
    anchor: Mapping[str, Any] | None, words: Sequence[Mapping[str, Any]], cut: Sequence[Piece]
) -> Room:
    """From the first approved word to the reaction, on the video as it is cut now."""
    if anchor is None:
        return Room(reason="unknown")
    if anchor.get("rejected"):
        return Room(reason="idea_rejected")
    said = phrase(words, str(anchor["quote"]), float(anchor["said_at_s"]), cut)
    if said is None:
        return Room(reason="words_changed")
    start_s = float(words[said[0]]["start_s"])
    react_s = float(anchor["reaction_s"])
    # The parts the video plays without a break, in the order they were said. A scene that pauses
    # the video, or parts the creator put in another order, split them.
    runs: list[list[Piece]] = []
    for part in cut:
        if part.end_s <= start_s + _EPS or part.start_s >= react_s - _EPS:
            continue
        before = runs[-1][-1] if runs else None
        if (
            before is not None
            and part.start_s >= before.end_s - _SEAM_S
            and abs(before.video_s + before.end_s - before.start_s - part.video_s) <= _SEAM_S
        ):
            runs[-1].append(part)
        else:
            runs.append([part])
    if not runs:
        return Room(reason="too_short")
    # Only the one that runs into the reaction is left; of two, the one with more of the words.
    run = max(
        runs,
        key=lambda r: (
            min(react_s, r[-1].end_s),
            round(sum(min(react_s, p.end_s) - max(start_s, p.start_s) for p in r), 3),
        ),
    )
    opens, closes = run[0], run[-1]
    earliest = opens.video_s + max(0.0, start_s - opens.start_s)
    latest = closes.video_s + min(react_s, closes.end_s) - closes.start_s
    if latest - earliest < MIN_S - _EPS:
        return Room(reason="too_short")
    return Room(round(earliest, 3), round(latest, 3))


def _overlaps(window: tuple[float, float], others: Iterable[tuple[float, float]]) -> bool:
    return any(a < window[1] - _EPS and b > window[0] + _EPS for a, b in others)


def fit(
    window: tuple[float, float], where: Room, taken: Sequence[tuple[float, float]]
) -> tuple[float, float] | None:
    """``window`` moved as little as it takes to play inside ``where`` and beside ``taken``. It is
    shortened only when no free part is long enough, never under `MIN_S` unless it was shorter."""
    wanted = window[1] - window[0]
    free = [(where.earliest_s, where.latest_s)]
    for a, b in taken:
        free = [
            part
            for s, e in free
            for part in ((s, min(e, a)), (max(s, b), e))
            if part[1] - part[0] > _EPS and part[0] >= s and part[1] <= e
        ]
    options = []
    for s, e in dict.fromkeys(free):
        length = min(wanted, e - s)
        if length >= min(wanted, MIN_S) - _EPS:
            start = min(max(window[0], s), e - length)
            options.append((-length, abs(start - window[0]), -start, length))
    if not options:
        return None
    _, _, start, length = min(options)
    return round(-start, 3), round(-start + length, 3)


def starts_in(at_s: float, window: tuple[float, float]) -> bool:
    return window[0] - _EPS <= at_s < window[1] - _EPS


class Card(NamedTuple):
    start_s: float
    end_s: float
    group: str | None  # None: any other card


class Settled(NamedTuple):
    """What each card and sound becomes: its window or second, or None when it is taken out.
    ``changed`` is False when everything stays."""

    cards: list[tuple[float, float] | None]
    sounds: list[float | None]
    changed: bool


def settle(
    cards: Sequence[Card],
    sounds: Sequence[tuple[float, str | None]],
    *,
    anchors: Mapping[str, Any],
    words: Sequence[Mapping[str, Any]],
    cut: Sequence[Piece],
) -> Settled:
    """Every joke inside its own room, or out so the speaker shows. A cue sound starts inside its
    clip, follows it, and goes with it. No other card or sound is touched."""
    windows: list[tuple[float, float] | None] = [(c.start_s, c.end_s) for c in cards]
    others = [(c.start_s, c.end_s) for c in cards if c.group is None]
    rooms: dict[str, Room] = {}
    played: dict[str, list[tuple[Card, tuple[float, float]]]] = {}
    placed: list[tuple[float, float]] = []
    for i, card in enumerate(cards):
        if card.group is None:
            continue
        where = rooms.setdefault(card.group, room(anchors.get(card.group), words, cut))
        now = (card.start_s, card.end_s)
        window = None
        if where.reason is None:
            inside = now[0] >= where.earliest_s - _EPS and now[1] <= where.latest_s + _EPS
            window = (
                now
                if inside and not _overlaps(now, placed)
                else fit(now, where, [*others, *placed])
            )
        if window is None:
            log.warning(
                "punchline_back_to_speaker", group=card.group, reason=where.reason or PLACE_TAKEN
            )
        else:
            placed.append(window)
            played.setdefault(card.group, []).append((card, window))
        windows[i] = window
    times: list[float | None] = [at for at, _ in sounds]
    for i, (at, group) in enumerate(sounds):
        if group is None:
            continue
        clips = played.get(group)
        if clips is None:
            times[i] = None
            continue
        card, window = next((c for c in clips if starts_in(at, c[0][:2])), clips[0])
        at += window[0] - card.start_s
        times[i] = round(at if starts_in(at, window) else window[0], 3)
    changed = any(w != (c.start_s, c.end_s) for w, c in zip(windows, cards, strict=True)) or any(
        t is None or abs(t - at) > _EPS for t, (at, _) in zip(times, sounds, strict=True)
    )
    return Settled(windows, times, changed)


def card_group(
    group: object, path: object, card_id: object, anchors: Mapping[str, Any]
) -> str | None:
    """The joke a card belongs to. A client that dropped the group is still known by the clip's file
    on a card Kria placed. Any other card with that file is the creator's own copy, until she says
    no to the joke: then no card shows it."""
    if is_group(group):
        return str(group)
    for key, anchor in anchors.items():
        if path in (anchor.get("paths") or ()) and (
            anchor.get("rejected") or card_id in anchor.get("cards", (card_id,))
        ):
            return key
    return None


def cue_group(group: object, sound_id: object, anchors: Mapping[str, Any]) -> str | None:
    """The joke a sound belongs to. Without the group only the id Kria gave the cue says so, never
    the catalog sound: the creator may use the same one herself."""
    if is_group(group):
        return str(group)
    return next((key for key, a in anchors.items() if sound_id in (a.get("cues") or ())), None)


def settle_rows(
    overlays: Sequence[dict[str, Any]],
    sounds: Sequence[dict[str, Any]],
    *,
    anchors: Mapping[str, Any],
    words: Sequence[Mapping[str, Any]],
    cut: Sequence[Piece],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """`settle` for the editor's own rows, with each joke's group written back on its rows. The
    last value says whether any row is different now."""
    groups = [
        card_group(row.get("effect_group_id"), row.get("src_gcs_path"), row.get("id"), anchors)
        for row in overlays
    ]
    cues = [cue_group(row.get("effect_group_id"), row.get("id"), anchors) for row in sounds]
    if not any(groups) and not any(cues):
        return list(overlays), list(sounds), False
    done = settle(
        [
            Card(float(r["start_s"]), float(r["end_s"]), g)
            for r, g in zip(overlays, groups, strict=True)
        ],
        [(float(r["at_s"]), g) for r, g in zip(sounds, cues, strict=True)],
        anchors=anchors,
        words=words,
        cut=cut,
    )
    kept = [
        {**row, "start_s": w[0], "end_s": w[1], "effect_group_id": g} if g else row
        for row, g, w in zip(overlays, groups, done.cards, strict=True)
        if w is not None
    ]
    heard = [
        {**row, "at_s": t, "effect_group_id": g} if g else row
        for row, g, t in zip(sounds, cues, done.sounds, strict=True)
        if t is not None
    ]
    known = [*zip(overlays, groups, strict=True), *zip(sounds, cues, strict=True)]
    lost_group = any(g and row.get("effect_group_id") != g for row, g in known)
    return kept, heard, done.changed or lost_group


def settle_lanes(
    lanes: Any,
    *,
    anchors: Mapping[str, Any],
    words: Sequence[Mapping[str, Any]],
    cut: Sequence[Piece],
) -> Any:
    """`settle` for a Save's lanes (`PhoneSubtitledLanes`)."""
    cards, effects = lanes.overlays, lanes.sound_effects
    groups = [card_group(c.effect_group_id, c.gcs_path, c.id, anchors) for c in cards]
    cues = [cue_group(e.request.effect_group_id, e.request.id, anchors) for e in effects]
    if not any(groups) and not any(cues):
        return lanes
    done = settle(
        [Card(c.start_s, c.end_s, g) for c, g in zip(cards, groups, strict=True)],
        [(e.request.at_s, g) for e, g in zip(effects, cues, strict=True)],
        anchors=anchors,
        words=words,
        cut=cut,
    )
    return lanes.model_copy(
        update={
            "overlays": [
                c.model_copy(update={"start_s": w[0], "end_s": w[1], "effect_group_id": g})
                if g
                else c
                for c, g, w in zip(cards, groups, done.cards, strict=True)
                if w is not None
            ],
            "sound_effects": [
                e.model_copy(
                    update={
                        "request": e.request.model_copy(update={"at_s": t, "effect_group_id": g})
                    }
                )
                if g
                else e
                for e, g, t in zip(effects, cues, done.sounds, strict=True)
                if t is not None
            ],
        }
    )


def transcript(rows: Any) -> list[dict[str, Any]]:
    """``overlay_transcript`` as this module reads it, on the recording's seconds."""
    from app.services.transcript_source import validated_words  # noqa: PLC0415

    return [
        {"text": w["word"], "start_s": float(w["start_s"]), "end_s": float(w["end_s"])}
        for w in validated_words(rows, key="text") or []
    ]
