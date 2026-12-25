"""Which photos go on top of a video: one chat card, asked once, before approval.

A montage with photos and videos plays the photos as full-screen cuts. The card lets the creator
mark some as cards over a video instead. It reuses the ``clip_question`` card (the app draws
the photos as thumbnails and offers "None" and does not branch on ``op``), with one category
``op: "photo_overlay"`` whose candidates are the edit's photos and nothing pre-picked.

The answer is the creator's own decision, recorded by the server as one ``style`` requirement
per photo scoped ``clip:<photo id>`` (``overlay`` for the tapped ones, ``sequence`` for the rest;
"None" is every photo ``sequence``), which every writer reads through ``resolve_photo_uses``.
Because every photo then carries a fact, and because the thread holds the question, it is never
asked twice, whether the card was tapped, skipped or ignored.

Nothing here asks when overlays cannot be drawn, when the creator already said where photos go
(a global fact or any photo's own fact), when the edit lacks a photo or a video to put it on, or
when the photos outnumber the videos (the photos are the story, so they play as cuts). The
creator's own words about photos that are the cuts ("fast switch between images") reach this gate
as that same global fact: the model records it (`PHOTO_PLACEMENT_BRIEF_SECTION`), the server
never guesses it from wording.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.config import settings
from app.kria.brief import BriefUpdate
from app.kria.photo_placement import (
    PHOTO_OVERLAY_OP,
    PhotoPlacement,
    draft_photo_placement,
    own_photo_placements,
    photo_placement_of,
)
from app.kria.reply_language import say
from app.services.clip_selection import attribute_key, build_clip_question

if TYPE_CHECKING:
    from app.agents._schemas.creator_agent import ResolvedCreatorManifest
    from app.kria.brief import CreativeBrief

Events = Iterable[tuple[str, Any]]

PHOTO_OVERLAY_KEY = attribute_key(PHOTO_OVERLAY_OP, "on top of a video")


def _category_label() -> str:
    return say(en="On top of a video", tr="Bir videonun üzerinde")


def _question_text() -> str:
    return say(
        en="Which photos go on top of a video?", tr="Hangi fotoğraflar bir videonun üzerinde olsun?"
    )


def _photo_category(question: Mapping[str, Any]) -> Mapping[str, Any] | None:
    return next(
        (
            category
            for category in question.get("categories") or []
            if isinstance(category, Mapping) and category.get("op") == PHOTO_OVERLAY_OP
        ),
        None,
    )


def photo_overlay_asked(events: Events) -> bool:
    """The thread already holds this card, answered or not: it is asked once."""
    return any(
        role == "assistant"
        and isinstance(payload, Mapping)
        and isinstance(payload.get("clip_question"), Mapping)
        and _photo_category(payload["clip_question"]) is not None
        for role, payload in events
    )


def photo_overlay_question(
    *,
    strategy: Mapping[str, Any],
    manifest: ResolvedCreatorManifest | None,
    brief: CreativeBrief | None,
    brief_on: bool,
    events: Events,
) -> tuple[str, dict[str, Any]] | None:
    """``(the heading, the clip_question payload)``, or None when the card is not asked.

    ``brief_on``: the answer is recorded in the brief, so a creator with no brief binding is
    never asked (nothing would read the answer). The card's own answer path needs the
    clip-question and choice-question flags.
    """
    if (
        manifest is None
        or not brief_on
        or not settings.kria_choice_questions_enabled
        or not settings.kria_clip_selection_questions_enabled
    ):
        return None
    # `overlay_available` is the whole rollout gate: PHONE_TIMED_CARDS_ENABLED and
    # MEDIA_OVERLAYS_ENABLED and the verified device features (the `timed_cards` capability),
    # a base video to put a card over, and no voiceover.
    capability = manifest.capabilities.get("timed_cards")
    if capability is None or not capability.available:
        return None
    evidence = draft_photo_placement(strategy, manifest, brief)
    if evidence is None or not evidence.expected or not evidence.overlay_available:
        return None
    # More photos than videos: the photos are the edit and play as its cuts. A card is a photo
    # that supports a video, so there is nothing for most of them to sit on.
    if len(evidence.expected) > evidence.base_videos:
        return None
    live = brief.live() if brief is not None else []
    if photo_placement_of(brief) is not None or own_photo_placements(live, evidence.expected):
        return None
    events = list(events)
    if photo_overlay_asked(events):
        return None
    photos = [m.media_id for m in manifest.media if m.media_id in evidence.expected]
    question = build_clip_question(
        [
            {
                "key": PHOTO_OVERLAY_KEY,
                "label": _category_label(),
                "op": PHOTO_OVERLAY_OP,
                "candidate_media_ids": photos,
                "suggested_media_ids": [],
            }
        ],
        media_kinds={media_id: "image" for media_id in photos},
    )
    return (_question_text(), question) if question is not None else None


@dataclass(frozen=True)
class PhotoOverlayAnswer:
    """The creator's tap on the card: the photos that go on top, and every other offered one."""

    overlay_ids: tuple[str, ...]
    sequence_ids: tuple[str, ...]


