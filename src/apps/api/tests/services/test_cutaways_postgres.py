"""Generated clips over speech, through the real routes on real Postgres with a fake fal (KRI-1817).

The failure list this file covers is docs/pipelines/generated-scenes.md, "Generated cutaways". Each
test names its rows. The number of paid submits is asserted in every test that approves a take.
"""

from __future__ import annotations

import contextlib
import json
import threading
import uuid

import pytest

from app.config import settings
from app.database import sync_session
from app.kria.reply_language import reply_language_for
from app.models import CreatorAgentTurn, Job, PlanItem, PlanItemAsset, User
from app.routes.cutaways import _message
from app.services import cutaways
from app.services.client_protocol import GENERATED_CUTAWAYS_PROTOCOL
from tests.fixtures.fake_fal import fake_clip
from tests.kria import cutaway_chain
from tests.kria import scene_set_chain as chain
from tests.kria.cutaway_chain import QUOTE, WINDOW
from tests.services.scene_harness import require_test_database

require_test_database()


@pytest.fixture(scope="module")
def clip() -> bytes:
    return fake_clip(duration_s=3)


@pytest.fixture
def world(monkeypatch, clip):  # noqa: ANN001, ANN201
    built = cutaway_chain.start(monkeypatch)
    yield built
    cutaway_chain.finish(built)


def _window(card: dict) -> tuple[float, float]:
    return card["start_s"], card["end_s"]


def test_c10_c26_a_clip_covers_the_words_as_the_cut_video_says_them(world):
    offer = world.quote()
    assert (offer["start_s"], offer["length_s"]) == pytest.approx((8.8, 2.0))
    card = world.tap(offer)
    assert card["pending"] and [t["state"] for t in card["takes"]] == ["making"]
    assert "usd" not in str(card).lower() and "price" not in str(card).lower()

    world.work()
    card = world.ok(f"/{card['cutaway_id']}/poll")
    take = card["takes"][0]
    assert (card["pending"], card["needs_review"], take["state"]) == (False, False, "ready")
    assert card["active_take_id"] == take["take_id"]
    assert _window(card) == pytest.approx(WINDOW)
    (operation,) = world.operations()
    assert [c["src_gcs_path"] for c in world.cards()] == [operation.output_path]
    assert operation.output_path != operation.original_path

    (request,) = world.fake.submits
    assert request["payload"]["duration"] == 2
    assert QUOTE in request["payload"]["prompt"]
    facts = operation.request_metadata["cutaway"]
    assert facts["prompt_version"] == cutaways.PROMPT_VERSION
    assert world.ledger() == [("settled", 0.28)]

    saved = chain.save_plays(world.edit)
    assert saved["destination"] == "device"
    assert list(WINDOW) in saved["windows"]


def test_c26_a_clip_covers_a_voiceover_and_leaves_her_voice_alone(world, monkeypatch):
    cutaway_chain.make_it_a_voiceover(world, monkeypatch)
    before = world.saved_recipe()
    card = world.make()
    assert _window(card) == pytest.approx((9.8, 11.8))  # no cut on a Voiceover edit
    after = world.saved_recipe()
    assert [9.8, 11.8] in world.full_screen(after)

    def others(recipe):
        return [t for t in recipe.tracks if t.id != "subtitled-fullscreen"], recipe.text_layers

    assert others(after) == others(before)


def test_c1_a_repeated_tap_finds_the_take_it_bought(world):
    offer = world.quote()
    first = world.tap(offer)
    assert world.tap(offer) == first
    world.work()
    placed = world.tap(offer)
    assert placed["active_take_id"] == first["takes"][0]["take_id"]
    assert world.tap(offer) == placed
    assert (len(world.fake.submits), world.drafts()) == (1, 1)


def test_c1_two_taps_at_once_buy_one_take(world):
    offer = world.quote()
    together = threading.Barrier(2)
    answers = []

    def press():
        together.wait()
        with sync_session() as db:
            answers.append(
                cutaways.approve_take(
                    db,
                    world.edit.user_id,
                    world.edit.item_id,
                    digest=offer["digest"],
                    quote=offer["quote"],
                )
            )

    taps = [threading.Thread(target=press) for _ in range(2)]
    for tap in taps:
        tap.start()
    for tap in taps:
        tap.join()
    assert len(answers) == 2
    assert len({answer["takes"][0]["take_id"] for answer in answers}) == 1
    assert len(world.fake.submits) == 1


def test_c2_c4_another_take_is_one_take_however_often_it_is_tapped(world):
    cutaway_id = world.make()["cutaway_id"]
    offers = [world.ok("/quote", {"cutaway_id": cutaway_id}) for _ in range(2)]
    for offer in offers:
        card = world.ok(f"/{cutaway_id}/takes", {"digest": offer["digest"]})
    assert [t["state"] for t in card["takes"]] == ["ready", "making"]
    assert len(world.fake.submits) == 2
    assert world.refused("/quote", {"cutaway_id": cutaway_id}) == "take_in_progress"
    assert world.refused("/quote", {"quote": QUOTE}) == "take_in_progress"
    assert world.refused(f"/{cutaway_id}/takes", {"digest": "0" * 64}) == "take_in_progress"
    assert len(world.fake.submits) == 2


@pytest.mark.parametrize("change", ["words", "card", "digest"])
def test_c3_a_stale_approval_buys_nothing(world, change):
    offer = world.quote()
    digest = offer["digest"]
    if change == "words":
        chain.pin_cut(world.edit, [(0.0, 2.5), (3.0, 6.1), (7.1, chain.TAKE_S)])
    elif change == "card":
        world.edit_draft(
            {
                "op": "patch_overlay",
                "overlay_index": world.card_index("card-fullscreen"),
                "patch": {"start_s": 10.5, "end_s": 12.0},
            }
        )
    else:
        digest = "0" * 64
    assert world.refused("", {"quote": QUOTE, "digest": digest}) == "quote_changed"
    assert (world.fake.submits, world.operations()) == ([], [])


def test_c5_c11_c15_undo_takes_the_clip_out_for_good_and_keeps_the_take(world):
    card = world.make()
    path = f"/{card['cutaway_id']}/changes/{card['undo_change_id']}/undo"
    for _ in range(2):
        undone = world.ok(path)
        assert (undone["active_take_id"], undone["card_id"], undone["pending"]) == (
            None,
            None,
            False,
        )
    world.ok(f"/{card['cutaway_id']}/poll")
    assert (world.cards(), world.drafts(), len(world.visuals())) == ([], 2, 1)

    back = world.ok(f"/{card['cutaway_id']}/takes/{card['takes'][0]['take_id']}/choose")
    assert _window(back) == pytest.approx(WINDOW)
    assert len(world.fake.submits) == 1
    world.ok(f"/{card['cutaway_id']}/changes/{back['undo_change_id']}/undo")

    again = world.make()
    assert again["cutaway_id"] == card["cutaway_id"]
    assert [t["state"] for t in again["takes"]] == ["ready", "ready"]
    assert again["active_take_id"] == again["takes"][1]["take_id"]
    assert len(world.fake.submits) == 2


def test_c11_a_clip_the_creator_removed_in_the_editor_stays_out(world):
    card = world.make()
    world.edit_draft({"op": "remove_overlay", "overlay_index": world.card_index(card["card_id"])})
    polled = world.ok(f"/{card['cutaway_id']}/poll")
    assert (polled["active_take_id"], polled["undo_change_id"], world.cards()) == (None, None, [])


def test_c6_a_failed_take_can_be_followed_by_a_new_one(world):
    world.fake.fail_with = "content_policy_violation"
    card = world.make()
    take = card["takes"][0]
    assert (take["state"], take["code"], take["can_choose"]) == ("failed", "clip_failed", False)
    assert take["message"] and not card["pending"]
    world.fake.fail_with = None
    card = world.another(card["cutaway_id"])
    assert [t["state"] for t in card["takes"]] == ["failed", "ready"]
    assert card["active_take_id"] == card["takes"][1]["take_id"]
    assert len(world.fake.submits) == 2


@pytest.mark.parametrize(
    ("quote", "code"),
    [
        ("I scored 40 goals", "quote_not_found"),
        ("...", "quote_not_found"),
        ("Our coach", "quote_not_found"),  # the cleanup cut removed these words
        ("See you next week", "no_room"),  # a full-screen card is there
    ],
)
def test_c7_c8_a_passage_that_cannot_be_covered_is_refused(world, quote, code):
    assert world.refused("/quote", {"quote": quote}) == code
    assert world.refused("", {"quote": quote, "digest": "0" * 64}) == code
    assert (world.fake.submits, world.drafts()) == ([], 0)


def test_c8_a_clip_stops_before_the_next_card_and_long_words_get_three_seconds(world):
    offer = world.quote("Friday")  # 1.7 s before the full-screen card
    assert offer["length_s"] < 2.0
    assert offer["start_s"] + offer["length_s"] == pytest.approx(17.0)
    index = world.card_index("card-fullscreen")
    world.edit_draft({"op": "patch_overlay", "overlay_index": index, "patch": {"start_s": 16.5}})
    assert world.refused("/quote", {"quote": "Friday"}) == "no_room"
    long = world.quote("I scored 12 goals across the season")
    assert long["length_s"] == 3.0
    world.tap(long)
    assert world.fake.submits[-1]["payload"]["duration"] == 3


def test_c9_c17_a_take_with_no_room_left_waits_for_the_creator(world):
    card = world.tap(world.quote())
    index = world.card_index("card-fullscreen")
    world.edit_draft(
        {"op": "patch_overlay", "overlay_index": index, "patch": {"start_s": 9.0, "end_s": 10.5}}
    )
    world.work()
    for _ in range(2):
        card = world.ok(f"/{card['cutaway_id']}/poll")
        take = card["takes"][0]
        assert (take["state"], take["code"], take["can_choose"]) == ("ready", "no_room", True)
        assert not card["pending"] and card["active_take_id"] is None
    choose = f"/{card['cutaway_id']}/takes/{take['take_id']}/choose"
    assert world.refused(choose) == "no_room"
    world.edit_draft(
        {"op": "patch_overlay", "overlay_index": index, "patch": {"start_s": 14.0, "end_s": 15.5}}
    )
    card = world.ok(choose)
    assert _window(card) == pytest.approx(WINDOW)
    assert card["takes"][0]["code"] is None
    assert len(world.fake.submits) == 1


def test_c12_polls_that_arrive_together_place_one_card(world):
    card = world.tap(world.quote())
    world.work()
    together = threading.Barrier(3)
    answers = []

    def poll():
        together.wait()
        with sync_session() as db:
            answers.append(
                cutaways.poll_cutaway(
                    db, world.edit.user_id, world.edit.item_id, uuid.UUID(card["cutaway_id"])
                )
            )

    polls = [threading.Thread(target=poll) for _ in range(3)]
    for thread in polls:
        thread.start()
    for thread in polls:
        thread.join()
    assert len({answer["card_id"] for answer in answers}) == 1 and len(answers) == 3
    assert (world.drafts(), len(world.cards())) == (1, 1)


