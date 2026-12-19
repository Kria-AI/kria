"""What happened in each part of the day: one short question before the first draft (KRI-1816).

Prod thread b44103a6 (2026-12-15): "went to Fenerbahce away against LASK, create a vlog" over a
morning in Salzburg, an evening walk in Linz and the match. Kria asked about the date, the text
look and where the photos go, never about the story, so the plan knew the parts only by their
geocodes. Now a creator whose words name none of the parts is asked once, before the first draft,
what was happening in each (``story_parts``), up to ``MAX_ROWS`` of them, the biggest first.
"You decide" leaves everything as it was. A delegation ("you choose") picks it like any choice;
the question is still asked, because only she knows what the parts were.

Context is not a command (``docs/pipelines/kria-agent-runtime.md``): an answer says what a part
was, never an order, a length or a selection. It reaches the Main Creator as ``creator`` facts on
the part's media (``with_creator_facts``) and the montage plan as ``StoryPart.creator_label``
(``story_parts.label_parts``), and changes nothing in the brief. It is recorded from the thread's
own events every turn (``story_context_answer``), so a re-plan keeps it.

Her typed story is read the same way (``words_labels``, prod thread b165db1a): a first-person
clause that names a part's place labels that part where no answer did. With
``CREATOR_WORDS_TEXT_ENABLED`` a label is also the text shown over its part when research has no
facts for that part (``researched_text.with_creator_words``), word for word.

Card only: a build that names ``STORY_CONTEXT_FEATURE`` at ``story_context_min_client_protocol``
(999 switches the question off). No model call.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from app.kria.reply_language import say
from app.services.choice_questions import (
    CONFLICT_STORY_CONTEXT,
    EVENT_TYPE_KEY,
    ChoiceCapability,
    Events,
    UnresolvedChoice,
    _digest,
    _live,
    _option,
    _option_keys,
)
from app.services.client_protocol import STORY_CONTEXT_FEATURE
from app.services.story_parts import StoryPart, label_parts, ledger_base, story_parts_order_on
from app.text_fold import loose_text, loose_words

MAX_ROWS = 3
LABEL_CHARS = 80
OPT_TOLD = "told"
OPT_KRIA = "kria"
# Event types that mean a draft exists already: the question belongs before the first one.
_DRAFTED = frozenset({"draft_applied", "generation_ready"})
# Setting words that say nothing about which part is meant ("at night", "on the street").
_GENERIC = frozenset(
    "outdoor outdoors indoor indoors inside outside night daytime morning evening afternoon "
    "street streets road city town area place view people crowd rain rainy sunny cloudy "
    "european urban public open small large".split()
)


@dataclass(frozen=True)
class StoryFootage:
    """The parts of the creator's footage, as the question reads them."""

    parts: tuple[StoryPart, ...]
    # media id -> "image" | "video"
    kinds: Mapping[str, str] = field(default_factory=dict)
    # The zone filming hours are read in; None when no zone is known (no time of day is said).
    zone: str | None = None


def story_footage(snapshot: Mapping[str, Any] | None, *, facts_on: bool) -> StoryFootage | None:
    """The story parts of a draft's media snapshot (clips and Visuals), or None with fewer than
    two parts or ``STORY_PARTS_ORDER_ENABLED`` off. The same rule the card, the ledger and the
    montage use (``story_parts.ledger_base``)."""
    rows = [r for r in (snapshot or {}).get("clip_assignments") or [] if isinstance(r, Mapping)]
    visuals = [r for r in (snapshot or {}).get("visuals") or [] if isinstance(r, Mapping)]
    base = ledger_base(rows, visuals, facts_on=facts_on, enabled=story_parts_order_on())
    if len(base.parts) < 2:
        return None
    kinds = {
        str(row.get("media_id")): "image" if row.get("kind") == "image" else "video"
        for row in (*rows, *visuals)
        if row.get("media_id")
    }
    return StoryFootage(tuple(base.parts), kinds, _zone(rows, visuals, facts_on=facts_on))


def _zone(rows: Sequence[Mapping], visuals: Sequence[Mapping], *, facts_on: bool) -> str | None:
    from app.services.clip_facts import (  # noqa: PLC0415
        assignment_facts,
        display_timezone,
        facts_for_prompt,
        slide_asset_facts,
    )

    if not facts_on:
        return None
    facts = [facts_for_prompt(assignment_facts(row)) for row in rows]
    facts += [
        facts_for_prompt(
            slide_asset_facts(SimpleNamespace(capture=row.get("capture"), analysis=None))
        )
        for row in visuals
    ]
    zone, basis = display_timezone(facts)
    return None if basis == "utc" else zone


