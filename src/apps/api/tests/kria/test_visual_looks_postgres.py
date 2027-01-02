"""One look for the whole video, from chat to the clips in it. The numbers are rows L1 to L12 of
docs/pipelines/visual-asks.md, written before the code. The copilot's answers are HAND-WRITTEN and
the models are fake; the turn, the routes, the ledger, the draft and the Save are real.
"""

# ruff: noqa: F811 - the fixtures come from the suites of the asks and the previews
from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from sqlalchemy import func, update

from app.config import settings
from app.database import sync_session
from app.models import CreationThread, GeneratedMediaOperation, PlanItemAsset
from app.services import clip_inputs, fal_video_jobs, visual_asks, visual_looks, visual_previews
from app.services.client_protocol import set_client_features
from app.services.generated_media_consent import GENERATED_MEDIA_CONSENT_VERSION
from app.services.generated_media_transport import ProviderRejected
from tests.fixtures import transition_clips as drawn
from tests.kria import cutaway_chat_chain as chain
from tests.kria import effect_group_chain as phone
from tests.kria import scene_chat_chain as sc
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    clips,
    footage,
    hers,
    ok,
    pin,
    refused,
    save,
    slots,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import (  # noqa: F401 - fixtures
    SNOW,
    chat,
    consent,
    generated,
    made,
    with_photo,
)
from tests.kria.test_visual_asks_postgres import call as ask_call
from tests.kria.test_visual_asks_postgres import world as asks_world  # noqa: F401
from tests.kria.test_visual_ideas_postgres import _database, state  # noqa: F401 - fixtures
from tests.kria.test_visual_ideas_postgres import world as ideas_world  # noqa: F401
from tests.kria.test_visual_previews_postgres import FOLLOWS, draw, preview
from tests.kria.test_visual_previews_postgres import world as previews_world  # noqa: F401
from tests.kria.test_visual_versions_postgres import stored  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

PAINT = {
    **{"op": "request_look", "title": "Oil on canvas", "request": "The whole video as a painting"},
    "prompt": "The whole picture becomes a loose oil painting on canvas.",
}


@pytest.fixture
def world(previews_world, monkeypatch):  # noqa: ANN001, ANN201
    previews_world.features += ",visualLooks"
    previews_world.shots = []
    short(previews_world)
    monkeypatch.setattr(visual_looks, "enqueue", lambda *order: previews_world.shots.append(order))
    return previews_world


def short(world: Any) -> None:
    """Two seconds a shot: three of them fit the cap of a test run."""
    pin(world, durations=(2.0, 2.0, 2.0))


def offers(world: Any) -> list[dict[str, Any]]:
    return [event.payload for event in chain.events(world, "visual_look_offer")]


def wanted(world: Any, chat: Any, **more: Any) -> str:
    """Asked for in chat. The id of the look on its card."""
    before = len(offers(world))
    world.said = chat({**PAINT, **more}, message="make it all a painting")["reply"]
    asyncio.run(chain.run_enqueued(chat.rig))
    [card] = offers(world)[before:]
    return card["look_id"]


def call(world: Any, look_id: str, path: str = "", method: str = "GET", **body: Any) -> Any:
    who = {"user_id": body.pop("user_id")} if "user_id" in body else {}
    return world.http(
        method,
        f"/plan-items/{world.edit.item_id}/visual-looks/{look_id}{path}",
        json=body or None,
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
        **who,
    )


def tap(world: Any, look_id: str, usd: str | None = None) -> Any:
    usd = usd or ok(call(world, look_id))["estimate_usd"]
    return call(world, look_id, "/make", "POST", estimate_usd=usd)


def run(world: Any) -> list[str]:
    """What the worker does with the messages that are waiting, each once."""
    orders, world.shots[:] = list(world.shots), []
    return [told for order in orders for told in visual_looks.make_shots(*order)]


def drawn_all(world: Any, look: dict[str, Any]) -> None:
    for _ in range(3):
        for ask in look["asks"]:
            ok(preview(world, ask["ask_id"]))
        draw(world)


def finish(world: Any, look_id: str) -> dict[str, Any]:
    for _ in range(4):
        world.work()
        phone.posters(world)
        seen = ok(call(world, look_id))
        if seen["state"] != "making":
            break
    return seen


