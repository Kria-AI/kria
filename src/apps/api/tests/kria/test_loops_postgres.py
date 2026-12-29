"""A Montage that loops, through the phone's routes (KRI-1831).

The provider is the fake one and the clips are drawn. The draft, pictures, ledger, worker, Save and
recipe are real. The last tests play the saved recipe with a test player, join the file to itself
and look at the join. That is offline evidence, not a file from a phone.

Failure list. Each number is a test here.

 1. The loop makes the video longer or shorter, or moves speech, music or another clip.
 2. The join shows one frame twice, skips one, goes black, holds, or plays an intro a second time.
 3. A second take is bought where the opening, or an earlier take, already joins the same shots.
 4. A loop plays that nobody asked for, or where the end is not safe.
 5. Off is not exactly the original end.
 6. A trim or a reorder leaves a loop that no longer meets the first picture.
 7. The music control changes the picture, needs a new take, or touches speech.
 8. The music pops at the join.
 9. A title is drawn into the take, or enters twice.
10. An older server or a closed switch breaks the record.
11. Another creator reaches it.
"""

from __future__ import annotations

import io
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select

from app import storage
from app.config import settings
from app.database import sync_session
from app.models import CreatorEditDraft
from app.pipeline.phone_cut_effects import CutBlocked
from app.pipeline.phone_loops import resolve_loop
from app.routes import generative_jobs
from app.services import effect_groups, loops, transitions
from app.services.effect_routing import EFFECTS
from tests.fixtures import play_recipe
from tests.fixtures import transition_clips as clips
from tests.kria import effect_group_chain as phone
from tests.kria import test_cut_effects_postgres as cuts
from tests.kria.test_cut_effects_postgres import (
    overlay,
    rest,
    save,
    save_timeline,
    slots,
    stored,
    stored_asset,
    whole,
)
from tests.kria.test_cut_effects_postgres import world as cut_world  # noqa: F401
from tests.kria.test_transitions_postgres import world as transition_world  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

IDEA = {"detail": "light", "motif": "its warm glow"}

# Each test draws, encodes and reads real clips.
pytestmark = pytest.mark.timeout(120)


@pytest.fixture
def world(transition_world):  # noqa: ANN001, ANN201, F811
    """Three clips of 4 s: sun, fence, lamp. The last and the first share a shape."""
    transition_world.kinds = ("sun", "fence", "lamp")
    return transition_world


def http(world: Any, method: str, path: str = "", body: dict | None = None, **who: Any) -> Any:
    return world.http(method, f"/plan-items/{world.edit.item_id}/loop{path}", json=body, **who)


def ok(world: Any, method: str, path: str = "", body: dict | None = None) -> dict[str, Any]:
    answer = http(world, method, path, body)
    assert answer.status_code == 200, (path, answer.status_code, answer.text)
    return answer.json()


def refused(world: Any, method: str, path: str = "", body: dict | None = None) -> tuple[int, str]:
    answer = http(world, method, path, body)
    detail = answer.json()["detail"]
    assert detail["message"]
    return answer.status_code, detail["code"]


def boundary(world: Any) -> list[np.ndarray]:
    with sync_session() as db:
        ids = (world.edit.user_id, world.edit.item_id)
        offer = transitions.quote_transition(
            db,
            *ids,
            group_id=loops.loop_id(db, *ids, supported=True),
            idea=loops.LoopIdea(**IDEA),
            supported=True,
        )
    return [np.asarray(Image.open(io.BytesIO(png))) for png in offer.pictures]


def bought(world: Any) -> dict[str, Any]:
    offer = ok(world, "POST", "/quote", {"idea": IDEA})
    ok(world, "POST", "/takes", {"idea": IDEA, "digest": offer["digest"]})
    world.work()
    phone.posters(world)
    return ok(world, "GET")["loop"]["takes"][-1]


def looping(world: Any, duration_s: float = 2.0) -> dict[str, Any]:
    ok(world, "POST", "", {"duration_s": duration_s})
    world.fake.media = clips.smooth(*boundary(world))
    take = bought(world)
    assert take["can_choose"], take
    return ok(world, "POST", f"/takes/{take['take_id']}/choose")


