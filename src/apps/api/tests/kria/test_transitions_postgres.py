"""Generated transitions between two real shots, through the phone's routes (KRI-1830).

The provider is the fake one. The clips are drawn. Everything between is real: the draft, the
pictures cut from the stored clips, the ledger, the take worker, the Save and the recipe.

Failure list, written before the routes. Each number is a test here or in
``tests/pipeline/test_transition_frames.py``.

 1. A take starts or ends on a picture the video does not show: no crop, turn, dim, wrong second.
 2. A look the server cannot rebuild is guessed, and the take jumps at the join.
 3. Two shots with nothing in common are offered a transition as if they connected.
 4. A tap buys something else than the price shown, buys twice, or buys at an unknown price.
 5. A take with a hidden cut, a long hold, other ends or invented writing is offered as seamless.
 6. A bad take changes the video, is not explained, or starts another paid try by itself.
 7. A take that arrives after the edit changed replaces the picture, or is lost.
 8. A new title or song makes a paid take stale.
 9. Another creator sees, prices, buys or chooses anything.
10. A closed switch or an older app reaches a route.
11. The prompt asks for lettering, or one of the ticket's requests is not word for word.
12. Going back to an earlier take costs money, or turning off and removing leaves something behind.
13. The pictures outlive the post.
"""

from __future__ import annotations

import io
import json
import uuid
from typing import Any

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select, text

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import EffectJoin, JobStorageDeletion
from app.pipeline.phone_cut_effects import resolve_cut
from app.routes import generative_jobs
from app.services import effect_group_takes, transitions
from app.services.effect_routing import EFFECTS
from app.services.transition_words import _WORDS, TransitionRefused
from tests.fixtures import transition_clips as clips
from tests.kria import effect_group_chain as phone
from tests.kria import test_cut_effects_postgres as cuts
from tests.kria.test_cut_effects_postgres import overlay, save, save_timeline, slots, whole
from tests.kria.test_cut_effects_postgres import world as cut_world  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

# Each test draws, encodes and reads real clips.
pytestmark = pytest.mark.timeout(120)

IDEA = {"detail": "the round light", "opening": "its warm glow", "reveal": "the lamp"}


@pytest.fixture
def world(cut_world, monkeypatch):  # noqa: ANN001, ANN201, F811
    """The Montage of the cut tests, with real clips stored: sun, lamp, fence."""
    kinds = ("sun", "lamp", "fence")
    fetch = storage.download_generation_to_file

    def download(path: str, local: str, *, generation: str) -> None:
        if path in cut_world.photos:
            with open(local, "wb") as file:
                file.write(cut_world.photos[path])
            return None
        if "analysis-proxy-clip-" not in path:
            return fetch(path, local, generation=generation)
        assert generation == "123"
        number = int(path.rsplit("-", 1)[1].removesuffix(".mp4"))
        with open(local, "wb") as file:
            file.write(clips.footage(cut_world.kinds[number]))
        return None

    monkeypatch.setattr(storage, "download_generation_to_file", download)
    cut_world.kinds, cut_world.photos = kinds, {}
    return cut_world


def url(world: Any, path: str = "") -> str:
    return f"/plan-items/{world.edit.item_id}/transitions{path}"


def ok(world: Any, method: str, path: str = "", body: dict | None = None) -> Any:
    answer = world.http(method, url(world, path), json=body)
    assert answer.status_code in (200, 204), (path, answer.status_code, answer.text)
    return answer.json() if answer.content else None


def refused(world: Any, method: str, path: str = "", body: dict | None = None) -> tuple[int, str]:
    answer = world.http(method, url(world, path), json=body)
    detail = answer.json()["detail"]
    assert detail["message"]
    return answer.status_code, detail["code"]


def pair(world: Any, left: int = 0) -> dict[str, str]:
    ids = [row["slot_id"] for row in slots(world)]
    return {"left_slot_id": ids[left], "right_slot_id": ids[left + 1]}


