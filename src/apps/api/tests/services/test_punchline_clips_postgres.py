"""Joke clips timed to the punchline, through the real routes, draft and Save (KRI-1826).

J1  idea, approval, quote, clip: two seconds that end at the reaction, group and media id kept.
J2  nothing is quoted before approval; an edit goes back to approval and an old price is refused.
    A no and a purchase take turns, the answer names the clip that is there, and the limit on ideas
    keeps the bought ones.
J3  the approved prompt is the one bought, for another version too; a named person is refused.
J4  a move, a trim, a Range cut, a rebuilt cut and parts in another order keep the clip between its
    words and the reaction.
J5  revised words, a short interval and a rejected idea give the speaker back, voice untouched.
J6  a caption edit and a muted cue leave the clip and its media id as they are, over a reopen.
J7  removing the clip removes its cue, also after a phone dropped the group of both; removing the
    cue leaves the clip. Her own sound stays, and a group that is no joke is not saved.
J8  the creator's own reaction moves the clip and is held to its bounds.
J9  a phone that posts an old card after a rejection does not bring the joke back.
J10 other accounts, old builds and a closed effect 10 get nothing; Voiceover and an archived
    project say why.
J11 a plain clip has no joke fields and its card has no group; with the switch off a Save and its
    answers are byte for byte what they are without the joke rules.
J12 no answer returns the prompt: not the ideas, the clips, the project or the project list.
J13 a chat turn that holds the draft refuses a no and a cue, and nothing changes.
J14 an app that knows clips but not jokes reads and polls one like any clip.
J15 a second card with the joke's clip that she placed herself stays while the joke is approved.
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, wait

import pytest

from app.agents.punchline_idea import PunchlineIdeaOutput, joke_prompt
from app.config import settings
from app.database import engine, sync_session
from app.kria import cutaway_chat
from app.models import CreationThread, Job, User
from app.services import cutaway_ideas, cutaways, phone_talking_range, punchline
from tests.fixtures.fake_fal import fake_clip
from tests.kria import cutaway_chain
from tests.kria import scene_set_chain as chain
from tests.kria.cutaway_chain import TURKISH, TURKISH_QUOTE
from tests.services.scene_harness import require_test_database

require_test_database()

# Part of every word is still heard, but the phrase is over in 0.9 s.
SHORT = [(0.0, 6.1), (7.1, 9.9), (11.1, 11.3), (12.4, chain.TAKE_S)]
GRASS = PunchlineIdeaOutput(
    object="üzeri çimle kaplı minik bir beyin heykeli",
    action="çimler hızla uzayıp gürleşiyor",
    object_en="a little brain sculpture covered in grass",
    action_en="fresh grass blades sprout upwards",
)


@pytest.fixture(scope="module")
def clip() -> bytes:
    return fake_clip(duration_s=2)


@pytest.fixture
def world(monkeypatch, clip):  # noqa: ANN001, ANN201
    built = cutaway_chain.start_joke(monkeypatch, clip, GRASS)
    yield built
    cutaway_chain.finish(built)


def _window(card: dict) -> tuple[float, float]:
    return card["start_s"], card["end_s"]


def _open(world) -> dict:  # noqa: ANN001
    """The sentence's room: the quoted words as the cut video says them."""
    idea = world.ok("/ideas", {"quote": TURKISH_QUOTE})
    return idea


def test_j1_a_joke_ends_as_the_speaker_reacts(world):
    idea = _open(world)
    assert (idea["object"], idea["status"], idea["by"]) == (GRASS.object, "proposed", "kria")
    assert idea["basis"] == "words"
    card = world.make_joke()
    assert card["end_s"] == pytest.approx(idea["reaction_at_s"])
    assert card["end_s"] - card["start_s"] == pytest.approx(2.0)
    assert card["start_s"] >= idea["starts_at_s"]
    joke = card["punchline"]
    assert (joke["shows"], joke["reason"], card["pending"]) == ("clip", None, False)
    (request,) = world.fake.submits
    assert request["payload"]["prompt"] == joke_prompt(GRASS.object_en, GRASS.action_en)
    assert request["payload"]["duration"] == 2
    recipe, rows = world.save()
    assert [card["start_s"], card["end_s"]] in world.full_screen(recipe)
    (row,) = [r for r in rows["media_overlays"] if r["id"] == card["card_id"]]
    assert row["effect_group_id"] == punchline.group_of(card["cutaway_id"])


