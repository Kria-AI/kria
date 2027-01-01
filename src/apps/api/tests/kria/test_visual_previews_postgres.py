"""The picture of a change before its clip is made, through the routes the phone calls. The numbers
are rows W1 to W12 of docs/pipelines/visual-asks.md, written before the code. The models are fake;
the frames, the ledger, the order and the stored files are real.
"""

# ruff: noqa: F811 - the fixtures come from the suites of the asks and the ideas
from __future__ import annotations

import io
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import text

from app.config import settings
from app.database import sync_session
from app.models import CreationThread, User
from app.services import visual_asks, visual_previews
from app.services.generated_asset_contracts import GeneratedAsset
from app.services.generated_media_transport import OpenAIGeneratedTransport, ProviderRejected
from tests.fixtures import transition_clips as drawn
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    footage,
    ok,
    pin,
    refused,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import (  # noqa: F401 - fixtures
    PLANE,
    SNOW,
    asked,
    call,
    chat,
    finish,
    tap,
    with_photo,
)
from tests.kria.test_visual_asks_postgres import world as asks_world  # noqa: F401
from tests.kria.test_visual_checks_postgres import BAD, GOOD, steps
from tests.kria.test_visual_checks_postgres import Looker as Checker
from tests.kria.test_visual_ideas_postgres import (  # noqa: F401 - fixtures
    _database,
    look,
    pick,
    state,
)
from tests.kria.test_visual_ideas_postgres import world as ideas_world  # noqa: F401
from tests.kria.test_visual_versions_postgres import stored  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

FOLLOWS = "Change Video 1 so that it looks like Image 1: "
MARGIN, RED = (128, 128, 128), (220, 20, 20)


