"""KRI-1864: a new version of a Voiceover video keeps the scenes Kria made, over the same words.

The scenes are really made and placed on a Voiceover edit (``test_scene_voiceover``'s chain: real
routes, proposer, designer, operation and render task, provider replayed). The plan of the new
version reads them from that edit, and the real Voiceover worker makes the video from a recording
that is not the same one any more: a cleanup, or a new take, rewrites its clock, so a second of
the old video says nothing, and only the words tell where a scene goes. The chat around it is the
Talking one, `test_kri1864_scenes_kept_postgres.py`.

Ways this goes wrong, written before the code:
 1. The scene sits at its old second, over other words.
 2. The creator says the words twice, and it goes to the wrong time; or it is guessed.
 3. The words are gone, or said differently, and the scene is put somewhere anyway, or vanishes
    without a word.
 4. Something else is there already, or the voice ends first, and the scene is squeezed in.
 5. The voice is turned down, or paused, under it.
 6. The scene is made again.
 7. The new version does not play the recording, and the plan still promises the scene.
 8. "When I say X, add a scene" is answered by a scene made for other words, or the scene made for
    X is not known to be for them, because X is in the recording and not in the take.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.kria import scene_remake
from app.kria.brief import BriefRequirement, CreativeBrief
from app.pipeline.transcribe import Word
from app.services import carried_scenes
from tests.kria import scene_set_chain as chain
from tests.routes.test_scene_voiceover import (  # noqa: F401 - `world` is a fixture
    _made,
    _opened,
    _row,
    _set_variant,
    world,
)

GOALS = "I scored 12 goals across the season."


async def _with_a_scene(world: Any, idea: int = 2) -> SimpleNamespace:  # noqa: F811
    """A Voiceover video whose edit shows one scene, over "I scored 12 goals across the"."""
    set_id, ideas, _ = await _opened(world, picks=[(idea, None)])
    row = _row(await _made(world, set_id, ideas[idea].id), ideas[idea].id)
    assert row.state == "ready"
    return SimpleNamespace(world=world, row=row, spent=len(world.replay.designer_payloads))


VOICEOVER = {"edit_format": "narrated_ready", "audio_strategy": "voiceover"}


def _planned(world: Any, **strategy: str) -> carried_scenes.Carried:  # noqa: F811
    """What the draft of the new version pins. ``strategy``: what it plans differently."""
    with sync_session() as db:
        found = carried_scenes.in_edit(db, world.user_id, world.item_id)
    return scene_remake.planned(found, {}, {**VOICEOVER, **strategy})


def _spoken(sentences: list[tuple[float, float, str]]) -> list[Word]:
    return [
        Word(text=w["text"], start_s=w["start_s"], end_s=w["end_s"], confidence=1.0)
        for w in chain.words(sentences)
    ]


def _kept_words(sentences: list[tuple[float, float, str]]) -> list[dict[str, Any]]:
    """What the first video kept of its recording (`narration_words`)."""
    return [
        {"word": w["text"], "start_s": w["start_s"], "end_s": w["end_s"]}
        for w in chain.words(sentences)
    ]


def _new_version(
    monkeypatch,  # noqa: ANN001
    carried: carried_scenes.Carried,
    sentences: list[tuple[float, float, str]],
    *,
    voice_s: float = 22.0,
) -> SimpleNamespace:
    """The real Voiceover worker on a job that pins ``carried``: the video's recipe, and what
    became of each scene in it."""
    import app.services.phone_visuals as phone_visuals
    from app.services.device_render import device_status
    from app.tasks import generative_build as gb
    from tests.kria.scene_planned_chain import _bind
    from tests.tasks.test_phone_subtitled_narrated_dispatch import _setup_narrated

    real_place = carried_scenes.place
    verified = list(settings.phone_render_verified_features)
    with monkeypatch.context() as mp:
        job, *_ = _setup_narrated(
            mp,
            spoken_words=_spoken(sentences),
            voiceover_s=voice_s,
            clip_duration_s=voice_s,
            extra_candidates={carried_scenes.FIELD: carried.dump()},
            real_phrases=True,
        )
        # The harness closes the lanes the creator's edit was made with; open them again.
        mp.setattr(settings, "phone_render_verified_features", verified)
        mp.setattr(settings, "media_overlays_enabled", True)
        mp.setattr(phone_visuals, "bind_phone_visual_assets", _bind)
        mp.setattr(
            carried_scenes, "place", lambda _open, *a, **k: real_place(sync_session, *a, **k)
        )
        gb._run_generative_job(str(job.id))
    assert job.status == "awaiting_device", job.error_detail
    return SimpleNamespace(
        recipe=device_status(job, "narrated").request.recipe,
        settled=carried_scenes.settle(job, job.assembly_plan["variants"][0]),
    )


def _played(recipe: Any) -> list[tuple[float, float, float]]:
    track = next((t for t in recipe.tracks if t.id == "subtitled-fullscreen"), None)
    return [
        (
            round(c.timeline_start, 2),
            round(c.timeline_start + c.source_duration, 2),
            c.volume,
        )
        for c in (track.clips if track is not None else ())
    ]


def _voice_plays_on(recipe: Any, voice_s: float) -> bool:
    (clip,) = next(t for t in recipe.tracks if t.id == "narration").clips
    return clip.volume == 1 and round(clip.source_duration, 2) == voice_s


# The recording of the video that has the scene, over the fourth sentence (9.8 s, 3 s long).
FIRST = chain.SENTENCES
TWICE = [*FIRST[:5], (17.0, 20.4, GOALS)]
SECOND_TIME = [(0.0, 2.4, GOALS), *FIRST[1:]]
WITH_UM = [*FIRST[:3], (9.8, 13.2, "I scored, um, 12 goals across the season."), *FIRST[4:]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "now", "starts"),
    [
        (FIRST, FIRST, 9.8),
        (FIRST, [(a + 1.5, b + 1.5, text) for a, b, text in FIRST], 11.3),
        (FIRST, [(a, b, text.upper().replace(".", "!")) for a, b, text in FIRST], 9.8),
        (FIRST, [FIRST[3], *((a + 14, b + 14, text) for a, b, text in FIRST[:2])], 9.8),
        (TWICE, [(a + 0.5, b + 0.5, text) for a, b, text in TWICE], 10.3),
        (SECOND_TIME, [(a + 0.5, b + 0.5, text) for a, b, text in SECOND_TIME], 10.3),
        (WITH_UM, FIRST, 9.8),
        (FIRST, WITH_UM, 9.8),
    ],
    ids=[
        "same",
        "later",
        "written-differently",
        "sentences-reordered",
        "over-the-first-of-two",
        "over-the-second-of-two",
        "an-um-cut",
        "an-um-more",
    ],
)
async def test_the_scene_follows_its_words(world, monkeypatch, before, now, starts) -> None:  # noqa: F811
    """Failure modes 1, 2, 5 and 6."""
    made = await _with_a_scene(world)
    _set_variant(world, narration_words=_kept_words(before))
    now = sorted(now)
    video = _new_version(monkeypatch, _planned(world), now)
    assert _played(video.recipe) == [(starts, round(starts + 3.0, 2), 0)]
    assert _voice_plays_on(video.recipe, 22.0)
    assert video.recipe.duration == pytest.approx(22.0)
    assert video.settled.left_out == ()
    assert scene_remake.review_note(video.settled) is None
    assert len(world.replay.designer_payloads) == made.spent


UNCLEAR = "you say its words a different number of times now, so I couldn't tell where it goes"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("now", "voice_s", "reason", "said"),
    [
        ([*FIRST[:3], *FIRST[4:]], 22.0, "words_gone", "the words it was over aren't in"),
        (
            [*FIRST[:3], (9.8, 13.2, "I scored 14 goals across the season."), *FIRST[4:]],
            22.0,
            "words_gone",
            "the words it was over aren't in",
        ),
        (TWICE, 22.0, "words_unclear", UNCLEAR),
        (
            [*((a, b, text) for a, b, text in FIRST[:3]), (9.8, 11.4, GOALS)],
            11.5,
            "past_end",
            "the video ends before the scene does",
        ),
    ],
    ids=["gone", "another-number", "said-twice-now", "the-voice-ends-first"],
)
async def test_a_scene_that_does_not_fit_is_named_never_guessed(  # noqa: PLR0913
    world,  # noqa: F811
    monkeypatch,
    now,
    voice_s,
    reason,
    said,
) -> None:
    """Failure modes 2, 3 and 4: the video is made without it, and the creator reads why."""
    await _with_a_scene(world)
    video = _new_version(monkeypatch, _planned(world), now, voice_s=voice_s)
    assert _played(video.recipe) == []
    assert _voice_plays_on(video.recipe, voice_s)
    assert [why for _, why in video.settled.left_out] == [reason]
    note = scene_remake.review_note(video.settled)
    assert note.startswith("“12 goals” isn't in the video: " + said), note
    assert note.endswith("It's still in your Visuals. Choose a time for it there, or leave it out.")


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [TWICE, SECOND_TIME], ids=["over-the-first", "over-the-second"])
async def test_one_of_two_times_gone_is_never_guessed(world, monkeypatch, before) -> None:  # noqa: F811
    """Failure mode 2: only one of the two is said now, and nothing tells which one it is."""
    await _with_a_scene(world)
    _set_variant(world, narration_words=_kept_words(before))
    video = _new_version(monkeypatch, _planned(world), FIRST)
    assert _played(video.recipe) == []
    assert [why for _, why in video.settled.left_out] == ["words_unclear"]
    assert UNCLEAR in scene_remake.review_note(video.settled)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "strategy",
    [
        {"edit_format": "subtitled", "audio_strategy": "original_audio"},
        # Without the recording it is told by the camera's own sound: a Talking video.
        {"edit_format": "narrated_ready", "audio_strategy": "original_audio"},
        {"edit_format": "montage", "audio_strategy": "voiceover"},
    ],
    ids=["talking", "own-sound", "montage"],
)
async def test_another_kind_of_video_says_the_scene_stays_behind(world, strategy) -> None:  # noqa: F811
    """Failure mode 7: a scene is tied to the recording, which this version does not play."""
    await _with_a_scene(world)
    said = scene_remake.plan_reply(_planned(world, **strategy))
    assert said == (
        "“12 goals” won't be in the new version, but it stays in your Visuals. You can add it "
        "again once the video is ready."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("words", "answers"), [("12 goals", True), ("see you", False)], ids=["its-words", "other-words"]
)
async def test_a_scene_asked_for_at_words_is_known_by_the_recording(world, words, answers) -> None:  # noqa: F811
    """Failure mode 8: what the server does with the Main Creator's link."""
    await _with_a_scene(world)
    (scene,) = _planned(world).scenes
    ask = BriefRequirement(
        id="r1",
        kind="style",
        scope="global",
        description=f"When I say “{words}”, add a short scene",
        facts={"triggers": [words]},
    )
    async with AsyncSessionLocal() as db:
        remake = await scene_remake.for_new_version(
            db,
            thread_id=world.thread_id,
            owner_id=world.user_id,
            item_id=world.item_id,
            brief=CreativeBrief(version=1, requirements=[ask]),
            prior=None,
        )
    links = remake.linked([SimpleNamespace(requirement_id="r1", scene_ids=["s1"])])
    assert links == ({"r1": (scene.asset_id,)} if answers else {})


@pytest.mark.asyncio
async def test_two_scenes_never_share_a_place(world, monkeypatch) -> None:  # noqa: F811
    """Failure mode 4: the new recording says both passages so fast that the scenes would
    overlap. The first keeps its words; the other waits in Visuals."""
    set_id, ideas, _ = await _opened(world, picks=[(1, None), (2, None)])
    for idea in ideas[1:3]:
        await _made(world, set_id, idea.id)
    carried = _planned(world)
    assert len(carried.scenes) == 2
    fast = [*FIRST[:2], (6.2, 7.4, FIRST[2][2]), (7.6, 9.0, FIRST[3][2]), *FIRST[4:]]
    video = _new_version(monkeypatch, carried, fast)
    assert _played(video.recipe) == [(6.2, 9.2, 0)]
    assert [(s.title, why) for s, why in video.settled.left_out] == [("12 goals", "overlaps_card")]
    assert "another picture is there now" in scene_remake.review_note(video.settled)
