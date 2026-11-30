"""Recognize sourcing new footage before searching the creator's uploaded footage."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.text_fold import loose_case, loose_words

_WEB = re.compile(r"\b(?:online|(?:on|from) (?:the )?(?:web|internet)|internetten|webden)\b")
_VISUAL = re.compile(
    r"\b(?:clips?|videos?|footage|b roll|photos?|images?|visuals?|"
    r"(?:klip|video|goruntu|fotograf|gorsel)\w*)\b"
)
_LOOKUP = re.compile(r"\b(?:find|search|look for|get|source|fetch|download|bul\w*|ara\w*)\b")
_INSERT = re.compile(r"\b(?:add|put|use|insert|import|include|ekle\w*|koy\w*|yerlestir\w*)\b")
_NEGATED = re.compile(
    r"\b(?:(?:don t|do not|never) (?:find|search|look for|get|source|fetch|download|"
    r"add|put|use|insert|import|include)|(?:bulma|arama|ekleme|koyma|kullanma))\b"
)
_OWN_OPENER = re.compile(
    r"\b(?:start|open|begin) with (?:my|the) uploaded (?:clip|video)\b|"
    r"\b(?:yukledigim|ekledigim|koydugum)\b.{0,32}\b(?:basla\w*|baslayacagiz)\b"
)
_NEW_VISUALS = re.compile(
    r"\b(?:then you (?:find|source)|sonra sen)\b.{0,100}"
    r"\b(?:footage|clips?|videos?|(?:video|klip|goruntu)\w*)\b.{0,32}"
    r"\b(?:find\b|bul\w*|add\b|put\b|ekle\w*|koy\w*)\b"
)
_UPLOADED = re.compile(
    r"\b(?:in (?:my|the|these|those) (?:uploaded |attached )?(?:clips?|videos?|footage|uploads)|"
    r"on (?:my|this) (?:phone|device)|yukledigim|yukledigimiz|ekledigim|kliplerim\w*|"
    r"videolarim\w*|videomda)\b"
)
_TEXT_OUTPUT = re.compile(
    r"\b(?:as (?:an? |the )?(?:caption|title|on screen text)|"
    r"(?:baslik|altyazi|metin|yazi) olarak)\b"
)
_QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”')
_SECONDS = r"(?:s|sec|seconds?|saniye\w*)"
_NUMBER = (
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"bir|iki|uc|dort|bes|alti|yedi|sekiz|dokuz|on)"
)
_TIMING_REPLY = re.compile(
    rf"(?:(?:at|after|each|each one|her biri|her klip) )?{_NUMBER} {_SECONDS}"
    r"(?: each| olsun| sonra)?"
)
_DELEGATED = re.compile(
    r"(?:you (?:can )?(?:find|get) (?:them|the clips)|sen (?:bul|bulcan|bulacaksin)(?: onlari)?)"
)


def _explicit_source(message: str) -> bool:
    message = _QUOTED.sub(" ", message)
    if _OWN_OPENER.search(message) and (extra := _NEW_VISUALS.search(message)):
        if not (
            _UPLOADED.search(extra[0]) or _NEGATED.search(extra[0]) or _TEXT_OUTPUT.search(extra[0])
        ):
            return True
    # Scope source and action together. A short "find and add from online" can refer to a
    # visual in the immediately preceding clause, not a visual elsewhere in the conversation.
    prior_mentions_visuals = False
    for clause in re.split(r"[.!?;\n]", message):
        words = " ".join(loose_words(clause))
        mentions_visuals = bool(_VISUAL.search(words))
        if (
            (mentions_visuals or prior_mentions_visuals)
            and _WEB.search(words)
            and _LOOKUP.search(words)
            and _INSERT.search(words)
            and not _NEGATED.search(words)
            and not _UPLOADED.search(words)
            and not _TEXT_OUTPUT.search(words)
        ):
            return True
        if words:
            prior_mentions_visuals = mentions_visuals
    return False


def _source_followup(words: str) -> bool:
    if _NEGATED.search(words):
        return False
    return bool(
        _TIMING_REPLY.fullmatch(words)
        or _DELEGATED.fullmatch(words)
        or (len(words.split()) <= 12 and _WEB.search(words) and _LOOKUP.search(words))
    )


def asks_for_external_visuals(message: str, conversation: Sequence[Mapping[str, str]]) -> bool:
    if _explicit_source(loose_case(message)):
        return True
    words = " ".join(loose_words(message))
    if not _source_followup(words):
        return False
    # Timing and delegated-source replies only refine the last substantive creator request.
    # Never let an earlier assistant question define the source or cross a new request.
    for row in reversed(conversation):
        if row.get("role") != "user":
            continue
        prior = row.get("content", "")
        prior_words = " ".join(loose_words(prior))
        if not prior_words or prior_words == words:
            continue
        if _explicit_source(loose_case(prior)):
            return True
        if not _source_followup(prior_words):
            return False
    return False