def added(world: Any, left: int = 0, **options: Any) -> str:
    return ok(world, "POST", "", {**pair(world, left), **options})["group_id"]


def quote(world: Any, group_id: str, idea: dict | None = None) -> dict[str, Any]:
    return ok(world, "POST", f"/{group_id}/quote", {"idea": idea or IDEA})


def order(world: Any, group_id: str, idea: dict | None = None) -> dict[str, Any]:
    offer = quote(world, group_id, idea)
    body = {"idea": idea or IDEA, "digest": offer["digest"]}
    return ok(world, "POST", f"/{group_id}/takes", body)


def made(world: Any, group_id: str, idea: dict | None = None) -> dict[str, Any]:
    order(world, group_id, idea)
    world.work()
    phone.posters(world)
    return ok(world, "GET", f"/{group_id}")


def choose(world: Any, group_id: str, take: dict[str, Any]) -> dict[str, Any]:
    return ok(world, "POST", f"/{group_id}/takes/{take['take_id']}/choose")


def boundary(world: Any, group_id: str) -> list[np.ndarray]:
    """The two pictures an order would send."""
    with sync_session() as db:
        offer = transitions.quote_transition(
            db,
            world.edit.user_id,
            world.edit.item_id,
            group_id=group_id,
            idea=transitions.Idea(**IDEA),
            supported=True,
        )
    return [np.asarray(Image.open(io.BytesIO(png))) for png in offer.pictures]


def far(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a.astype(int) - b.astype(int)).mean())


# ── 1, 2: the pictures ──────────────────────────────────────────────────────────


def test_1_the_pictures_are_the_frames_beside_the_effect(world):
    group_id = added(world)
    start, end = boundary(world, group_id)
    # `test_2` of the cut tests: source frames 119 of the first clip and 60 of the second.
    for shown, kind, number in ((start, "sun", 119), (end, "lamp", 60)):
        assert shown.shape == (1280, 720, 3)
        right = clips.scene(kind, (720, 1280), number * 0.8)
        wrong = clips.scene(kind, (720, 1280), (number + 25) * 0.8)
        assert far(shown, right) < 3 < far(shown, wrong)


