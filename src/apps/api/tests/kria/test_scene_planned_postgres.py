"""KRI-1716: scenes planned with the first video, on real Postgres.

Failure list (written before the tests; each test names its rows):

P1  The take's understanding holds no words yet: no set, no proposer call, the approval stands.
P2  Nothing in the talk is worth a scene: no set, nothing to answer, the video goes ahead.
P3  Her request names a scene: it is made without a pick, and the ask offers only the rest.
P4  She names a scene the proposer would not offer on its own: the asked idea is kept ahead of
    the cap and of every other idea; a timing rule that drops it is logged, never silent.
P5  She answers after the video started rendering: the pick is taken and the scene is placed
    in the draft after the video, never in a render that has begun.
P6  A relaunch mid-ask, or the trigger twice: the same sets, one proposer call.
P7  An older build (no ``sceneSets``, or a protocol below the floor): no set and no spend; the
    plain approval flow.
P8  Two devices answer: the same pick returns the set, a different one is a 409.
P9  A scene still rendering when the video compiles: the video does not wait; the scene is
    placed in the draft once the video is made.
P10 "Not now": nothing more is made, the named scene still is, and the made video gets no
    second ask.
P11 A Turkish request and take: the named idea's quote is found with the Turkish fold.
P12 Her request names two scenes: both are made, and the ask may take only two more.
P13 A turn still planning, or no render approval waiting: nothing is opened.
P14 The real words time the quote differently from the understanding: the scene starts where
    she says it; a quote the real words do not hold keeps the window it was designed for.
P15 A video that is not the first: the planned sets stay with the first, and the render-ready
    open offers the new video as before.
P16 She types a follow-up before answering: the phone closes the ask, so the made video is
    offered scenes again instead of getting none.
P17 A scene whose render failed its frame look when the video is made: the render-ready open
    pays for no remake; the phone's make owns it.

Made before the video (the 2026-12-04 report: two picked ideas, the first made at once, the
second never started while the phone asked about the first for 20 minutes):

P18 A row whose scene is made while no video exists answers ``making`` like a row still being
    made, and writes no event when its render turns ready, so the phone cannot tell it apart
    and keeps asking. It must say it waits for the video (``waits_for_video``, with its
    ``frames``), in an event.
P19 A phone that asks only about the first picked row (build 2188 runs one make per set at a
    time): each answer for a row that waits starts the next planned row through the same make
    (its own attempt, lease, daily limit, budget and frame check), so both are made before the
    video, the second is designed once however often the first is asked, and the first render
    takes both. After the video the render-ready open settles both and clears the mark.
P20 The daily limit reached by the first: the next row fails ``scene_limit_reached``
    (retryable) and nothing more is designed.
P21 The next row's design fails: that row fails (retryable), the waiting row still waits, and
    asking about the waiting row again designs nothing (a retry is her tap).
P23 (KRI-1911) She talks in one language on the take and writes in the other: the ideas and the
    design made before the video are in the language of the take.
P22 The approval expires, or she types instead of approving: asking about a waiting row designs
    nothing more, and the next first render still takes every waiting row.
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from fastapi import HTTPException

from app.agents.scene_proposer import SceneProposerOutput
from app.kria import scene_backend
from app.services.client_protocol import SCENE_SETS_FEATURE, clear_request_context
from app.services.scene_ideas import propose_scene_ideas
from app.services.scene_set_open import open_planned_set, open_server_set
from tests.kria import scene_planned_chain as chain
from tests.kria.scene_set_chain import scene_answer
from tests.services.scene_harness import require_test_database

require_test_database()


@pytest.fixture(autouse=True)
def _clean():
    yield
    scene_backend.register_backend(None)
    clear_request_context()


def _run(coro):  # noqa: ANN001, ANN202
    return asyncio.run(coro)


def test_done_when_one_request_one_confirm_first_video_carries_two_scenes(monkeypatch):
    """P3, P9 (inverse: both ready in time), P14, and the ticket's done-when."""
    world = chain.seed(monkeypatch)
    report = _run(chain.run_done_when(world))
    failed = [c for c in report["checks"] if not c["ok"]]
    assert not failed, json.dumps(failed, indent=2, default=str)


