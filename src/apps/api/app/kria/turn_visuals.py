"""Which of an item's Visuals belong to this turn's edit: one decision for every reader.

The planner's length budget, the plan card's Visuals, the approval gate, the preflight and the
render worker each used to re-read ``media_scope`` / ``selected_media_ids`` from the strategy.
Those fields are the Main Creator's own pick, and the server narrowers (length, exclusions,
subject scope) write into the same two fields with no provenance. A pick that named only the
videos therefore took every photo out of the budget, the card and the render while the creator's
attachments still held them.

A photo is out of the edit only by a creator signal:

* the brief's typed "video clips only" ask (``only_media_kind: video``, ``select_asks``);
* a resolved ``exclude`` intent (the creator's own words, located by a tap, a file name or a
  confident resolver match);
* a pick the creator wrote: a live brief ``select`` ask the extractor left in plain words
  ("skip the photo of the empty seat, use only one of the two view photos") makes the
  strategy's own subset the only record of which photos the creator named, so it stands (a
  real replay, ``leverkusen_m1_run2_simpler_order``, renders only through it). The plan stamps
  that as ``selection_author == "creator"`` on the strategy; a strategy stored before the
  stamp reads the live brief for the same answer. A typed "include this photo" ask or a typed
  own-video pick (``selected_media_ids`` fact) names no photo subset and does not count.

With none of those, the Main Creator's own pick (``selected_media_ids``) never removes a
photo. A caller with no brief (a legacy job) can only see the strategy, and keeps every photo.
Known gap: an untyped ``select`` ask about something else (a dark clip) lets the pick narrow
photos too; no stored field tells the two apart. Visuals that are not photos keep the explicit
``selected`` scope as before.

Dependency-light on purpose: ``creator_policy`` and the gates import this module.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from app.kria.select_asks import only_video_ask, worded_selection
from app.schemas.clip_intents import CREATOR_EVIDENCE, MEMBERSHIP_MIN_CONFIDENCE
from app.services.visual_talking_takes import without_adopted

if TYPE_CHECKING:
    from app.kria.brief import CreativeBrief

PHOTO_KIND = "image"
SPEECH_ROUTE_SEAT_KINDS = frozenset({PHOTO_KIND})


def _assigned(intent: Mapping[str, Any], *, creator_only: bool = False) -> set[str]:
    """Media ids a resolved intent assigns (a confident match; the creator's own tap if asked)."""
    return {
        str(assignment["media_id"])
        for assignment in intent.get("assignments") or []
        if isinstance(assignment, Mapping)
        and assignment.get("media_id")
        and (
            assignment.get("evidence") in CREATOR_EVIDENCE
            if creator_only
            else float(assignment.get("confidence", 1.0)) >= MEMBERSHIP_MIN_CONFIDENCE
        )
    }


def _ruled_out(intents: Iterable[Any]) -> set[str]:
    """Media the creator's resolved ``exclude`` asks leave out (as ``clip_scope`` reads them).

    The intent planner extracts an exclusion from the creator's own words and the resolver
    only locates the clip, so a confident match is the creator's call, however it matched. Any
    other ask that names the clip keeps it (two asks contradict; keeping footage is the safe
    side) unless the creator tapped it out and the other ask is only a resolver match. A
    whole-set order names every clip and protects none.
    """
    resolved = [
        i for i in intents if isinstance(i, Mapping) and i.get("status", "resolved") == "resolved"
    ]
    excluded = {m for i in resolved if i.get("op") == "exclude" for m in _assigned(i)}
    tapped = {
        m for i in resolved if i.get("op") == "exclude" for m in _assigned(i, creator_only=True)
    }
    named = {
        m
        for i in resolved
        if i.get("op") not in ("exclude", "order")
        for m in _assigned(i)
        if m not in tapped or m in _assigned(i, creator_only=True)
    }
    return excluded - named


def _photos_follow_pick(strategy: Mapping[str, Any], brief: CreativeBrief | None) -> bool:
    """Did the creator write the pick? The plan's stamp when it has one, else the live brief.

    A strategy stored before the stamp (``selection_author`` absent) reads the brief as it
    always did; a stamped one never changes with a brief edited after the plan was made.
    """
    author = strategy.get("selection_author")
    if author in ("creator", "server", "model"):
        return author == "creator"
    return worded_selection(brief)


def turn_visuals(
    visuals: Iterable[tuple[str, str]],
    *,
    strategy: Mapping[str, Any] | None,
    brief: CreativeBrief | None,
) -> frozenset[str]:
    """The manifest ids (``asset-<row id>``) of ``visuals`` that belong to the edit.

    ``visuals`` is ``(manifest id, kind)`` for each candidate; ``kind`` is ``image`` for a photo.
    """
    strategy = strategy if isinstance(strategy, Mapping) else {}
    intents = [row for row in strategy.get("resolved_clip_intents") or [] if row]
    ruled_out = _ruled_out(intents)
    videos_only = brief is not None and any(only_video_ask(req) for req in brief.live())
    picked = strategy.get("selected_media_ids")
    scope = (
        frozenset(str(media_id) for media_id in picked)
        if strategy.get("media_scope") == "selected" and isinstance(picked, list) and picked
        else None
    )
    photos_follow_pick = _photos_follow_pick(strategy, brief)
    return frozenset(
        media_id
        for media_id, kind in visuals
        if media_id not in ruled_out
        and (
            (not videos_only and (not photos_follow_pick or scope is None or media_id in scope))
            if kind == PHOTO_KIND
            else (scope is None or media_id in scope)
        )
    )


def card_seated_visuals(strategy: Mapping[str, Any] | None) -> frozenset[str]:
    """The Visuals a timed card of the strategy places (the voiceover writer compiles them)."""
    cards = strategy.get("timed_cards") if isinstance(strategy, Mapping) else None
    return frozenset(
        str(card.get("visual_id")) for card in cards or [] if isinstance(card, Mapping)
    )


def unseated_on_speech_route(
    visuals: Iterable[tuple[str, str]],
    *,
    strategy: Mapping[str, Any] | None,
    seated: Collection[str],
    stills_drawable: bool,
) -> list[tuple[str, str]]:
    """The ``(manifest id, kind)`` of ``visuals`` a speech-driven phone writer cannot place.

    The voiceover montage, the spoken-excerpt montage and voice-behind-footage cut around one
    voice. Each seats a photo as a full-screen still (``speech_photo_seats``) where the phone
    can draw one. A video has no seat there (it brings its own sound and source window), so it
    is refused, as the plan-time policy refuses a picked Visuals video beside a voiceover.
    ``seated`` are the Visuals the writer places by other means (``card_seated_visuals``, only
    where the writer compiles timed cards). A native strategy plays exactly its pick, so a video
    it did not pick is no part of the edit (``media_scope`` may still read ``all`` or nothing).

    The dispatch gate and the worker both call this; the plan-time policy (``creator_policy``)
    reads the same ``SPEECH_ROUTE_SEAT_KINDS``, so none of the three can disagree on a kind.
    """
    strategy = strategy if isinstance(strategy, Mapping) else {}
    picked = strategy.get("selected_media_ids")
    native_pick = (
        frozenset(str(media_id) for media_id in picked)
        if strategy.get("render_program") == "native" and isinstance(picked, list) and picked
        else None
    )
    return [
        (media_id, kind)
        for media_id, kind in visuals
        if media_id not in seated
        and (
            not stills_drawable
            if kind in SPEECH_ROUTE_SEAT_KINDS
            else native_pick is None or media_id in native_pick
        )
    ]


def edit_pool_rows(
    rows: Iterable[Any],
    *,
    clip_assignments: object,
    strategy: Mapping[str, Any] | None,
    brief: CreativeBrief | None,
) -> list[Any]:
    """The pool rows (``id``, ``kind``) that belong to the edit: the one row source.

    The gate, the worker and the preflight call this. A Visual adopted as a Talking take is
    footage, not a Visual (``without_adopted``, the rule the planner's manifest applies), then
    ``turn_visuals`` keeps the rows that belong to the edit.
    """
    pool = without_adopted(rows, clip_assignments)
    kept = turn_visuals(
        ((f"asset-{row.id}", row.kind) for row in pool), strategy=strategy, brief=brief
    )
    return [row for row in pool if f"asset-{row.id}" in kept]
