"""Structural recap_2026 eval: disclosures, text style, and mode isolation."""

from app.pipeline.recap_2026 import disclosure_line, month_name, month_ticker, recap_ask_in_turn
from app.pipeline.unified_montage import MIN_VIDEO_CUT_S


def test_recap_eval_disclosures_and_floors() -> None:
    assert recap_ask_in_turn("make a 2026 recap")
    assert "month by month" in disclosure_line("en", "chronological")
    assert "2026 özeti" in disclosure_line("tr", "event_highlight")
    assert "Rückblick" in disclosure_line("de", "chronological")
    assert month_name(2, "tr") == "Şubat"
    assert month_ticker(2, "tr") == "ŞUBAT"
    assert month_ticker(4, "tr") == "NİSAN"
    assert month_ticker(1, "en") == "JANUARY"
    assert month_ticker(8, "de") == "AUGUST"
    assert MIN_VIDEO_CUT_S == 0.4