def _offer(world) -> tuple[dict, dict]:  # noqa: ANN001
    ids = chain.set_ids(world)
    sets = chain.newest(world)
    return sets.get(str(ids["named"])), sets.get(str(ids["ideas"]))


def _answer(*ideas: dict) -> dict:
    return {"ideas": list(ideas)}


def _idea(sentence: int, quote: str, title: str, *, asked: bool = False) -> dict:
    return {
        "sentence": sentence,
        "quote": quote,
        "title": title,
        "shows": f"{title} on screen",
        "mode": "cover",
        "length_s": 2.0,
        "asked": asked,
    }


def test_p1_no_words_yet_opens_nothing_and_spends_nothing(monkeypatch):
    world = chain.seed(monkeypatch, understanding=[])
    assert open_planned_set(world.thread_id) == "no_transcript"
    assert chain.scene_events(world) == [] and world.replay.proposer_prompts == []


def test_p2_nothing_worth_showing_opens_nothing(monkeypatch):
    world = chain.seed(monkeypatch)
    world.replay.ideas = _answer()
    assert open_planned_set(world.thread_id) == "no_ideas"
    assert chain.scene_events(world) == [] and len(world.replay.proposer_prompts) == 1


def test_p4_an_asked_scene_is_kept_ahead_of_the_cap_and_of_every_other_idea(monkeypatch):
    """Five ideas Kria would offer, then the one her request asked for, last in the answer."""
    world = chain.seed(monkeypatch)
    sentences = chain.FIXTURE["take"]["understanding"]
    others = [
        _idea(2, "We won 3 games in a row", "Three in a row"),
        _idea(3, "Our coach moved us to a 4-3-3 formation", "Our 4-3-3"),
        _idea(4, "I scored 12 goals", "12 goals"),
        _idea(5, "Monday, Wednesday and Friday", "Training days"),
    ]
    asked = _idea(6, "See you next week", "Next week", asked=True)
    assert sentences[5][2].startswith("See you next week")
    world.replay.ideas = _answer(*others, asked)
    assert open_planned_set(world.thread_id) == "opened"
    named, ideas = _offer(world)
    assert [r["title"] for r in named["scenes"]] == ["Next week"]
    assert [r["state"] for r in named["scenes"]] == ["making"]
    assert len(ideas["scenes"]) == 3 and ideas["max_scenes"] == 48


def test_p4_an_asked_scene_the_timing_rules_drop_is_logged(monkeypatch, caplog):
    """A quote she never said cannot carry a scene; the drop is reported, not silent."""
    world = chain.seed(monkeypatch)
    world.replay.ideas = _answer(_idea(3, "our left back scored twice", "Left back", asked=True))
    logged = []
    monkeypatch.setattr(
        "app.services.scene_set_open.log.info",
        lambda event, **kw: logged.append((event, kw)),
    )
    assert open_planned_set(world.thread_id) == "no_ideas"
    assert logged and logged[0][0] == "scene_set_planned_asked_dropped"
    assert logged[0][1]["reasons"] == ["not_said"]


def test_p17_the_render_ready_open_pays_for_no_remake(monkeypatch):
    """A flat render fails its frame look; settling it here would design a remake."""
    from tests.services.scene_harness import encoder

    world = chain.seed(monkeypatch)

    async def go() -> None:
        assert open_planned_set(world.thread_id) == "opened"
        ids = chain.set_ids(world)
        named, _ideas = _offer(world)
        await chain.make(world, ids["named"], named["scenes"][0]["id"])
        assert [
            chain.run_scene_render(op.id, render=encoder()) for op in chain.operations(world)
        ] == ["failed"]
        designed = len(world.replay.designer_payloads)
        chain.approved(world)
        chain.video_made(world, "first")
        assert open_server_set(world.thread_id) == "planned"
        assert len(world.replay.designer_payloads) == designed
        assert chain.newest(world)[str(ids["named"])]["scenes"][0]["state"] == "making"

    _run(go())


