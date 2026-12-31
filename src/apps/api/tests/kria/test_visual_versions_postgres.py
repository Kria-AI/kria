"""Pictures, versions and "Not for me" for the cards of the AI visuals, through the routes the phone
calls. The numbers are rows V1 to V11 of docs/pipelines/visual-asks.md, written before the code. The
model that looks and the one that makes clips are fake; the rest is real.
"""

# ruff: noqa: F811 - the fixtures come from the suites of the asks and the ideas
from __future__ import annotations

import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import CreationThread, User
from app.services import visual_asks, visual_stills
from tests.fixtures import transition_clips as drawn
from tests.kria import cutaway_chat_chain as chain
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    footage,
    ok,
    pin,
    refused,
    save,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import (  # noqa: F401 - fixtures
    PLANE,
    SNOW,
    asked,
    call,
    cards,
    chat,
    finish,
    generated,
    made,
    tap,
    with_photo,
)
from tests.kria.test_visual_asks_postgres import world as asks_world  # noqa: F401
from tests.kria.test_visual_ideas_postgres import (  # noqa: F401 - fixtures
    WHALE,
    _database,
    look,
    pick,
    state,
    titles,
    world,
)
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

FOG = {**SNOW, "request": "Make it foggy", "prompt": "In Video 1, fill the street with soft fog."}


@pytest.fixture
def stored(monkeypatch):  # noqa: ANN001, ANN201
    """Every still by its path, and links that say which file they are for."""
    kept: dict[str, bytes] = {}
    upload = storage.upload_local_file

    def keeps(local: str, path: str, *rest: Any, **kw: Any) -> Any:
        if "/pool/stills/" not in path:
            return upload(local, path, *rest, **kw)
        kept[path] = Path(local).read_bytes()
        return path

    monkeypatch.setattr(storage, "upload_local_file", keeps)
    monkeypatch.setattr(storage, "signed_get_url", lambda path, *_a, **_k: f"https://link/{path}")
    return kept


def versions(world: Any) -> Any:
    return world.http(
        "GET",
        f"/plan-items/{world.edit.item_id}/visual-asks",
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )


def dismiss(world: Any, idea: dict[str, Any], dismissed: bool = True) -> Any:
    return world.http(
        "POST",
        f"/plan-items/{world.edit.item_id}/visual-ideas/{idea['id']}/dismiss",
        json={"dismissed": dismissed},
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )


def two_versions(world: Any, chat: Any) -> tuple[str, str]:
    return made(world, chat), made(world, chat, FOG)


@pytest.mark.parametrize("language", ["en", "tr", "de"])
@pytest.mark.parametrize("ask", [SNOW, PLANE])
def test_v1_no_sentence_names_a_price(world, chat, ask, language):
    import asyncio  # noqa: PLC0415

    chat(ask, language=language)
    asyncio.run(chain.run_enqueued(chat.rig))
    assert len(cards(world)) == 1
    with sync_session() as db:
        told = [str(event.content) for event in chain.events(world) if event.role == "assistant"]
        db.rollback()
    for word in ("price", "cost", "$", "fiyat", "Fiyat", "Preis", "kostet"):
        assert not any(word in sentence for sentence in told), told


