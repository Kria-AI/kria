"""KRI-1626: which doubled words are a stutter, and which are never cut.

The pair under test is Cusco DJI T1's "…artık son, … son kısımlarındayız" (prod job d988bb99,
2026-11-17) with the stamps the cut planner reads after the stretched-pair trim. Each `rN` breaks
ONE condition of that pair, or replays a doubled word from the repo's recorded transcripts, and
is named after its failure mode in docs/reviews/kri-1626-stuttered-repeat-failure-modes.md
(written before the code).
"""

from __future__ import annotations

import pytest

from app.pipeline.speech_repeat import (
    MAX_PAUSE_S,
    MIN_PAUSE_S,
    confirm_stuttered_repeats,
    find_stuttered_repeats,
)

pytestmark = pytest.mark.journey("kri-653-silent-take")

# (text, start_s, end_s): take 2 of T1 around the stutter, after the stretched-pair trim.
T1 = [
    ("Coricancha'nın", 1.46, 3.40),
    ("artık", 3.40, 3.76),
    ("son,", 3.76, 4.13),
    ("son", 4.792, 4.98),
    ("kısımlarındayız", 4.98, 5.60),
    ("şimdi,", 5.60, 5.76),
]
SILENCES = [(2.071, 3.255), (4.13, 4.792), (6.565, 7.074)]
VOICED = [(3.245, 3.505), (3.605, 3.665), (3.825, 4.045), (4.785, 4.965), (5.135, 5.535)]


def _voicing(runs=VOICED):
    return lambda lo, hi: sum(max(0.0, min(hi, b) - max(lo, a)) for a, b in runs)


def _found(words=T1, silences=SILENCES, runs=VOICED, **kwargs):
    candidates = find_stuttered_repeats(words, silences, **kwargs)
    return confirm_stuttered_repeats(candidates, voicing=_voicing(runs))


def _swap(index: int, word: tuple[str, float, float], words=T1):
    return [*words[:index], word, *words[index + 1 :]]


def _pair(text: str, *, first_suffix: str = ",", gap_s: float = 0.66):
    """T1's geometry with another word doubled (the copies ``gap_s`` apart, silence between)."""
    kept_start = 4.13 + gap_s
    words = [
        ("Coricancha'nın", 1.46, 3.40),
        ("artık", 3.40, 3.76),
        (text + first_suffix, 3.76, 4.13),
        (text, kept_start, kept_start + 0.2),
        ("kısımlarındayız", kept_start + 0.2, kept_start + 0.8),
        ("şimdi,", kept_start + 0.8, kept_start + 1.0),
    ]
    runs = [(3.245, 3.505), (3.825, 4.045), (kept_start, kept_start + 0.18)]
    return words, [(4.13, kept_start)], runs


def test_the_t1_stutter_is_found_and_the_first_copy_is_the_one_to_cut():
    [repeat] = _found()
    assert repeat.span == (2, 2)
    assert (repeat.start_s, repeat.end_s) == (3.76, 4.13)
    assert (repeat.kept_start_s, repeat.kept_end_s) == (4.792, 4.98)
    assert repeat.to_diagnostic() == {
        "cut_word_s": [3.76, 4.13],
        "kept_word_s": [4.792, 4.98],
        "pause_s": 0.662,
    }
    assert "son" not in str(repeat.to_diagnostic())  # times only, never the word


@pytest.mark.parametrize("text", ["son", "Son", "SON", "son,", "son…", "son..."])
def test_case_and_punctuation_on_the_first_copy_do_not_hide_the_stutter(text):
    assert len(_found(_swap(2, (text, 3.76, 4.13)))) == 1


@pytest.mark.parametrize(
    "text",
    ["yavaş", "güzel", "very", "had", "that", "bye", "Bora", "leche", "son"],
)
def test_r1_a_fluent_doubled_word_is_kept(text):
    """Reduplication, emphasis and names are said without a hesitation: no gap, no cut."""
    for gap_s in (0.0, 0.08, 0.2, MIN_PAUSE_S - 0.01):
        words, silences, runs = _pair(text, gap_s=gap_s)
        assert _found(words, silences, runs) == []