def test_j2_the_approval_comes_first_and_binds_the_price(world):
    idea = _open(world)
    path = f"/ideas/{idea['idea_id']}"
    assert world.refused("/quote", {"idea_id": idea["idea_id"]}) == "idea_not_approved"
    world.ok(f"{path}/approve")
    offer = world.ok("/quote", {"idea_id": idea["idea_id"]})
    again = world.ok(path, {"action": "bir top gibi zıplıyor"}, "PATCH")
    assert (again["status"], again["by"]) == ("proposed", "creator")
    make = {"idea_id": idea["idea_id"], "digest": offer["digest"]}
    assert world.refused("", make) == "idea_not_approved"
    world.ok(f"{path}/approve")
    assert world.refused("", make) == "quote_changed"
    assert world.fake.submits == []
    fresh = world.ok("/quote", {"idea_id": idea["idea_id"]})
    world.ok("", {**make, "digest": fresh["digest"]})
    world.ok("", {**make, "digest": fresh["digest"]})
    (request,) = world.fake.submits
    assert request["payload"]["prompt"] == joke_prompt(GRASS.object, "bir top gibi zıplıyor")


def test_j2_the_same_words_keep_their_open_idea(world, monkeypatch):
    idea = _open(world)
    assert _open(world) == idea and world.ideas_written == 1
    other = world.ok("/ideas", {"quote": TURKISH_QUOTE, "another": True})
    assert other["idea_id"] != idea["idea_id"] and world.ideas_written == 2
    own = {"quote": TURKISH_QUOTE, "object": "minik bir kale", "action": "ağları titriyor"}
    assert world.ok("/ideas", own)["by"] == "creator" and world.ideas_written == 2
    assert len(world.ok("/ideas", method="GET")["ideas"]) == 3
    monkeypatch.setattr("app.services.cutaway_ideas.write_idea", lambda **_: None)
    asked = {"quote": TURKISH_QUOTE, "another": True}
    assert world.refused("/ideas", asked) == "idea_unavailable"


def test_j2_the_answer_names_the_clip_that_is_there(world):
    offer = world.approved_offer()
    card = world.ok("", {"idea_id": world.idea_id, "digest": offer["digest"]})
    path = f"/ideas/{world.idea_id}"

    def told(answer: dict) -> tuple[str, str]:
        return answer["punchline"]["object"], answer["punchline"]["action"]

    paid = (GRASS.object, GRASS.action)
    world.ok(path, {"object": "minik bir kale", "action": "ağları titriyor"}, "PATCH")
    assert told(world.every_cutaway()[0]) == paid  # still being made
    world.work()
    card = world.poll(card)
    assert card["card_id"] and told(card) == paid
    world.ok(f"{path}/approve")
    second = world.start_another(card)
    assert second["card_id"] and told(second) == paid
    world.work()
    second = world.poll(card)
    assert told(second) == ("minik bir kale", "ağları titriyor")
    assert told(world.choose(second, 0)) == paid


def test_j2_a_no_and_a_purchase_take_turns(world, monkeypatch):
    """The no is on its way to the project when Make clip arrives: it waits and is refused."""
    offer = world.approved_offer()
    idea_id = uuid.UUID(world.idea_id)
    owner = (world.edit.user_id, world.edit.item_id)
    held, go = threading.Event(), threading.Event()
    keep = cutaway_ideas._keep

    def slow(*args) -> None:  # noqa: ANN002
        held.set()
        go.wait(10)
        keep(*args)

    def say_no() -> None:
        with sync_session() as db:
            cutaway_ideas.change_idea(db, *owner, idea_id, status="rejected")

    def buy() -> str:
        with sync_session() as db:
            try:
                cutaways.approve_take(db, *owner, digest=offer["digest"], idea_id=idea_id)
            except cutaways.CutawayRefused as exc:
                return exc.code
            return "bought"

    monkeypatch.setattr(cutaway_ideas, "_keep", slow)
    with ThreadPoolExecutor(2) as pool:
        no = pool.submit(say_no)
        assert held.wait(10)
        bought = pool.submit(buy)
        wait([bought], timeout=1.5)
        go.set()
        no.result(15)
        assert bought.result(15) == "idea_rejected"
    assert world.operations() == [] and world.fake.submits == []