def test_v1_an_older_app_still_buys_with_the_estimate(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    assert float(ok(call(world, ask_id))["estimate_usd"]) > 0
    assert ok(tap(world, ask_id))["state"] == "making"


def test_v2_reading_the_versions_changes_nothing(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    assert [row["state"] for row in ok(versions(world))["asks"]] == ["offered"]
    ok(tap(world, ask_id))
    world.work()
    before, events = state(world), len(chain.events(world))
    submits = len(world.fake.submits)
    assert [row["state"] for row in ok(versions(world))["asks"]] == ["ready"]
    assert generated(save(world)) == []
    assert (state(world), len(chain.events(world))) == (before, events)
    assert len(world.fake.submits) == submits
    assert finish(world, ask_id)["state"] == "placed"
    assert [row["state"] for row in ok(versions(world))["asks"]] == ["placed"]


def test_v3_an_older_version_she_picks_replaces_the_newer_one(world, chat):
    snow, fog = two_versions(world, chat)
    assert refused(call(world, snow, "/place", "POST")) == "ask_no_room"
    assert ok(call(world, snow, "/place", "POST", replace=True))["state"] == "placed"
    ok(call(world, fog))  # the newer card is read again
    shown = {row["ask_id"]: row["state"] for row in ok(versions(world))["asks"]}
    assert shown == {snow: "placed", fog: "removed"}
    assert len(generated(save(world))) == 1
    # The original, then the newer one again.
    ok(call(world, snow, method="DELETE"))
    assert generated(save(world)) == []
    assert ok(call(world, fog, "/place", "POST", replace=True))["state"] == "placed"


def test_v4_a_picture_she_placed_is_never_replaced(world, chat, monkeypatch):
    ask_id = made(world, chat)
    ok(call(world, ask_id, method="DELETE"))
    over = [{"id": "hers", "start_s": 5.0, "end_s": 6.0}]
    monkeypatch.setattr(visual_asks, "_pictures", lambda *_: over)
    assert refused(call(world, ask_id, "/place", "POST", replace=True)) == "ask_no_room"


def test_v5_the_card_shows_the_shot_as_the_video_does(world, chat, stored):
    with_photo(world, drawn.heic("lamp"))
    found = ok(look(world))["ideas"][0]
    [path] = [path for path in stored if found["still_url"].endswith(path)]
    assert path.startswith(f"users/{world.edit.user_id}/plan/{world.edit.item_id}/pool/")
    still = np.asarray(Image.open(io.BytesIO(stored[path])))
    lamp = Image.fromarray(drawn.scene("lamp", drawn.PORTRAIT)).resize(still.shape[1::-1])
    assert np.abs(still.astype(int) - np.asarray(lamp)).mean() < 8
    assert found["shot"] == 2
    ask = ok(pick(world, found))
    assert (ask["still_url"], ask["shot"], ask["line"]) == (
        *(found["still_url"], 2),
        WHALE["line"],
    )
    assert (ask["slot_id"], ask["clip_url"]) == (found["slot_id"], None)


def test_v5_an_ask_from_chat_has_the_picture_and_then_the_clip(world, chat, stored):
    [ask_id] = asked(world, chat, SNOW)
    ask = ok(call(world, ask_id))
    assert any(ask["still_url"].endswith(path) for path in stored) and ask["shot"] == 2
    ok(tap(world, ask_id))
    placed = finish(world, ask_id)
    assert placed["clip_url"].startswith("https://link/users/")
    assert placed["trim_s"] == 0.0
    assert placed["poster_url"]


@pytest.mark.parametrize("why", ["draw", "store", "link"])
def test_v5_without_a_picture_everything_else_works(world, chat, monkeypatch, why):
    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(why)

    if why == "draw":
        monkeypatch.setattr(visual_stills, "drawn", broken)
    elif why == "store":
        upload = storage.upload_local_file
        monkeypatch.setattr(
            storage,
            "upload_local_file",
            lambda local, path, *a, **k: (
                broken() if "/stills/" in path else upload(local, path, *a, **k)
            ),
        )
    else:
        monkeypatch.setattr(storage, "signed_get_url", broken)
    [ask_id] = asked(world, chat, SNOW)
    assert ok(call(world, ask_id))["still_url"] is None
    if why == "store":
        assert ok(look(world))["ideas"][0]["still_url"] is None
    if why != "link":  # fal opens the footage with a link
        assert ok(tap(world, ask_id))["state"] == "making"


def test_v6_not_for_me_stays_away_until_undo(world):
    whale, plane = ok(look(world))["ideas"]
    assert titles(ok(dismiss(world, whale))) == [plane["title"]]
    assert titles(ok(look(world))) == [plane["title"]]
    assert len(world.looker.calls) == 1
    world.looker.answer = []
    ok(look(world, another=True))
    prompt = world.looker.calls[-1]["prompt"]
    assert WHALE["line"] in prompt.split("Ideas they did not want")[1]
    assert WHALE["line"] not in prompt.split("Ideas they did not want")[0]
    assert titles(ok(dismiss(world, whale, False))) == [whale["title"], plane["title"]]


def test_v6_when_every_idea_is_refused_nothing_is_looked_at_by_itself(world):
    for idea in ok(look(world))["ideas"]:
        ok(dismiss(world, idea))
    assert ok(look(world))["code"] == "visual_no_ideas"
    assert len(world.looker.calls) == 1


def other_video(world: Any, creator_id: Any, unwanted: list[str], minutes: int = 0) -> None:
    ideas = [
        {"title": title, "line": f"{title} line.", "unwanted": flag}
        for title, flag in [*((title, True) for title in unwanted), ("Liked", False)]
    ]
    with sync_session() as db:
        db.add(
            CreationThread(
                creator_id=creator_id,
                state={"visual_ideas": {"ideas": ideas, "paid": 1, "looked": []}},
                updated_at=datetime.now(UTC) - timedelta(minutes=minutes),
            )
        )
        db.commit()


def test_v12_her_other_videos_tell_what_she_does_not_want(world):
    with sync_session() as db:
        stranger = User(email=f"{uuid.uuid4()}@example.com")
        db.add(stranger)
        db.commit()
        stranger_id = stranger.id
    me = world.edit.user_id
    other_video(world, me, ["Old one"], minutes=60)
    other_video(world, me, [f"Newer {n}" for n in range(5)], minutes=5)
    other_video(world, me, ["Oldest"], minutes=600)
    other_video(world, stranger_id, ["Strange"])
    whale, plane = ok(look(world))["ideas"]
    told = world.looker.calls[-1]["prompt"].split("Ideas they did not want")[1]
    assert all(f"Newer {n} line." in told for n in range(5)) and "Old one line." in told
    assert not any(word in told for word in ("Oldest", "Liked", "Strange"))
    ok(dismiss(world, whale))
    ok(look(world, another=True))
    told = world.looker.calls[-1]["prompt"].split("Ideas they did not want")[1]
    assert told.index(WHALE["line"]) < told.index("Newer 0")
    assert titles(ok(look(world))).count(plane["title"]) >= 1


def test_v7_ideas_for_one_shot(world):
    slot = ok(look(world))["ideas"][0]["slot_id"]
    three = [
        {**WHALE, "shot_id": "1", "title": f"Idea {n}", "line": f"Something {n}."} for n in range(4)
    ]
    world.looker.answer = [*three, {**WHALE, "shot_id": "2", "title": "Another shot"}]
    found = ok(look(world, slot_id=slot))
    assert len(world.looker.shots()) == 1
    assert {idea["slot_id"] for idea in found["ideas"]} == {slot}
    assert titles(found) == ["Idea 0", "Idea 1", "Idea 2", WHALE["title"]]
    ok(look(world, slot_id=slot))
    assert len(world.looker.calls) == 2
    assert ok(look(world, slot_id="gone"))["code"] == "visual_no_shots"


def test_v7_a_shot_with_a_version_can_get_another(world):
    whale = ok(look(world))["ideas"][0]
    ok(pick(world, whale))
    ok(tap(world, whale["id"]))
    finish(world, whale["id"])
    world.looker.answer = [{**WHALE, "shot_id": "1", "title": "Two whales"}]
    second = ok(look(world, slot_id=whale["slot_id"]))["ideas"][0]
    assert second["title"] == "Two whales"
    ok(pick(world, second))
    ok(tap(world, second["id"]))
    assert finish(world, second["id"])["state"] == "placed"
    assert len(generated(save(world))) == 1


def test_v8_a_picked_idea_has_one_card_in_the_chat(world):
    whale = ok(look(world))["ideas"][0]
    before = state(world)
    ok(pick(world, whale))
    ok(pick(world, whale))
    assert [card["ask_id"] for card in cards(world)] == [whale["id"]]
    [event] = chain.events(world, "visual_offer")
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        assert thread.revision == event.revision
    assert "visual_asks" not in before


def test_v9_a_file_that_does_not_open_is_named(world):
    photo = with_photo(world, b"not a picture")
    found = ok(look(world))
    assert [row["shot"] for row in found["skipped"]] == [2] and found["ideas"]
    assert ok(look(world))["skipped"] == found["skipped"]  # kept, no second look
    slot = found["skipped"][0]["slot_id"]
    assert ok(look(world, slot_id=slot))["skipped"] == found["skipped"]
    pin(world)
    assert photo and ok(look(world))["skipped"] == []


def capabilities(world: Any) -> dict[str, Any]:
    return ok(
        world.http(
            "GET",
            "/creation-threads/capabilities",
            headers={"X-Kria-Client-Protocol": str(world.protocol)},
        )
    )


def test_v10_the_app_knows_whether_it_may_ask(world, monkeypatch):
    assert capabilities(world)["visual_ideas"] is True
    monkeypatch.setattr(settings, "visual_asks_user_ids", [str(uuid.uuid4())])
    assert capabilities(world)["visual_ideas"] is False
    assert refused(look(world)) == "ask_unavailable"


def test_v11_another_creator_reads_and_changes_nothing(world, chat):
    idea = ok(look(world))["ideas"][0]
    with sync_session() as db:
        other = User(email=f"{uuid.uuid4()}@example.com")
        db.add(other)
        db.commit()
        for reads in (
            lambda: visual_asks.versions(db, other.id, world.edit.item_id),
            lambda: visual_asks.place(
                db, other.id, world.edit.item_id, uuid.UUID(idea["id"]), replace=True
            ),
        ):
            with pytest.raises(visual_asks.AskRefused):
                reads()
        from app.services import visual_ideas  # noqa: PLC0415

        with pytest.raises(visual_asks.AskRefused):
            visual_ideas.dismiss(
                db, other.id, world.edit.item_id, uuid.UUID(idea["id"]), dismissed=True
            )
        db.rollback()
    assert json.dumps(titles(ok(look(world)))).count(idea["title"]) == 1
