"""Ask for any picture change in chat, get it in the video (docs/pipelines/visual-asks.md). Each
number is a row of its "What can go wrong". The copilot's answers are HAND-WRITTEN and fal is the
fake one; the turn, the routes, the paid operation, the piece of footage, the draft and the Save are
real."""

# ruff: noqa: F811 - the fixtures come from the suite of the intro
from __future__ import annotations

import asyncio
import copy
import subprocess
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from app.config import settings
from app.database import sync_session
from app.models import CreationThread, CreatorAgentSession, Job, PlanItemAsset, User
from app.pipeline import boundary_pictures
from app.services import visual_asks
from app.services.generated_media_consent import (
    FOOTAGE_CONSENT_VERSION,
    GENERATED_MEDIA_CONSENT_VERSION,
)
from app.services.phone_sources import PHONE_SOURCES_FIELD, PHONE_VISUALS_FIELD
from tests.fixtures import transition_clips as drawn
from tests.kria import cutaway_chat_chain as chain
from tests.kria import effect_group_chain as phone
from tests.kria import scene_chat_chain as sc
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    SHOWS_IT,
    clips,
    footage,
    hers,
    ok,
    pin,
    recipe,
    refused,
    save,
    slots,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.routes import test_scene_montage as montage
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

SNOW = {
    **{"op": "request_visual", "kind": "change_clip", "slot_index": 1, "request": "Make it snow"},
    "prompt": "In Video 1, make it snow. Keep the camera and the people as they are.",
}
PLANE = {
    **{"op": "request_visual", "kind": "new_clip", "slot_index": 0, "request": "A plane lands"},
    "prompt": "A passenger plane lands at golden hour. One continuous shot.",
}


def consent(world: Any, version: str) -> None:
    with sync_session() as db:
        db.get(User, world.edit.user_id).generated_media_consent_version = version
        db.commit()


@pytest.fixture
def world(intro_world, monkeypatch):  # noqa: ANN001, ANN201
    monkeypatch.setattr(settings, "visual_asks_enabled", True)
    monkeypatch.setattr(settings, "visual_asks_user_ids", ["*"])
    intro_world.features = f"{SHOWS_IT},clipEdits"
    consent(intro_world, FOOTAGE_CONSENT_VERSION)
    return intro_world


@pytest.fixture
def chat(world, monkeypatch):  # noqa: ANN001, ANN201
    rig = chain.install(world, monkeypatch)
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        session = db.get(CreatorAgentSession, thread.active_creator_agent_session_id)
        session.target_variant_id = montage.VARIANT
        db.commit()

    def say(*ops: dict, message: str = "make it snow", language: str = "en") -> dict[str, Any]:
        rendered(world)
        answer = {"intent": "edit", "confidence": 0.95, "reply": "On it.", "ops": list(ops)}
        answer["claimed_ops"] = [op["op"] for op in ops]
        spec = {"copilot": answer, "message": message, "language": language}
        return asyncio.run(chain.chat(world, rig, spec))

    say.rig = rig
    return say


def rendered(world: Any) -> None:
    """The phone made the video it saved, so chat may edit it again."""
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        for variant in plan["variants"]:
            variant["render_status"] = "ready"
        job.assembly_plan = plan
        db.commit()


def cards(world: Any) -> list[dict[str, Any]]:
    return [event.payload for event in chain.events(world, "visual_offer")]


def asked(world: Any, chat: Any, *ops: dict) -> list[str]:
    before = len(cards(world))
    chat(*ops)
    asyncio.run(chain.run_enqueued(chat.rig))
    return [card["ask_id"] for card in cards(world)[before:]]


def call(world: Any, ask_id: str, path: str = "", method: str = "GET", **body: Any) -> Any:
    return world.http(
        method,
        f"/plan-items/{world.edit.item_id}/visual-asks/{ask_id}{path}",
        json=body or None,
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )


def tap(world: Any, ask_id: str, usd: str | None = None) -> Any:
    usd = usd or ok(call(world, ask_id))["estimate_usd"]
    return call(world, ask_id, "/make", "POST", estimate_usd=usd)


def finish(world: Any, ask_id: str) -> dict[str, Any]:
    world.work()
    phone.posters(world)
    return ok(call(world, ask_id))


def made(world: Any, chat: Any, ask: dict = SNOW) -> str:
    [ask_id] = asked(world, chat, ask)
    assert ok(tap(world, ask_id))["state"] == "making"
    assert finish(world, ask_id)["state"] == "placed"
    return ask_id


def generated(made_recipe: Any) -> list[Any]:
    return [clip for clip in clips(made_recipe) if not clip.source_asset_id.startswith("clip-")]


def shade(video: bytes, frame: int, tmp_path: Path) -> float:
    path = tmp_path / "piece.mp4"
    path.write_bytes(video)
    raw = subprocess.run(
        [
            *("ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{frame})"),
            *("-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"),
        ],
        check=True,
        capture_output=True,
    ).stdout
    return sum(raw) / len(raw)


def test_1_a_wish_in_her_words_becomes_a_card_then_a_changed_clip(world, chat):
    before = save(world)
    pin(world)
    turn = chat(SNOW)
    assert "until you tap" in turn["reply"] and "On it" not in turn["reply"]
    asyncio.run(chain.run_enqueued(chat.rig))
    [card] = cards(world)
    ask_id = card["ask_id"]
    shown = ok(call(world, ask_id))
    assert (shown["state"], shown["request"], shown["start_s"]) == ("offered", "Make it snow", 4.0)
    assert (shown["seconds"], shown["estimate_usd"], shown["covers_s"]) == (4, "0.81", 4.0)
    assert world.fake.submits == [] and world.operations() == []

    assert ok(tap(world, ask_id))["state"] == "making"
    assert finish(world, ask_id)["state"] == "placed"
    [sent] = world.fake.submits
    assert sent["model"] == "alibaba/happy-wan/edit-video"
    assert sent["payload"]["prompt"] == SNOW["prompt"]
    result = save(world)
    [clip] = generated(result)
    assert (clip.timeline_start, clip.source_duration, clip.volume) == (4.0, 4.0, 0)
    assert hers(result) == hers(before)  # row 7: her footage is still under it


def test_1_a_new_clip_nobody_filmed(world, chat):
    made(world, chat, PLANE)
    [sent] = world.fake.submits
    assert sent["model"] == "alibaba/happy-wan/prime/text-to-video"
    [clip] = generated(save(world))
    assert (clip.timeline_start, clip.source_duration) == (0.0, 4.0)