# ── 1, 5: the video around it ───────────────────────────────────────────────────


@pytest.mark.parametrize("song", [False, True])
def test_1_only_the_last_frames_change_and_off_is_the_original_end(world, song):
    if song:
        cuts.pin(world, cuts.montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    plain = save(world, text_elements=[])
    loop = looping(world)["loop"]
    assert loop["state"] == "playing"
    on = save(world)
    [clip] = overlay(on)
    assert clip.timeline_start + clip.source_duration == pytest.approx(plain.duration)
    # Her song puts the end between two frames, and the video may not grow to the next one.
    assert 59 < clip.source_duration * 30 < 60.001 and clip.source_start * 30 == 1
    assert rest(on) == rest(plain)
    for body in ({"bypassed": True}, {"bypassed": False, "sound": "fade"}, {"bypassed": True}):
        ok(world, "POST", "/change", body)
        made = save(world)
        assert (whole(made) == whole(plain)) is body["bypassed"]
    ok(world, "DELETE")
    assert whole(save(world)) == whole(plain)
    assert ok(world, "GET")["loop"] is None


def test_1_the_take_goes_from_the_last_shown_frame_to_the_first_picture(world):
    ok(world, "POST", "", {"duration_s": 2.0})
    start, end = boundary(world)
    # The last clip plays source 1 s to 5 s, so 2 s before its end is source frame 89.
    for shown, kind, number in ((start, "lamp", 89), (end, "sun", 30)):
        near, off = (
            np.abs(shown.astype(int) - clips.scene(kind, (720, 1280), n * 0.8)).mean()
            for n in (number, number + 25)
        )
        assert near < 3 < off


# ── 3: nothing is bought twice ──────────────────────────────────────────────────


def test_3_the_same_loop_again_uses_the_take_that_is_there(world):
    first = looping(world)["loop"]["active_take_id"]
    ok(world, "DELETE")
    ok(world, "POST", "", {"duration_s": 2.0})
    offer = ok(world, "POST", "/quote", {"idea": IDEA})
    assert (offer["reuse_take_id"], offer["estimate_usd"]) == (first, "0.00")
    ok(world, "POST", "/takes", {"idea": IDEA, "digest": offer["digest"]})
    assert ok(world, "POST", f"/takes/{first}/choose")["loop"]["state"] == "playing"
    assert world.fake.seen("submit") == 1 and len(world.ledger()) == 1


def test_3_the_lisbon_request_goes_out_word_for_word_and_once(world, monkeypatch):
    monkeypatch.setattr(generative_jobs, "_LANDSCAPE_OUTPUT_ENABLED", True)
    assert cuts.send(world, orientation="landscape").status_code == 200
    ok(world, "POST", "", {"duration_s": 3.0})
    request = {"idea": transitions.TestedRequest("08"), "supported": True}
    ids = (world.edit.user_id, world.edit.item_id)
    for _ in range(2):
        with sync_session() as db:
            group_id = loops.loop_id(db, *ids, supported=True)
            offer = transitions.quote_transition(db, *ids, group_id=group_id, **request)
            transitions.approve_transition(
                db, *ids, group_id=group_id, **request, digest=offer.digest
            )
        world.work()
        phone.posters(world)
    [sent] = world.fake.submits
    asked = {k: v for k, v in sent["payload"].items() if not k.endswith("_image_url")}
    assert asked == {"prompt": EFFECTS["08"].prompt, **EFFECTS["08"].tested_settings}
    assert "title" not in {child["role"] for g in stored(world).values() for child in g["children"]}


def opening(world: Any) -> dict[str, Any]:
    """A generated opening over the first 2 s, as `illustrated_intro.py` stores one. Its
    first picture is the frame of the last clip after the one the video ends on."""
    cut_id = cuts.playing(world)
    asset_id, path = stored_asset(world)
    cuts.move(world, cuts.cut_effects.remove_cut_effect, group_id=cut_id)
    block = {
        "id": "opening-picture",
        "kind": "media",
        "start_s": 0.0,
        "end_s": 2.0,
        "asset_id": asset_id,
        "src_gcs_path": path,
        "media_kind": "video",
        "source_duration_s": 62 / 30,
        "display_mode": "fullscreen",
    }
    save(world, visual_blocks=[block])
    return {
        "id": "opening",
        "version": 1,
        "kind": "illustrated_title",
        "placement": {"type": "cover", "start_s": 0.0, "end_s": 2.0},
        "children": [
            {
                "id": "picture",
                "role": "picture",
                "ref": {"lane": "visual_blocks", "row_id": "opening-picture"},
            }
        ],
        "sources": [
            {"role": "start_frame", "media_id": "clip-2", "start_s": 5.0, "end_s": 5.0},
            {
                "role": "end_frame",
                "media_id": "clip-0",
                "start_s": 3.0,
                "end_s": 3.0,
                "sha256": "a" * 64,
            },
        ],
        "active_take_id": "take",
        "takes": [
            {
                "id": "take",
                "state": "accepted",
                "asset_id": asset_id,
                "sha256": "b" * 64,
                "duration_s": 62 / 30,
                "provider": "fal",
                "model": "test",
            }
        ],
    }


def in_the_video(world: Any, group: dict[str, Any]) -> None:
    """The group as the opening's own lane leaves it in the open draft."""
    with sync_session() as db:
        draft = db.scalar(
            select(CreatorEditDraft).where(
                CreatorEditDraft.item_id == world.edit.item_id, CreatorEditDraft.is_head.is_(True)
            )
        )
        body = draft.snapshot_json
        payload = effect_groups.with_groups(body["editor_payload"], [group])
        draft.snapshot_json = {**body, "editor_payload": payload}
        db.commit()


def test_3_an_opening_that_joins_the_same_shots_is_the_loop_and_nothing_is_sold(world):
    in_the_video(world, opening(world))
    spent, asked = world.ledger(), list(world.fake.requests)
    view = ok(world, "GET")
    assert view["opening_closes"] is True and view["loop"] is None
    assert view["preview"]["passes"] == 2
    assert refused(world, "POST", "/options") == (409, "opening_closes_loop")
    assert refused(world, "POST", "", {"duration_s": 2.0}) == (409, "opening_closes_loop")
    assert (world.ledger(), world.fake.requests) == (spent, asked)


def test_3_an_opening_that_does_not_join_them_is_only_in_the_way(world):
    group = opening(world)
    plain = cuts.recipe(world)
    assert loops.opening_closes(plain, [group])
    # A frame shown twice, a picture from elsewhere, a stale end, no take, another kind.
    first, last = group["sources"]
    moved = [{**first, "start_s": first["start_s"] + n / 30} for n in (-1, 9)]
    others = [{**group, "sources": [start, last]} for start in moved]
    others += [{**group, "sources": [first, {**last, "sha256": None}]}]
    others += [{**group, "active_take_id": None}, {**group, "kind": "speech_overlay"}]
    for other in others:
        assert not loops.opening_closes(plain, [other]), other
    in_the_video(world, others[0])
    assert ok(world, "GET")["opening_closes"] is False
    assert refused(world, "POST", "", {"duration_s": 2.0}) == (409, "full_screen_visual")


def test_3_the_loop_has_its_own_prompt_words_and_switch(world):
    options = ok(world, "POST", "/options")
    assert options["starters"][0].keys() == {"id", "detail", "motif"}
    ok(world, "POST", "", {"duration_s": 2.0})
    lettering = {"idea": {**IDEA, "motif": "a big title"}}
    assert refused(world, "POST", "/quote", lettering) == (409, "idea_asks_for_words")
    world.fake.media = clips.arch(*boundary(world))
    take = bought(world)
    [sent] = world.fake.submits
    assert sent["payload"]["prompt"] == (
        "Travel from the closing light through its warm glow and resolve into the exact first "
        "shot. Match its perspective and direction of motion. One continuous shot, no cuts, no "
        "titles."
    )
    assert take["state"] == "rejected" and "original end stays" in take["message"]
    answer = http(world, "POST", f"/takes/{take['take_id']}/choose").json()["detail"]
    assert answer["code"] == "take_jump" and "original end stays" in answer["message"]
    assert overlay(save(world)) == [] and world.fake.seen("submit") == 1
    # The routes of a cut do not reach it, so they cannot buy it past its own switch.
    group_id = ok(world, "GET")["loop"]["group_id"]
    base = f"/plan-items/{world.edit.item_id}/transitions"
    idea = {"idea": {"detail": "a", "opening": "b", "reveal": "c"}}
    for method, path, body in (
        ("GET", "", None),
        ("POST", "", {"bypassed": True}),
        ("POST", "/quote", idea),
        ("POST", "/takes", {**idea, "digest": "0" * 64}),
        ("POST", f"/takes/{take['take_id']}/choose", None),
        ("DELETE", "", None),
    ):
        answer = world.http(method, f"{base}/{group_id}{path}", json=body)
        assert answer.status_code == 404, (method, path, answer.text)
    assert world.http("GET", base).json() == {"transitions": []}


def test_3_no_word_about_a_loop_speaks_of_a_cut():
    from app.services.transition_words import _LOOP_WORDS

    for code, told in _LOOP_WORDS.items():
        assert len({*told}) == 3, code
        said = " ".join(told).lower()
        assert not any(cut in said for cut in ("normal cut", "kesme", "schnitt")), code


# ── 4: only a safe end, and only when asked ─────────────────────────────────────


def test_4_nothing_loops_by_itself_and_unlike_shots_prefer_the_original_end(world):
    plain = save(world, text_elements=[])
    options = ok(world, "POST", "/options")
    assert options["recommended"] == "loop"
    world.kinds = ("sun", "lamp", "fence")
    options = ok(world, "POST", "/options")
    assert (options["recommended"], options["code"]) == ("original_end", "no_connection")
    assert "original end" in options["message"]
    assert whole(save(world)) == whole(plain) and ok(world, "GET")["loop"] is None
    ok(world, "POST", "", {"duration_s": 2.0})
    assert whole(save(world)) == whole(plain)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"end_fade": SimpleNamespace(duration=0.5)}, "end_fade"),
        ({"color_moments": [SimpleNamespace(start=0.0, end=0.5)]}, "colour_effect"),
        ({"color_moments": [SimpleNamespace(start=11.0, end=12.0)]}, "colour_effect"),
    ],
)
def test_4_an_unsafe_end_is_refused(world, change, code):
    plain = save(world, text_elements=[])
    ends = [row["slot_id"] for row in slots(world)]
    placement = {"left_slot_id": ends[-1], "right_slot_id": ends[0], "duration_s": 2.0}
    assert resolve_loop(plain, placement).end == 360
    with pytest.raises(CutBlocked) as blocked:
        resolve_loop(plain.model_copy(update=change), placement)
    assert blocked.value.code == code