def test_p5_p9_a_scene_not_ready_never_holds_the_video_and_is_added_after_it(monkeypatch):
    """She approves before her pick is made: the first video has no scene, and once it is made
    the same set places the scene in her draft."""
    world = chain.seed(monkeypatch)

    async def go() -> None:
        assert open_planned_set(world.thread_id) == "opened"
        named, _ideas = _offer(world)
        ids = chain.set_ids(world)
        scene_id = named["scenes"][0]["id"]
        job_id = chain.dispatch(world)
        await chain.make(world, ids["named"], scene_id)
        job = chain.render_first_video(world, job_id)
        assert chain.first_video_scenes(job) == []
        assert chain.render_pending(world) == ["ready"]
        before = chain.drafts(world)
        chain.video_made(world, str(job.assembly_plan["variants"][0]["render_generation_id"]))
        assert open_server_set(world.thread_id) == "planned"
        row = chain.newest(world)[str(ids["named"])]["scenes"][0]
        assert row["state"] == "ready" and row["placement_id"]
        assert chain.drafts(world) == before + 1

    _run(go())


def test_p6_the_trigger_twice_offers_one_set_with_one_proposer_call(monkeypatch):
    world = chain.seed(monkeypatch)
    assert open_planned_set(world.thread_id) == "opened"
    first = chain.scene_events(world)
    assert open_planned_set(world.thread_id) == "exists"
    assert chain.scene_events(world) == first and len(world.replay.proposer_prompts) == 1


