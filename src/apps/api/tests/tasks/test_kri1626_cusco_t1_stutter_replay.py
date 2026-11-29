"""KRI-1626, Cusco DJI T1 "Good Take with Tight Pauses" (prod job d988bb99, 2026-11-17): replayed.

In take 2 the creator says "…artık son", hesitates 0.7 s and says "son kısımlarındayız". Clean up
speech cut three pauses and kept both copies; the captions then broke between them
("…artık son" / "son kısımlarındayız şimdi, son").

Real: the cleanup analysis (`analyze_speech_cleanup`: the stretched-pair trim, the repeat rule,
the cut planner, the voice guard, the re-listen), `remap_words` and the phone caption grouping
(`build_plain_cues`). Fixture (`tests/fixtures/kri1626_cusco_t1/stutter.json`): the take's words
as the job stored them, the kit clip's silence spans and voiced runs (the take's PCM is
re-synthesized from them), and an independent voice-band read of the clip. The re-listen hears
the words left in its window (as `test_speech_cleanup_restart_relisten`). No model call, no
media. Failure modes: docs/reviews/kri-1626-stuttered-repeat-failure-modes.md.
"""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

import app.pipeline.speech_cleanup_analysis as analysis
from app.config import settings
from app.pipeline.captions import PHONE_CUE_BUDGET, build_plain_cues
from app.pipeline.silence_cut import remap_words
from app.pipeline.speech_cleanup_analysis import (
    SpeechCleanupAnalysisInput,
    SpeechCleanupAnalysisResult,
    analyze_speech_cleanup,
)
from app.pipeline.speech_voice_guard import quiet_floor_db, voiced_runs
from app.pipeline.transcribe import Word
from app.services.clip_speech import SilenceDetectionResult
from app.text_fold import same_word

pytestmark = pytest.mark.journey("kri-653-silent-take")

FIXTURE = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures" / "kri1626_cusco_t1" / "stutter.json"
    ).read_text(encoding="utf-8")
)
DURATION_S = float(FIXTURE["duration_s"])
WORDS = FIXTURE["words"]
SILENCES = [tuple(span) for span in FIXTURE["silence_spans"]]
VOICED = [tuple(run) for run in FIXTURE["voiced_runs"]]
PROD_REMOVED = [tuple(span) for span in FIXTURE["prod"]["removed"]]
GAPS = FIXTURE["speech_truth"]["voice_band_gaps"]
HESITATION = (4.05, 4.75)  # the voice-band gap between the two copies, 0.7 s
FIRST_SON = (3.825, 4.045)  # voiced run of the abandoned copy
KEPT_SON = (4.785, 4.965)  # voiced run of the kept copy
ARTIK = (3.245, 3.665)  # voiced runs of the word before
SR = 16_000
_HOP_S = 0.01  # speech_voice_guard.HOP_S
SAID = (
    "Evet arkadaşlar, Coricancha'nın artık son, son kısımlarındayız şimdi, son hikayeyle "
    "sizi de buraya bitireceğim. Coricancha sadece bir mimari harika değil, kutsal bir yer "
    "ve İnka'ların dünyaya nasıl baktığını anlatıyor."
)


def _pcm(voiced=None) -> np.ndarray:
    """The take re-synthesized: room noise at the clip's floor, a voiced tone in each voiced run
    at the clip's speech level (as `test_kri1627_cusco_t3_pause_replay._pcm`)."""
    rng = np.random.default_rng(1626)
    n = int(DURATION_S * SR)
    floor_rms = 10 ** (FIXTURE["floor_db"] / 20)
    speech_rms = 10 ** (FIXTURE["speech_db"] / 20)
    out = rng.normal(0.0, floor_rms, n)
    t = np.arange(n) / SR
    tone = sum(np.sin(2 * np.pi * 140.0 * k * t) / k for k in (1, 2, 3, 4))
    tone *= speech_rms / np.sqrt(np.mean(tone**2))
    for lo, hi in VOICED if voiced is None else voiced:
        a, b = int((lo + _HOP_S) * SR), int((hi - _HOP_S) * SR)
        out[a:b] = tone[a:b] + rng.normal(0.0, floor_rms, b - a)
    return out.astype(np.float32)