def test_4_a_clip_too_short_for_it_is_refused(world):
    rows = slots(world)
    rows[-1]["duration_s"] = 1.0
    save_timeline(world, rows)
    assert refused(world, "POST", "", {"duration_s": 2.0}) == (409, "clip_too_short")


# ── 6: the edit goes on ─────────────────────────────────────────────────────────


def test_6_a_trim_plays_the_original_end_and_quotes_a_new_take(world):
    save_timeline(world, slots(world))
    looping(world)
    rows = slots(world)
    rows[-1]["duration_s"] -= 0.5
    assert overlay(save_timeline(world, rows)) == []
    loop = ok(world, "GET")["loop"]
    assert (loop["state"], loop["code"], loop["needs_review"]) == ("off", "take_stale", True)
    assert ok(world, "POST", "/quote", {"idea": IDEA})["estimate_usd"] == "0.20"
    assert world.fake.seen("submit") == 1


def test_6_a_reorder_plays_the_original_end_until_she_moves_the_loop(world):
    save_timeline(world, slots(world))
    looping(world)
    rows = slots(world)
    assert overlay(save_timeline(world, [rows[1], rows[0], rows[2]])) == []
    assert ok(world, "GET")["loop"]["code"] == "loop_moved"
    assert refused(world, "POST", "/quote", {"idea": IDEA}) == (409, "loop_moved")
    loop = ok(world, "POST", "", {"duration_s": 2.0})["loop"]
    assert loop["code"] == "take_stale"
    assert ok(world, "POST", "/quote", {"idea": IDEA})["estimate_usd"] == "0.20"
    save_timeline(world, rows)
    loop = ok(world, "POST", "", {"duration_s": 2.0})["loop"]
    assert loop["state"] == "playing" and len(overlay(save(world))) == 1


