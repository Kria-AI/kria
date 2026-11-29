"""A word said twice in a row by accident ("…artık son, … son kısımlarındayız").

Speech cleanup cuts pauses, filler sounds and abandoned takes. A creator who starts a word,
hesitates and says it again restarts nothing a sentence-level retake detector sees, so both
copies stayed in and the captions showed the word twice (Cusco DJI T1, 2026-11-17, KRI-1626).
This module finds that shape, deterministically, and hands the FIRST copy to the cut planner as
a one-word retake span, so it gets the same outward snapping, voice-guard exemption, re-listen
and receipts as an abandoned take. The cut runs up to the kept copy, so the hesitation goes too.

Precision over recall (failure modes: ``docs/reviews/kri-1626-stuttered-repeat-failure-modes.md``).
A pair is a stutter only when ALL of these hold:

* the two words are the same once case and punctuation are folded, hold no digit, are not
  fillers (rule 1 owns those) and are not on the keep list of words people double on purpose
  (intensifiers, yes/no, greetings, interjections);
* exactly two copies ("work, work, work" is a rhythm);
* a silent hesitation sits between them: a stamped gap of ``MIN_PAUSE_S`` to ``MAX_PAUSE_S``
  that one silencedetect span covers up to the kept copy's start. Reduplication ("yavaş yavaş",
  "very very", "had had") is fluent and has none;
* the first copy is mid-sentence: the word before it runs straight into it and does not end a
  sentence, and the first copy does not end one either (an answer and its echo, "Maximo.
  Maximo.", is two utterances);
* the kept copy carries on: no closing punctuation on it and the next word follows at once;
* each copy has room for its syllables (a zero-length stamp is whisper's guess, not a word).

``confirm_stuttered_repeats`` then asks the KRI-1017 voicing detector: a voice in each copy's
stamp and none in the hesitation. Pure: no I/O, no settings. Callers gate it on
``SPEECH_CLEANUP_REPEAT_CUT_ENABLED`` and the retake switches (it is cut and counted as a retake).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.pipeline.silence_cut import (
    PAD_S,
    SQUEEZE_MAX_SYLLABLES_PER_S,
    _syllables,
    is_filler_token,
)
from app.text_fold import fold_case, word_key

MIN_PAUSE_S = 0.4  # a hesitation, not the beat between two fluent copies
MAX_PAUSE_S = 3.0  # longer: the speaker stopped; the pause rule owns it
MAX_FLOW_GAP_S = 0.3  # the word before runs into the first copy, the kept copy into the next
MIN_VOICED_S = 0.05  # one voiced run (speech_voice_guard.MIN_VOICED_RUN_S) in each copy
MAX_PAUSE_VOICED_S = 0.05  # the hesitation holds no voice beyond an edge blip
_PAUSE_EDGE_S = 0.03  # voicing is read this far inside the pause edges (floor clearance)

_SENTENCE_END = re.compile(r"[.!?]+[\"'”’)\]]*$")
_ELLIPSIS = re.compile(r"(\.{2,}|…)[\"'”’)\]]*$")
_CLOSING_PUNCT = re.compile(r"[,;:.!?…]+[\"'”’)\]]*$")

# Words people double on purpose, with or without a pause. Written naturally and folded once the
# way a transcript word is. Not a list of every reduplication: a fluent pair is already kept by
# the pause gate, this only covers the ones that are also said with a beat between them.
_KEEP = frozenset(
    fold_case(word)
    for word in (
        # English
        "very really so too much many more most far long big little way never ever always "
        "no yes yeah yep nope okay ok right sure well now wait please thanks thank sorry "
        "bye hey hi hello wow oh ah ha haha hmm go come look listen stop had that is do "
        "knock tick blah yada la na again "
        # Turkish
        "çok en daha hiç asla hep hayır evet yok var tamam peki hadi haydi bak dur gel git "
        "koş aman vah tüh of ay oy yavaş hızlı tek bir sık zaman ara yer kat adım güle ağır "
        "uzun derin hemen öyle böyle şöyle falan lütfen merhaba selam bravo "
        # German
        "sehr ganz ja nein nee doch nie immer viel mehr bitte danke na hallo tschüss so die "
        "der das genau stopp los komm schau"
    ).split()
)


@dataclass(frozen=True, slots=True)
class StutteredRepeat:
    """The first, abandoned copy of a doubled word and the hesitation after it."""

    index: int  # word index of the copy to cut; ``index + 1`` is the kept copy
    start_s: float
    end_s: float
    kept_start_s: float
    kept_end_s: float

    @property
    def span(self) -> tuple[int, int]:
        return (self.index, self.index)

    def to_diagnostic(self) -> dict[str, Any]:
        """Content-safe receipt: times only, never the word."""
        return {
            "cut_word_s": [round(self.start_s, 3), round(self.end_s, 3)],
            "kept_word_s": [round(self.kept_start_s, 3), round(self.kept_end_s, 3)],
            "pause_s": round(self.kept_start_s - self.end_s, 3),
        }


def _ends_sentence(text: str) -> bool:
    text = text.strip()
    return bool(_SENTENCE_END.search(text)) and not _ELLIPSIS.search(text)


def _has_room(text: str, start: float, end: float) -> bool:
    duration = end - start
    return duration > 0.0 and _syllables(text) / duration <= SQUEEZE_MAX_SYLLABLES_PER_S + 1e-9


def find_stuttered_repeats(
    words: Sequence[tuple[str, float, float]],
    silences: Sequence[tuple[float, float]],
    *,
    taken: Sequence[tuple[int, int]] = (),
) -> list[StutteredRepeat]:
    """Doubled words that have the stutter shape in the transcript and the silence spans.

    ``words`` are ``(text, start_s, end_s)`` in order, with the stamps the cut planner will read
    (after the late-word and stretched-word fixes). ``taken`` are inclusive word-index spans
    another retake-kind cut already owns; a pair inside or next to one is left alone.
    """

    count = len(words)
    owned = {i for first, last in taken for i in range(first - 1, last + 2)}
    keys = [word_key(text) for text, _start, _end in words]
    found: list[StutteredRepeat] = []
    for i in range(1, count - 2):
        key = keys[i]
        if not key or key != keys[i + 1]:
            continue
        if keys[i - 1] == key or keys[i + 2] == key:
            continue
        if any(ch.isdigit() for ch in key) or key in _KEEP or is_filler_token(words[i][0]):
            continue
        if i in owned or i + 1 in owned:
            continue
        before, first, kept, after = words[i - 1], words[i], words[i + 1], words[i + 2]
        if _ends_sentence(before[0]) or _ends_sentence(first[0]):
            continue
        if _CLOSING_PUNCT.search(kept[0].strip()):
            continue
        if first[1] - before[2] > MAX_FLOW_GAP_S or after[1] - kept[2] > MAX_FLOW_GAP_S:
            continue
        if kept[1] - first[2] > MAX_PAUSE_S:
            continue
        # One silence span must cover MIN_PAUSE_S of the stamped gap (a gap silencedetect never
        # saw is no hesitation) and reach the kept copy: the cut ends PAD_S before that copy, so
        # it can never leave the confirmed silence.
        if not any(
            min(hi, kept[1]) - max(lo, first[2]) >= MIN_PAUSE_S - 1e-9 and hi >= kept[1] - PAD_S
            for lo, hi in silences
        ):
            continue
        if not (_has_room(first[0], first[1], first[2]) and _has_room(kept[0], kept[1], kept[2])):
            continue
        found.append(
            StutteredRepeat(
                index=i,
                start_s=float(first[1]),
                end_s=float(first[2]),
                kept_start_s=float(kept[1]),
                kept_end_s=float(kept[2]),
            )
        )
    return found


def confirm_stuttered_repeats(
    candidates: Sequence[StutteredRepeat],
    *,
    voicing: Callable[[float, float], float],
) -> list[StutteredRepeat]:
    """The candidates the voicing detector agrees with: a voice in each copy, none between.

    ``voicing(lo_s, hi_s)`` returns the seconds of sustained voicing in that span.
    """

    confirmed: list[StutteredRepeat] = []
    for repeat in candidates:
        if voicing(repeat.start_s, repeat.end_s) < MIN_VOICED_S:
            continue
        if voicing(repeat.kept_start_s, repeat.kept_end_s) < MIN_VOICED_S:
            continue
        if (
            voicing(repeat.end_s + _PAUSE_EDGE_S, repeat.kept_start_s - _PAUSE_EDGE_S)
            >= MAX_PAUSE_VOICED_S
        ):
            continue
        confirmed.append(repeat)
    return confirmed
