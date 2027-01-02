"""Scene ideas for a Talking take, each resting on words the creator said (KRI-1708): every one she
asked for, and Kria's own up to four in all.

``propose_scene_ideas(words, ...)`` is text only. The model (``nova.plan.scene_proposer``)
answers with a sentence id and a quote; it never writes seconds. This module owns the clock and
every check, so an idea that survives is one whose quote is a contiguous run of the creator's own
words inside the sentence it names, placed where the speaker stays on screen.

All times are seconds on the clock of ``words``: the scene set gives the video's speech clock
(KRI-1773, `scene_placement.Clock`), or the clip's own seconds before the first video.
``occupied`` windows must be on that same clock.

Checks, in order, per idea (the model's order is its ranking):

1. the idea names a sentence that exists and carries a quote, a title and a line (a row that
   does not is dropped on its own; the rest of the answer stands);
2. the quote is found exactly (one fold, no fuzzy match) inside that sentence. Real words found in
   a different sentence are ``wrong_sentence``, a run that straddles a boundary is
   ``quote_spans_sentences``, anything else ``not_said``;
3. one idea per sentence;
4. the window holds the whole quote: the designer is given the words under it, so it opens on
   the quote's first word and runs at least to its last. A quote said over more than
   ``MAX_SCENE_S`` is ``quote_too_long``; one a cover cannot hold whole (it starts in the hook,
   or the next card or the last second comes before it ends) is refused, never shortened;
5. the scene stays out of the first ``HOOK_FREE_S`` and last ``TAIL_FREE_S`` seconds and out of
   ``occupied`` (existing full-screen cards), and out of the windows of ideas already kept;
6. every idea she asked for is kept, and Kria's own only up to ``MAX_IDEAS`` in all.

The quote handed back is the transcript's own text for the matched words, never the model's string.
The match uses ``app.text_fold.word_key`` on both sides, not ``overlay_generation._tokens``
(``_tokens("Işık") != _tokens("ışık")``) and not ``ground_excerpt`` (a fuzzy fallback would let a
paraphrase pass as a quote).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.agents._runtime import RunContext
from app.agents.scene_proposer import (
    MAX_CLIPS,
    MAX_SENTENCES,
    SceneMode,
    SceneProposerAgent,
    SceneProposerInput,
    SceneProposerOutput,
    SceneSentenceView,
)
from app.pipeline.phone_talking_cutaways import (
    HOOK_FREE_S,
    MIN_SLOT_S,
    TAIL_FREE_S,
)
from app.pipeline.phone_talking_insert_topics import Sentence, split_sentences
from app.pipeline.scene_doc import MAX_SCENE_S
from app.services.scene_duration import requested_seconds
from app.text_fold import word_key

MAX_IDEAS = 4  # she may ask for more
MIN_SCENE_S = MIN_SLOT_S
# Fewer spoken words than this is a greeting, not a talk. Counted on words, never on their text.
MIN_SPOKEN_WORDS = 8

_EPS = 1e-3
# `split_sentences` drops words that start within this of the end of the take.
_SPLIT_EPS = 1e-6

SkipReason = Literal["no_speech", "too_short", "too_long", "no_room"]
DropReason = Literal[
    "unknown_sentence",
    "no_room",
    "no_quote",
    "incomplete",
    "not_said",
    "wrong_sentence",
    "quote_spans_sentences",
    "sentence_taken",
    "quote_too_long",
    "in_hook",
    "in_tail",
    "overlaps_card",
    "overlaps_idea",
    "over_limit",
    "no_photo",
]

SceneRunner = Callable[[SceneProposerInput], SceneProposerOutput]


@dataclass(frozen=True)
class SceneClip:
    """One clip of the video as its stored analysis. Read through ``clip_record`` only."""

    media_id: str
    analysis: Mapping[str, Any] | None
    kind: str = "video"


@dataclass(frozen=True)
class SceneIdea:
    """One scene the creator can pick.

    ``quote`` and ``quote_start_s``/``quote_end_s`` are the creator's own words and when they said
    them. A ``cover`` plays over ``start_s``..``start_s + length_s`` while the voice keeps running.
    A ``segment`` pauses the take at ``start_s`` (the end of its sentence) for ``length_s``.
    """

    title: str
    shows: str
    mode: SceneMode
    quote: str
    quote_start_s: float
    quote_end_s: float
    start_s: float
    length_s: float
    sentence: int
    # Her request names this scene (KRI-1716): checked first, so the cap never drops it.
    asked: bool = False
    requested_s: float | None = None
    # A named real person or place shown as a photo (``scene_photos``): kept only when the name is
    # in ``quote`` and exactly one entity has photos, so the designer is never offered a guess.
    photo_name: str = ""
    photo_kind: str = ""


@dataclass(frozen=True)
class DroppedIdea:
    reason: DropReason
    sentence: int
    quote: str
    title: str
    asked: bool = False


@dataclass(frozen=True)
class SceneIdeas:
    """``ideas`` is best first. ``skipped`` says why no model call was made."""

    ideas: tuple[SceneIdea, ...] = ()
    dropped: tuple[DroppedIdea, ...] = ()
    skipped: SkipReason | None = None


@dataclass(frozen=True)
class _Word:
    key: str
    text: str
    start_s: float
    end_s: float
    sentence: int


def _row(word: Any) -> dict[str, Any]:
    get = word.get if isinstance(word, Mapping) else lambda k, d=None: getattr(word, k, d)
    return {
        "text": str(get("text", "") or "").strip(),
        "start_s": float(get("start_s", 0.0) or 0.0),
        "end_s": float(get("end_s", 0.0) or 0.0),
    }


def _timeline(words: Sequence[Any], take_s: float) -> tuple[list[Sentence], list[_Word]]:
    """The sentences and, for every spoken word, the sentence it belongs to.

    Words are handed out to sentences in order until their joined text is the sentence's text
    (the way ``split_sentences`` built it), because a sentence can start at the very instant the
    previous one ends and a time comparison would put its first word in the wrong sentence."""
    sentences = split_sentences(words, take_s)
    rows = sorted((_row(w) for w in words), key=lambda r: r["start_s"])
    rows = [r for r in rows if r["text"] and r["start_s"] < take_s - _SPLIT_EPS]
    stream: list[_Word] = []
    cursor = 0
    for sentence in sentences:
        joined: list[str] = []
        while cursor < len(rows) and " ".join(joined) != sentence.text:
            row = rows[cursor]
            joined.append(row["text"])
            stream.append(
                _Word(
                    word_key(row["text"]), row["text"], row["start_s"], row["end_s"], sentence.index
                )
            )
            cursor += 1
    return sentences, stream


def _quote_keys(quote: str) -> list[str]:
    return [key for key in (word_key(part) for part in quote.split()) if key]


def _occurrences(keys: list[str], stream: list[_Word]) -> list[tuple[int, int]]:
    """Index spans of ``keys`` as a contiguous run of spoken words. A word whose text is only
    punctuation has no key and is skipped, so it neither breaks nor joins a run."""
    kept = [(i, w.key) for i, w in enumerate(stream) if w.key]
    flat = [key for _, key in kept]
    spans = []
    for start in range(len(flat) - len(keys) + 1):
        if flat[start : start + len(keys)] == keys:
            spans.append((kept[start][0], kept[start + len(keys) - 1][0]))
    return spans


def _find_quote(quote: str, sentence: int, stream: list[_Word]) -> tuple[int, int] | DropReason:
    keys = _quote_keys(quote)
    spans = _occurrences(keys, stream)
    within = [(a, b) for a, b in spans if stream[a].sentence == stream[b].sentence]
    here = [span for span in within if stream[span[0]].sentence == sentence]
    if here:
        return here[0]
    if within:
        return "wrong_sentence"
    if spans:
        return "quote_spans_sentences"
    return "not_said"


def _room_cover(
    start: float,
    end: float,
    requested: float,
    take_s: float,
    occupied: Sequence[tuple[float, float]],
) -> tuple[float, float] | DropReason:
    """The cover window for words said ``start``..``end``: from the first moment the speaker may
    leave, for up to ``requested`` seconds, shortened to stop before the next card."""
    begin = max(start, HOOK_FREE_S)
    if end <= begin + _EPS:
        return "in_hook"
    limit = take_s - TAIL_FREE_S
    if limit - begin < MIN_SCENE_S - _EPS:
        return "in_tail"
    if any(a - _EPS <= begin < b for a, b in occupied):
        return "overlaps_card"
    ceiling = min([limit, *(a for a, _ in occupied if a >= begin)])
    length = min(max(requested, MIN_SCENE_S), MAX_SCENE_S, ceiling - begin)
    if length < MIN_SCENE_S - _EPS:
        return "overlaps_card"
    return round(begin, 3), round(length, 3)


def _room_quote(
    start: float,
    end: float,
    requested: float,
    take_s: float,
    occupied: Sequence[tuple[float, float]],
) -> tuple[float, float] | DropReason:
    """The window over a quote said ``start``..``end``, for at least as long as it is said. The
    designer is given the words under the window, so a window that opens late or ends early cuts
    the sentence before the fact its idea shows: refused, never shortened."""
    if start < HOOK_FREE_S - _EPS:
        return "in_hook"
    said = end - start
    if said > MAX_SCENE_S + _EPS:
        return "quote_too_long"
    placed = _room_cover(start, end, max(requested, said), take_s, occupied)
    if isinstance(placed, str) or placed[1] >= said - _EPS:
        return placed
    return "in_tail" if end > take_s - TAIL_FREE_S + _EPS else "overlaps_card"


def _room_segment(
    point: float, requested: float, take_s: float, occupied: Sequence[tuple[float, float]]
) -> tuple[float, float] | DropReason:
    if point < HOOK_FREE_S - _EPS:
        return "in_hook"
    if point > take_s - TAIL_FREE_S + _EPS:
        return "in_tail"
    if any(a + _EPS < point < b - _EPS for a, b in occupied):
        return "overlaps_card"
    return round(point, 3), round(min(max(requested, MIN_SCENE_S), MAX_SCENE_S), 3)


def _sentence_views(
    sentences: Sequence[Sentence],
    take_s: float,
    occupied: Sequence[tuple[float, float]],
    segments: bool = True,
) -> list[SceneSentenceView]:
    """Every sentence, flagged by whether a scene could start there, so the model does not spend
    one of its ideas on a protected second. The checks below decide again on the real quote."""
    views = []
    for s in sentences:
        cover = not isinstance(_room_cover(s.start_s, s.end_s, MIN_SCENE_S, take_s, occupied), str)
        segment = segments and not isinstance(
            _room_segment(s.end_s, MIN_SCENE_S, take_s, occupied), str
        )
        views.append(
            SceneSentenceView(
                id=s.index, s=s.start_s, e=s.end_s, text=s.text, cover=cover, segment=segment
            )
        )
    return views


def scene_window(
    quote: str,
    words: Sequence[Any],
    *,
    take_s: float,
    length_s: float,
    occupied: Sequence[tuple[float, float]] = (),
    designed: bool = False,
) -> tuple[float, float] | DropReason:
    """``(start_s, length_s)`` of a cover over the words that say ``quote`` in the take as it is
    now, by the rules that proposed it: it holds the whole quote, or is refused. The take may have
    changed since the idea (a new render, a card placed since): a quote no longer said inside one
    sentence is ``not_said``. A ``designed`` scene already has its length: it is placed where the
    quote starts, for ``length_s``, even when the words now take longer to say it."""
    keys = _quote_keys(quote)
    _, stream = _timeline(words, take_s)
    spans = [
        (a, b) for a, b in _occurrences(keys, stream) if stream[a].sentence == stream[b].sentence
    ]
    if not keys or not spans:
        return "not_said"
    first, last = spans[0]
    room = _room_cover if designed else _room_quote
    return room(stream[first].start_s, stream[last].end_s, length_s, take_s, sorted(occupied))


def pause_point(quote: str, words: Sequence[Any], *, take_s: float) -> float | None:
    """Where a ``segment`` idea pauses the take now (KRI-1715): the end of the sentence that says
    ``quote``, held half the silence after it (at most 0.2 s) so the last word is not clipped.
    None when the take no longer says it inside one sentence."""
    keys = _quote_keys(quote)
    sentences, stream = _timeline(words, take_s)
    spans = [
        (a, b) for a, b in _occurrences(keys, stream) if stream[a].sentence == stream[b].sentence
    ]
    if not keys or not spans:
        return None
    index = stream[spans[0][0]].sentence
    sentence = next(s for s in sentences if s.index == index)
    following = next((w.start_s for w in stream if w.start_s >= sentence.end_s - _EPS), take_s)
    return round(sentence.end_s + max(0.0, min((following - sentence.end_s) / 2, 0.2)), 3)


def free_window(
    words: Sequence[Any],
    *,
    take_s: float,
    length_s: float,
    occupied: Sequence[tuple[float, float]] = (),
    exact: bool = False,
) -> tuple[float, float] | None:
    """The first sentence a scene could cover now, for a prompt of the creator's own: it names no
    passage, so it takes the earliest one that keeps the hook, the tail and every card clear."""
    sentences, _ = _timeline(words, take_s)
    for sentence in sentences:
        room = _room_cover(sentence.start_s, sentence.end_s, length_s, take_s, sorted(occupied))
        if not isinstance(room, str) and (not exact or abs(room[1] - length_s) <= _EPS):
            return room
    return None


def _clip_views(clips: Sequence[SceneClip], include_facts: bool) -> list[dict[str, Any]]:
    from app.services.clip_understanding import clip_record

    views = []
    for clip in clips:
        record = clip_record(dict(clip.analysis) if clip.analysis else None, kind=clip.kind)
        if record.is_empty():
            continue
        views.append(
            {
                "id": clip.media_id,
                **record.prompt_view(transcript_chars=0, include_facts=include_facts),
            }
        )
    return views[:MAX_CLIPS]


def build_input(
    words: Sequence[Any],
    *,
    take_s: float,
    language: str,
    request: str = "",
    clips: Sequence[SceneClip] = (),
    include_facts: bool = False,
    occupied: Sequence[tuple[float, float]] = (),
    segments: bool = True,
) -> SceneProposerInput | SkipReason:
    """The model's input, or the reason there is nothing to ask."""
    sentences, stream = _timeline(words, take_s)
    if not stream:
        return "no_speech"
    if len(stream) < MIN_SPOKEN_WORDS or take_s < HOOK_FREE_S + MIN_SCENE_S + TAIL_FREE_S:
        return "too_short"
    if len(sentences) > MAX_SENTENCES:
        return "too_long"
    views = _sentence_views(sentences, take_s, occupied, segments)
    if not any(v.cover or v.segment for v in views):
        return "no_room"
    return SceneProposerInput(
        language=language,
        request=request,
        take_s=take_s,
        sentences=views,
        clips=_clip_views(clips, include_facts),
        photos=_photos_offered(),
    )