def photo_overlay_answer(events: Events) -> PhotoOverlayAnswer | None:
    """This turn's tap on the card, or None when the creator's latest event is not one.

    Only the latest creator event counts, so an answer is applied on the turn that gives it and
    is never re-derived over a later edit. "None", "skip" and an empty tap are one answer: every
    offered photo plays full screen.
    """
    history = list(events)
    last = next((i for i in range(len(history) - 1, -1, -1) if history[i][0] == "user"), None)
    if last is None or not isinstance(history[last][1], Mapping):
        return None
    selection = history[last][1].get("clip_selection")
    if not isinstance(selection, Mapping):
        return None
    question = next(
        (
            payload["clip_question"]
            for role, payload in reversed(history[:last])
            if role == "assistant"
            and isinstance(payload, Mapping)
            and isinstance(payload.get("clip_question"), Mapping)
            and payload["clip_question"].get("question_id") == selection.get("question_id")
        ),
        None,
    )
    category = _photo_category(question) if question is not None else None
    if category is None:
        return None
    offered = [str(media_id) for media_id in category.get("candidate_media_ids") or []]
    tapped: set[str] = set()
    if not selection.get("skipped"):
        for answer in selection.get("answers") or []:
            if isinstance(answer, Mapping) and answer.get("key") == category.get("key"):
                tapped.update(str(media_id) for media_id in answer.get("media_ids") or [])
    return PhotoOverlayAnswer(
        overlay_ids=tuple(m for m in offered if m in tapped),
        sequence_ids=tuple(m for m in offered if m not in tapped),
    )


def _description(placement: PhotoPlacement) -> str:
    # One wording per placement: the reply folds asks of the same words from one turn into
    # one row, so a tap on three photos reads as two lines at most.
    if placement == "overlay":
        return say(en="Photos on top of a video", tr="Fotoğraflar bir videonun üzerinde")
    return say(en="Photos full screen", tr="Fotoğraflar tam ekran")


def photo_placement_updates(
    answer: PhotoOverlayAnswer, prior: CreativeBrief | None
) -> tuple[BriefUpdate, ...]:
    """One ``add`` per offered photo whose placement the brief does not already say."""
    live = prior.live() if prior is not None else []
    wanted: dict[str, PhotoPlacement] = {
        **{media_id: "sequence" for media_id in answer.sequence_ids},
        **{media_id: "overlay" for media_id in answer.overlay_ids},
    }
    held = own_photo_placements(live, wanted)
    return tuple(
        BriefUpdate(
            operation="add",
            kind="style",
            scope=f"clip:{media_id}",
            description=_description(placement),
            facts={"photo_placement": placement},
        )
        for media_id, placement in wanted.items()
        if held.get(media_id) != placement
    )
