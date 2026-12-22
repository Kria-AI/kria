"""One recap highlight question before the first draft.

On a recap thread this replaces the story-context question. Answers replay
from thread events, the same way ``choice_selection`` does.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.kria.reply_language import say
from app.pipeline.recap_2026 import (
    is_recap,
    named_highlights_in_ask,
    recap_ask_in_turn,
    trim_callout,
)
from app.services.choice_questions import (
    EVENT_TYPE_KEY,
    ChoiceCapability,
    Events,
    UnresolvedChoice,
    _digest,
    _option,
)
from app.services.story_parts import StoryPart, ledger_base, story_parts_order_on
from app.text_fold import loose_words

CONFLICT_RECAP_HIGHLIGHTS = "recap_highlights"
OPT_KRIA = "kria"
_DRAFTED = frozenset({"draft_applied", "generation_ready"})
_SKIP = ("just make it", "skip", "you choose", "you decide", "geç", "atla", "sen yap")
_EVENT_CUES = (
    "crowd",
    "stadium",
    "stage",
    "cake",
    "landmark",
    "match",
    "concert",
    "birthday",
    "wedding",
    "maç",
    "konser",
)


@dataclass(frozen=True)
class RecapCandidate:
    key: str
    label: str
    media_ids: tuple[str, ...]
    month: int | None = None


def may_ask(events: Events) -> bool:
    for role, payload in events:
        if not isinstance(payload, Mapping):
            continue
        if role == "assistant" and payload.get(EVENT_TYPE_KEY) in _DRAFTED:
            return False
        question = payload.get("choice_question")
        if isinstance(question, Mapping) and question.get("kind") == CONFLICT_RECAP_HIGHLIGHTS:
            return False
    return True


def recap_thread(strategy: Mapping[str, Any] | None, creator_text: str | None) -> bool:
    return is_recap(strategy) or recap_ask_in_turn(creator_text)


def _part_label(part: StoryPart, month: int | None) -> str:
    place = (part.label or "").split(",")[0].strip()
    theme = (part.theme or "").strip()
    cue = next((word for word in _EVENT_CUES if word in theme.casefold()), None)
    if cue and place:
        return trim_callout(f"{place} {cue}")
    if place:
        return trim_callout(place)
    if theme:
        return trim_callout(theme)
    if month:
        from app.pipeline.recap_2026 import month_name  # noqa: PLC0415

        return f"a weekend in {month_name(month, 'en')}"
    return "a day that stood out"


def propose_candidates(
    snapshot: Mapping[str, Any] | None,
    *,
    facts_on: bool,
) -> list[RecapCandidate]:
    rows = [
        row for row in (snapshot or {}).get("clip_assignments") or [] if isinstance(row, Mapping)
    ]
    visuals = [row for row in (snapshot or {}).get("visuals") or [] if isinstance(row, Mapping)]
    base = ledger_base(rows, visuals, facts_on=facts_on, enabled=story_parts_order_on())
    ranked: list[tuple[float, RecapCandidate]] = []
    analysis = {
        str(row.get("media_id")): row.get("analysis")
        if isinstance(row.get("analysis"), Mapping)
        else {}
        for row in (*rows, *visuals)
    }
    for part in base.parts:
        score = float(len(part.media_ids))
        month = part.start_at.month if part.start_at is not None else None
        for media_id in part.media_ids:
            data = analysis.get(media_id) or {}
            hook = data.get("hook_score", 0)
            if isinstance(hook, (int, float)):
                score += float(hook)
            blob = " ".join(
                str(data.get(key) or "")
                for key in ("summary", "activity", "setting", "subject", "description")
            ).casefold()
            if any(cue in blob for cue in _EVENT_CUES):
                score += 4
        if part.label:
            score += 2
        label = _part_label(part, month)
        if not label:
            continue
        ranked.append(
            (
                score,
                RecapCandidate(part.part_id, label, tuple(part.media_ids), month),
            )
        )
    ranked.sort(key=lambda item: -item[0])
    picked: list[RecapCandidate] = []
    seen_months: set[int] = set()
    for _score, candidate in ranked:
        if candidate.month is not None and candidate.month in seen_months and len(picked) >= 2:
            continue
        picked.append(candidate)
        if candidate.month is not None:
            seen_months.add(candidate.month)
        if len(picked) == 4:
            break
    return picked


def recap_highlights_choice(
    strategy: Mapping[str, Any],
    brief: Any,
    cap: ChoiceCapability,
) -> UnresolvedChoice | None:
    del brief
    if not recap_thread(strategy, cap.creator_request):
        return None
    if (strategy.get("edit_format") or "montage") != "montage":
        return None
    if named_highlights_in_ask(cap.creator_request):
        return None
    footage = getattr(cap, "recap_footage", None)
    candidates = list(footage or [])
    if len(candidates) < 1:
        return None
    shown = candidates[:3]
    names = " · ".join(candidate.label for candidate in candidates)
    extra = ""
    if len(candidates) > 3:
        extra = " " + candidates[3].label
    options = [
        _option(candidate.key, label=(candidate.label, candidate.label)) for candidate in shown
    ]
    options.append(
        _option(
            OPT_KRIA,
            label=("You decide", "Sen karar ver"),
            recommended=True,
            aliases=("skip", "just make it", "you choose"),
            tr_aliases=("geç", "atla", "sen yap"),
        )
    )
    return UnresolvedChoice(
        kind=CONFLICT_RECAP_HIGHLIGHTS,
        conflict_id=CONFLICT_RECAP_HIGHLIGHTS,
        field_path="recap_highlights",
        requirement_ids=(),
        intro=say(
            en="Here are the moments that stood out: {names}.{extra}",
            tr="Öne çıkan anlar: {names}.{extra}",
            names=names,
            extra=extra,
        ),
        reason=say(
            en=(
                "Which were the highlights of your 2026? Tap any, or tell me in your words, "
                "like 'going to that match was a highlight'."
            ),
            tr="2026'nın öne çıkanları hangileriydi? Seç ya da kendi cümlenle yaz.",
        ),
        options=tuple(options),
        input_digest=_digest(CONFLICT_RECAP_HIGHLIGHTS, [list(c.media_ids) for c in candidates]),
    )


def recap_highlights_answer(events: Events) -> dict[str, Any] | None:
    question: Mapping[str, Any] | None = None
    for role, payload in events:
        if not isinstance(payload, Mapping):
            continue
        asked = payload.get("choice_question") if role == "assistant" else None
        if isinstance(asked, Mapping) and asked.get("kind") == CONFLICT_RECAP_HIGHLIGHTS:
            question = asked
            continue
        selection = payload.get("choice_selection") if role == "user" else None
        if question is None or not isinstance(selection, Mapping):
            continue
        if selection.get("question_id") not in {None, question.get("question_id")}:
            if selection.get("question_id") != question.get("question_id"):
                continue
        option = str(selection.get("option_key") or selection.get("option") or "")
        free = str(selection.get("free_text") or selection.get("text") or "").strip()
        labels = {
            str(row.get("key")): str(row.get("label") or "")
            for row in question.get("options") or []
            if isinstance(row, Mapping)
        }
        skipped = option == OPT_KRIA or free.casefold() in _SKIP
        confirmed: list[dict[str, str]] = []
        if not skipped:
            if option and option != OPT_KRIA and labels.get(option):
                confirmed.append({"id": option, "label": labels[option], "source": "tapped"})
            if free:
                matched = [
                    {"id": key, "label": label, "source": "typed"}
                    for key, label in labels.items()
                    if key != OPT_KRIA
                    and label
                    and (
                        label.casefold() in free.casefold()
                        or any(
                            word in free.casefold()
                            for word in label.casefold().split()
                            if len(word) >= 4
                        )
                    )
                ]
                confirmed.extend(
                    matched or [{"id": "typed", "label": trim_callout(free), "source": "typed"}]
                )
        return {
            "conflict": CONFLICT_RECAP_HIGHLIGHTS,
            "kind": CONFLICT_RECAP_HIGHLIGHTS,
            "option": OPT_KRIA if skipped else option or "typed",
            "input_digest": str(question.get("input_digest") or CONFLICT_RECAP_HIGHLIGHTS),
            "detail": {
                "skipped": skipped,
                "highlights": confirmed,
                "free_text": free,
            },
        }
    return None


def confirmed_from_strategy(
    strategy: Mapping[str, Any] | None,
) -> tuple[list[dict[str, str]], bool]:
    data = strategy or {}
    pinned = data.get("recap_highlights")
    if isinstance(pinned, list) and pinned:
        rows = []
        for row in pinned:
            if isinstance(row, Mapping) and row.get("label"):
                rows.append(
                    {
                        "id": str(row.get("id") or row.get("label")),
                        "label": str(row["label"]),
                        "source": str(row.get("source") or "asked"),
                    }
                )
        return rows, False
    for answer in data.get("choice_answers") or ():
        if not isinstance(answer, Mapping) or answer.get("kind") != CONFLICT_RECAP_HIGHLIGHTS:
            continue
        detail = answer.get("detail") if isinstance(answer.get("detail"), Mapping) else {}
        if detail.get("skipped"):
            return [], True
        rows = []
        for row in detail.get("highlights") or ():
            if isinstance(row, Mapping) and row.get("label"):
                rows.append(
                    {
                        "id": str(row.get("id") or row["label"]),
                        "label": str(row["label"]),
                        "source": str(row.get("source") or "tapped"),
                    }
                )
        return rows, False
    asked = named_highlights_in_ask(str(data.get("recap_ask") or ""))
    if asked:
        return [
            {"id": text, "label": trim_callout(text), "source": "asked"} for text in asked
        ], False
    return [], False


def capability_fields(
    events: Events,
    snapshot: Mapping[str, Any] | None,
    *,
    facts_on: bool,
    strategy: Mapping[str, Any] | None,
    creator_text: str | None,
) -> dict[str, Any]:
    events = list(events)
    if not recap_thread(strategy, creator_text) or not may_ask(events):
        return {"recap_footage": None}
    return {"recap_footage": propose_candidates(snapshot, facts_on=facts_on)}


def is_recap_answer(payload: object) -> bool:
    if not isinstance(payload, Mapping):
        return False
    selection = payload.get("choice_selection")
    return isinstance(selection, Mapping) and selection.get("kind") == CONFLICT_RECAP_HIGHLIGHTS


def match_free_text(text: str, candidates: Sequence[RecapCandidate]) -> list[RecapCandidate]:
    words = set(loose_words(text))
    hits = []
    for candidate in candidates:
        label_words = set(loose_words(candidate.label))
        if (
            label_words
            and label_words <= words
            or any(word in words for word in label_words if len(word) >= 4)
        ):
            hits.append(candidate)
    return hits
