"""Kria writes the ideas for transitions and loops, through the phone's routes (KRI-1830).

Both providers are fakes: the model that looks at the shots, and the one that makes the clip.
Everything between is real: the pictures cut from the stored clips, both ledgers, the draft, the
take worker and the Save.

Failure list, written before the routes. Each number is a test here.

 1. The creator is asked to fill something in before Kria has anything to show.
 2. The model is shown other pictures than the ones beside the cut, or the sides swapped.
 3. Reading ideas buys a clip, or opening the screen again pays for the same look twice.
 4. A tap buys twice, above the price shown, or something else than the idea on the card.
 5. What the creator typed is refused, ignored or rewritten away, or needs the model to be there.
 6. A bad answer reaches the creator: an unknown cut, lettering, no words, a broken reply.
 7. A look for one cut or one wish makes the other ideas disappear.
 8. An idea is used on another clip than the one it was written for.
 9. A failed clip can never be tried again, or is tried again without a tap.
10. Another creator reads or buys an idea, or a closed switch still sells.
11. The prompts and the kept looks show up in the chat's public state.
12. The fast cuts of a recap are said to have no room, or a short shot is swallowed whole.
13. The video holds an iPhone photo (HEIC) and Kria says it does not have the clip.
14. One file that cannot be opened takes the ideas of every other cut with it, is told as a clip
    that is not there, or makes the whole video be looked at (and paid) again.
15. Preparing the pictures of a long video takes so long that the app gives up: a photo is opened
    twice, the files are fetched one by one.
"""

from __future__ import annotations

import io
import json
import re
import uuid
from typing import Any

import numpy as np
import pytest
from PIL import Image

from app import storage
from app.agents import _openai_vision as vision
from app.agents._runtime import TransientError
from app.config import settings
from app.database import sync_session
from app.models import CreationThread, Job, PlanItemAsset
from app.pipeline import boundary_pictures
from app.services import transition_ideas
from app.services.phone_sources import PHONE_VISUALS_FIELD
from tests.fixtures import transition_clips as clips
from tests.kria import effect_group_chain as phone
from tests.kria import test_transitions_postgres as cut_tests
from tests.kria.test_cut_effects_postgres import (
    overlay,
    pin,
    save,
    save_timeline,
    slots,
    whole,
)
from tests.kria.test_cut_effects_postgres import world as cut_world  # noqa: F401
from tests.kria.test_transitions_postgres import far, ok, pair, refused
from tests.kria.test_transitions_postgres import world as transition_world  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(120)

MOVE = (
    "The camera pushes fast into the glowing round sun until its warm light fills the whole "
    "frame, swirls once, and pulls back out of the same glow to settle on the lamp in the hall. "
    "Live action, handheld, the walls stay solid."
)