def _photos_offered() -> bool:
    from app.services import scene_photos  # noqa: PLC0415

    return scene_photos.enabled()


def _default_runner(ctx: RunContext | None) -> SceneRunner:
    from app.agents._model_client import default_client

    agent = SceneProposerAgent(default_client())
    return lambda scene_input: agent.run(scene_input, ctx=ctx)


def propose_scene_ideas(
    words: Sequence[Any],
    *,
    take_s: float,
    language: str = "",
    brief: Any = None,
    request: str = "",
    clips: Sequence[SceneClip] = (),
    include_facts: bool = False,
    occupied: Sequence[tuple[float, float]] = (),
    segments: bool = True,
    run_agent: SceneRunner | None = None,
    ctx: RunContext | None = None,
) -> SceneIdeas:
    """The scenes she asked for, filled up to ``MAX_IDEAS`` with Kria's own, for the take ``words``
    (``text``, ``start_s``, ``end_s``).

    ``take_s`` is the take's length. ``occupied`` are ``(start_s, end_s)`` windows of existing
    full-screen cards. ``brief`` is a ``CreativeBrief`` or ``None``; ``request`` the creator's
    latest message. ``segments`` false (a Voiceover edit, KRI-1717): no sentence offers a pause
    and an idea answered as a ``segment`` is checked and kept as a cover over its quote. The
    model's own failures propagate unchanged (the caller tells a refusal from a timeout); a model
    that finds nothing worth showing returns ``SceneIdeas()`` with no skip.
    """
    from app.agents._schemas.creator_agent import CREATOR_REQUEST_MAX_CHARS
    from app.kria.brief import render_brief_request

    ask = render_brief_request(brief, latest_message=request)[:CREATOR_REQUEST_MAX_CHARS]
    windows = sorted((float(a), float(b)) for a, b in occupied)
    scene_input = build_input(
        words,
        take_s=take_s,
        language=language,
        request=ask,
        clips=clips,
        include_facts=include_facts,
        occupied=windows,
        segments=segments,
    )
    if isinstance(scene_input, str):
        return SceneIdeas(skipped=scene_input)
    answer = (run_agent or _default_runner(ctx))(scene_input)
    return _check(answer, words, take_s, windows, segments, requested_seconds(request))