def test_1_a_cropped_and_shrunk_clip_is_drawn_so_and_priced_anew(world, monkeypatch):
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted({*settings.phone_render_verified_features, "sourceCrop"}),
    )
    group_id = added(world)
    plain, before = boundary(world, group_id)[0], quote(world, group_id)["digest"]
    crop = {"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5}
    rows = slots(world)
    rows[0]["source_crop"] = crop
    save_timeline(world, rows)
    shown = boundary(world, group_id)[0]
    source = clips.scene("sun", (720, 1280), 119 * 0.8)
    expected = np.asarray(Image.fromarray(source[:640, :360]).resize((720, 1280)))
    assert far(shown, expected) < 4 < far(shown, plain)
    assert quote(world, group_id)["digest"] != before


def test_1_a_dimmed_shrunk_and_turned_clip_is_drawn_from_what_the_app_saved(world, monkeypatch):
    monkeypatch.setattr(
        settings,
        "phone_render_verified_features",
        sorted({*settings.phone_render_verified_features, "clipDim", "clipTilt"}),
    )
    monkeypatch.setattr(settings, "clip_dim_enabled", True)
    monkeypatch.setattr(settings, "media_tilt_enabled", True)
    world.features = f"{phone.NEW_BUILD},clipDim"
    group_id = added(world)
    plain = boundary(world, group_id)[0]
    rows = slots(world)
    rows[0]["dim"] = 0.5
    rows[0]["media_transform"] = {"scale": 0.5, "rotation_degrees": 90.0}
    groups = phone.sections(world)["effect_groups"]
    made = save(world, timeline_slots=rows, effect_groups=groups)
    first = min(made.tracks[0].clips, key=lambda clip: clip.timeline_start)
    assert (first.dim, first.transform.scale, first.transform.rotation_degrees) == (0.5, 0.5, 90.0)
    shown = boundary(world, group_id)[0]
    # Turned at half size it leaves black above, and what is left is half as bright.
    assert shown[:300].max() <= 2 and far(shown, plain) > 10
    middle = shown[600:680, 330:390].mean()
    assert middle < 0.6 * 200


# ── 3: options ──────────────────────────────────────────────────────────────────


def test_3_options_are_ranked_and_a_pair_with_nothing_in_common_prefers_the_cut(world):
    connected = ok(world, "POST", "/options", pair(world, 0))
    assert connected["recommended"] == "transition"
    scores = [option["connection"]["score"] for option in connected["options"]]
    assert scores == sorted(scores, reverse=True) and len(scores) > 1
    assert "part of the clip" in connected["note"]
    apart = ok(world, "POST", "/options", pair(world, 1))
    assert (apart["recommended"], apart["code"]) == ("plain_cut", "no_connection")
    assert "normal cut" in apart["message"]
    assert world.fake.seen("submit") == 0 and world.ledger() == []


# ── 4: money ────────────────────────────────────────────────────────────────────


def test_4_a_quote_costs_nothing_and_a_repeated_tap_buys_once(world):
    group_id = added(world)
    offer = quote(world, group_id)
    assert world.fake.requests == [] and world.operations() == []
    kept = select(EffectJoin).where(EffectJoin.plan_item_id == world.edit.item_id)
    with sync_session() as db:
        assert db.scalars(kept).all() == []
    body = {"idea": IDEA, "digest": offer["digest"]}
    for _ in range(3):
        ok(world, "POST", f"/{group_id}/takes", body)
    assert world.fake.seen("submit") == 1
    world.work()
    ok(world, "POST", f"/{group_id}/takes", body)
    assert world.fake.seen("submit") == 1 and len(world.ledger()) == 1
    [sent] = world.fake.submits
    assert sent["payload"]["audio"] is False and sent["payload"]["aspect_ratio"] == "9:16"


def test_4_another_idea_or_a_changed_cut_needs_the_new_price(world):
    group_id = added(world)
    offer = quote(world, group_id)
    other = {**IDEA, "opening": "warm fog"}
    body = {"idea": other, "digest": offer["digest"]}
    assert refused(world, "POST", f"/{group_id}/takes", body) == (409, "quote_changed")
    ok(world, "POST", f"/{group_id}", {"balance": 0.25})
    body = {"idea": IDEA, "digest": offer["digest"]}
    assert refused(world, "POST", f"/{group_id}/takes", body) == (409, "quote_changed")
    assert world.fake.seen("submit") == 0


def test_4_one_version_is_made_at_a_time(world):
    group_id = added(world)
    order(world, group_id)
    other = {"idea": {**IDEA, "opening": "warm fog"}}
    assert refused(world, "POST", f"/{group_id}/quote", other) == (409, "take_in_progress")


def test_4_a_length_nobody_sells_is_refused_before_a_price(world):
    group_id = added(world)
    cuts.move(world, cuts.cut_effects.change_cut_effect, group_id=group_id, duration_s=3.5)
    assert refused(world, "POST", f"/{group_id}/quote", {"idea": IDEA}) == (409, "too_long")


def test_4_a_short_effect_is_made_from_the_shortest_clip_sold(world):
    group_id = added(world, duration_s=1.0)
    assert quote(world, group_id)["seconds"] == 2
    view = made(world, group_id)
    assert view["takes"][0]["can_choose"], view
    choose(world, group_id, view["takes"][0])
    [clip] = overlay(save(world))
    assert round(clip.source_duration * 30) == 30


# ── 5, 6: a finished take ───────────────────────────────────────────────────────


def test_5_a_good_take_is_offered_plays_only_when_chosen_and_compares_with_the_cut(world):
    plain = save(world, text_elements=[])
    group_id = added(world)
    view = made(world, group_id)
    [take] = view["takes"]
    assert (take["state"], take["can_choose"], view["active_take_id"]) == ("ready", True, None)
    assert whole(save(world)) == whole(plain)
    assert (view["start_s"], view["cut_s"], view["end_s"]) == (3.0, 4.0, 5.0)
    assert view["take_starts_at_s"] == pytest.approx(1 / 30)

    assert choose(world, group_id, take)["state"] == "playing"
    on = save(world)
    assert len(overlay(on)) == 1 and on.duration == plain.duration
    ok(world, "POST", f"/{group_id}", {"bypassed": True})
    assert whole(save(world)) == whole(plain)
    ok(world, "POST", f"/{group_id}", {"bypassed": False})
    assert whole(save(world)) == whole(on)


@pytest.mark.parametrize(
    ("fault", "code"),
    [(clips.arch, "take_jump"), (clips.clock, "take_jump"), (clips.hold, "take_hold")],
)
def test_6_the_arch_the_clock_and_a_hold_leave_the_cut_and_order_nothing(world, fault, code):
    plain = save(world, text_elements=[])
    group_id = added(world)
    world.fake.media = fault(*boundary(world, group_id))
    [take] = made(world, group_id)["takes"]
    assert (take["state"], take["code"], take["can_choose"]) == ("rejected", code, False)
    assert "normal cut stays" in take["message"]
    path = f"/{group_id}/takes/{take['take_id']}/choose"
    assert refused(world, "POST", path) == (409, code)
    with sync_session() as db, pytest.raises(effect_group_takes.GroupRefused):
        effect_group_takes.accept_take(
            db,
            world.edit.user_id,
            world.edit.item_id,
            group_id=group_id,
            take_id=take["take_id"],
        )
    for _ in range(3):
        world.work()
        ok(world, "GET", f"/{group_id}")
    assert world.fake.seen("submit") == 1 and len(world.operations()) == 1
    assert whole(save(world)) == whole(plain)


def test_6_a_job_the_provider_failed_is_told_and_not_tried_again(world):
    group_id = added(world)
    world.fake.fail_with = "internal_error"
    [take] = made(world, group_id)["takes"]
    assert (take["state"], take["code"]) == ("failed", "clip_failed") and take["message"]
    world.work()
    assert world.fake.seen("submit") == 1


# ── 7, 8: the edit goes on ──────────────────────────────────────────────────────


def test_7_a_late_take_is_an_alternative_and_fits_again_after_undo(world):
    save_timeline(world, slots(world))
    group_id = added(world)
    order(world, group_id)
    ok(world, "POST", f"/{group_id}", {"balance": 0.25})
    world.work()
    phone.posters(world)
    view = ok(world, "GET", f"/{group_id}")
    [take] = view["takes"]
    assert (take["state"], take["code"], take["can_choose"]) == ("alternative", "take_stale", False)
    assert view["active_take_id"] is None and overlay(save(world)) == []
    ok(world, "POST", f"/{group_id}", {"balance": 0.5})
    [take] = ok(world, "GET", f"/{group_id}")["takes"]
    assert take["can_choose"]
    assert world.fake.seen("submit") == 1


def test_8_a_title_or_a_sound_level_never_makes_a_take_stale_and_a_trim_does(world):
    group_id = added(world)
    [take] = made(world, group_id)["takes"]
    choose(world, group_id, take)
    title = {
        "id": "title",
        "text": "Lizbon",
        "start_s": 0.0,
        "end_s": 5.0,
        "x_frac": 0.5,
        "y_frac": 0.3,
        "size_px": 80,
    }
    other = {**IDEA, "opening": "warm fog"}
    before = quote(world, group_id, other)["digest"]
    for lanes in (
        {"text_elements": [title]},
        {"text_elements": [{**title, "text": "Istanbul"}]},
        {"mix": {"original_level": 0.4}},
    ):
        assert len(overlay(save(world, **lanes))) == 1, lanes
        assert ok(world, "GET", f"/{group_id}")["takes"][0]["can_choose"]
        assert quote(world, group_id, other)["digest"] == before
    rows = slots(world)
    rows[0]["duration_s"] -= 0.5
    assert overlay(save_timeline(world, rows)) == []
    view = ok(world, "GET", f"/{group_id}")
    assert view["takes"][0]["code"] == "take_stale" and view["state"] == "off"


def test_8_another_song_asks_for_the_same_pictures(world):
    lengths = cuts.montage._beat_durations(0.0, (4.0, 8.0, 12.0))
    placement = {**pair(world), "duration_s": 2.0, "balance": 0.5}
    found = []
    for song_start in (None, 0.0, 10 * cuts.montage.BEAT):
        cuts.pin(world, lengths, song_start=song_start)
        plain = cuts.recipe(world)
        found.append((plain.audio.music_asset_id, resolve_cut(plain, placement).digest))
    assert found[0][0] is None and found[1][0] is not None
    assert len({digest for _, digest in found}) == 1


# ── 9, 10: who may ──────────────────────────────────────────────────────────────


def every_route(group_id: str, take_id: str, clips_: dict[str, str]) -> list[tuple]:
    digest = "0" * 64
    return [
        ("GET", "", None),
        ("POST", "/options", clips_),
        ("POST", "", clips_),
        ("GET", f"/{group_id}", None),
        ("POST", f"/{group_id}", {"bypassed": True}),
        ("POST", f"/{group_id}/quote", {"idea": IDEA}),
        ("POST", f"/{group_id}/takes", {"idea": IDEA, "digest": digest}),
        ("POST", f"/{group_id}/takes/{take_id}/choose", None),
        ("DELETE", f"/{group_id}", None),
    ]


def test_9_another_creator_gets_404_everywhere_and_changes_nothing(world, monkeypatch):
    group_id = added(world)
    [take] = made(world, group_id)["takes"]
    stranger = uuid.uuid4()
    monkeypatch.setattr(settings, "effect_groups_user_ids", ["*"])
    monkeypatch.setattr(
        type(settings), "effect_groups_for", lambda _self, _user: True, raising=False
    )
    drafts, spent = world.drafts(), world.ledger()
    for method, path, body in every_route(group_id, take["take_id"], pair(world)):
        answer = world.http(method, url(world, path), json=body, user_id=stranger)
        assert answer.status_code == 404, (method, path, answer.text)
        assert "take_id" not in answer.text
    assert (world.drafts(), world.ledger()) == (drafts, spent)


def test_10_a_closed_switch_is_404_and_an_older_app_is_told_to_update(world, monkeypatch):
    group_id, sides = added(world), pair(world)
    routes = every_route(group_id, str(uuid.uuid4()), sides)
    world.features = phone.OLD_BUILD
    for method, path, body in routes:
        assert world.http(method, url(world, path), json=body).status_code == 426, path
    world.features = phone.NEW_BUILD
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["09"])
    body = {"idea": IDEA}
    assert refused(world, "POST", f"/{group_id}/quote", body) == (404, "unavailable")
    ok(world, "GET", f"/{group_id}")  # versions already bought stay usable
    monkeypatch.setattr(settings, "effect_groups_enabled", False)
    for method, path, body in routes:
        assert refused(world, method, path, body) == (404, "unavailable"), path


