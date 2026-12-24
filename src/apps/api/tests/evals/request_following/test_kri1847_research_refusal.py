"""KRI-1847: a looked-up fact the editor chat cannot add is refused in the chat's language.

Incident: prod thread 205cf2de (2026-12-17, Turkish chat, Montage, design A2). The creator
asked "Son Galatasaray maçı hakkında skoruyla birlikte bir başlık ekle" on a finished video.
After 2 min 20 s: "The explanation overlaps protected text; the edit is unchanged. The edit is
unchanged. I can still add titles without researched facts." The second try, after 3 min:
"Search did not return usable explanations. The edit is unchanged."

What the prod rows show (admin GET, KRI-1847 T1): the writer was offered one window per clip
(3-5, 5-8, 8-13, 13-15 s) and put the score on the stone-stairs clip (8-13 s). The earlier
researched Ollantaytambo label ran 8.12-15 s, past that clip's end, so the placement guard
refused it, the correction round chose the same clip, and the turn ended. Every window over
either of those two clips could only be refused. The second try's correction round ran out of
turn time ("shared turn deadline exhausted during retry backoff"): a timeout, told as an empty
search.

Journey (server chain, model calls replaced by recorded-shape answers, no network): the
draft's editor snapshot -> ``run_copilot_turn`` (research route) -> ``run_researched_revision``
-> placement -> the creator's reply.

Failure modes written before the fix:
F1  A refusal reaches the creator as ``str(exc)`` plus English sentences, with "unchanged"
    twice (prod 14:44).
F2  A timeout is told as "Search did not return usable explanations", in English, with no way
    forward (prod 14:48).
F3  A text with no free spot is told as a search or source-check failure, so the creator asks
    again and waits again.
F4  The writer is offered a window the placement guard always refuses (a label running over
    two clips), so the paid search and two writer calls are thrown away.
F5  Every window is blocked: the refusal comes after a paid search instead of before it.
F6  A draft where nothing blocks a window is offered different windows than before.
F7  German falls back to English, or Turkish is mixed with English.
F8  A refusal that already carries its own reply in the chat's language is replaced.
F9  A provider outcome that is unknown, or a spend cap, is swallowed instead of raised.
F10 The pre-approval plan's "Not covered:" label stays English inside a Turkish note.
F11 The progress step "Looking up facts for your text" is English in a Turkish chat.
F12 Before approval, a text with no free spot is told "didn't pass the source checks".

Review of the fix, written before its corrections:
F13 A Talking edit with a design, creator text in every pause: told as a source-check failure,
    not as no free spot (the design's pauses were already filtered when the refusal was told).
F14 A running guide (B1) clip whose window is blocked gets no line and the "no sourced line"
    note does not count it, so a bare clip goes unsaid.

Rolling deploy (review, #prs 2026-12-20): API and workers on this code write ``no_room`` and
``no_pause``, while a worker still on the previous code (whose ``ResearchFailure`` lacks them)
reads the same Redis keys and approvals. Written before the proof:
F15 The old worker's research cache read raises on a result failed with a new value, instead
    of treating it as a miss and researching again.
F16 The old worker's "why it did not finish" note read raises on a new value.
F17 The old readiness check or omission line raises on a failed result with a new value,
    instead of judging the ask without it.
F18 An approval pins a result that carries a new value, and the old render worker (whose
    pinned-research read has no guard) fails the render.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
import uuid
from enum import StrEnum

import pytest
from pydantic import Field

from app.agents._runtime import (
    AiBudgetExceededError,
    ProviderOutcomeUnknownError,
    TerminalError,
    TransientError,
)
from app.agents.edit_copilot import EditCopilotAgent
from app.config import settings
from app.kria import research_preview
from app.kria.reply_language import reply_language_for
from app.routes._copilot import CopilotTurnBody, run_copilot_turn
from app.schemas.research import (
    PreparedResearch,
    ResearchEvidence,
    ResearchFact,
    ResearchFailure,
    ResearchSource,
)
from app.services import researched_text
from app.services.researched_text import (
    ClipTimingMissing,
    GroundedResearchAgent,
    NoUsableSources,
    ResearchCopyAgent,
    ResearchReviewAgent,
    ResearchReviewOutput,
    ResearchUnavailable,
    ReviewRejected,
    UnsourcedNumber,
    design_windows,
)

REQUEST = "Son Galatasaray maçı hakkında skoruyla birlikte bir başlık ekle"
QUOTE = "skoruyla birlikte bir başlık"
FACT = "Galatasaray won 4-0 away at Eyüpspor on 12 December 2026."
# Internal check text: never shown to the creator.
SENTINEL = "INTERNAL-CHECK-7f3a"


def _slot(media_id: str, start: float, end: float, seen: str) -> dict:
    return {
        "media_id": media_id,
        "output_start_s": start,
        "output_end_s": end,
        "duration_s": end - start,
        "transition_after": "cut",
        "seen": {"text": seen, "provenance": "vision"},
        "visible_text": "",
    }


def _bar(bar_id: str, text: str, start: float, end: float) -> dict:
    return {"id": bar_id, "role": "generative_intro", "text": text, "start_s": start, "end_s": end}


# Thread 205cf2de's editor snapshot at 14:41 as the writer received it (prod caption_binding
# input): five clips on a 15 s clock, the title, and the two researched place labels. Media ids
# are renamed; times, roles and what the clips show are the recorded ones.
PROD_DRAFT = {
    "slots": [
        _slot("street", 0.0, 3.0, "historic cobblestone street in a town"),
        _slot("alpacas", 3.0, 5.0, "pointing at and identifying alpacas; alpacas grazing in field"),
        _slot("terraces", 5.0, 8.0, "viewing ancient agricultural terraces"),
        _slot("stairs", 8.0, 13.0, "walking up ancient stone stairs; pan up stone stairs"),
        _slot("square", 13.0, 15.0, "walking around a public historical square"),
    ],
    "text_bars": [
        _bar("guided-title", "Kutsal", 0.0, 2.2),
        _bar("guided-title-line-2", "Vadi", 0.6, 2.2),
        _bar("creation-1", "Moray", 5.12, 8.0),
        _bar("creation-2", "Eş merkezli tarım terasları.", 5.12, 8.0),
        _bar("creation-3", "Ollantaytambo", 8.12, 15.0),
        _bar("creation-4", "Yaşamın sürdüğü İnka yerleşimi.", 8.12, 15.0),
    ],
    "copy_constraints": {},
}

# The same draft with the Moray label also running over two clips (3.5-8 s): no clip after
# the title has a free spot.
ALL_BLOCKED = copy.deepcopy(PROD_DRAFT)
for _row in ALL_BLOCKED["text_bars"][2:4]:
    _row["start_s"] = 3.5


def _evidence() -> ResearchEvidence:
    return ResearchEvidence(
        facts=[
            ResearchFact(
                id="fact-0",
                text=FACT,
                sources=[
                    ResearchSource(
                        title="Eyüpspor - Galatasaray match details",
                        url="https://www.tff.org/Default.aspx?pageID=528",
                    )
                ],
            )
        ],
        retrieved_at="2026-12-17T14:42:30+00:00",
        search_entry_html="<div>Search</div>",
    )


def _caption(window: dict, heading: str, text: str, quote: str) -> dict:
    return {
        "window_id": window["id"],
        "heading": heading,
        "text": text,
        "scope": "context",
        "evidence_ids": ["fact-0"],
        "subject_name": "",
        "visual_quote": quote,
        "identity_quote": "",
    }


def stub_models(monkeypatch) -> list[tuple]:
    """Route to research, search once, and answer like the prod writer: the score on the first
    window offered, the scorers on the stone-stairs clip whenever that clip is offered."""
    calls: list[tuple] = []

    def route(self, input, *, ctx=None):
        ask = {"research_request": {"topic": "Galatasaray's last match", "request_quote": QUOTE}}
        return self.parse(json.dumps(ask), input)

    def search(self, input, *, ctx=None):
        calls.append(("search", input.topic))
        return _evidence()

    def write(self, input, *, ctx=None):
        windows = input.snapshot["research_windows"]
        calls.append(("copy", copy.deepcopy(windows), input.correction))
        first = windows[0]
        captions = [_caption(first, "Galatasaray", "Maçı 4-0 aldı.", first["seen"][0]["text"][:12])]
        stairs = [row for row in windows if row["media_ids"] == ["stairs"]]
        if stairs:
            captions.append(_caption(stairs[0], "4-0", "Eyüpspor'u yendik.", "stone stairs"))
        answer = {"hook": None, "captions": captions, "limitations": "", "unmet_requests": []}
        return self.parse(json.dumps(answer), input)

    monkeypatch.setattr(EditCopilotAgent, "run", route)
    monkeypatch.setattr(GroundedResearchAgent, "run", search)
    monkeypatch.setattr(ResearchCopyAgent, "run", write)
    monkeypatch.setattr(
        ResearchReviewAgent,
        "run",
        lambda *a, **k: ResearchReviewOutput(approved=True, reason="Supported"),
    )
    return calls


def turn(snapshot: dict, *, deadline_monotonic: float | None = None):
    return asyncio.run(
        run_copilot_turn(
            CopilotTurnBody(message=REQUEST, snapshot=snapshot, client_contract_version=2),
            job_id=uuid.uuid4(),
            text_design="A2",
            deadline_monotonic=deadline_monotonic,
        )
    )


def replies(snapshot: dict, **kwargs) -> dict[str, str]:
    out = {}
    for language in ("en", "tr", "de"):
        with reply_language_for(language):
            result = turn(copy.deepcopy(snapshot), **kwargs)
        assert result.ops == [], (language, result.ops)
        assert result.outcome == "clarification", (language, result.reply)
        out[language] = result.reply
    return out


def assert_one_language(texts: dict[str, str]) -> None:
    """F1/F7: no internal check text, no doubled sentence, no English in Turkish or German."""
    for language, text in texts.items():
        assert text.strip(), language
        assert SENTINEL not in text, (language, text)
        for internal in (
            "overlaps protected text",
            "did not return usable",
            "The edit is unchanged. The edit is unchanged",
            "without researched facts",
        ):
            assert internal not in text, (language, text)
        if language != "en":
            for english in ("unchanged", "edit", "Search", "facts", "The "):
                assert english not in text, (language, text)


@pytest.fixture(autouse=True)
def _german(monkeypatch):
    monkeypatch.setattr(settings, "kria_german_replies_enabled", True, raising=False)
    monkeypatch.setattr(settings, "informative_text_designs_enabled", True, raising=False)


def test_the_score_goes_on_a_clip_with_room_without_a_correction_round(monkeypatch):
    """F4 on the incident draft: the clips under the Ollantaytambo label are never offered, so
    the first answer is placed and the research is not thrown away."""
    calls = stub_models(monkeypatch)

    result = turn(copy.deepcopy(PROD_DRAFT))

    assert result.outcome == "proposed", result.reply
    added = [op for op in result.ops if op["op"] == "add_text"]
    assert [op["text"] for op in added] == ["Galatasaray", "Maçı 4-0 aldı."]
    assert {(op["start_s"], op["end_s"]) for op in added} == {(3.0, 5.0)}
    assert all(op["research"]["media_ids"] == ["alpacas"] for op in added)
    # Both place labels stay as they were: nothing removed, nothing restyled.
    assert [op for op in result.ops if op["op"] != "add_text"] == []
    [_search, (_copy, offered, correction)] = calls
    assert correction == ""
    assert [row["media_ids"] for row in offered] == [["alpacas"], ["terraces"]]


def test_a_draft_with_nothing_in_the_way_is_offered_every_clip(monkeypatch):
    """F6: windows only disappear where a label blocks them."""
    clear = copy.deepcopy(PROD_DRAFT)
    clear["text_bars"] = clear["text_bars"][:2]
    assert [row["media_ids"] for row in design_windows(clear, "A2")] == [
        ["alpacas"],
        ["terraces"],
        ["stairs"],
        ["square"],
    ]
    # A label inside one clip is replaceable, so its clip is still offered.
    assert [row["media_ids"] for row in design_windows(PROD_DRAFT, "A2")] == [
        ["alpacas"],
        ["terraces"],
    ]


def test_no_free_spot_is_refused_before_any_search_in_the_chats_language(monkeypatch):
    """F3, F5, F7: every clip after the title is under a label that runs over two clips."""
    calls = stub_models(monkeypatch)
    steps: list[str] = []
    from app.services import thought_summaries

    monkeypatch.setattr(thought_summaries, "publish_step", steps.append)

    texts = replies(ALL_BLOCKED)

    assert calls == []  # refused before the paid search
    assert_one_language(texts)
    assert "free spot" in texts["en"]
    assert "boş" in texts["tr"]
    assert "Platz" in texts["de"]
    # F11: the step the creator watches is in the chat's language too.
    assert "Looking up facts for your text" in steps
    assert "Yazın için bilgileri araştırıyorum" in steps
    assert not [step for step in steps if step not in _STEPS]


_STEPS = {
    "Reading your request and the editor",
    # KRI-1845 PR A: the reading step is in the chat's language too.
    "İsteğini ve editörü okuyorum",
    "Ich lese deinen Wunsch und den Editor",
    "Looking up facts for your text",
    "Yazın için bilgileri araştırıyorum",
    "Ich suche Fakten für deinen Text",
}


def test_a_research_timeout_says_it_took_too_long(monkeypatch):
    """F2: the turn's deadline ran out during the writer's retry (prod 14:48)."""
    stub_models(monkeypatch)

    def slow(self, input, *, ctx=None):
        try:
            raise TransientError(
                "nova.research.caption_binding: shared turn deadline exhausted during retry "
                f"backoff {SENTINEL}"
            )
        except TransientError as exc:
            raise TerminalError(f"nova.research.caption_binding: {SENTINEL}") from exc

    monkeypatch.setattr(ResearchCopyAgent, "run", slow)

    texts = replies(PROD_DRAFT, deadline_monotonic=time.monotonic() + 1.0)

    assert_one_language(texts)
    assert "took longer" in texts["en"]
    assert "Try again" in texts["en"]
    assert "uzun sürdü" in texts["tr"]
    assert "länger" in texts["de"]


def test_a_service_failure_with_time_left_is_not_called_a_timeout(monkeypatch):
    stub_models(monkeypatch)

    def refused(self, input, *, ctx=None):
        raise TerminalError(f"nova.research.caption_binding: provider refused {SENTINEL}")

    monkeypatch.setattr(ResearchCopyAgent, "run", refused)

    texts = replies(PROD_DRAFT, deadline_monotonic=time.monotonic() + 600.0)

    assert_one_language(texts)
    assert "took longer" not in texts["en"]
    assert "AI service" in texts["en"]


@pytest.mark.parametrize(
    "exc",
    [
        ResearchUnavailable(f"{SENTINEL}; the edit is unchanged"),
        NoUsableSources(f"{SENTINEL}. The edit is unchanged."),
        ReviewRejected(f"Research needs correction: {SENTINEL}"),
        UnsourcedNumber(f"“x” states numbers its facts do not: {SENTINEL}"),
        TerminalError(SENTINEL),
    ],
    ids=["unavailable", "no-sources", "review", "number", "terminal"],
)
def test_no_creator_reply_embeds_an_exception_message(monkeypatch, exc):
    """F1 guard: whatever the research step raises, the reply is written for the creator."""
    stub_models(monkeypatch)

    def fail(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(researched_text, "run_researched_revision", fail)

    texts = replies(PROD_DRAFT)

    assert_one_language(texts)


def test_a_refusal_with_its_own_reply_keeps_it(monkeypatch):
    """F8: the clip-timing refusal already speaks the chat's language (KRI-1595)."""
    stub_models(monkeypatch)

    def fail(*_args, **_kwargs):
        raise ClipTimingMissing(4)

    monkeypatch.setattr(researched_text, "run_researched_revision", fail)

    texts = replies(PROD_DRAFT)

    assert texts["tr"].startswith("4. klibin videonda nerede oynadığını anlayamadım")
    assert texts["en"].startswith("I couldn't tell where clip 4 plays")