@pytest.mark.parametrize(
    "text",
    ["çok", "very", "really", "never", "no", "hayır", "evet", "tamam", "sehr", "nein", "yavaş"],
)
def test_r2_words_doubled_on_purpose_are_kept_even_with_a_pause(text):
    words, silences, runs = _pair(text)
    assert _found(words, silences, runs) == []
    assert len(_found(*_pair("mavi"))) == 1  # the same shape with an ordinary word is found


def test_r3_an_answer_and_its_echo_are_two_utterances():
    """Recorded takes: "…name again, sorry? Maximo. Maximo. He declares" (0.66 s gap) and
    "What's your name? Lucas. Lucas, yeah." The first copy opens or ends a sentence."""
    maximo = [
        ("again,", 9.0, 9.3),
        ("sorry?", 9.3, 9.7),
        ("Maximo.", 9.9, 10.1),
        ("Maximo.", 10.76, 11.3),
        ("He", 11.4, 11.5),
        ("declares", 11.5, 12.0),
    ]
    assert _found(maximo, [(10.1, 10.76)], [(9.9, 10.1), (10.8, 11.3)]) == []
    # The first copy mid-sentence but ending it ("…adına Loy Tree diyebiliriz. Diyebiliriz.").
    assert _found(_swap(2, ("son.", 3.76, 4.13))) == []
    assert _found(_swap(2, ("son?", 3.76, 4.13))) == []
    # The word before ends a sentence: the first copy opens a new one.
    assert _found(_swap(1, ("artık.", 3.40, 3.76))) == []


def test_r4_a_repeat_that_opens_the_take_or_follows_a_pause_is_not_judged():
    assert _found(T1[2:]) == []  # the first copy is the take's first word
    late = _swap(1, ("artık", 3.0, 3.36))  # 0.4 s between the word before and the first copy
    assert _found(late) == []


def test_r5_the_kept_copy_must_carry_straight_on():
    assert _found(_swap(3, ("son,", 4.792, 4.98))) == []
    assert _found(_swap(3, ("son.", 4.792, 4.98))) == []
    paused = _swap(4, ("kısımlarındayız", 5.40, 6.0))  # 0.42 s after the kept copy
    assert _found(paused) == []
    assert _found(T1[:4]) == []  # nothing after the kept copy


@pytest.mark.parametrize("text", ["1810", "20", "3'ü", "4K"])
def test_r6_numbers_are_never_a_stutter(text):
    words, silences, runs = _pair(text)
    assert _found(words, silences, runs) == []


def test_r7_three_copies_are_a_rhythm():
    before = _swap(1, ("son", 3.40, 3.76))
    after = _swap(4, ("son", 4.98, 5.60))
    assert _found(before) == []
    assert _found(after) == []


def test_r8_a_fluent_list_that_reuses_a_word_is_kept():
    """Recorded take: "…cheese, dulce de leche, leche condensada, and whipped" (0.08 s gap)."""
    words = [
        ("dulce", 20.0, 20.3),
        ("de", 20.3, 20.4),
        ("leche,", 20.4, 21.14),
        ("leche", 21.22, 21.85),
        ("condensada,", 21.85, 22.6),
        ("and", 22.7, 22.9),
    ]
    assert _found(words, [(19.0, 19.9)], [(20.4, 21.1), (21.25, 21.8)]) == []


@pytest.mark.parametrize("text", ["um", "uh", "ııı", "eee"])
def test_r9_fillers_belong_to_rule_1(text):
    words, silences, runs = _pair(text)
    assert _found(words, silences, runs) == []