def test_j2_a_bought_idea_is_never_dropped_for_a_new_one(world, monkeypatch):
    monkeypatch.setattr(cutaway_ideas, "MAX_IDEAS", 2)
    bought = world.make_joke()["punchline"]["idea_id"]
    body = {"quote": TURKISH_QUOTE, "action": "ağları titriyor"}
    for thing in ("minik bir kale", "minik bir top"):
        newest = world.ok("/ideas", {**body, "object": thing})["idea_id"]
    ideas = [i["idea_id"] for i in world.ok("/ideas", method="GET")["ideas"]]
    assert ideas == [bought, newest]


def test_j3_the_prompt_is_not_rewritten_and_names_no_one(world):
    card = world.make_joke()
    second = world.another(card["cutaway_id"])
    assert _window(second) == pytest.approx(_window(card))
    prompts = {r["payload"]["prompt"] for r in world.fake.submits}
    assert len(world.fake.submits) == 2 and len(prompts) == 1
    for thing in ("Messi", "Lionel Messi heykeli", "Nike ayakkabı"):
        body = {"quote": TURKISH_QUOTE, "object": thing, "action": "zıplıyor"}
        assert world.refused("/ideas", body) == "idea_not_allowed"
        path = f"/ideas/{card['punchline']['idea_id']}"
        assert world.refused(path, {"object": thing}, "PATCH") == "idea_not_allowed"


@pytest.mark.parametrize(
    ("moved", "shift"), [((-1.5, -1.5), "start"), ((1.0, 1.0), "end"), ((0.4, -0.5), None)]
)
def test_j4_a_save_puts_a_moved_joke_back_and_keeps_her_trim(world, moved, shift):
    card = world.make_joke()
    joke = card["punchline"]
    rows = world.posted()
    for row in rows["media_overlays"]:
        if row["id"] == card["card_id"]:
            row["start_s"] += moved[0]
            row["end_s"] += moved[1]
            wanted = (row["start_s"], row["end_s"])
    recipe, _ = world.save(**rows)
    (played,) = [
        w
        for w in world.full_screen(recipe)
        if w[0] > joke["earliest_start_s"] - 0.01 and w[1] < joke["reaction_at_s"] + 0.01
    ]
    if shift == "start":
        assert played[0] == pytest.approx(joke["earliest_start_s"])
    elif shift == "end":
        assert played[1] == pytest.approx(joke["reaction_at_s"])
    else:
        assert played == pytest.approx(wanted, abs=1e-3)


def test_j4_a_rebuilt_cut_moves_the_joke_on_the_draft_and_at_the_save(world):
    card = world.make_joke()
    rows = world.posted()
    world.cut([(0.0, 2.5), (5.9, 6.1), (7.1, chain.TAKE_S)])
    seen = world.every_cutaway()[0]
    assert seen["pending"]
    recipe, _ = world.save(**rows)
    after = world.poll(card)
    assert after["end_s"] == pytest.approx(after["punchline"]["reaction_at_s"])
    assert after["end_s"] == pytest.approx(card["end_s"] - 3.4)
    assert [after["start_s"], after["end_s"]] in world.full_screen(recipe)
    assert not after["pending"] and world.poll(card) == after


@pytest.mark.parametrize("arranged", [False, True])
@pytest.mark.parametrize("cut", ["before", "reaction", "words"])
def test_j4_her_own_cut_moves_the_joke_with_the_words(world, monkeypatch, arranged, cut):
    """``arranged``: the open timeline, whose Save compiles apart from the Range sheet's."""
    monkeypatch.setattr(settings, "phone_talking_range_edits_enabled", True)
    card = world.add_cue(world.make_joke())
    world.save()
    slots = world.slots(arranged=arranged)
    ranges = []
    commit = phone_talking_range.prepare_phone_talking_range_commit
    monkeypatch.setattr(
        phone_talking_range,
        "prepare_phone_talking_range_commit",
        lambda *a, **k: ranges.append(1) or commit(*a, **k),
    )
    if cut == "before":
        slots[0]["in_s"], slots[0]["duration_s"] = 2.0, slots[0]["duration_s"] - 2.0
        end = card["end_s"] - 2.0
    elif cut == "reaction":  # the last word ends half a second early
        slots[1]["duration_s"] = 12.7 - slots[1]["in_s"]
        end = card["end_s"] - 0.5
    else:
        slots[1]["duration_s"] = 11.0 - slots[1]["in_s"]
        end = None
    # An arranged Save sends the cards the phone holds, still where they were before the cut.
    sent = {"editor_state_version": 2, **world.posted()} if arranged else {}
    recipe, rows = world.save(timeline_slots=slots, **sent)
    assert bool(ranges) is not arranged
    mine = [r for r in rows["media_overlays"] if r["id"] == card["card_id"]]
    if end is None:
        assert not mine and not world.joke_media(recipe) and not rows["sound_effects"]
        return
    (row,) = mine
    assert row["end_s"] == pytest.approx(end, abs=0.04)
    assert row["start_s"] >= end - 3.41
    (cue,) = rows["sound_effects"]
    assert row["start_s"] - 0.04 <= cue["at_s"] <= row["end_s"]
    ((_, start, length),) = world.joke_media(recipe)
    assert (start, start + length) == pytest.approx((row["start_s"], row["end_s"]), abs=0.04)