# ── 11: the prompt ──────────────────────────────────────────────────────────────


def test_11_the_prompt_follows_the_template(world):
    order(world, added(world))
    assert world.fake.submits[0]["payload"]["prompt"] == (
        "Move through the round light. Let its warm glow fill the frame. Reveal the lamp with "
        "consistent motion and settle into the supplied final composition. One continuous shot. "
        "No added titles, graphics or cuts."
    )


@pytest.mark.parametrize(
    "part", ["a title that says Lisbon", "the text HELLO", "büyük bir başlık", "ein Untertitel"]
)
def test_11_an_idea_that_asks_for_lettering_is_refused(world, part):
    body = {"idea": {**IDEA, "reveal": part}}
    path = f"/{added(world)}/quote"
    assert refused(world, "POST", path, body) == (409, "idea_asks_for_words")


@pytest.mark.parametrize("effect_id", ["05", "06", "07", "03", "02"])
def test_11_the_tickets_requests_go_out_word_for_word_at_their_ratio(world, effect_id, monkeypatch):
    monkeypatch.setattr(generative_jobs, "_LANDSCAPE_OUTPUT_ENABLED", True)
    spec = EFFECTS[effect_id]
    if spec.tested_aspect_ratio == "16:9":
        answer = cuts.send(world, orientation="landscape")
        assert answer.status_code == 200, answer.text
    group_id = added(world)
    request = transitions.TestedRequest(effect_id)
    with sync_session() as db:
        owner = {"group_id": group_id, "idea": request, "supported": True}
        ids = (world.edit.user_id, world.edit.item_id)
        offer = transitions.quote_transition(db, *ids, **owner)
        transitions.approve_transition(db, *ids, **owner, digest=offer.digest)
    world.work()
    phone.posters(world)
    [sent] = world.fake.submits
    asked = {k: v for k, v in sent["payload"].items() if not k.endswith("_image_url")}
    assert asked == {"prompt": spec.prompt, **spec.tested_settings}
    [take] = ok(world, "GET", f"/{group_id}")["takes"]
    assert take["can_choose"], take
    choose(world, group_id, take)
    assert len(overlay(save(world))) == 1