def _photo_of(idea: Any, quote_words: Sequence[Any]) -> dict[str, str]:
    """The idea's photo subject when it is real: spoken in the quote, with photos of one entity."""
    from app.services import scene_photos  # noqa: PLC0415

    if not (scene_photos.enabled() and idea.photo_name and idea.photo_kind):
        return {}
    spoken = " ".join(w.text for w in quote_words)
    said = idea.photo_said or idea.photo_name
    if not scene_photos.name_in_quote(said, spoken) or not scene_photos.names_same_person(
        said, idea.photo_name
    ):
        return {}
    if not scene_photos.exists(idea.photo_name, idea.photo_kind):
        return {}
    return {"photo_name": idea.photo_name, "photo_kind": idea.photo_kind}


def _clashes(start: float, end: float, claimed: Sequence[tuple[float, float]]) -> bool:
    """Whether a window (or a pause point, ``start == end``) cuts into one already kept."""
    for a, b in claimed:
        if start == end or a == b:
            point, (low, high) = (start, (a, b)) if start == end else (a, (start, end))
            if low < point < high:
                return True
        elif a < end and start < b:
            return True
    return False


def _check(
    answer: SceneProposerOutput,
    words: Sequence[Any],
    take_s: float,
    occupied: Sequence[tuple[float, float]],
    segments: bool = True,
    requested_s: float | None = None,
) -> SceneIdeas:
    sentences, stream = _timeline(words, take_s)
    by_id = {s.index: s for s in sentences}
    kept: list[SceneIdea] = []
    dropped: list[DroppedIdea] = []
    taken: set[int] = set()
    # Cover windows and pause points of the ideas kept so far (a pause is a zero-length window).
    claimed: list[tuple[float, float]] = []

    def drop(reason: DropReason, idea: Any) -> None:
        dropped.append(DroppedIdea(reason, idea.sentence, idea.quote, idea.title, idea.asked))

    for idea in sorted(answer.ideas, key=lambda idea: not idea.asked):
        sentence = by_id.get(idea.sentence)
        if sentence is None:
            drop("unknown_sentence", idea)
            continue
        if not _quote_keys(idea.quote):
            drop("no_quote", idea)
            continue
        if not (idea.title.strip() and idea.shows.strip()):
            drop("incomplete", idea)
            continue
        found = _find_quote(idea.quote, idea.sentence, stream)
        if isinstance(found, str):
            drop(found, idea)
            continue
        if idea.sentence in taken:
            drop("sentence_taken", idea)
            continue
        first, last = stream[found[0]], stream[found[1]]
        mode = idea.mode if segments else "cover"
        # A segment is designed from this window too (the make's `scene_window`), and pauses
        # the take for as long.
        explicit = requested_s if idea.asked else None
        length = explicit if explicit is not None else idea.length_s
        placed = _room_quote(first.start_s, last.end_s, length, take_s, occupied)
        if (
            explicit is not None
            and not isinstance(placed, str)
            and abs(placed[1] - explicit) > _EPS
        ):
            drop("no_room", idea)
            continue
        if mode == "segment" and not isinstance(placed, str):
            placed = _room_segment(sentence.end_s, placed[1], take_s, occupied)
        if isinstance(placed, str):
            drop(placed, idea)
            continue
        start, length = placed
        end = start + (length if mode == "cover" else 0.0)
        if _clashes(start, end, claimed):
            drop("overlaps_idea", idea)
            continue
        if len(kept) >= MAX_IDEAS and not idea.asked:
            drop("over_limit", idea)
            continue
        quote_words = stream[found[0] : found[1] + 1]
        photo = _photo_of(idea, quote_words)
        if idea.photo_name and not photo and not idea.asked:
            # The idea is the photo of one named person or place; without a real photo it is only
            # her sentence on a card.
            drop("no_photo", idea)
            continue
        taken.add(idea.sentence)
        claimed.append((start, end))
        kept.append(
            SceneIdea(
                title=idea.title,
                shows=idea.shows,
                mode=mode,
                quote=" ".join(w.text for w in stream[found[0] : found[1] + 1]),
                quote_start_s=round(first.start_s, 3),
                quote_end_s=round(last.end_s, 3),
                start_s=start,
                length_s=length,
                sentence=idea.sentence,
                asked=idea.asked,
                requested_s=explicit,
                **photo,
            )
        )
    return SceneIdeas(ideas=tuple(kept), dropped=tuple(dropped))


__all__ = [
    "MAX_IDEAS",
    "DropReason",
    "DroppedIdea",
    "SceneClip",
    "SceneIdea",
    "SceneIdeas",
    "SceneRunner",
    "SkipReason",
    "build_input",
    "propose_scene_ideas",
]