def _hearing(lose=()):
    """The re-listen hears exactly the words left in its window; ``lose`` texts vanish once the
    cut is applied (whisper no longer hears them)."""

    def heard(_path, start, end, cut, *, transcribe, **_k):
        out = []
        for w in transcribe("take")["words"]:
            mid = (w["start_s"] + w["end_s"]) / 2
            if not start <= mid < end or (cut and cut[0] <= mid < cut[1]):
                continue
            if cut and w["text"] in lose:
                continue
            gap = (cut[1] - cut[0]) if cut and mid >= cut[1] else 0.0
            key = analysis._relisten_key(w["text"])
            if key:
                out.append((key, mid - start - gap))
        return out

    return heard


def _analysis(
    monkeypatch,
    *,
    repeat: bool,
    retakes: bool = True,
    word_fixes: bool = True,
    filler_check: bool = True,
    voiced=None,
    relisten=None,
) -> SpeechCleanupAnalysisResult:
    monkeypatch.setattr(settings, "retake_cut_enabled", retakes)
    monkeypatch.setattr(settings, "speech_cleanup_retakes_enabled", retakes)
    monkeypatch.setattr(settings, "speech_cleanup_repeat_cut_enabled", repeat)
    monkeypatch.setattr(settings, "speech_cleanup_slate_cut_enabled", False)
    monkeypatch.setattr(settings, "speech_cleanup_late_words_enabled", word_fixes)
    monkeypatch.setattr(settings, "speech_cleanup_stretched_words_enabled", word_fixes)
    monkeypatch.setattr(settings, "speech_cleanup_stretched_pairs_enabled", word_fixes)
    samples = _pcm(voiced)
    trimmed: dict[str, list] = {}

    def transcribe(*_a, **_k):
        return {
            "language": "tr",
            "words": trimmed.get("words") or copy.deepcopy(WORDS),
            "low_confidence": False,
        }

    # The re-listen reads the stamps the planner used (after the trims), like a second listen.
    real_relisten = analysis._relistened_plan

    def relistened(plan, words, **kwargs):
        trimmed["words"] = [{"text": w.text, "start_s": w.start_s, "end_s": w.end_s} for w in words]
        return real_relisten(plan, words, **kwargs)

    monkeypatch.setattr(analysis, "_relistened_plan", relistened)
    monkeypatch.setattr(analysis, "_window_words", relisten or _hearing())
    return analyze_speech_cleanup(
        SpeechCleanupAnalysisInput(
            source_fingerprint="d" * 64,
            local_media_path="preflight.wav",
            duration_s=DURATION_S,
            source_window_start_s=0.0,
            source_window_end_s=DURATION_S,
            mixed_gap_mode="apply",
            over_budget_policy="clamp",
            max_removal_frac_required=1.0,
            filler_check=filler_check,
        ),
        transcribe_fn=transcribe,
        silence_detect_fn=lambda *_a, **_k: SilenceDetectionResult(spans=SILENCES, status="ok"),
        retake_detect_fn=(lambda _words, _language: []) if retakes else None,
        pcm_loader=lambda _path: samples,
    )


def _removed(result: SpeechCleanupAnalysisResult) -> list[tuple[float, float, str]]:
    return [(round(r.start_s, 3), round(r.end_s, 3), r.reason) for r in result.cut_plan.removed]


def _overlap(lo: float, hi: float, removed) -> float:
    return sum(max(0.0, min(hi, b) - max(lo, a)) for a, b, *_ in removed)


def _kept_words(result: SpeechCleanupAnalysisResult) -> list[Word]:
    words = [
        Word(text=w.text, start_s=w.start_s, end_s=w.end_s, confidence=1.0)
        for w in result.timed_words
    ]
    return [
        Word(text=w["text"], start_s=w["start_s"], end_s=w["end_s"], confidence=1.0)
        for w in remap_words(words, result.cut_plan.to_cut_plan())
    ]


def _said(result: SpeechCleanupAnalysisResult) -> str:
    return " ".join(w.text for w in _kept_words(result))


def _captions(result: SpeechCleanupAnalysisResult) -> list[str]:
    cues = build_plain_cues(_kept_words(result), attach_words=True, budget=PHONE_CUE_BUDGET)
    return [cue["text"] for cue in cues]


def _splits_a_doubled_word(captions: list[str]) -> bool:
    return any(
        same_word(before.split()[-1], after.split()[0])
        for before, after in zip(captions, captions[1:], strict=False)
    )


# ------------------------------------------------------------------ [o] the oracle