@pytest.mark.parametrize("quote", ["üst üste 3 maç kazandık", TURKISH_QUOTE])
def test_j4_a_joke_follows_its_words_into_another_order(world, monkeypatch, quote):
    monkeypatch.setattr(settings, "phone_talking_range_edits_enabled", True)
    card = world.add_cue(world.make_joke(quote))
    world.save()
    slots = world.slots(arranged=True)[::-1]
    sent = world.posted()  # without her photos, one of which would now be in the way
    sent["media_overlays"] = [r for r in sent["media_overlays"] if r["id"] == card["card_id"]]
    recipe, rows = world.save(timeline_slots=slots, editor_state_version=2, **sent)
    (row,) = rows["media_overlays"]
    (cue,) = rows["sound_effects"]
    assert row["start_s"] - 0.04 <= cue["at_s"] <= row["end_s"]
    (parts,) = [t.clips for t in recipe.tracks if t.id == "authored"]
    heard = [
        w["text"]
        for w in chain.transcript(TURKISH)
        for c in parts
        if c.source_start + max(0.0, row["start_s"] - c.timeline_start) < w["end_s"] - 0.05
        and c.source_start + min(c.source_duration, row["end_s"] - c.timeline_start)
        > w["start_s"] + 0.05
    ]
    assert heard and " ".join(heard).strip(".") in quote
    after = world.poll(card)
    assert not after["pending"] and _window(after) == (row["start_s"], row["end_s"])


def test_j4_a_joke_whose_new_place_is_taken_gives_the_speaker_back(world, monkeypatch):
    monkeypatch.setattr(settings, "phone_talking_range_edits_enabled", True)
    card = world.add_cue(world.make_joke("üst üste 3 maç kazandık"))
    world.save()
    slots, sent = world.slots(arranged=True)[::-1], world.posted()
    _, rows = world.save(timeline_slots=slots, editor_state_version=2, **sent)
    photos = [r["id"] for r in sent["media_overlays"] if r["id"] != card["card_id"]]
    assert photos and [r["id"] for r in rows["media_overlays"]] == photos
    after = world.poll(card)["punchline"]
    assert not rows["sound_effects"] and after["shows"] == "speaker"
    assert after["reason"] == "place_taken"
    assert world.poll(card)["takes"][0]["can_choose"]


@pytest.mark.parametrize("saved", [True, False])
def test_j4_a_cue_left_behind_by_a_dragged_card_comes_back_into_the_clip(world, saved):
    card = world.add_cue(world.make_joke())
    rows = world.posted()
    (row,) = [r for r in rows["media_overlays"] if r["id"] == card["card_id"]]
    row["start_s"], row["end_s"] = row["start_s"] - 0.1, row["end_s"] - 0.6
    rows["sound_effects"][0]["at_s"] = row["end_s"] + 0.2
    if saved:
        _, rows = world.save(**rows)
    else:  # moved on the draft, which the next read puts right
        world.put_back({**world.draft_payload(), **rows})
        assert world.every_cutaway()[0]["pending"]
        assert not world.poll(card)["pending"]
        rows = world.posted()
    (mine,) = [r for r in rows["media_overlays"] if r["id"] == card["card_id"]]
    (cue,) = rows["sound_effects"]
    assert cue["at_s"] == pytest.approx(mine["start_s"])


