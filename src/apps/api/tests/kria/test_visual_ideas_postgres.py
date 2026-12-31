"""Kria's own ideas for the pictures of a Montage, through the routes the phone calls.

The model that looks and the one that makes clips are fake; the rest is real. The failures are rows
I1 to I11 of docs/pipelines/visual-asks.md, written before the code.
"""

from __future__ import annotations

import io
import json
import re
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from google.api_core.exceptions import NotFound
from PIL import Image

from app import storage
from app.agents import _openai_vision as vision
from app.agents._runtime import TransientError
from app.config import settings
from app.database import sync_session
from app.models import CreationThread, PlanItem, PlanItemAsset
from app.pipeline import boundary_pictures
from app.services import scene_clips, visual_ideas
from tests.fixtures import transition_clips as drawn
from tests.kria.test_illustrated_intro_postgres import (  # noqa: F401 - fixtures
    footage,
    ok,
    pin,
    refused,
    save,
)
from tests.kria.test_illustrated_intro_postgres import world as intro_world  # noqa: F401
from tests.kria.test_visual_asks_postgres import call, finish, generated, tap, with_photo
from tests.kria.test_visual_asks_postgres import world as asks_world  # noqa: F401
from tests.services.scene_harness import require_test_database

pytestmark = [pytest.mark.timeout(120), pytest.mark.usefixtures("_database")]

WHALE = {
    **{"shot_id": "2", "kind": "change_clip", "title": "A whale by the boat"},
    **{"line": "A whale rises next to the boat.", "why": "The water beside it is empty."},
    "prompt": "In Video 1, a humpback whale rises slowly beside the small boat, taller than its "
    "mast, water running off its dark skin in soft overcast light.",
}
PLANE = {
    **{"shot_id": "1", "kind": "new_clip", "title": "From the plane"},
    **{"line": "The city from the plane window.", "why": "Nobody filmed the arrival."},
    "prompt": "A plane window seat at golden hour. Below the wing, the red roofs of an old river "
    "city slide by. Handheld, natural light, warm colour.",
}


@pytest.fixture(scope="module")
def _database():
    require_test_database()