def test_o_the_word_is_said_twice_with_a_silent_hesitation_between():
    """The independent voice-band read has a 0.7 s non-speech gap between two short voiced
    bursts; whisper-1 stamped the second copy's head back over it."""
    assert [g for g in GAPS if g[0] == HESITATION[0]] == [[4.05, 4.75, 0.7]]
    first, kept = WORDS[4], WORDS[5]
    assert (first["text"], kept["text"]) == ("son,", "son")
    assert first["start_s"] < FIRST_SON[0] < FIRST_SON[1] < first["end_s"] == kept["start_s"]
    assert kept["start_s"] < KEPT_SON[0] < KEPT_SON[1] < kept["end_s"]
    assert FIRST_SON in VOICED and KEPT_SON in VOICED
    assert sum(max(0.0, min(4.75, b) - max(4.10, a)) for a, b in VOICED) == 0.0


def test_o_the_resynthesized_take_is_voiced_where_the_clip_is():
    samples = _pcm()
    heard = voiced_runs(samples, 0.0, DURATION_S, floor_db=quiet_floor_db(samples))

    def total(runs, lo, hi):
        return sum(max(0.0, min(hi, b) - max(lo, a)) for a, b in runs)

    for lo, hi in ((3.2, 4.1), HESITATION, (4.7, 5.6)):
        assert total(heard, lo, hi) == pytest.approx(total(VOICED, lo, hi), abs=0.03)
    assert total(heard, 0.0, DURATION_S) == pytest.approx(total(VOICED, 0.0, DURATION_S), rel=0.03)


# ------------------------------------------------------------------ the controls


def test_control_prod_kept_both_copies_and_the_hesitation(monkeypatch):
    """With the later word fixes off the analysis reproduces prod's three cuts for this take
    exactly: nothing touches the stutter, and the caption grouping breaks between the copies."""
    result = _analysis(monkeypatch, repeat=False, word_fixes=False)
    assert [(a, b) for a, b, _ in _removed(result)] == [
        pytest.approx(span, abs=0.005) for span in PROD_REMOVED
    ]
    assert _said(result) == SAID


def test_control_switch_off_is_todays_main(monkeypatch):
    """Today the stretched-pair trim exposes the hesitation and rule 3 tightens it, so the two
    copies play back to back. The repeat rule off changes nothing about that."""
    result = _analysis(monkeypatch, repeat=False)
    removed = _removed(result)
    assert [reason for *_span, reason in removed] == ["silence"] * 4
    assert removed[0][:2] == pytest.approx((4.255, 4.667), abs=0.005)
    assert _said(result) == SAID
    assert "repeats" not in result.diagnostics


@pytest.mark.parametrize(
    "off",
    [{"retakes": False}, {"filler_check": False}],
    ids=["retakes off", "no re-listen"],
)
def test_control_the_cut_needs_the_consent_fence_and_the_relisten(monkeypatch, off):
    switched_off = _analysis(monkeypatch, repeat=True, **off)
    baseline = _analysis(monkeypatch, repeat=False, **off)
    assert _removed(switched_off) == _removed(baseline)
    assert switched_off.diagnostics == baseline.diagnostics
    assert _said(switched_off) == SAID


# ------------------------------------------------------------------ the fix (part 1)


def test_the_first_copy_and_the_hesitation_are_cut_like_a_restart(monkeypatch):
    result = _analysis(monkeypatch, repeat=True)
    removed = _removed(result)
    [(start, end, reason)] = [r for r in removed if r[0] < 5.0]
    assert reason == "retake"
    # From the first copy's stamp to PAD_S before the kept copy, inside the confirmed silence.
    assert (start, end) == pytest.approx((3.76, 4.672), abs=0.005)
    assert _overlap(*FIRST_SON, removed) == pytest.approx(FIRST_SON[1] - FIRST_SON[0])
    assert _overlap(HESITATION[0], end, removed) == pytest.approx(end - HESITATION[0])
    # Every other cut is exactly today's.
    main = _removed(_analysis(monkeypatch, repeat=False))
    assert removed[1:] == main[1:]
    assert result.diagnostics["repeats"] == [
        {"cut_word_s": [3.76, 4.13], "kept_word_s": [4.792, 4.98], "pause_s": 0.662}
    ]
    assert result.diagnostics["filler_check"]["relisten"] == {
        "checked": 1,
        "dropped": [],
        "unchecked": 0,
    }
    # Counted with the restarts: no new reason reaches the phone.
    assert result.public_receipt.category_counts.retakes == 1
    assert {finding.reason for finding in result.findings} == {"retake", "silence"}