def test_c13_a_chat_turn_holds_the_clip_until_it_ends(world, monkeypatch):
    card = world.tap(world.quote())
    world.work()
    busy = True
    monkeypatch.setattr("app.services.intent_review_fence.thread_busy", lambda *_a, **_k: busy)
    waiting = world.ok(f"/{card['cutaway_id']}/poll")
    assert waiting["pending"] and waiting["takes"][0]["state"] == "ready"
    choose = f"/{card['cutaway_id']}/takes/{card['takes'][0]['take_id']}/choose"
    assert world.refused(choose) == "busy"
    assert world.drafts() == 0
    busy = False
    assert world.ok(f"/{card['cutaway_id']}/poll")["active_take_id"]


def test_c14_c15_c16_takes_replace_each_other_and_undo_in_order(world):
    first = world.make()
    cutaway_id = first["cutaway_id"]
    second = world.another(cutaway_id)
    one, two = (take["take_id"] for take in second["takes"])
    assert second["active_take_id"] == two
    assert (second["card_id"], _window(second)) == (first["card_id"], _window(first))
    undo = f"/{cutaway_id}/changes/{{}}/undo"
    assert world.refused(undo.format(first["undo_change_id"])) == "change_not_current"

    chosen = world.ok(f"/{cutaway_id}/takes/{one}/choose")
    assert chosen["active_take_id"] == one and _window(chosen) == _window(first)
    drafts = world.drafts()
    assert world.ok(f"/{cutaway_id}/takes/{one}/choose") == chosen
    assert world.drafts() == drafts

    back = world.ok(undo.format(chosen["undo_change_id"]))
    assert (back["active_take_id"], back["undo_change_id"]) == (two, second["undo_change_id"])
    back = world.ok(undo.format(second["undo_change_id"]))
    assert (back["active_take_id"], back["undo_change_id"]) == (one, first["undo_change_id"])
    assert world.ok(undo.format(first["undo_change_id"]))["card_id"] is None
    assert (len(world.fake.submits), len(world.visuals())) == (2, 2)
    assert world.refused(undo.format(uuid.uuid4())) == "not_found"


def test_c17_the_clip_is_flagged_when_its_words_change_and_nothing_is_made(world):
    card = world.make()
    cues = chain.cues(chain.cut_clock())
    at = next(i for i, cue in enumerate(cues) if QUOTE in cue["text"])

    def reworded(text):
        world.set_variant(
            caption_cues=[{**c, "text": text} if i == at else c for i, c in enumerate(cues)]
        )
        return world.every_cutaway()[0]["needs_review"]

    assert not reworded("I scored 12 goals across the YEAR!")
    assert reworded("I scored 14 goals across the season.")
    accepted = world.ok(f"/{card['cutaway_id']}/takes/{card['active_take_id']}/choose")
    assert not accepted["needs_review"]
    assert (len(world.fake.submits), world.drafts()) == (1, 1)


@pytest.mark.parametrize(
    "keep",
    [
        [(0.0, 6.1), (7.1, 9.7), (11.0, chain.TAKE_S)],  # the words are gone
        [(0.0, 2.5), (5.9, 6.1), (7.1, chain.TAKE_S)],  # they are said 3.4 s earlier
    ],
)
def test_c17_the_clip_is_flagged_when_its_words_are_cut_or_move(world, keep):
    world.make()
    cards = world.cards()
    chain.pin_cut(world.edit, keep)
    card = world.every_cutaway()[0]
    assert card["needs_review"] and card["active_take_id"]
    assert world.cards() == cards
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize("failure", ["visuals_full", "storage_failed"])
def test_c18_a_paid_file_that_could_not_be_stored_is_kept(world, monkeypatch, failure):
    from app.services import fal_video_jobs as jobs
    from app.services.visual_pool_capacity import VisualsFull

    real, calls = jobs.make_phone_copy, []

    def broken(*args):
        calls.append(args)
        raise VisualsFull() if failure == "visuals_full" else OSError("bucket down")

    monkeypatch.setattr(jobs, "make_phone_copy", broken)
    card = world.make()
    take = card["takes"][0]
    while take["state"] == "making":  # the sweep's tries
        world.queue.append(("admit", uuid.UUID(take["take_id"]), 0))
        world.work()
        take = world.poll(card)["takes"][0]
    assert len(calls) == (3 if failure == "storage_failed" else 1)
    assert (take["state"], take["code"], take["can_choose"]) == ("failed", failure, True)
    monkeypatch.setattr(jobs, "make_phone_copy", real)
    card = world.ok(f"/{card['cutaway_id']}/takes/{take['take_id']}/choose")
    assert card["pending"] and card["takes"][0]["state"] == "making"
    world.work()
    assert world.ok(f"/{card['cutaway_id']}/poll")["active_take_id"] == take["take_id"]
    assert len(world.fake.submits) == 1


def test_c19_an_unknown_take_does_not_block_another(world):
    world.fake.submit_behaviour = "drop_response"
    card = world.tap(world.quote())
    assert [(t["state"], t["code"]) for t in card["takes"]] == [("failed", "clip_lost")]
    assert not card["pending"]
    world.fake.submit_behaviour = "accept"
    card = world.another(card["cutaway_id"])
    assert card["active_take_id"] == card["takes"][1]["take_id"]
    assert len(world.fake.submits) == 2


def test_c20_a_spending_limit_or_a_missing_consent_is_said_plainly(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_monthly_budget_usd", 0.01)
    card = world.tap(world.quote())
    take = card["takes"][0]
    assert (take["state"], take["code"]) == ("failed", "budget_unavailable")
    with sync_session() as db:
        db.get(User, world.edit.user_id).generated_media_consent_version = None
        db.commit()
    offer = world.ok("/quote", {"cutaway_id": card["cutaway_id"]})
    answer = world.call("", {"quote": QUOTE, "digest": offer["digest"]})
    assert answer.status_code == 403
    assert answer.json()["detail"] == {
        "code": "generated_media_consent_required",
        "message": "Allow generated media to make clips.",
    }
    assert world.fake.requests == []


def test_c21_another_creator_finds_nothing(world, monkeypatch):
    card = world.make()
    stranger = cutaway_chain.start(monkeypatch)
    monkeypatch.setattr(settings, "generated_cutaways_user_ids", ["*"])
    monkeypatch.setattr(settings, "generated_scenes_user_ids", ["*"])
    cutaway_id, take_id = card["cutaway_id"], card["takes"][0]["take_id"]
    paths = [
        ("GET", "", None),
        ("POST", "/quote", {"quote": QUOTE}),
        ("POST", "/quote", {"cutaway_id": cutaway_id}),
        ("POST", "", {"quote": QUOTE, "digest": "0" * 64}),
        ("POST", f"/{cutaway_id}/takes", {"digest": "0" * 64}),
        ("POST", f"/{cutaway_id}/poll", None),
        ("POST", f"/{cutaway_id}/takes/{take_id}/choose", None),
        ("POST", f"/{cutaway_id}/changes/{card['undo_change_id']}/undo", None),
    ]
    for method, path, body in paths:
        answer = world.call(path, body, method, user_id=stranger.edit.user_id)
        assert answer.status_code == 404, (path, answer.text)
    for method, path, body in paths[4:]:  # her own edit, with the other creator's ids
        assert stranger.refused(path, body, method) == "not_found"
    assert stranger.fake.submits == []


@pytest.mark.parametrize(
    "switch",
    ["generated_cutaways_enabled", "generated_cutaways_user_ids", "generated_scenes_enabled"],
)
def test_c22_a_switch_turns_every_route_off(world, monkeypatch, switch):
    card = world.make()
    monkeypatch.setattr(settings, switch, [] if switch.endswith("ids") else False)
    assert world.refused("", None, "GET") == "unavailable"
    assert world.refused(f"/{card['cutaway_id']}/poll") == "unavailable"
    assert world.refused("/quote", {"quote": QUOTE}) == "unavailable"
    assert not _app_is_told(world)


def _app_is_told(world):
    return world.http("GET", "/creation-threads/capabilities").json()["cutaways"]


def test_c22_the_app_is_told_when_it_may_make_clips(world):
    assert _app_is_told(world)


@pytest.mark.parametrize("older", ["protocol", "feature"])
def test_c55_an_app_without_the_clip_screens_is_offered_nothing(world, older):
    card = world.make()
    cutaway_id, take_id = card["cutaway_id"], card["takes"][0]["take_id"]
    digest = world.ok("/quote", {"cutaway_id": cutaway_id})["digest"]
    if older == "protocol":
        world.protocol = GENERATED_CUTAWAYS_PROTOCOL - 1
    else:
        world.features = "sceneSets,storyContext"  # another branch's build with the same number
    assert not _app_is_told(world)
    for path, body, method in (
        ("", None, "GET"),
        ("/quote", {"quote": QUOTE}, "POST"),
        ("", {"quote": QUOTE, "digest": digest}, "POST"),
        (f"/{cutaway_id}/takes", {"digest": digest}, "POST"),
        (f"/{cutaway_id}/poll", None, "POST"),
        (f"/{cutaway_id}/takes/{take_id}/choose", None, "POST"),
        (f"/{cutaway_id}/changes/{card['undo_change_id']}/undo", None, "POST"),
    ):
        assert world.call(path, body, method).status_code == 426, path
    assert (len(world.fake.submits), world.drafts()) == (1, 1)


def test_c22_a_saved_clip_plays_with_cutaways_off(world, monkeypatch):
    world.make()
    monkeypatch.setattr(settings, "generated_cutaways_enabled", False)
    assert list(WINDOW) in chain.save_plays(world.edit)["windows"]


# Per-effect access and reasons (KRI-1834): docs/pipelines/generated-media-fal.md, rows FM1-FM5.


def _capability(world) -> tuple[bool, str | None]:
    told = world.http("GET", "/creation-threads/capabilities").json()
    return told["cutaways"], told.get("cutaways_unavailable")


def test_fm1_an_invited_account_is_told_nothing_is_missing(world):
    assert _capability(world) == (True, None)


@pytest.mark.parametrize(
    "switch, value, reason",
    [
        ("generated_cutaways_enabled", False, "feature_off"),
        ("generated_cutaways_user_ids", [], "not_invited"),
        ("generated_scenes_enabled", False, "needs_scenes"),
    ],
)
def test_fm4_fm5_each_gate_gives_its_own_reason(world, monkeypatch, switch, value, reason):
    card = world.make()
    monkeypatch.setattr(settings, switch, value)
    for path, body, method in (
        ("", None, "GET"),
        ("/quote", {"quote": QUOTE}, "POST"),
        (f"/{card['cutaway_id']}/poll", None, "POST"),
    ):
        answer = world.call(path, body, method)
        assert answer.status_code == 404, path  # the status and code an older app reads
        detail = answer.json()["detail"]
        assert (detail["code"], detail["reason"]) == ("unavailable", reason), path
        with reply_language_for("tr"):
            turkish = _message("unavailable", reason)
        assert detail["message"] == _message("unavailable", reason) != turkish
    assert _capability(world) == (False, reason)
    assert len(world.fake.submits) == 1


def _never(*_args, **_kwargs):
    raise AssertionError("a switched-off effect reached the paid path")


# The effect list stops new spend only (#2869 review): rows FM11-FM13.


def _spend_paths(world, card) -> list[tuple[str, dict]]:
    """Every route that asks fal for a price or a take, with a digest got while it was open."""
    cutaway_id = card["cutaway_id"]
    again = world.ok("/quote", {"cutaway_id": cutaway_id})["digest"]
    fresh = world.quote()
    return [
        ("/quote", {"quote": QUOTE}),
        ("/quote", {"cutaway_id": cutaway_id}),
        ("", {"quote": fresh["quote"], "digest": fresh["digest"]}),
        (f"/{cutaway_id}/takes", {"digest": again}),
    ]


def test_fm11_fm13_a_closed_effect_list_keeps_saved_and_unfinished_clips(world, monkeypatch):
    card = world.make()
    world.start_another(card)  # bought before the list closed: still being made
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["01", "11"])
    assert _capability(world) == (True, None)  # the app keeps the creator's clip controls
    world.work()
    card = world.poll(card)
    assert [take["state"] for take in card["takes"]] == ["ready", "ready"]
    assert [c["cutaway_id"] for c in world.every_cutaway()] == [card["cutaway_id"]]
    chosen = world.choose(card, 0)
    assert chosen["active_take_id"] == card["takes"][0]["take_id"]
    assert world.undo(chosen)["active_take_id"] == card["takes"][1]["take_id"]
    assert list(WINDOW) in chain.save_plays(world.edit)["windows"]  # Save, reopen, export
    assert len(world.fake.submits) == 2  # the take bought before, and nothing new