class Looker:
    """The model that looks. ``answer`` is what it writes; every request is kept."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer: list[dict[str, Any]] = [WHALE, PLANE]
        self.raw: str | None = None
        self.fails: Exception | None = None

    def invoke_images(self, _client, prompt, frames, schema, **_):  # noqa: ANN001, ANN201
        self.calls.append({"prompt": prompt, "frames": frames})
        if self.fails:
            raise self.fails
        return vision.VisionResult(
            raw_text=self.raw or json.dumps({"schema_version": 1, "ideas": self.answer}),
            response_id=f"resp_{len(self.calls)}",
            status="completed",
            usage=vision.VisionUsage(input_tokens=6000, output_tokens=900),
            model_used=vision.VISION_MODEL,
        )

    def shots(self) -> list[dict[str, Any]]:
        return [
            json.loads(row) for row in re.findall(r'^{"id".*}$', self.calls[-1]["prompt"], re.M)
        ]

    def tiles(self) -> list[np.ndarray]:
        """The shots as sent, without their numbers, for portrait pictures."""
        found = []
        for jpeg in self.calls[-1]["frames"]:
            sheet = np.asarray(Image.open(io.BytesIO(jpeg)))[visual_ideas._STRIP :]
            step = 432 + visual_ideas._GUTTER
            found += [sheet[:, at : at + 432] for at in range(0, sheet.shape[1], step)]
        return found


@pytest.fixture
def world(asks_world, monkeypatch):  # noqa: ANN001, ANN201, F811
    looker = Looker()
    monkeypatch.setattr(
        vision.OpenAIVisionClient,
        "invoke_images",
        lambda *args, **kw: looker.invoke_images(*args, **kw),
    )
    monkeypatch.setattr(settings, "ai_openai_monthly_budget_usd", 100)
    monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 100)
    asks_world.looker = looker
    pin(asks_world)
    return asks_world


def look(world: Any, **body: Any) -> Any:
    return world.http(
        "POST",
        f"/plan-items/{world.edit.item_id}/visual-ideas",
        json=body,
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )


def pick(world: Any, idea: dict[str, Any]) -> Any:
    return world.http(
        "POST",
        f"/plan-items/{world.edit.item_id}/visual-ideas/{idea['id']}/ask",
        headers={"X-Kria-Client-Protocol": str(world.protocol)},
    )


def titles(answer: dict[str, Any]) -> list[str]:
    return [idea["title"] for idea in answer["ideas"]]


def state(world: Any) -> dict[str, Any]:
    with sync_session() as db:
        return db.get(CreationThread, world.edit.thread_id).state or {}


def test_i1_ideas_need_no_words_and_only_make_buys(world):
    found = ok(look(world))
    assert found["code"] == "visual_ideas" and titles(found) == [WHALE["title"], PLANE["title"]]
    whale = found["ideas"][0]
    assert (whale["start_s"], whale["covers_s"], whale["why"]) == (4.0, 4.0, WHALE["why"])
    assert "prompt" not in whale and not any("usd" in key for key in whale)
    asked = ok(pick(world, whale))
    assert (asked["state"], asked["request"], asked["ask_id"]) == (
        *("offered", WHALE["title"]),
        whale["id"],
    )
    assert world.fake.submits == [] and world.operations() == []

    assert ok(tap(world, whale["id"]))["state"] == "making"
    assert finish(world, whale["id"])["state"] == "placed"
    [sent] = world.fake.submits
    assert sent["payload"]["prompt"].startswith(WHALE["prompt"])
    assert "faces" in sent["payload"]["prompt"] and "no added text" in sent["payload"]["prompt"]
    [clip] = generated(save(world))
    assert (clip.timeline_start, clip.source_duration) == (4.0, 4.0)


def test_i1_a_video_without_a_name_is_not_about_its_placeholder(world):
    with sync_session() as db:
        item = db.get(PlanItem, world.edit.item_id)
        item.idea, item.theme = "Untitled video", "A match day in Linz"
        db.get(CreationThread, world.edit.thread_id).title = "Untitled video"
        db.commit()
    ok(look(world))
    [call] = world.looker.calls
    assert "A match day in Linz" in call["prompt"] and "Untitled video" not in call["prompt"]


def test_i2_each_shot_is_sent_once_with_its_number_and_as_it_shows(world):
    with_photo(world, drawn.heic("lamp"))
    ok(look(world))
    shots, tiles = world.looker.shots(), world.looker.tiles()
    assert [(shot["id"], shot["photo"]) for shot in shots] == [
        *(("1", False), ("2", True)),
        ("3", False),
    ]
    assert len(tiles) == 3
    lamp = np.asarray(Image.fromarray(drawn.scene("lamp", drawn.PORTRAIT)).resize((432, 768)))
    assert np.abs(tiles[1].astype(int) - lamp).mean() < 8
    # The footage's brightness names its frame: the middle of a clip that starts one second in.
    assert abs(tiles[0].mean() - (16 + 90 * 0.6 - 16) * 255 / 219) < 6


@pytest.mark.parametrize("answer", [[WHALE], []])
def test_i3_the_same_video_is_looked_at_once(world, answer):
    world.looker.answer = answer
    first = ok(look(world))
    assert first["code"] == ("visual_ideas" if answer else "visual_no_ideas")
    assert ok(look(world)) == first
    assert len(world.looker.calls) == 1
    ok(look(world, another=True))
    assert len(world.looker.calls) == 2
    assert not answer or WHALE["line"] in world.looker.calls[1]["prompt"]


def test_i3_a_video_is_not_looked_at_without_end(world, monkeypatch):
    monkeypatch.setattr(visual_ideas, "MAX_PAID_LOOKS", 1)
    ok(look(world))
    assert ok(look(world, another=True))["code"] == "ideas_limit"
    assert len(world.looker.calls) == 1


def test_i4_an_idea_is_gone_with_its_shot(world):
    [whale, plane] = ok(look(world))["ideas"]
    pin(world, source_starts=(1.0, 3.0, 1.0))
    world.looker.answer = []
    assert titles(ok(look(world))) == [PLANE["title"]]
    assert refused(pick(world, whale)) == "idea_gone"
    assert ok(pick(world, plane))["state"] == "offered"
    other = {"id": str(uuid.uuid4())}
    assert refused(pick(world, other)) == "idea_gone"


def test_i4_no_idea_for_a_shot_that_already_has_a_made_clip(world):
    whale = ok(look(world))["ideas"][0]
    ok(pick(world, whale))
    ok(tap(world, whale["id"]))
    finish(world, whale["id"])
    assert titles(ok(look(world))) == [PLANE["title"]]
    ok(look(world, another=True))
    assert len(world.looker.shots()) == 2
    ok(call(world, whale["id"], method="DELETE"))
    assert WHALE["title"] in titles(ok(look(world)))


def test_i5_a_photo_that_does_not_open_is_left_out(world):
    with_photo(world, b"not a picture")
    assert ok(look(world))["ideas"]
    assert len(world.looker.shots()) == len(world.looker.tiles()) == 2


def test_i6_only_ideas_kria_can_carry_out_are_shown(world):
    world.looker.answer = [
        {**WHALE, "shot_id": "2"},
        {**PLANE, "shot_id": "2"},
        {**WHALE, "shot_id": "3", "prompt": WHALE["prompt"] + " A golden title floats above."},
        {**WHALE, "shot_id": "1", "line": " "},
    ]
    assert titles(ok(look(world))) == [WHALE["title"]]


@pytest.mark.parametrize("raw", ["{", '{"schema_version": 1, "ideas": [{}]}'])
def test_i6_a_broken_reply_is_no_answer(world, raw):
    world.looker.raw = raw
    assert ok(look(world))["code"] == "ideas_unavailable"


def test_i7_a_wish_reaches_the_model_and_comes_first(world):
    ok(look(world))
    world.looker.answer = [{**WHALE, "shot_id": "3", "title": "Snow on the roofs"}]
    found = ok(look(world, wish="snow on the roofs please"))
    assert "snow on the roofs please" in world.looker.calls[-1]["prompt"]
    assert titles(found) == ["Snow on the roofs", WHALE["title"], PLANE["title"]]


@pytest.mark.parametrize("why", ["no_budget", "model_down", "nothing"])
def test_i7_a_wish_works_without_the_model(world, monkeypatch, why):
    if why == "no_budget":
        monkeypatch.setattr(settings, "ai_openai_transition_ideas_budget_usd", 0)
        assert ok(look(world))["code"] == "ideas_unavailable"
    elif why == "model_down":
        world.looker.fails = TransientError("down")
    else:
        world.looker.answer = []
    wish = "make the whole street underwater with fish"
    [mine] = ok(look(world, wish=wish))["ideas"]
    assert (mine["kind"], mine["line"]) == ("change_clip", wish)
    assert ok(pick(world, mine))["request"] == wish
    ok(tap(world, mine["id"]))
    assert world.fake.submits[0]["payload"]["prompt"].startswith(wish)
    assert refused(look(world, wish="put a title on it")) == "ask_no_words"


def test_i8_a_closed_switch_gets_nothing_and_the_chat_hides_the_prompts(world, monkeypatch):
    whale = ok(look(world))["ideas"][0]
    ok(pick(world, whale))
    headers = {"X-Kria-Client-Protocol": str(world.protocol)}
    shown = world.http("GET", f"/creation-threads/{world.edit.thread_id}", headers=headers)
    assert shown.status_code == 200 and WHALE["prompt"][:40] not in shown.text
    monkeypatch.setattr(settings, "visual_asks_user_ids", [])
    assert refused(look(world)) == "ask_unavailable"
    assert refused(pick(world, whale)) == "ask_unavailable"
    assert len(world.looker.calls) == 1


def test_i9_picking_an_idea_twice_is_one_ask(world):
    whale = ok(look(world))["ideas"][0]
    assert ok(pick(world, whale)) == ok(pick(world, whale))
    assert len(state(world)["visual_asks"]) == 1
    assert [idea["asked"] for idea in ok(look(world))["ideas"]] == [True, False]


def with_preview(world: Any, monkeypatch: Any, preview: bytes | None) -> tuple[str, list[str]]:
    """A photo with the small JPEG the upload made of it, written again since, so that the row
    names a generation that is gone. The photo's path, and every path fetched from now on."""
    photo = with_photo(world, drawn.heic("lamp"))
    with sync_session() as db:
        asset = db.get(PlanItemAsset, uuid.UUID(photo))
        asset.preview_gcs_path = small_copy = f"{asset.gcs_path}.preview.jpg"
        asset.preview_gcs_generation = "122"
        original = asset.gcs_path
        db.commit()
    paths: list[str] = []
    exact = storage.download_generation_to_file

    def pinned(path: str, local: str, *, generation: str, **kw: Any) -> None:
        paths.append(path)
        if path == small_copy:
            raise NotFound("that generation is gone")
        exact(path, local, generation=generation, **kw)

    def newest(path: str, local: str, **_kw: Any) -> None:
        paths.append(path)
        if path != small_copy or preview is None:
            raise NotFound(path)
        Path(local).write_bytes(preview)

    monkeypatch.setattr(storage, "download_generation_to_file", pinned)
    monkeypatch.setattr(storage, "download_to_file", newest)
    return original, paths


