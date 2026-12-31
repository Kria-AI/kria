"""What the server can settle about a brief `select` ask without reading its words (KRI-994).

Prod thread 4C536AFE (Don Julio lunch M2, 2026-10-27): the finished video's review listed
three asks under "Have a look at these in the video" that the server already knew the
answer to:

* "Skip the clip where he cuts the cheese": the creator tapped that clip out of the picker
  (a resolved ``exclude`` intent, evidence "creator selected") and the render holds none of
  its footage. The intent had no back-reference to the brief ask, so no checker could say so.
* "Use my steak photo too", withdrawn two turns later by "Forget the steak photo. Make the
  montage from the video clips only.": the brief extractor (a model) added the clips-only ask
  but did not ``remove`` the photo ask.
* "Make the montage from the video clips only (no photos)": every cut of the finished
  timeline is a video, so it is proven.

KRI-667: the model records meaning in typed fields and the server checks the fields.

* ``ClipIntent.requirement_id``: the planner names the ``select`` ask an ``exclude`` carries
  out. It is kept only when it names a LIVE ``select`` requirement. An exclusion left unlinked
  by the model is linked by string identity only: its attribute, case/whitespace-normalised,
  appears verbatim inside exactly ONE live ``select`` requirement's text. No word lists, no
  token overlap, no stemming: zero or several matches leave it unlinked (the ask stays
  "have a look").
* ``facts.only_media_kind == "video"``: the creator wants video clips only (no photos).
* ``facts.include_media_kind == "photo"``: the creator asks to include a photo.

The finished timeline is the proof, never the tap or the model's field: an exclusion is met
only when every clip it left out is absent from the finished edit, "clips only" only when no
cut of it is a photo.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from app.schemas.clip_intents import CREATOR_EVIDENCE, LENGTH_EVIDENCE
from app.text_fold import loose_words

if TYPE_CHECKING:
    from app.kria.brief import BriefRequirement, BriefUpdate, CreativeBrief
    from app.schemas.clip_intents import DroppedExclusion, ResolvedClipIntent

ONLY_KIND_FACT = "only_media_kind"
INCLUDE_KIND_FACT = "include_media_kind"
# KRI-1523: the manifest media ids of the creator's own videos a `select` ask keeps ("Use only the
# good take: the second clip"); every other own video is left out.
SELECTED_MEDIA_FACT = "selected_media_ids"
# How long the photos show: an ask that needs them in the video.
_PHOTO_HOLD_FACTS = ("photo_hold_s", "photo_overlay_hold_s")
# The clips the creator tapped or named, and the ones the server measured as too short to use
# (KRI-1031): an exclusion settled this way can be judged against the finished timeline.
_SETTLED_EVIDENCE = CREATOR_EVIDENCE | {LENGTH_EVIDENCE}


def only_video_ask(req: Any) -> bool:
    """The typed "video clips only, no photos" ask (a ``select`` requirement)."""
    facts = getattr(req, "facts", None) or {}
    return getattr(req, "kind", None) == "select" and facts.get(ONLY_KIND_FACT) == "video"


def holds_no_photos(brief: CreativeBrief | None) -> bool:
    """A typed "no photos" ask is live."""
    return brief is not None and any(only_video_ask(req) for req in brief.live())


def worded_selection(brief: CreativeBrief | None) -> bool:
    """A live ``select`` ask only the creator's words carry (no typed fact the server reads)."""
    return brief is not None and any(
        req.kind == "select"
        and not only_video_ask(req)
        and not include_photo_ask(req)
        and SELECTED_MEDIA_FACT not in (req.facts or {})
        for req in brief.live()
    )


SelectionAuthor = Literal["model", "creator", "server"]


def selection_author(brief: CreativeBrief | None, *, server_narrowed: bool) -> SelectionAuthor:
    """Who wrote the pick the strategy holds, stamped when the plan is made.

    ``creator``: a live worded ``select`` ask stood, so the pick names the creator's subset
    (photos follow it). ``server``: a server narrower (length, exclusions, subject, clips-only)
    shaped it. ``model``: the Main Creator's own pick, which never removes a photo.
    """
    if worded_selection(brief):
        return "creator"
    return "server" if server_narrowed else "model"


def include_photo_ask(req: Any) -> bool:
    """The typed "use this photo" ask (a ``select`` requirement)."""
    facts = getattr(req, "facts", None) or {}
    return getattr(req, "kind", None) == "select" and facts.get(INCLUDE_KIND_FACT) == "photo"


