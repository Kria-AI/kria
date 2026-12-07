"""KRI-1757: a plain colour asked for in chat replaces a paused background movie, end to end.

A creator who paused the background while recording gets a take-length movie (KRI-1752). After a
speech cut the worker lays it as one window per kept stretch, every one naming the fill's own
media, and the editor document does not mark them. Chat's ``set_background_color`` copied every
window onto the colour, so the movie still played over the colour for the whole take.

The lane here is laid by the real worker code (`remap_lanes_for_cut` over a cut), compiled and
pinned, projected into the editor document, then sent through the real snapshot -> parser ->
compile -> editor Save -> recompiled recipe chain with nothing stubbed but the model's JSON.

Failure modes pinned here:

 1. the colour keeps the movie's stretches, so the movie still shows over the colour (the bug);
 2. the colour drops a window the creator placed (a photo between the stretches);
 3. without the approved strategy's ``take_synced`` mark (or with it naming another video, or on
    a job with no strategy at all) a window of the fill's own video is dropped: a chat sequence
    whose first picture is the fill's video keeps it (KRI-1173 contract);
 4. the strategy spells the id ``asset-<id>`` and the document the bare id, so the movie is not
    recognised;
 5. an earlier op of the same reply (the corner) rebuilds the document and the stretches come
    back with it, or the corner is lost;
 6. the Save or the recompiled recipe still names or pins the movie;
 7. a photo or video asked for instead leaves the stretches behind;
 8. any of the above changes once the per-part layout gate (KRI-1558) is open, where a lane whose
    windows tile the video can be read as a lane made of bars (KRI-1658).

After a Save and a reopen (Tadic's review of #2559 + #2563 + #2687, 2026-12-06):

 9. the Save keeps the colour, but the edit opened again (the lane rebuilt from the pinned phone
    recipe alone) brings the movie's stretches back, or loses the photo;
10. chat, on the reopened edit, still sees the movie or a lane made of bars, so the next ask
    (a corner) puts the stretches back or asks where the colour should go;
11. that second Save draws or pins the movie again;
12. the check cannot tell: Saving the old result (the colour with the stretches kept) passes it.
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.pipeline.phone_subtitled_lanes import (
    PhoneSubtitledLanes,
    SubtitledBackgroundWindow,
    remap_lanes_for_cut,
)
from app.pipeline.silence_cut import CutPlan, Removal
from app.services.kria_editor_ops import compile_editor_ops
from app.services.phone_speaker_background import background_pin_requests
from tests.pipeline.test_phone_subtitled_plan import _pool_video_visual
from tests.routes import test_phone_subtitled_editor_commit as editor_commit
from tests.routes.test_background_bars_chat_ops import _reopened, editor_save
from tests.routes.test_speaker_background_chat_ops import (
    PHOTO,
    _base,
    _commit,
    _open_colour,
    _open_windows,
    _parse,
    _recipe,
    _snapshot,
)
from tests.routes.test_speaker_background_editor import _background, _variant, background_job

# An 11.5 s take cut to the 10 s edit the harness compiles: silence at the head and at 4-5 s, so
# the stretches tile the whole edit as they do on a real render.
CUT = CutPlan(
    keep_segments=[(0.5, 4.0), (5.0, 11.5)],
    removed=[Removal(0.0, 0.5, "silence"), Removal(4.0, 5.0, "silence")],
    time_saved_s=1.5,
)
# The take-length movie the phone baked from the creator's pauses (as long as the take).
MOVIE = _pool_video_visual(media_id="movie-1", gcs_path="users/owner/plan/item/pool/movie-1.mov")
MOVIE = MOVIE.model_copy(update={"duration_s": 11.5})
POOL = [
    {"id": PHOTO.media_id, "kind": "image", "label": "beach.jpg"},
    {"id": MOVIE.media_id, "kind": "video", "label": "paused.mp4", "duration_s": 11.5},
]
# The photo the creator placed at 6-7 s of the take (4.5-5.5 s once cut).
PHOTO_WINDOW = SubtitledBackgroundWindow(
    media_id=PHOTO.media_id,
    gcs_path=PHOTO.gcs_path,
    generation=PHOTO.generation,
    kind="image",
    source_start_s=0.0,
    start_s=6.0,
    end_s=7.0,
)
MARKED = {
    "creator_strategy": {"background_media": {"media_id": "asset-movie-1", "take_synced": True}}
}


def _laid_background():
    """The fill as the worker leaves it after the cut: the movie, its stretches, the photo."""
    lanes, dropped = remap_lanes_for_cut(
        PhoneSubtitledLanes(
            background=_background(MOVIE, take_synced=True, windows=(PHOTO_WINDOW,))
        ),
        CUT,
        background_media_s=11.5,
    )
    assert dropped == frozenset()
    return lanes.background


def _job(monkeypatch, *, all_candidates=MARKED, sections: bool = False):
    # The windows token is verified when the recipe is compiled, as on the render that laid them.
    monkeypatch.setattr(
        editor_commit,
        "_VERIFIED_FEATURES",
        [*editor_commit._VERIFIED_FEATURES, "speakerBackgroundWindows"],
    )
    job = background_job(monkeypatch, background=_laid_background(), pinned=(PHOTO, MOVIE))
    job.assembly_plan["variants"][0]["output_url"] = "https://storage.example/out.mp4"
    job.all_candidates = all_candidates
    _open_windows(monkeypatch)
    _open_colour(monkeypatch)
    if sections:
        monkeypatch.setattr(settings, "speaker_sections_enabled", True)
        monkeypatch.setattr(
            settings,
            "phone_render_verified_features",
            [*settings.phone_render_verified_features, "speakerSections"],
        )
    return job


def _windows(document):
    return [
        (w["media_id"], round(w["start_s"], 3), round(w["end_s"], 3))
        for w in document.get("windows") or ()
    ]


def _document(compiled):
    return compiled.payload.speaker_background.model_dump(exclude_none=True)


def _ask(job, *raw_ops):
    base = _base(job)
    snapshot = _snapshot(job, base, pool=POOL)
    ops, state = _parse(snapshot, *raw_ops)
    assert None not in ops, state.rejection_reasons
    return snapshot, compile_editor_ops(job, base, ops)


@pytest.mark.parametrize("sections", [False, True], ids=["sections_closed", "sections_open"])
def test_a_colour_asked_in_chat_replaces_the_paused_background_movie(monkeypatch, sections):
    job = _job(monkeypatch, sections=sections)
    snapshot, compiled = _ask(job, {"op": "set_background_color", "color": "white"})

    # The precondition: what chat sees is the movie and its stretches around the photo.
    assert snapshot["background"]["current"]["media_id"] == MOVIE.media_id
    assert _windows(snapshot["background"]) == [
        (MOVIE.media_id, 0.0, 3.5),
        (MOVIE.media_id, 3.5, 4.5),
        (PHOTO.media_id, 4.5, 5.5),
        (MOVIE.media_id, 5.5, 10.0),
    ]
    assert snapshot["background"].get("sections_available", False) is sections

    assert compiled.changes == ["Put a plain #FFFFFF background behind you"]
    assert _document(compiled) == {
        "kind": "color",
        "color": "#FFFFFF",
        "windows": [
            {
                "media_id": PHOTO.media_id,
                "kind": "image",
                "source_start_s": 0.0,
                "start_s": 4.5,
                "end_s": 5.5,
            }
        ],
    }

    _commit(job, compiled)
    layer = _recipe(job).speaker_background
    assert layer.uses_color and layer.color == "#FFFFFF"
    assert [(w.asset_id, w.start, w.end) for w in layer.windows] == [
        (f"visual-{PHOTO.media_id}", 4.5, 5.5)
    ]
    # Only the photo is pinned for the Save; the movie is not downloaded again.
    assert background_pin_requests(job, "subtitled", compiled.payload) == [
        (PHOTO.media_id, "image")
    ]


def test_the_corner_asked_first_in_the_same_reply_stays_and_the_movie_still_goes(monkeypatch):
    job = _job(monkeypatch)
    _snapshot_, compiled = _ask(
        job,
        {"op": "set_speaker_frame", "preset": "small_bottom_right"},
        {"op": "set_background_color", "color": "green"},
    )

    document = _document(compiled)
    assert document["kind"] == "color" and document["color"] == "#00FF00"
    assert _windows(document) == [(PHOTO.media_id, 4.5, 5.5)]
    assert document["speaker_frame"]["x_fraction"] == 0.76


@pytest.mark.parametrize(
    "all_candidates",
    [
        None,
        {},
        {"creator_strategy": {"background_media": {"media_id": "asset-movie-1"}}},
        {
            "creator_strategy": {
                "background_media": {"media_id": "asset-movie-1", "take_synced": False}
            }
        },
        {
            "creator_strategy": {
                "background_media": {"media_id": "asset-other", "take_synced": True}
            }
        },
        {"creator_strategy": {"background_media": {"color": "#FFFFFF"}}},
        {"creator_strategy": "garbage"},
    ],
    ids=[
        "no_candidates",
        "no_strategy",
        "no_mark",
        "mark_false",
        "other_video",
        "colour",
        "garbage",
    ],
)
def test_without_the_mark_on_this_video_every_window_stays(monkeypatch, all_candidates):
    # The same document shape as a chat sequence whose first picture is the fill's own video.
    job = _job(monkeypatch, all_candidates=all_candidates)
    _snapshot_, compiled = _ask(job, {"op": "set_background_color", "color": "white"})

    assert _windows(_document(compiled)) == [
        (MOVIE.media_id, 0.0, 3.5),
        (MOVIE.media_id, 3.5, 4.5),
        (PHOTO.media_id, 4.5, 5.5),
        (MOVIE.media_id, 5.5, 10.0),
    ]


def assert_the_colour_replaced_the_movie(job, colour: str = "#FFFFFF") -> None:
    """The colour, with only the photo she placed on it, everywhere a Save leaves the background:
    the saved lane, the lane the editor rebuilds when the edit is opened again, and what the phone
    recipe draws."""
    for where, lane in (
        ("saved", _variant(job)["speaker_background"]),
        ("reopened", _reopened(job)),
    ):
        assert (lane.get("kind"), lane.get("color")) == ("color", colour), (where, lane)
        assert _windows(lane) == [(PHOTO.media_id, 4.5, 5.5)], f"the movie still shows ({where})"
    layer = _recipe(job).speaker_background
    assert layer.uses_color and layer.color == colour and layer.asset_id is None
    assert [(w.asset_id, w.start, w.end) for w in layer.windows] == [
        (f"visual-{PHOTO.media_id}", 4.5, 5.5)
    ], "the movie still shows (phone recipe)"


@pytest.mark.parametrize("sections", [False, True], ids=["sections_closed", "sections_open"])
def test_the_colour_still_replaces_the_movie_after_a_save_a_reopen_and_another_ask(
    monkeypatch, sections
):
    job = _job(monkeypatch, sections=sections)
    # 1. Chat: "make the background white", then the real Save.
    _snapshot_, compiled = _ask(job, {"op": "set_background_color", "color": "white"})
    _commit(job, compiled)
    # 2. Opened again: the colour, the photo, and no piece of the movie.
    assert_the_colour_replaced_the_movie(job)
    # 3. What chat sees on the reopened edit: a plain colour, not the movie nor a lane of bars.
    snapshot, compiled = _ask(job, {"op": "set_speaker_frame", "preset": "small_bottom_right"})
    background = snapshot["background"]
    assert background["current"]["kind"] == "color", background["current"]
    assert _windows(background) == [(PHOTO.media_id, 4.5, 5.5)]
    assert "fill_hidden" not in background
    # 4. A separate ask on the reopened edit, Saved: the movie stays gone, the corner is done.
    assert compiled.payload.speaker_background.speaker_frame.x_fraction == 0.76
    assert background_pin_requests(job, "subtitled", compiled.payload) == [
        (PHOTO.media_id, "image")
    ]
    _commit(job, compiled)
    assert_the_colour_replaced_the_movie(job)
    assert _variant(job)["speaker_background"]["speaker_frame"]["x_fraction"] == 0.76


def test_the_check_notices_a_save_that_kept_the_movie(monkeypatch):
    """The negative control of the flow above: the colour Saved the way chat wrote it before this
    fix (every window kept, the movie's stretches too) fails the same check."""
    job = _job(monkeypatch)
    opened = _reopened(job)
    assert {w["media_id"] for w in opened["windows"]} == {MOVIE.media_id, PHOTO.media_id}
    editor_save(job, {"kind": "color", "color": "#FFFFFF", "windows": opened["windows"]})
    assert _windows(_variant(job)["speaker_background"]).count((PHOTO.media_id, 4.5, 5.5)) == 1
    with pytest.raises(AssertionError, match="the movie still shows"):
        assert_the_colour_replaced_the_movie(job)


def test_a_photo_asked_instead_leaves_no_piece_of_the_movie(monkeypatch):
    job = _job(monkeypatch)
    _snapshot_, compiled = _ask(job, {"op": "set_background", "asset_id": PHOTO.media_id})

    assert _document(compiled) == {
        "media_id": PHOTO.media_id,
        "kind": "image",
        "source_start_s": 0.0,
    }
    _commit(job, compiled)
    layer = _recipe(job).speaker_background
    assert layer.asset_id == f"visual-{PHOTO.media_id}" and not layer.windows
