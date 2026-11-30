"""KRI-1626: a caption never ends on one copy of a doubled word and starts on the other.

Cusco DJI T1 (prod job d988bb99, 2026-11-17): "…artık son, son kısımlarındayız şimdi, son
hikayeyle…" was captioned `…Coricancha'nın artık son` / `son kısımlarındayız şimdi, son`.
whisper writes a stutter with a comma and the speaker pauses there, so the sentence splitter
found its cheapest break exactly between the two copies. `cN` are the failure modes in
docs/reviews/kri-1626-stuttered-repeat-failure-modes.md (written before the code).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.pipeline import captions as captions_module
from app.pipeline.captions import (
    PHONE_CUE_BUDGET,
    CueBudget,
    build_plain_cues,
    split_cues_by_budget,
)
from app.pipeline.phone_captions import _split_cue_in_time
from app.pipeline.transcribe import Word
from app.text_fold import same_word

pytestmark = pytest.mark.journey("kri-632-phone-captions")

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
T1 = json.loads((FIXTURES / "kri1626_cusco_t1" / "stutter.json").read_text(encoding="utf-8"))


def _words(rows) -> list[Word]:
    return [
        Word(text=w["text"], start_s=w["start_s"], end_s=w["end_s"], confidence=1.0) for w in rows
    ]


def _timed(text: str, step_s: float = 0.3) -> list[Word]:
    return [
        Word(text=token, start_s=i * step_s, end_s=(i + 1) * step_s, confidence=1.0)
        for i, token in enumerate(text.split())
    ]


def _texts(words: list[Word], budget: CueBudget = PHONE_CUE_BUDGET) -> list[str]:
    return [c["text"] for c in build_plain_cues(words, attach_words=True, budget=budget)]


def _breaks_a_pair(texts: list[str]) -> bool:
    return any(
        same_word(a.split()[-1], b.split()[0]) for a, b in zip(texts, texts[1:], strict=False)
    )


def test_the_t1_sentence_keeps_both_copies_in_one_caption():
    texts = _texts(_words(T1["words"]))
    assert texts[:4] == [
        "Evet arkadaşlar,",
        "Coricancha'nın artık",
        "son, son kısımlarındayız şimdi, son",
        "hikayeyle sizi de buraya bitireceğim.",
    ]
    assert not _breaks_a_pair(texts)


def test_without_the_rule_the_split_is_the_one_the_job_showed(monkeypatch):
    """The control: the splitter's own costs put the break between the copies (the job's
    captions 3 and 4), so the test above fails without the rule."""
    monkeypatch.setattr(captions_module, "same_word", lambda _a, _b: False)
    texts = _texts(_words(T1["words"]))
    assert "Coricancha'nın artık son," in texts
    assert T1["prod"]["caption_cues"][1] == "son kısımlarındayız şimdi, son"
    assert T1["prod"]["caption_cues"][1] in texts
    assert _breaks_a_pair(texts)


def test_c1_a_pair_that_cannot_share_a_caption_still_splits():
    """Two identical words too long for one caption: the rule gives way, nothing is dropped."""
    budget = CueBudget(max_words=8, max_chars=20, max_s=30.0)
    words = _timed("bakın kısımlarındayız kısımlarındayız dedim size")
    texts = _texts(words, budget)
    assert " ".join(texts) == "bakın kısımlarındayız kısımlarındayız dedim size"
    assert _breaks_a_pair(texts)
    for text in texts:
        assert len(text) <= budget.max_chars or len(text.split()) == 1


def test_c2_keeping_the_pair_together_may_cost_one_more_caption_never_a_word():
    # Three captions either way for T1; a sentence where the pair forces a fourth still
    # shows every word once, in order.
    budget = CueBudget(max_words=4, max_chars=22, max_s=30.0)
    said = "şimdi buradan sonra artık son, son kısım geliyor bakın ona"
    texts = _texts(_timed(said), budget)
    assert " ".join(texts) == said
    assert not _breaks_a_pair(texts)
    for text in texts:
        assert len(text.split()) <= budget.max_words and len(text) <= budget.max_chars


def test_c3_a_sentence_end_between_the_copies_is_still_a_boundary():
    texts = _texts(_timed("Bu artık son. Son hikayeyle burayı bitireceğim."))
    assert texts == ["Bu artık son.", "Son hikayeyle burayı bitireceğim."]


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("son,", "son", True),
        ("Son", "son.", True),
        ("SON", "son", True),
        ("IŞIK", "ışık", True),
        ("şu", "su", False),
        ("son", "sonra", False),
        ("...", "…", False),
        ("", "", False),
    ],
)
def test_c4_words_are_compared_folded_with_punctuation_dropped(first, second, same):
    assert same_word(first, second) is same


def test_c5_a_sentence_without_a_doubled_word_splits_exactly_as_before(monkeypatch):
    fixture = json.loads((FIXTURES / "kri632_t1_talking_words.json").read_text(encoding="utf-8"))
    with_rule = build_plain_cues(_words(fixture), attach_words=True, budget=PHONE_CUE_BUDGET)
    monkeypatch.setattr(captions_module, "same_word", lambda _a, _b: False)
    assert with_rule == build_plain_cues(
        _words(fixture), attach_words=True, budget=PHONE_CUE_BUDGET
    )


def test_c6_the_in_time_split_never_falls_between_the_copies():
    """`_split_cue_in_time` halves a caption that will not fit the frame; its cheapest cut is at
    the comma and the pause, which is the pair."""
    tokens = "Coricancha'nın artık son, son kısımlarındayız şimdi".split()
    times = [(0.0, 1.9), (1.9, 2.3), (2.3, 2.67), (3.33, 3.52), (3.52, 4.14), (4.14, 4.3)]
    cue = {
        "text": " ".join(tokens),
        "start_s": 0.0,
        "end_s": 4.3,
        "words": [
            {"text": token, "start_s": a, "end_s": b}
            for token, (a, b) in zip(tokens, times, strict=True)
        ],
    }
    first, second = _split_cue_in_time(cue)
    assert not same_word(first["text"].split()[-1], second["text"].split()[0])
    assert f"{first['text']} {second['text']}" == cue["text"]
    assert first["words"] + second["words"] == cue["words"]
    # Only pairs everywhere: the rule gives way and the cue still splits.
    doubled = {**cue, "text": "son son son son", "words": cue["words"][:4]}
    assert _split_cue_in_time(doubled) is not None


def test_the_resplit_of_a_finished_sentence_keeps_the_pair_together():
    """`split_cues_by_budget` (phone narrated) cuts corrected sentences with the same splitter."""
    words = _words(T1["words"][:14])
    cue = {
        "text": " ".join(w.text for w in words),
        "start_s": words[0].start_s,
        "end_s": words[-1].end_s,
        "words": [{"text": w.text, "start_s": w.start_s, "end_s": w.end_s} for w in words],
    }
    texts = [c["text"] for c in split_cues_by_budget([cue], PHONE_CUE_BUDGET)]
    assert " ".join(texts) == cue["text"]
    assert not _breaks_a_pair(texts)


def test_a_punctuation_token_of_its_own_between_the_copies_does_not_hide_them():
    """whisper sometimes emits the comma as its own token ("son" "," "son"); it is shown glued
    to the word before it, so the pair is still a pair."""
    rows = []
    for w in T1["words"]:
        if w["text"] == "son,":
            rows.append({**w, "text": "son"})
            rows.append({"text": ",", "start_s": w["end_s"], "end_s": w["end_s"]})
        else:
            rows.append(w)
    texts = _texts(_words(rows))
    assert "son, son kısımlarındayız şimdi, son" in texts
    assert not _breaks_a_pair(texts)