def test_l1_an_app_that_cannot_draw_the_card_never_sees_one(world, chat):
    look_id = wanted(world, chat)
    kept = world.features
    world.features = kept.replace(",visualLooks", "")
    thread = f"/creation-threads/{world.edit.thread_id}"
    headers = {"X-Kria-Client-Protocol": str(world.protocol)}
    assert "visual_look_offer" not in world.http("GET", thread, headers=headers).text
    assert call(world, look_id).status_code in (404, 409, 426)
    set_client_features(world.features)
    chat(PAINT, message="make it all a painting")
    asyncio.run(chain.run_enqueued(chat.rig))
    assert len(offers(world)) == 1
    assert "ONE LOOK FOR" not in sc.copilot_saw(chat.rig)
    world.features = kept
    assert "visual_look_offer" in world.http("GET", thread, headers=headers).text


def test_a_look_from_her_words_to_every_shot_and_back(world, chat):
    before = save(world)
    short(world)
    look_id = wanted(world, chat)
    assert "every shot" in world.said and "until you tap" in world.said
    look = ok(call(world, look_id))
    assert (look["state"], look["shots"], look["of"]) == ("offered", 3, 3)
    assert (look["title"], look["estimate_usd"], len(look["asks"])) == ("Oil on canvas", "1.23", 3)
    assert world.fake.submits == [] and world.orders == []
    drawn_all(world, look)
    assert ok(tap(world, look_id))["state"] == "making"
    assert run(world) == ["made"] * 3
    assert all(
        sent["payload"]["prompt"].startswith(f"{FOLLOWS}{PAINT['prompt']}")
        for sent in world.fake.submits
    )
    done = finish(world, look_id)
    assert (done["state"], done["placed"], done["missing"]) == ("placed", 3, 0)
    result = save(world)
    assert [clip.timeline_start for clip in generated(result)] == [0.0, 2.0, 4.0]
    assert hers(result) == hers(before)


