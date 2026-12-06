"""KRI-1773: a scene is made and changed on the video's clock, on real Postgres.

The scene set read the take on its own seconds (``overlay_transcript``, the original recording).
Over a pause the edit's cleanup cut removed, a scene's passage still spanned the removed seconds,
so the scene ran longer than its card by them, and the first try a repeat cut removed still
reached the designer. The set now works on the video's speech clock (``scene_placement.Clock``):
the video's seconds with each pause folded to its point.

The take below: "I scored 12 goals, [a 0.7 s pause] this year, across the league, across the
season." The cleanup cut takes the pause out, and the repeat cut takes the first try ("across the
league,") out. The picked idea quotes "I scored 12 goals" and asks for 3 s.

Failure list (written before the fix; each test names its rows):

V1  The scene is designed for the card's length on the video: the rendered scene and its card
    last as long as each other (the scene ran 1.2 s past its 1.8 s card).
V2  The first try the repeat cut removed never reaches the designer: the passage is the words
    the video plays under the card.
V3  The passage's word times are the video's: a word after the removed pause is said at its video
    second, counted from the card's start, so the scene shows it when she says it.
V4  The proposer is never shown a removed word, so no idea can quote one.
V5  The card keeps the idea's asked length (3 s) on the video and starts where she says the quote
    in the video.
V6  Try again and Edit prompt on that card: the same played words, timed the same, for the card's
    length; the card keeps its window and plays the new scene.
V7  A scene designed before the first video (on the clip's own seconds) and placed by a poll after
    it, because the first render missed it: it starts where its words play in the cut video and
    keeps the length it was designed at, as the first render holds a scene's card (it ran 0.7 s
    past a card shortened by a pause the cut removed under it), never past the next card.
V10 Deploy boundary: a scene made after the first video by the release before this one, still
    rendering at deploy. Its row keeps a window on the take's own seconds and its operation
    records the video's job. Placed by a poll after the deploy, it lands where that release
    would have put it: both ends cross the cut (it would have landed a removed second late, on
    other words).
V8  The cut takes the start of the take, or a card spans a cut: the words under the card are still
    found (S6, S7 in ``tests/kria/test_scene_take_words_postgres.py``).
V9  No cut, a Voiceover edit, a Montage: no change (the KRI-1723, KRI-1713 and KRI-1717 chains).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.kria import scene_backend
from app.services.client_protocol import clear_request_context
from tests.kria import scene_change_chain as cc
from tests.kria import scene_set_chain as chain
from tests.services.scene_harness import require_test_database

require_test_database()

QUOTE = "I scored 12 goals"
# Sentence 4 of the KRI-1723 take as she says it, on the take's own seconds.
SAID = [
    ("I", 9.8, 10.0),
    ("scored", 10.0, 10.3),
    ("12", 10.3, 10.5),
    ("goals,", 10.5, 10.8),
    # 10.8-11.5: a pause the cleanup cut removes (under the 0.8 s that would end the sentence).
    ("this", 11.5, 11.7),
    ("year,", 11.7, 12.0),
    # 12.0-12.5: the first try, which the repeat cut removes.
    ("across", 12.0, 12.2),
    ("the", 12.2, 12.3),
    ("league,", 12.3, 12.5),
    ("across", 12.5, 12.7),
    ("the", 12.7, 12.8),
    ("season.", 12.8, 13.2),
]
KEEP = [(0.0, 10.8), (11.5, 12.0), (12.5, chain.TAKE_S)]
REMOVED_S = 0.7 + 0.5
FPS = 30


@pytest.fixture(autouse=True)
def _clean():
    yield
    scene_backend.register_backend(None)
    clear_request_context()


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    world = chain.seed(monkeypatch)
    chain.pin_cut(world, KEEP)
    _say(world)
    return world


def _say(world: chain.World) -> None:
    """The take's words as the Talking worker keeps them, sentence 4 as ``SAID``."""
    from app.database import sync_session
    from app.models import Job

    others = chain.transcript([s for s in chain.SENTENCES if s[0] != 9.8])
    said = [{"text": t, "start_s": a, "end_s": b, "confidence": 1.0} for t, a, b in SAID]
    with sync_session() as db:
        job = db.get(Job, world.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        variant = {
            **plan["variants"][0],
            "overlay_transcript": sorted([*others, *said], key=lambda w: w["start_s"]),
        }
        job.assembly_plan = {**plan, "variants": [variant]}
        db.commit()


def _window(world: chain.World, card_id: str) -> tuple[float, float]:
    card = cc.card(world, card_id)
    return float(card["start_s"]), float(card["end_s"])


def _scene_s(operation_id: str | uuid.UUID) -> float:
    """How long the rendered scene plays (the render task's own probe of the file)."""
    return float(cc.operation(operation_id).duration_s)


def _frames(payload: dict[str, Any]) -> dict[str, int]:
    """Each passage word's frame in the scene, the first time it is said."""
    words: dict[str, int] = {}
    for word, frame in payload["untrusted"]["passage"]["words"]:
        words.setdefault(word, frame)
    return words


def _played(payload: dict[str, Any]) -> None:
    """V2 and V3: only the words the video plays, each at its video second."""
    text = payload["untrusted"]["passage"]["text"]
    assert text.startswith("I scored 12 goals, this year, across the season."), text
    assert "league" not in text and text.count("across") == 1, text
    frames = _frames(payload)
    # On the take "this" is said 1.7 s after "I"; the video plays it 1.0 s after.
    assert frames["this"] == round((11.5 - 0.7 - 9.8) * FPS), frames
    assert frames["season."] == round((12.8 - REMOVED_S - 9.8) * FPS), frames


async def test_v1_to_v5_a_scene_over_a_removed_pause_and_a_repeat_cut_matches_its_card(world):
    first = len(world.replay.designer_payloads)
    _set_id, (cover,) = await cc.placed(world, picks=[(2, None)])
    assert cover.state == "ready", cover
    asked = world.replay.designer_payloads[first]

    # V4: the proposer read the take as the video plays it.
    assert QUOTE in world.replay.proposer_prompts[-1]
    assert "league" not in world.replay.proposer_prompts[-1]
    # V5: the card starts where she says the quote and runs the asked 3 s on the video.
    start, end = _window(world, cover.placement_id)
    assert (start, end) == pytest.approx((9.8, 12.8)), (start, end)
    # V1: the scene was designed, and rendered, for exactly that long.
    assert asked["scene"]["duration_frames"] == round((end - start) * FPS)
    assert _scene_s(cover.operation_id) == pytest.approx(end - start, abs=1 / FPS)
    _played(asked)


async def test_v6_try_again_and_edit_prompt_design_for_the_card_on_the_video(world):
    first = len(world.replay.designer_payloads)
    _set_id, (cover,) = await cc.placed(world, picks=[(2, None)])
    made = world.replay.designer_payloads[first]
    window = _window(world, cover.placement_id)

    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world, cover.placement_id, uuid.uuid4(), kind="again", operation_id=cover.operation_id
    )
    again = cc.by_card(view, cover.placement_id)
    assert again.change.state == "ready", again.change
    asked = world.replay.designer_payloads[before]
    assert asked["untrusted"]["passage"] == made["untrusted"]["passage"]
    assert asked["scene"] == made["scene"]
    _played(asked)
    assert _window(world, cover.placement_id) == window
    assert _scene_s(again.operation_id) == pytest.approx(window[1] - window[0], abs=1 / FPS)

    world.replay.designs["Twelve on a scoreboard"] = chain.scene_answer(
        "12 goals", facts=[chain.cite("12", "passage", QUOTE)]
    )
    before = len(world.replay.designer_payloads)
    view = await cc.changed(
        world,
        cover.placement_id,
        uuid.uuid4(),
        kind="prompt",
        prompt="Twelve on a scoreboard",
        operation_id=again.operation_id,
    )
    edited = cc.by_card(view, cover.placement_id)
    assert edited.change.state == "ready", edited.change
    asked = world.replay.designer_payloads[before]
    assert asked["untrusted"]["prompt"] == "Twelve on a scoreboard"
    assert asked["untrusted"]["passage"] == made["untrusted"]["passage"]
    assert asked["scene"]["duration_frames"] == round((window[1] - window[0]) * FPS)
    assert _window(world, cover.placement_id) == window
    assert (
        cc.save_paths(world)[round(window[0], 3)] == cc.operation(edited.operation_id).output_path
    )


