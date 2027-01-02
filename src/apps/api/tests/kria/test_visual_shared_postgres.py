"""Short shots of a look in one request (rows J1 to J8 of docs/pipelines/visual-asks.md, written
before the code). fal and the models are fake; the routes, the worker's steps, the files, the
ledger, the draft and the Save are real."""

# ruff: noqa: F811 - the fixtures come from the suites of the looks and the checks
from __future__ import annotations

import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.config import settings
from app.database import sync_session
from app.models import PlanItemAsset
from app.pipeline import boundary_pictures
from app.services import fal_fake, visual_asks, visual_looks, visual_shared
from app.services.generated_media_consent import FOOTAGE_CONSENT_VERSION
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    footage,
    hers,
    ok,
    pin,
    save,
    slots,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import chat, consent, generated  # noqa: F401 - fixtures
from tests.kria.test_visual_asks_postgres import tap as tap_ask
from tests.kria.test_visual_asks_postgres import world as asks_world  # noqa: F401
from tests.kria.test_visual_checks_postgres import BAD, GOOD, Looker
from tests.kria.test_visual_ideas_postgres import _database, state  # noqa: F401 - fixtures
from tests.kria.test_visual_ideas_postgres import world as ideas_world  # noqa: F401
from tests.kria.test_visual_looks_postgres import (  # noqa: F401 - fixtures
    PAINT,
    call,
    drawn_all,
    finish,
    run,
    tap,
    wanted,
)
from tests.kria.test_visual_looks_postgres import world as looks_world  # noqa: F401
from tests.kria.test_visual_previews_postgres import world as previews_world  # noqa: F401
from tests.kria.test_visual_versions_postgres import stored  # noqa: F401
from tests.services.scene_harness import require_test_database

require_test_database()

pytestmark = pytest.mark.timeout(150)

# Where each shot starts in the ten seconds of footage, and how long it plays. The last one is at
# the end of the file, so its own two seconds start earlier (row J7).
SHOTS = ((0.0, 1.0), (5.0, 1.5), (9.2, 0.8))
SENT = (25, 37, 19)  # at 24 a second, each with one to spare where the file has it


@pytest.fixture
def world(looks_world, monkeypatch):  # noqa: ANN001, ANN201
    looker = Looker()
    monkeypatch.setattr(
        "app.agents._openai_vision.OpenAIVisionClient.invoke_images",
        lambda *args, **more: looker.invoke_images(*args, **more),
    )
    looks_world.looker = looker
    cut_to(looks_world, SHOTS)
    return looks_world


def cut_to(world: Any, shots: tuple[tuple[float, float], ...]) -> None:
    pin(world, durations=tuple(4.0 for _ in shots))
    kept = [
        {**row, "in_s": in_s, "duration_s": lasts}
        for row, (in_s, lasts) in zip(slots(world), shots, strict=True)
    ]
    save(world, timeline_slots=kept)


def ordered(world: Any, chat: Any) -> str:
    look_id = wanted(world, chat)
    drawn_all(world, ok(call(world, look_id)))
    ok(tap(world, look_id))
    return look_id


def greys(video: bytes) -> list[float]:
    """The mean video level of every frame."""
    with tempfile.NamedTemporaryFile(suffix=".mp4") as kept:
        kept.write(video)
        kept.flush()
        command = [
            *(
                "ffmpeg",
                "-v",
                "error",
                "-i",
                kept.name,
                "-vf",
                "scale=8:8:in_range=tv:out_range=tv",
            ),
            *("-f", "rawvideo", "-pix_fmt", "yuv420p", "-"),
        ]
        raw = subprocess.run(command, check=True, capture_output=True).stdout
    return [sum(raw[at : at + 64]) / 64 for at in range(0, len(raw), 96)]


def level(second: float) -> float:
    return 16 + second * 30 * 0.6


def turned(second: float) -> float:
    """What the fake model makes of it: its colors turned round."""
    return 255 - level(second)


def uploads(world: Any) -> list[bytes]:
    videos = [r for r in world.fake.requests if r.method == "PUT"]
    return [r.content for r in videos if r.content[4:8] == b"ftyp"]


def visuals(world: Any) -> list[PlanItemAsset]:
    """Of the clips in the video, in the order they play."""
    with sync_session() as db:
        rows = db.query(PlanItemAsset).filter_by(plan_item_id=world.edit.item_id).all()
    return [
        next(row for row in rows if str(row.id) in clip.source_asset_id)
        for clip in generated(save(world))
    ]