def test_l2_the_others_wait_for_the_first_and_are_drawn_like_it(world, chat):
    look = ok(call(world, wanted(world, chat)))
    first, *others = [ask["ask_id"] for ask in look["asks"]]
    for ask_id in (*others, first):
        assert ok(preview(world, ask_id))["state"] == "drawing"
    assert len(world.orders) == 1  # whoever asks first, one is drawn first
    assert draw(world) == ["ready"]
    for ask_id in (first, *others):
        ok(preview(world, ask_id))
    assert draw(world) == ["ready"] * 2
    assert [len(more) for more in world.artist.more] == [0, 1, 1]
    [leader] = world.artist.more[1]
    red = np.asarray(leader)[leader.height // 2, leader.width // 2]
    assert red[0] > 180 and red[1] < 60  # the finished picture, not her footage
    assert "Image 2" in world.artist.calls[1][0].prompt
    assert "Image 2" not in world.artist.calls[0][0].prompt


def test_l2_when_the_first_is_refused_the_next_one_leads(world, chat):
    look = ok(call(world, wanted(world, chat)))
    ids = [ask["ask_id"] for ask in look["asks"]]
    for ask_id in ids:
        ok(preview(world, ask_id))
    world.artist.fails = ProviderRejected(retryable=False, status_code=400)
    draw(world)
    world.artist.fails = None
    for _ in range(3):
        for ask_id in ids:
            ok(preview(world, ask_id))
        draw(world)
    states = [ok(preview(world, ask_id))["state"] for ask_id in ids]
    assert sorted(states) == ["none", "ready", "ready"]
    assert [len(more) for more in world.artist.more] == [0, 0, 1]


def test_l3_the_photo_she_chose_gives_the_first_picture_its_look(world, chat):
    photo_id = with_photo(world, drawn.heic("lamp"))
    look = ok(call(world, wanted(world, chat, photo_id=photo_id)))
    assert photo_id in sc.copilot_saw(chat.rig)
    drawn_all(world, look)
    assert [len(more) for more in world.artist.more] == [1, 1, 1]
    words = [request.prompt for request, _ in world.artist.calls]
    assert "a photo that has the look" in words[0] and "nothing of its content" in words[0]
    assert "a photo that has the look" not in words[1]


def in_visuals(world: Any, content: bytes) -> str:
    """A photo she added with her message: in Visuals, not in the video."""
    asset_id = uuid.uuid4()
    path = f"users/{world.edit.user_id}/{asset_id}.heic"
    with sync_session() as db:
        db.add(
            PlanItemAsset(
                **{"id": asset_id, "plan_item_id": world.edit.item_id, "kind": "image"},
                **{"user_id": world.edit.user_id, "status": "analyzing", "media_status": "pending"},
                **{"gcs_path": path, "gcs_generation": 7},  # an upload has no hash
            )
        )
        db.commit()
    world.photos[path] = content
    return str(asset_id)


def test_l3_a_photo_that_is_not_in_the_video_works_too(world, chat):
    photo_id = in_visuals(world, drawn.heic("lamp"))
    look = ok(call(world, wanted(world, chat, photo_id=photo_id)))
    drawn_all(world, look)
    assert [len(more) for more in world.artist.more] == [1, 1, 1]


def test_l3_a_photo_of_another_video_is_not_taken(world, chat):
    with sync_session() as db:
        other = uuid.uuid4()
        assert str(other) not in [
            row["id"] for row in visual_looks.photos(db, world.edit.user_id, world.edit.item_id)
        ]
    chat({**PAINT, "photo_id": str(other)}, message="like this photo")
    asyncio.run(chain.run_enqueued(chat.rig))
    assert offers(world) == [] and world.orders == []


def test_l3_a_photo_that_is_gone_is_not_sent(world, chat):
    photo_id = in_visuals(world, drawn.heic("lamp"))
    look = ok(call(world, wanted(world, chat, photo_id=photo_id)))
    with sync_session() as db:
        db.delete(db.get(PlanItemAsset, uuid.UUID(photo_id)))
        db.commit()
    for ask in look["asks"]:
        ok(preview(world, ask["ask_id"]))
    draw(world)
    assert world.artist.calls == []
    # The words speak of a photo nobody has seen: no clip is bought from them.
    assert ok(tap(world, look["look_id"]))["state"] == "making"
    for _ in range(3):
        run(world)
        draw(world)
    told = ok(call(world, look["look_id"]))
    assert told["state"] == "failed" and "photo" in told["asks"][0]["message"]
    assert world.fake.submits == []


def test_l4_two_taps_and_a_message_that_comes_twice_buy_once(world, chat):
    look_id = wanted(world, chat)
    drawn_all(world, ok(call(world, look_id)))
    ok(tap(world, look_id, "1.23")), ok(tap(world, look_id, "1.23"))
    assert len(world.shots) == 1 and len(world.shots[0][3]) == 3
    world.shots *= 2
    run(world)
    finish(world, look_id)
    ok(tap(world, look_id, "1.23"))
    run(world)
    assert len(world.fake.submits) == len(world.operations()) == 3


def test_l5_a_tap_before_the_pictures_draws_them_first(world, chat):
    look_id = wanted(world, chat)
    ok(tap(world, look_id))
    assert run(world) == ["waits"] * 3 and world.fake.submits == []
    assert [order[-1] for order in world.shots] == [1, 1, 1]
    draw(world)
    assert sorted(run(world)) == ["made", "waits", "waits"]
    draw(world)
    assert run(world) == ["made", "made"]
    assert all(s["payload"]["prompt"].startswith(FOLLOWS) for s in world.fake.submits)


def test_l5_a_picture_that_never_comes_does_not_hold_the_clip(world, chat):
    look_id = wanted(world, chat)
    ok(tap(world, look_id))
    world.shots[:] = [(*order[:5], visual_looks._WAITS) for order in world.shots]
    assert run(world) == ["made"] * 3
    assert all(s["payload"]["prompt"].startswith(PAINT["prompt"]) for s in world.fake.submits)


def test_l6_one_shot_that_is_gone_leaves_the_others(world, chat):
    look_id = wanted(world, chat)
    drawn_all(world, ok(call(world, look_id)))
    ok(tap(world, look_id))
    kept = slots(world)
    save(world, timeline_slots=[kept[0], kept[2]])
    assert sorted(run(world)) == ["made", "made", "refused"]
    done = finish(world, look_id)
    assert (done["state"], done["placed"], done["shots"], done["missing"]) == ("placed", 2, 2, 0)


def test_l6_another_tap_makes_only_the_missing_ones(world, chat, monkeypatch):
    look_id = wanted(world, chat)
    drawn_all(world, ok(call(world, look_id)))
    ok(tap(world, look_id))
    [(owner, item, look, [first, *rest], *more)] = world.shots
    world.shots[:] = [(owner, item, look, [first], *more)]
    run(world)
    with monkeypatch.context() as patched:
        patched.setattr(settings, "visual_asks_user_ids", [])
        world.shots[:] = [(owner, item, look, rest, *more)]
        assert run(world) == ["refused"] * 2
    done = finish(world, look_id)
    assert (done["state"], done["placed"], done["missing"]) == ("placed", 1, 2)
    assert done["estimate_usd"] == "0.82"
    ok(tap(world, look_id))
    assert run(world) == ["made"] * 2
    assert finish(world, look_id)["placed"] == 3
    assert len(world.fake.submits) == 3


def aged(world: Any, look_id: str) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id, with_for_update=True)
        looks = dict(thread.state[visual_looks.STATE_KEY])
        at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        looks[look_id] = {**looks[look_id], "sent_at": at}
        thread.state = {**thread.state, visual_looks.STATE_KEY: looks}
        db.commit()