# ── 7: the sound ────────────────────────────────────────────────────────────────


def test_7_the_music_fades_alone_and_needs_no_take(world):
    cuts.pin(world, cuts.montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    plain = save(world, text_elements=[])
    assert ok(world, "POST", "", {"duration_s": 2.0})["has_music"] is True
    loop = ok(world, "POST", "/change", {"sound": "fade"})["loop"]
    assert (loop["sound"], loop["state"]) == ("fade", "placeholder")
    faded = save(world)
    [before], [after] = (
        [clip for track in made.tracks if track.kind == "audio" for clip in track.clips]
        for made in (plain, faded)
    )
    assert (after.audio_fade_in, after.audio_fade_out) == (1.0, max(1.0, before.audio_fade_out))
    fades = {"audio_fade_in", "audio_fade_out"}
    assert before.model_dump(exclude=fades) == after.model_dump(exclude=fades)
    pictures = [[t for t in made.tracks if t.kind != "audio"] for made in (plain, faded)]
    assert pictures[0] == pictures[1] and faded.audio == plain.audio
    ok(world, "POST", "/change", {"sound": "as_is"})
    assert whole(save(world)) == whole(plain)


# ── 2, 8, 9: the file joined to itself ──────────────────────────────────────────


def player(world: Any, made: Any, folder: Path) -> Any:
    assets = {asset.id: asset for asset in made.asset_manifest.assets}

    def load(asset_id: str) -> bytes:
        asset = assets[asset_id]
        if asset.kind != "visual":
            return clips.footage(world.kinds[int(asset.media_id.rsplit("-", 1)[1])])
        state = phone.variant(world)["_cut_effects_v1"]
        file = next(v for v in state["visuals"] if v["media_id"] == asset.visual_id)
        copy = folder / "take.mp4"
        storage.download_generation_to_file(
            file["gcs_path"], str(copy), generation=file["generation"]
        )
        return copy.read_bytes()

    return load


def way(frame: np.ndarray, start: np.ndarray, end: np.ndarray) -> float:
    """How far ``frame`` is from ``start`` (0) to ``end`` (1). Compression noise cancels out."""
    whole_way = (end.astype(float) - start).ravel()
    return float((frame.astype(float) - start).ravel() @ whole_way / (whole_way @ whole_way))


def test_2_the_joined_file_goes_on_without_a_doubled_or_missing_frame(world, tmp_path):
    title = {
        "id": "title",
        "text": "Lizbon",
        "start_s": 0.0,
        "end_s": 2.0,
        "x_frac": 0.5,
        "y_frac": 0.3,
        "size_px": 80,
    }
    plain = save(world, text_elements=[title])
    preview = looping(world, 1.0)["preview"]
    on = save(world)
    total = round(on.duration * 30)
    # 9: the title is the same one text layer, and the take has no text of its own.
    assert on.text_layers == plain.text_layers and len(on.text_layers) == 1
    assert (preview["passes"], preview["wraps_at_s"] * 30) == (2, pytest.approx(total))

    silent = np.zeros(round(on.duration * play_recipe.RATE))
    seen: dict[str, float] = {}
    doubled = on.model_copy(deep=True)
    overlay(doubled)[0].source_start = 2 / 30
    missing = on.model_copy(deep=True)
    overlay(missing)[0].source_start = 0.0
    for name, made in (("loop", on), ("plain", plain), ("doubled", doubled), ("missing", missing)):
        folder = tmp_path / name
        folder.mkdir()
        frames = play_recipe.pictures(made, player(world, made, folder), folder)
        joined, _ = play_recipe.twice(frames, silent, folder)
        assert len(joined) == 2 * total
        start, first = joined[total - 31], joined[total]
        seen[name] = 1 - way(joined[total - 1], start, first)
        assert np.abs(first.astype(int) - joined[0]).mean() < 1  # no second intro
        if name == "loop":
            steps = [way(joined[n], start, first) for n in range(total - 31, total + 1)]
            # A 1 s loop is made from 2 s at 24 fps, so it moves by one or by two of its frames.
            each = np.diff(steps)
            assert (each > 0.2 / 31).all() and (each < 2.2 / 31).all(), each * 31
            assert min(frame.mean() for frame in joined[total - 31 : total + 2]) > 20
    # The step over the join is one like the others. How exact it is depends on the encoder.
    assert 0.75 / 31 < seen["loop"] < 2.2 / 31, seen
    assert seen["doubled"] < 0.75 / 31 and seen["missing"] > 2.2 / 31, seen
    assert seen["plain"] > 0.5, seen


def test_8_the_music_does_not_pop_and_speech_is_untouched(world, tmp_path):
    cuts.pin(world, cuts.montage._beat_durations(0.0, (4.0, 8.0, 12.0)), song_start=0.0)
    save(world, text_elements=[])
    ok(world, "POST", "", {"duration_s": 2.0})
    ok(world, "POST", "/change", {"sound": "fade"})
    faded = save(world)
    hard = faded.model_copy(deep=True)
    for track in hard.tracks:
        for clip in track.clips if track.kind == "audio" else ():
            clip.audio_fade_in = clip.audio_fade_out = None
    pops = []
    for name, made in (("faded", faded), ("hard", hard)):
        folder = tmp_path / name
        folder.mkdir()
        black = [np.zeros((32, 32, 3), np.uint8)] * round(made.duration * 30)
        _, sound = play_recipe.twice(black, play_recipe.music(made), folder)
        seam = len(sound) // 2
        steps = np.abs(np.diff(sound))
        usual = 0.5 * 2 * np.pi * 201.3 / play_recipe.RATE
        pops.append(steps[seam - 50 : seam + 50].max() / usual)
    assert pops[0] < 0.2 and pops[1] > 3, pops


# ── 10, 11: who may ─────────────────────────────────────────────────────────────


def test_10_a_server_without_loops_keeps_the_record_and_plays_the_original_end(world, monkeypatch):
    plain = save_timeline(world, slots(world))
    looping(world)
    on = save(world)
    record = stored(world)
    assert [group["version"] for group in record.values()] == [2]
    with monkeypatch.context() as older:
        older.setattr(effect_groups, "known", lambda group: group.get("version") == 1)
        assert whole(save_timeline(world, slots(world))) == whole(plain)
        assert stored(world) == record
    assert whole(save_timeline(world, slots(world))) == whole(on)


def test_11_every_route_is_closed_to_others_and_when_off(world, monkeypatch):
    loop = looping(world)["loop"]
    digest = "0" * 64
    routes = [
        ("GET", "", None),
        ("POST", "", {"duration_s": 2.0}),
        ("POST", "/options", None),
        ("POST", "/change", {"bypassed": True}),
        ("POST", "/quote", {"idea": IDEA}),
        ("POST", "/takes", {"idea": IDEA, "digest": digest}),
        ("POST", f"/takes/{loop['active_take_id']}/choose", None),
        ("DELETE", "", None),
    ]
    monkeypatch.setattr(
        type(settings), "effect_groups_for", lambda _self, _user: True, raising=False
    )
    drafts, spent = world.drafts(), world.ledger()
    for method, path, body in routes:
        answer = http(world, method, path, body, user_id=uuid.uuid4())
        assert answer.status_code == 404, (method, path, answer.text)
    assert (world.drafts(), world.ledger()) == (drafts, spent)
    monkeypatch.setattr(settings, "generated_effects_enabled_ids", ["05"])
    assert refused(world, "POST", "/quote", {"idea": IDEA}) == (404, "unavailable")
    monkeypatch.setattr(type(settings), "effect_groups_for", lambda _self, _user: False)
    for method, path, body in routes:
        assert refused(world, method, path, body) == (404, "unavailable"), path
    world.features = phone.OLD_BUILD
    monkeypatch.setattr(type(settings), "effect_groups_for", lambda _self, _user: True)
    assert {http(world, *route).status_code for route in routes if route[1] != "/quote"} <= {
        404,
        426,
    }