def test_fm12_a_closed_effect_list_prices_and_buys_nothing_new(world, monkeypatch):
    card = world.make()
    paths = _spend_paths(world, card)
    ledger = world.ledger()
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["01", "11"])
    monkeypatch.setattr(cutaways, "quote_video_job", _never)
    monkeypatch.setattr(cutaways, "submit_video_job", _never)
    for path, body in paths:
        answer = world.call(path, body)
        detail = answer.json()["detail"]
        assert (answer.status_code, detail["code"], detail["reason"]) == (
            404,
            "unavailable",
            "effect_off",
        ), path
        assert detail["message"] == _message("unavailable", "effect_off")
    assert not cutaways.available(world.edit.user_id)  # chat offers no new clip either
    assert (len(world.fake.submits), world.ledger()) == (1, ledger)


@pytest.mark.parametrize("listed", [["09"], ["10"], ["*"]])
def test_fm3_either_text_to_video_effect_opens_the_clip_routes(world, monkeypatch, listed):
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", listed)
    assert world.make()["takes"][0]["state"] == "ready"
    assert _capability(world) == (True, None)


@pytest.mark.parametrize("older", ["protocol", "feature"])
def test_fm4_an_old_app_is_told_to_update_only_when_that_opens_clips(world, monkeypatch, older):
    if older == "protocol":
        world.protocol = GENERATED_CUTAWAYS_PROTOCOL - 1
    else:
        world.features = "sceneSets,storyContext"
    assert _capability(world) == (False, "update_app")
    monkeypatch.setattr(settings, "generated_cutaways_user_ids", [])
    assert _capability(world) == (False, "not_invited")


@pytest.mark.parametrize(
    "switch, value, reason",
    [
        ("ai_fal_daily_takes_per_user", 0, "daily_limit"),
        ("ai_fal_video_budget_usd", 0.01, "budget_out"),
    ],
)
def test_fm4_a_take_the_ledger_refused_says_why(world, monkeypatch, switch, value, reason):
    offer = world.quote()
    monkeypatch.setattr(settings, switch, value)
    (take,) = world.tap(offer)["takes"]
    assert (take["state"], take["code"], take["reason"]) == ("failed", "budget_unavailable", reason)
    assert take["message"] == _message("budget_unavailable", reason)
    assert world.fake.submits == []


def test_fm4_a_quote_over_the_request_ceiling_says_budget(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_max_request_usd", 0.01)
    answer = world.call("/quote", {"quote": QUOTE})
    detail = answer.json()["detail"]
    assert (answer.status_code, detail["code"], detail["reason"]) == (
        409,
        "budget_unavailable",
        "budget_out",
    )


async def test_c23_a_scene_route_does_not_change_a_clip(world):
    from fastapi import HTTPException

    import app.routes.scene_sets as routes

    card = world.make()
    for handler, args in (
        (routes.scene_card_source, (card["card_id"],)),
        (routes.scene_words, (card["card_id"],)),
    ):
        with pytest.raises(HTTPException) as refusal:
            await chain.call(world.edit, handler, *args)
        assert (refusal.value.status_code, refusal.value.detail["code"]) == (409, "not_a_scene")
    with pytest.raises(HTTPException) as refusal:
        await chain.call(world.edit, routes.scene_words, "no-such-card")
    assert refusal.value.status_code == 404


def test_c24_chat_is_not_offered_a_take_as_a_scene(world):
    from app.services.generated_overlay_pool import load_pool_sync

    world.make()
    (asset,) = world.visuals()
    assert (asset.analysis["source"], asset.analysis["cutaway"]) == ("generated_scene", True)
    with sync_session() as db:
        item, owner = world.edit.item_id, world.edit.user_id
        assert load_pool_sync(db, item, owner) == []
        assert [r["id"] for r in load_pool_sync(db, item, owner, ids=(asset.id,))] == [
            str(asset.id)
        ]


async def test_c24_chat_lists_a_scene_and_not_the_clip_beside_it(world, monkeypatch):
    from app.database import AsyncSessionLocal
    from app.kria import scene_chat
    from app.models import CreationThread
    from app.services.turn_checkpoint import turn_run_id
    from tests.kria import scene_change_chain

    _set, (scene, *_rest) = await scene_change_chain.placed(world.edit, [(0, None)])
    clip = world.make()

    async def open_build(_db):
        return True

    monkeypatch.setattr(scene_chat, "_open_for", lambda *_args: True)
    monkeypatch.setattr(scene_chat, "_sending_build_ok", open_build)
    asks = [{"ask": "change_scene", "card_id": clip["card_id"], "kind": "prompt", "prompt": "x"}]
    token = turn_run_id.set(uuid.uuid4())
    try:
        async with AsyncSessionLocal() as db:
            thread = await db.get(CreationThread, world.edit.thread_id)
            listed = await scene_chat.view(
                db,
                thread=thread,
                item_id=world.edit.item_id,
                variant={"media_overlays": world.cards()},
            )
            turn = await scene_chat.check(
                db,
                thread_id=world.edit.thread_id,
                item_id=world.edit.item_id,
                asks=asks,
                snapshot={"scenes": listed},
            )
    finally:
        turn_run_id.reset(token)
    assert len(world.cards()) == 2
    assert [row["card_id"] for row in listed["made"]] == [scene.placement_id]
    assert (turn.actions, turn.sentences) == ((), ())


async def test_c24_the_planner_lists_the_creators_visuals_without_a_take(world, monkeypatch):
    from app.database import AsyncSessionLocal
    from app.kria import planner
    from app.models import CreationThreadEvent, PlanItem
    from app.services.turn_checkpoint import turn_run_id

    world.make()
    thread_id, item_id, owner_id = world.edit.thread_id, world.edit.item_id, world.edit.user_id
    with sync_session() as db:
        shared = {"user_id": owner_id, "plan_item_id": item_id, "status": "ready"}
        for kind, analysis in (("image", {}), ("video", {"source": "generated_scene"})):
            path = f"users/{owner_id}/{uuid.uuid4()}"
            db.add(PlanItemAsset(**shared, kind=kind, gcs_path=path, analysis=analysis))
        event = CreationThreadEvent(
            thread_id=thread_id,
            sequence=900,
            revision=900,
            role="user",
            event_type="user_message",
            content="Add a picture",
            payload={"client_features": ["visualLibraryEditing"], "client_protocol": 99},
        )
        db.add(event)
        db.flush()
        turn = CreatorAgentTurn(
            thread_id=thread_id,
            source_event_id=event.id,
            client_event_id=str(uuid.uuid4()),
            request_digest="0",
            status="completed",
        )
        db.add(turn)
        db.commit()
        turn_id = turn.id
    snapshot: dict = {}
    token = turn_run_id.set(turn_id)
    try:
        async with AsyncSessionLocal() as db:
            job = await db.get(Job, world.edit.job_id)
            item = await db.get(PlanItem, item_id)
            variant = job.assembly_plan["variants"][0]
            await planner._attach_visual_variations(
                db, snapshot=snapshot, job=job, variant=variant, item=item
            )
    finally:
        turn_run_id.reset(token)
    assert "scene" in [row["kind"] for row in snapshot["visual_library"]]
    take = world.ok("", method="GET")["cutaways"][0]["takes"][0]
    assert take["asset_id"] not in [row["id"] for row in snapshot["visual_library"]]


def test_c25_the_older_operation_routes_have_no_take(world):
    world.make()
    (operation,) = world.operations()
    base = f"/plan-items/{world.edit.item_id}/generated-media"
    for method, path in (
        ("GET", f"{base}/{operation.id}"),
        ("POST", f"{base}/{operation.id}/retry-storage"),
        ("POST", f"{base}/{operation.id}/accept"),
    ):
        answer = world.http(method, path, json={} if path.endswith("accept") else None)
        assert answer.status_code == 404, (path, answer.text)


def test_a_take_removed_from_visuals_cannot_be_chosen(world):
    card = world.make()
    world.ok(f"/{card['cutaway_id']}/changes/{card['undo_change_id']}/undo")
    with sync_session() as db:
        db.delete(db.get(PlanItemAsset, uuid.UUID(card["takes"][0]["asset_id"])))
        db.commit()
    take = world.every_cutaway()[0]["takes"][0]
    assert (take["state"], take["code"], take["can_choose"]) == ("failed", "take_removed", False)
    choose = f"/{card['cutaway_id']}/takes/{take['take_id']}/choose"
    assert world.refused(choose) == "take_unavailable"


def test_c27_another_take_replaces_one_deleted_from_visuals(world):
    first = world.make()
    world.forget_visual(first["takes"][0])
    second = world.another(first["cutaway_id"])
    assert second["active_take_id"] == second["takes"][1]["take_id"]
    assert (second["card_id"], len(world.cards())) == (first["card_id"], 1)
    undone = world.undo(second)
    assert undone["card_id"] is None and not world.cards()


def test_c28_overlapping_words_are_sold_once(world):
    late = world.quote("scored 12 goals across")
    world.tap(world.quote())
    assert world.refused("/quote", {"quote": "scored 12 goals"}) == "take_in_progress"
    stale = {"quote": late["quote"], "digest": late["digest"]}
    assert world.refused("", stale) == "take_in_progress"
    assert world.quote("We won 3 games")["length_s"] > 0
    assert len(world.operations()) == 1


def test_c29_undo_while_a_newer_take_is_made_keeps_the_clip_out(world):
    card = world.make()
    world.start_another(card)
    undone = world.undo(card)
    assert undone["card_id"] is None
    world.work()
    card = world.poll(card)
    assert card["card_id"] is None and not card["pending"]
    assert [take["state"] for take in card["takes"]] == ["ready", "ready"]
    assert world.choose(card, 1)["active_take_id"] == card["takes"][1]["take_id"]


def test_c29_a_chosen_take_is_not_replaced_by_one_that_waited(world):
    card = world.make()
    world.undo(card)
    world.start_another(card)
    world.work()
    chosen = world.choose(card, 0)
    assert world.poll(card)["active_take_id"] == chosen["takes"][0]["take_id"]


@pytest.mark.parametrize("newer", ["being made", "waiting"])
def test_c29_choosing_the_shown_take_keeps_it(world, newer):
    card = world.make()
    world.start_another(card)
    if newer == "waiting":
        world.work()
    world.choose(card, 0)
    world.work()
    card = world.poll(card)
    assert card["active_take_id"] == card["takes"][0]["take_id"] and not card["pending"]
    assert card["takes"][1]["can_choose"]
    assert (world.drafts(), len(world.fake.submits)) == (1, 2)


def test_c19_a_late_take_does_not_replace_a_newer_one(world):
    from app.models import GeneratedMediaOperation

    card = world.tap(world.quote())
    first = uuid.UUID(card["takes"][0]["take_id"])
    with sync_session() as db:
        db.get(GeneratedMediaOperation, first).state = "unknown"
        db.commit()
    late = world.every_cutaway()[0]["takes"][0]
    assert (late["state"], late["code"]) == ("unknown", "outcome_unknown")
    held, world.queue[:] = list(world.queue), []
    card = world.another(card["cutaway_id"])
    assert card["active_take_id"] == card["takes"][1]["take_id"]
    world.queue[:] = held
    world.fake.polls_before_complete = 0
    world.work()
    card = world.poll(card)
    assert card["takes"][0]["state"] == "ready"
    assert card["active_take_id"] == card["takes"][1]["take_id"]


def test_c30_a_chosen_take_shows_once_its_file_is_stored(world, monkeypatch):
    from app.services import fal_video_jobs as jobs
    from app.services.visual_pool_capacity import VisualsFull

    def full(*_args):
        raise VisualsFull()

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "make_phone_copy", full)
        card = world.make()
    card = world.another(card["cutaway_id"])
    assert card["active_take_id"] == card["takes"][1]["take_id"]
    assert world.choose(card, 0)["pending"]
    world.work()
    card = world.poll(card)
    assert card["active_take_id"] == card["takes"][0]["take_id"] and not card["pending"]
    assert len(world.fake.submits) == 2