def test_j15_a_copy_she_placed_herself_is_hers(world):
    """It stays where she put it over two Saves, the answer is about the joke's own card, and a no
    takes both (J9)."""
    card = world.make_joke()
    rows = world.posted()
    (mine,) = [r for r in rows["media_overlays"] if r["id"] == card["card_id"]]
    second = {**mine, "id": "her-copy", "start_s": 4.0, "end_s": 5.5}
    second.pop("effect_group_id")
    rows["media_overlays"].insert(0, second)
    for _ in range(2):
        _, saved = world.save(**rows)
        windows = {r["id"]: _window(r) for r in saved["media_overlays"]}
        assert windows["her-copy"] == (4.0, 5.5)
        assert windows[card["card_id"]] == pytest.approx(_window(card))
        rows = world.posted()
    seen = world.poll(card)
    assert (seen["card_id"], seen["pending"]) == (card["card_id"], False)
    # Without the joke's own card the copy is not taken for it.
    _, saved = world.save(
        media_overlays=[r for r in rows["media_overlays"] if r["id"] != card["card_id"]],
        sound_effects=[],
    )
    assert {r["id"]: _window(r) for r in saved["media_overlays"]}["her-copy"] == (4.0, 5.5)
    seen = world.poll(card)
    assert (seen["card_id"], seen["pending"], seen["punchline"]["shows"]) == (
        None,
        False,
        "speaker",
    )
    world.ok(f"/ideas/{card['punchline']['idea_id']}/reject")
    _, saved = world.save(**rows)
    assert not {"her-copy", card["card_id"]} & {r["id"] for r in saved["media_overlays"]}


@pytest.mark.parametrize("arranged", [False, True])
def test_j11_an_edit_without_a_joke_saves_and_reads_byte_for_byte_the_same(
    world, monkeypatch, arranged
):
    """The clip switch is off, as in production: what the joke rules do to a Save is nothing."""
    monkeypatch.setattr(settings, "generated_cutaways_enabled", False)
    monkeypatch.setattr(settings, "phone_talking_range_edits_enabled", True)
    rows = world.posted()
    photo = rows["media_overlays"][0]
    rows["media_overlays"][0] = {**photo, "effect_group_id": "fx-1"}
    if arranged:
        rows |= {"timeline_slots": world.slots(arranged=True), "editor_state_version": 2}
    with sync_session() as db:
        before = db.get(Job, world.edit.job_id).assembly_plan
    made = []
    for rules in (True, False):
        if not rules:
            monkeypatch.setattr(punchline, "settle_lanes", lambda lanes, **_: lanes)
            monkeypatch.setattr(
                punchline, "settle_rows", lambda cards, sounds, **_: (cards, sounds, False)
            )
        with sync_session() as db:
            db.get(Job, world.edit.job_id).assembly_plan = before
            db.commit()
        recipe, saved = world.save(**copy.deepcopy(rows))
        for new_each_time in ("editor_render_attempt", "render_generation_id", "render_started_at"):
            saved.pop(new_each_time)
        made.append((recipe.model_dump_json(), json.dumps(saved, sort_keys=True, default=str)))
    assert made[0] == made[1]
    assert world.refused("", method="GET") == "unavailable"


def _voice(recipe):  # noqa: ANN001, ANN202
    main = [t for t in recipe.tracks if t.id == "subtitled"]
    return [(c.source_start, c.source_duration, c.volume) for c in main[0].clips]


@pytest.mark.parametrize("fall", ["words", "short", "rejected"])
def test_j5_the_speaker_comes_back(world, fall):
    card = world.make_joke()
    world.add_cue(card)
    rows = world.posted()
    if fall == "words":
        said = [
            {**w, "text": "maç"} if w["text"] == "gol" else w for w in chain.transcript(TURKISH)
        ]
        world.set_variant(overlay_transcript=said)
    elif fall == "short":
        world.cut(SHORT)
    else:
        world.ok(f"/ideas/{card['punchline']['idea_id']}/reject")
    before = _voice(world.pinned())
    recipe, saved = world.save(**rows)
    assert card["card_id"] not in [r["id"] for r in saved["media_overlays"]]
    assert not saved["sound_effects"]
    assert _voice(recipe) == before
    after = world.poll(card)
    reasons = {"words": "words_changed", "short": "too_short", "rejected": "idea_rejected"}
    assert (after["card_id"], after["pending"]) == (None, False)
    assert (after["punchline"]["shows"], after["punchline"]["reason"]) == ("speaker", reasons[fall])
    assert after["takes"][0]["can_choose"] and len(world.fake.submits) == 1