@pytest.mark.parametrize(
    ("keep", "start_s", "window"),
    [
        # A cut before its words and a pause removed under it.
        ([(0.0, 6.1), (7.1, 10.8), (11.5, chain.TAKE_S)], 9.8, (8.8, 11.8)),
        # Its 3 s would run into the full-screen card at 17.0: it stops there.
        ([(0.0, 6.1), (7.1, chain.TAKE_S)], 15.5, (14.5, 17.0)),
    ],
)
def test_v7_a_scene_designed_before_the_video_lands_on_its_words_in_the_cut_video(
    monkeypatch, keep, start_s, window
):
    """The before-video make designs on the clip's own seconds and records no job; the poll after
    the video places it. A cut before its words moves it a second earlier on the video; a pause
    the cut removed under it leaves its length alone."""
    from app.database import sync_session
    from app.services.generated_scenes import FrameCheckAsk, SceneRequest, request_scene

    world = chain.seed(monkeypatch)
    chain.pin_cut(world, keep)
    event_id = uuid.uuid4()
    prompt = "A big 12 with 40 shots behind it"
    with sync_session() as db:
        request_scene(
            db,
            owner_id=world.user_id,
            item_id=world.item_id,
            body=SceneRequest(
                client_event_id=event_id,
                prompt=prompt,
                title="12 goals",
                scene=chain.scene_answer("12 goals")["scene"],
                frame_check=FrameCheckAsk(stage="first", idea=prompt, job_id=None),
            ),
        )
    assert chain.render_pending(world) == ["ready"]
    spec = scene_backend.SceneSpec(
        title="12 goals",
        prompt=prompt,
        mode="cover",
        quote=QUOTE,
        start_s=start_s,
        length_s=3.0,
        own=False,
        prompt_by_creator=False,
    )
    made = scene_backend.backend().make_scene(
        owner_id=world.user_id, item_id=world.item_id, spec=spec, event_id=event_id
    )
    assert made.state == "ready", made
    assert _window(world, made.placement_id) == pytest.approx(window)


