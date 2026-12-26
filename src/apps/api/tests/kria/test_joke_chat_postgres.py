"""Ask in chat for a joke clip (KRI-1826), on real Postgres, up to the clip in the video.

The copilot's and the idea writer's answers are HAND-WRITTEN. fal is a fake.

Failure list:
  K1 TR and EN ask: one idea card over the phrase, a reply in the chat's language, no price and
     nothing bought. Approved on the card, the clip ends as she reacts.
  K2 what she asked to see and the ideas already shown reach the writer; asking again adds an idea
     with its own clip and leaves the first one as it was. The copilot is told the ideas so far.
  K3 a task that runs twice, also after it died between the idea and its card, leaves one idea and
     one card, and asks the writer once.
  K4 a build without `punchlineClips`: the prompt has no joke family, the ask is dropped, and the
     card is hidden from it while a plain offer is not.
  K5 a Voiceover edit has no speaker to go back to: no joke family.
  K6 a phrase with no room, or one the video does not say, is refused in words; nothing starts.
  K7 the writer has no idea: one sentence, no card, and it is not tried again behind her back.
  K8 a joke and a plain clip in one message both start.
  K9 a joke whose task never ran is started by the redrive.
  K10 her own footage that shows the phrase is named beside the idea, which costs nothing.
"""

from __future__ import annotations

import pytest

from app.agents.punchline_idea import PunchlineIdeaOutput
from app.database import sync_session
from app.kria import cutaway_chat
from app.models import CreationThread
from app.services.client_protocol import bind_sending_build, set_client_features
from app.services.cutaways import idea_records
from app.tasks import scene_sets as scene_set_tasks
from tests.fixtures.fake_fal import fake_clip
from tests.kria import cutaway_chain
from tests.kria import cutaway_chat_chain as cc
from tests.kria import scene_set_chain as chain
from tests.kria.cutaway_chain import QUOTE, TURKISH_QUOTE
from tests.kria.test_cutaway_chat_postgres import _own_footage, _ready_voiceover_chat
from tests.services.scene_harness import require_test_database

require_test_database()

BALL = PunchlineIdeaOutput(
    object="minik bir top dağı",
    action="toplar kendi kendine yığılıyor",
    object_en="a tiny mountain of footballs",
    action_en="the balls pile up by themselves",
)


def _ask(*ops: dict, language: str = "tr", message: str = "bunu derken komik bir klip koy") -> dict:
    return {
        "message": message,
        "language": language,
        "copilot": {"intent": "edit", "confidence": 0.9, "reply": "Tamam.", "ops": list(ops)},
    }


def _joke(quote: str = TURKISH_QUOTE, **more) -> dict:  # noqa: ANN003
    return {"op": "request_joke", "quote": quote, **more}


@pytest.fixture(scope="module")
def clip() -> bytes:
    return fake_clip(duration_s=2)


@pytest.fixture
def world(monkeypatch, clip):  # noqa: ANN001, ANN201
    built = cutaway_chain.start_joke(monkeypatch, clip, BALL)
    yield built
    cutaway_chain.finish(built)


@pytest.fixture
def rig(world, monkeypatch):  # noqa: ANN001, ANN201
    return cc.install(world, monkeypatch)


@pytest.fixture
def asked(monkeypatch) -> list[dict]:  # noqa: ANN001
    """What the writer is given. Use after ``world``."""
    seen: list[dict] = []
    monkeypatch.setattr(
        "app.services.cutaway_ideas.write_idea", lambda **given: seen.append(given) or BALL
    )
    return seen


def _cards(world) -> list:  # noqa: ANN001
    return cc.events(world, "cutaway_idea")


def _ideas(world) -> list[dict]:  # noqa: ANN001
    with sync_session() as db:
        return idea_records(db.get(CreationThread, world.edit.thread_id))


def _said(world) -> list[str]:  # noqa: ANN001
    return [event.content for event in cc.events(world, "status_update")]