def withdrawn_photo_asks(
    prior_live: Iterable[BriefRequirement],
    restricting: Iterable[BriefRequirement],
    *,
    source_turn_id: str | None,
    same_batch_ids: Iterable[str] = (),
) -> set[str]:
    """Ids of EARLIER live typed photo asks a later typed clips-only ask supersedes.

    Nothing else supersedes anything here: no contradiction detector. Both asks must carry
    their typed fact, the photo ask must come from an earlier turn than the clips-only one
    (never the same message), and a clips-only ask that is not typed (the partial-overlap
    "also use the steak photo, the rest video") withdraws nothing.
    """
    if not any(only_video_ask(req) for req in restricting):
        return set()
    from app.kria.photo_placement import is_photo_placement_requirement  # noqa: PLC0415

    skip = set(same_batch_ids)
    return {
        req.id
        for req in prior_live
        if (include_photo_ask(req) or is_photo_placement_requirement(req))
        and req.id not in skip
        and not (source_turn_id is not None and req.source_turn_id == source_turn_id)
    }


def _names_a_visual(update: BriefUpdate) -> bool:
    """An ask about one file in Visuals (its stay, its text) that needs it in the video. A
    ``select`` row may leave that file out, and only a video has ``audio``. The brief does not
    hold the file's kind, so another ask about one video there counts too."""
    return str(update.scope or "").startswith("clip:asset-") and update.kind not in (
        "select",
        "audio",
    )


def states_photo_choice(
    updates: Iterable[BriefUpdate], saved: Iterable[BriefRequirement] = ()
) -> bool:
    """KRI-1936: a turn's updates say themselves whether, where or how long photos show.

    Typed facts only, as in ``withdrawn_photo_asks``. "Use all of these" (``facts.all``) is no
    such choice: "make a montage from these videos" is recorded that way too. Neither is a photo
    length a change only carries over from its target in ``saved`` (``brief._complete_change``).
    """
    from app.kria.photo_placement import is_photo_placement_requirement  # noqa: PLC0415

    before = {req.id: req.facts or {} for req in saved}

    def states(update: BriefUpdate) -> bool:
        facts = update.facts or {}
        old = before.get(update.target_requirement_id or "", {})
        return (
            facts.get(ONLY_KIND_FACT) == "video"
            or facts.get(INCLUDE_KIND_FACT) == "photo"
            or any(facts.get(key) not in (None, old.get(key)) for key in _PHOTO_HOLD_FACTS)
            or is_photo_placement_requirement(update)
            or _names_a_visual(update)
        )

    return any(update.operation != "remove" and states(update) for update in updates)


def _text_key(value: object) -> str:
    """Case- and whitespace-normalised text, for a verbatim-containment test only."""
    return " ".join(unicodedata.normalize("NFC", str(value or "")).casefold().split())


@dataclass(frozen=True)
class ExclusionFact:
    """The clips the creator's exclusions for one live ``select`` ask left out.

    ``complete`` is False when a linked exclusion is not proven to name the creator's own
    clips (a resolver guess, or it matched nothing): the receipt then claims nothing. A clip
    the server measured as too short to use (KRI-1031) counts as proven.
    """

    requirement_id: str
    media_ids: tuple[str, ...]
    complete: bool = True