def small(kind: str) -> bytes:
    out = io.BytesIO()
    Image.fromarray(drawn.scene(kind, (270, 480))).save(out, format="JPEG", quality=85)
    return out.getvalue()


def test_i10_looking_reads_small_copies_and_never_decodes_a_whole_clip(world, monkeypatch):
    """LASK vlog, 30 December: a second look a few minutes later took 100 seconds."""
    original, paths = with_preview(world, monkeypatch, small("lamp"))

    def whole(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("a look decoded a whole clip")

    monkeypatch.setattr(boundary_pictures, "_probe", whole)
    ok(look(world))
    assert original not in paths and f"{original}.preview.jpg" in paths
    lamp = np.asarray(Image.fromarray(drawn.scene("lamp", drawn.PORTRAIT)).resize((432, 768)))
    assert np.abs(world.looker.tiles()[1].astype(int) - lamp).mean() < 8


@pytest.mark.parametrize("copy", [None, b"half a jpeg"], ids=["gone", "damaged"])
def test_i10_a_photo_whose_small_copy_is_no_use_is_opened_itself(world, monkeypatch, copy):
    original, paths = with_preview(world, monkeypatch, copy)
    ok(look(world))
    assert original in paths and len(world.looker.tiles()) == 3


def test_i10_a_quick_read_shows_the_same_frames(tmp_path, footage):  # noqa: F811
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(footage)
    seconds = [9.9, 1.0, 1.1, 4.0, 9.97, 0.0]
    quick = boundary_pictures.glance(clip, seconds)
    exact = boundary_pictures.read_frames(clip, seconds)
    for one, other in zip(quick, exact, strict=True):
        assert one.shape == other.shape
        assert abs(float(one.mean()) - float(other.mean())) < 1.5  # two frames of the footage
    assert boundary_pictures.glance(clip, [10.2])[0].shape == exact[0].shape


def test_i11_a_scene_kria_made_gets_no_idea(world, monkeypatch):
    monkeypatch.setattr(scene_clips, "scene_sources", lambda _variant: {"clip-0": 4.0})
    world.looker.answer = []
    ok(look(world))
    assert len(world.looker.shots()) == 2