def test_p22_a_database_error_writing_the_sets_is_retried_and_offers_one_set(monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.services import scene_set_open
    from app.tasks.scene_sets import open_planned_scene_set

    world = chain.seed(monkeypatch)
    real = scene_set_open._write
    calls = []

    def lost_once(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("insert", {}, Exception("connection lost"))
        return real(*args, **kwargs)

    monkeypatch.setattr(scene_set_open, "_write", lost_once)
    result = open_planned_scene_set.apply(kwargs={"thread_id": str(world.thread_id)})
    assert result.get() == "opened" and len(calls) == 2
    first = chain.scene_events(world)
    assert open_planned_set(world.thread_id) == "exists"
    assert chain.scene_events(world) == first
    assert len({event["set_id"] for event in first}) == len(first)


@pytest.mark.parametrize(
    ("features", "protocol"),
    [((), chain.PROTOCOL), ((SCENE_SETS_FEATURE,), chain.PROTOCOL - 1), ((), None)],
    ids=["no-token", "old-protocol", "web"],
)
def test_p7_a_build_that_cannot_show_scenes_gets_the_plain_flow(monkeypatch, features, protocol):
    world = chain.seed(monkeypatch, features=features, protocol=protocol)
    assert open_planned_set(world.thread_id) == "old_build"
    assert chain.scene_events(world) == [] and world.replay.proposer_prompts == []


def test_p8_p12_two_devices_and_the_cap_left_by_named_scenes(monkeypatch):
    world = chain.seed(monkeypatch)
    world.replay.ideas = _answer(
        _idea(3, "Our coach moved us to a 4-3-3 formation", "Our 4-3-3", asked=True),
        _idea(4, "I scored 12 goals", "12 goals", asked=True),
        _idea(2, "We won 3 games in a row", "Three in a row"),
        _idea(5, "Monday, Wednesday and Friday", "Training days"),
        _idea(6, "See you next week", "Next week"),
    )
    assert open_planned_set(world.thread_id) == "opened"
    named, ideas = _offer(world)
    assert [r["title"] for r in named["scenes"]] == ["Our 4-3-3", "12 goals"]
    assert [r["title"] for r in ideas["scenes"]] == ["Three in a row", "Training days"]
    assert ideas["max_scenes"] == 48
    ids = chain.set_ids(world)
    rows = [uuid.UUID(r["id"]) for r in ideas["scenes"]]

    async def go() -> None:
        with pytest.raises(ValueError, match="at most 48"):
            await chain.pick(
                world,
                ids["ideas"],
                picks=[(rows[0], None), (rows[1], None)],
                own=["Our crest"] * 48,
            )
        first = await chain.pick(world, ids["ideas"], picks=[(rows[0], None)])
        again = await chain.pick(world, ids["ideas"], picks=[(rows[0], None)])
        assert again == first
        with pytest.raises(HTTPException) as other:
            await chain.pick(world, ids["ideas"], picks=[(rows[1], None)])
        assert other.value.status_code == 409
        with pytest.raises(HTTPException) as named_pick:
            await chain.pick(world, ids["named"], picks=[(rows[1], None)])
        assert named_pick.value.status_code == 409

    _run(go())


def test_p10_not_now_makes_nothing_more_and_asks_nothing_after_the_video(monkeypatch):
    world = chain.seed(monkeypatch)

    async def go() -> None:
        assert open_planned_set(world.thread_id) == "opened"
        ids = chain.set_ids(world)
        view = await chain.pick(world, ids["ideas"])
        assert {s.state for s in view.scenes} == {"passed"}
        chain.video_made(world, "first")
        assert open_server_set(world.thread_id) == "planned"
        sets = chain.newest(world)
        assert len(sets) == 2
        assert [r["state"] for r in sets[str(ids["named"])]["scenes"]] == ["making"]
        assert world.replay.designer_payloads == []

    _run(go())


def test_p11_a_turkish_request_keeps_her_named_scene_with_the_turkish_fold(monkeypatch):
    take = [
        [0.0, 2.4, "Herkese merhaba, bugün futbol var."],
        [2.6, 6.0, "Bu ay üst üste üç maç kazandık."],
        [6.2, 9.6, "İstanbul'da on iki gol attım."],
        [9.8, 13.2, "Pazartesi, çarşamba ve cuma antrenman yapıyoruz."],
        [13.4, 15.0, "Haftaya görüşürüz."],
    ]
    world = chain.seed(
        monkeypatch,
        understanding=take,
        request="Konuşma videomu yap. İstanbul'daki golleri anlatırken bir sahne ekle.",
    )
    world.replay.ideas = _answer(
        _idea(3, "İSTANBUL'DA on iki gol", "On iki gol", asked=True),
        _idea(2, "üst üste üç maç kazandık", "Üç galibiyet"),
    )
    assert open_planned_set(world.thread_id) == "opened"
    named, ideas = _offer(world)
    assert [(r["title"], r["quote"]) for r in named["scenes"]] == [
        ("On iki gol", "İstanbul'da on iki gol")
    ]
    assert [r["title"] for r in ideas["scenes"]] == ["Üç galibiyet"]
    assert "golleri anlatırken" in world.replay.proposer_prompts[0]


def test_p13_nothing_opens_while_a_turn_plans_or_with_no_approval_waiting(monkeypatch):
    from app.database import sync_session
    from app.models import CreatorAgentTurn

    world = chain.seed(monkeypatch)
    with sync_session() as db:
        turn = db.query(CreatorAgentTurn).filter_by(thread_id=world.thread_id).one()
        turn.status = "planning"
        db.commit()
    assert open_planned_set(world.thread_id) == "busy"
    other = chain.seed(monkeypatch, approval=False)
    assert open_planned_set(other.thread_id) == "no_approval"
    assert world.replay.proposer_prompts == [] and other.replay.proposer_prompts == []


def test_p14_a_quote_the_real_words_do_not_hold_keeps_its_designed_window():
    from app.services.planned_scenes import ReadyScene, scene_cards

    def scene(quote: str, start: float, *, own: bool = False) -> ReadyScene:
        return ReadyScene(
            scene_id=quote,
            operation_id=str(uuid.uuid4()),
            asset_id=str(uuid.uuid4()),
            gcs_path=f"users/u/plan/i/pool/{quote}.mp4",
            generation="1",
            quote=quote,
            own=own,
            start_s=start,
            length_s=3.0,
        )

    words = chain.whisper_words()
    cards, receipt = scene_cards(
        [
            scene("Our coach moved us to a 4-3-3 formation", 6.2),
            scene("a line nobody said", 10.0),
            scene("I scored 12 goals", 9.8),
        ],
        words=words,
        take_s=chain.TAKE_S,
        taken=[(14.0, 15.0)],
    )
    assert [(c.start_s, c.end_s) for c in cards] == [(6.5, 9.5), (10.0, 13.0)]
    assert [r["regrounded"] for r in receipt["placed"]] == [True, False]
    assert receipt["left_out"] == [{"scene_id": "I scored 12 goals", "reason": "overlaps_card"}]


def test_p15_a_later_video_is_offered_as_before(monkeypatch):
    world = chain.seed(monkeypatch)
    assert open_planned_set(world.thread_id) == "opened"
    chain.video_made(world, "first")
    assert open_server_set(world.thread_id) == "planned"
    chain.video_made(world, "second")
    assert open_server_set(world.thread_id) != "planned"
    assert open_planned_set(world.thread_id) == "video_made"


def test_the_first_video_takes_no_scene_while_the_editor_cannot_show_its_card(monkeypatch):
    """Otherwise the make after the video would not see the card and place it a second time."""
    from app.config import settings
    from app.database import sync_session
    from app.services import planned_scenes

    world = chain.seed(monkeypatch)

    async def go() -> uuid.UUID:
        assert open_planned_set(world.thread_id) == "opened"
        named, _ideas = _offer(world)
        await chain.make(world, chain.set_ids(world)["named"], named["scenes"][0]["id"])
        assert chain.render_pending(world) == ["ready"]
        return chain.dispatch(world)

    job_id = str(_run(go()))
    assert len(planned_scenes.ready_for_job(sync_session, job_id=job_id)) == 1
    monkeypatch.setattr(settings, "phone_subtitled_editor_lanes_enabled", False)
    assert planned_scenes.ready_for_job(sync_session, job_id=job_id) == []


def test_a_real_talking_draft_turn_offers_scenes_and_its_approval_still_stands(monkeypatch):
    """The trigger and the never-held approval through the real turn: submit, the turn worker
    (only the Main Creator's transport replayed), the planned open, then the real approve route
    with the thread revision the approval card was read at."""
    from types import SimpleNamespace

    import httpx
    from sqlalchemy import select

    from app.agents._runtime import ModelInvocation
    from app.auth import get_current_user
    from app.config import settings
    from app.database import sync_session
    from app.kria.runtime import approval_fingerprint
    from app.main import app
    from app.models import CreationThread, CreatorAgentApproval
    from app.services.client_protocol import (
        bind_sending_build,
        set_client_features,
        unbind_sending_build,
    )
    from app.tasks.kria_runtime import run_kria_turn
    from tests.kria.test_runtime_postgres_integration import _submit

    for name in (
        "kria_runtime_v2_enabled",
        "main_creator_agent_enabled",
        "kria_creative_brief_enabled",
        "kria_brief_binding_enabled",
    ):
        monkeypatch.setattr(settings, name, True)
    monkeypatch.setattr(settings, "kria_clip_understanding_enabled", False)
    monkeypatch.setattr(settings, "ios_device_only_mode", False)
    world = chain.seed(monkeypatch, message=False)
    answer = {
        "action": {
            "kind": "propose_strategy",
            "summary": "Your take with captions.",
            "strategy": {**chain._strategy(), "target_duration_s": chain.TAKE_S},
        },
        "brief_updates": [],
    }

    class Transport:
        def invoke(self, **_kwargs):  # noqa: ANN003, ANN202
            return ModelInvocation(raw_text=json.dumps(answer))

    monkeypatch.setattr("app.kria.planner.default_client", lambda: Transport())
    enqueued: list[str] = []
    monkeypatch.setattr(
        "app.tasks.scene_sets.enqueue_planned_scene_set",
        lambda thread_id, *, creator_id: enqueued.append(str(thread_id)),
    )
    published: list[str] = []
    monkeypatch.setattr("app.routes.kria_runtime._publish_approval", published.append)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=world.user_id, email="qa@test.local"
    )
    # Importing the task module installs the live backend; the provider stays replayed.
    from app.services.scene_set_backend import SceneSetBackend

    scene_backend.register_backend(SceneSetBackend(client=world.replay))

    async def go() -> None:
        with sync_session() as db:
            revision = db.get(CreationThread, world.thread_id).revision
        set_client_features(SCENE_SETS_FEATURE)
        sender = bind_sending_build(chain.PROTOCOL)
        try:
            accepted = await _submit(
                world.user_id, world.thread_id, chain.FIXTURE["request"], revision
            )
        finally:
            unbind_sending_build(sender)
        result = await asyncio.to_thread(run_kria_turn.run, accepted.turn_id)
        assert result["status"] in {"completed", "awaiting_approval"}, result
        assert enqueued == [str(world.thread_id)]
        with sync_session() as db:
            approval = db.scalar(
                select(CreatorAgentApproval).where(
                    CreatorAgentApproval.thread_id == world.thread_id,
                    CreatorAgentApproval.status == "pending",
                )
            )
            assert approval is not None
            body = {
                "expected_thread_revision": db.get(CreationThread, world.thread_id).revision,
                "expected_draft_revision": approval.draft_revision,
                "expected_approval_fingerprint": approval_fingerprint(approval),
            }
            approval_id = approval.id
        assert open_planned_set(world.thread_id) == "opened"
        ids = chain.set_ids(world)
        named, ideas = _offer(world)
        await chain.make(world, ids["named"], named["scenes"][0]["id"])
        await chain.pick(world, ids["ideas"], picks=[(uuid.UUID(ideas["scenes"][1]["id"]), None)])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                f"/creation-threads/{world.thread_id}/approvals/{approval_id}/approve", json=body
            )
        assert response.status_code == 200, response.text
        assert published == [str(approval_id)]

    try:
        _run(go())
    finally:
        app.dependency_overrides.clear()


