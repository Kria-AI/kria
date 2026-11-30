"""KRI-810 and KRI-1042: on-screen titles, read from decoded exports.

Moved unchanged out of test_actual_export_verification.py (KRI-1670) so one test file no longer
holds seven minutes of work; the source fixtures and encoders it uses still live there.
"""

# ruff: noqa: F811 -- imported pytest fixtures

from __future__ import annotations

import copy
import json
import subprocess
import uuid

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.services import actual_export_verification as measured
from app.services.actual_export_verification import verify_actual_export
from tests.integration.test_actual_export_verification import (
    FONT,
    _single_clip,
    exports,  # noqa: F401
    ffmpeg,
    report_missing_export_evidence,  # noqa: F401
    status,
)

pytestmark = [pytest.mark.timeout(120), pytest.mark.journey("kri-492-length-ownership")]

# --- KRI-810: overlay-isolated text evidence ---
#
# Failure modes written before the verifier change (plan F3/F4/F6-F9/F12):
# - white text with a stroke and a blurred shadow over a white/high-key picture
#   merges into the background for the colour-threshold OCR view;
# - isolating the overlay must never read words that are not in the pixels:
#   a missing word, wrong casing or missing layer still fails exact copy;
# - without a decodable background the new evidence cannot accept anything.

BRIGHT_TITLE = "Ancient City of Troy"


@pytest.fixture(scope="module")
def high_key(exports):
    """Low-resolution proxy of a white sky with lit window strips and dark frames."""
    root, _, _ = exports
    path = root / "high-key.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "nullsrc=s=320x180:r=30:d=4,"
        r"geq=lum='if(lt(mod(X+N/3\,48)\,10)\,70\,if(lt(mod(X+N/3\,48)\,16)\,252\,"
        r"236-Y/12))':cb=128:cr=126,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        path,
    )
    return path


def _title_overlay(root, text):
    """Fixture-only painting: white fill, black stroke, blurred drop shadow."""
    from PIL import ImageFilter  # noqa: PLC0415

    assert FONT is not None
    font = ImageFont.truetype(str(FONT), 40)
    shadow = Image.new("L", (640, 360), 0)
    ImageDraw.Draw(shadow).text((60, 128), text, fill=160, font=font, anchor="ls")
    shadow = shadow.filter(ImageFilter.GaussianBlur(6))
    overlay = Image.new("RGBA", (640, 360), (0, 0, 0, 0))
    overlay.putalpha(shadow)
    ImageDraw.Draw(overlay).text(
        (60, 125),
        text,
        fill=(255, 255, 255, 255),
        font=font,
        anchor="ls",
        stroke_width=1,
        stroke_fill=(0, 0, 0, 230),
    )
    path = root / f"title-{uuid.uuid4()}.png"
    overlay.save(path)
    return path


def _bright_recipe(recipe):
    layer = copy.deepcopy(recipe.text_layers[0])
    layer.start, layer.end = 0, 2
    run = layer.runs[0]
    run.text, run.font_size, run.x, run.baseline_y = BRIGHT_TITLE, 40, 60, 125
    return _single_clip(recipe, start=0.5, duration=2.5, text_layers=[layer])


def _bright_export(root, source, text):
    path = root / f"{uuid.uuid4()}.mp4"
    inputs = ["-i", source]
    graph = "[0:v]trim=start=0.5:duration=2.5,setpts=PTS-STARTPTS,scale=640:360[v]"
    if text is not None:
        inputs += ["-loop", "1", "-i", _title_overlay(root, text)]
        graph += ";[v][1:v]overlay=0:0:shortest=1:enable='between(t,0,2)'[v]"
    ffmpeg(
        *inputs,
        "-filter_complex",
        graph,
        "-map",
        "[v]",
        "-t",
        "2.5",
        "-r",
        30,
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        path,
    )
    return path


@pytest.mark.parametrize(
    "rendered,expected",
    [
        (BRIGHT_TITLE, "checked"),
        ("Ancient City of", "rejected"),
        ("Ancient City of troy", "rejected"),
        ("Ancient Town of Troy", "rejected"),
        (None, "rejected"),
    ],
)
def test_white_title_over_a_high_key_picture_is_read_without_painting_the_expected_copy(
    exports, high_key, rendered, expected
):
    root, _, recipe = exports
    recipe = _bright_recipe(recipe)
    report = verify_actual_export(
        _bright_export(root, high_key, rendered), status(recipe), {"a": high_key}
    )
    assert report["status"] == expected, report
    text = [c for c in report["checks"] if c["kind"] == "text"]
    if expected == "rejected":
        assert any(c["status"] == "failed" and c["expected_visible"] for c in text), report
    else:
        assert all(c["status"] == "passed" for c in report["checks"]), report


