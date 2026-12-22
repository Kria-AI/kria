"""Structural recap_2026 eval: disclosures, text style, and mode isolation."""

from app.pipeline.recap_2026 import disclosure_line, month_name, recap_ask_in_turn
from app.pipeline.unified_montage import MIN_VIDEO_CUT_S


def test_recap_eval_disclosures_and_floors() -> None:
    assert recap_ask_in_turn("make a 2026 recap")
    assert "month by month" in disclosure_line("en", "chronological")
    assert "2026 özeti" in disclosure_line("tr", "event_highlight")
    assert "Rückblick" in disclosure_line("de", "chronological")
    assert month_name(2, "tr") == "Şubat"
    assert MIN_VIDEO_CUT_S == 0.4