def test_p16_an_ask_she_typed_past_is_offered_again_for_the_video(monkeypatch):
    """With no Talking variant in this world, the render-ready open goes on to propose and stops
    at ``not_offered``; ``planned`` would mean the video got no ask at all."""
    world = chain.seed(monkeypatch)
    assert open_planned_set(world.thread_id) == "opened"
    chain.creator_says(world, "Make the captions bigger")
    chain.approved(world)
    chain.video_made(world, "first")
    assert open_server_set(world.thread_id) == "not_offered"
    control = chain.seed(monkeypatch)
    assert open_planned_set(control.thread_id) == "opened"
    chain.approved(control)
    chain.video_made(control, "first")
    assert open_server_set(control.thread_id) == "planned"


def _two_ideas(world) -> tuple[uuid.UUID, str, str]:  # noqa: ANN001
    """The report's shape: one ask of ideas, nothing named, and she picks two."""
    world.replay.ideas = {
        "ideas": [{**idea, "asked": False} for idea in chain.FIXTURE["proposer_answer"]["ideas"]]
    }
    assert open_planned_set(world.thread_id) == "opened"
    _named, ideas = _offer(world)
    by_title = {row["title"]: row["id"] for row in ideas["scenes"]}
    return chain.set_ids(world)["ideas"], by_title["Our 4-3-3"], by_title["12 goals"]