def test_overlay_isolation_cannot_accept_text_without_a_decoded_background(
    exports, high_key, monkeypatch
):
    root, _, recipe = exports
    recipe = _bright_recipe(recipe)
    output = _bright_export(root, high_key, BRIGHT_TITLE)
    frames = measured._frames

    def no_background(*args, **kwargs):
        if kwargs.get("canvas") is not None:
            raise subprocess.CalledProcessError(1, "ffmpeg")
        return frames(*args, **kwargs)

    monkeypatch.setattr(measured, "_frames", no_background)
    report = verify_actual_export(output, status(recipe), {"a": high_key})
    assert report["status"] != "checked", report


# --- KRI-1042: copy read once per layer, glyphs shown in every visible sample ---
#
# Failure modes written before the verifier change. A correct export must pass when:
# - a white "shirt" sits behind the title's first letters in the early samples, so
#   no view reads the whole copy there (the Lisbon export, job 3daccc8c);
# - the copy contains a straight quote mark (Tesseract TSV is not CSV-quoted);
# - a short letter-like mark in the picture adds one stray token to every read;
# - a second layer replaces the first in the same place.
# A wrong export must still fail when the text is missing, has a wrong or extra
# word, appears late, sits outside its region, or is still shown (readable or not)
# after the layer ends.

PLAIN_TITLE = "Ancient City of Troy"


def _crowd_source(root, name, *, shirt=False, mark=None):
    """Dark moving texture; an optional white shirt and a static letter-like mark.

    The shirt covers the title's first letters and the read area's left border for
    source time < 2 s and from 2.55 s (export time < 1.5 s and from 2.05 s).
    """
    base = "60+25*sin(X/9+T*2)*cos(Y/13)"
    lum = (
        f"if(lt(X\\,100)*between(Y\\,40\\,170)*(lt(T\\,2)+gte(T\\,2.55))\\,245\\,{base})"
        if shirt
        else base
    )
    graph = f"nullsrc=s=640x360:r=30:d=4,geq=lum='{lum}':cb=128:cr=128,format=yuv420p"
    if mark:
        graph += f",drawtext=fontfile={FONT}:text={mark}:fontsize=30:fontcolor=white:x=560:y=103"
    path = root / f"{name}.mp4"
    ffmpeg("-f", "lavfi", "-i", graph, "-c:v", "libx264", "-preset", "fast", path)
    return path


@pytest.fixture(scope="module")
def crowd(exports):
    root, _, _ = exports
    assert FONT is not None
    return {
        "plain": _crowd_source(root, "crowd-plain"),
        "shirt": _crowd_source(root, "crowd-shirt", shirt=True),
        "marked": _crowd_source(root, "crowd-marked", mark="x"),
    }


def _plain_title(root, text, *, baseline=125):
    """Fixture-only painting: plain white fill, no stroke or shadow (as the phone draws)."""
    overlay = Image.new("RGBA", (640, 360), (0, 0, 0, 0))
    ImageDraw.Draw(overlay).text(
        (60, baseline),
        text,
        fill=(255, 255, 255, 255),
        font=ImageFont.truetype(str(FONT), 40),
        anchor="ls",
    )
    path = root / f"plain-title-{uuid.uuid4()}.png"
    overlay.save(path)
    return path


def _titled_export(root, source, titles):
    """Cut source 0.5-3.0 s and paint each (text, start, end[, baseline]) title."""
    path = root / f"{uuid.uuid4()}.mp4"
    inputs = ["-i", source]
    graph = "[0:v]trim=start=0.5:duration=2.5,setpts=PTS-STARTPTS[v0]"
    for index, (text, start, end, *baseline) in enumerate(titles, start=1):
        inputs += ["-loop", "1", "-i", _plain_title(root, text, baseline=(baseline or [125])[0])]
        graph += (
            f";[v{index - 1}][{index}:v]overlay=0:0:shortest=1:"
            f"enable='between(t,{start},{end})'[v{index}]"
        )
    ffmpeg(
        *inputs,
        "-filter_complex",
        graph,
        "-map",
        f"[v{len(titles)}]",
        "-t",
        "2.5",
        "-r",
        30,
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-pix_fmt",
        "yuv420p",
        path,
    )
    return path