@pytest.mark.parametrize(
    ("keep", "window"),
    [
        # A cut before its words: it lands a second earlier, its length kept.
        ([(0.0, 6.1), (7.1, chain.TAKE_S)], (8.8, 11.8)),
        # A cut before it and a pause removed under it: both ends cross the cut.
        ([(0.0, 6.1), (7.1, 10.8), (11.5, chain.TAKE_S)], (8.8, 11.1)),
    ],
)
def test_v10_a_scene_in_flight_at_deploy_lands_on_its_words_in_the_cut_video(
    monkeypatch, keep, window
):
    """The operation as the release before this one stored it (``frame_check`` with the video's
    job and no clock), and the set's row window on the take's own seconds, as that release's
    ``_window`` returned it ("I scored 12 goals" at 9.8 s, its 3 s). The poll after the deploy
    passes the row's window back (`scene_set.row_spec`) and settles the ready render."""
    from app.database import sync_session
    from app.models import GeneratedMediaOperation
    from app.services.generated_scenes import SceneRequest, request_scene

    world = chain.seed(monkeypatch)
    chain.pin_cut(world, keep)
    event_id = uuid.uuid4()
    prompt = "A big 12 with 40 shots behind it"
    with sync_session() as db:
        operation = request_scene(
            db,
            owner_id=world.user_id,
            item_id=world.item_id,
            body=SceneRequest(
                client_event_id=event_id,
                prompt=prompt,
                title="12 goals",
                scene=chain.scene_answer("12 goals")["scene"],
            ),
        )
        # Exactly the keys that release's FrameCheckAsk wrote.
        operation = db.get(GeneratedMediaOperation, operation.id)
        operation.request_metadata = {
            **operation.request_metadata,
            "frame_check": {
                "stage": "first",
                "idea": prompt,
                "language": "en",
                "job_id": str(world.job_id),
                "design": {},
            },
        }
        db.commit()
    assert chain.render_pending(world) == ["ready"]
    spec = scene_backend.SceneSpec(
        title="12 goals",
        prompt=prompt,
        mode="cover",
        quote=QUOTE,
        start_s=9.8,
        length_s=3.0,
        own=False,
        prompt_by_creator=False,
    )
    made = scene_backend.backend().make_scene(
        owner_id=world.user_id, item_id=world.item_id, spec=spec, event_id=event_id
    )
    assert made.state == "ready", made
    assert _window(world, made.placement_id) == pytest.approx(window)
    # From now on the set's row reads as the video plays it.
    assert (made.start_s, made.length_s) == pytest.approx((window[0], window[1] - window[0]))
