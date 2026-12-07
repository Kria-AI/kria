"""KRI-1782: a full-line karaoke caption keeps a very wide word inside the frame.

At large caption sizes the phone recipe drew a word wider than the video at full size
(`portable_text_layout._compile_karaoke_overlay`), so it ran off both screen edges, while the
iPhone editor (`AuthoredTextLayout.compileHighlightedWords`, KRI-1192) shrinks the whole cue.
The recipe now applies the iPhone's rule; `tests/fixtures/kri1782_karaoke_fit.json` is asserted
here and by KriaMediaEngine `HighlightedWordsFitTests`.

Ways this can fail, written before the code:
1. The cue still draws at the asked size and its wide word leaves the frame.
2. The fit triggers on a cue whose words all fit the box, so ordinary captions shrink.
3. The server picks a different size from the iPhone (step rule, box vs frame room, hinted
   Linux widths, trigger measured at another size).
4. Words of one cue end up at different sizes, or rows are re-broken at the new size.
5. A token too wide even at 24 px is cut, dropped or throws.
6. Positions are computed at the old size, so words overlap or drift off the anchor.
7. Highlight timing (`karaoke.starts`, active-only) changes.

Regenerate the fixture (only when the rule changes), from ``src/apps/api`` with the
`tests/conftest.py` env defaults (STORAGE_BUCKET, DATABASE_URL) and ``PYTHONPATH=$PWD``:
``python -m tests.pipeline.test_phone_karaoke_frame_fit``.
"""

import json
from pathlib import Path

import pytest

from app.pipeline import portable_text_layout
from app.pipeline.phone_captions import PhoneCaptionLook, caption_ink_box, compile_caption_layers
from tests.pipeline.test_phone_captions import (
    _WIDE_CAPTIONS,
    _assert_shows_whole_cue,
    _cues,
    _line_texts,
    _look,
)

pytestmark = pytest.mark.journey("kri-548-caption-watermark")

_FIXTURE = Path(__file__).parents[1] / "fixtures" / "kri1782_karaoke_fit.json"
_FAMILIES = {
    "Anybody": "Anybody-ExpandedExtraBold.ttf",
    "TikTok Sans": "TikTokSans-Regular.ttf",
    "Inter": "Inter-Bold.ttf",
    "Montserrat Bold": "Montserrat-Bold.ttf",
}
_TEXTS = [
    "that was unbelievable today",
    "Bundesverfassungsgericht entscheidet heute",
    "Üçüncü durak Yeldeğirmeni'nde.",
]
_URL = "https://example.com/" + "a-very-long-path-segment/" * 12


def _typeface(family: str):
    from app.pipeline import text_overlay_skia as cloud

    return cloud._resolve_typeface_for_overlay({"font_family": family}).typeface


def _one_cue(text: str, family: str, size: int, box: float | None, **look) -> object:
    """One timed cue, high on the frame (clear of the Kria mark), as a full-line sweep."""
    words = text.split()
    cue = {
        "text": text,
        "start_s": 0.0,
        "end_s": 0.5 * len(words),
        "words": [
            {"text": word, "start_s": 0.5 * i, "end_s": 0.5 * (i + 1)}
            for i, word in enumerate(words)
        ],
    }
    caption_look = PhoneCaptionLook(
        position_y_frac=0.4,
        font_family=family,
        text_size_px=size,
        max_width_frac=box,
        **look,
    )
    (layer,) = compile_caption_layers(
        [cue], canvas_width=1080, canvas_height=1920, style="word", look=caption_look
    )
    assert layer.effect == "karaoke-line"
    assert [run.text for run in layer.runs] == words
    return layer


def _sizes(layer) -> set[float]:
    return {run.font_size for run in layer.runs}


@pytest.mark.parametrize("family", list(_FAMILIES))
def test_a_wide_word_in_a_full_line_caption_never_leaves_the_frame(family):
    """The report: KRI-1779's corpus at every size up to 240, the sweep (highlight unset) and
    the highlighted look on a build without one-word layers, where the cue sits by default and
    where the cloud face ladder puts it. No ink past either frame edge, every word shown once,
    in order, over its own cue window, one size per cue."""
    typeface = _typeface(family)
    cues = _cues(_WIDE_CAPTIONS, words=True)
    for size in (120, 160, 200, 240):
        for y_frac in (0.62, 0.8):
            for highlight in (None, True):
                look = _look(
                    y_frac, font_family=family, text_size_px=size, highlight_spoken_word=highlight
                )
                layers = compile_caption_layers(
                    cues, canvas_width=1080, canvas_height=1920, style="word", look=look
                )
                label = (size, y_frac, highlight)
                assert {layer.effect for layer in layers} == {"karaoke-line"}, label
                for layer in layers:
                    assert len(_sizes(layer)) == 1, (label, layer.id)
                    for run in layer.runs:
                        left, _, right, _ = caption_ink_box(run, typeface)
                        assert left >= 0 and right <= 1080, (label, run.text, left, right)
                for cue in cues:
                    _assert_shows_whole_cue(layers, cue)


def test_karaoke_sizes_match_the_ios_parity_fixture():
    """The phone recipe picks the size the iPhone editor draws (`compileHighlightedWords`)."""
    fit = json.loads(_FIXTURE.read_text())
    assert fit["canvas"] == [1080, 1920]
    shrunk = kept = 0
    for case in fit["cases"]:
        layer = _one_cue(case["text"], case["font_family"], case["size_px"], case["max_width_frac"])
        assert _sizes(layer) == {case["font_size"]}, case
        shrunk += case["font_size"] < case["size_px"]
        kept += case["font_size"] == case["size_px"]
    # The fixture exercises both sides of the rule, and the 24 px floor.
    assert shrunk > 20 and kept > 20
    assert any(case["font_size"] == 24 for case in fit["cases"])


