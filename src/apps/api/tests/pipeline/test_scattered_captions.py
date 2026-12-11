"""Failures: flashes, dropped words, face collisions, stale holds, or changed saved output."""

import pytest

from app.config import settings
from app.kria.editorial_looks import apply_looks, digest
from app.pipeline.phone_captions import caption_look_from_variant, compile_caption_layers
from app.pipeline.phone_text_background import HEIGHT, WIDTH
from app.services.phone_text_styling import (
    generation_caption_cues,
    generation_style_fields,
    phone_text_policy_scope,
)


def _generate(key, monkeypatch, *, blocked=False, timed=True):
    monkeypatch.setattr(settings, "caption_legibility_enabled", True)
    strategy = {"edit_format": "subtitled", "caption_style": "auto"}
    strategy["choice_answers"] = [
        {"kind": "caption_look", "option": key, "input_digest": digest("caption", strategy)}
    ]
    policy = {
        "version": 1,
        "preferences": {},
        "requested": {},
        "_environment_sampled": True,
        "_background_frames": [{"pixels": bytes(WIDTH * HEIGHT), "start_s": 0, "end_s": 12}],
        "_face_boxes": [
            {
                "start_s": 0,
                "end_s": 12,
                "box": (0, 0, 1, 1) if blocked else (0.26, 0.34, 0.74, 0.62),
            }
        ],
    }
    apply_looks(policy, strategy)
    raw = []
    for i, text in enumerate(("London, Paris, and New York.", "It took us nearly twenty years.")):
        words = text.split()
        cue = dict(text=text, start_s=4 * i, end_s=4 * i + len(words) * 0.55)
        if timed:
            cue["words"] = [
                dict(text=w, start_s=4 * i + j * 0.55, end_s=4 * i + (j + 1) * 0.55)
                for j, w in enumerate(words)
            ]
        raw.append(cue)
    with phone_text_policy_scope(policy):
        cues = generation_caption_cues(raw)
        layers = compile_caption_layers(cues, **KWARGS)
        fields = generation_style_fields()
    assert " ".join(c["text"] for c in cues) == " ".join(c["text"] for c in raw)
    return cues, layers, fields


KWARGS = dict(canvas_width=1080, canvas_height=1920, single_line=True)


@pytest.mark.parametrize("mode", ["scatter", "cascade", "headline"])
def test_speech_builds_in_place_and_survives_save(mode, monkeypatch):
    cues, layers, fields = _generate(mode, monkeypatch)
    assert len({r.font_size for layer in layers for r in layer.runs}) >= 2
    assert any(a.start < b.start < a.end == b.end for a, b in zip(layers, layers[1:]))
    assert all(abs(layer.anchor_y / 1920 - 0.48) > 0.14 for layer in layers)
    assert all(a["end_s"] <= b["start_s"] for a, b in zip(cues, cues[1:]))
    assert [layer.start for layer in layers] == [c["start_s"] for c in cues]
    from app.routes.generative_jobs import EditorCaptionAppearance

    fields["caption_editor_style"] = EditorCaptionAppearance.model_validate(
        fields["caption_editor_style"]
    ).model_dump(exclude_none=True)
    look = caption_look_from_variant(fields)
    replay = compile_caption_layers(cues, look=look, **KWARGS)
    assert [
        (layer.start, layer.end, layer.anchor_x, layer.anchor_y, layer.runs[0].font_size)
        for layer in replay
    ] == [
        (layer.start, layer.end, layer.anchor_x, layer.anchor_y, layer.runs[0].font_size)
        for layer in layers
    ]
    word = compile_caption_layers(cues, look=look, style="word", **KWARGS)
    assert all(a.end <= b.start + 0.001 for a, b in zip(word, word[1:]))


@pytest.mark.parametrize("opts", [{"blocked": True}, {"timed": False}])
def test_no_scattering_without_room_or_word_times(monkeypatch, opts):
    cues, layers, fields = _generate("scatter", monkeypatch, **opts)
    assert not fields["caption_editor_style"].get("line_overrides")
    assert all(a.end <= b.start for a, b in zip(layers, layers[1:]))


# Mixed speech can over-style filler, split unaffected lines, or lose word timing.
def test_mixed_accents_are_selective(monkeypatch):
    cues, layers, fields = _generate("mixed", monkeypatch)
    spots = fields["caption_editor_style"].get("line_overrides") or {}
    assert len(spots) == 3
    assert cues[-1]["text"] == "It took us nearly twenty years."
    assert cues[-1]["id"] not in spots
    assert layers[0].end == layers[1].end == layers[2].end
    assert layers[-1].start == 4


def test_mixed_keeps_ordinary_speech_intact():
    from app.pipeline.scattered_captions import split_phrases

    cues = []
    for index, line in enumerate(["We went for a walk.", "We saw the trees.", "We went home."]):
        words = [
            {"text": t, "start_s": index * 4 + i * 0.5, "end_s": index * 4 + i * 0.5 + 0.5}
            for i, t in enumerate(line.split())
        ]
        cues.append(
            dict(id=str(index), text=line, words=words, start_s=index * 4, end_s=words[-1]["end_s"])
        )
    assert split_phrases(cues, "mixed", 500) == (cues, [])