def test_j5_an_approved_idea_brings_the_paid_clip_back(world):
    card = world.make_joke()
    path = f"/ideas/{card['punchline']['idea_id']}"
    world.ok(f"{path}/reject")
    take = f"/{card['cutaway_id']}/takes/{card['takes'][0]['take_id']}/choose"
    assert world.refused(take) == "idea_rejected"
    world.ok(f"{path}/approve")
    assert _window(world.ok(take)) == pytest.approx(_window(card))
    assert len(world.fake.submits) == 1


def test_j5_a_clip_still_being_made_is_not_shown_after_the_no(world):
    offer = world.approved_offer()
    card = world.ok("", {"idea_id": world.idea_id, "digest": offer["digest"]})
    world.ok(f"/ideas/{world.idea_id}/reject")
    world.work()
    after = world.poll(card)
    assert (after["card_id"], after["takes"][0]["state"]) == (None, "ready")
    assert world.cards() == []


def test_j6_a_caption_edit_and_a_muted_cue_keep_the_media(world):
    card = world.make_joke()
    card = world.add_cue(card)
    joke = card["punchline"]
    assert joke["cue_id"] and joke["cue_sound_effect_id"] == world.sound_id
    rows = world.posted()
    before, _ = world.save(**rows)
    media = world.joke_media(before)
    (cue,) = rows["sound_effects"]
    assert cue["at_s"] == pytest.approx(card["start_s"])
    cues = [dict(c) for c in world.projected()["caption_cues"]]
    at = next(i for i, c in enumerate(cues) if "12 gol" in c["text"])
    cues[at] = {**cues[at], "text": "Bu sezon tam 12 GOL!", "words": None}
    muted = [{**cue, "gain": 0.0}]
    recipe, saved = world.save(
        media_overlays=rows["media_overlays"], sound_effects=muted, caption_cues=cues
    )
    assert world.joke_media(recipe) == media
    assert saved["sound_effects"][0]["gain"] == 0
    # Reopened, and saved once more without touching the clip.
    reopened = world.projected()
    (row,) = [r for r in reopened["media_overlays"] if r["id"] == card["card_id"]]
    assert row["effect_group_id"] == reopened["sound_effects"][0]["effect_group_id"]
    again, _ = world.save(caption_cues=cues)
    assert world.joke_media(again) == media
    assert not world.poll(card)["needs_review"]


def test_j7_the_cue_goes_with_the_clip_and_the_clip_stays_without_it(world):
    card = world.add_cue(world.make_joke())
    world.save(**world.posted())
    rows = world.projected()
    recipe, saved = world.save(media_overlays=rows["media_overlays"], sound_effects=[])
    assert not saved["sound_effects"] and world.joke_media(recipe)
    recipe, saved = world.save(
        media_overlays=[r for r in rows["media_overlays"] if r["id"] != card["card_id"]],
        sound_effects=rows["sound_effects"],
    )
    assert not saved["sound_effects"] and not world.joke_media(recipe)


@pytest.mark.parametrize("arranged", [False, True])
def test_j7_the_cue_goes_with_the_clip_when_a_phone_drops_both_groups(world, monkeypatch, arranged):
    card = world.add_cue(world.make_joke())
    world.save()
    rows = world.posted()
    for row in (*rows["media_overlays"], *rows["sound_effects"]):
        row.pop("effect_group_id", None)
    (cue,) = rows["sound_effects"]
    hers = {**cue, "id": "her-own-pop"}
    rows["sound_effects"].append(hers)
    if arranged:
        monkeypatch.setattr(settings, "phone_talking_range_edits_enabled", True)
        rows |= {"timeline_slots": world.slots(arranged=True), "editor_state_version": 2}
    _, saved = world.save(**rows)
    group = punchline.group_of(card["cutaway_id"])
    groups = {r["id"]: r.get("effect_group_id") for r in saved["sound_effects"]}
    assert groups == {cue["id"]: group, "her-own-pop": None}
    world.ok(f"/ideas/{card['punchline']['idea_id']}/reject")
    rows.pop("timeline_slots", None)
    _, saved = world.save(**rows)
    assert card["card_id"] not in [r["id"] for r in saved["media_overlays"]]
    assert [(r["id"], r["at_s"]) for r in saved["sound_effects"]] == [("her-own-pop", hers["at_s"])]


