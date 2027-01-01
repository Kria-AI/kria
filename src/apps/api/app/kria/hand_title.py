"""KRI-1934: a title the creator changed by hand in the editor is the title from then on.

A Save writes nothing to the chat, so her words were in no message and no requirement: a request
about the title was checked against the words the brief still had ("Partly ... not in this draft"),
and a remake drew them again. The video itself is the only witness. ``read_title`` compares the
title on it with the last words Kria wrote there; what differs is hers.

Only words that WERE on her video are ever replaced by hers. Words she asked for that Kria drew
wrong were never there, so they stay asked for and their receipt still says "Partly".

A remake draws her words itself, and from then on nothing on the video shows they were typed by
hand, while the chat still says the old ones. So the draft of a remake records what the title is
and which words it replaced (``HandTitle.record``), for the next remake. The record is no wording
decision: ``fold_creative_copy`` never sees it, so a later title change in chat is never refused
for differing from it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from app.kria.brief import (
    _MAX_DESCRIPTION_CHARS,
    MAX_LITERAL_CHARS,
    BriefRequirement,
    BriefUpdate,
    CreativeBrief,
)
from app.kria.reply_language import say
from app.pipeline.phrase_sequence import split_sentences
from app.text_fold import fold_text

RECORD_KEY = "hand_title"  # on the assistant event of a remake's draft
_MAX_WORDINGS = 12


def _key(text: object) -> str:
    """One wording as compared with another: letter case, spacing and punctuation aside. A title
    of nothing but symbols keeps them."""
    folded = fold_text(str(text or ""))
    spaced = "".join(char if char.isalnum() else " " for char in folded)
    return " ".join(spaced.split()) or folded


def _clean(text: object) -> str:
    return " ".join(str(text or "").split())


def _wordings(values: Iterable[object], *, but: str | None = None) -> tuple[str, ...]:
    """Each different wording once, in order, without ``but`` itself."""
    out: dict[str, None] = {}
    for value in values:
        if (text := _clean(value)) and text != _clean(but):
            out.setdefault(text)
    return tuple(out)[-_MAX_WORDINGS:]


@dataclass(frozen=True)
class VideoTitle:
    """The title on the video now, and what the video says about who wrote it."""

    text: str | None
    # She typed these words, or deleted Kria's title, in the editor.
    by_hand: bool = False
    # A title Kria drew is gone, whoever removed it.
    cleared: bool = False
    # Every wording this title has had on this video, and the one it was asked for with.
    earlier: tuple[str, ...] = ()
    job_id: str = ""
    # A chat edit on this video already changed the title's words.
    chat_changed: bool = False


@dataclass(frozen=True)
class HandTitle:
    """What the title is since her change by hand (``None``: none), and the words it replaced."""

    now: str | None
    was: tuple[str, ...]
    by_hand: bool = False  # the change is on this very video, not only in the record
    job_id: str = ""

    def replaces(self, text: object) -> bool:
        """These are words her change replaced (or her own words, written differently)."""
        key = _key(text)
        if not key or _clean(text) == _clean(self.now):
            return False
        return key in {_key(old) for old in self.was} or key == _key(self.now)

    def settled(self, text: str | None, *, said: str) -> str | None:
        """The title a plan that wrote ``text`` gets. Words she says in this message always win.
        A later request whose brief update asks for other title words, or types a restore of
        an earlier title, is newer and wins too."""
        if not text or _says(said, text) or not self.replaces(text):
            return text
        if _title_changed_this_turn(text, self):
            return text
        return self.now

    def after(self, title: str | None) -> HandTitle:
        """The same history once a remake is planned with ``title``."""
        return replace(self, now=title, was=_wordings([*self.was, self.now], but=title))

    def record(self) -> dict[str, Any]:
        return {"text": self.now, "was": list(self.was), "job_id": self.job_id}

    @classmethod
    def from_record(cls, raw: object) -> HandTitle | None:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("was"), list):
            return None
        text = raw.get("text")
        return cls(
            now=text if isinstance(text, str) and text else None,
            was=_wordings(value for value in raw["was"] if isinstance(value, str)),
            job_id=str(raw.get("job_id") or ""),
        )


# The title of the turn being planned; ``None`` whenever nothing was ever changed by hand.
turn_title: ContextVar[HandTitle | None] = ContextVar("kria_hand_title", default=None)
# This turn's brief updates, before her words are written back into them. The message text
# is not read for a title change.
turn_title_updates: ContextVar[tuple[BriefUpdate, ...]] = ContextVar(
    "kria_hand_title_updates", default=()
)
# Typed on a title update when this message asks to put an earlier title back, or to have a
# title again after she removed one. A look change does not set it.
RESTORE_EARLIER_TITLE = "restore_earlier_title"


def remember_title_asks(updates: Iterable[BriefUpdate]) -> None:
    """Keep this turn's structured title asks for ``settled``."""
    turn_title_updates.set(tuple(updates))