# A highlight should include the lead-in, stay compact, and stop at a sentence break.
def test_mixed_number_keeps_context_in_one_block(monkeypatch):
    from app.pipeline.canvas import PORTRAIT
    from app.pipeline.caption_legibility import GreyFrame
    from app.pipeline.phone_captions import PhoneCaptionLook
    from app.pipeline.scattered_captions import hold_ends, positions, split_phrases

    rows = []
    for i, line in enumerate(("That was years ago.", "We grew to more than", "200,000", "users.")):
        ts = [0, 2, 3, 3.6, 4.4]
        tokens = line.split()
        tick = (ts[i + 1] - ts[i]) / len(tokens)
        words = [
            dict(text=w, start_s=ts[i] + j * tick, end_s=ts[i] + (j + 1) * tick)
            for j, w in enumerate(tokens)
        ]
        rows.append(dict(text=line, id=str(i), start_s=ts[i], end_s=ts[i + 1], words=words))
    cues, groups = split_phrases(rows, "mixed", 500)
    assert len(groups) == 1 and 3 <= len(groups[0]) <= 4
    block = [r for r in cues if r["id"] in groups[0]]
    assert " ".join(r["text"] for r in block) == "We grew to more than 200,000 users."
    frames = [GreyFrame(bytes(WIDTH * HEIGHT), WIDTH, HEIGHT, 0, 5)]
    spots = positions(
        "mixed",
        groups,
        cues,
        frames,
        [(0.2, 0.38, 0.8, 0.77)],
        [],
        look=PhoneCaptionLook(),
        canvas=PORTRAIT,
    )
    ys = [spots[k]["position_y_frac"] for k in groups[0]]
    assert all(0 < b - a < 0.08 for a, b in zip(ys, ys[1:]))
    assert len(hold_ends(cues, spots, set())) == len(block) - 1
    spots[groups[0][-1]]["position_y_frac"] = ys[0]
    assert not hold_ends(cues, spots, set())


# A long line can be skipped wholesale or turn its last word into a flash.
def test_frequent_uses_long_timed_lines_and_keeps_a_rushed_ending_together():
    from app.pipeline.scattered_captions import word_beats

    text = "They press high up today as well"
    times = [0.0, 0.68, 1.24, 1.58, 2.24, 2.64, 2.9, 3.0]
    words = [
        dict(text=token, start_s=times[i], end_s=times[i + 1])
        for i, token in enumerate(text.split())
    ]
    cue = dict(id="a", start_s=0, end_s=3, words=words, text=text)
    rows, builds = word_beats([cue], [], 500, lane_gap=0)
    assert not builds
    assert [r["text"] for r in rows] == ["They", "press", "high", "up", "today", "as well"]
    assert [r["start_s"] for r in rows] == times[:6]
    assert [w for r in rows for w in r["words"]] == words
    assert word_beats([cue], [], 5, lane_gap=0) == ([cue], [])


# Short bursts must not invent timing, steal a highlighted line, flash very fast words,
# overrun the layer budget, or change the global Word by Word setting.
def test_word_rhythm_preserves_the_transcript_and_protected_lines():
    from app.pipeline.scattered_captions import word_beats

    def line(key, start, step):
        words = [
            dict(text=w, start_s=start + i * step, end_s=start + (i + 1) * step)
            for i, w in enumerate(["Every", "single", "day."])
        ]
        return dict(
            id=key, text="Every single day.", words=words, start_s=start, end_s=words[-1]["end_s"]
        )

    original = [
        line("a", 0, 0.35),
        line("b", 6, 0.1),
        line("c", 12, 0.4),
        line("d", 18, 0.3),
        dict(id="e", text="No word timings.", start_s=24, end_s=25),
    ]
    rows, steps = word_beats(original, [["c"]], 500)
    assert [r["text"] for r in rows] == [
        "Every",
        "single",
        "day.",
        "Every single day.",
        "Every single day.",
        "Every",
        "single",
        "day.",
        "No word timings.",
    ]
    assert [r["start_s"] for r in rows[:3]] == [w["start_s"] for w in original[0]["words"]]
    assert [r["id"] for r in rows[5:8]] == steps[0]
    assert len(set(r["id"] for r in rows)) == len(rows)
    assert word_beats(original, [["c"]], len(original)) == (original, [])