def test_l7_a_lost_message_is_sent_again_then_given_up(world, chat):
    look_id = wanted(world, chat)
    ok(tap(world, look_id))
    for _ in range(2):
        world.shots.clear()
        assert ok(call(world, look_id))["state"] == "making" and world.shots == []
        aged(world, look_id)
        assert ok(call(world, look_id))["state"] == "making" and len(world.shots) == 1
    aged(world, look_id)
    ok(call(world, look_id))
    lost = ok(call(world, look_id))
    assert (lost["state"], lost["missing"]) == ("failed", 3)
    assert lost["asks"][0]["message"]
    assert run(world) == ["skipped"] * 3 and world.fake.submits == []


def test_l8_shots_that_cannot_change_are_left_out_and_said(world, chat, monkeypatch):
    def seat(edit: Any, shown: Any, slot_id: str, kind: Any) -> Any:
        place = first(edit, shown, slot_id, kind)
        if place.start_s == 4.0:  # as for a sped up, tilted or frozen shot
            raise visual_asks.AskRefused("ask_clip_unusable")
        return place

    first = visual_asks.seat
    monkeypatch.setattr(visual_asks, "seat", seat)
    look = ok(call(world, wanted(world, chat)))
    assert "2 of your 3 shots" in world.said
    assert (look["shots"], look["of"]) == (2, 3)


def test_l8_long_shots_are_said(world, chat):
    pin(world, durations=(4.0, 7.0, 4.0))
    wanted(world, chat)
    assert "first 5 seconds" in world.said


def test_l15_a_shot_that_waits_for_its_turn_is_drawn_in_the_end(world, chat, monkeypatch):
    monkeypatch.setattr(visual_previews, "_AT_A_TIME", 1)
    look = ok(call(world, wanted(world, chat)))
    first, second, third = (ask["ask_id"] for ask in look["asks"])
    ok(preview(world, first))
    assert draw(world) == ["ready"]
    ok(preview(world, second))
    for _ in range(3):  # however often its card asks, its turn has not come
        assert ok(preview(world, third))["state"] == "drawing"
    assert len(world.orders) == 1
    assert draw(world) == ["ready"]
    ok(preview(world, third))
    assert draw(world) == ["ready"]
    assert ok(preview(world, third))["state"] == "ready"


def all_in(world: Any, chat: Any) -> str:
    look_id = wanted(world, chat)
    drawn_all(world, ok(call(world, look_id)))
    ok(tap(world, look_id))
    run(world)
    assert finish(world, look_id)["placed"] == 3
    return look_id


def test_l9_one_step_out_and_back(world, chat):
    before = save(world)
    short(world)
    look_id = all_in(world, chat)
    assert ok(call(world, look_id, method="DELETE"))["state"] == "removed"
    assert clips(save(world)) == clips(before)
    assert ok(call(world, look_id))["state"] == "removed"  # reading does not put it back
    assert ok(call(world, look_id, "/place", "POST"))["placed"] == 3


def test_l9_undo_takes_the_one_step_back(world, chat):
    look_id = all_in(world, chat)
    ok(call(world, look_id, method="DELETE"))
    assert phone.undo(world).status_code == 200
    assert ok(call(world, look_id))["placed"] == 3


def test_l9_a_newer_change_of_one_shot_stays(world, chat):
    look_id = all_in(world, chat)
    newer = made(world, chat)
    assert ok(call(world, look_id, method="DELETE"))["placed"] == 0
    assert ok(ask_call(world, newer))["state"] == "placed"


def test_l10_never_more_than_the_card_says(world, chat):
    look_id = wanted(world, chat)
    assert refused(tap(world, look_id, "1.22")) == "ask_changed"
    assert world.shots == [] and world.fake.submits == [] and world.ledger() == []