@pytest.mark.parametrize(
    "exc",
    [
        ProviderOutcomeUnknownError("unknown"),
        AiBudgetExceededError(scope="creator", reset_at="", cached_behavior_available=False),
    ],
    ids=["outcome-unknown", "spend-cap"],
)
def test_unknown_outcomes_and_spend_caps_still_reach_the_runtime(monkeypatch, exc):
    """F9: unchanged; the turn runtime answers these itself."""
    stub_models(monkeypatch)

    def fail(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(researched_text, "run_researched_revision", fail)

    with pytest.raises(type(exc)):
        turn(copy.deepcopy(PROD_DRAFT))


def test_before_approval_no_free_spot_is_its_own_reason():
    """F12: the plan path files a placement refusal as no room, in the chat's language."""
    failure = research_preview.failure_of(
        researched_text.NoRoom("The explanation overlaps protected text; the edit is unchanged")
    )
    assert failure == ResearchFailure.NO_ROOM
    prepared = PreparedResearch(
        status="failed",
        requirement_id="r3",
        topic="Kutsal Vadi",
        request_quote="Her sahneye o yerle ilgili kısa bir bilgi yaz",
        basis_digest="b" * 64,
        reason="The explanation overlaps protected text; the edit is unchanged",
        failure=failure,
    )
    from app.kria.research_failure import failure_line

    lines = {}
    for language in ("en", "tr", "de"):
        with reply_language_for(language):
            lines[language] = failure_line(prepared)
    assert_one_language(lines)
    assert "free spot" in lines["en"]


def test_the_plan_names_uncovered_asks_in_the_chats_language(monkeypatch):
    """F10: prod 12:58, a Turkish note ending in "Not covered: Chinchero hakkında kısa bilgi"."""
    from tests.pipeline import test_kri1580_kyoto_research_copy as kyoto

    kyoto._route_and_write(monkeypatch)
    written = ResearchCopyAgent.run

    def with_unmet(self, input, *, ctx=None):
        return written(self, input, ctx=ctx).model_copy(
            update={"unmet_requests": ["Chinchero hakkında kısa bilgi"]}
        )

    monkeypatch.setattr(ResearchCopyAgent, "run", with_unmet)
    monkeypatch.setattr(settings, "phone_text_styling_enabled", True)

    notes = {}
    for language in ("en", "tr", "de"):
        with reply_language_for(language):
            prepared = kyoto._preview(monkeypatch, kyoto._plan())
        assert prepared.status == "ready", prepared.reason
        notes[language] = prepared.limitations
    assert notes["en"].endswith("Not covered: Chinchero hakkında kısa bilgi")
    assert "Not covered" not in notes["tr"]
    assert notes["tr"].endswith("Ekleyemediklerim: Chinchero hakkında kısa bilgi")
    assert notes["de"].endswith("Nicht abgedeckt: Chinchero hakkında kısa bilgi")


def _talking(bars: list[dict]) -> dict:
    """One 12 s talking clip with two readable pauses (3.15-5.85 s and 7.15-9.85 s)."""
    return {
        "spoken_edit": True,
        "slots": [_slot("talk", 0.0, 12.0, "talking to the camera in a stadium")],
        "captions": {
            "cues": [
                {"text": "Bugün maça geldik", "start_s": 0.5, "end_s": 3.0},
                {"text": "Tribünler dolu", "start_s": 6.0, "end_s": 7.0},
                {"text": "Hadi bakalım", "start_s": 10.0, "end_s": 11.5},
            ]
        },
        "text_bars": bars,
        "total_duration_s": 12.0,
        "copy_constraints": {},
    }


def test_a_talking_edit_with_text_in_every_pause_is_told_no_free_spot(monkeypatch):
    """F13: the design path's pauses are filtered before the refusal is chosen."""
    from app.services.researched_text import design_windows

    assert design_windows(_talking([]), "A2")  # the pauses are readable when empty
    calls = stub_models(monkeypatch)
    blocked = _talking(
        [
            {"id": "creator-1", "text": "Gün 1", "start_s": 4.0, "end_s": 4.5},
            {"id": "creator-2", "text": "Gün 2", "start_s": 8.0, "end_s": 8.5},
        ]
    )

    texts = replies(blocked)

    assert calls == []
    assert_one_language(texts)
    assert "free spot" in texts["en"]
    assert "source checks" not in texts["en"]


def test_a_blocked_guide_clip_is_counted_as_bare():
    """F14: a B1 line can only go where it fits; the clips it cannot reach are still said."""
    from app.services.researched_text import design_windows, uncovered_design_windows

    free = design_windows(PROD_DRAFT, "B1")
    ops = [
        {
            "op": "add_text",
            "text": "line",
            "start_s": row["start_s"],
            "end_s": row["end_s"],
            "research": {"design": {"id": "B1", "level": "line"}},
        }
        for row in free
    ]

    bare = uncovered_design_windows(ops, PROD_DRAFT)

    # Stairs (8-13 s) and square (13-15 s) sit under the 8.12-15 s label: no line there.
    assert [(row["start_s"], row["end_s"]) for row in bare] == [(8.0, 13.0), (13.0, 15.0)]


# -- rolling deploy: a worker on the previous code reads what this code writes ------------------

_NEW_FAILURES = (ResearchFailure.NO_ROOM, ResearchFailure.NO_PAUSE)
# The previous code's values: this PR only adds the two above.
_OldFailure = StrEnum(
    "ResearchFailure", {m.name: m.value for m in ResearchFailure if m not in _NEW_FAILURES}
)


class _OldPreparedResearch(PreparedResearch):
    failure: _OldFailure | None = Field(default=None, exclude_if=lambda value: value is None)


def _failed(failure: ResearchFailure) -> PreparedResearch:
    return PreparedResearch(
        status="failed",
        requirement_id="r3",
        topic="Galatasaray last match",
        request_quote=QUOTE,
        basis_digest="b" * 64,
        reason="The explanation overlaps protected text; the edit is unchanged",
        failure=failure,
    )


@pytest.fixture
def old_worker(monkeypatch):
    """The readers as the previous release runs them: same code, the enum without the new values."""
    import app.schemas.research as research_schema
    from app.kria import research_failure

    monkeypatch.setattr(research_preview, "PreparedResearch", _OldPreparedResearch)
    monkeypatch.setattr(research_preview, "ResearchFailure", _OldFailure)
    monkeypatch.setattr(research_failure, "PreparedResearch", _OldPreparedResearch)
    # brief_checks and generative_build import it inside the function.
    monkeypatch.setattr(research_schema, "PreparedResearch", _OldPreparedResearch)


class _Redis:
    def __init__(self, value):
        self.value = value

    def get(self, key):
        return self.value


@pytest.mark.parametrize("failure", _NEW_FAILURES)
def test_the_previous_release_cannot_parse_the_new_values(failure):
    """Control: without its guards the old worker would fail on what this code writes."""
    with pytest.raises(ValueError):
        _OldPreparedResearch.model_validate(_failed(failure).model_dump(mode="json"))


@pytest.mark.parametrize("failure", _NEW_FAILURES)
def test_an_old_worker_reads_a_new_failure_in_the_cache_as_a_miss(monkeypatch, old_worker, failure):
    """F15, F16: a miss only means researching again; nothing raises."""
    written = _failed(failure).model_dump_json()
    monkeypatch.setattr(research_preview, "_redis", lambda: _Redis(written.encode()))
    assert research_preview.cache_get("thread", "b" * 64) is None

    monkeypatch.setattr(research_preview, "_redis", lambda: _Redis(failure.value.encode()))
    assert research_preview._unfinished(uuid.uuid4(), "b" * 64) is None


@pytest.mark.parametrize("failure", _NEW_FAILURES)
def test_an_old_readiness_check_judges_the_ask_without_a_new_failure(old_worker, failure):
    """F17: the old check reads it as no research (``None``), the old omission line as none."""
    from app.kria.brief import BriefRequirement
    from app.kria.brief_checks import PlanFacts, _check_research
    from app.kria.research_failure import omission_line

    written = _failed(failure).model_dump(mode="json")
    req = BriefRequirement(
        id="r3",
        kind="text",
        scope="global",
        facts={
            research_preview.RESEARCH_FACT: {
                "topic": "Galatasaray last match",
                "request_quote": QUOTE,
            }
        },
    )

    assert _check_research(req, PlanFacts(research=written)) is None
    assert omission_line(written, "r3") is None


@pytest.mark.parametrize("failure", _NEW_FAILURES)
def test_an_approval_never_pins_a_new_failure_value(old_worker, failure):
    """F18: what an approval pins is a ready result or the left-out pin (`kria_runtime`), whose
    ``failure`` is cleared, so the old render worker reads it as before."""
    from app.kria.brief import CreativeBrief
    from app.kria.brief_binding import BriefBinding
    from app.tasks.generative_build import _approved_research

    left_out = (
        _failed(failure)
        .model_copy(
            update={
                "status": "ready",
                "texts": [],
                "layers": [],
                "evidence_facts": [],
                "waived": True,
                "reason": "",
                "failure": None,
            }
        )
        .model_dump(mode="json")
    )
    assert "failure" not in left_out
    binding = BriefBinding.create(
        "thread-1",
        CreativeBrief(requirements=[]),
        latest_message=REQUEST,
        prepared_research=left_out,
    )

    approved = _approved_research({"creator_brief_binding": binding.model_dump(mode="json")})

    assert isinstance(approved, _OldPreparedResearch)
    assert approved.waived is True
