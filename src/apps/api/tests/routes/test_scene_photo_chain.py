"""Real photos in scenes, through the real routes on real Postgres (failure list S1-S11 in
``app/services/scene_photos.py``). Wikimedia is replayed (a recorded candidate and a JPEG); the
designer's provider is replayed; storage, Visuals and the render task are the real code.
"""

from __future__ import annotations

import copy
import io
import uuid
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import select

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import CreationThread, PlanItemAsset
from app.services import photo_options as wikimedia
from app.services import scene_photos
from app.services.client_protocol import clear_request_context
from app.services.scene_set_open import open_server_set
from tests.kria import scene_set_chain as chain
from tests.routes.test_scene_pictures import Renders, _made, _row
from tests.services.scene_harness import require_test_database

require_test_database()

IDEA = 0
IDEA_PROMPT = "A counter that climbs to 3 wins"
PHOTO_URL = "https://upload.wikimedia.org/wikipedia/commons/a/ab/Greenwood.jpg"


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1000, 1400), (180, 40, 40)).save(out, format="JPEG")
    return out.getvalue()


def _photo_answer() -> dict[str, Any]:
    """The designer's answer for the photo: the photo as the ground, a wash, the name on it."""
    return {
        "scene": {
            "version": 1,
            "duration_frames": 180,
            "background": {"type": "picture", "asset_id": "photo", "dim": 0.0, "zoom": 0.06},
            "nodes": [
                {
                    "id": "wash",
                    "type": "rect",
                    "x": 540,
                    "y": 960,
                    "width": 1080,
                    "height": 1920,
                    "fill": "#FFD400",
                    "opacity": 0.9,
                },
                {
                    "id": "head",
                    "type": "text",
                    "text": "3 in a row",
                    "font": "Inter",
                    "size": 200,
                    "color": "#0B1F4B",
                    "width": 900,
                    "max_lines": 1,
                    "x": 540,
                    "y": 500,
                    "on": "wash",
                },
            ],
        },
        "facts": [{"shown": "3", "source": "passage", "quote": "3 games in a row"}],
        "pictures": [],
    }


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    monkeypatch.setattr(settings, "scene_photos_enabled", True)
    built.replay.designs[IDEA_PROMPT] = _photo_answer()
    option = wikimedia.PhotoOption(
        id="Q1",
        thumb_url=PHOTO_URL,
        photo_url=PHOTO_URL,
        width=1000,
        height=1400,
        year=2024,
        entity="Q1",
    )
    built.fetched: list[str] = []

    def download(url: str) -> bytes:
        built.fetched.append(url)
        return _jpeg()

    monkeypatch.setattr(scene_photos, "candidates", lambda name, kind: [option])
    monkeypatch.setattr(scene_photos, "_download", download)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


def _tag_photo(world, scene_id) -> None:  # noqa: ANN001
    set_id = str(scene_set.server_set_id(world.thread_id, chain.GENERATION))
    with sync_session() as db:
        thread = db.get(CreationThread, world.thread_id, with_for_update=True)
        sets = copy.deepcopy(thread.state[scene_set.STATE_KEY])
        for row in sets[set_id]["scenes"]:
            if row["id"] == str(scene_id):
                row["photo"] = {"name": "Mason Greenwood", "kind": "person"}
        thread.state = {**thread.state, scene_set.STATE_KEY: sets}
        db.commit()


async def _picked(world):  # noqa: ANN001, ANN202
    chain.video_made(world)
    assert open_server_set(world.thread_id) == "opened"
    set_id = scene_set.server_set_id(world.thread_id, chain.GENERATION)
    opened = await chain.open_set(world, set_id)
    scene_id = opened.scenes[IDEA].id
    _tag_photo(world, scene_id)
    view = await chain.call(
        world,
        chain.routes.pick_scenes,
        set_id,
        scene_set.ScenePickBody(picks=[scene_set.ScenePick(scene_id=uuid.UUID(scene_id))]),
    )
    (row,) = (s for s in view.scenes if s.state == "making")
    return set_id, row


def _images(world) -> list[PlanItemAsset]:  # noqa: ANN001
    with sync_session() as db:
        rows = db.scalars(
            select(PlanItemAsset).where(
                PlanItemAsset.plan_item_id == world.item_id, PlanItemAsset.kind == "image"
            )
        ).all()
        for row in rows:
            db.expunge(row)
        return list(rows)


async def test_a_photo_idea_is_stored_offered_drawn_and_rendered_from_visuals(world):
    set_id, row = await _picked(world)
    renders = Renders()
    done = await _made(world, set_id, row.id, render=renders)

    assert done.state == "ready"
    (payload,) = world.replay.designer_payloads
    photo = payload["photo"]
    assert photo["id"] == "photo" and photo["shape"] == "portrait" and photo["name"]
    assert "asset_id" not in photo
    assert {s["id"] for s in payload["styles"]} >= {"photo-card", "photo-wash"}

    (stored,) = _images(world)
    assert stored.status == "ready" and stored.upload_content_type == "image/png"
    assert stored.analysis["source"] == "wikimedia" and stored.analysis["source_url"] == PHOTO_URL
    assert world.fetched == [PHOTO_URL]

    (render,) = renders.calls
    assert render["asset_ids"] == [str(stored.id)]
    assert render["bytes"][str(stored.id)][:8] == b"\x89PNG\r\n\x1a\n"


async def test_s8_try_again_on_the_same_photo_downloads_nothing_new(world):
    set_id, row = await _picked(world)
    await _made(world, set_id, row.id, render=Renders())
    first = scene_photos.fetch(world.user_id, world.item_id, "Mason Greenwood", "person")
    again = scene_photos.fetch(world.user_id, world.item_id, "Mason Greenwood", "person")
    assert first.asset_id == again.asset_id and len(_images(world)) == 1
    assert world.fetched == [PHOTO_URL]


async def test_s1_off_the_row_designs_without_a_photo_and_the_styles_stay_home(world, monkeypatch):
    monkeypatch.setattr(settings, "scene_photos_enabled", False)
    set_id, row = await _picked(world)
    world.replay.designs[IDEA_PROMPT] = chain.DESIGNS[IDEA_PROMPT]
    await chain.make(world, set_id, row.id)
    payload = world.replay.designer_payloads[-1]
    assert "photo" not in payload
    assert not {s["id"] for s in payload["styles"]} & {"photo-card", "photo-wash"}
    assert world.fetched == []


async def test_s4_a_photo_that_cannot_be_stored_fails_the_row_retryably_with_no_design(
    world, monkeypatch
):
    monkeypatch.setattr(scene_photos, "_download", lambda url: None)
    set_id, row = await _picked(world)
    view = await chain.make(world, set_id, row.id)
    failed = _row(view, row.id)
    assert failed.state == "failed" and failed.retryable
    assert world.replay.designer_payloads == [], "no paid design for a scene that lost its photo"