async def test_k1_a_turkish_ask_becomes_a_clip_that_ends_as_she_reacts(world, rig):
    turn = await cc.chat(world, rig, _ask(_joke()))
    assert turn["status"] == "completed", turn
    assert "şaka fikri" in turn["reply"] and "Klip oluştur" not in turn["reply"]
    assert turn["enqueued"] == 1 and _cards(world) == []
    assert await cc.run_enqueued(rig) == [["proposed"]]
    (card,) = _cards(world)
    (idea,) = world.ok("/ideas", method="GET")["ideas"]
    assert card.payload == {
        "v": 1,
        "item_id": str(world.edit.item_id),
        **{key: idea[key] for key in ("idea_id", "cutaway_id", "quote", "said_at_s")},
    }
    assert (idea["quote"], idea["status"], idea["by"]) == (TURKISH_QUOTE, "proposed", "kria")
    assert cc.events(world) == [] and world.operations() == [] and world.fake.submits == []

    path = f"/ideas/{idea['idea_id']}"
    assert world.refused("/quote", {"idea_id": idea["idea_id"]}) == "idea_not_approved"
    world.ok(f"{path}/approve")
    offer = world.ok("/quote", {"idea_id": idea["idea_id"]})
    made = world.ok("", {"idea_id": idea["idea_id"], "digest": offer["digest"]})
    assert made["cutaway_id"] == card.payload["cutaway_id"]
    world.work()
    shown = world.ok(f"/{made['cutaway_id']}/poll")
    assert shown["end_s"] == pytest.approx(idea["reaction_at_s"])
    assert len(world.fake.submits) == 1


async def test_k1_an_english_ask(monkeypatch, clip):
    world = cutaway_chain.start_joke(monkeypatch, clip, BALL, sentences=chain.SENTENCES)
    try:
        rig = cc.install(world, monkeypatch)
        turn = await cc.chat(world, rig, _ask(_joke(QUOTE), language="en", message="a joke clip"))
        assert "joke idea" in turn["reply"] and "approve" in turn["reply"]
        assert await cc.run_enqueued(rig) == [["proposed"]]
        assert _cards(world)[0].payload["quote"] == QUOTE
    finally:
        cutaway_chain.finish(world)


async def test_k2_asking_again_adds_an_idea_and_keeps_the_first(world, rig, asked):
    await cc.chat(world, rig, _ask(_joke()))
    await cc.run_enqueued(rig)
    (first,) = _ideas(world)
    await cc.chat(world, rig, _ask(_joke(idea="bir çim biçme makinesi")))
    prompt = rig.copilot.prompts[-1]
    assert "JOKE IDEAS" in prompt and BALL.object in prompt
    assert await cc.run_enqueued(rig) == [["proposed"]]
    kept, second = _ideas(world)
    assert kept == first and second["cutaway_id"] != first["cutaway_id"]
    assert [event.payload["idea_id"] for event in _cards(world)] == [
        first["idea_id"],
        second["idea_id"],
    ]
    assert (asked[0]["wish"], asked[0]["earlier"]) == ("", [])
    assert asked[1]["wish"] == "bir çim biçme makinesi"
    assert asked[1]["earlier"] == [f"{BALL.object}: {BALL.action}"]


@pytest.mark.parametrize("died", [False, True], ids=["redelivered", "died before the card"])
async def test_k3_a_task_that_runs_twice_starts_one_idea(world, rig, asked, monkeypatch, died):
    await cc.chat(world, rig, _ask(_joke()))
    job = dict(rig.enqueued[0])
    if died:
        real = cutaway_chat._locked

        async def dies(*_a):  # noqa: ANN002, ANN202
            raise RuntimeError("worker killed")

        monkeypatch.setattr(cutaway_chat, "_locked", dies)
        with pytest.raises(RuntimeError):
            await cc.run_enqueued(rig)
        assert len(_ideas(world)) == 1 and _cards(world) == []
        monkeypatch.setattr(cutaway_chat, "_locked", real)
    else:
        await cc.run_enqueued(rig)
    rig.enqueued.append(job)
    assert await cc.run_enqueued(rig) == [["proposed" if died else "exists"]]
    assert len(asked) == len(_ideas(world)) == len(_cards(world)) == 1