def test_11_every_word_exists_in_three_languages():
    for code, told in _WORDS.items():
        assert len({*told}) == 3 and all(told), code
        assert len({TransitionRefused(code, lang).message for lang in ("en", "tr", "de")}) == 3


# ── 12, 13: back, off, gone ─────────────────────────────────────────────────────


def test_12_an_earlier_take_comes_back_for_nothing(world):
    group_id = added(world)
    [first] = made(world, group_id)["takes"]
    choose(world, group_id, first)
    second = made(world, group_id, {**IDEA, "opening": "warm fog"})["takes"][1]
    assert choose(world, group_id, second)["active_take_id"] == second["take_id"]
    assert choose(world, group_id, first)["active_take_id"] == first["take_id"]
    assert world.fake.seen("submit") == 2
    # The same idea on the same cut is not sold twice.
    again = quote(world, group_id)
    assert (again["reuse_take_id"], again["estimate_usd"]) == (first["take_id"], "0.00")
    ok(world, "POST", f"/{group_id}/takes", {"idea": IDEA, "digest": again["digest"]})
    assert world.fake.seen("submit") == 2


def test_12_removing_leaves_the_plain_cut_and_undo_brings_it_back(world):
    plain = save(world, text_elements=[])
    group_id = added(world)
    [take] = made(world, group_id)["takes"]
    choose(world, group_id, take)
    ok(world, "DELETE", f"/{group_id}")
    assert ok(world, "GET")["transitions"] == []
    assert refused(world, "GET", f"/{group_id}") == (404, "not_found")
    assert phone.undo(world).status_code == 200
    assert ok(world, "GET", f"/{group_id}")["state"] == "playing"
    ok(world, "DELETE", f"/{group_id}")
    assert whole(save(world)) == whole(plain)


def test_13_the_pictures_go_with_their_row(world):
    group_id = added(world)
    order(world, group_id)
    with sync_session() as db:
        join = db.scalar(select(EffectJoin).where(EffectJoin.plan_item_id == world.edit.item_id))
        join_id, record = join.id, json.dumps(join.record)
        assert f"/pool/{join_id}/" in record and record.count("frame-") == 2
        db.execute(text("DELETE FROM effect_joins WHERE id = :id"), {"id": join_id})
        db.commit()
        assert db.scalar(select(JobStorageDeletion).where(JobStorageDeletion.job_id == join_id))


def test_no_answer_names_a_storage_path(world):
    group_id = added(world)
    view = made(world, group_id)
    assert "users/" not in json.dumps(view) and "pool/" not in json.dumps(view)