def test_c30_a_chosen_take_shows_after_the_card_it_was_to_replace_is_gone(world, monkeypatch):
    from app.services import fal_video_jobs as jobs
    from app.services.visual_pool_capacity import VisualsFull

    def full(*_args):
        raise VisualsFull()

    card = world.make()
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "make_phone_copy", full)
        world.another(card["cutaway_id"])
    card = world.undo(card)
    assert world.choose(card, 1)["pending"]
    world.work()
    card = world.poll(card)
    assert card["card_id"] and card["active_take_id"] == card["takes"][1]["take_id"]


def test_c31_storing_is_still_making_until_the_tries_are_used(world, monkeypatch):
    from app.services import fal_video_jobs as jobs

    def broken(*_args):
        raise OSError("bucket down")

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "make_phone_copy", broken)
        card = world.make()
    assert card["pending"] and card["takes"][0]["state"] == "making"
    assert world.refused("/quote", {"cutaway_id": card["cutaway_id"]}) == "take_in_progress"
    jobs.admit_video_job(uuid.UUID(card["takes"][0]["take_id"]))
    assert world.poll(card)["card_id"]


def test_c32_a_card_the_draft_brought_back_can_be_undone_again(world):
    card = world.make()
    payload = world.draft_payload()
    world.undo(card)
    world.put_back(payload)
    back = world.every_cutaway()[0]
    assert back["active_take_id"] == card["active_take_id"]
    assert world.undo(back)["card_id"] is None and not world.cards()


def test_c32_an_older_card_brought_back_can_be_undone_after_another_was_placed(world):
    card = world.make()
    payload = world.draft_payload()
    card = world.choose(world.undo(card), 0)
    world.put_back(payload)
    back = world.every_cutaway()[0]
    assert back["card_id"] != card["card_id"]
    assert world.undo(back)["card_id"] is None and not world.cards()


@pytest.mark.parametrize("meanwhile", ["the take is gone", "she moved the card and chose"])
def test_c33_a_refused_poll_writes_only_what_is_still_true(world, monkeypatch, meanwhile):
    from app.models import GeneratedMediaOperation
    from app.services import cutaways

    card = world.tap(world.quote())
    world.work()
    real = cutaways._show

    def refused_then_overtaken(db, *args, **kwargs):
        monkeypatch.setattr(cutaways, "_show", real)
        db.rollback()
        if meanwhile == "the take is gone":
            with sync_session() as other:
                take_id = uuid.UUID(card["takes"][0]["take_id"])
                other.delete(other.get(GeneratedMediaOperation, take_id))
                other.commit()
        else:
            world.choose(card, 0)
        raise cutaways.CutawayRefused("no_room")

    monkeypatch.setattr(cutaways, "_show", refused_then_overtaken)
    if meanwhile == "the take is gone":
        assert world.refused(f"/{card['cutaway_id']}/poll") == "not_found"
    else:
        card = world.poll(card)
        assert card["card_id"] and card["takes"][0]["code"] is None


def test_c34_a_clip_never_moves_to_the_same_words_elsewhere(world):
    chain.pin_cut(world.edit, [(0.0, chain.TAKE_S)])
    card = world.tap(world.quote("We"))
    assert card["pending"]
    world.work()
    chain.pin_cut(world.edit, [(0.0, 2.5), (6.1, chain.TAKE_S)])  # "We train" is still said
    take = world.poll(card)["takes"][0]
    assert (take["state"], take["code"]) == ("ready", "quote_not_found")
    assert not world.cards()


def test_c35_a_card_removed_while_another_take_is_made_stays_out(world):
    card = world.make()
    world.start_another(card)
    index = world.card_index(card["card_id"])
    world.edit_draft({"op": "remove_overlay", "overlay_index": index})
    world.work()
    card = world.poll(card)
    assert card["card_id"] is None and not card["pending"]
    assert card["takes"][1] | {"state": "ready", "code": None} == card["takes"][1]
    assert world.choose(card, 1)["card_id"]


