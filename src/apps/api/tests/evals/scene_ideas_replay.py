"""Replay eval for the scene idea proposer (KRI-1708): real transcripts, replayed model answers.

The ten transcripts are the repo's real Talking-take word lists (``fixtures/scene_idea_talks.json``
names each source file and path; the words are read from there, never copied). The model answers
are HAND-AUTHORED (nothing here calls a model), so this proves the checks around the model, not
what a live model would answer. Each answer goes through the real agent (prompt render, JSON
parse) and the real service; ``CONTROLS`` then replay a bad answer for each row of the failure list
in ``docs/pipelines/scene-ideas.md`` on the same real words.

Refresh the committed report with
``SCENE_IDEAS_REPORT=../../../docs/reviews/kri-1708/report.json pytest
tests/evals/test_scene_proposer_evals.py::test_report_passes`` from ``src/apps/api``.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.agents.scene_proposer import SceneProposerAgent, SceneProposerInput
from app.pipeline.phone_talking_cutaways import HOOK_FREE_S, TAIL_FREE_S
from app.pipeline.phone_talking_insert_topics import split_sentences
from app.services.scene_ideas import (
    MAX_IDEAS,
    MAX_SCENE_S,
    MIN_SCENE_S,
    SceneIdeas,
    propose_scene_ideas,
)
from app.text_fold import word_key

from .runners.eval_runner import CassetteModelClient, build_eval_run_context

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TALKS_PATH = FIXTURES / "scene_idea_talks.json"
_EPS = 1e-3


def load_talks() -> list[dict[str, Any]]:
    return json.loads(TALKS_PATH.read_text())["talks"]


def load_words(source: dict[str, Any]) -> list[dict[str, Any]]:
    """The word list at ``source`` in an existing fixture, as ``text``/``start_s``/``end_s``."""
    node: Any = json.loads((FIXTURES / source["file"]).read_text())
    for step in source["pointer"]:
        node = node[step]
    return [
        {"text": w[0], "start_s": w[1], "end_s": w[2]}
        if isinstance(w, list)
        else {"text": w["text"], "start_s": w["start_s"], "end_s": w["end_s"]}
        for w in node
    ]


def load_real_clips() -> list[dict[str, Any]]:
    """Seven clip records from a real prod thread (KRI-1028 Plaza de Mayo), analysis as stored."""
    data = json.loads((FIXTURES / "kri1028_plaza_m1_recoleta.json").read_text())
    return [
        {"media_id": c["media_id"], "kind": c["kind"], "analysis": c["analysis"]}
        for c in data["clips"]
    ]


def load_real_brief() -> tuple[Any, str]:
    """The brief and request of the real KRI-1176 Green 3 thread (the Curvan take)."""
    from app.kria.brief import BriefRequirement, CreativeBrief

    data = json.loads((FIXTURES / "kri1176_green3_restart.json").read_text())
    brief = CreativeBrief(version=1, requirements=[BriefRequirement(**data["brief_r2_turn1"])])
    return brief, data["request"]


def replay_runner(answer: dict[str, Any], label: str):
    """The real agent over a cassette: it renders the real prompt and parses the answer."""
    agent = SceneProposerAgent(CassetteModelClient(json.dumps(answer, ensure_ascii=False)))
    ctx = build_eval_run_context(label, is_live=False)
    return lambda scene_input: agent.run(scene_input, ctx=ctx)


def no_model(scene_input: SceneProposerInput):
    raise AssertionError("the model must not be called for this transcript")


def run_talk(talk: dict[str, Any]) -> tuple[SceneIdeas, list[dict[str, Any]]]:
    words = load_words(talk["source"])
    result = propose_scene_ideas(
        words,
        take_s=talk["take_s"],
        language=talk["language"],
        run_agent=replay_runner(talk["answer"], talk["id"]),
    )
    return result, words


def check_independently(
    result: SceneIdeas,
    words: list[dict[str, Any]],
    take_s: float,
    occupied: list[tuple[float, float]] = (),
) -> list[str]:
    """Properties of the result re-derived from the raw words, not from the service's own index
    math: every quote is what was said between its two times, inside its own sentence, and the
    scene keeps the speaker on screen and clear of cards and of the other ideas."""
    failures: list[str] = []
    sentences = {s.index: s for s in split_sentences(words, take_s)}
    if len(result.ideas) > MAX_IDEAS:
        failures.append(f"{len(result.ideas)} ideas")
    if len({i.sentence for i in result.ideas}) != len(result.ideas):
        failures.append("two ideas on one sentence")
    windows = []
    for idea in result.ideas:
        label = f"sentence {idea.sentence}"
        spoken = [
            w
            for w in words
            if w["start_s"] >= idea.quote_start_s - _EPS and w["end_s"] <= idea.quote_end_s + _EPS
        ]
        heard = [k for k in (word_key(w["text"]) for w in spoken) if k]
        said = [k for k in (word_key(p) for p in idea.quote.split()) if k]
        if not said or heard != said:
            failures.append(f"{label}: quote is not what was said at {idea.quote_start_s}")
        sentence = sentences[idea.sentence]
        if not (
            sentence.start_s - _EPS <= idea.quote_start_s
            and idea.quote_end_s <= sentence.end_s + _EPS
        ):
            failures.append(f"{label}: quote leaves its sentence")
        if not MIN_SCENE_S - _EPS <= idea.length_s <= MAX_SCENE_S + _EPS:
            failures.append(f"{label}: length {idea.length_s}")
        if idea.start_s < HOOK_FREE_S - _EPS:
            failures.append(f"{label}: starts at {idea.start_s}, inside the hook")
        # The designer gets the words under the window over the quote (a segment's too: the make
        # designs it from that window), so the window must hold every quoted word.
        opens = idea.start_s if idea.mode == "cover" else idea.quote_start_s
        if not HOOK_FREE_S - _EPS <= opens <= idea.quote_start_s + _EPS:
            failures.append(f"{label}: the window opens at {opens}, not with its quote")
        if opens + idea.length_s < idea.quote_end_s - _EPS:
            failures.append(
                f"{label}: the window ends at {opens + idea.length_s}, "
                f"before its quote does at {idea.quote_end_s}"
            )
        end = idea.start_s + (idea.length_s if idea.mode == "cover" else 0.0)
        if end > take_s - TAIL_FREE_S + _EPS:
            failures.append(f"{label}: ends at {end}, inside the last second")
        for a, b in occupied:
            if idea.mode == "cover" and idea.start_s < b and end > a:
                failures.append(f"{label}: overlaps the card {a}-{b}")
            if idea.mode == "segment" and a < idea.start_s < b:
                failures.append(f"{label}: pauses inside the card {a}-{b}")
        for other_start, other_end, other in windows:
            point = idea.mode == "segment" or other_start == other_end
            if point:
                pause, lo, hi = (
                    (idea.start_s, other_start, other_end)
                    if idea.mode == "segment"
                    else (other_start, idea.start_s, end)
                )
                clash = lo < pause < hi
            else:
                clash = idea.start_s < other_end and other_start < end
            if clash:
                failures.append(f"{label}: overlaps the idea on sentence {other}")
        windows.append((idea.start_s, end, idea.sentence))
    return failures


@dataclass
class Control:
    """A bad (or edge) model answer replayed on a real transcript."""

    id: str
    failure: str
    talk: str
    ideas: list[dict[str, Any]]
    kept: list[int] = field(default_factory=list)
    dropped: list[tuple[int, str]] = field(default_factory=list)
    occupied: list[tuple[float, float]] = field(default_factory=list)
    skipped: str | None = None
    words: int | None = None  # keep only the first N words of the talk
    take_s: float | None = None
    note: str = ""


def _i(sentence, quote, mode="cover", length_s=3.0, title="t", shows="s"):
    return dict(
        sentence=sentence, quote=quote, title=title, shows=shows, mode=mode, length_s=length_s
    )


CONTROLS: list[Control] = [
    Control(
        "invented_quote",
        "F1",
        "en_curvan_fashion_show",
        [_i(5, "the drones carried a camera crew and a catering van")],
        dropped=[(5, "not_said")],
    ),
    Control(
        "one_word_paraphrase",
        "F1",
        "en_curvan_fashion_show",
        [_i(9, "1 plus 1 makes 3")],
        dropped=[(9, "not_said")],
        note="a fuzzy matcher (ground_excerpt) would accept this as a quote",
    ),
    Control(
        "real_words_wrong_sentence",
        "F2",
        "en_curvan_fashion_show",
        [_i(2, "1 plus 1 equals 3")],
        dropped=[(2, "wrong_sentence")],
    ),
    Control(
        "turkish_uppercase_dotted_i",
        "F3",
        "tr_cusco_t2_depremde_inkalar",
        [_i(2, "İNKA'LARDAN HANİ BİRÇOK BİR ŞEY ÖĞRENDİ")],
        kept=[2],
        note="İ in the quote, İNKA'lardan in the words",
    ),
    Control(
        "turkish_uppercase_dotless_i",
        "F3",
        "tr_cusco_t3_uc_hayvan",
        [_i(6, "BU ÜÇÜNÜ TEMSİLİ 3 HAYVAN KULLANIYORLAR")],
        kept=[6],
        note="I in KULLANIYORLAR for the transcript's dotless ı",
    ),
    Control(
        "turkish_lowercase_for_dotted_capital",
        "F3",
        "tr_cusco_t3_uc_hayvan",
        [_i(3, "inkalar dünyayı 3 şekilde görüyor")],
        kept=[3],
        note="inkalar for the transcript's İnkalar",
    ),
    Control(
        "turkish_diacritic_stripped_is_not_verbatim",
        "F3",
        "tr_cusco_t3_uc_hayvan",
        [_i(3, "Inkalar dunyayi 3 sekilde goruyor")],
        dropped=[(3, "not_said")],
        note="the fold keeps ş/ü/ö/ğ: a quote the model respelled is not what was said",
    ),
    Control(
        "card_over_the_quote",
        "F4",
        "tr_fener_stat_teklifi",
        [_i(2, "70.000 kişilik Maltepe'de")],
        occupied=[(3.0, 6.0)],
        dropped=[(2, "overlaps_card")],
    ),
    Control(
        "card_after_the_quote_ends_the_cover_there",
        "F4",
        "tr_fener_stat_teklifi",
        [_i(8, "Kadıköy'deki sahamızı 64.000 kişiye çıkarmak için", length_s=4.0)],
        occupied=[(29.5, 31.0)],
        kept=[8],
        note="said 25.66-29.16 s: the cover stops where the next card starts, after the quote",
    ),
    Control(
        "pause_inside_a_card",
        "F4",
        "tr_cusco_t2_depremde_inkalar",
        [
            _i(
                10,
                "yapılar bugün baktığınız zaman rezonansa girip depremlerde hani yıkılıyor",
                mode="segment",
            )
        ],
        occupied=[(23.0, 26.0)],
        dropped=[(10, "overlaps_card")],
    ),
    Control("empty_transcript", "F5", "en_curvan_fashion_show", [], words=0, skipped="no_speech"),
    Control(
        "very_short_transcript",
        "F6",
        "en_cigdem_food_marketing",
        [],
        words=5,
        skipped="too_short",
        note="'Wait, the light, okay.'",
    ),
    Control(
        "quote_across_two_sentences",
        "F7",
        "en_curvan_fashion_show",
        [_i(4, "Lumo was the show's technology partner. The patterns were drawn")],
        dropped=[(4, "quote_spans_sentences")],
    ),
    Control(
        "said_inside_the_first_2_5_seconds",
        "F8",
        "en_vila_instagram_post",
        [_i(1, "Okay, starting")],
        dropped=[(1, "in_hook")],
    ),
    Control(
        "quote_starting_in_the_hook",
        "F8",
        "tr_fener_stat_teklifi",
        [_i(1, "Fenerbahçe'ye yeni bir stat teklif edildi")],
        dropped=[(1, "in_hook")],
        note="said 1.0-3.2 s: no scene starts before 2.5 s, so its window would lose the first "
        "words",
    ),
    Control(
        "cover_in_the_last_second",
        "F8",
        "en_cigdem_food_marketing",
        [_i(4, "Mira's perfume on a stack of pancakes")],
        dropped=[(4, "in_tail")],
    ),
    Control(
        "pause_after_the_last_sentence",
        "F8",
        "en_curvan_fashion_show",
        [_i(10, "So what did you think of this collaboration", mode="segment")],
        dropped=[(10, "in_tail")],
    ),
    Control(
        "two_ideas_one_sentence",
        "F9",
        "en_curvan_fashion_show",
        [_i(9, "1 plus 1"), _i(9, "equals 3 story")],
        kept=[9],
        dropped=[(9, "sentence_taken")],
    ),
    Control(
        "two_covers_overlap_in_time",
        "F9",
        "tr_cusco_t3_uc_hayvan",
        [
            _i(6, "bu üçünü temsili 3 hayvan kullanıyorlar", length_s=4.0),
            _i(7, "Yeraltını yılanla temsil ediyorlar"),
        ],
        kept=[6],
        dropped=[(7, "overlaps_idea")],
    ),
    Control(
        "pause_inside_a_kept_cover",
        "F9",
        "tr_fener_stat_teklifi",
        [
            _i(3, "Kulağa güzel gelse de bunun bir şartı var", length_s=4.0),
            _i(4, "Kadıköy'den vazgeçmemiz", mode="segment"),
        ],
        kept=[3],
        dropped=[(4, "overlaps_idea")],
        note="cover 6.28-10.28 s, pause at 9.96 s",
    ),
    Control(
        "cover_over_a_kept_pause",
        "F9",
        "tr_fener_stat_teklifi",
        [
            _i(4, "Kadıköy'den vazgeçmemiz", mode="segment"),
            _i(3, "Kulağa güzel gelse de bunun bir şartı var", length_s=4.0),
        ],
        kept=[4],
        dropped=[(3, "overlaps_idea")],
        note="the pause at 9.96 s is kept first; the cover that would run over it is dropped",
    ),
    Control(
        "cover_clear_of_a_kept_pause",
        "F9",
        "tr_cusco_t2_depremde_inkalar",
        [
            _i(
                10,
                "yapılar bugün baktığınız zaman rezonansa girip depremlerde hani yıkılıyor",
                mode="segment",
            ),
            _i(11, "Simetri olması bir sıkıntı", length_s=4.0),
        ],
        kept=[10, 11],
        note="the pause is at 24.9 s; the next cover starts at 26.0 s, clear of it",
    ),
    Control(
        "quote_longer_than_its_length_runs_to_its_last_word",
        "F14",
        "en_carolina_cafe_dessert",
        [_i(2, "traditional Colombian dessert", length_s=1.5)],
        kept=[2],
        note="said 5.85-9.04 s for a 1.5 s scene: the window runs to 'dessert'",
    ),
    Control(
        "turkish_quote_longer_than_its_length",
        "F14",
        "tr_fener_stat_teklifi",
        [_i(8, "Kadıköy'deki sahamızı 64.000 kişiye çıkarmak için", length_s=2.0)],
        kept=[8],
        note="said 25.66-29.16 s for a 2 s scene: the window runs to 'için'",
    ),
    Control(
        "segment_lasts_its_quote",
        "F14",
        "tr_cusco_t2_depremde_inkalar",
        [_i(16, "Doğaya esnek, hareket edebilen esnek yapılar yaptı", "segment", length_s=1.5)],
        kept=[16],
        note="the make designs a segment from the window over its quote: 2.18 s, not 1.5 s",
    ),
    Control(
        "quote_over_eight_seconds",
        "F15",
        "en_carolina_cafe_dessert",
        [
            _i(
                3,
                "blackberry jam, cheese, dulce de leche, leche condensada, and whipped cream",
                length_s=4.0,
            )
        ],
        kept=[3],
        note="said 13.96-22.88 s: the whole list plays beyond eight seconds",
    ),
    Control(
        "turkish_quote_over_eight_seconds_is_kept",
        "F15",
        "tr_cusco_t3_uc_hayvan",
        [
            _i(
                10,
                "Ve hikayemizi, dediğim gibi burası bir mimariden, bu harika taş işçiliğinden "
                "daha fazlası",
            )
        ],
        kept=[10],
        note="said 23.98-33.12 s, 9.14 s: the whole fact plays beyond eight seconds",
    ),
    Control(
        "segment_quote_over_eight_seconds_is_kept",
        "F15",
        "tr_fener_stat_teklifi",
        [
            _i(
                13,
                "Sosyal medyada neden bir anda Fenerbahçe tribünlerinin ve kötü sonuçlarının "
                "sorumlusu alkol olan taraftarlar gibi gösterilmeye başlandı",
                mode="segment",
            )
        ],
        kept=[13],
        note="said 50.96-60.30 s, 9.34 s: the pause lasts the whole fact",
    ),
    Control(
        "turkish_quote_over_four_seconds_is_kept",
        "F15",
        "tr_fener_stat_teklifi",
        [_i(5, "24 Ekim'de Aziz Yıldırım çıktı ve böyle bir teklif olduğunu açıkladı")],
        kept=[5],
        note="said 10.82-15.20 s, 4.38 s: dropped under the old 4 s cap (KRI-1781)",
    ),
    Control(
        "segment_quote_over_four_seconds_is_kept",
        "F15",
        "tr_cusco_t2_depremde_inkalar",
        [
            _i(
                10,
                "simetri yapılar bugün baktığınız zaman rezonansa girip depremlerde hani yıkılıyor",
                mode="segment",
                length_s=4.0,
            )
        ],
        kept=[10],
        note="said 20.88-24.90 s, 4.02 s: dropped under the old 4 s cap (KRI-1781)",
    ),
    Control(
        "card_before_the_quote_ends",
        "F16",
        "tr_fener_stat_teklifi",
        [_i(8, "Kadıköy'deki sahamızı 64.000 kişiye çıkarmak için", length_s=4.0)],
        occupied=[(28.0, 30.0)],
        dropped=[(8, "overlaps_card")],
        note="said 25.66-29.16 s: a cover stopped by the card at 28 s would end before 'için'",
    ),
    Control(
        "last_second_before_the_quote_ends",
        "F16",
        "en_carolina_cafe_dessert",
        [_i(2, "traditional Colombian dessert")],
        take_s=9.6,
        dropped=[(2, "in_tail")],
        note="said 5.85-9.04 s in a take cut at 9.6 s: the scene must end by 8.6 s",
    ),
    Control(
        "quote_key_missing",
        "F13",
        "en_curvan_fashion_show",
        [
            {k: v for k, v in _i(9, "x").items() if k != "quote"},
            _i(5, "the whole show was filmed on Lumo phones"),
        ],
        kept=[5],
        dropped=[(9, "no_quote")],
        note="one bad row does not cost the good idea beside it",
    ),
    Control(
        "quote_empty",
        "F13",
        "en_curvan_fashion_show",
        [_i(9, ""), _i(5, "the whole show was filmed on Lumo phones")],
        kept=[5],
        dropped=[(9, "no_quote")],
    ),
    Control(
        "quote_only_punctuation",
        "F13",
        "en_curvan_fashion_show",
        [_i(9, "... — ..."), _i(5, "the whole show was filmed on Lumo phones")],
        kept=[5],
        dropped=[(9, "no_quote")],
    ),
    Control(
        "title_missing",
        "F13",
        "en_curvan_fashion_show",
        [_i(9, "1 plus 1 equals 3", title=""), _i(5, "the whole show was filmed on Lumo phones")],
        kept=[5],
        dropped=[(9, "incomplete")],
    ),
    Control(
        "sentence_id_not_a_number",
        "F13",
        "en_curvan_fashion_show",
        [_i("nine", "1 plus 1 equals 3"), _i(5, "the whole show was filmed on Lumo phones")],
        kept=[5],
        dropped=[(0, "unknown_sentence")],
    ),
    Control(
        "unknown_sentence_id",
        "F1",
        "en_curvan_fashion_show",
        [_i(99, "1 plus 1 equals 3")],
        dropped=[(99, "unknown_sentence")],
    ),
    Control(
        "model_quote_is_reworded_the_returned_quote_is_not",
        "F12",
        "en_curvan_fashion_show",
        [_i(9, "in short it's a real 1 plus 1 equals 3 story")],
        kept=[9],
        note="returned quote is the transcript's text, with its punctuation",
    ),
]


@dataclass
class ControlResult:
    id: str
    failure: str
    talk: str
    passed: bool
    problems: list[str]
    ideas: list[dict[str, Any]]
    dropped: list[dict[str, Any]]
    skipped: str | None
    note: str


def run_control(control: Control) -> ControlResult:
    talk = next(t for t in load_talks() if t["id"] == control.talk)
    words = load_words(talk["source"])
    if control.words is not None:
        words = words[: control.words]
    take_s = control.take_s or talk["take_s"]
    answer = {"ideas": control.ideas}
    runner = no_model if control.skipped else replay_runner(answer, control.id)
    result = propose_scene_ideas(
        words,
        take_s=take_s,
        language=talk["language"],
        occupied=control.occupied,
        run_agent=runner,
    )
    problems = check_independently(result, words, take_s, control.occupied)
    if result.skipped != control.skipped:
        problems.append(f"skipped={result.skipped!r}, expected {control.skipped!r}")
    kept = sorted(i.sentence for i in result.ideas)
    if kept != sorted(control.kept):
        problems.append(f"kept {kept}, expected {sorted(control.kept)}")
    dropped = sorted((d.sentence, d.reason) for d in result.dropped)
    if dropped != sorted(control.dropped):
        problems.append(f"dropped {dropped}, expected {sorted(control.dropped)}")
    return ControlResult(
        control.id,
        control.failure,
        control.talk,
        not problems,
        problems,
        [asdict(i) for i in result.ideas],
        [asdict(d) for d in result.dropped],
        result.skipped,
        control.note,
    )


def run_talk_report(talk: dict[str, Any]) -> dict[str, Any]:
    result, words = run_talk(talk)
    problems = check_independently(result, words, talk["take_s"])
    expect = talk["expect"]
    kept = sorted(i.sentence for i in result.ideas)
    if kept != sorted(expect["kept"]):
        problems.append(f"kept {kept}, expected {sorted(expect['kept'])}")
    dropped = {str(d.sentence): d.reason for d in result.dropped}
    if dropped != expect["dropped"]:
        problems.append(f"dropped {dropped}, expected {expect['dropped']}")
    if result.skipped:
        problems.append(f"skipped {result.skipped}")
    return {
        "id": talk["id"],
        "language": talk["language"],
        "source": talk["source"],
        "take_s": talk["take_s"],
        "words": len(words),
        "passed": not problems,
        "problems": problems,
        "ideas": [asdict(i) for i in result.ideas],
        "dropped": [asdict(d) for d in result.dropped],
    }


def build_report() -> dict[str, Any]:
    talks = [run_talk_report(t) for t in load_talks()]
    controls = [asdict(run_control(c)) for c in CONTROLS]
    return {
        "evidence_level": "offline replay: hand-authored model answers over real transcripts",
        "agent": SceneProposerAgent.spec.name,
        "prompt_version": SceneProposerAgent.spec.prompt_version,
        "talks": talks,
        "controls": controls,
        "passed": all(t["passed"] for t in talks) and all(c["passed"] for c in controls),
    }
