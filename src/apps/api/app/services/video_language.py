"""The language of the words Kria writes on a video (KRI-1911).

One rule, used by every site that writes them (scenes and their ideas, titles, the
intro-look tiles, the writer of a generated clip's prompt): a language the creator asked for,
else the language spoken on the video, else the chat's when nobody speaks.

What Kria says to her (refusals, questions, buttons) is not decided here: that stays in the
chat's language (`app.kria.reply_language`).

``caption_language`` is never read as the spoken language: her captions may be translated.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from app.pipeline.caption_language import (
    CAPTION_LANGUAGES,
    canonical_caption_language,
    caption_language_verdict,
    infer_language_from_text,
)

_CODE = re.compile(r"[a-z]{2,3}")
_NAMES = {language.code: language.english for language in CAPTION_LANGUAGES}


def video_language(
    *, spoken: Iterable[str] = (), chat: str | None = None, asked: str | None = None
) -> str:
    """``asked``, else the most spoken of ``spoken`` (one entry per sentence; the first heard
    wins a tie), else ``chat``; "" when none is known."""
    if asked:
        return canonical_caption_language(asked)
    heard = Counter(code for code in map(canonical_caption_language, spoken) if code)
    return heard.most_common(1)[0][0] if heard else chat or ""


def language_code(language: str | None) -> str:
    """``language`` when it is a code; "" for whisper's name of a rare one ("uzbek"), which a
    model input that takes codes only would refuse."""
    base = canonical_caption_language(language).split("-", 1)[0]
    return base if _CODE.fullmatch(base) else ""


def language_name(language: str | None) -> str:
    """ "Turkish" for "tr"; "" for a language outside the caption table."""
    return _NAMES.get(canonical_caption_language(language), "")


def asked_language(language: str | None, quote: str | None, said: str) -> str:
    """The language a model read her asking for, kept only with her own words that ask for it.
    A model that names the language ``said`` is merely written in would put English titles on a
    Turkish video."""
    code = canonical_caption_language(language)
    words = _plain(quote or "")
    return code if code in _NAMES and words and words in _plain(said) else ""


def clearly_not_in(text: str, language: str) -> bool:
    """``text`` is clearly in another language than ``language``. A title too short to tell by
    its words ("Black: myth vs. truth") is not."""
    from app.services.suggestions.kinds.hook import wrong_language  # noqa: PLC0415

    if caption_language_verdict([text], language)[0] == "contradicted":
        return True
    # Its word lists tell Turkish from English only: "ama" is Spanish and Italian too.
    return canonical_caption_language(language) in {"tr", "en"} and wrong_language(text, language)


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def plays_voiceover(item: Any) -> bool:
    """Her recording is the voice of the video, not the clips under it (the render's own test)."""
    return getattr(item, "audio_mode", None) == "voiceover" and bool(
        getattr(item, "voiceover_gcs_path", None)
    )


def voiceover_language(db: Any, item: Any) -> str:
    """The language of the item's voiceover, as kept by whatever last listened to it: the speech
    cleanup before a render (only where that preflight runs), else the render on the item. ""
    when nothing has. Nothing is transcribed here."""
    from sqlalchemy import func, select  # noqa: PLC0415

    from app.models import Job, SpeechCleanupAnalysis  # noqa: PLC0415
    from app.services.scene_host import (  # noqa: PLC0415
        NARRATION_LANGUAGE_FIELD,
        NARRATION_WORDS_FIELD,
    )
    from app.services.transcript_source import validated_words  # noqa: PLC0415

    path = item.voiceover_gcs_path
    if not path:
        return ""
    # The same recording by path and generation, superseded or not: only a policy change retires
    # a row whose recording stayed. The language alone is read; the words are private.
    heard = db.scalar(
        select(func.jsonb_extract_path_text(SpeechCleanupAnalysis.analysis_payload, "language"))
        .where(
            SpeechCleanupAnalysis.plan_item_id == item.id,
            SpeechCleanupAnalysis.source_kind == "voiceover",
            SpeechCleanupAnalysis.source_storage_path == path,
            SpeechCleanupAnalysis.source_generation == str(item.voiceover_generation or ""),
            SpeechCleanupAnalysis.analysis_payload.is_not(None),
        )
        .order_by(SpeechCleanupAnalysis.created_at.desc())
        .limit(1)
    )
    if heard:
        return heard
    job = db.get(Job, item.current_job_id) if item.current_job_id else None
    if job is None or (job.all_candidates or {}).get("voiceover_gcs_path") != path:
        return ""
    for variant in (job.assembly_plan or {}).get("variants") or []:
        if not isinstance(variant, Mapping):
            continue
        words = validated_words(variant.get(NARRATION_WORDS_FIELD)) or []
        kept = variant.get(NARRATION_LANGUAGE_FIELD) or spoken_in_words(w["word"] for w in words)
        if kept:
            return str(kept)
    return ""


def spoken_in_talk(talk: Iterable[Any]) -> list[str]:
    """The language of each `opening_titles.TalkSentence`. A clip whose record holds none (an
    older one) is read from its own words."""
    clips: dict[str, list[Any]] = {}
    for sentence in talk:
        clips.setdefault(sentence.media_id, []).append(sentence)
    spoken: list[str] = []
    for said in clips.values():
        known = said[0].language or spoken_in_words(s.text for s in said)
        spoken += [known] * len(said)
    return spoken


def spoken_in_clips(
    assignments: Iterable[Any] | None, media_ids: Collection[str] | None = None
) -> list[str]:
    """`spoken_in_talk` of the stored clip records: of the clips in ``media_ids``, or of all."""
    from types import SimpleNamespace  # noqa: PLC0415

    from app.services.opening_titles import item_talk_sentences  # noqa: PLC0415

    rows = [
        row
        for row in assignments or ()
        if isinstance(row, Mapping) and (media_ids is None or row.get("media_id") in media_ids)
    ]
    return spoken_in_talk(item_talk_sentences(SimpleNamespace(clip_assignments=rows)))


def spoken_in_words(words: Iterable[str]) -> str:
    """The language her words are in, "" when they do not say."""
    return infer_language_from_text(" ".join(words))
