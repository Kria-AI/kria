"""2026 recap Montage mode: question, order, pacing, text, receipts, flag-off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.agents._schemas.text_element import coerce_text_elements
from app.config import settings
from app.kria.recap_highlights_ask import (
    RecapCandidate,
    confirmed_from_strategy,
    recap_highlights_answer,
    recap_highlights_choice,
)
from app.kria.reply_language import reply_language_for
from app.pipeline.generative_overlays import build_overlays_from_text_elements
from app.pipeline.glossary_pacing import select_pacing_curve
from app.pipeline.guided_story import compile_execution_plan
from app.pipeline.recap_2026 import (
    FLOOR_S,
    disclosure_line,
    half_beat_grid,
    highlights_only_ask,
    month_name,
    month_ticker,
    recap_ask_in_turn,
    trim_callout,
)
from app.pipeline.unified_montage import (
    MIN_READABLE_SHOT_S,
    MIN_VIDEO_CUT_S,
    BriefView,
    UnifiedClip,
    plan_unified_montage,
)
from app.schemas.edit_proposal import MIXED_MEDIA_IMAGE_HOLD
from app.services.choice_questions import ChoiceCapability
from app.services.creator_render_contract import CompositionCommitments

HIGHLIGHTS = [
    {"id": "a", "label": "Fenerbahçe match", "source": "tapped"},
    {"id": "b", "label": "Bodrum summer", "source": "tapped"},
    {"id": "c", "label": "birthday cake", "source": "tapped"},
]


def _item(
    index: int,
    *,
    month: int | None,
    kind: str = "video",
    duration: float = 4.0,
    hook: float = 2.0,
    summary: str = "",
) -> UnifiedClip:
    taken = (
        None
        if month is None
        else datetime(2026, month, 4, 12, 0, tzinfo=UTC) + timedelta(days=index)
    )
    analysis = {
        "hook_score": hook,
        "summary": summary or f"day {index}",
        "best_moments": [{"start_s": 1.0, "end_s": 2.0, "energy": hook}],
    }
    return UnifiedClip(
        media_id=f"{'p' if kind == 'image' else 'c'}{index}",
        proxy_path=f"users/u/{index}.{'jpg' if kind == 'image' else 'mp4'}",
        generation="1",
        duration_s=0.0 if kind == "image" else duration,
        width=1080,
        height=1920,
        kind=kind,  # type: ignore[arg-type]
        lane="asset" if kind == "image" else "clip",
        capture_time=taken,
        analysis=analysis,
        place=summary,
    )


def _year(*, photos: bool = True) -> tuple[list[UnifiedClip], list[UnifiedClip]]:
    videos: list[UnifiedClip] = []
    stills: list[UnifiedClip] = []
    summaries = {3: "Fenerbahçe match", 7: "Bodrum summer", 10: "birthday cake"}
    for month in range(1, 13):
        for slot in range(3):
            index = (month - 1) * 3 + slot
            hook = 9.0 if index in summaries else 2.0
            summary = summaries.get(index, f"day {index}")
            videos.append(_item(index, month=month, hook=hook, summary=summary))
            if photos and slot == 0:
                stills.append(_item(index, month=month, kind="image", hook=hook, summary=summary))
    return videos, stills


def _plan(videos, stills=(), **strategy):
    payload = {"montage_mode": "recap_2026", "edit_format": "montage", **strategy}
    return plan_unified_montage(videos, BriefView(), strategy=payload, visuals=list(stills))


def test_recap_asks_pin_the_mode_and_highlights_only() -> None:
    assert recap_ask_in_turn("make a 2026 recap")
    assert recap_ask_in_turn("2026 highlights please")
    assert recap_ask_in_turn("2026 özeti")
    assert recap_ask_in_turn("2026'nın en iyi anları")
    assert highlights_only_ask("2026 highlights")
    assert not recap_ask_in_turn("make a travel montage")


def test_non_recap_plan_is_unchanged_without_the_mode() -> None:
    clips = [_item(i, month=None) for i in range(6)]
    plain = plan_unified_montage(clips, BriefView(), strategy={"edit_format": "montage"})
    assert plain.snapshot.montage_mode is None
    assert "recap" not in plain.record()
    assert MIN_VIDEO_CUT_S == 0.4
    assert MIN_READABLE_SHOT_S == 0.8
    assert MIXED_MEDIA_IMAGE_HOLD.minimum_s == 0.5


def test_silent_recap_roles_stay_inside_the_v2_bands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "glossary_pacing_curves_enabled", True)
    videos, stills = _year()
    plan = _plan(videos, stills, recap_highlights=HIGHLIGHTS)
    cuts = plan.snapshot.fast_cuts or []
    assert 1.5 - 1e-3 <= cuts[0].output_duration_s <= 2.5 + 1e-3
    assert 2.0 - 1e-3 <= cuts[-1].output_duration_s <= 2.5 + 1e-3
    highlight_ids = set(plan.recap_receipt["highlight_ids"])
    for cut in cuts[1:-1]:
        if cut.media_id in highlight_ids:
            assert 1.2 - 1e-3 <= cut.output_duration_s <= 1.8 + 1e-3
        else:
            assert 0.22 - 1e-3 <= cut.output_duration_s <= 0.45 + 1e-3
        assert cut.output_duration_s + 1e-9 >= 0.2
        assert cut.transition == "none"
    kinds = {ref.kind for ref in plan.snapshot.media}
    assert kinds == {"image", "video"}
    compiled = compile_execution_plan(plan.guided_edit(), track=None)
    assert all(moment.get("image_motion") in (None,) for moment in compiled["story_timeline"])
    texts = compiled["text_elements"]
    title = next(row for row in texts if row["text"] == "2026" and row["size_px"] == 132)
    subtitle = next(row for row in texts if row["text"] == "recap" and row["size_px"] == 56)
    assert title["font_family"] == "DM Serif Display"
    assert subtitle["font_family"] == "DM Serif Display"
    assert all(row.get("shadow_enabled") is False for row in texts)
    assert all(row.get("stroke_width") == 0 for row in texts)
    assert all(row.get("color") == "#FFFFFF" for row in texts)
    assert all(row.get("background_color") in (None, "") for row in texts)
    assert all("Fraunces" not in str(row.get("font_family")) for row in texts)
    assert all("Inter" not in str(row.get("font_family")) for row in texts)
    assert all(row.get("effect") == "static" for row in texts)
    months = [row for row in texts if row["text"] in {"JANUARY", "APRIL", "AUGUST"}]
    assert months
    assert all(row["size_px"] == 44 and row["x_frac"] == 0.08 for row in months)
    assert all(row["font_family"] == "Geist Mono" for row in months)
    assert all(row.get("letter_spacing") == 0.08 for row in months)
    callouts = [
        row
        for row in texts
        if row["text"] in {"Fenerbahçe match", "Bodrum summer", "birthday cake"}
    ]
    assert callouts
    assert all(row["size_px"] == 64 and row["y_frac"] == 0.72 for row in callouts)
    assert all(row["font_family"] == "Host Grotesk" for row in callouts)

    burned = build_overlays_from_text_elements(
        coerce_text_elements(texts) or [],
        video_duration_s=float(compiled.get("resolved_duration_s") or 10.0),
        independent_box_alignment=True,
    )
    burned_title = next(row for row in burned if row.get("text") == "2026")
    burned_month = next(row for row in burned if row.get("text") == "JANUARY")
    burned_callout = next(row for row in burned if row.get("text") == "Fenerbahçe match")
    assert burned_title["font_family"] == "DM Serif Display"
    assert burned_title["position_y_frac"] == pytest.approx(0.16)
    assert burned_month["font_family"] == "Geist Mono"
    assert burned_month["text_anchor"] == "left"
    assert burned_month["position_x_frac"] == pytest.approx(0.08)
    assert burned_month["position_y_frac"] == pytest.approx(0.12)
    assert burned_month.get("letter_spacing") == 0.08
    assert burned_callout["font_family"] == "Host Grotesk"
    assert burned_callout["position_y_frac"] == pytest.approx(0.72)


def test_song_recap_uses_half_beats_and_the_recap_curve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "glossary_pacing_curves_enabled", True)
    beats = [i * 0.5 for i in range(120)]
    grid = half_beat_grid(beats)
    assert 0.25 in grid
    videos, stills = _year()
    plan = plan_unified_montage(
        videos,
        BriefView(),
        strategy={
            "montage_mode": "recap_2026",
            "edit_format": "montage",
            "recap_highlights": HIGHLIGHTS,
        },
        visuals=stills,
        song_duration_s=40.0,
        song_plan_item_id="song-1",
        song_generation=1,
        song_beats=beats,
    )
    assert plan.glossary_receipt.get("pacing_curve") == "recap_2026"
    highlight_ids = set(plan.recap_receipt["highlight_ids"])
    for cut in (plan.snapshot.fast_cuts or [])[1:-1]:
        if cut.media_id not in highlight_ids:
            assert 0.2 - 1e-3 <= cut.output_duration_s <= 0.45 + 1e-3


def test_curve_selects_recap_ahead_of_labels_and_song() -> None:
    curve, skip = select_pacing_curve(
        enabled=True,
        n=12,
        song=True,
        creator_pace=False,
        creator_length=False,
        approved_windows=False,
        holds=False,
        labels=True,
        cadence=False,
        story=False,
        spoken=False,
        freezes=False,
        clip_speed=False,
        explicit_burst=False,
        recap=True,
        recap_creator_labels=False,
    )
    assert curve == "recap_2026" and skip is None


def test_chronological_and_event_highlight_submodes() -> None:
    videos, stills = _year()
    chrono = _plan(videos, stills)
    assert chrono.recap_receipt["submode"] == "chronological"
    assert chrono.ordering_basis == "capture_time"
    months = [label.text for label in chrono.snapshot.clip_labels or []]
    assert "JANUARY" in months
    undated_videos = [_item(i, month=None) for i in range(8)]
    event = _plan(undated_videos)
    assert event.recap_receipt["submode"] == "event_highlight"
    assert not event.snapshot.clip_labels
    only = _plan(videos, stills, recap_highlights_only=True)
    assert only.recap_receipt["submode"] == "event_highlight"


def test_month_names_and_callout_trim() -> None:
    assert month_name(2, "tr") == "Şubat"
    assert month_name(3, "de") == "März"
    assert month_ticker(2, "tr") == "ŞUBAT"
    assert month_ticker(4, "tr") == "NİSAN"
    assert month_ticker(4, "tr") != "Nisan".upper()
    assert month_ticker(6, "tr") == "HAZİRAN"
    assert month_ticker(8, "tr") == "AĞUSTOS"
    assert month_ticker(10, "tr") == "EKİM"
    assert month_ticker(1, "en") == "JANUARY"
    assert month_ticker(3, "de") == "MÄRZ"
    assert trim_callout("Going to the Fenerbahçe match") == "Fenerbahçe match"
    assert len(trim_callout("Going to the Fenerbahçe match")) <= 28


def test_question_answer_skip_and_free_text() -> None:
    cap = ChoiceCapability(
        creator_request="make a 2026 recap",
        recap_footage=[
            RecapCandidate("p1", "Fenerbahçe match", ("c3",), 4),
            RecapCandidate("p2", "Bodrum summer", ("c7",), 8),
        ],
    )
    choice = recap_highlights_choice(
        {"montage_mode": "recap_2026", "edit_format": "montage"}, None, cap
    )
    assert choice is not None
    assert choice.kind == "recap_highlights"
    events = [
        (
            "assistant",
            {
                "choice_question": {
                    "kind": "recap_highlights",
                    "question_id": "q1",
                    "options": [
                        {"key": "p1", "label": "Fenerbahçe match"},
                        {"key": "kria", "label": "You decide"},
                    ],
                }
            },
        ),
        ("user", {"choice_selection": {"question_id": "q1", "option_key": "p1"}}),
    ]
    tapped = recap_highlights_answer(events)
    assert tapped is not None and tapped["detail"]["highlights"][0]["source"] == "tapped"
    typed = recap_highlights_answer(
        [
            events[0],
            (
                "user",
                {
                    "choice_selection": {
                        "question_id": "q1",
                        "free_text": "going to the Fenerbahçe match was a highlight",
                    }
                },
            ),
        ]
    )
    assert typed is not None and typed["detail"]["highlights"]
    skipped = recap_highlights_answer(
        [events[0], ("user", {"choice_selection": {"question_id": "q1", "option_key": "kria"}})]
    )
    assert skipped is not None and skipped["detail"]["skipped"] is True
    rows, skip = confirmed_from_strategy({"choice_answers": [skipped]})
    assert rows == [] and skip is True
    videos, stills = _year()
    skip_plan = _plan(videos, stills, choice_answers=[skipped])
    assert skip_plan.recap_receipt["callouts"] == {}
    assert skip_plan.recap_receipt["ai_breathers"]
    assert len(skip_plan.recap_receipt["ai_breathers"]) <= 3


def test_flag_off_keeps_text_order_and_question(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "glossary_pacing_curves_enabled", False)
    videos, stills = _year()
    plan = _plan(videos, stills, recap_highlights=HIGHLIGHTS)
    assert plan.snapshot.montage_mode == "recap_2026"
    assert plan.snapshot.opening_title == "2026"
    assert plan.ordering_basis == "capture_time"
    assert plan.glossary_receipt.get("skip_reason") == "flag_off"


def test_thinning_receipts_dropped_ids() -> None:
    clips = [_item(i, month=(i % 12) + 1) for i in range(90)]
    plan = _plan(clips, recap_highlights=[{"id": "a", "label": "day 3", "source": "tapped"}])
    assert len(plan.clip_ids) <= 80
    assert plan.recap_receipt["dropped_ids"]
    assert set(plan.recap_receipt["dropped_ids"]).isdisjoint(plan.clip_ids)


def test_disclosures_en_tr_de() -> None:
    assert "2026 recap" in disclosure_line("en", "chronological")
    assert "month by month" in disclosure_line("en", "chronological")
    assert "2026 özeti" in disclosure_line("tr", "chronological")
    assert "Rückblick" in disclosure_line("de", "event_highlight")
    videos, stills = _year()
    with reply_language_for("tr"):
        plan = _plan(videos, stills)
        assert plan.snapshot.recap_subtitle == "özetim"
        texts = [label.text for label in plan.snapshot.clip_labels or []]
        assert any(name in texts for name in ("OCAK", "ŞUBAT", "MART"))
        compiled = compile_execution_plan(plan.guided_edit(), track=None)
        ticker = [
            row for row in compiled["text_elements"] if row.get("font_family") == "Geist Mono"
        ]
        assert ticker
        assert all(
            row["text"] in {month_ticker(month, "tr") for month in range(1, 13)} for row in ticker
        )
        assert "NİSAN" in {row["text"] for row in ticker} or "ŞUBAT" in {
            row["text"] for row in ticker
        }
        assert "NISAN" not in {row["text"] for row in ticker}
        assert {month_ticker(month, "tr") for month in range(1, 13)} == {
            "OCAK",
            "ŞUBAT",
            "MART",
            "NİSAN",
            "MAYIS",
            "HAZİRAN",
            "TEMMUZ",
            "AĞUSTOS",
            "EYLÜL",
            "EKİM",
            "KASIM",
            "ARALIK",
        }
        assert month_name(4, "tr").upper() == "NISAN"
        assert month_ticker(4, "tr") != month_name(4, "tr").upper()


def test_receipt_stamps_mode_and_highlights() -> None:
    videos, stills = _year()
    plan = _plan(videos, stills, recap_highlights=HIGHLIGHTS)
    record = plan.record()
    assert record["glossary"]
    assert record["recap"]["mode"] == "recap_2026"
    assert record["recap"]["confirmed_highlights"]
    assert record["recap"]["fade_out_s"] == 1.5
    assert plan.snapshot.recap_fade_out_s == 1.5
    assert plan.snapshot.recap_callouts


def test_best_moment_window_cuts_in_early() -> None:
    videos, stills = _year()
    plan = _plan(videos, stills, recap_highlights=HIGHLIGHTS)
    video = next(
        cut
        for cut in plan.snapshot.fast_cuts or []
        if cut.media_id.startswith("c") and cut.output_duration_s < 1.0
    )
    # Peak sits near 1.5s; recap cuts in about two frames early.
    assert video.source_start_s == pytest.approx(1.5 - 2 / 30, abs=0.02)


def test_callouts_keep_their_clip_when_answers_are_out_of_timeline_order() -> None:
    videos, stills = _year()
    plan = _plan(videos, stills, recap_highlights=list(reversed(HIGHLIGHTS)))
    summaries = {
        clip.media_id: str((clip.analysis or {}).get("summary") or "")
        for clip in (*videos, *stills)
    }
    callouts = plan.recap_receipt["callouts"]
    assert callouts
    for media_id, text in callouts.items():
        assert text == trim_callout(summaries[media_id])
    assert set(callouts.values()) == {row["label"] for row in HIGHLIGHTS}


def test_spaced_highlight_keeps_its_own_callout() -> None:
    clips = [
        _item(0, month=1, summary="opening walk"),
        _item(1, month=2, summary="alpha party", hook=9.0),
        _item(2, month=2, summary="beta dinner", hook=8.0),
        _item(3, month=3, summary="quiet street"),
        _item(4, month=4, summary="quiet park"),
        _item(5, month=5, summary="gamma trip", hook=9.0),
        _item(6, month=6, summary="closing night"),
    ]
    answers = [
        {"id": "g", "label": "gamma trip", "source": "tapped"},
        {"id": "b", "label": "beta dinner", "source": "tapped"},
        {"id": "a", "label": "alpha party", "source": "tapped"},
    ]
    plan = _plan(clips, recap_highlights=answers)
    callouts = plan.recap_receipt["callouts"]
    highlight_ids = plan.recap_receipt["highlight_ids"]
    assert "c5" in highlight_ids
    assert callouts["c5"] == "gamma trip"
    assert "c1" not in highlight_ids
    assert "c1" not in callouts
    assert callouts.get("c2") == "beta dinner"
    assert "alpha party" not in callouts.values()
    assert callouts["c2"] != "gamma trip"
    assert callouts["c5"] != "beta dinner"


def test_unmatched_highlights_label_no_clip_and_are_receipted() -> None:
    videos, stills = _year()
    unmatched = [
        {"id": "x", "label": "northern lights", "source": "typed"},
        {"id": "y", "label": "desert crossing", "source": "typed"},
    ]
    plan = _plan(videos, stills, recap_highlights=[*unmatched, HIGHLIGHTS[0]])
    callouts = plan.recap_receipt["callouts"]
    assert "northern lights" not in callouts.values()
    assert "desert crossing" not in callouts.values()
    body_ids = list(plan.clip_ids[1:-1])
    assert body_ids
    assert callouts.get(body_ids[0]) not in {"northern lights", "desert crossing"}
    recorded = plan.recap_receipt["unmatched_highlights"]
    assert {row["label"] for row in recorded} == {"northern lights", "desert crossing"}
    assert "Fenerbahçe match" in callouts.values()


def test_month_spans_get_unique_sequential_ids() -> None:
    videos, stills = _year()
    plan = _plan(videos, stills)
    compiled = compile_execution_plan(plan.guided_edit(), track=None)
    months = [
        row
        for row in compiled["text_elements"]
        if str(row["id"]).startswith("group-title-recap-month-")
    ]
    assert len(months) >= 2
    ids = [row["id"] for row in months]
    assert len(ids) == len(set(ids))
    suffixes = [int(str(row_id).rsplit("-", 1)[-1]) for row_id in ids]
    assert suffixes == list(range(1, len(suffixes) + 1))


def test_fourth_candidate_is_named_once() -> None:
    cap = ChoiceCapability(
        creator_request="make a 2026 recap",
        recap_footage=[
            RecapCandidate("p1", "Fenerbahçe match", ("c3",), 4),
            RecapCandidate("p2", "Bodrum summer", ("c7",), 8),
            RecapCandidate("p3", "birthday cake", ("c10",), 10),
            RecapCandidate("p4", "New Year dinner", ("c1",), 1),
        ],
    )
    choice = recap_highlights_choice(
        {"montage_mode": "recap_2026", "edit_format": "montage"}, None, cap
    )
    assert choice is not None
    assert choice.intro.count("New Year dinner") == 1
    assert "Fenerbahçe match · Bodrum summer · birthday cake · New Year dinner" in choice.intro


def test_recap_floor_stays_off_the_shared_shot_commitment() -> None:
    assert FLOOR_S == 0.2
    assert MIN_VIDEO_CUT_S == 0.4
    CompositionCommitments(voice_picture="hidden", min_shot_s=0.4)
    with pytest.raises(ValidationError):
        CompositionCommitments(voice_picture="hidden", min_shot_s=0.2)


def test_e5_fonts_cover_turkish_recap_glyphs() -> None:
    from pathlib import Path

    from fontTools.ttLib import TTFont

    fonts = Path(__file__).resolve().parents[2] / "assets" / "fonts"
    needed = "ŞĞÜÖÇİışğüöçŞUBATNİSANAĞUSTOSEKİM"
    for name in (
        "DMSerifDisplay-Regular.ttf",
        "HostGrotesk-SemiBold.ttf",
        "GeistMono-Medium.ttf",
    ):
        cmap = TTFont(fonts / name).getBestCmap()
        missing = [char for char in needed if ord(char) not in cmap]
        assert missing == [], f"{name} missing {missing}"