# Extra lower-lane words must preserve the alternating builds, avoid fast flashes,
# and keep the normal caption anchor even when the surrounding speech changes pace.
def test_extra_words_stay_in_the_regular_lane():
    from app.pipeline.scattered_captions import word_beats

    def cue(key, start, text, gaps):
        words = []
        cursor = start
        for token, gap in zip(text.split(), gaps, strict=True):
            words.append(dict(text=token, start_s=cursor, end_s=cursor + gap))
            cursor += gap
        return dict(id=key, start_s=start, end_s=cursor, text=text, words=words)

    speech = [
        cue("a", 0, "Take one.", [0.35, 0.4]),
        cue("b", 2, "Every video you see here", [0.32, 0.31, 0.23, 0.22, 0.26]),
        cue("c", 6, "Take two.", [0.33, 0.4]),
        cue("d", 9, "and the story goes on.", [0.16, 0.18, 0.31, 0.27, 0.36]),
    ]
    rows, steps = word_beats(speech, [], 500)
    assert steps == [["c", "c-w1"]]
    assert [c["text"] for c in rows] == [
        "Take",
        "one.",
        "Every",
        "video",
        "you",
        "see",
        "here",
        "Take",
        "two.",
        "and the",
        "story",
        "goes",
        "on.",
    ]
    assert all(c["end_s"] - c["start_s"] >= 0.195 for c in rows)
    layers = compile_caption_layers(rows, **KWARGS)
    assert len({(layer.anchor_x, layer.anchor_y) for layer in layers}) == 1
    assert all(a.end <= b.start for a, b in zip(layers, layers[1:]))


# New automatic phone takes should open on Frequent, with reversible splits.
# Explicit requests and old saved jobs must never inherit the new default.
def test_frequent_is_the_automatic_phone_default(monkeypatch):
    from app.kria.editorial_looks import default_key
    from app.routes.generative_jobs import EditorCaptionAppearance

    monkeypatch.setattr(settings, "caption_legibility_enabled", True)
    strategy = {"edit_format": "subtitled", "caption_style": "auto"}
    assert default_key("caption", strategy) == "mixed"
    stamp = {"version": 1, "requested": {}, "preferences": {}}
    apply_looks(stamp, strategy)
    assert stamp["caption_placement"] == "mixed"
    assert default_key("caption", dict(strategy, split_screen=True)) == "ink"
    cues, _, fields = _generate("mixed", monkeypatch)
    assert fields["caption_editor_style"]["rhythm"] == "frequent"
    for mode in ("alternating", "steady", "frequent"):
        assert EditorCaptionAppearance.model_validate({"rhythm": mode}).rhythm == mode
    assert EditorCaptionAppearance.model_validate({}).rhythm is None
    for key in ("sentence", "word"):
        explicit = {"requested": {}, "preferences": {}}
        apply_looks(explicit, dict(strategy, caption_style=key))
        assert "caption_placement" not in explicit


@pytest.mark.parametrize("rhythm", ["alternating", "steady", "frequent"])
def test_mixed_voiceover_saves_sequential_pieces_at_the_chosen_size(rhythm):
    from app.pipeline.phone_captions import caption_preview_build
    from app.services.client_protocol import CAPTION_PIECES_FEATURE, CAPTION_PIECES_PROTOCOL

    text = "Take a long walk along the water this evening"
    cue = {"id": "normal", "text": text, "start_s": 0, "end_s": 4}
    look = caption_look_from_variant(
        {
            "caption_size_px": 88,
            "caption_editor_style": {
                "rhythm": rhythm,
                "max_width_frac": 0.56,
                "highlight_spoken_word": False,
            },
        }
    )
    with caption_preview_build(CAPTION_PIECES_PROTOCOL, [CAPTION_PIECES_FEATURE]):
        layers = compile_caption_layers([cue], look=look, canvas_width=1080, canvas_height=1920)
    assert len(layers) >= 2
    assert all(len({r.baseline_y for r in layer.runs}) == 1 for layer in layers)
    assert all(a.end <= b.start for a, b in zip(layers, layers[1:]))
    assert " ".join(r.text for layer in layers for r in layer.runs).split() == text.split()


def test_saved_mixed_stack_crossing_the_normal_lane_displays_sequentially():
    from app.pipeline.phone_captions import caption_preview_build
    from app.services.client_protocol import CAPTION_PIECES_FEATURE, CAPTION_PIECES_PROTOCOL

    cues = [
        dict(id="a", text="This", start_s=0, end_s=0.5),
        dict(id="b", text="park", start_s=0.5, end_s=1),
    ]
    spots = {
        key: dict(scatter_group="a", position_x_frac=0.5, position_y_frac=y, size_px=70)
        for key, y in (("a", 0.68), ("b", 0.76))
    }
    with caption_preview_build(CAPTION_PIECES_PROTOCOL, [CAPTION_PIECES_FEATURE]):
        for lane, expected_end in ((0.72, 0.5), (0.3, 1.0)):
            look = caption_look_from_variant(
                {
                    "caption_editor_style": {
                        "rhythm": "frequent",
                        "position_y_frac": lane,
                        "line_overrides": spots,
                    }
                }
            )
            layers = compile_caption_layers(cues, look=look, **KWARGS)
            assert layers[0].end == expected_end