def _says(message: str, text: str) -> bool:
    return bool(_key(text)) and f" {_key(text)} " in f" {_key(message)} "


def _restores_earlier_title(update: BriefUpdate) -> bool:
    return update.facts.get(RESTORE_EARLIER_TITLE) is True


def _is_title_update(update: BriefUpdate) -> bool:
    if update.operation == "remove":
        return False
    if _restores_earlier_title(update):
        return True
    if update.kind == "text" and update.scope == "title":
        return True
    return (
        update.operation == "change"
        and bool(update.literal)
        and update.kind in {None, "text"}
        and update.scope in {None, "title"}
    )


def _repeats_replaced_words(literal: str | None, title: HandTitle) -> bool:
    """The update only restates words her change replaced. That is the earlier requirement,
    not a request to restore them: ``literal`` is only text the creator wrote out."""
    if not literal:
        return False
    if title.now and _key(literal) == _key(title.now):
        return False
    return title.replaces(literal)


def _title_changed_this_turn(text: str, title: HandTitle) -> bool:
    """This turn's brief update asks for these title words, or restores an earlier title.

    A restore is the typed ``restore_earlier_title`` fact. A literal-less add, or an add
    or change that merely repeats the old words, is not that request.
    """
    for update in turn_title_updates.get():
        if not _is_title_update(update):
            continue
        if _restores_earlier_title(update):
            return True
        if _repeats_replaced_words(update.literal, title):
            continue
        if update.literal and _key(update.literal) == _key(text):
            return True
    return False


# -- the video ------------------------------------------------------------------------------


def _moment_text_ids(variant: Mapping[str, Any]) -> set[str]:
    """The texts of a generated moment (an illustrated intro's name, its stars): not the title."""
    from app.pipeline.title_family import title_family_of  # noqa: PLC0415

    refs = [
        child.get("ref") or {}
        for group in variant.get("effect_groups") or []
        for child in group.get("children") or []
    ]
    ids = {str(ref.get("row_id")) for ref in refs if ref.get("lane") == "text_elements"}
    return {row_id for row_id in ids if title_family_of(row_id) is None}


def _title_rows(job: Any, variant: Mapping[str, Any], rows: Sequence[Any]) -> list[dict[str, Any]]:
    """The rows of the one opening title, in reading order."""
    from app.pipeline.title_family import _look_params, title_family_of  # noqa: PLC0415
    from app.services.kria_editor_ops_text import (  # noqa: PLC0415
        bars_from_variant,
        classify,
        is_guessed_title,
        sequence_source,
    )

    moments = _moment_text_ids(variant)
    rows = [row for row in rows if isinstance(row, dict) and str(row.get("id")) not in moments]
    bars = bars_from_variant(job, {**variant, "text_elements": rows})
    kinds = classify(bars)
    # A chat text nobody called a title may be her caption (KRI-1928): its words are not judged.
    titles = {b["id"] for b in bars if kinds[b["id"]] == "title" and not is_guessed_title(b)}
    live = [row for row in rows if row.get("id") in titles and not row.get("removed")]

    def lineage(row: dict[str, Any]) -> str:
        source = sequence_source(row) or str(row["id"])
        return title_family_of(source) or source

    def start(row: dict[str, Any]) -> float:
        value = row.get("start_s")
        return float(value) if isinstance(value, (int, float)) else 0.0

    if not live:
        return []
    # Kria's own title wins over a text she put beside it on the opening.
    first = min(live, key=lambda row: (title_family_of(lineage(row)) is None, start(row)))
    return sorted(
        (row for row in live if lineage(row) == lineage(first)),
        key=lambda row: (int((_look_params(row) or {}).get("line") or 0), start(row)),
    )


def _reading(rows: Sequence[Mapping[str, Any]]) -> str | None:
    """The whole title: a look's lines and a word-by-word title's pieces read as one."""
    texts = [text for row in rows if (text := _clean(row.get("text")))]
    if len(texts) > 1 and all(b.startswith(a) for a, b in zip(texts, texts[1:], strict=False)):
        return texts[-1]  # words that build up: the last piece holds them all
    return " ".join(texts) or None