class Artist:
    """The picture model: her photo with a red square in the middle, margins left alone."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, Image.Image]] = []
        self.more: list[list[Image.Image]] = []  # the pictures sent along, for each call
        self.fails: Exception | None = None

    def edit(
        self, _transport: Any, request: Any, reference: bytes, *more: bytes
    ) -> GeneratedAsset:
        sheet = Image.open(io.BytesIO(reference)).convert("RGB")
        self.calls.append((request, sheet))
        self.more.append([Image.open(io.BytesIO(data)).convert("RGB") for data in more])
        if self.fails:
            raise self.fails
        answer = sheet.copy()
        x, y = answer.width // 2, answer.height // 2
        answer.paste(RED, (x - 100, y - 100, x + 100, y + 100))
        out = io.BytesIO()
        answer.save(out, format="PNG")
        usage = {
            **{"input_tokens": 1100, "output_tokens": 500, "total_tokens": 1600},
            "input_tokens_details": {"text_tokens": 100, "image_tokens": 1000},
        }
        return GeneratedAsset(out.getvalue(), "image/png", "gpt-image-2.5-sunburst", usage)


@pytest.fixture
def world(ideas_world, stored, monkeypatch):  # noqa: ANN001, ANN201
    artist = Artist()
    monkeypatch.setattr(OpenAIGeneratedTransport, "edit", lambda *a: artist.edit(*a))
    ideas_world.artist, ideas_world.stored, ideas_world.orders = artist, stored, []
    monkeypatch.setattr(visual_previews, "enqueue", lambda *order: ideas_world.orders.append(order))
    return ideas_world


def preview(world: Any, wanted_id: str, **who: Any) -> Any:
    return world.http(
        "POST",
        f"/plan-items/{world.edit.item_id}/visual-previews/{wanted_id}",
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
        **who,
    )


def draw(world: Any) -> list[str]:
    orders, world.orders[:] = list(world.orders), []
    return [visual_previews.draw(*order) for order in orders]


def seen(world: Any, wanted_id: str) -> dict[str, Any]:
    """Asked for, drawn and read."""
    assert ok(preview(world, wanted_id)) == {"state": "drawing", "preview_url": None}
    assert draw(world) == ["ready"]
    answer = ok(preview(world, wanted_id))
    assert answer["state"] == "ready"
    return answer


def make(world: Any, ask_id: str, **body: Any) -> Any:
    usd = ok(call(world, ask_id))["estimate_usd"]
    return call(world, ask_id, "/make", "POST", estimate_usd=usd, **body)


def aged(world: Any, wanted_id: str, minutes: int) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id, with_for_update=True)
        rows = dict(thread.state[visual_previews.STATE_KEY])
        at = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
        rows[wanted_id] = {**rows[wanted_id], "at": at}
        thread.state = {**thread.state, visual_previews.STATE_KEY: rows}
        db.commit()


def test_w1_a_clip_can_be_made_before_or_without_a_preview(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    assert ok(preview(world, ask_id))["state"] == "drawing"
    assert ok(tap(world, ask_id))["state"] == "making"
    assert world.fake.submits[0]["payload"]["prompt"] == SNOW["prompt"]
    assert finish(world, ask_id)["state"] == "placed"


def test_w1_a_new_clip_has_no_preview(world, chat):
    [ask_id] = asked(world, chat, PLANE)
    assert ok(preview(world, ask_id)) == {"state": "none", "preview_url": None}
    assert world.orders == []


def test_w2_one_picture_however_often_it_is_asked_for(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    for _ in range(3):
        assert ok(preview(world, ask_id))["state"] == "drawing"
    [order] = world.orders
    assert draw(world) == ["ready"]
    assert visual_previews.draw(*order) == "skipped"
    assert ok(preview(world, ask_id))["state"] == "ready"
    assert (len(world.artist.calls), world.orders) == (1, [])


def test_w2_a_message_that_comes_twice_at_once_pays_once(world, chat, monkeypatch):
    [ask_id] = asked(world, chat, SNOW)
    ok(preview(world, ask_id))
    [order] = world.orders
    again, first = [], world.artist.edit

    def slow(*call_: Any) -> GeneratedAsset:
        again.append(visual_previews.draw(*order))
        return first(*call_)

    monkeypatch.setattr(OpenAIGeneratedTransport, "edit", slow)
    assert draw(world) == ["ready"]
    assert (again, len(world.artist.calls)) == (["skipped"], 1)
    assert ok(preview(world, ask_id))["state"] == "ready"


def charges(wanted_id: str) -> list[str]:
    with sync_session() as db:
        found = text("SELECT status FROM ai_cost_reservations WHERE idempotency_key LIKE :key")
        return list(db.execute(found, {"key": f"visual_preview:{wanted_id}%"}).scalars())


@pytest.mark.parametrize("ends", ["ready", "late", "silent"])
def test_w2_a_second_try_never_pays_while_the_first_is_at_the_model(world, chat, monkeypatch, ends):
    [ask_id] = asked(world, chat, SNOW)
    ok(preview(world, ask_id))
    [first] = world.orders
    world.orders.clear()
    started, released, told = threading.Event(), threading.Event(), []
    edit = world.artist.edit

    def slow(*call_: Any) -> GeneratedAsset:
        started.set()
        assert released.wait(60)
        return edit(*call_)

    monkeypatch.setattr(OpenAIGeneratedTransport, "edit", slow)
    worker = threading.Thread(target=lambda: told.append(visual_previews.draw(*first)))
    worker.start()
    try:
        assert started.wait(60)
        aged(world, ask_id, 4)
        assert ok(preview(world, ask_id))["state"] == "drawing"
        assert [order[-1] for order in world.orders] == [2]
        assert draw(world) == ["skipped"]
        if ends == "late":  # the card has stopped waiting
            aged(world, ask_id, 4)
            assert ok(preview(world, ask_id))["state"] == "none"
        if ends == "silent":
            world.artist.fails = TimeoutError()
    finally:
        released.set()
        worker.join(60)
    assert len(world.artist.calls) == 1
    row = state(world)[visual_previews.STATE_KEY][ask_id]
    if ends == "silent":
        assert (told, charges(ask_id)) == (["none"], ["unknown"])
        assert (row["state"], row["attempt"]) == ("drawing", 2), "the newer try is not ended"
        aged(world, ask_id, 4)
        assert ok(preview(world, ask_id))["state"] == "none"
        return
    assert (told, charges(ask_id)) == (["ready"], ["settled"])
    link = ok(preview(world, ask_id))["preview_url"]
    assert link and link.endswith(row["path"])
    assert ok(preview(world, ask_id))["preview_url"] == link
    assert world.orders == []


def test_w3_the_clip_follows_the_preview_she_saw(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    seen(world, ask_id)
    assert ok(make(world, ask_id, with_preview=True))["state"] == "making"
    sent = world.fake.submits[0]["payload"]
    assert sent["prompt"] == FOLLOWS + SNOW["prompt"]
    [link] = sent["reference_image_urls"]
    assert link != sent["video_url"]
    pngs = [
        r.content for r in world.fake.requests if r.method == "PUT" and r.content[1:4] == b"PNG"
    ]
    [picture] = [Image.open(io.BytesIO(png)) for png in pngs]
    assert picture.size == (864, 1536)
    assert picture.getpixel((432, 768)) == RED
    assert finish(world, ask_id)["state"] == "placed"


def test_w3_an_older_app_gets_the_clip_it_asked_for(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    seen(world, ask_id)
    ok(tap(world, ask_id))
    sent = world.fake.submits[0]["payload"]
    assert sent["prompt"] == SNOW["prompt"] and "reference_image_urls" not in sent


@pytest.fixture
def checked(world, monkeypatch):  # noqa: ANN001, ANN201
    from app.agents import _openai_vision as vision

    checker = Checker()
    monkeypatch.setattr(
        vision.OpenAIVisionClient, "invoke_images", lambda *a, **kw: checker.invoke_images(*a, **kw)
    )
    return checker


def test_w3_w11_a_second_try_follows_the_preview_too(world, chat, checked):
    checked.answers = [BAD, GOOD]
    [ask_id] = asked(world, chat, SNOW)
    seen(world, ask_id)
    ok(make(world, ask_id, with_preview=True))
    steps(world)
    assert "Image 1" not in checked.calls[0]["prompt"]
    assert SNOW["prompt"] in checked.calls[0]["prompt"]
    assert finish(world, ask_id)["state"] == "placed"
    first, second = (sent["payload"] for sent in world.fake.submits)
    assert second["prompt"].startswith(FOLLOWS + BAD["again"])
    assert len(second["reference_image_urls"]) == len(first["reference_image_urls"]) == 1


def test_w4_it_is_her_shot_as_the_video_shows_it_without_margins(world):
    with_photo(world, drawn.heic("lamp"))
    idea = ok(look(world))["ideas"][0]
    answer = seen(world, idea["id"])
    [(request, sheet)] = world.artist.calls
    assert (request.size, sheet.size) == ("1024x1536", (1024, 1536))
    assert sheet.getpixel((10, 700)) == sheet.getpixel((1013, 700)) == MARGIN
    lamp = Image.fromarray(drawn.scene("lamp", drawn.PORTRAIT)).resize((864, 1536))
    shown = np.asarray(sheet.crop((80, 0, 944, 1536))).astype(int)
    assert np.abs(shown - np.asarray(lamp)).mean() < 8
    [path] = [path for path in world.stored if answer["preview_url"].endswith(path)]
    assert path.startswith(f"users/{world.edit.user_id}/plan/{world.edit.item_id}/pool/")
    card = np.asarray(Image.open(io.BytesIO(world.stored[path]))).astype(int)
    assert card.shape == (1536, 864, 3)
    assert np.abs(card[:600] - np.asarray(lamp)[:600]).mean() < 8
    assert np.abs(card[768, 432] - np.array(RED)).max() < 12


def test_w4_a_wide_video_gets_a_wide_picture(monkeypatch):
    artist = Artist()
    monkeypatch.setattr(OpenAIGeneratedTransport, "edit", lambda *a: artist.edit(*a))
    for name in ("reserve_paid_call", "mark_paid_call_started", "settle_paid_call_cost"):
        monkeypatch.setattr(visual_previews, name, lambda *_a, **_k: object())
    wide = Image.new("RGB", (1536, 864), (10, 60, 200))
    visual_previews._paid(wide, "landscape", "Make it snow.", "x:1", None)
    [(request, sheet)] = artist.calls
    assert (request.size, sheet.size) == ("1536x1024", (1536, 1024))
    assert sheet.getpixel((700, 10)) == sheet.getpixel((700, 1013)) == MARGIN
    assert sheet.getpixel((5, 512)) == (10, 60, 200)


@pytest.mark.parametrize("why", ["refused", "silent", "money", "storage"])
def test_w5_without_a_picture_the_card_does_not_wait_and_nothing_is_asked_twice(
    world, chat, monkeypatch, why
):
    [ask_id] = asked(world, chat, SNOW)
    if why == "refused":
        world.artist.fails = ProviderRejected(retryable=False, status_code=400)
    elif why == "silent":
        world.artist.fails = TimeoutError()
    elif why == "money":
        monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 0.01)
    else:
        monkeypatch.setattr(
            visual_previews, "store_frame", lambda *_: (_ for _ in ()).throw(OSError())
        )
    ok(preview(world, ask_id))
    assert draw(world) == ["none"]
    for _ in range(2):
        assert ok(preview(world, ask_id)) == {"state": "none", "preview_url": None}
    assert world.orders == []
    assert len(world.artist.calls) == (0 if why == "money" else 1)
    assert ok(tap(world, ask_id))["state"] == "making"


@pytest.mark.parametrize(
    "off", ["visual_previews_enabled", "ai_openai_transition_ideas_budget_usd"]
)
def test_w5_switched_off_nothing_is_drawn(world, chat, monkeypatch, off):
    monkeypatch.setattr(settings, off, 0)
    [ask_id] = asked(world, chat, SNOW)
    assert ok(preview(world, ask_id))["state"] == "none"
    assert world.orders == []


def test_w6_a_lost_message_is_sent_once_more_and_then_nobody_waits(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    ok(preview(world, ask_id))
    world.orders.clear()
    aged(world, ask_id, 4)
    assert ok(preview(world, ask_id))["state"] == "drawing"
    assert [order[-1] for order in world.orders] == [2]
    world.orders.clear()
    aged(world, ask_id, 4)
    assert ok(preview(world, ask_id))["state"] == "none"
    assert ok(preview(world, ask_id))["state"] == "none"
    assert (world.orders, world.artist.calls) == ([], [])


def test_w6_a_try_that_never_reached_the_model_is_made_good_by_the_next(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    ok(preview(world, ask_id))
    [lost] = world.orders
    world.orders.clear()
    aged(world, ask_id, 4)
    ok(preview(world, ask_id))
    assert draw(world) == ["ready"]
    assert visual_previews.draw(*lost) == "skipped"
    assert (len(world.artist.calls), charges(ask_id)) == (1, ["settled"])


@pytest.mark.parametrize("when", ["before", "after"])
def test_w7_a_shot_that_changed_is_not_drawn(world, chat, monkeypatch, when):
    [ask_id] = asked(world, chat, SNOW)
    seat = visual_asks.seat

    def moved(*args: Any) -> Any:
        from dataclasses import replace

        place = seat(*args)
        return replace(place, in_s=place.in_s + 1)

    if when == "after":
        ok(preview(world, ask_id))
    monkeypatch.setattr(visual_asks, "seat", moved)
    if when == "after":
        assert draw(world) == ["none"]
    assert ok(preview(world, ask_id))["state"] == "none"
    assert (world.orders, world.artist.calls) == ([], [])


def test_w8_the_ask_of_an_idea_keeps_its_picture(world):
    idea = ok(look(world))["ideas"][0]
    assert idea["preview_url"] is None
    link = seen(world, idea["id"])["preview_url"]
    assert ok(look(world))["ideas"][0]["preview_url"] == link
    assert ok(pick(world, idea))["preview_url"] == link
    assert ok(preview(world, idea["id"]))["preview_url"] == link
    assert len(world.artist.calls) == 1


def test_w9_a_video_has_an_end(world, chat, monkeypatch):
    monkeypatch.setattr(visual_previews, "MAX_FOR_A_VIDEO", 1)
    [first] = asked(world, chat, SNOW)
    [second] = asked(world, chat, {**SNOW, "request": "Make it foggy"})
    seen(world, first)
    assert ok(preview(world, second))["state"] == "none"
    assert ok(preview(world, first))["state"] == "ready"
    assert world.orders == []


def test_w10_it_is_hers_alone(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    assert preview(world, ask_id, user_id=uuid.uuid4()).status_code in (404, 409)
    assert refused(preview(world, str(uuid.uuid4()))) == "ask_not_found"
    seen(world, ask_id)
    assert visual_previews.STATE_KEY in state(world)
    chat_ = world.http(
        "GET",
        f"/creation-threads/{world.edit.thread_id}",
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )
    assert chat_.status_code == 200 and "-preview.jpg" not in chat_.text
    assert visual_previews.STATE_KEY not in chat_.text


def agree(world: Any, version: str | None) -> str | None:
    with sync_session() as db:
        user = db.get(User, world.edit.user_id)
        before, user.generated_media_consent_version = user.generated_media_consent_version, version
        db.commit()
    return before


@pytest.mark.parametrize("when", ["before", "ordered", "reading"])
def test_w12_nothing_goes_to_the_model_without_her_yes(world, chat, monkeypatch, when):
    [ask_id] = asked(world, chat, SNOW)
    yes = None
    if when == "before":
        yes = agree(world, None)
        answer = preview(world, ask_id)
        assert answer.status_code == 403
        assert answer.json()["detail"]["code"] == "generated_media_consent_required"
        assert world.orders == []
    else:
        ok(preview(world, ask_id))
        original = visual_previews.visual_stills.original
        if when == "ordered":
            yes = agree(world, None)
        else:

            def read(*args: Any) -> Any:
                nonlocal yes
                yes = agree(world, None)
                return original(*args)

            monkeypatch.setattr(visual_previews.visual_stills, "original", read)
        assert draw(world) == ["none"]
        monkeypatch.setattr(visual_previews.visual_stills, "original", original)
    assert (world.artist.calls, charges(ask_id)) == ([], [])
    assert yes
    agree(world, yes)
    seen(world, ask_id)