def test_j7_a_group_that_is_not_a_joke_is_not_saved(world):
    card = world.add_cue(world.make_joke())
    rows = world.posted()
    for row in rows["media_overlays"]:
        if row["id"] != card["card_id"]:
            row["effect_group_id"] = "fx-1"
    rows["sound_effects"].append(
        {**rows["sound_effects"][0], "id": "other", "effect_group_id": "fx-1"}
    )
    _, saved = world.save(**rows)
    lanes = [*saved["media_overlays"], *saved["sound_effects"]]
    assert len(lanes) == len(rows["media_overlays"]) + 2
    group = punchline.group_of(card["cutaway_id"])
    assert [r["effect_group_id"] for r in lanes if "effect_group_id" in r] == [group, group]


def test_j7_the_cue_route_swaps_and_takes_out_only_the_sound(world):
    card = world.make_joke()
    assert world.refused(f"/{card['cutaway_id']}/cue", {"sound_effect_id": "nope"}) == (
        "sound_unavailable"
    )
    first = world.add_cue(card)
    second = world.add_cue(card)
    assert second["punchline"]["cue_id"] != first["punchline"]["cue_id"]
    assert len(world.draft_payload()["sound_effects"]) == 1
    off = world.ok(f"/{card['cutaway_id']}/cue", {"sound_effect_id": None})
    assert off["punchline"]["cue_id"] is None and off["card_id"] == card["card_id"]
    world.add_cue(card)
    gone = world.undo(world.poll(card))
    assert gone["card_id"] is None and not world.draft_payload()["sound_effects"]
    body = {"sound_effect_id": world.sound_id}
    assert world.refused(f"/{card['cutaway_id']}/cue", body) == "cue_needs_clip"


def test_j8_her_own_reaction_wins(world):
    card = world.make_joke()
    path = f"/ideas/{card['punchline']['idea_id']}"
    was = card["punchline"]["reaction_at_s"]
    moved = world.ok(path, {"reaction_at_s": was + 0.3}, "PATCH")
    assert (moved["basis"], moved["status"]) == ("creator", "approved")
    assert moved["reaction_at_s"] == pytest.approx(was + 0.3)
    for wrong in (0.0, card["punchline"]["earliest_start_s"] + 1.0, was + 3.5, 900.0):
        assert world.refused(path, {"reaction_at_s": wrong}, "PATCH") == "reaction_out_of_range"
    world.ok(path, {"reaction_at_s": was - 0.3}, "PATCH")
    after = world.poll(card)
    assert after["end_s"] == pytest.approx(was - 0.3)


def test_j9_an_old_card_cannot_bring_a_rejected_joke_back(world):
    card = world.make_joke()
    rows = world.posted()
    for row in rows["media_overlays"]:
        row.pop("effect_group_id", None)  # what a client that drops the field would send
    world.ok(f"/ideas/{card['punchline']['idea_id']}/reject")
    recipe, _ = world.save(**rows)
    assert not world.joke_media(recipe)


def test_j10_closed_doors(world, monkeypatch):
    idea = _open(world)
    world.ok(f"/ideas/{idea['idea_id']}/approve")
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["09"])
    assert world.refused("/quote", {"idea_id": idea["idea_id"]}) == "unavailable"
    world.features = "sceneSets,generatedCutaways"
    assert world.call("/ideas", method="GET").status_code == 426
    assert world.call("/quote", {"idea_id": idea["idea_id"]}).status_code == 426


def test_j10_another_account_that_may_make_clips_reaches_nothing(world, monkeypatch):
    card = world.add_cue(world.make_joke())
    idea, clip_path = f"/ideas/{card['punchline']['idea_id']}", f"/{card['cutaway_id']}"
    before = (world.poll(card), world.ok("/ideas", method="GET"), world.draft_payload())
    for allowed in ("generated_cutaways_user_ids", "generated_scenes_user_ids"):
        monkeypatch.setattr(settings, allowed, ["*"])
    stranger = uuid.uuid4()
    with sync_session() as db:
        db.add(User(id=stranger, email=f"{stranger}@example.test"))
        db.commit()
    own = {"quote": TURKISH_QUOTE, "object": "minik bir kale", "action": "ağları titriyor"}
    try:
        for method, path, body in (
            ("GET", "/ideas", None),
            ("POST", "/ideas", own),
            ("PATCH", idea, {"action": "zıplıyor"}),
            ("POST", f"{idea}/approve", None),
            ("POST", f"{idea}/reject", None),
            ("POST", f"{clip_path}/cue", {"sound_effect_id": None}),
            ("POST", "/quote", {"idea_id": card["punchline"]["idea_id"]}),
        ):
            answer = world.call(path, body, method, user_id=stranger)
            assert answer.status_code == 404, (method, path, answer.text)
    finally:
        with sync_session() as db:
            db.delete(db.get(User, stranger))
            db.commit()
    assert before == (world.poll(card), world.ok("/ideas", method="GET"), world.draft_payload())