def test_a_word_wider_than_the_box_but_inside_the_frame_keeps_the_asked_size():
    """Only a word that would leave the frame shrinks the cue: one that is merely wider than
    the box sits alone on its row at the asked size, as on the iPhone."""
    layer = _one_cue("that was unbelievable today", "TikTok Sans", 120, 0.5)
    assert _sizes(layer) == {120}
    assert "unbelievable" in _line_texts(layer)


def test_the_whole_cue_shrinks_together_and_keeps_its_rows():
    layer = _one_cue("that was unbelievable today", "Anybody", 200, 0.85)
    (size,) = _sizes(layer)
    assert size < 200
    # The rows wrapped at the asked size (`test_the_fit_changes_only_size_and_placement`).
    assert "unbelievable" in _line_texts(layer)
    lines: dict[float, list] = {}
    for run in layer.runs:
        lines.setdefault(run.baseline_y, []).append(run)
    typeface = _typeface("Anybody")
    for row in lines.values():
        inks = [caption_ink_box(run, typeface) for run in row]
        # Words of a row never overlap and the row is centred on the caption anchor.
        assert all(a[2] <= b[0] for a, b in zip(inks, inks[1:], strict=False))
        assert abs((inks[0][0] + inks[-1][2]) / 2 - layer.anchor_x) < 0.03 * size
    steps = sorted(lines)
    assert all(b - a < 1.6 * size for a, b in zip(steps, steps[1:], strict=False))


def test_a_token_too_wide_even_at_24px_stays_whole_at_24px():
    layer = _one_cue(f"see {_URL} now", "Anybody", 120, 0.9)
    assert _sizes(layer) == {24}
    assert [run.text for run in layer.runs] == ["see", _URL, "now"]


def _without_the_fit(monkeypatch):
    monkeypatch.setattr(
        portable_text_layout,
        "_karaoke_fitted_size",
        lambda words, overlay, typeface, size, canvas, shaped: size,
    )


def test_cues_whose_words_fit_the_box_compile_exactly_as_before(monkeypatch):
    """No-change case: every cue of the KRI-548 corpus at the default look and a normal custom
    size, in both karaoke looks, is byte-identical with the fit switched off."""
    cues = _cues(_WIDE_CAPTIONS, words=True)
    looks = [
        _look(0.8),
        _look(0.62, text_size_px=96),
        _look(0.8, text_size_px=72, highlight_spoken_word=True),
        _look(0.8, "left", font_family="Montserrat Bold"),
    ]
    fitted = [
        compile_caption_layers(cues, canvas_width=1080, canvas_height=1920, style="word", look=look)
        for look in looks
    ]
    _without_the_fit(monkeypatch)
    for look, after in zip(looks, fitted, strict=True):
        before = compile_caption_layers(
            cues, canvas_width=1080, canvas_height=1920, style="word", look=look
        )
        assert after == before, look


def test_the_fit_changes_only_size_and_placement(monkeypatch):
    """Same words, rows, timing and highlight; only the size and the positions it drives."""
    after = _one_cue("that was unbelievable today", "Anybody", 200, 0.85)
    _without_the_fit(monkeypatch)
    before = _one_cue("that was unbelievable today", "Anybody", 200, 0.85)
    assert after.karaoke == before.karaoke
    assert _line_texts(after) == _line_texts(before)
    assert (after.start, after.end, after.anchor_x, after.anchor_y) == (
        before.start,
        before.end,
        before.anchor_x,
        before.anchor_y,
    )
    assert _sizes(before) == {200} and _sizes(after) != {200}


def _fixture() -> dict:
    cases = []
    for family, font_file in _FAMILIES.items():
        for text in _TEXTS:
            for box in (0.5, 0.85, 0.9):
                for size in (90, 120, 160, 240, 300):
                    layer = _one_cue(text, family, size, box)
                    (fitted,) = _sizes(layer)
                    cases.append(
                        {
                            "font_family": family,
                            "font_file": font_file,
                            "text": text,
                            "size_px": size,
                            "max_width_frac": box,
                            "font_size": fitted,
                        }
                    )
    layer = _one_cue(f"see {_URL} now", "Anybody", 120, 0.9)
    cases.append(
        {
            "font_family": "Anybody",
            "font_file": _FAMILIES["Anybody"],
            "text": f"see {_URL} now",
            "size_px": 120,
            "max_width_frac": 0.9,
            "font_size": next(iter(_sizes(layer))),
        }
    )
    return {
        "_comment": (
            "KRI-1782 cross-platform parity: full-line karaoke caption sizes on a 1080x1920 "
            "canvas, centred. Only when a word is wider than the box, the whole cue steps "
            "down (min(size - 1, floor(size * 0.9))) until its widest word fits the frame "
            "room, never below min(size, 24). Asserted by "
            "tests/pipeline/test_phone_karaoke_frame_fit.py (cloud) and KriaMediaEngine "
            "HighlightedWordsFitTests (iOS). Regenerate only when that rule changes."
        ),
        "canvas": [1080, 1920],
        "cases": cases,
    }


if __name__ == "__main__":
    _FIXTURE.write_text(json.dumps(_fixture(), indent=1, ensure_ascii=False) + "\n")
