"""What the creator is told when research before approval produced no sourced text.

One sentence per ``ResearchFailure``, in her language. Prod thread b165db1a told her "The source
search returned no usable cited facts" after searches that returned 9 facts (the writer's answer
had been malformed), and "“Guendouzi put us 1-0 up.” states numbers its cited facts do not: 1, 0"
in English to a reader of any language.
"""

from __future__ import annotations

from typing import Any

from app.kria.reply_language import say
from app.schemas.research import PreparedResearch, ResearchFailure

# Keyed by `ResearchFailure` value (a literal, so `build_copy_catalog` harvests the pairs).
_LINES: dict[str, tuple[str, str]] = {
    "no_sources": (
        "The source search found no cited facts for this topic.",
        "Kaynak araması bu konu için kaynaklı bir bilgi bulamadı.",
    ),
    "search_failed": (
        "The source search didn't return an answer I could use.",
        "Kaynak araması kullanabileceğim bir yanıt döndürmedi.",
    ),
    "writer_failed": (
        "Sources were found, but the text written from them came back malformed.",
        "Kaynaklar bulundu ama onlardan yazılan metin hatalı geldi.",
    ),
    "review_rejected": (
        "The source check found a line its cited facts don't fully support.",
        "Kaynak kontrolü, kaynaklı bilgilerin tam desteklemediği bir satır buldu.",
    ),
    "unsourced_number": (
        "A written line gave a number its sources don't state.",
        "Yazılan bir satır, kaynaklarında geçmeyen bir sayı verdi.",
    ),
    "check_failed": (
        "The written text didn't pass the source checks.",
        "Yazılan metin kaynak kontrollerini geçemedi.",
    ),
    "unmet": (
        "The sources found don't cover what you asked for.",
        "Bulunan kaynaklar istediğin şeyi kapsamıyor.",
    ),
    "no_match": (
        "No sourced fact matched what your clips show.",
        "Hiçbir kaynaklı bilgi kliplerinde görünenle eşleşmedi.",
    ),
    "stale": (
        "The draft changed while its sources were being checked.",
        "Kaynaklar kontrol edilirken taslak değişti.",
    ),
    "timed_out": (
        "Checking the sources took longer than I can wait.",
        "Kaynakları kontrol etmek bekleyebileceğimden uzun sürdü.",
    ),
    "service_error": (
        "The AI service failed while the sources were being checked.",
        "Kaynaklar kontrol edilirken yapay zekâ hizmeti hata verdi.",
    ),
    "left_out": (
        "You chose the version without the sourced facts.",
        "Kaynaklı bilgiler olmadan sürümü seçtin.",
    ),
}


def failure_line(prepared: PreparedResearch) -> str:
    """Why ``prepared`` failed, as the creator reads it.

    A format limit's ``reason`` is already her copy. A result cached before failures were typed
    keeps its stored reason."""
    failure = prepared.failure
    if failure is None or failure == ResearchFailure.FORMAT or failure not in _LINES:
        return prepared.reason
    return say(en=_LINES[failure][0], tr=_LINES[failure][1])


def omission_line(raw: Any, requirement_id: str) -> str | None:
    """Why a draft that goes ahead without research ask ``requirement_id`` leaves it out, or
    None when its research did not fail. A format that cannot show sourced text is None too:
    the creator chooses between another format and none (the hold's question)."""
    failed = failed_research(raw)
    if failed is None or failed.requirement_id != requirement_id:
        return None
    if failed.failure == ResearchFailure.FORMAT:
        return None
    return failure_line(failed)


def failed_research(raw: Any) -> PreparedResearch | None:
    """``raw`` (a pinned or prepared result, or None) when it is a failed result, else None."""
    if raw is None:
        return None
    try:
        prepared = (
            raw if isinstance(raw, PreparedResearch) else PreparedResearch.model_validate(raw)
        )
    except ValueError:
        return None
    return prepared if prepared.status == "failed" else None