def test_j1_short_shots_go_out_together_and_come_back_as_their_own(world, chat):
    before = hers(save(world))
    look_id = ordered(world, chat)
    assert run(world) == ["made"]
    [sent] = world.fake.submits
    prompt = sent["payload"]["prompt"]
    assert prompt.startswith("Video 1 is 3 shots one after another, with hard cuts between them.")
    assert "shot 3 like Image 3" in prompt and prompt.endswith(PAINT["prompt"])
    assert len(sent["payload"]["reference_image_urls"]) == 3
    [video] = uploads(world)
    frames = greys(video)
    assert len(frames) == sum(SENT) == 81  # alone they were 147
    for at, (in_s, _) in zip((0, 25, 62), SHOTS, strict=True):
        assert frames[at] == pytest.approx(level(in_s), abs=3)
        assert frames[at + 12] == pytest.approx(level(in_s + 0.5), abs=3)
    [shared] = world.operations()
    assert shared.estimate_usd == Decimal("0.6750")

    done = finish(world, look_id)
    assert (done["state"], done["placed"], done["missing"]) == ("placed", 3, 0)
    result = save(world)
    assert hers(result) == before, "her footage is still under it"
    placed = generated(result)
    assert [clip.source_duration for clip in placed] == pytest.approx([1.0, 1.5, 0.8], abs=0.001)
    assert [clip.source_start for clip in placed] == [0, 0, 0]
    for asset, (in_s, lasts) in zip(visuals(world), SHOTS, strict=True):
        shown = greys(world_file(asset))
        for second in (0.0, lasts / 2, lasts - 1 / 30):
            assert shown[round(second * 30)] == pytest.approx(turned(in_s + second), abs=4)
    takes = [row for row in world.operations() if row.id != shared.id]
    assert [row.actual_usd for row in takes] == [0, 0, 0]
    assert sum(row.estimate_usd for row in world.operations()) == Decimal("0.6750")


def world_file(asset: PlanItemAsset) -> bytes:
    from app import storage  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as folder:
        local = Path(folder) / "clip.mp4"
        storage.download_generation_to_file(
            asset.gcs_path, str(local), generation=asset.gcs_generation
        )
        return local.read_bytes()


@pytest.mark.parametrize("moved", [-1, 2])
def test_j1_a_cut_that_moved_is_found(world, chat, monkeypatch, moved):
    """2 January 2027: two of five cuts came back one frame early."""
    real = fal_fake.fake_edited_clip

    def edited(source: Path) -> bytes:
        """The first cut ``moved`` by leaving frames of one shot out and holding the other."""
        held, cut = source.with_suffix(".moved.mp4"), SENT[0]
        before, after = (
            (f"trim=end_frame={cut + moved}", f"trim=start_frame={cut}")
            if moved < 0
            else (f"trim=end_frame={cut}", f"trim=start_frame={cut + moved}")
        )
        hold_first = f",tpad=stop_mode=clone:stop={moved}" if moved > 0 else ""
        hold_next = f",tpad=start_mode=clone:start={-moved}" if moved < 0 else ""
        graph = (
            f"[0:v]split[a][b];[a]{before},setpts=PTS-STARTPTS{hold_first}[c];"
            f"[b]{after},setpts=PTS-STARTPTS{hold_next}[d];[c][d]concat=n=2:v=1,fps=24[v]"
        )
        command = [
            *("ffmpeg", "-v", "error", "-f", "mp4", "-i", str(source), "-filter_complex", graph),
            *("-map", "[v]", "-c:v", "libx264", "-crf", "8", str(held)),
        ]
        subprocess.run(command, check=True)
        return real(held)

    monkeypatch.setattr(fal_fake, "fake_edited_clip", edited)
    look_id = ordered(world, chat)
    run(world)
    assert finish(world, look_id)["placed"] == 3
    first, second, _ = visuals(world)
    # Between two shots the picture jumps by about 70; the encodes blur a slow one by up to 5.
    assert greys(world_file(first))[29] == pytest.approx(turned(1.0), abs=10)
    assert greys(world_file(second))[0] == pytest.approx(turned(5.0), abs=10)