def test_2_the_ask_follows_its_clip_and_never_changes_another(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    kept = slots(world)
    save(world, timeline_slots=[kept[1], kept[0], kept[2]])
    assert ok(call(world, ask_id))["start_s"] == 0.0
    save(world, timeline_slots=[kept[0], kept[2]])
    gone = ok(call(world, ask_id))
    assert (gone["code"], gone["estimate_usd"]) == ("ask_clip_gone", None) and gone["message"]
    assert refused(tap(world, ask_id, "9.00")) == "ask_clip_gone"
    assert world.fake.submits == []


def test_3_two_taps_buy_once(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    ok(tap(world, ask_id)), ok(tap(world, ask_id))
    finish(world, ask_id)
    ok(tap(world, ask_id))
    assert len(world.fake.submits) == len(world.operations()) == 1


def test_4_she_never_pays_more_than_the_card_says(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    assert refused(tap(world, ask_id, "0.80")) == "ask_changed"
    assert world.fake.submits == [] and world.ledger() == []


def test_4_footage_needs_the_notice_that_says_so(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    consent(world, GENERATED_MEDIA_CONSENT_VERSION)
    answer = tap(world, ask_id)
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "generated_media_consent_required"
    assert world.fake.submits == [] and world.ledger() == []


@pytest.mark.parametrize("in_s, trim_s", [(2.0, 0.0), (9.0, 25 / 24)])
def test_5_the_change_lines_up_with_the_shot(world, chat, tmp_path, in_s, trim_s):
    """Ten seconds of footage: a one second clip at its end starts 25 frames into its 49."""
    kept = slots(world)
    kept[1] = {**kept[1], "in_s": in_s, "duration_s": 1.0}
    save(world, timeline_slots=kept)
    made(world, chat)
    [upload] = [r.content for r in world.fake.requests if r.method == "PUT"]
    # The footage: frame ``n`` has video level ``16 + n * 0.6``.
    level = shade(upload, round(trim_s * 24), tmp_path)
    assert level == pytest.approx(in_s * 30 * 0.6 * 255 / 219, abs=3)
    [clip] = generated(save(world))
    assert clip.source_start == pytest.approx(trim_s, abs=0.04)
    assert clip.source_duration == pytest.approx(1.0, abs=0.04)


def test_n10_a_short_shot_is_bought_by_the_frame(world, chat, tmp_path):
    kept = slots(world)
    kept[1] = {**kept[1], "duration_s": 2.5}
    save(world, timeline_slots=kept)
    made(world, chat)
    [upload] = [r.content for r in world.fake.requests if r.method == "PUT"]
    shade(upload, 60, tmp_path)
    with pytest.raises(Exception):  # noqa: B017 - 61 frames and no more
        shade(upload, 61, tmp_path)
    [operation] = world.operations()
    assert operation.estimate_usd == Decimal("0.5084")  # three seconds were 0.60
    [clip] = generated(save(world))
    assert clip.source_duration == pytest.approx(2.5, abs=0.04)


def test_6_an_older_notice_sends_and_covers_five_seconds(world, chat):
    pin(world, durations=(4.0, 7.0, 4.0))
    turn = chat(SNOW)
    assert "first 5 seconds" in turn["reply"]
    asyncio.run(chain.run_enqueued(chat.rig))
    [card] = cards(world)
    assert ok(call(world, card["ask_id"]))["estimate_usd"] == "1.00"
    ok(tap(world, card["ask_id"]))
    finish(world, card["ask_id"])
    [clip] = generated(save(world))
    assert (clip.timeline_start, clip.source_duration) == (4.0, 5.0)


def test_7_8_she_takes_it_out_and_it_stays_out(world, chat):
    before = save(world)
    pin(world)
    ask_id = made(world, chat)
    assert ok(call(world, ask_id, method="DELETE"))["state"] == "removed"
    assert ok(call(world, ask_id))["state"] == "removed"
    assert ok(call(world, ask_id, "/place", "POST"))["state"] == "placed"
    assert phone.undo(world).status_code == 200
    assert ok(call(world, ask_id))["state"] == "removed"
    assert clips(save(world)) == clips(before)


def test_9_a_second_wish_for_the_clip_takes_the_place_of_the_first(world, chat):
    first = made(world, chat)
    second = made(world, chat, {**SNOW, "request": "More snow", "prompt": "Heavy snow."})
    assert ok(call(world, first))["state"] == "removed"
    assert len(generated(save(world))) == 1
    assert "request='Make it snow'" in sc.copilot_saw(chat.rig)
    assert second


def test_9_an_older_change_that_finishes_late_does_not_replace_the_newer_one(world, chat):
    """A is ordered before B. Both are bought, B finishes and is placed first, then A finishes.
    Reading A must not place A or remove B (row 9)."""
    [older] = asked(world, chat, SNOW)
    [newer] = asked(world, chat, {**SNOW, "request": "Make it rain", "prompt": "Rain."})
    ok(tap(world, older))
    ok(tap(world, newer))
    world.work()
    phone.posters(world)
    assert ok(call(world, newer))["state"] == "placed"  # the newer one is read first
    late = ok(call(world, older))
    assert late["state"] != "placed"
    assert ok(call(world, newer))["state"] == "placed"
    assert refused(call(world, older, "/place", "POST")) == "ask_no_room"
    assert ok(call(world, newer))["state"] == "placed"
    ok(call(world, newer, method="DELETE"))
    assert ok(call(world, older, "/place", "POST"))["state"] == "placed"
    ok(call(world, newer, "/place", "POST"))
    assert ok(call(world, newer))["state"] == "placed"
    assert refused(call(world, older, "/place", "POST")) == "ask_no_room"
    assert ok(call(world, newer))["state"] == "placed"
    assert len(generated(save(world))) == 1


def test_9_an_older_ask_bought_after_the_newer_one_still_does_not_replace_it(world, chat):
    """Ask order, not buy order: A is asked first, B second, but B is tapped first. B is placed,
    then A finishes. Reading A must leave B over the clip (row 9)."""
    [older] = asked(world, chat, SNOW)
    [newer] = asked(world, chat, {**SNOW, "request": "Make it rain", "prompt": "Rain."})
    ok(tap(world, newer))
    ok(tap(world, older))
    world.work()
    phone.posters(world)
    assert ok(call(world, newer))["state"] == "placed"
    late = ok(call(world, older))
    assert late["state"] != "placed"
    assert ok(call(world, newer))["state"] == "placed"
    assert refused(call(world, older, "/place", "POST")) == "ask_no_room"
    assert ok(call(world, newer))["state"] == "placed"
    assert len(generated(save(world))) == 1


def test_7_9_taking_the_newer_change_out_does_not_put_the_older_one_back(world, chat):
    """A finishes late and automatic placement is refused because B is over the clip. Taking B
    out or undoing it gives the first video back (row 7). The next read of A must not place A."""
    before = save(world)
    pin(world)
    [older] = asked(world, chat, SNOW)
    [newer] = asked(world, chat, {**SNOW, "request": "Make it rain", "prompt": "Rain."})
    ok(tap(world, older))
    ok(tap(world, newer))
    world.work()
    phone.posters(world)
    assert ok(call(world, newer))["state"] == "placed"
    assert ok(call(world, older))["state"] != "placed"
    ok(call(world, newer, method="DELETE"))
    assert ok(call(world, older))["state"] != "placed"
    assert clips(save(world)) == clips(before)
    assert ok(call(world, older, "/place", "POST"))["state"] == "placed"


def test_7_9_undoing_the_newer_change_does_not_put_the_older_one_back(world, chat):
    before = save(world)
    pin(world)
    [older] = asked(world, chat, SNOW)
    [newer] = asked(world, chat, {**SNOW, "request": "Make it rain", "prompt": "Rain."})
    ok(tap(world, older))
    ok(tap(world, newer))
    world.work()
    phone.posters(world)
    assert ok(call(world, newer))["state"] == "placed"
    assert ok(call(world, older))["state"] != "placed"
    assert phone.undo(world).status_code == 200
    assert ok(call(world, older))["state"] != "placed"
    assert clips(save(world)) == clips(before)
    assert ok(call(world, older, "/place", "POST"))["state"] == "placed"


def test_9_the_oldest_ask_is_forgotten_first(world, chat, monkeypatch):
    """The database keeps the asks in no order of its own, so the newest could be dropped."""
    monkeypatch.setattr(visual_asks, "MAX_KEPT", 1)
    first = made(world, chat)
    for n in range(4):
        [newest] = asked(world, chat, {**SNOW, "request": f"Snow {n}", "prompt": f"Snow {n}."})
        assert ok(call(world, newest))["state"] == "offered"
    assert call(world, first).status_code == 404
    ok(tap(world, newest))  # a forgotten ask is an older one, so it is replaced
    assert finish(world, newest)["state"] == "placed"
    assert len(generated(save(world))) == 1


def test_10_a_picture_she_placed_there_is_not_hidden(world, chat, monkeypatch):
    from app.services import visual_asks

    [ask_id] = asked(world, chat, SNOW)
    monkeypatch.setattr(
        visual_asks, "_pictures", lambda *_: [{"id": "hers", "start_s": 5.0, "end_s": 6.0}]
    )
    assert refused(tap(world, ask_id, "9.00")) == "ask_no_room"
    assert world.fake.submits == []


@pytest.mark.parametrize(
    "change, says",
    [({"layout": "supporting_card"}, "cards"), ({"tilt": {"rotation_deg": 4}}, "Tilted")],
)
def test_11_a_clip_that_cannot_be_changed_is_said_in_the_reply(
    world, chat, monkeypatch, change, says
):
    from app.services import kria_editor_ops

    read = kria_editor_ops._variant_slots
    monkeypatch.setattr(
        kria_editor_ops, "_variant_slots", lambda *a: [{**row, **change} for row in read(*a)]
    )
    turn = chat(SNOW)
    assert says in turn["reply"] and turn["cutaway_actions"] is None


@pytest.mark.parametrize("why", ["off", "older app"])
def test_12_closed_asks_are_not_told_to_the_model(world, chat, monkeypatch, why):
    if why == "off":
        monkeypatch.setattr(settings, "visual_asks_user_ids", [])
    else:
        from app.services.client_protocol import set_client_features

        world.features = SHOWS_IT
        set_client_features(SHOWS_IT)
    chat(SNOW)
    assert "PICTURE CHANGES" not in sc.copilot_saw(chat.rig)
    assert cards(world) == [] and world.fake.submits == []


def test_12_an_older_app_never_sees_the_card(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    path = f"/creation-threads/{world.edit.thread_id}"
    assert ask_id in world.http("GET", path).text
    world.features = SHOWS_IT
    assert ask_id not in world.http("GET", path).text


def test_13_a_task_that_runs_twice_posts_one_card(world, chat):
    chat(SNOW)
    again = copy.deepcopy(chat.rig.enqueued)
    asyncio.run(chain.run_enqueued(chat.rig))
    chat.rig.enqueued.extend(again)
    assert asyncio.run(chain.run_enqueued(chat.rig)) == [["exists"]]
    assert len(cards(world)) == 1
    with sync_session() as db:
        state = db.get(CreationThread, world.edit.thread_id).state
        assert len(state["visual_asks"]) == 1


def test_14_a_failed_clip_can_be_made_again(world, chat):
    [ask_id] = asked(world, chat, SNOW)
    world.fake.fail_with = "internal_error"
    ok(tap(world, ask_id))
    failed = finish(world, ask_id)
    assert (failed["state"], failed["code"]) == ("failed", "ask_failed")
    world.fake.fail_with = None
    ok(tap(world, ask_id))
    assert finish(world, ask_id)["state"] == "placed"
    assert len(world.fake.submits) == 2


def with_photo(world: Any, content: bytes, at: int = 1, **pinned: Any) -> str:
    """The Montage again, with a photo from Visuals as the clip number ``at``. Its id."""
    pin(world, photos=(at,), **pinned)
    with sync_session() as db:
        [kept] = db.get(Job, world.edit.job_id).assembly_plan[PHONE_VISUALS_FIELD]
        db.add(
            PlanItemAsset(
                id=uuid.UUID(kept["media_id"]),
                plan_item_id=world.edit.item_id,
                user_id=world.edit.user_id,
                kind="image",
                status="ready",
                media_status="ready",
                gcs_path=kept["gcs_path"],
                gcs_generation=kept["generation"],
                content_hash=kept["sha256"],
            )
        )
        db.commit()
    world.photos[kept["gcs_path"]] = content
    return kept["media_id"]


def sent_frames(world: Any, tmp_path: Path) -> list[Any]:
    """The first and a late frame of the piece of footage the model got."""
    piece = tmp_path / "piece.mp4"
    [upload] = [r.content for r in world.fake.requests if r.method == "PUT"]
    piece.write_bytes(upload)
    return boundary_pictures.read_frames(piece, [0, 3.9])


def test_16_an_iphone_photo_is_sent_as_a_still_shot_and_changed(world, chat, tmp_path):
    photo = with_photo(world, drawn.heic("lamp"))
    ask_id = made(world, chat)
    [sent] = world.fake.submits
    assert sent["model"] == "alibaba/happy-wan/edit-video"
    seen = sent_frames(world, tmp_path)
    height, width = seen[0].shape[:2]
    lamp = Image.fromarray(drawn.scene("lamp", drawn.PORTRAIT)).resize((width, height))
    lamp = np.asarray(lamp).astype(int)
    assert (width, height) == (720, 1280)
    assert all(np.abs(frame.astype(int) - lamp).mean() < 6 for frame in seen)
    result = save(world)
    [clip] = [c for c in generated(result) if photo not in c.source_asset_id]
    assert clip.timeline_start == 4.0
    assert clip.source_duration == 4.0
    ok(call(world, ask_id, method="DELETE"))
    assert [c.timeline_start for c in clips(save(world))] == [0.0, 4.0, 8.0]


def test_16_a_photo_that_does_not_open_is_told_and_buys_nothing(world, chat):
    with_photo(world, b"not a picture")
    [ask_id] = asked(world, chat, SNOW)
    assert refused(tap(world, ask_id)) == "ask_clip_unusable"
    assert world.fake.submits == [] and world.operations() == []


def test_17_a_square_clip_is_sent_without_the_black_bars_of_its_copy(world, chat, tmp_path):
    """The phone's analysis copy fits a square clip between two black bars."""
    copied = np.zeros((480, 272, 3), np.uint8)
    copied[104:376] = drawn.scene("lamp", (272, 272))
    world.proxy = drawn.encode([copied] * 300, 30)
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        plan = copy.deepcopy(job.assembly_plan)
        for row in plan[PHONE_SOURCES_FIELD]:
            row["original"].update(width=1080, height=1080, orientation_degrees=0)
        job.assembly_plan = plan
        db.commit()
    made(world, chat)
    first = sent_frames(world, tmp_path)[0]
    # The clip's own ground at the top, its floor at the bottom.
    assert np.abs(first[8:40].mean(axis=(0, 1)) - (60, 40, 70)).max() < 12
    assert np.abs(first[-40:-8].mean(axis=(0, 1)) - (30, 20, 35)).max() < 12


def test_18_a_clip_shorter_than_two_seconds_can_be_changed(world, chat, tmp_path):
    """fal makes two seconds at least. The last picture stands still for the rest, which the video
    never shows."""
    grey = [np.full((480, 272, 3), 40 + 5 * n, np.uint8) for n in range(33)]
    world.proxy = drawn.encode(grey, 30)
    kept = slots(world)
    kept[1] = {**kept[1], "in_s": 0.1, "duration_s": 1.0}
    save(world, timeline_slots=kept)
    made(world, chat)
    piece = tmp_path / "piece.mp4"
    [upload] = [r.content for r in world.fake.requests if r.method == "PUT"]
    piece.write_bytes(upload)
    shown, last, held = (
        float(frame.mean()) for frame in boundary_pictures.read_frames(piece, [0.1, 1.2, 1.9])
    )
    assert shown == pytest.approx(55, abs=6)
    assert last == held == pytest.approx(200, abs=6)
    [clip] = generated(save(world))
    assert clip.source_start == pytest.approx(0.1, abs=0.04)
    assert clip.source_duration == pytest.approx(1.0, abs=0.04)


def test_18_a_clip_whose_file_ends_inside_the_shot_is_refused(world, chat):
    """Then the still picture would be seen."""
    world.proxy = drawn.encode([np.full((480, 272, 3), 90, np.uint8)] * 33, 30)
    [ask_id] = asked(world, chat, SNOW)  # it shows four seconds
    assert refused(tap(world, ask_id)) == "ask_clip_unusable"
    assert world.fake.submits == [] and world.operations() == []


# ── The change and its clip are one thing (rows S) ──────────────────────────────


def over(world: Any, ask_id: str) -> list[tuple[Any, ...]]:
    """Each piece of the change: when it plays, from which of its seconds, and over which of her
    seconds."""
    made_recipe = save(world)
    under = hers(made_recipe)
    found = []
    for clip in generated(made_recipe):
        start = clip.timeline_start
        mine = next(c for c in reversed(under) if c[1] <= start + 1e-3 and start < c[1] + c[3])
        seconds = (mine[2] + start - mine[1], clip.source_start, clip.source_duration)
        found.append((round(start, 3), mine[0], *(round(s, 3) for s in seconds)))
    return found


@pytest.mark.parametrize(
    "op, starts",
    [
        ({"op": "reorder_clip", "from_index": 1, "to_index": 0}, [0.0]),  # S1
        ({"op": "set_clip_duration", "slot_index": 0, "duration_s": 2.0}, [2.0]),  # S1
        ({"op": "set_clip_duration", "slot_index": 1, "duration_s": 2.0}, [4.0]),  # S2
        ({"op": "split_clip", "slot_index": 1, "at_s": 1.5}, [4.0, 5.5]),  # S3
        ({"op": "remove_clip", "slot_index": 1}, []),  # S4
    ],
)
def test_s_a_clip_changed_in_chat_takes_its_ai_version_along(world, chat, op, starts):
    ask_id = made(world, chat)
    [(_, clip, hers_at, ai_at, _)] = over(world, ask_id)
    chat(op, message="change that clip")
    now = over(world, ask_id)
    assert [row[0] for row in now] == starts
    for _, media, seconds, ai, _ in now:
        assert media == clip, "the change shows over its own footage only"
        assert seconds - ai == pytest.approx(hers_at - ai_at, abs=0.04), "and in step with it"


def test_s3_taking_a_change_out_takes_every_piece_of_it_out(world, chat):
    ask_id = made(world, chat)
    assert len(over(world, ask_id)) == 1
    chat({"op": "split_clip", "slot_index": 1, "at_s": 1.5}, message="split it")
    assert len(over(world, ask_id)) == 2
    rendered(world)
    assert ok(call(world, ask_id, method="DELETE"))["state"] == "removed"
    assert over(world, ask_id) == []


@pytest.mark.parametrize("saves", [False, True], ids=["one draft", "a Save between"])
@pytest.mark.parametrize("fades", [False, True], ids=["cuts", "crossfades"])
@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0)], ids=["forward", "backward"])
def test_s8_every_clip_can_have_its_own_change(world, chat, saves, fades, order):
    pin(world, durations=(2.0, 2.0, 2.0))  # three of them fit the cap of a test run
    if fades:
        rows = slots(world)
        for row in rows[:2]:
            row.update(transition_after="crossfade", transition_duration_s=0.3)
        save(world, timeline_slots=rows)
    asks = []
    for index in order:
        asks.append(made(world, chat, {**SNOW, "slot_index": index}))
        if saves:
            save(world)
            rendered(world)
        assert [ok(call(world, ask))["state"] for ask in asks] == ["placed"] * len(asks)
    made_recipe = save(world)
    shown, under = generated(made_recipe), hers(made_recipe)
    assert len(shown) == 3
    # Each starts with its own clip, and where two fade into each other the later one is on top.
    assert [clip.timeline_start for clip in shown] == [row[1] for row in under]
    layers = [clip.visual_placement.order for clip in shown]
    assert layers == sorted(layers) and len(set(layers)) == 3
    assert (under[1][1] < under[0][1] + under[0][3] - 0.1) is fades