def test_no_cut_touches_a_voice_other_than_the_abandoned_copy(monkeypatch):
    removed = _removed(_analysis(monkeypatch, repeat=True))
    for lo, hi in VOICED:
        if (lo, hi) == FIRST_SON:
            continue
        assert _overlap(lo, hi, removed) == pytest.approx(0.0, abs=1e-6), (lo, hi)
    # The kept copy keeps its head and the word before keeps its tail.
    assert _overlap(KEPT_SON[0] - 0.1, KEPT_SON[1], removed) == 0.0
    assert _overlap(ARTIK[0], ARTIK[1], removed) == 0.0


def test_the_word_is_heard_and_captioned_once(monkeypatch):
    result = _analysis(monkeypatch, repeat=True)
    assert _said(result) == SAID.replace("son, son kısımlarındayız", "son kısımlarındayız")
    captions = _captions(result)
    assert " ".join(captions) == _said(result)
    assert not _splits_a_doubled_word(captions)
    # The kept copy flows on from "artık" (0.12 s of the hesitation is left as the join).
    kept = _kept_words(result)
    artik = next(i for i, w in enumerate(kept) if w.text == "artık")
    assert kept[artik + 1].text == "son"
    assert kept[artik + 1].start_s - kept[artik].end_s == pytest.approx(0.12, abs=0.01)
    # No stored word moved besides the trim today's main already makes.
    main = _analysis(monkeypatch, repeat=False)
    assert result.timed_words == main.timed_words


# ------------------------------------------------------------------ failure modes


@pytest.mark.parametrize(
    ("lose", "lost"),
    [(("son",), ["son"]), (("artık",), ["artık"])],
    ids=["the kept copy is not heard", "the word before is not heard"],
)
def test_10_a_cut_the_relisten_does_not_hear_clean_is_refused(monkeypatch, lose, lost):
    """whisper wrote the word twice but it was said once (or the cut clipped a neighbour): the
    abandoned copy comes back; the hesitation is still tightened, as on main."""
    result = _analysis(monkeypatch, repeat=True, relisten=_hearing(lose=lose))
    main = _removed(_analysis(monkeypatch, repeat=False))
    removed = _removed(result)
    assert [reason for *_span, reason in removed] == ["silence"] * 4
    assert removed[0][:2] == pytest.approx(main[0][:2], abs=0.01)
    assert removed[1:] == main[1:]
    assert _overlap(*FIRST_SON, removed) == 0.0
    assert _said(result) == SAID
    [dropped] = result.diagnostics["filler_check"]["relisten"]["dropped"]
    assert dropped["lost"] == lost
    assert "repeats" not in result.diagnostics  # an entry there is a cut that happened
    assert result.public_receipt.category_counts.retakes == 0
    assert not _splits_a_doubled_word(_captions(result))  # part 2 still holds


def test_10_a_cut_that_cannot_be_relistened_is_refused(monkeypatch):
    def broken(*_a, **_k):
        raise subprocess.SubprocessError("ffmpeg")

    result = _analysis(monkeypatch, repeat=True, relisten=broken)
    removed = _removed(result)
    assert [reason for *_span, reason in removed] == ["silence"] * 4
    assert _overlap(*FIRST_SON, removed) == 0.0
    assert _said(result) == SAID
    assert "repeats" not in result.diagnostics
    assert result.diagnostics["filler_check"]["relisten"]["dropped"] == [
        {
            "start_s": pytest.approx(3.76),
            "end_s": pytest.approx(4.672, abs=0.005),
            "unverified": True,
        }
    ]


def test_11_a_voice_in_the_hesitation_keeps_both_copies(monkeypatch):
    """Quiet speech where the pause should be: neither the trim nor the repeat rule acts."""
    result = _analysis(monkeypatch, repeat=True, voiced=[*VOICED, (4.30, 4.55)])
    assert all(reason == "silence" for *_span, reason in _removed(result))
    assert _overlap(3.76, 4.98, _removed(result)) == 0.0
    assert _said(result) == SAID
    assert "repeats" not in result.diagnostics


def test_10_a_copy_without_a_voice_is_not_a_said_word(monkeypatch):
    """Only one stamp holds a voice: the transcript doubled a word said once. Nothing is cut
    out of either stamp."""
    for missing in (FIRST_SON, KEPT_SON):
        voiced = [run for run in VOICED if run != missing]
        result = _analysis(monkeypatch, repeat=True, voiced=voiced)
        assert "repeats" not in result.diagnostics
        assert all(reason == "silence" for *_span, reason in _removed(result))
        assert _said(result) == SAID