def _titled_recipe(recipe, layers):
    """One clip (source 0.5-3.0 s) with each (id, copy, start, end) layer at (60, 125)."""
    template = recipe.text_layers[0]
    built = []
    for layer_id, text, start, end in layers:
        layer = copy.deepcopy(template)
        layer.id, layer.start, layer.end = layer_id, start, end
        run = layer.runs[0]
        run.text, run.font_size, run.x, run.baseline_y = text, 40, 60, 125
        built.append(layer)
    return _single_clip(recipe, start=0.5, duration=2.5, text_layers=built)


def _texts(report):
    return [c for c in report["checks"] if c["kind"] == "text"]


@pytest.mark.parametrize(
    "case,source,copy_text,titles,proof",
    [
        ("plain", "plain", PLAIN_TITLE, [(PLAIN_TITLE, 0, 2)], "copy"),
        ("shirt_behind_first_letters", "shirt", PLAIN_TITLE, [(PLAIN_TITLE, 0, 2)], "presence"),
        (
            "straight_quote",
            "plain",
            'Ancient "City" of Troy',
            [('Ancient "City" of Troy', 0, 2)],
            "copy",
        ),
        ("stray_mark", "marked", PLAIN_TITLE, [(PLAIN_TITLE, 0, 2)], "copy"),
    ],
)
def test_correct_titles_pass_when_the_copy_is_read_once_and_drawn_throughout(
    exports, crowd, case, source, copy_text, titles, proof
):
    root, _, recipe = exports
    recipe = _titled_recipe(recipe, [("title", copy_text, 0, 2)])
    output = _titled_export(root, crowd[source], titles)
    report = verify_actual_export(output, status(recipe), {"a": crowd[source]})
    (root / f"kri1042-{case}.json").write_text(json.dumps(report, indent=2))
    assert report["status"] == "checked", (case, _texts(report))
    visible = [c for c in _texts(report) if c["expected_visible"]]
    assert len(visible) == 3 and any(c["proof"] == "copy" for c in visible), visible
    assert any(c["proof"] == proof for c in visible), (case, visible)
    if case == "stray_mark":
        assert any(c["extra_tokens"] == 1 for c in visible), visible


@pytest.mark.parametrize("second", ["Ancient City of Rome", f"{PLAIN_TITLE} 2"])
def test_a_second_layer_in_the_same_place_is_not_the_first_layer_lingering(exports, crowd, second):
    """The second copy shares most words, or is the first plus one short token."""
    root, _, recipe = exports
    recipe = _titled_recipe(recipe, [("first", PLAIN_TITLE, 0, 1), ("second", second, 1, 2)])
    output = _titled_export(root, crowd["plain"], [(PLAIN_TITLE, 0, 0.99), (second, 1, 2)])
    report = verify_actual_export(output, status(recipe), {"a": crowd["plain"]})
    assert report["status"] == "checked", _texts(report)
    assert {(c["layer_id"], c["expected_visible"]) for c in _texts(report)} >= {
        ("first", False),
        ("second", False),
    }


@pytest.mark.parametrize(
    "case,source,titles,failing",
    [
        ("missing", "plain", [], "visible"),
        ("wrong_word", "plain", [("Ancient Town of Troy", 0, 2)], "visible"),
        ("extra_word", "plain", [("Ancient City of old Troy", 0, 2)], "visible"),
        ("late", "plain", [(PLAIN_TITLE, 1.4, 2)], "visible"),
        ("outside_region", "plain", [(PLAIN_TITLE, 0, 2, 300)], "visible"),
        ("lingers_readable", "plain", [(PLAIN_TITLE, 0, 2.5)], "hidden"),
        ("lingers_behind_shirt", "shirt", [(PLAIN_TITLE, 0, 2.5)], "hidden"),
    ],
)
def test_wrong_titles_still_fail_the_relaxed_text_check(
    exports, crowd, case, source, titles, failing
):
    root, _, recipe = exports
    recipe = _titled_recipe(recipe, [("title", PLAIN_TITLE, 0, 2)])
    output = _titled_export(root, crowd[source], titles)
    report = verify_actual_export(output, status(recipe), {"a": crowd[source]})
    (root / f"kri1042-negative-{case}.json").write_text(json.dumps(report, indent=2))
    assert report["status"] == "rejected", (case, _texts(report))
    assert any(
        c["status"] == "failed" and c["expected_visible"] == (failing == "visible")
        for c in _texts(report)
    ), (case, _texts(report))