def read_title(
    job: Any,
    variant: Mapping[str, Any],
    *,
    chat_changes: Iterable[Iterable[Mapping[str, Any]] | None],
) -> VideoTitle:
    """``variant`` is the video as the creator sees it now (its chat draft and unsaved edits in);
    ``chat_changes`` the ``editor_text_diff`` of each chat draft on this job, oldest first."""
    from app.pipeline.title_family import title_family_of  # noqa: PLC0415
    from app.services.kria_editor_ops_text import _HAND_TEXT_ID  # noqa: PLC0415

    plan = getattr(job, "assembly_plan", None) or {}
    drawn = (plan.get("guided_story_execution_plan") or {}).get("text_elements")
    asked = ((getattr(job, "all_candidates", None) or {}).get("creator_strategy") or {}).get(
        "opening_title"
    )
    edited = bool(variant.get("text_elements_user_edited"))
    # The Talking worker sets that flag on its own first render; only a Save leaves this one.
    saved = edited and bool(variant.get("editor_render_attempt"))
    if not isinstance(drawn, list) and not saved:
        # Nothing was saved over it yet: the stored video is what Kria drew.
        drawn = next(
            (
                row.get("text_elements")
                for row in plan.get("variants") or []
                if isinstance(row, dict) and row.get("variant_id") == variant.get("variant_id")
            ),
            None,
        )
    first = _title_rows(job, variant, drawn) if isinstance(drawn, list) else []
    shown = _title_rows(job, variant, variant.get("text_elements") or [])
    text = _reading(shown)

    # The last words Kria wrote on each row. A chat turn that found other words there than the
    # ones it knew was editing hers.
    moments = _moment_text_ids(variant)
    wrote: dict[str, str | None] = {str(row["id"]): _clean(row.get("text")) for row in first}
    hers: set[str] = set()
    earlier: list[object] = [_reading(first), asked]
    chat_changed = False
    for changes in chat_changes:
        for change in changes or ():
            row_id = str(change.get("id"))
            if change.get("role") != "title" or row_id in moments:
                continue
            before = _clean(change.get("before")) or None
            after = _clean(change.get("after")) or None
            if before != after:
                chat_changed = True
            if before and row_id in wrote and wrote[row_id] != before:
                hers.add(before)
            wrote[row_id] = after
            if "::sequence-" not in row_id and "-line-" not in row_id and len(first) < 2:
                earlier += [before, after]

    def typed(row: Mapping[str, Any]) -> bool:
        words, row_id = _clean(row.get("text")), str(row["id"])
        if row_id in wrote:
            return words != wrote[row_id] or words in hers
        return bool(_HAND_TEXT_ID.fullmatch(row_id))

    by_hand = any(typed(row) for row in shown)
    present = {
        str(row.get("id"))
        for row in variant.get("text_elements") or []
        if isinstance(row, Mapping) and not row.get("removed")
    }
    # One line of a multi-line title gone, the others unchanged: still her edit.
    if shown and any(words and row_id not in present for row_id, words in wrote.items()):
        by_hand = True
    # Talking keeps no drawn copy, so a line marked removed is the witness.
    if (
        not by_hand
        and shown
        and saved
        and any(
            isinstance(row, Mapping)
            and bool(row.get("removed"))
            and (row.get("role") == "generative_intro" or title_family_of(str(row.get("id"))))
            for row in variant.get("text_elements") or []
        )
    ):
        by_hand = True
    if not by_hand and shown and not wrote and saved and isinstance(asked, str) and asked:
        # The other renderers keep no copy of what they drew, but they draw the asked words (at
        # most cut short, or in another order of lines), so other words after a Save are hers.
        by_hand = not _key(asked).startswith(_key(text)) and sorted(_key(asked).split()) != sorted(
            _key(text).split()
        )
    cleared = not shown and any(words for row_id, words in wrote.items() if row_id not in present)
    if not shown and not wrote and saved and asked:
        # There a Save marks the title she deleted. One that is simply missing may never have been
        # drawn, and her ask for it still stands.
        cleared = any(
            isinstance(row, Mapping)
            and bool(row.get("removed"))
            and (row.get("role") == "generative_intro" or title_family_of(str(row.get("id"))))
            for row in variant.get("text_elements") or []
        )
    return VideoTitle(
        text=text,
        by_hand=by_hand or (cleared and edited),
        cleared=cleared or (not shown and any(value is None for value in wrote.values())),
        earlier=_wordings(earlier, but=text),
        job_id=str(getattr(job, "id", "") or ""),
        chat_changed=chat_changed,
    )


def settle(video: VideoTitle | None, record: HandTitle | None) -> HandTitle | None:
    """What the title is as this turn starts, or ``None`` when no change by hand was ever seen."""
    if video is None or not (video.by_hand or record is not None):
        return record
    was = [*(record.was if record else ()), record.now if record else None, *video.earlier]
    now = video.text
    if record is not None:
        if video.by_hand and record.job_id == video.job_id and record.replaces(video.text):
            # She asked for these words in a remake of this very video that is not made yet.
            now = record.now
            was.append(video.text)
        elif not video.text and not video.cleared:
            now = record.now  # this video could not say
        elif (
            not video.by_hand
            and not video.chat_changed
            and record.now
            and video.text
            and _key(video.text) != _key(record.now)
        ):
            # Kria drew something other than the title the remake recorded. That typo is
            # not hers: keep the recorded words, and treat the wrong drawing as replaced.
            now = record.now
            was.append(video.text)
    if now and len(now) > MAX_LITERAL_CHARS:
        return record  # no title ask can hold it
    return HandTitle(
        now=now,
        was=_wordings(was, but=now),
        by_hand=video.by_hand and now == video.text,
        job_id=video.job_id,
    )