def test_l11_it_is_hers_alone_and_the_words_stay_here(world, chat):
    look_id = wanted(world, chat)
    headers = {"X-Kria-Client-Protocol": str(world.protocol)}
    shown = world.http("GET", f"/creation-threads/{world.edit.thread_id}", headers=headers)
    assert shown.status_code == 200 and PAINT["prompt"] not in shown.text
    assert visual_looks.STATE_KEY in state(world)
    assert PAINT["prompt"] not in call(world, look_id).text
    assert refused(call(world, str(uuid.uuid4()))) == "ask_not_found"


def test_l12_nothing_is_ordered_without_her_yes(world, chat):
    look_id = wanted(world, chat)
    consent(world, GENERATED_MEDIA_CONSENT_VERSION)
    answer = tap(world, look_id)
    assert answer.status_code == 403
    assert world.shots == [] and world.fake.submits == [] and world.ledger() == []


def test_l17_her_app_hears_of_a_finished_clip_while_the_worker_is_busy(world, chat, monkeypatch):
    """2 Jan 2027: twelve clips were ordered at once and a finished one was noticed up to 148 s
    late, because the worker that asks fal was drawing previews."""
    asked: list[uuid.UUID] = []

    def beside(operation_id: uuid.UUID, attempt: int) -> None:
        asked.append(operation_id)
        fal_video_jobs.poll_video_job(operation_id, attempt=attempt, client=world.fake.client())

    monkeypatch.setattr(fal_video_jobs, "beside", beside)
    look_id = wanted(world, chat)
    drawn_all(world, ok(call(world, look_id)))
    ok(tap(world, look_id))
    run(world)
    stuck = [message for message in world.queue if message[0] == "poll"]
    world.queue[:] = [message for message in world.queue if message[0] != "poll"]
    ok(call(world, look_id))
    assert asked == [], "the worker has its turn first"
    with sync_session() as db:
        db.execute(update(GeneratedMediaOperation).values(updated_at=func.now() - timedelta(0, 20)))
        db.commit()
    for _ in range(3):
        ok(call(world, look_id))
    assert len(asked) == len(set(asked)) == 3, "each once, however often she reads"
    assert finish(world, look_id)["state"] == "placed"
    world.queue += stuck
    world.work()
    assert len(world.fake.submits) == len(world.operations()) == 3


def test_l16_a_short_photo_takes_the_picture_she_saw_and_costs_no_clip(world, chat):
    """2 Jan 2027: six of Emir's sixteen clips were photos shown for under a second, and each was
    sent to fal and paid as 2 seconds of video."""
    photo = with_photo(world, drawn.heic("lamp"), durations=(2.0, 2.0, 2.0))
    look_id = wanted(world, chat)
    look = ok(call(world, look_id))
    drawn_all(world, look)
    ok(tap(world, look_id))
    assert run(world) == ["made"] * 3
    assert len(world.fake.submits) == 2
    ok(tap(world, look_id, "1.23"))
    run(world)
    assert len(world.fake.submits) == 2 and len(world.operations()) == 3, "once, however she taps"
    assert finish(world, look_id)["state"] == "placed"
    made_by_kria = [c for c in generated(save(world)) if photo not in c.source_asset_id]
    assert len(made_by_kria) == 3
    still = next(row for row in world.operations() if row.provider_request_id is None)
    assert still.actual_usd == 0 and still.asset_id


def test_l18_the_clips_of_a_look_are_sent_together_and_cut_one_at_a_time(world, chat, monkeypatch):
    """2 Jan 2027: the clips of a look were prepared two at a time."""
    together, cutting, overlaps = threading.Barrier(3, timeout=20), threading.Lock(), []
    cut, store = clip_inputs.cut_clip, clip_inputs.store_clip

    def one_cut(*args: Any, **more: Any) -> Any:
        overlaps.append(not cutting.acquire(blocking=False))
        try:
            return cut(*args, **more)
        finally:
            cutting.release()

    def upload(*args: Any, **more: Any) -> Any:
        together.wait()  # breaks unless all three are on their way
        return store(*args, **more)

    look_id = wanted(world, chat)
    drawn_all(world, ok(call(world, look_id)))
    ok(tap(world, look_id))
    monkeypatch.setattr(clip_inputs, "cut_clip", one_cut)
    monkeypatch.setattr(clip_inputs, "store_clip", upload)
    assert run(world) == ["made"] * 3
    assert overlaps == [False] * 3
    assert len(world.fake.submits) == len(world.operations()) == 3
    assert finish(world, look_id)["placed"] == 3