def test_j2_a_message_that_comes_twice_and_more_taps_buy_once(world, chat):
    look_id = ordered(world, chat)
    world.shots *= 2
    assert run(world) == ["made", "skipped"]
    look = ok(call(world, look_id))
    assert look["state"] == "making" and {ask["state"] for ask in look["asks"]} == {"making"}
    ok(tap(world, look_id, "9.00"))
    for ask in look["asks"]:  # row J3: on the card of its shot
        assert ok(tap_ask(world, ask["ask_id"], "0.90"))["state"] == "making"
    run(world)
    assert len(world.fake.submits) == len(world.operations()) == 1
    assert finish(world, look_id)["placed"] == 3
    ok(tap(world, look_id, "9.00"))
    run(world)
    assert len(world.fake.submits) == 1


def test_j4_j7_a_bad_shot_is_made_again_alone_from_its_own_footage(world, chat, monkeypatch):
    monkeypatch.setattr(settings, "visual_checks_enabled", True)
    monkeypatch.setattr(settings, "ai_openai_monthly_budget_usd", 100)
    monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 100)
    monkeypatch.setattr(visual_shared, "_CHECKS_AT_ONCE", 1)
    read, seen = boundary_pictures.read_frames, []

    def frames(video: Path, moments: list[float]) -> Any:
        found = read(video, moments)
        if len(found) == 3:  # not for a poster
            seen.append([float(frame.mean()) for frame in found])
        return found

    monkeypatch.setattr(boundary_pictures, "read_frames", frames)
    world.looker.answers = [GOOD, GOOD, BAD, GOOD]
    look_id = ordered(world, chat)
    run(world)
    assert finish(world, look_id)["placed"] == 3
    for before, after in zip(seen[::2], seen[1::2], strict=True):
        # The same moments of the shot, whose colors are turned round.
        assert [b + a for b, a in zip(before, after, strict=True)] == pytest.approx(
            [255] * 3, abs=8
        )
    assert len(world.looker.calls) == 4
    together, alone = world.fake.submits
    assert alone["payload"]["prompt"].startswith("Change Video 1 so that it looks like Image 1: ")
    assert BAD["again"] in alone["payload"]["prompt"]
    assert len(alone["payload"]["reference_image_urls"]) == 1
    again = greys(uploads(world)[-1])
    assert len(again) == 49 and again[-1] == pytest.approx(level(10.0), abs=4)
    *_, third = generated(save(world))
    remade = max(world.operations(), key=lambda row: row.created_at)
    assert str(remade.asset_id) in third.source_asset_id
    assert third.source_start == pytest.approx(49 / 24 - 0.8, abs=0.05)


def test_j5_when_it_fails_the_next_tap_makes_them_one_by_one(world, chat):
    look_id = ordered(world, chat)
    world.fake.submit_behaviour = "http_422"
    run(world)
    failed = finish(world, look_id)
    assert (failed["state"], failed["missing"]) == ("failed", 3)
    world.fake.submit_behaviour = "accept"
    ok(tap(world, look_id))
    assert run(world) == ["made"] * 3
    assert len(world.fake.submits) == 4
    assert finish(world, look_id)["placed"] == 3


def test_j6_a_shot_that_is_gone_leaves_the_others_together(world, chat):
    look_id = ordered(world, chat)
    kept = slots(world)
    save(world, timeline_slots=[kept[0], kept[2]])
    assert sorted(run(world)) == ["made", "refused"]
    [sent] = world.fake.submits
    assert sent["payload"]["prompt"].startswith("Video 1 is 2 shots")
    done = finish(world, look_id)
    assert (done["state"], done["placed"], done["shots"]) == ("placed", 2, 2)


def test_j6_shots_wait_for_their_pictures_and_go_without_the_one_that_never_comes(world, chat):
    look_id = wanted(world, chat)
    first = ok(call(world, look_id))["asks"][0]["ask_id"]
    ok(tap(world, look_id))
    assert run(world) == ["waits"]
    assert len(world.shots) == 1 and len(world.shots[0][3]) == 3
    world.shots[:] = [(*order[:5], visual_looks._WAITS) for order in world.shots]
    assert run(world) == ["made"] * 3, "without pictures each is made alone, from its words"
    assert first and len(world.fake.submits) == 3


def test_j8_together_they_keep_the_notice_with_five_seconds(world, chat, monkeypatch):
    monkeypatch.setattr(settings, "ai_fal_max_request_usd", 3.0)
    cut_to(world, ((0.0, 1.9), (3.0, 1.9), (6.0, 1.9), (1.0, 1.0)))
    consent(world, FOOTAGE_CONSENT_VERSION)
    ordered(world, chat)
    told = run(world)
    assert told == ["made", "made"]
    assert [len(greys(video)) for video in uploads(world)] == [97, 73]
    assert visual_asks.SHARED in world.operations()[0].request_metadata