def _rows(world, set_id: uuid.UUID) -> dict[str, dict]:  # noqa: ANN001
    return {row["id"]: row for row in chain.newest(world)[str(set_id)]["scenes"]}


async def _first_waits(world, set_id: uuid.UUID, first: str, second: str) -> None:  # noqa: ANN001
    await chain.pick(world, set_id, picks=[(uuid.UUID(first), None), (uuid.UUID(second), None)])
    await chain.make(world, set_id, first)
    assert chain.render_pending(world) == ["ready"]


def test_p18_p19_asking_only_about_the_first_makes_both_before_the_video(monkeypatch):
    world = chain.seed(monkeypatch)
    set_id, first, second = _two_ideas(world)

    async def go() -> None:
        await _first_waits(world, set_id, first, second)
        events = len(chain.scene_events(world))
        view = await chain.make(world, set_id, first)
        shown = next(s for s in view.scenes if s.id == first)
        assert shown.state == "making" and shown.waits_for_video, shown
        assert shown.frames is not None
        assert len(chain.scene_events(world)) > events, "the phone reads the change in the thread"
        assert _rows(world, set_id)[first]["waits_for_video"] is True
        for _ in range(4):
            await chain.make(world, set_id, first)
        assert world.replay.designed_prompts() == [
            "The 4-3-3 drawn on a pitch",
            "A big 12 on a scoreboard",
        ], "the second row is started by the first one's answers, and designed once"
        assert chain.render_pending(world) == ["ready"]
        await chain.make(world, set_id, first)
        rows = _rows(world, set_id)
        assert [(rows[r]["state"], rows[r]["waits_for_video"]) for r in (first, second)] == [
            ("making", True),
            ("making", True),
        ]
        assert chain.drafts(world) == 0
        job = chain.render_first_video(world, chain.dispatch(world))
        assets = chain.scene_assets(world)
        played = {p["asset_id"] for p in chain.first_video_scenes(job)}
        assert set(assets.values()) <= played, (assets, played)
        chain.video_made(world, str(job.assembly_plan["variants"][0]["render_generation_id"]))
        assert open_server_set(world.thread_id) == "planned"
        rows = _rows(world, set_id)
        assert [(rows[r]["state"], rows[r]["waits_for_video"]) for r in (first, second)] == [
            ("ready", False),
            ("ready", False),
        ]
        assert len(world.replay.designed_prompts()) == 2

    _run(go())