# -- the brief ------------------------------------------------------------------------------


def _is_title(value: BriefRequirement | BriefUpdate) -> bool:
    return value.kind == "text" and value.scope == "title"


def _reworded(value: Any, now: str) -> dict[str, Any]:
    """The fields of a title ask that carry its words, with hers."""
    description = value.description
    if description and value.literal:
        description = description.replace(value.literal, now)[:_MAX_DESCRIPTION_CHARS].strip()
    return {"literal": now, "description": description}


def with_her_words(brief: CreativeBrief | None, title: HandTitle | None) -> CreativeBrief | None:
    """The brief this turn is planned against: a live title ask names the words on her video.

    Read only. Storing it needs an update (``brief_fixes``), or the reply to an unrelated request
    would report on the title.
    """
    if brief is None or title is None or not title.by_hand or not title.now:
        return brief
    requirements: list[BriefRequirement] = [
        req.model_copy(update=_reworded(req, title.now))
        if req.live and _is_title(req) and req.literal and title.replaces(req.literal)
        else req
        for req in brief.requirements
    ]
    return brief.model_copy(update={"requirements": requirements})


def _without_restore_fact(update: BriefUpdate) -> BriefUpdate:
    """The restore fact is this turn's signal. It is not stored on the title requirement."""
    if RESTORE_EARLIER_TITLE not in update.facts:
        return update
    facts = {key: value for key, value in update.facts.items() if key != RESTORE_EARLIER_TITLE}
    return update.model_copy(update={"facts": facts})


def with_her_words_in_updates(
    updates: Iterable[BriefUpdate], title: HandTitle | None, *, said: str
) -> tuple[BriefUpdate, ...]:
    """This turn's own updates, where the model repeated the words her change replaced."""
    batch = tuple(_without_restore_fact(update) for update in updates)
    if title is None or not title.now:
        return batch
    return tuple(
        update.model_copy(update=_reworded(update, title.now))
        if update.operation != "remove"
        and _is_title(update)
        and update.literal
        and title.settled(update.literal, said=said) != update.literal
        else update
        for update in batch
    )


def brief_fixes(
    brief: CreativeBrief | None, title: HandTitle, *, targeted: Iterable[str | None]
) -> tuple[BriefUpdate, ...]:
    """The updates that make a remake's stored title asks name the title it is planned with."""
    if brief is None or not title.now:
        return ()
    skip = set(targeted)
    return tuple(
        BriefUpdate(
            operation="change",
            target_requirement_id=req.id,
            expected_version=brief.version,
            kind=req.kind,
            scope=req.scope,
            facts=req.facts,
            **_reworded(req, title.now),
        )
        for req in brief.live()
        if req.id not in skip and _is_title(req) and req.literal and title.replaces(req.literal)
    )


# -- what the planner is told and says --------------------------------------------------------


def note(title: HandTitle) -> str:
    """For the Main Creator (``server_note``): its chat history only has the old words."""
    old = ", ".join(f'"{text}"' for text in title.was[-3:])
    if title.now is None:
        return (
            f"The creator removed the opening title {old} from the video in the editor. Leave "
            "opening_title out unless this message asks for a title."
        )[:500]
    return (
        f'The creator changed the opening title in the editor. It now reads "{title.now}" and '
        f"replaces {old}. A new version keeps it as opening_title unless this message asks for "
        "other words. Do not name the old words."
    )[:500]


def retold(text: str | None, old: str | None, now: str | None) -> str | None:
    """A plan summary written around ``old`` words, naming the title the plan really has."""
    if not text or not old or old not in text:
        return text
    if now:
        return text.replace(old, now)
    kept = [part for part in split_sentences(text) if old not in part]
    return " ".join(kept) or say(
        en="Here's a new version without a title.", tr="Başlıksız yeni bir sürüm hazırladım."
    )


__all__ = [
    "RECORD_KEY",
    "HandTitle",
    "VideoTitle",
    "brief_fixes",
    "note",
    "read_title",
    "retold",
    "remember_title_asks",
    "settle",
    "RESTORE_EARLIER_TITLE",
    "turn_title",
    "turn_title_updates",
    "with_her_words",
    "with_her_words_in_updates",
]