class Looker:
    """The model that looks. ``answer`` decides per cut id; every request is kept."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.raw: str | None = None
        self.fails: Exception | None = None
        self.connects = lambda _id: True
        self.moves: dict[str, str] = {}
        self.each = 1

    def invoke_images(self, _client, prompt, frames, schema, **_):  # noqa: ANN001, ANN201
        ids = schema["properties"]["pairs"]["items"]["properties"]["pair_id"]["enum"]
        self.calls.append({"prompt": prompt, "frames": frames, "ids": ids})
        if self.fails:
            raise self.fails
        turn = len(self.calls)
        reply = {
            "schema_version": 1,
            "pairs": [
                {"pair_id": one, "connects": self.connects(one), "why": f"Why {one}."}
                for one in ids
            ],
            "ideas": [
                {
                    "pair_id": one,
                    "title": f"Glow {turn}{one}{n}",
                    "line": "The sun turns into the lamp.",
                    "prompt": self.moves.get(one, f"{MOVE} Take {turn}{n}."),
                }
                for one in ids
                if self.connects(one)
                for n in range(self.each)
            ],
        }
        return vision.VisionResult(
            raw_text=self.raw or json.dumps(reply),
            response_id=f"resp_{turn}",
            status="completed",
            usage=vision.VisionUsage(input_tokens=6000, output_tokens=900),
            model_used=vision.VISION_MODEL,
        )

    def wish(self) -> str:
        found = re.search(r"when they left it to you\).*?\n(\".*\")\n", self.calls[-1]["prompt"])
        return json.loads(found[1])


@pytest.fixture
def world(transition_world, monkeypatch):  # noqa: ANN001, ANN201, F811
    looker = Looker()
    monkeypatch.setattr(
        vision.OpenAIVisionClient,
        "invoke_images",
        lambda *args, **kw: looker.invoke_images(*args, **kw),
    )
    monkeypatch.setattr(settings, "ai_openai_monthly_budget_usd", 100)
    monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 100)
    transition_world.looker = looker
    return transition_world


def ideas(world: Any, **body: Any) -> dict[str, Any]:
    return ok(world, "POST", "/ideas", body)


def make(world: Any, idea: dict[str, Any], **changed: Any) -> dict[str, Any]:
    body = {"tap": str(uuid.uuid4()), "estimate_usd": idea["estimate_usd"], **changed}
    return ok(world, "POST", f"/ideas/{idea['id']}/make", body)


def test_1_opening_the_ideas_needs_no_words_and_one_tap_orders_a_clip_that_plays(world):
    plain = save(world, text_elements=[])
    found = ideas(world)
    assert found["code"] == "ideas" and found["message"]
    first = found["ideas"][0]
    assert first["title"] and first["line"] and first["estimate_usd"] == "0.20"
    assert {idea["kind"] for idea in found["ideas"]} == {"cut", "loop"}
    assert world.fake.seen("submit") == 0
    made = make(world, first)
    assert made["kind"] == "cut"
    [sent] = world.fake.submits
    assert sent["payload"]["prompt"].startswith("The camera pushes fast into the glowing round sun")
    assert "No cuts" in sent["payload"]["prompt"]
    world.work()
    phone.posters(world)
    view = ok(world, "GET", f"/{made['group_id']}")
    assert whole(save(world)) == whole(plain)  # nothing plays until it is chosen
    cut_tests.choose(world, made["group_id"], view["takes"][0])
    assert len(overlay(save(world))) == 1


def test_1_a_loop_idea_orders_a_loop(world):
    [loop] = [idea for idea in ideas(world)["ideas"] if idea["kind"] == "loop"]
    made = make(world, loop)
    answer = world.http("GET", f"/plan-items/{world.edit.item_id}/loop").json()
    assert answer["loop"]["group_id"] == made["group_id"] and answer["loop"]["pending"]
    # It is placed now, so the video has no second loop to offer.
    assert "loop" not in {idea["kind"] for idea in ideas(world)["ideas"]}


def test_2_each_picture_holds_the_last_frame_left_and_the_next_one_right(world):
    ideas(world, cut=pair(world, 0))
    [call] = world.looker.calls
    [jpeg] = call["frames"]
    both = np.asarray(Image.open(io.BytesIO(jpeg)))
    side = (both.shape[1] - 24) // 2
    size = (side, both.shape[0])
    for part, kind, number in ((both[:, :side], "sun", 119), (both[:, -side:], "lamp", 60)):
        drawn = Image.fromarray(clips.scene(kind, (720, 1280), number * 0.8))
        assert far(part, np.asarray(drawn.resize(size))) < 6


def test_3_the_same_pictures_are_looked_at_once_and_reading_buys_nothing(world):
    first = ideas(world)
    assert ideas(world) == first
    assert ideas(world, cut=pair(world, 0))["ideas"]
    assert len(world.looker.calls) == 1 and len(world.ledger()) == 1
    more = ideas(world, another=True)
    assert len(world.looker.calls) == 2
    assert first["ideas"][0]["title"] in world.looker.calls[1]["prompt"]
    assert more["ideas"][0]["id"] not in {idea["id"] for idea in first["ideas"]}
    assert world.fake.requests == []


def test_3_after_too_many_looks_the_ideas_stay_and_nothing_is_paid(world, monkeypatch):
    monkeypatch.setattr(transition_ideas, "MAX_PAID_LOOKS", 1)
    first = ideas(world)
    again = ideas(world, another=True)
    assert (again["code"], again["ideas"]) == ("ideas_limit", first["ideas"])
    assert len(world.looker.calls) == 1


def test_4_the_same_tap_twice_buys_once_and_a_second_tap_waits_for_the_first(world):
    idea = ideas(world)["ideas"][0]
    tap = str(uuid.uuid4())
    assert make(world, idea, tap=tap) == make(world, idea, tap=tap)
    body = {"tap": str(uuid.uuid4()), "estimate_usd": idea["estimate_usd"]}
    path = f"/ideas/{idea['id']}/make"
    assert refused(world, "POST", path, body) == (409, "take_in_progress")
    assert world.fake.seen("submit") == 1
    world.work()
    phone.posters(world)
    assert make(world, idea, tap=tap) == make(world, idea)  # it has this version already
    assert world.fake.seen("submit") == 1


def test_4_nothing_is_bought_above_the_price_on_the_card(world):
    idea = ideas(world)["ideas"][0]
    body = {"tap": str(uuid.uuid4()), "estimate_usd": "0.10"}
    assert refused(world, "POST", f"/ideas/{idea['id']}/make", body) == (409, "quote_changed")
    assert world.fake.seen("submit") == 0 and ok(world, "GET")["transitions"] == []


def test_5_one_typed_prompt_reaches_the_model_and_its_idea_comes_first(world):
    before = ideas(world)["ideas"]
    wish = "Gün batımı bir bardak suya dönüşsün"
    found = ideas(world, wish=f"  {wish}\n")
    assert world.looker.wish() == wish
    assert found["ideas"][0]["id"] not in {idea["id"] for idea in before}


@pytest.mark.parametrize("why", ["off", "down", "says no", "nonsense"])
def test_5_a_typed_prompt_works_without_the_model(world, monkeypatch, why):
    if why == "off":
        monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 0)
    elif why == "down":
        world.looker.fails = TransientError("down")
    elif why == "says no":
        world.looker.connects = lambda _id: False
    else:
        world.looker.raw = "{}"
    wish = "Push into the sun until it is all light, then come out of the lamp"
    [idea] = ideas(world, wish=wish, cut=pair(world, 0))["ideas"]
    assert idea["line"] == wish
    make(world, idea)
    [sent] = world.fake.submits
    assert sent["payload"]["prompt"].startswith(wish)


def test_5_a_prompt_that_asks_for_writing_is_told_before_anything_is_paid(world):
    body = {"wish": "Turn the sun into a big title with my name"}
    assert refused(world, "POST", "/ideas", body) == (409, "idea_asks_for_words")
    assert world.looker.calls == []


def test_6_ideas_that_cannot_be_used_are_dropped_and_a_bad_reply_is_no_answer(world):
    world.looker.moves = {"p0": f"{MOVE} A big title appears.", "p1": "Zoom."}
    kinds = [idea["left_slot_id"] for idea in ideas(world)["ideas"]]
    assert pair(world, 0)["left_slot_id"] not in kinds and len(kinds) == 1
    world.looker.raw = json.dumps({"schema_version": 1, "pairs": [], "ideas": []})
    again = ideas(world, another=True)
    assert len(again["ideas"]) == 1


def test_6_shots_with_nothing_in_common_say_so_in_the_models_words(world):
    world.looker.connects = lambda _id: False
    whole_video = ideas(world)
    assert (whole_video["code"], whole_video["ideas"]) == ("no_ideas", [])
    one = ideas(world, cut=pair(world, 0))
    assert (one["message"], one["ideas"]) == ("Why p0.", [])
    assert len(world.looker.calls) == 1


def test_7_a_look_at_one_cut_keeps_the_ideas_for_the_others(world):
    first = ideas(world)["ideas"]
    world.looker.each = 3
    ideas(world, cut=pair(world, 1), another=True)
    kept = ideas(world)["ideas"]
    assert {idea["id"] for idea in first} <= {idea["id"] for idea in kept} and len(kept) == 6


def test_8_an_idea_is_not_used_on_another_clip(world):
    idea = ideas(world, cut=pair(world, 0))["ideas"][0]
    rows = slots(world)
    save_timeline(world, [rows[1], rows[0], rows[2]])
    body = {"tap": str(uuid.uuid4()), "estimate_usd": idea["estimate_usd"]}
    status, _ = refused(world, "POST", f"/ideas/{idea['id']}/make", body)
    assert status == 409 and world.fake.seen("submit") == 0
    assert idea["id"] not in {one["id"] for one in ideas(world)["ideas"]}


def test_9_a_failed_clip_is_tried_again_only_by_a_new_tap(world):
    idea = ideas(world)["ideas"][0]
    tap = str(uuid.uuid4())
    world.fake.fail_with = "internal_error"
    make(world, idea, tap=tap)
    world.work()
    make(world, idea, tap=tap)
    assert world.fake.seen("submit") == 1
    world.fake.fail_with = None
    make(world, idea)
    assert world.fake.seen("submit") == 2


def test_10_a_closed_switch_or_another_creator_gets_nothing(world, monkeypatch):
    idea = ideas(world)["ideas"][0]
    path, body = f"/ideas/{idea['id']}/make", {"tap": str(uuid.uuid4()), "estimate_usd": "0.20"}
    assert refused(world, "POST", f"/ideas/{uuid.uuid4()}/make", body) == (409, "idea_gone")
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["10"])
    assert ideas(world)["code"] == "ideas_unavailable"
    assert refused(world, "POST", path, body) == (404, "unavailable")
    monkeypatch.setattr(settings, "effect_groups_enabled", False)
    assert refused(world, "POST", "/ideas", {}) == (404, "unavailable")
    assert world.fake.seen("submit") == 0


def test_11_the_chat_does_not_carry_the_prompts(world):
    ideas(world)
    with sync_session() as db:
        thread = db.get(CreationThread, world.edit.thread_id)
        assert transition_ideas.STATE_KEY in thread.state
    answer = world.http("GET", f"/creation-threads/{world.edit.thread_id}")
    assert answer.status_code == 200, answer.text
    assert "glowing round sun" not in answer.text


def test_12_the_short_shots_of_a_fast_recap_can_hold_an_idea(world):
    pin(world, durations=(0.8, 0.5, 0.8, 2.0))
    found = ideas(world, cut=pair(world, 0))["ideas"]
    assert found and found[0]["end_s"] - found[0]["start_s"] == pytest.approx(0.7, abs=0.02)
    made = make(world, found[0])
    world.work()
    phone.posters(world)
    [take] = ok(world, "GET", f"/{made['group_id']}")["takes"]
    assert take["can_choose"], take


def with_photo(
    world: Any, content: bytes, *, at: int = 1, clips_in_all: int = 4, **options: Any
) -> None:
    """The Montage again, with a photo from Visuals as the clip number ``at``."""
    world.kinds = ("sun", "lamp", "fence", "grass")
    pin(world, **{"durations": (4.0,) * clips_in_all, "photos": (at,), **options})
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


def test_13_an_iphone_photo_beside_a_cut_is_shown_and_becomes_a_transition(world):
    # Only this process may teach PIL the format: an API process that has not opened a photo
    # for anything else is how it went wrong for a creator.
    for known in (Image.OPEN, Image.MIME, Image.EXTENSION):
        for name in [key for key in known if "HEI" in str(key).upper()]:
            known.pop(name)
    with_photo(world, clips.heic("lamp"))
    found = ideas(world)
    assert found["code"] == "ideas", found
    left = pair(world, 0)
    both = np.asarray(Image.open(io.BytesIO(world.looker.calls[0]["frames"][0])))
    side = (both.shape[1] - 24) // 2
    lamp = Image.fromarray(clips.scene("lamp", clips.PORTRAIT)).resize((side, both.shape[0]))
    assert far(both[:, -side:], np.asarray(lamp)) < 6
    [idea] = [one for one in found["ideas"] if one["left_slot_id"] == left["left_slot_id"]]
    made = make(world, idea)
    world.work()
    phone.posters(world)
    view = ok(world, "GET", f"/{made['group_id']}")
    cut_tests.choose(world, made["group_id"], view["takes"][0])
    assert len(overlay(save(world))) == 1


def test_14_one_file_that_cannot_be_opened_leaves_the_other_cuts_their_ideas(world):
    with_photo(world, b"not a picture")
    bad = [row["slot_id"] for row in slots(world)][1]
    found = ideas(world)
    assert found["code"] == "ideas", found
    assert all(bad not in (i["left_slot_id"], i["right_slot_id"]) for i in found["ideas"])
    assert ideas(world) == found
    assert len(world.looker.calls) == 1 and len(world.ledger()) == 1
    asked = {"cut": pair(world, 0)}
    assert refused(world, "POST", "/ideas", asked) == (409, "source_unreadable")
    assert refused(world, "POST", "/ideas", {**asked, "wish": "into the light"})[0] == 409


def test_14_a_video_of_nothing_but_unreadable_cuts_says_so_and_pays_nothing(world):
    with_photo(world, b"not a picture", at=0, clips_in_all=2)
    found = ideas(world)
    assert (found["code"], found["ideas"]) == ("source_unreadable", [])
    assert world.looker.calls == []


def test_14_a_file_that_is_gone_is_still_told_as_gone(world, monkeypatch):
    def gone(path: str, _local: str, **_: Any) -> None:
        raise FileNotFoundError(path)

    monkeypatch.setattr(storage, "download_generation_to_file", gone)
    assert refused(world, "POST", "/ideas", {"cut": pair(world, 0)}) == (409, "source_missing")


def test_15_a_long_video_opens_each_file_once(world, monkeypatch):
    """LASK vlog, 30 December: seven iPhone photos were opened twice each at full size, and
    preparing the pictures took about 30 seconds."""
    with_photo(
        world,
        clips.heic("lamp"),
        durations=(2.0,) * 8,
        clip_of=(0, 1, 2, 3) * 2,
        source_starts=(1.0,) * 4 + (5.0,) * 4,
    )
    opened, fetched = [], []
    read, fetch = boundary_pictures.read_photo, storage.download_generation_to_file
    monkeypatch.setattr(
        boundary_pictures, "read_photo", lambda path: opened.append(path) or read(path)
    )
    monkeypatch.setattr(
        storage,
        "download_generation_to_file",
        lambda path, *args, **kw: fetched.append(path) or fetch(path, *args, **kw),
    )
    assert ideas(world)["ideas"]
    assert len(world.looker.calls[-1]["ids"]) == 6
    assert len(opened) == 1 and len(fetched) == len(set(fetched)) == 4