def test_p20_the_daily_limit_stops_the_next_row_before_its_design(monkeypatch):
    from app.config import settings

    world = chain.seed(monkeypatch)
    set_id, first, second = _two_ideas(world)

    async def go() -> None:
        await _first_waits(world, set_id, first, second)
        monkeypatch.setattr(settings, "generated_scenes_daily_limit", 1)
        await chain.make(world, set_id, first)
        rows = _rows(world, set_id)
        assert (rows[second]["state"], rows[second]["error_code"], rows[second]["retryable"]) == (
            "failed",
            "scene_limit_reached",
            True,
        )
        assert rows[first]["waits_for_video"] is True
        assert len(world.replay.designed_prompts()) == 1

    _run(go())


def test_p21_a_failed_design_of_the_next_row_is_not_retried_by_asking_again(monkeypatch):
    world = chain.seed(monkeypatch)
    set_id, first, second = _two_ideas(world)

    async def go() -> None:
        await _first_waits(world, set_id, first, second)
        world.replay.design_error = RuntimeError("provider down")
        await chain.make(world, set_id, first)
        designed = len(world.replay.designer_payloads)
        await chain.make(world, set_id, first)
        rows = _rows(world, set_id)
        assert (rows[second]["state"], rows[second]["error_code"], rows[second]["retryable"]) == (
            "failed",
            "design_failed",
            True,
        )
        assert rows[first]["state"] == "making" and rows[first]["waits_for_video"] is True
        assert len(world.replay.designer_payloads) == designed

    _run(go())