def capability_fields(
    events: Events, snapshot: Mapping[str, Any] | None, *, facts_on: bool
) -> dict[str, Any]:
    """The ``ChoiceCapability`` fields the story question reads, for the chat's events so far
    (the choice gate's own call): the parts while the chat may still be asked, and what the
    sending build names."""
    events = list(events)
    return {
        "story_footage": story_footage(snapshot, facts_on=facts_on) if may_ask(events) else None,
        "client_features": sender_features(events),
    }


def may_ask(events: Events) -> bool:
    """Asked once per chat, and only before its first draft."""
    for role, payload in events:
        if not isinstance(payload, Mapping):
            continue
        if role == "assistant" and payload.get(EVENT_TYPE_KEY) in _DRAFTED:
            return False
        question = payload.get("choice_question")
        if isinstance(question, Mapping) and question.get("kind") == CONFLICT_STORY_CONTEXT:
            return False
    return True


def sender_features(events: Events) -> frozenset[str]:
    """What the build that sent the newest creator message says it can draw."""
    from app.services.client_protocol import parse_client_features  # noqa: PLC0415

    latest: Mapping[str, Any] = {}
    for role, payload in events:
        if role == "user" and isinstance(payload, Mapping):
            latest = payload
    return parse_client_features(latest.get("client_features"))


# ── the question ───────────────────────────────────────────────────────────────────────────────


def story_context_choice(
    strategy: Mapping[str, Any], brief: Any, cap: ChoiceCapability
) -> UnresolvedChoice | None:
    """The question, or None: nothing to ask, she already said what the parts are, or her build
    has no card for it."""
    from app.config import settings  # noqa: PLC0415

    footage = cap.story_footage
    if not isinstance(footage, StoryFootage) or len(footage.parts) < 2:
        return None
    if (
        cap.client_protocol is None
        or cap.client_protocol < settings.story_context_min_client_protocol
        or STORY_CONTEXT_FEATURE not in cap.client_features
    ):
        return None
    if (strategy.get("edit_format") or "montage") != "montage":
        return None
    if _writes_clip_texts(brief):
        return None  # she wrote what goes on each clip herself
    parts = list(footage.parts)
    if all(part.context_known for part in parts) and len({_theme(p) for p in parts}) < 2:
        return None
    said = set(loose_words(cap.creator_request))
    unnamed = [part for part in parts if not _named(part, said)]
    biggest = sorted(unnamed, key=lambda part: -len(part.media_ids))[:MAX_ROWS]
    asked = [part for part in parts if part in biggest]
    if not asked:
        return None
    rows = tuple(_row(index, part, footage) for index, part in enumerate(asked, start=1))
    return UnresolvedChoice(
        kind=CONFLICT_STORY_CONTEXT,
        conflict_id=CONFLICT_STORY_CONTEXT,
        field_path="story_context",
        requirement_ids=(),
        intro=say(
            en="I split your photos and clips into parts by when and where you took them.",
            tr="Fotoğraflarını ve kliplerini çekildikleri zamana ve yere göre bölümlere ayırdım.",
        ),
        reason=say(en="What was happening in each?", tr="Her birinde ne oluyordu?"),
        options=(
            _option(OPT_TOLD, label=("Use my answers", "Cevaplarımı kullan")),
            _option(
                OPT_KRIA,
                label=("You decide", "Sen karar ver"),
                recommended=True,
                aliases=("skip",),
                tr_aliases=("geç", "atla"),
            ),
        ),
        # Which media each part holds: the same day asked again is the same question.
        input_digest=_digest(CONFLICT_STORY_CONTEXT, [sorted(part.media_ids) for part in asked]),
        rows=rows,
    )


def _theme(part: StoryPart) -> str:
    return loose_text(part.theme)


def _writes_clip_texts(brief: Any) -> bool:
    return any(
        req.kind == "text"
        and getattr(req, "literal", None)
        and str(req.scope).startswith(("clip:", "per_clip"))
        for req in _live(brief)
    )


def _named(part: StoryPart, said: set[str]) -> bool:
    """Her words name the part: its place (not the country, which names every part of a trip)
    or a telling word of its setting. "Salzburg" names "Salzburgo" (the phone's geocoder answers
    in the device language), so a word and its longer form match."""
    words = set(loose_words(part.label or ""))
    words |= {w for w in loose_words(part.theme) if w not in _GENERIC}
    return any(_same_word(a, b) for a in said for b in words)