def test_j10_an_archived_project_says_so_for_the_idea_and_the_cue(world):
    card = world.make_joke()
    with sync_session() as db:
        db.get(CreationThread, world.edit.thread_id).status = "archived"
        db.commit()
    assert world.refused(f"/ideas/{card['punchline']['idea_id']}/reject") == "project_archived"
    for sound in (world.sound_id, None):
        body = {"sound_effect_id": sound}
        assert world.refused(f"/{card['cutaway_id']}/cue", body) == "project_archived"


def test_j10_a_voiceover_has_no_speaker_to_go_back_to(world, monkeypatch):
    cutaway_chain.make_it_a_voiceover(world, monkeypatch, TURKISH)
    assert world.refused("/ideas", {"quote": TURKISH_QUOTE}) == "needs_speaker"


def test_j11_a_plain_clip_is_as_before(world):
    card = world.make(TURKISH_QUOTE)
    assert card["punchline"] is None
    assert not any("effect_group_id" in r and r["effect_group_id"] for r in world.cards())
    with sync_session() as db:
        assert punchline.FIELD not in db.get(Job, world.edit.job_id).assembly_plan
        assert "cutaway_ideas" not in db.get(CreationThread, world.edit.thread_id).state
    _, rows = world.save()
    assert all("effect_group_id" not in r for r in rows["media_overlays"])


def test_j12_no_answer_returns_the_prompt(world, monkeypatch):
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    card = world.make_joke()
    with sync_session() as db:  # what chat keeps for an offer it made
        thread = db.get(CreationThread, world.edit.thread_id)
        thread.state = {**thread.state, cutaway_chat.STATE_KEY: {"x": {"prompt": GRASS.object_en}}}
        db.commit()
    asks = [
        ("GET", f"/plan-items/{world.edit.item_id}/cutaways/ideas"),
        ("GET", f"/plan-items/{world.edit.item_id}/cutaways"),
        ("POST", f"/plan-items/{world.edit.item_id}/cutaways/{card['cutaway_id']}/poll"),
        ("GET", f"/creation-threads/{world.edit.thread_id}"),
        ("GET", f"/creation-threads/{world.edit.thread_id}?projection=full"),
        ("GET", "/creation-threads"),
    ]
    for method, path in asks:
        engine.sync_engine.dispose(close=False)  # its connections belong to the last event loop
        answer = world.http(method, path)
        assert answer.status_code == 200, answer.text
        assert GRASS.object_en not in answer.text, path


def test_j13_a_chat_turn_holds_the_joke(world, monkeypatch):
    card = world.make_joke()
    path = f"/ideas/{card['punchline']['idea_id']}"
    monkeypatch.setattr("app.services.intent_review_fence.thread_busy", lambda *_a, **_k: True)
    assert world.refused(f"{path}/reject") == "busy"
    body = {"sound_effect_id": world.sound_id}
    assert world.refused(f"/{card['cutaway_id']}/cue", body) == "busy"
    assert world.ok("/ideas", method="GET")["ideas"][0]["status"] == "approved"
    assert world.poll(card)["card_id"] == card["card_id"]
    assert not world.draft_payload().get("sound_effects")


def test_j14_an_app_without_jokes_reads_one_like_any_clip(world):
    card = world.make_joke()
    world.features = "sceneSets,generatedCutaways"
    assert (world.poll(card)["card_id"], world.poll(card)["pending"]) == (card["card_id"], False)
    world.cut([(0.0, 2.5), (5.9, 6.1), (7.1, chain.TAKE_S)])
    assert world.every_cutaway()[0]["pending"]
    after = world.poll(card)  # it asks again while a clip is pending, and that settles it
    assert not after["pending"]
    assert after["end_s"] == pytest.approx(card["end_s"] - 3.4)