def _assigned(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = row.get("assignments")
    return [a for a in raw if isinstance(a, Mapping)] if isinstance(raw, list) else []


class _NoPhotosAsk(NamedTuple):
    """The live typed "no photos" ask(s), beside what every live ``select`` ask says."""

    ids: frozenset[str]
    texts: Mapping[str, str]
    # Every live ask has a typed fact, so none rests on the creator's words alone.
    all_typed: bool

    def names(self, attribute: str) -> tuple[bool, bool]:
        """Whether these words stand verbatim in a "no photos" ask, and in another one."""
        words = _text_key(attribute)
        holding = {rid for rid, text in self.texts.items() if words and words in text}
        return bool(holding & self.ids), bool(holding - self.ids)


def _no_photos_ask(brief: CreativeBrief | None) -> _NoPhotosAsk | None:
    live = brief.live() if brief is not None else []
    ids = frozenset(req.id for req in live if only_video_ask(req))
    if not ids:
        return None
    texts = {req.id: _text_key(req.text()) for req in live if req.kind == "select"}
    return _NoPhotosAsk(ids, texts, all(req.facts for req in live))


def _carries_no_photos(intent: ResolvedClipIntent, ask: _NoPhotosAsk) -> bool:
    """This ``exclude`` is the clip planner's copy of a typed "no photos" ask: its attribute stands
    verbatim in one or names only photos, or it is declared for one and nothing says it is
    another's. Words that stand in another live ``select`` ask, and in no "no photos" one, are that
    ask's. Words that stand nowhere may be any ask's that only words carry (not ``all_typed``)."""
    from app.agents.clip_intent_planner import names_only_photos  # noqa: PLC0415

    here, elsewhere = ask.names(intent.attribute)
    if intent.requirement_id in ask.texts:
        return intent.requirement_id in ask.ids and (here or (ask.all_typed and not elsewhere))
    return (here or names_only_photos(intent.attribute)) and not elsewhere


def skips_settled_by_videos_only(
    intents: Iterable[ResolvedClipIntent],
    brief: CreativeBrief | None,
    said: NoPhotosSentences,
    *,
    photo_ids: Set[str],
) -> frozenset[str]:
    """KRI-1936: ids of the exclusions a live typed "no photos" ask already carries out.

    The clip planner writes "don't use photos" as an ``exclude`` too, which matches no clip, or
    only photos. The typed ask takes every photo out by itself (``clip_scope`` and
    ``turn_visuals``), so asking which clips "photo" means has no answer. Two different
    exclusions on it settle neither: one of them may be about something else. So may a lone one
    that matched nothing, when the ask holds a second skip: it must say the photos itself
    (``NoPhotosSentences.about_photos``, KRI-1950).
    """
    ask = _no_photos_ask(brief)
    if ask is None:
        return frozenset()
    carried = [
        intent
        for intent in intents
        if intent.op == "exclude"
        and intent.status == "resolved"
        and _carries_no_photos(intent, ask)
    ]
    if len({_text_key(intent.attribute) for intent in carried}) != 1:
        return frozenset()
    return frozenset(
        intent.intent_id
        for intent in carried
        if all(assignment.media_id in photo_ids for assignment in intent.assignments)
        and (intent.assignments or said.about_photos(intent.attribute, intent.source_quote))
    )


def _phrase(value: object) -> str:
    """Folded words between spaces, so a phrase is found on word borders only."""
    words = loose_words(str(value or ""))
    return f" {' '.join(words)} " if words else ""


@dataclass(frozen=True)
class NoPhotosSentences:
    """What the creator said when asking for "no photos" (KRI-1950)."""

    asks: tuple[str, ...] = ()

    def asked(self, said: str | None) -> bool:
        """These words stand in a "no photos" ask, whatever else it says."""
        words = _phrase(said)
        return bool(words) and any(words in _phrase(ask) for ask in self.asks)

    def about_photos(self, attribute: str, quote: str | None) -> bool:
        """The planner's row itself says the photos and nothing else (``says_the_photos``).

        Any other row is not known to be about them, and is asked about or reported. That it
        belongs to the ask, stands in it or is the only row proves nothing: one saved ask may hold
        two skips ("no photos, and leave out the stadium video"), in any language, and a link may
        be wrong.
        """
        from app.agents.clip_intent_planner import says_the_photos  # noqa: PLC0415

        return says_the_photos(attribute, quote or "", self.asks)


def no_photos_sentences(
    brief: CreativeBrief | None,
    recorded: Iterable[BriefRequirement],
    messages: Mapping[str | None, str],
) -> NoPhotosSentences:
    """The saved "no photos" asks, and the messages that recorded one, as a saved ask is often
    worded anew.

    ``recorded``: every ask as the turns recorded it, a later change keeps no trace in ``brief``.
    ``messages``: what the creator said in each turn. None is this turn in both. An ask taken back
    counts: its old sentence has nothing left to do.
    """
    live = brief.live() if brief is not None else []
    saved = [req for req in recorded if only_video_ask(req)]
    texts = (req.text() for req in (*saved, *live) if only_video_ask(req))
    said = (messages.get(req.source_turn_id, "") for req in saved)
    return NoPhotosSentences(tuple(dict.fromkeys((*texts, *said))))


def dropped_skips_not_settled_by_videos_only(
    rows: Iterable[DroppedExclusion],
    brief: CreativeBrief | None,
    said: NoPhotosSentences,
    *,
    newest: str,
) -> tuple[DroppedExclusion, ...]:
    """KRI-1950: the skips the planner's parser threw out that no typed "no photos" ask carries out.

    The photos are out of the plan, so "I couldn't tell which clips you asked me to leave out" is
    false for the others. A row that does not say the photos itself is always reported. Once the
    ask is taken back, only a row that quotes the old one is settled, not what the creator says now
    (``newest``) or an ask that was never saved.
    """
    live = brief.live() if brief is not None else []
    others = {req.id for req in live if req.kind == "select" and not only_video_ask(req)}
    stands = holds_no_photos(brief)

    def settled(row: DroppedExclusion) -> bool:
        if row.requirement_id in others or not said.about_photos(row.attribute, row.source_quote):
            return False
        old = _phrase(row.source_quote) not in _phrase(newest)
        return stands or (old and said.asked(row.source_quote))

    return tuple(row for row in rows if not settled(row))


def unsettled_words(
    dropped: Iterable[DroppedExclusion], unmatched: Iterable[ResolvedClipIntent]
) -> tuple[str, ...]:
    """The words Kria says back for each skip it could not tie to a clip (KRI-1950).

    What the row calls the clip when that stands in the creator's words, else those words. A bare
    "photo" is no name for another clip, so a row with nothing else has none.
    """
    from app.agents.clip_intent_planner import names_only_photos  # noqa: PLC0415

    rows = [(row.attribute, row.source_quote if row.quote_is_theirs else "") for row in dropped]
    rows += [(intent.attribute, intent.source_quote) for intent in unmatched]
    names = []
    for label, quote in rows:
        name = "" if names_only_photos(label) else label
        named = bool(_phrase(name)) and _phrase(name) in _phrase(quote)
        names.append(name if named else quote or name)
    return tuple(dict.fromkeys(name for name in names if name))


def _resolved_skips(
    strategy: Mapping[str, Any] | None, brief: CreativeBrief | None
) -> list[tuple[Mapping[str, Any], str | None]]:
    """Each resolved ``exclude`` row of ``strategy``, with the id of the live ``select`` ask it
    carries out: the one it declares, else the only one that holds its words. None: not known."""
    if not isinstance(strategy, Mapping):
        return []
    live = brief.live() if brief is not None else []
    texts = {req.id: _text_key(req.text()) for req in live if req.kind == "select"}
    skips: list[tuple[Mapping[str, Any], str | None]] = []
    for row in strategy.get("resolved_clip_intents") or []:
        if (
            not isinstance(row, Mapping)
            or row.get("op") != "exclude"
            or row.get("status", "resolved") != "resolved"
        ):
            continue
        declared = row.get("requirement_id")
        linked = declared if isinstance(declared, str) and declared in texts else None
        if linked is None:
            attribute = _text_key(row.get("attribute"))
            found = [rid for rid, text in texts.items() if attribute and attribute in text]
            linked = found[0] if len(found) == 1 else None
        skips.append((row, linked))
    return skips


def skipped_clip_ids(
    strategy: Mapping[str, Any] | None, brief: CreativeBrief | None
) -> tuple[str, ...]:
    """KRI-1977: the clips the creator's own skips name, for a live "use all these clips" ask.

    Prod chat "Deneme Video Montajı" (2026-12-30): "Hayvanların olduğu videoyu kullanma" left the
    one video out, and the first message's "use these videos and photos" then held the plan over
    "Left out 1 of your 5 clips". A clip the creator asked to leave out is not a clip Kria left out.

    A skip counts whoever matched it (a tap or the resolver): it is the skip ``clip_scope`` applies.
    One that a "use all these clips" of another message may have taken back does not, so it is still
    asked about (``_may_take_back``).
    """
    from app.kria.brief import is_select_all_requirement  # noqa: PLC0415 - brief imports this

    live = brief.live() if brief is not None else []
    asks = {req.id: req for req in live}
    everything = [req for req in live if is_select_all_requirement(req)]
    rows = brief.requirements if brief is not None else []
    return tuple(
        dict.fromkeys(
            str(assignment["media_id"])
            for row, ask in _resolved_skips(strategy, brief)
            if not any(_may_take_back(use_all, asks.get(ask or ""), rows) for use_all in everything)
            for assignment in _assigned(row)
            if assignment.get("media_id")
        )
    )


def _number(req: BriefRequirement) -> int:
    """The number the server gave the ask when it was first saved ("r4"), 0 when it has none."""
    digits = req.id.removeprefix("r")
    return int(digits) if digits.isdigit() else 0


def _may_take_back(
    use_all: BriefRequirement, skip: BriefRequirement | None, rows: Sequence[BriefRequirement]
) -> bool:
    """Whether "use all these clips" may have been said after this skip.

    Both from one message ("all of these, but not the dark one"): no. Otherwise the later one wins:
    by the server's own numbers, or by ``restated_after`` when a message changed an ask in place.
    Two that were both changed with nothing saved between them can't be told apart: it may.
    ``skip`` None: no saved ask holds it, so its age is unknown. Only a "use all" from the opening
    message is known to be no later than it.
    """
    if skip is None:
        before = [req for req in rows if _number(req) < _number(use_all)]
        opening = use_all.restated_after is None and all(
            req.restated_after is None and req.source_turn_id == use_all.source_turn_id
            for req in before
        )
        return not opening
    if use_all.source_turn_id is not None and use_all.source_turn_id == skip.source_turn_id:
        return False
    if use_all.restated_after is None and skip.restated_after is None:
        return _number(use_all) > _number(skip)
    if use_all.restated_after is None:
        return _number(use_all) > (skip.restated_after or 0)
    if skip.restated_after is None:
        return use_all.restated_after >= _number(skip)
    return use_all.restated_after >= skip.restated_after


def exclusion_facts(
    strategy: Mapping[str, Any] | None, brief: CreativeBrief | None
) -> tuple[ExclusionFact, ...]:
    """Each live ``select`` ask a resolved ``exclude`` intent is linked to, with its clips.

    ``strategy`` is the pinned creator strategy (``resolved_clip_intents`` as stored).
    Shared by the render worker (plan-time receipts) and the finished-video review.
    """
    media: dict[str, list[str]] = {}
    complete: dict[str, bool] = {}
    for row, linked in _resolved_skips(strategy, brief):
        if linked is None:
            continue
        assigned = _assigned(row)
        settled = bool(assigned) and all(a.get("evidence") in _SETTLED_EVIDENCE for a in assigned)
        complete[linked] = complete.get(linked, True) and settled
        media.setdefault(linked, []).extend(
            str(a["media_id"]) for a in assigned if a.get("media_id")
        )
    return tuple(
        ExclusionFact(rid, tuple(dict.fromkeys(ids)), complete[rid]) for rid, ids in media.items()
    )


def chosen_clips_on() -> bool:
    """KRI-1523 kill switch (`CHOSEN_CLIPS_ASK_ENABLED`)."""
    from app.config import settings  # noqa: PLC0415

    return settings.chosen_clips_ask_enabled


def names_chosen_videos(req: Any) -> bool:
    """KRI-1523: a ``select`` row carrying the typed ``selected_media_ids`` fact (a non-empty list):
    the creator named which of their own videos to use ("Use only the good take: the second
    clip"). Whether the ids name real videos is ``chosen_video_ids``'s question."""
    facts = getattr(req, "facts", None) or {}
    raw = facts.get(SELECTED_MEDIA_FACT) if isinstance(facts, Mapping) else None
    return (
        chosen_clips_on()
        and getattr(req, "kind", None) == "select"
        and isinstance(raw, list)
        and bool(raw)
    )


def chosen_video_ids(req: Any, own_video_ids: Sequence[str]) -> tuple[str, ...] | None:
    """KRI-1523: the creator's own videos a typed "use only these" ``select`` row names, in attach
    order; None when it names none for sure.

    Each listed id must be one of ``own_video_ids`` (the creator's attached videos, never a photo
    or a Visuals ``asset-``), written whole or as a unique 6+ character tail (the model may drop
    an own clip's ``analysis-proxy-ios-`` prefix, as it does in ``clip:`` scopes). A single id
    that names nothing makes the whole row name nothing: a half-understood pick is never applied.
    """
    from app.kria.asset_holds import resolve_clip_scope  # noqa: PLC0415

    if not names_chosen_videos(req) or not own_video_ids:
        return None
    own = list(dict.fromkeys(str(media_id) for media_id in own_video_ids))
    chosen: set[str] = set()
    for token in req.facts[SELECTED_MEDIA_FACT]:
        media_id = resolve_clip_scope(token.strip(), own) if isinstance(token, str) else None
        if media_id is None:
            return None
        chosen.add(media_id)
    return tuple(media_id for media_id in own if media_id in chosen)


__all__ = [
    "INCLUDE_KIND_FACT",
    "ONLY_KIND_FACT",
    "SELECTED_MEDIA_FACT",
    "ExclusionFact",
    "NoPhotosSentences",
    "SelectionAuthor",
    "chosen_clips_on",
    "chosen_video_ids",
    "dropped_skips_not_settled_by_videos_only",
    "exclusion_facts",
    "holds_no_photos",
    "include_photo_ask",
    "names_chosen_videos",
    "no_photos_sentences",
    "only_video_ask",
    "selection_author",
    "skipped_clip_ids",
    "skips_settled_by_videos_only",
    "states_photo_choice",
    "unsettled_words",
    "withdrawn_photo_asks",
    "worded_selection",
]