# ------------------------------------------------------------------ the fix (part 2)


def test_when_the_repeat_stays_the_caption_never_breaks_between_the_copies(monkeypatch):
    """Cleanup off, the switch off or the cut refused: both copies are in the audio, so both are
    captioned (the word guard is right) and they sit in one caption."""
    uncut = [
        Word(text=w["text"], start_s=w["start_s"], end_s=w["end_s"], confidence=1.0) for w in WORDS
    ]
    for captions in (
        [c["text"] for c in build_plain_cues(uncut, attach_words=True, budget=PHONE_CUE_BUDGET)],
        _captions(_analysis(monkeypatch, repeat=False, word_fixes=False)),  # prod's cut
        _captions(_analysis(monkeypatch, repeat=False)),  # today's cut
    ):
        assert " ".join(captions) == SAID
        assert not _splits_a_doubled_word(captions)
        assert "son, son kısımlarındayız şimdi, son" in captions
        assert "Coricancha'nın artık" in captions
        for text in captions:
            assert len(text) <= PHONE_CUE_BUDGET.max_chars


# ------------------------------------------------------------------ the re-listen itself


def _plan_and_words(kept_end_s: float = 4.98, filler: bool = False):
    """The planner's cut for the stutter, hand-built: the retake cut (optionally merged with a
    filler cut right before it) and the words it was planned from."""
    from app.pipeline.silence_cut import CutPlan, Removal
    from app.pipeline.speech_cleanup_analysis import SpeechCleanupTimedWord

    rows = [
        ("Coricancha'nın", 1.46, 3.00),
        ("um" if filler else "işte", 3.00, 3.40),
        ("artık", 3.40, 3.76),
        ("son,", 3.76, 4.13),
        ("son", 4.792, kept_end_s),
        ("kısımlarındayız", kept_end_s, kept_end_s + 0.62),
    ]
    words = tuple(SpeechCleanupTimedWord(text=t, start_s=a, end_s=b) for t, a, b in rows)
    start = 2.88 if filler else 3.76
    removed = [Removal(start_s=start, end_s=4.672, reason="filler_lexical" if filler else "retake")]
    plan = CutPlan(
        keep_segments=[(0.0, start), (4.672, 10.0)],
        removed=removed,
        time_saved_s=4.672 - start,
    )
    return plan, words


def _relisten(monkeypatch, plan, words, heard):
    monkeypatch.setattr(analysis, "_window_words", lambda *_a, **_k: heard)
    return analysis._relistened_plan(
        plan,
        words,
        audio_path="take.wav",
        duration_s=10.0,
        language="tr",
        transcribe=lambda *_a, **_k: None,
        retake_spans=((3, 3),),
        must_verify=((3, 3),),
    )


def test_10_a_long_kept_copy_is_still_judged(monkeypatch):
    """A kept copy whose middle lies more than RELISTEN_JUDGE_S past the cut was never judged:
    the cut passed although the re-listen did not hear the word at all."""
    plan, words = _plan_and_words(kept_end_s=6.0)
    unheard = [("coricanchanın", 0.3), ("işte", 0.9), ("artık", 1.3), ("kısımlarındayız", 3.2)]
    refused, report = _relisten(monkeypatch, plan, words, unheard)
    assert report["dropped"][0]["lost"] == ["son"]
    assert all(r.reason == "silence" for r in refused.removed)
    heard = [*unheard[:3], ("son", 2.1), unheard[3]]
    kept, report = _relisten(monkeypatch, plan, words, heard)
    assert report["dropped"] == [] and kept.removed == plan.removed


def test_10_a_refused_cut_gives_back_everything_but_the_hesitation(monkeypatch):
    """The repeat cut merged with the filler cut before it and the re-listen lost a word: which
    part lost it is unknown, so only the voiceless hesitation between the copies stays cut."""
    plan, words = _plan_and_words(filler=True)
    lost_artik = [("coricanchanın", 0.3), ("son", 1.6), ("kısımlarındayız", 2.0)]
    refused, report = _relisten(monkeypatch, plan, words, lost_artik)
    assert report["dropped"][0]["lost"] == ["artık"]
    [left] = refused.removed
    assert left.reason == "silence"
    assert (left.start_s, left.end_s) == pytest.approx((4.13 + 0.125, 4.792 - 0.125))
    assert refused.keep_segments == [
        (0.0, pytest.approx(4.255)),
        (pytest.approx(4.667), 10.0),
    ]