def test_r10_each_copy_needs_a_voice_of_its_own():
    """whisper wrote the word twice but only one stamp holds a voice: said once."""
    assert _found(runs=[run for run in VOICED if run != (3.825, 4.045)]) == []
    assert _found(runs=[run for run in VOICED if run != (4.785, 4.965)]) == []
    assert len(find_stuttered_repeats(T1, SILENCES)) == 1  # the transcript alone would cut it


def test_r11_a_voice_in_the_hesitation_refuses_the_pair():
    assert _found(runs=[*VOICED, (4.30, 4.50)]) == []
    assert len(_found(runs=[*VOICED, (4.14, 4.17)])) == 1  # an edge blip is not a voice


def test_r12_the_pause_has_a_floor_a_ceiling_and_needs_the_silence_spans():
    words, silences, runs = _pair("son", gap_s=MAX_PAUSE_S + 0.1)
    assert _found(words, silences, runs) == []
    words, silences, runs = _pair("son", gap_s=MAX_PAUSE_S - 0.1)
    assert len(_found(words, silences, runs)) == 1
    assert _found(silences=[]) == []  # a stamped gap silencedetect never saw
    assert _found(silences=[(4.13, 4.40)]) == []  # under MIN_PAUSE_S of confirmed silence
    assert _found(silences=[(4.13, 4.35), (4.45, 4.792)]) == []  # sound in the middle


def test_r13_the_silence_must_reach_the_kept_copy():
    """The cut ends PAD_S before the kept copy; it may not leave the confirmed silence."""
    assert _found(silences=[(4.13, 4.60)]) == []  # 0.19 s of unconfirmed sound before it
    assert len(_found(silences=[(4.13, 4.70)])) == 1  # within PAD_S: the cut ends in silence
    stretched = _swap(3, ("son", 4.18, 4.98))  # the head still stretched over the pause
    assert _found(_swap(2, ("son,", 3.76, 4.18), stretched)) == []


def test_r15_a_pair_the_retake_agent_already_owns_is_left_alone():
    assert _found(taken=[(2, 2)]) == []
    assert _found(taken=[(0, 1)]) == []  # a retake span ending right before the pair
    assert _found(taken=[(4, 5)]) == []  # or starting right after it
    assert len(_found(taken=[(5, 5)])) == 1


def test_r16_a_zero_length_or_squeezed_stamp_is_not_a_word():
    """Cusco T2: "hani form, form çok önemli" with the first copy stamped 0 s long. Judged on
    the transcript alone: the voicing check is a second gate, not the only one."""

    def shaped(words):
        return find_stuttered_repeats(words, SILENCES)

    assert shaped(_swap(2, ("son,", 3.76, 3.76))) == []
    assert shaped(_swap(3, ("son", 4.792, 4.792))) == []
    # Six syllables in 0.19 s is whisper's guess, not a said word: either copy refuses the pair.
    long_pair = _swap(4, ("şimdi", 5.40, 5.60), _swap(3, ("kısımlarındayız", 4.792, 5.40)))
    long_pair = _swap(
        1, ("artık", 3.14, 3.50), _swap(2, ("kısımlarındayız,", 3.50, 4.13), long_pair)
    )
    assert len(shaped(long_pair)) == 1
    assert (
        shaped(
            _swap(2, ("kısımlarındayız,", 3.94, 4.13), _swap(1, ("artık", 3.40, 3.94), long_pair))
        )
        == []
    )
    assert (
        shaped(
            _swap(3, ("kısımlarındayız", 4.792, 4.98), _swap(4, ("şimdi", 4.98, 5.60), long_pair))
        )
        == []
    )


def test_different_words_are_never_a_pair():
    assert _found(_swap(2, ("şu,", 3.76, 4.13), _swap(3, ("su", 4.792, 4.98)))) == []
    assert _found(_swap(2, ("sonra,", 3.76, 4.13))) == []
    assert _found(_swap(2, ("...", 3.76, 4.13), _swap(3, ("…", 4.792, 4.98)))) == []