@pytest.mark.parametrize("ending", ["expired", "typed"])
def test_p22_waiting_rows_outlive_the_approval_and_the_next_first_render_takes_them(
    monkeypatch, ending
):
    from app.database import sync_session
    from app.models import CreatorAgentApproval

    world = chain.seed(monkeypatch)
    set_id, first, second = _two_ideas(world)

    async def go() -> None:
        await _first_waits(world, set_id, first, second)
        await chain.make(world, set_id, first)
        assert chain.render_pending(world) == ["ready"]
        await chain.make(world, set_id, first)
        if ending == "expired":
            with sync_session() as db:
                for row in db.query(CreatorAgentApproval).filter_by(thread_id=world.thread_id):
                    row.status = "expired"
                db.commit()
        else:
            chain.creator_says(world, "Actually make the captions bigger")
        designed = len(world.replay.designer_payloads)
        for row in (first, second):
            view = await chain.make(world, set_id, row)
            assert next(s for s in view.scenes if s.id == row).waits_for_video
        assert len(world.replay.designer_payloads) == designed
        job = chain.render_first_video(world, chain.dispatch(world))
        played = {p["asset_id"] for p in chain.first_video_scenes(job)}
        assert set(chain.scene_assets(world).values()) <= played

    _run(go())


@pytest.mark.parametrize(("spoken", "chat"), [("tr", "en"), ("en", "tr")])
def test_p23_a_scene_before_the_first_video_is_in_the_takes_language(monkeypatch, spoken, chat):
    from app.database import sync_session
    from app.models import CreationThread, PlanItem

    take = [
        [0.0, 2.4, "Herkese merhaba, bugün futbol var."],
        [2.6, 6.0, "Bu ay üst üste üç maç kazandık."],
        [6.2, 9.6, "Bu sezon toplam on iki gol attım."],
        [9.8, 13.2, "Pazartesi, çarşamba ve cuma antrenman yapıyoruz."],
    ]
    turkish = spoken == "tr"
    world = chain.seed(monkeypatch, **({"understanding": take} if turkish else {}))
    with sync_session() as db:
        item = db.get(PlanItem, world.item_id, with_for_update=True)
        rows = json.loads(json.dumps(item.clip_assignments))
        rows[0]["analysis"]["understanding"]["speech"].update(has_speech=True, language=spoken)
        item.clip_assignments = rows
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        thread.state = {**(thread.state or {}), "reply_language": chat}
        db.commit()
    quote = "Bu ay üst üste üç maç kazandık" if turkish else "We won 3 games in a row"
    world.replay.ideas = _answer(_idea(2, quote, "Three", asked=True))
    world.replay.designs["Three on screen"] = scene_answer("Three")
    assert open_planned_set(world.thread_id) == "opened"
    (prompt,) = world.replay.proposer_prompts
    assert prompt.partition("=== Creator's language")[2].splitlines()[1] == spoken

    named, _ideas = _offer(world)
    _run(chain.make(world, chain.set_ids(world)["named"], named["scenes"][0]["id"]))
    (op,) = chain.operations(world)
    assert op.request_metadata["frame_check"]["design"]["language"] == spoken


def test_l2_every_scene_she_asks_for_is_kept_and_kria_adds_only_up_to_four():
    """2 Jan 2027, Emir: "keep fal limit only". The fifth scene of one request was dropped."""
    said = [f"Now this is story number {name} today." for name in "one two six ten".split() * 2]
    said = [line.replace("story", f"story{n}") for n, line in enumerate(said)]
    words = [
        {"text": word, "start_s": 4 * n + 0.4 * at, "end_s": 4 * n + 0.4 * at + 0.35}
        for n, line in enumerate(said, 1)
        for at, word in enumerate(line.split())
    ]

    def ideas(asked: int) -> list[bool]:
        rows = [
            _idea(n, f"this is story{n - 1} number", f"Story {n}", asked=n <= asked)
            for n in range(1, 9)
        ]
        found = propose_scene_ideas(
            words, take_s=40.0, run_agent=lambda _: SceneProposerOutput(ideas=rows)
        )
        return [idea.asked for idea in found.ideas]

    assert ideas(asked=7) == [True] * 7
    assert ideas(asked=1) == [True, False, False, False]