def test_c36_no_worker_writes_the_video_while_a_take_is_placed(world, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError

    from app.services import cutaways

    card = world.tap(world.quote())
    world.work()
    real, tried = cutaways._placement, []

    def watched(move, *args, **kwargs):
        with sync_session() as worker, pytest.raises(OperationalError) as held:
            worker.execute(
                select(Job.id).where(Job.id == world.edit.job_id).with_for_update(nowait=True)
            )
        tried.append(held.value.orig.pgcode)
        return real(move, *args, **kwargs)

    monkeypatch.setattr(cutaways, "_placement", watched)
    card = world.poll(card)
    card = world.undo(card)
    world.choose(card, 0)
    assert tried == ["55P03"] * 3


def test_c20_a_low_request_limit_is_said_at_the_quote(world, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_max_request_usd", 0.01)
    assert world.refused("/quote", {"quote": QUOTE}) == "budget_unavailable"


def test_another_http_error_is_not_called_a_missing_consent(world, monkeypatch):
    from fastapi import HTTPException

    from app.services import cutaways

    def busy(*_args, **_kwargs):
        raise HTTPException(503, "Try later")

    monkeypatch.setattr(cutaways, "quote_cutaway", busy)
    answer = world.call("/quote", {"quote": QUOTE})
    assert (answer.status_code, answer.json()["detail"]) == (503, "Try later")


def test_refusals_speak_the_chats_language(world):
    from tests.kria.scene_change_chain import set_language

    set_language(world.edit, "tr")
    answer = world.call("/quote", {"quote": "no such words"})
    assert answer.json()["detail"] == {
        "code": "quote_not_found",
        "message": "Videoda bu sözler geçmiyor. Videoda geçen sözleri seç.",
    }


def _change_card(world, card_id, **values):
    payload = world.draft_payload()
    for row in payload["media_overlays"]:
        if row["id"] == card_id:
            row.update(values)
    world.put_back(payload)


def _second_card(world, card_id):
    """The creator's own copy of the card, elsewhere in the video."""
    payload = world.draft_payload()
    row = next(row for row in payload["media_overlays"] if row["id"] == card_id)
    payload["media_overlays"].append({**row, "id": uuid.uuid4().hex, "start_s": 5.0, "end_s": 7.0})
    world.put_back(payload)


@pytest.mark.parametrize("enabled", [True, False])
def test_c57_her_visuals_say_which_video_is_a_clip(world, monkeypatch, enabled):
    world.make()
    monkeypatch.setattr(settings, "generated_cutaways_enabled", enabled)
    listed = world.http("GET", f"/plan-items/{world.edit.item_id}/assets").json()["assets"]
    (clip,) = [row for row in listed if row["generated_scene"]]
    assert clip.get("cutaway") is True


def test_c37_the_visual_is_named_by_the_words_and_the_prompt_stays_here(world):
    card = world.make()
    (asset,) = world.visuals()
    assert (asset.analysis["subject"], asset.user_context) == (QUOTE, QUOTE)
    assert "cinematic" not in str(asset.analysis)
    listed = world.http("GET", f"/plan-items/{world.edit.item_id}/assets")
    assert listed.status_code == 200 and QUOTE in listed.text
    for answer in (listed.text, str(card), str(world.every_cutaway()), str(world.quote("Friday"))):
        assert "cinematic" not in answer


@pytest.mark.parametrize("step", ["list", "quote", "poll", "choose", "undo"])
def test_c38_the_chat_closes_while_the_edit_is_read(world, monkeypatch, step):
    from app.models import CreationThread

    card = world.make()
    base = f"/{card['cutaway_id']}"
    if step == "poll":
        world.start_another(card)
        world.work()
    real = cutaways.load_take

    def then_closed(*args, **kwargs):
        take = real(*args, **kwargs)
        with sync_session() as db:
            db.get(CreationThread, world.edit.thread_id).status = "archived"
            db.commit()
        return take

    monkeypatch.setattr(cutaways, "load_take", then_closed)
    answer = {
        "list": lambda: world.call(method="GET"),
        "quote": lambda: world.call("/quote", {"quote": "Friday"}),
        "poll": lambda: world.call(f"{base}/poll"),
        "choose": lambda: world.call(f"{base}/takes/{card['active_take_id']}/choose"),
        "undo": lambda: world.call(f"{base}/changes/{card['undo_change_id']}/undo"),
    }[step]()
    assert answer.status_code in (200, 409), answer.text
    assert world.every_cutaway()[0]["card_id"] is None


def test_c39_dotted_and_dotless_i_are_different_letters(world, monkeypatch):
    said = [
        (2.6, 5.0, "Bu sinir beni yoruyor."),
        (6.2, 9.6, "Bu sınır çok uzakta."),
        (9.8, 13.2, "Dripling, şut, asist."),
    ]
    cutaway_chain.make_it_a_voiceover(world, monkeypatch, said)
    sentences = chain.words(said)
    assert world.quote("sınır")["start_s"] == pytest.approx(sentences[5]["start_s"])
    assert world.quote("SINIR ÇOK")["start_s"] == pytest.approx(sentences[5]["start_s"])
    assert world.quote("DRİPLİNG, ŞUT, ASİST")["start_s"] == pytest.approx(9.8)
    card = world.make("sınır çok")
    assert not card["needs_review"]
    cues = chain.cues(said)
    cues[1]["text"] = "Bu sinir çok uzakta."
    world.set_variant(caption_cues=cues)
    assert world.every_cutaway()[0]["needs_review"]


def test_c40_a_repeated_undo_leaves_her_copy_of_the_card(world):
    card = world.make()
    _second_card(world, card["card_id"])
    assert world.every_cutaway()[0]["undo_change_id"] == card["undo_change_id"]
    for _ in range(2):
        left = world.undo(card)
        assert [row["start_s"] for row in world.cards()] == [5.0]
        assert left["undo_change_id"] is None


def test_c41_undo_brings_the_earlier_take_back_on_the_same_frames(world):
    card = world.make()
    start, end = _window(card)
    trimmed = {"start_s": start + 0.3, "end_s": end, "clip_trim_start_s": 0.3}
    _change_card(world, card["card_id"], **trimmed)
    second = world.another(card["cutaway_id"])
    assert world.cards()[0]["clip_trim_start_s"] == 0.0
    back = world.undo(second)
    assert back["active_take_id"] == card["active_take_id"]
    assert {key: world.cards()[0][key] for key in trimmed} == pytest.approx(trimmed)


@pytest.mark.parametrize("by_undo", [False, True])
def test_c56_a_version_comes_back_on_the_frames_it_was_left_on(world, by_undo):
    card = world.make()
    start, end = _window(card)
    trimmed = {"start_s": start + 0.3, "end_s": end, "clip_trim_start_s": 0.3}
    _change_card(world, card["card_id"], **trimmed)
    second = world.another(card["cutaway_id"])
    assert world.cards()[0]["clip_trim_start_s"] == 0.0, "a new version starts at its beginning"
    _change_card(world, card["card_id"], start_s=start + 0.5, clip_trim_start_s=0.2)
    world.undo(second) if by_undo else world.choose(second, 0)
    assert world.cards()[0]["clip_trim_start_s"] == pytest.approx(0.3)
    world.choose(second, 1)
    shown = world.cards()[0]
    assert shown["clip_trim_start_s"] == pytest.approx(0.2)
    longest = float(world.operations()[1].duration_s)
    assert shown["clip_trim_start_s"] + shown["end_s"] - shown["start_s"] <= longest + 1e-6


def test_c42_a_card_trimmed_short_is_made_longer_before_another_take(world):
    card = world.make()
    offer = world.ok("/quote", {"cutaway_id": card["cutaway_id"]})
    _change_card(world, card["card_id"], end_s=card["start_s"] + 1.4)
    refusal = world.call("/quote", {"cutaway_id": card["cutaway_id"]}).json()["detail"]
    assert refusal["code"] == "card_too_short" and "longer" in refusal["message"]
    approval = {"digest": offer["digest"]}
    assert world.refused(f"/{card['cutaway_id']}/takes", approval) == "card_too_short"
    assert len(world.fake.submits) == 1


def test_c43_a_take_fal_never_took_does_not_hold_back_the_one_before(world):
    card = world.tap(world.quote())
    world.work()
    world.fake.submit_behaviour = "drop_response"
    world.start_another(card)
    view = world.poll(card)
    assert view["active_take_id"] == view["takes"][0]["take_id"]
    assert (view["takes"][1]["state"], view["takes"][1]["code"]) == ("failed", "clip_lost")
    assert "still" not in view["takes"][1]["message"]


def test_c44_the_end_of_the_video_is_not_called_a_card(world):
    chain.pin_cut(world.edit, [(0.0, 15.0)])
    ends = world.call("/quote", {"quote": "Monday"}).json()["detail"]
    assert ends["code"] == "video_ends" and "card" not in ends["message"]
    blocked = world.call("/quote", {"quote": "Hey everyone"}).json()["detail"]
    assert blocked["code"] == "no_room" and "card" in blocked["message"]


def _archive(world):
    from app.models import CreationThread

    with sync_session() as db:
        revision = db.get(CreationThread, world.edit.thread_id).revision
    path = f"/creation-threads/{world.edit.thread_id}/archive"
    body = {"client_event_id": "archive", "expected_revision": revision}
    assert world.http("POST", path, json=body).json()["status"] == "archived"


def _becomes_a_montage(world):
    world.set_variant(resolved_archetype="montage")


def _becomes_a_montage_with_her_voice(world):
    from tests.routes import test_scene_montage as montage

    montage._pin(world.edit)
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        plan = dict(job.assembly_plan)
        story = {**plan["guided_story_execution_plan"], "narration": {"voice": "hers"}}
        job.assembly_plan = {**plan, "guided_story_execution_plan": story}
        db.commit()


def _is_a_voiceover_with_closed_lanes(world):
    world.set_variant(resolved_archetype="narrated")


def _was_not_rendered_on_the_phone(world):
    world.set_variant(render_destination="cloud")


def _is_being_made_again(world):
    with sync_session() as db:
        job = db.get(Job, world.edit.job_id, with_for_update=True)
        job.assembly_plan = {**job.assembly_plan, "variants": []}
        db.commit()


def _has_no_video(world):
    with sync_session() as db:
        db.get(PlanItem, world.edit.item_id, with_for_update=True).current_job_id = None
        db.commit()


ARCHIVED = (
    "This project is archived, so you cannot add or change clips. "
    "Create a new project to make clips."
)
NO_CLIPS_HERE = "Clips do not work on this video. Make a new Talk to camera video to use them."
NO_VIDEO = "The video is not ready yet. Finish making it, then try again."


@pytest.mark.parametrize(
    ("happens", "code", "sentence"),
    [
        (_archive, "project_archived", ARCHIVED),
        (_becomes_a_montage, "not_editable", NO_CLIPS_HERE),
        (_becomes_a_montage_with_her_voice, "not_editable", NO_CLIPS_HERE),
        (_is_a_voiceover_with_closed_lanes, "not_editable", NO_CLIPS_HERE),
        (_was_not_rendered_on_the_phone, "not_editable", NO_CLIPS_HERE),
        (_is_being_made_again, "no_video", NO_VIDEO),
        (_has_no_video, "no_video", NO_VIDEO),
    ],
    ids=[
        "archived",
        "montage",
        "voiced montage",
        "closed voiceover",
        "cloud",
        "being made",
        "no video",
    ],
)
def test_c47_c48_c49_every_step_says_why_the_edit_takes_no_clip(world, happens, code, sentence):
    card = world.make()
    base, digest = f"/{card['cutaway_id']}", "0" * 64
    happens(world)
    for path, body in (
        ("/quote", {"quote": QUOTE}),
        ("/quote", {"cutaway_id": card["cutaway_id"]}),
        ("", {"quote": QUOTE, "digest": digest}),
        (f"{base}/takes", {"digest": digest}),
        (f"{base}/takes/{card['active_take_id']}/choose", None),
        (f"{base}/changes/{card['undo_change_id']}/undo", None),
    ):
        answer = world.call(path, body)
        assert answer.status_code == 409, (path, answer.text)
        assert answer.json()["detail"] == {"code": code, "message": sentence}, path
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize("happens", [_archive, _becomes_a_montage, _is_being_made_again])
def test_c47_c48_c49_a_take_that_is_ready_then_is_not_settled(world, happens):
    card = world.tap(world.quote())
    world.work()
    with sync_session() as db:
        before = db.get(Job, world.edit.job_id).assembly_plan
    happens(world)
    waiting = world.poll(card)
    assert (waiting["takes"][0]["state"], waiting["takes"][0]["code"]) == ("ready", None)
    if happens is _archive:
        return
    with sync_session() as db:
        db.get(Job, world.edit.job_id, with_for_update=True).assembly_plan = before
        db.commit()
    assert world.poll(card)["card_id"]


def _pin_a_rendered_voiceover(world, monkeypatch, *, scenes):
    """The words a real Voiceover render keeps, with generated scenes on or off."""
    from app.tasks import generative_build
    from tests.tasks import test_phone_subtitled_narrated_dispatch as render

    with monkeypatch.context() as patch:
        patch.setattr(settings, "generated_scenes_enabled", scenes)
        job, snapshot, _session, _bindings = render._setup_narrated(patch)
        job.user_id = world.edit.user_id
        generative_build._run_phone_narrated_job(
            str(job.id), snapshot, job.all_candidates, ownership_epoch=3
        )
        kept = job.assembly_plan["variants"][0].get("narration_words")
    cutaway_chain.make_it_a_voiceover(world, monkeypatch)
    world.set_variant(narration_words=kept)


def test_c50_a_voiceover_without_stored_words_says_so_and_a_new_one_has_them(world, monkeypatch):
    _pin_a_rendered_voiceover(world, monkeypatch, scenes=False)
    for path, body in (("/quote", {}), ("", {"digest": "0" * 64})):
        answer = world.call(path, {"quote": "Second clip", **body})
        assert answer.json()["detail"] == {
            "code": "words_unavailable",
            "message": "Kria does not have the words of this video. "
            "Make a new Voiceover video to add clips.",
        }
    _pin_a_rendered_voiceover(world, monkeypatch, scenes=True)
    assert world.quote("Second clip")["start_s"] == pytest.approx(4.0)


def test_c50_a_ready_take_is_told_the_words_are_missing(world, monkeypatch):
    cutaway_chain.make_it_a_voiceover(world, monkeypatch)
    card = world.tap(world.quote())
    world.work()
    world.set_variant(narration_words=None)
    take = world.poll(card)["takes"][0]
    assert (take["state"], take["code"]) == ("ready", "words_unavailable")
    choose = f"/{card['cutaway_id']}/takes/{take['take_id']}/choose"
    assert world.refused(choose) == "words_unavailable"


def test_c54_a_talking_edit_without_stored_words_is_offered_no_empty_promise(world):
    world.set_variant(overlay_transcript=None)
    assert world.call("/quote", {"quote": QUOTE}).json()["detail"] == {
        "code": "talking_words_unavailable",
        "message": "Kria does not have the words of this video, so clips do not work on it.",
    }


def _raw(world, path, body):
    url = f"/plan-items/{world.edit.item_id}/cutaways{path}"
    return world.http("POST", url, content=body, headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("second", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_c51_a_second_that_is_no_number_is_a_bad_request(world, second):
    place = f'"quote": "We", "said_at_s": {second}'
    for path, body in (
        ("/quote", f"{{{place}}}"),
        ("", f'{{{place}, "digest": "{"0" * 64}"}}'),
    ):
        answer = _raw(world, path, body)
        assert answer.status_code == 422, answer.text
        assert answer.json()["detail"][0]["loc"] == ["body", "said_at_s"]


@pytest.mark.parametrize("character", ["\\u0000", "\\u0007", "\\u007f", "\\ud800"])
def test_c52_a_control_character_never_reaches_the_database(world, character):
    quote, digest = f"I {character}scored 12 goals", world.quote()["digest"]
    for path, body in (
        ("/quote", f'{{"quote": "{quote}"}}'),
        ("", f'{{"quote": "{quote}", "digest": "{digest}"}}'),
    ):
        answer = _raw(world, path, body)
        assert answer.status_code == 422, answer.text
        assert answer.json()["detail"][0]["loc"] == ["body", "quote"]
    assert (world.fake.submits, world.operations()) == ([], [])


def test_c52_a_line_break_in_the_words_is_a_space(world):
    assert world.quote("I scored\n12\tgoals")["quote"] == QUOTE


@pytest.mark.parametrize("pause", ["scene", "her own clip"])
def test_c53_a_pause_in_the_way_is_not_called_only_a_card(world, pause):
    from app.pipeline.phone_scene_segments import segment_row
    from app.pipeline.phone_talking_inserts import PHONE_INSERT_CLIPS_FIELD

    chain.pin_cut(world.edit, [(0.0, chain.TAKE_S)])
    assert world.quote()["start_s"] == pytest.approx(9.8)
    if pause == "scene":
        scene = segment_row(asset_id=str(uuid.uuid4()), gcs_path="s.mp4", start_s=9.9, duration_s=3)
        world.set_variant(media_overlays=[scene])
    else:
        clip = {"media_id": "clip", "at_take_s": 9.9, "duration_s": 3.0}
        world.set_variant(**{PHONE_INSERT_CLIPS_FIELD: {"placed": [clip]}})
    assert world.call("/quote", {"quote": QUOTE}).json()["detail"] == {
        "code": "no_room",
        "message": "Another card, scene or clip is too close. "
        "Move it, take it out, or pick other words.",
    }


def test_c45_the_words_said_nearest_the_asked_second_are_used(world):
    chain.pin_cut(world.edit, [(0.0, chain.TAKE_S)])
    first = world.quote("We")
    assert first["start_s"] == pytest.approx(2.6)
    later = world.ok("/quote", {"quote": "We", "said_at_s": 12.0})
    assert later["start_s"] == later["said_at_s"] == pytest.approx(13.4)
    assert later["cutaway_id"] != first["cutaway_id"]
    without = {"quote": "We", "digest": later["digest"]}
    assert world.refused("", without) == "quote_changed"
    card = world.ok("", {**without, "said_at_s": later["said_at_s"]})
    world.work()
    assert world.poll(card)["start_s"] == pytest.approx(13.4)
    again = world.ok("/quote", {"cutaway_id": card["cutaway_id"]})
    assert again["said_at_s"] == later["said_at_s"]
    assert len(world.fake.submits) == 1


def test_c45_the_asked_second_is_on_the_recording(world):
    # "We" is said at 2.6 and 13.4 on the recording, and at 2.6 and 12.4 in the cut video.
    assert world.ok("/quote", {"quote": "We", "said_at_s": 7.8})["said_at_s"] == 2.6
    later = world.ok("/quote", {"quote": "We", "said_at_s": 8.2})
    assert (later["said_at_s"], later["start_s"]) == pytest.approx((13.4, 12.4))


async def test_c46_a_take_is_called_a_version_of_the_clip(world):
    """A creator reads "take" as filming again."""
    from fastapi import HTTPException

    import app.routes.scene_sets as routes
    from tests.kria.scene_change_chain import set_language

    card = world.make()
    for language, word in {"en": "version", "tr": "sürüm", "de": "version"}.items():
        set_language(world.edit, language)
        with pytest.raises(HTTPException) as refusal:
            await chain.call(world.edit, routes.scene_words, card["card_id"])
        sentences = [refusal.value.detail["message"]]
        with reply_language_for(language):
            for code in (
                "take_unavailable",
                "clip_failed",
                "take_removed",
                "outcome_unknown",
                "clip_lost",
            ):
                sentences.append(_message(code))
        assert all(word in sentence.lower() for sentence in sentences), sentences


def test_c28_two_approvals_that_overlap_take_turns(world, monkeypatch):
    offers = [world.quote(), world.quote("scored 12 goals across")]
    both_buying = threading.Barrier(2)
    real, answers = cutaways.submit_video_job, []

    def slow(*args, **kwargs):
        with contextlib.suppress(threading.BrokenBarrierError):
            both_buying.wait(timeout=1)
        return real(*args, **kwargs)

    def press(offer):
        try:
            with sync_session() as db:
                cutaways.approve_take(
                    db,
                    world.edit.user_id,
                    world.edit.item_id,
                    digest=offer["digest"],
                    quote=offer["quote"],
                )
            answers.append("bought")
        except cutaways.CutawayRefused as exc:
            answers.append(exc.code)

    monkeypatch.setattr(cutaways, "submit_video_job", slow)
    taps = [threading.Thread(target=press, args=(offer,)) for offer in offers]
    for tap in taps:
        tap.start()
    for tap in taps:
        tap.join()
    assert sorted(answers) == ["bought", "take_in_progress"]
    assert len(world.fake.submits) == 1


@pytest.mark.parametrize("part", ["price", "model", "prompt"])
def test_c3_an_approval_is_for_one_price_model_and_prompt(world, monkeypatch, part):
    from decimal import Decimal

    from app.services import fal_video_jobs as jobs

    offer = world.quote()
    model = cutaways.HAPPY_WAN_PRIME_T2V
    rates, versions = jobs.USD_PER_SECOND, jobs.CURRENT_PRICE_VERSION
    if part == "price":
        monkeypatch.setitem(rates, model, {"720p": Decimal("0.15")})
    elif part == "model":
        monkeypatch.setitem(rates, "another/model", rates[model])
        monkeypatch.setitem(versions, "another/model", versions[model])
        monkeypatch.setattr(cutaways, "HAPPY_WAN_PRIME_T2V", "another/model")
    else:
        monkeypatch.setattr(cutaways, "_prompt", lambda quote: f"A drawing of {quote}")
    approval = {"quote": QUOTE, "digest": offer["digest"]}
    assert world.refused("", approval) == "quote_changed"
    assert world.fake.submits == []


def test_c21_her_other_post_has_none_of_these_takes(world):
    card = world.make()
    with sync_session() as db:
        item = db.get(PlanItem, world.edit.item_id)
        skipped = {"id", "current_job_id", "created_at", "updated_at"}
        columns = {c.key: getattr(item, c.key) for c in PlanItem.__table__.columns}
        values = {key: value for key, value in columns.items() if key not in skipped}
        other = PlanItem(**{**values, "position": item.position + 1})
        db.add(other)
        db.commit()
        base = f"/plan-items/{other.id}/cutaways"
    assert world.http("GET", base).json() == {"cutaways": []}
    for path in (
        "/poll",
        f"/takes/{card['active_take_id']}/choose",
        f"/changes/{card['undo_change_id']}/undo",
    ):
        assert world.http("POST", f"{base}/{card['cutaway_id']}{path}").status_code == 404


def test_c16_only_the_newest_of_one_takes_changes_is_undone(world):
    first = world.make()
    world.another(first["cutaway_id"])
    chosen = world.choose(world.every_cutaway()[0], 0)
    assert chosen["active_take_id"] == first["active_take_id"]
    old = f"/{first['cutaway_id']}/changes/{first['undo_change_id']}/undo"
    assert world.refused(old) == "change_not_current"
    assert world.every_cutaway()[0]["undo_change_id"] == chosen["undo_change_id"]


def test_c1_a_used_approval_buys_nothing_at_another_clip(world):
    offer = world.quote()
    world.tap(offer)
    world.work()
    other = world.tap(world.quote("We won 3 games"))
    used = {"digest": offer["digest"]}
    assert world.refused(f"/{other['cutaway_id']}/takes", used) == "quote_changed"
    assert len(world.fake.submits) == 2


def _left(take: dict, trim_s: float) -> dict:
    """What the phone sends with a move (KRI-1888): the version it shows and where it starts."""
    return {"left_take_id": take["take_id"], "left_trim_s": trim_s}


def _choose_path(card: dict, number: int) -> str:
    return f"/{card['cutaway_id']}/takes/{card['takes'][number]['take_id']}/choose"


@pytest.mark.parametrize("move", ["choose", "undo"])
def test_c58_a_trim_made_on_the_phone_comes_back_with_its_version(world, move):
    """KRI-1888 case 1: the phone trimmed the version it shows and moved away without saving. The
    move carries that trim, so the version starts there when she comes back to it, also once the
    phone has forgotten it (the app was closed)."""
    card = world.make()
    second = world.another(card["cutaway_id"])
    undo = f"/{second['cutaway_id']}/changes/{second['undo_change_id']}/undo"
    world.ok(undo if move == "undo" else _choose_path(second, 0), _left(second["takes"][1], 0.4))
    assert world.cards()[0]["clip_trim_start_s"] == 0.0
    world.ok(_choose_path(second, 1), {})  # what an older app, or a phone that was closed, sends
    shown = world.cards()[0]
    assert shown["clip_trim_start_s"] == pytest.approx(0.4)
    longest = float(world.operations()[1].duration_s)
    assert shown["clip_trim_start_s"] + shown["end_s"] - shown["start_s"] <= longest + 1e-6


@pytest.mark.parametrize("move", ["choose", "another"])
def test_c58_undo_brings_a_version_back_where_the_phone_left_it(world, move):
    """KRI-1888 case 2: she trimmed a version on the phone, a move replaced it before she saved,
    the app was closed, and she taps Undo. The version comes back where the phone showed it, not
    where the draft had it."""
    card = world.make()
    first = card["takes"][0]
    if move == "another":
        world.start_another(card)
        world.work()
        world.ok(f"/{card['cutaway_id']}/poll", _left(first, 0.4))
    else:
        second = world.another(card["cutaway_id"])
        world.ok(_choose_path(second, 0), {})
        world.ok(_choose_path(second, 1), _left(first, 0.4))
    world.undo(world.every_cutaway()[0])
    assert world.cards()[0]["clip_trim_start_s"] == pytest.approx(0.4)


def test_c58_undo_keeps_an_edit_waiting_in_the_draft(world):
    """KRI-1888 case 2, the edit in the draft: Kria moved and resized the clip's card and placed
    her own copy of it, nothing saved, the app was closed. Undo of the clip keeps all of it."""
    card = world.make()
    second = world.another(card["cutaway_id"])
    _change_card(world, card["card_id"], x_frac=0.25, scale=0.5)
    _second_card(world, card["card_id"])
    world.undo(second)
    shown, copy = world.cards()
    assert shown["src_gcs_path"] != copy["src_gcs_path"], "the clip itself went back"
    assert (shown["x_frac"], shown["scale"]) == pytest.approx((0.25, 0.5))
    assert copy["start_s"] == 5.0


def test_c59_undo_keeps_the_earlier_version_inside_its_file(world):
    """The phone shows the earlier version starting so late that the card's window would run past
    its last frame: Undo shortens the window rather than show a clip past its end."""
    card = world.make()
    first = card["takes"][0]
    second = world.another(card["cutaway_id"])
    late = float(world.operations()[0].duration_s) - 0.5
    world.ok(_choose_path(second, 0), {})
    world.ok(_choose_path(second, 1), _left(first, late))
    world.undo(world.every_cutaway()[0])
    shown = world.cards()[0]
    assert shown["clip_trim_start_s"] == pytest.approx(late)
    assert shown["end_s"] - shown["start_s"] == pytest.approx(0.5, abs=0.01)


def test_c58_another_version_placed_by_itself_keeps_the_phones_trim_of_the_one_it_replaces(world):
    card = world.make()
    world.start_another(card)
    world.work()
    world.ok(f"/{card['cutaway_id']}/poll", _left(card["takes"][0], 0.4))
    assert world.cards()[0]["clip_trim_start_s"] == 0.0, "a new version starts at its beginning"
    world.choose(world.every_cutaway()[0], 0)
    assert world.cards()[0]["clip_trim_start_s"] == pytest.approx(0.4)


def test_c58_where_the_phone_shows_a_version_wins_over_the_draft(world):
    card = world.make()
    start, end = _window(card)
    _change_card(world, card["card_id"], start_s=start + 0.3, end_s=end, clip_trim_start_s=0.3)
    world.start_another(card)
    world.work()
    world.ok(f"/{card['cutaway_id']}/poll", _left(card["takes"][0], 0.0))
    world.choose(world.every_cutaway()[0], 0)
    assert world.cards()[0]["clip_trim_start_s"] == 0.0, "the trim she took off stays off"


@pytest.mark.parametrize("sent", ["a version it does not show", "past its last frame"])
def test_c59_a_trim_the_server_cannot_keep_leaves_the_drafts_own(world, sent):
    card = world.make()
    start, end = _window(card)
    _change_card(world, card["card_id"], start_s=start + 0.3, end_s=end, clip_trim_start_s=0.3)
    second = world.another(card["cutaway_id"])
    longest = float(world.operations()[1].duration_s)
    left = (
        _left(second["takes"][0], 0.1)
        if sent == "a version it does not show"
        else _left(second["takes"][1], longest)
    )
    world.ok(_choose_path(second, 0), left)
    assert world.cards()[0]["clip_trim_start_s"] == pytest.approx(0.3)
    world.choose(second, 1)
    assert world.cards()[0]["clip_trim_start_s"] == 0.0


@pytest.mark.parametrize(
    "sent",
    [
        {"left_trim_s": 0.2},
        {"left_take_id": "shown"},
        {"left_take_id": "shown", "left_trim_s": -0.1},
        {"left_take_id": "shown", "left_trim_s": float("nan")},
        {"left_take_id": "shown", "left_trim_s": 0.2, "trim_s": 0.2},
    ],
)
@pytest.mark.parametrize("route", ["choose", "undo", "poll"])
def test_c59_a_malformed_trim_is_refused_and_nothing_moves(world, sent, route):
    card = world.make()
    second = world.another(card["cutaway_id"])
    before = world.cards()
    body = {k: second["takes"][1]["take_id"] if v == "shown" else v for k, v in sent.items()}
    path = {
        "choose": _choose_path(second, 0),
        "undo": f"/{second['cutaway_id']}/changes/{second['undo_change_id']}/undo",
        "poll": f"/{second['cutaway_id']}/poll",
    }[route]
    # As sent, NaN included: the client's own encoder refuses it.
    sent_raw = json.dumps(body)
    answer = world.call(path, content=sent_raw, headers={"content-type": "application/json"})
    assert answer.status_code == 422, answer.text
    assert world.cards() == before


# ── A visual joke timed to the punchline (KRI-1826) ──────────────────────────
# Failure list: docs/pipelines/generated-scenes.md, "A joke after the punchline", rows P1 to P16.
# A joke is offered by chat (`cutaway_chain.offer_joke` stores what chat stores); the phone's card
# then sends only the words and the second.

SETUP = cutaway_chain.JOKE_SETUP
JOKE = cutaway_chain.JOKE
JOKE_WINDOW = cutaway_chain.JOKE_WINDOW


def _sentences(*, next_at: float | None = 12.0) -> list[tuple[float, float, str]]:
    """The joke take with her next words at ``next_at`` on the recording, or with none."""
    if next_at is None:
        return [*JOKE[:2], (8.0, 14.0, "Hocam dedi ki sorun beyninin içinde ot olması.")]
    return [*JOKE[:3], (next_at, next_at + 3.2, JOKE[3][2]), *JOKE[4:]]


@pytest.fixture
def joke(monkeypatch, clip):  # noqa: ANN001, ANN201
    built = cutaway_chain.start(monkeypatch, sentences=JOKE)
    yield built
    cutaway_chain.finish(built)


def _card(sent: dict) -> dict:
    """What the phone's card sends: the offer's words, its second and its own cutaway id."""
    return {k: sent[k] for k in ("quote", "said_at_s", "cutaway_id")}


def _joke_offer(world, **offer) -> dict:  # noqa: ANN001, ANN003
    return world.ok("/quote", _card(cutaway_chain.offer_joke(world, **offer)))


def _tap(world, offer: dict) -> dict:  # noqa: ANN001
    return world.ok("", {**_card(offer), "digest": offer["digest"]})


def _make_joke(world) -> dict:  # noqa: ANN001
    card = _tap(world, _joke_offer(world))
    world.work()
    return world.poll(card)


def test_p1_p8_p9_the_joke_starts_after_the_setup_and_leaves_the_smile(joke):
    offer = _joke_offer(joke)
    assert (offer["start_s"], offer["length_s"]) == pytest.approx((8.6, 2.0))
    card = _make_joke(joke)
    assert _window(card) == pytest.approx(JOKE_WINDOW)
    assert not card["needs_review"]
    (request,) = joke.fake.submits
    assert request["payload"]["duration"] == 2
    assert request["payload"]["prompt"] == cutaway_chain.JOKE_PROMPT
    facts = joke.operations()[0].request_metadata["cutaway"]
    assert (facts["mode"], facts["prompt_version"]) == ("punchline", "cutaway-writer.v2")
    saved = chain.save_plays(joke.edit)
    assert list(JOKE_WINDOW) in saved["windows"]


def test_p7_a_joke_and_a_cover_on_the_same_words_are_two_clips(joke):
    cover = joke.quote(SETUP)
    punch = _joke_offer(joke)
    assert cover["cutaway_id"] != punch["cutaway_id"]
    assert cover["start_s"] < punch["start_s"]


COVER_PROMPT = "A ball rolls slowly over wet grass at dusk, vertical framing, no text."


def test_p7_each_card_buys_its_own_clip_whichever_chat_offered_last(joke):
    cover_sent = cutaway_chain.offer_joke(joke, mode="cover", prompt=COVER_PROMPT)
    cover = joke.ok("/quote", _card(cover_sent))
    joke_sent = cutaway_chain.offer_joke(joke)  # she then asks for a joke on the same words
    assert joke.ok("/quote", _card(cover_sent)) == cover
    card = _tap(joke, cover)
    assert card["cutaway_id"] == cover_sent["cutaway_id"]
    assert [r["payload"]["prompt"] for r in joke.fake.submits] == [COVER_PROMPT]
    punch = _tap(joke, joke.ok("/quote", _card(joke_sent)))
    assert punch["cutaway_id"] == joke_sent["cutaway_id"] != cover_sent["cutaway_id"]
    assert joke.fake.submits[-1]["payload"]["prompt"] == cutaway_chain.JOKE_PROMPT
    modes = [op.request_metadata["cutaway"].get("mode", "cover") for op in joke.operations()]
    assert modes == ["cover", "punchline"]


def test_p7_words_alone_never_buy_a_joke(joke):
    sent = cutaway_chain.offer_joke(joke)
    offer = joke.ok("/quote", {"quote": sent["quote"], "said_at_s": sent["said_at_s"]})
    assert offer["cutaway_id"] != sent["cutaway_id"]
    assert offer["start_s"] < JOKE_WINDOW[0]  # a clip over the words, not the joke after them


def test_p7_a_card_id_that_is_not_these_words_is_refused(joke):
    sent = cutaway_chain.offer_joke(joke)
    assert joke.refused("/quote", {**_card(sent), "cutaway_id": str(uuid.uuid4())}) == (
        "quote_changed"
    )
    assert joke.fake.submits == []


@pytest.mark.parametrize("next_at", [10.6, 9.7])
def test_p2_a_short_gap_keeps_the_speaker(monkeypatch, clip, next_at):
    world = cutaway_chain.start(monkeypatch, sentences=_sentences(next_at=next_at))
    try:
        with pytest.raises(cutaways.CutawayRefused) as refused:
            cutaway_chain.offer_joke(world)
        assert refused.value.code == "punchline_too_short"
        with reply_language_for("tr"):
            assert "duraklama" in _message("punchline_too_short")
        assert (world.fake.submits, world.drafts()) == ([], 0)
    finally:
        cutaway_chain.finish(world)


def test_p6_with_no_word_after_the_setup_the_joke_still_ends_after_two_seconds(monkeypatch, clip):
    world = cutaway_chain.start(monkeypatch, sentences=_sentences(next_at=None))
    try:
        offer = _joke_offer(world)
        assert (offer["start_s"], offer["length_s"]) == pytest.approx((13.0, 2.0))
    finally:
        cutaway_chain.finish(world)


def test_p3_a_setup_the_cut_removed_is_refused_and_a_ready_take_waits(joke):
    offer = _joke_offer(joke)
    card = _tap(joke, offer)
    chain.pin_cut(joke.edit, [(0.0, 6.1), (7.1, 7.8), (9.7, chain.TAKE_S)], JOKE)
    sent = {"quote": offer["quote"], "said_at_s": offer["said_at_s"]}
    assert joke.refused("/quote", sent) == "quote_not_found"
    joke.work()
    card = joke.poll(card)
    take = card["takes"][0]
    assert (take["state"], take["code"], card["card_id"]) == ("ready", "quote_not_found", None)
    assert len(joke.fake.submits) == 1


def test_p4_a_revised_transcript_flags_the_joke_and_moves_nothing(joke):
    _make_joke(joke)
    cards = joke.cards()
    # The revised words put the setup's end 1.4 s later, past where the joke starts.
    moved = [
        *JOKE[:2],
        (6.2, 8.2, "Hocam dedi ki."),
        (8.4, 11.0, "Sorun beyninin içinde ot olması."),
        *JOKE[3:],
    ]
    chain.pin_cut(joke.edit, cutaway_chain.KEEP, moved)
    card = joke.every_cutaway()[0]
    assert card["needs_review"] and card["active_take_id"]
    assert joke.cards() == cards
    assert len(joke.fake.submits) == 1


def test_p4_a_joke_the_creator_dragged_before_the_setup_needs_review(joke):
    card = _make_joke(joke)
    index = joke.card_index(card["card_id"])
    joke.edit_draft(
        {"op": "patch_overlay", "overlay_index": index, "patch": {"start_s": 7.6, "end_s": 9.6}}
    )
    assert joke.every_cutaway()[0]["needs_review"]


def test_p16_a_cut_that_brings_her_next_word_under_the_joke_needs_review(joke):
    _make_joke(joke)
    # The cut takes 1.3 s of the smile out: she speaks again at 9.7 s, under the joke to 10.6 s.
    chain.pin_cut(joke.edit, [(0.0, 6.1), (7.1, 9.9), (11.2, chain.TAKE_S)], JOKE)
    card = joke.every_cutaway()[0]
    assert card["needs_review"] and card["active_take_id"]
    assert len(joke.fake.submits) == 1


def test_p10_another_version_of_a_joke_keeps_the_window_and_the_prompt(joke):
    card = _make_joke(joke)
    with sync_session() as db:
        from app.models import CreationThread

        thread = db.get(CreationThread, joke.edit.thread_id)
        thread.state = {}  # the offer was trimmed away
        db.commit()
    offer = joke.ok("/quote", {"cutaway_id": card["cutaway_id"]})
    assert (offer["start_s"], offer["length_s"]) == pytest.approx((8.6, 2.0))
    second = joke.another(card["cutaway_id"])
    assert _window(second) == pytest.approx(JOKE_WINDOW)
    assert [r["payload"]["prompt"] for r in joke.fake.submits] == [cutaway_chain.JOKE_PROMPT] * 2
    facts = [op.request_metadata["cutaway"] for op in joke.operations()]
    assert [(f["mode"], f["prompt_version"]) for f in facts] == [
        ("punchline", "cutaway-writer.v2")
    ] * 2


def test_p15_a_joke_chat_never_wrote_buys_nothing(joke):
    offer = _joke_offer(joke, prompt="")
    assert offer["start_s"] == pytest.approx(8.6)
    body = {"quote": offer["quote"], "said_at_s": offer["said_at_s"], "digest": offer["digest"]}
    assert joke.refused("", body) == "joke_not_written"
    assert joke.fake.submits == [] and joke.operations() == []


def test_p12_the_caption_and_a_cue_sound_change_without_a_new_take(joke):
    card = _make_joke(joke)
    shown = [c["src_gcs_path"] for c in joke.cards()]
    cues = chain.cues(chain.cut_clock(JOKE))
    at = next(i for i, cue in enumerate(cues) if SETUP in cue["text"])
    joke.set_variant(
        caption_cues=[
            {**c, "text": "Hocam dedi ki sorun beyninin içinde ot olması!"} if i == at else c
            for i, c in enumerate(cues)
        ]
    )
    joke.edit_draft({"op": "add_sfx", "effect_id": "sfx_pop", "at_s": JOKE_WINDOW[0], "gain": 1.0})
    joke.edit_draft({"op": "patch_sfx", "sfx_index": 0, "gain": 0.0})
    after = joke.every_cutaway()[0]
    assert [c["src_gcs_path"] for c in joke.cards()] == shown
    assert (after["active_take_id"], after["needs_review"]) == (card["active_take_id"], False)
    second = joke.another(card["cutaway_id"])
    assert second["active_take_id"] != card["active_take_id"]
    (cue,) = joke.draft_payload()["sound_effects"]
    assert (cue["at_s"], cue["gain"]) == (JOKE_WINDOW[0], 0.0)
    assert len(joke.fake.submits) == 2


def test_p11_the_joke_follows_a_pause_cut_onto_the_video_clock(joke):
    offer = _joke_offer(joke)
    assert offer["said_at_s"] == pytest.approx(7.9, abs=0.01)  # on the recording, before the cut
    assert offer["start_s"] == pytest.approx(8.6)  # on the cut video


def _drag(world, card: dict, start_s: float, end_s: float) -> None:  # noqa: ANN001
    index = world.card_index(card["card_id"])
    world.edit_draft(
        {
            "op": "patch_overlay",
            "overlay_index": index,
            "patch": {"start_s": start_s, "end_s": end_s},
        }
    )


def _long_smile() -> list[tuple[float, float, str]]:
    """The joke take with her next words 4.4 s after the setup: a long smile."""
    return [*JOKE[:3], (14.0, 17.2, JOKE[3][2]), (17.4, 18.8, JOKE[4][2]), (19.0, 21.0, JOKE[5][2])]


def test_p17_a_cut_before_the_setup_flags_the_joke_it_leaves_behind(monkeypatch, clip):
    sentences = _long_smile()
    world = cutaway_chain.start(monkeypatch, sentences=sentences)
    try:
        card = _make_joke(world)
        assert (_window(card), card["needs_review"]) == (pytest.approx(JOKE_WINDOW), False)
        # 2 s out before the setup: the setup now ends at 6.6 s and the card still starts at 8.6 s.
        chain.pin_cut(world.edit, [(0.0, 4.0), (6.0, 6.1), (7.1, chain.TAKE_S)], sentences)
        after = world.every_cutaway()[0]
        assert _window(after) == pytest.approx(JOKE_WINDOW)
        assert after["needs_review"] and after["active_take_id"]
        assert len(world.fake.submits) == 1
    finally:
        cutaway_chain.finish(world)


@pytest.mark.parametrize(
    ("window", "flagged"),
    [
        ((8.8, 10.8), False),  # a little later: the joke still lands on the punchline
        ((9.0, 11.0), True),  # later than that, it no longer does
        ((8.55, 10.55), True),  # a hair before the setup's last word ends
    ],
)
def test_p18_where_the_creator_drags_the_joke_decides_its_review(joke, window, flagged):
    card = _make_joke(joke)
    _drag(joke, card, *window)
    after = joke.every_cutaway()[0]
    assert (_window(after), after["needs_review"]) == (pytest.approx(window), flagged)


def test_p19_another_version_of_a_joke_out_of_place_buys_nothing(joke):
    card = _make_joke(joke)
    quoted = joke.ok("/quote", {"cutaway_id": card["cutaway_id"]})  # before she drags it
    _drag(joke, card, 7.6, 9.6)
    assert joke.every_cutaway()[0]["needs_review"]
    assert joke.refused("/quote", {"cutaway_id": card["cutaway_id"]}) == "joke_out_of_place"
    sent = {"digest": quoted["digest"]}
    assert joke.refused(f"/{card['cutaway_id']}/takes", sent) == "joke_out_of_place"
    with reply_language_for("tr"):
        assert "sohbet" in _message("joke_out_of_place").casefold()
    after = joke.every_cutaway()[0]
    assert (_window(after), after["needs_review"]) == ((7.6, 9.6), True)
    assert len(joke.fake.submits) == 1


def test_p19_a_version_chosen_or_finished_after_the_drag_keeps_the_review(joke):
    card = _make_joke(joke)
    second = joke.another(card["cutaway_id"])
    joke.start_another(second)  # a third version is being made
    _drag(joke, second, 7.6, 9.6)
    joke.work()
    assert joke.poll(second)["needs_review"]  # the third version took the card
    chosen = joke.choose(joke.every_cutaway()[0], 0)
    assert chosen["active_take_id"] == card["active_take_id"]
    assert chosen["needs_review"]
    assert len(joke.fake.submits) == 3


def test_p20_a_joke_card_whose_offer_was_trimmed_buys_nothing(joke):
    sent = cutaway_chain.offer_joke(joke)
    with sync_session() as db:
        from app.models import CreationThread

        thread = db.get(CreationThread, joke.edit.thread_id)
        thread.state = {}  # 20 newer offers on other words trimmed it away
        db.commit()
    offer = joke.ok("/quote", _card(sent))
    assert (offer["cutaway_id"], offer["start_s"]) == (sent["cutaway_id"], pytest.approx(8.6))
    assert joke.refused("", {**_card(offer), "digest": offer["digest"]}) == "joke_not_written"
    assert joke.fake.submits == [] and joke.operations() == []


def test_p21_a_word_timed_over_the_setups_end_leaves_no_room_for_the_joke(monkeypatch, clip):
    # Her next word starts 20 ms before the setup's last word ends (an overlapping transcript),
    # and a long pause follows it.
    sentences = [*JOKE[:3], (9.58, 9.9, "Ama."), *JOKE[3:]]
    world = cutaway_chain.start(monkeypatch, sentences=sentences)
    try:
        with pytest.raises(cutaways.CutawayRefused) as refused:
            cutaway_chain.offer_joke(world)
        assert refused.value.code == "punchline_too_short"
        assert (world.fake.submits, world.drafts()) == ([], 0)
    finally:
        cutaway_chain.finish(world)


def test_p22_a_build_that_cannot_name_its_card_is_asked_to_update(joke):
    from app.services.client_protocol import CUTAWAY_CARD_ID_PROTOCOL

    sent = cutaway_chain.offer_joke(joke)
    joke.protocol = CUTAWAY_CARD_ID_PROTOCOL - 1
    assert joke.call("/quote", _card(sent)).status_code == 426
    assert joke.fake.submits == []