def _same_word(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    return len(short) >= 4 and long.startswith(short)


def _row(index: int, part: StoryPart, footage: StoryFootage) -> dict[str, Any]:
    details = [d for d in (_time_of_day(part, footage.zone), _counts(part, footage.kinds)) if d]
    if part.label:
        details.append(part.label)
    return {
        "key": part.part_id,
        "title": say(en="Part {index}", tr="{index}. bölüm", index=index),
        "detail": " · ".join(details),
        "placeholder": part.label or say(en="What were you doing?", tr="Ne yapıyordun?"),
        "media_ids": list(part.media_ids),
    }


def _counts(part: StoryPart, kinds: Mapping[str, str]) -> str:
    photos = sum(1 for media_id in part.media_ids if kinds.get(media_id) == "image")
    videos = len(part.media_ids) - photos
    pieces = []
    if photos:
        pieces.append(
            say(en="1 photo", tr="1 fotoğraf")
            if photos == 1
            else say(en="{n} photos", tr="{n} fotoğraf", n=photos)
        )
    if videos:
        pieces.append(
            say(en="1 video", tr="1 video")
            if videos == 1
            else say(en="{n} videos", tr="{n} video", n=videos)
        )
    return ", ".join(pieces)


def _time_of_day(part: StoryPart, zone: str | None) -> str | None:
    if zone is None or part.start_at is None:
        return None
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    hour = part.start_at.astimezone(ZoneInfo(zone)).hour
    if 5 <= hour < 12:
        return say(en="Morning", tr="Sabah")
    if 12 <= hour < 17:
        return say(en="Afternoon", tr="Öğleden sonra")
    if 17 <= hour < 22:
        return say(en="Evening", tr="Akşam")
    return say(en="Night", tr="Gece")


# ── the answer ─────────────────────────────────────────────────────────────────────────────────


def story_context_answer(events: Events) -> dict[str, Any] | None:
    """The creator's answer to the chat's story question, as a ``choice_answers`` row, or None.

    Read from the thread's own events (the card's ``choice_selection`` and the question it
    answered), so every later turn records the same answer. ``detail`` holds each answered part as
    ``p1`` (her words, ``LABEL_CHARS`` at most) and ``p1_media`` (its media ids, space-separated):
    the plan segments the media it plays, so a part is matched by its media, not its number."""
    question: Mapping[str, Any] | None = None
    picked: tuple[Mapping[str, Any], Mapping[str, Any]] | None = None
    for role, payload in events:
        if not isinstance(payload, Mapping):
            continue
        asked = payload.get("choice_question") if role == "assistant" else None
        if isinstance(asked, Mapping) and asked.get("kind") == CONFLICT_STORY_CONTEXT:
            question = asked
            continue
        selection = payload.get("choice_selection") if role == "user" else None
        if (
            question is not None
            and isinstance(selection, Mapping)
            and selection.get("question_id") == question.get("question_id")
            and selection.get("option_key") in _option_keys(question)
        ):
            picked = (question, selection)
    if picked is None:
        return None
    question, selection = picked
    detail: dict[str, str] = {}
    if selection.get("option_key") == OPT_TOLD:
        told = selection.get("rows") if isinstance(selection.get("rows"), Mapping) else {}
        for row in question.get("rows") or []:
            if not isinstance(row, Mapping):
                continue
            words = clean_label(told.get(row.get("key")))
            media = [str(m) for m in row.get("media_ids") or [] if m]
            if words and media:
                detail[str(row["key"])] = words
                detail[f"{row['key']}_media"] = " ".join(media)
    return {
        "conflict": CONFLICT_STORY_CONTEXT,
        "kind": CONFLICT_STORY_CONTEXT,
        "option": str(selection["option_key"]),
        "input_digest": str(question.get("input_digest") or CONFLICT_STORY_CONTEXT),
        "requirement_ids": [],
        "source": "creator_delegated" if selection.get("delegated") is True else "creator",
        **({"detail": detail} if detail else {}),
    }


def clean_label(value: object) -> str:
    """Her words for a part: one line, at most ``LABEL_CHARS`` characters."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:LABEL_CHARS].strip()


def is_story_answer(payload: object) -> bool:
    """Her words for the story question's rows: context the plan reads from the answer, never a
    request for the brief reader to re-read on a later turn."""
    selection = payload.get("choice_selection") if isinstance(payload, Mapping) else None
    return isinstance(selection, Mapping) and bool(selection.get("rows"))


def creator_labels(answers: Iterable[Any]) -> dict[str, str]:
    """media id -> her words for its part, from ``choice_answers`` rows (a strategy's or a
    turn's)."""
    labels: dict[str, str] = {}
    for answer in answers or ():
        if not isinstance(answer, Mapping) or answer.get("kind") != CONFLICT_STORY_CONTEXT:
            continue
        detail = answer.get("detail")
        if not isinstance(detail, Mapping):
            continue
        for key, words in detail.items():
            media = detail.get(f"{key}_media")
            if str(key).endswith("_media") or not isinstance(media, str):
                continue
            for media_id in media.split():
                labels[media_id] = clean_label(words)
    return {media_id: words for media_id, words in labels.items() if words}


# Her typed words for a part (prod thread b165db1a: "I first landed in Salzburg and took some of
# these pictures before going to Linz for the game"). A clause is one moment: cut at sentence
# ends, commas, the joining words, and before an English "I" that starts a new one.
_CLAUSE_BREAK = re.compile(
    r"[.!?;:\n]+|,|\s(?:and|then|before|after|ve|sonra|önce|ardından)\s|(?-i:\s(?=I\s))",
    re.IGNORECASE,
)
# A sentence of her story is in the first person ("I landed", "Salzburg'a indim"); an instruction
# to Kria is not ("Add details from the match"). Word lists are folded as ``loose_words`` folds.
_FIRST_PERSON = frozenset(loose_words("we me us my our ben biz beni bizi benim bizim"))
_TR_FIRST_PERSON = tuple(loose_words("dım dum düm tım tum tüm dık duk dük tık tuk tük"))
# A clause that starts by asking for something, talks about the footage or the edit, or states a
# result says what to do or what the sourced facts say, never what happened in a part.
_ASK_VERBS = frozenset(
    loose_words(
        "add put use make create show start end begin include keep cut remove change move switch "
        "write give let place order mention edit update fix ekle koy kullan yap oluştur göster "
        "başla bitir çıkar değiştir taşı yaz güncelle"
    )
)
_ABOUT_THE_EDIT = frozenset(
    loose_words(
        "photo photos picture pictures pic pics image images clip clips video videos vlog footage "
        "edit montage text caption captions fotoğraf fotoğraflar fotoğrafları fotoğrafı resim "
        "resimler resimleri videolar videoları klip klipler klipleri kurgu yazı"
    )
)
_RESULTS = frozenset(
    loose_words(
        "won lost drew beat beaten win lose draw victory defeat score scored goal goals kazandık "
        "kazandı kaybettik kaybetti berabere yendik yendi yenildik galibiyet mağlubiyet skor gol "
        "golü"
    )
)
_SCORELINE = re.compile(r"\d\s*[-–:]\s*\d")


def words_labels(parts: Sequence[StoryPart], messages: Iterable[str]) -> dict[str, str]:
    """media id -> her own clause for its part, from the messages she typed, in order: the
    latest clause naming a part wins. A clause names a part by its label (``_named``), comes
    from a first-person sentence, and is no instruction, no talk about the footage and no
    result. Lightly tightened (joining words dropped, the first letter capitalised), never cut:
    longer than ``LABEL_CHARS`` and it names nothing. No model call."""
    labels: dict[str, str] = {}
    for message in messages:
        for sentence in re.split(r"(?<=[.!?\n])\s*", str(message or "")):
            if not _first_person(sentence):
                continue
            for raw in _CLAUSE_BREAK.split(sentence):
                clause = " ".join(raw.split()).strip(" -–")
                words = loose_words(clause)
                if (
                    not words
                    or len(clause) > LABEL_CHARS
                    or words[0] in _ASK_VERBS
                    or _ABOUT_THE_EDIT.intersection(words)
                    or _RESULTS.intersection(words)
                    or _SCORELINE.search(clause)
                ):
                    continue
                tightened = clause[:1].upper() + clause[1:]
                for part in parts:
                    if _named(part, set(words)):
                        labels.update(dict.fromkeys(part.media_ids, tightened))
    return labels


def _first_person(sentence: str) -> bool:
    words = loose_words(sentence)
    return bool(
        re.search(r"\bI\b", sentence)
        or _FIRST_PERSON.intersection(words)
        or any(len(word) > 4 and word.endswith(_TR_FIRST_PERSON) for word in words)
    )


def with_creator_words(parts: Sequence[StoryPart], messages: Iterable[str]) -> list[StoryPart]:
    """``parts`` with her typed words (``words_labels``) as ``creator_label`` where she gave no
    answer for the part: an answer to the story question is about that part alone, and wins."""
    unanswered = [part for part in parts if not part.creator_label]
    named = {
        part.part_id: part
        for part in label_parts(unanswered, words_labels(unanswered, list(messages)))
    }
    return [named.get(part.part_id, part) for part in parts]


def with_creator_facts(
    media_context: Sequence[Mapping[str, Any]], labels: Mapping[str, str]
) -> list[dict[str, Any]]:
    """``media_context`` with her words on each part's media, as ``creator`` facts."""
    if not labels:
        return [dict(entry) for entry in media_context]
    out: list[dict[str, Any]] = []
    for entry in media_context:
        row = dict(entry)
        words = labels.get(str(row.get("media_id") or ""))
        if words:
            row["facts"] = [
                *(row.get("facts") or []),
                {"kind": "creator", "value": words, "provenance": "creator"},
            ]
        out.append(row)
    return out