async def test_k4_a_build_without_jokes_is_offered_none(world, rig):
    set_client_features("sceneSets,generatedCutaways")
    turn = await cc.chat(world, rig, _ask(_joke()))
    assert not turn["cutaway_actions"] and turn["enqueued"] == 0
    prompt = rig.copilot.prompts[0]
    assert "GENERATED CLIPS FROM CHAT" in prompt
    assert "JOKE" not in prompt and "request_joke" not in prompt


async def test_k4_the_card_is_hidden_from_an_app_that_cannot_show_it(world, rig):
    await cc.chat(world, rig, _ask(_joke(), {"op": "request_cutaway", "quote": "3 maç kazandık"}))
    await cc.run_enqueued(rig)
    rows = [*cc.events(world), *_cards(world)]
    assert [row.event_type for row in rows] == ["cutaway_offer", "cutaway_idea"]
    for features, shown in (
        ("generatedCutaways,punchlineClips", rows),
        ("generatedCutaways", rows[:1]),
        ("punchlineClips", []),
    ):
        bind_sending_build(99)
        set_client_features(features)
        assert cutaway_chat.visible_events(rows) == shown, features


async def test_k5_a_voiceover_has_no_jokes(world, rig, monkeypatch):
    cutaway_chain.make_it_a_voiceover(world, monkeypatch, sentences=cutaway_chain.TURKISH)
    _ready_voiceover_chat(world)
    turn = await cc.chat(world, rig, _ask(_joke()))
    assert not turn["cutaway_actions"]
    prompt = rig.copilot.prompts[0]
    assert "GENERATED CLIPS FROM CHAT" in prompt and "JOKE" not in prompt


@pytest.mark.parametrize(
    ("quote", "why"),
    [("gol", "çok kısa"), ("aya gittim", "Videoda bu sözler geçmiyor")],
    ids=["short", "not said"],
)
async def test_k6_a_phrase_that_cannot_carry_a_joke_is_refused(world, rig, asked, quote, why):
    turn = await cc.chat(world, rig, _ask(_joke(quote)))
    assert turn["status"] == "completed" and why in turn["reply"]
    assert not turn["cutaway_actions"] and turn["enqueued"] == 0
    assert asked == [] and _ideas(world) == []


async def test_k7_no_idea_is_said_once(world, rig, monkeypatch):
    monkeypatch.setattr("app.services.cutaway_ideas.write_idea", lambda **_given: None)
    turn = await cc.chat(world, rig, _ask(_joke()))
    job = dict(rig.enqueued[0])
    assert await cc.run_enqueued(rig) == [["refused"]]
    rig.enqueued.append(job)
    assert await cc.run_enqueued(rig) == [["exists"]]
    assert [line for line in _said(world) if "şaka fikri" in line] == [
        "Kria'nın şu anda bir şaka fikri yok. Kendi fikrini yaz ya da yeniden dene."
    ]
    assert _cards(world) == [] and _ideas(world) == []
    cc.age_turn(turn["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 10)
    assert cc.redrive() == 0


async def test_k8_a_joke_and_a_clip_in_one_message_both_start(world, rig):
    plain = {"op": "request_cutaway", "quote": "3 maç kazandık"}
    turn = await cc.chat(world, rig, _ask(plain, _joke()))
    assert "Klip oluştur" in turn["reply"] and "şaka fikri" in turn["reply"]
    assert await cc.run_enqueued(rig) == [["offered", "proposed"]]
    assert len(cc.events(world)) == len(_cards(world)) == 1


async def test_k9_a_lost_joke_is_redriven(world, rig):
    turn = await cc.chat(world, rig, _ask(_joke()))
    rig.enqueued.clear()
    cc.age_turn(turn["turn_id"], seconds=scene_set_tasks.CHAT_REDRIVE_GRACE_S + 10)
    assert cc.redrive() == 1
    assert await cc.run_enqueued(rig) == [["proposed"]]


async def test_k10_her_own_footage_is_named_beside_the_idea(world, rig):
    _own_footage(world, user_context="12 gol attım, sezon özeti")
    turn = await cc.chat(world, rig, _ask(_joke()))
    assert "sezon özeti" in turn["reply"] and "şaka fikri" in turn["reply"]
    assert await cc.run_enqueued(rig) == [["proposed"]]
