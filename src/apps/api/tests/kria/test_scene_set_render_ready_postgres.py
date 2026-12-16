"""KRI-1723: a scene set is offered after a render settles ready, on real Postgres.

Failure list (written before the code; each row is a test below):

  O1  the render's completion path enqueues one server open, only after the commit that writes
      the video's review (the task must find the video it was enqueued for); with the switch off
      or the creator off the list it enqueues nothing; a broker failure never fails the render.
  O2  a video that is not a phone Talking edit is ``not_offered``: nothing is written and nothing
      is logged as a failure.
  O3  a reply after the video (a review that names no rendered video) does not hide the video.
  O4  the creator speaks while the ideas are proposed: nothing is written.
"""

from __future__ import annotations

import asyncio

import pytest
import structlog
from sqlalchemy import select

from app.config import settings
from app.database import sync_session
from app.kria import scene_backend, scene_set
from app.models import CreationThreadEvent
from app.services.client_protocol import clear_request_context
from app.services.scene_set_backend import SceneSetBackend
from app.services.scene_set_open import open_server_set
from app.tasks import scene_sets
from app.tasks.kria_runtime import _observe_dispatched_execution
from tests.kria import scene_set_chain as chain
from tests.kria.test_render_review_admission_postgres import approve_publication
from tests.services.scene_harness import enable_scenes, require_test_database

require_test_database()

pytestmark = pytest.mark.usefixtures(
    "release_abandoned_db_connections", "exclusive_intent_review_ledger"
)


def _scene_events(thread_id) -> list[CreationThreadEvent]:  # noqa: ANN001
    with sync_session() as db:
        return list(
            db.scalars(
                select(CreationThreadEvent).where(
                    CreationThreadEvent.thread_id == thread_id,
                    CreationThreadEvent.event_type == scene_set.EVENT_TYPE,
                )
            )
        )


@pytest.fixture
def opens(monkeypatch):  # noqa: ANN001, ANN201
    """Records each enqueued open with what the database held at that instant."""
    calls: list[dict] = []

    def record(*, kwargs, queue, expires):  # noqa: ANN001, ANN202
        with sync_session() as db:
            seen = db.scalars(
                select(CreationThreadEvent.payload).where(
                    CreationThreadEvent.thread_id == kwargs["thread_id"],
                    CreationThreadEvent.event_type == "assistant_review",
                )
            ).all()
        calls.append({"thread_id": kwargs["thread_id"], "queue": queue, "reviews": seen})

    monkeypatch.setattr(scene_sets.open_server_scene_set, "apply_async", record)
    yield calls
    scene_backend.register_backend(None)
    clear_request_context()


@pytest.mark.asyncio
async def test_o1_o2_a_settled_render_offers_scenes_once_after_its_review_commits(
    monkeypatch, opens
):
    claim, thread_id, _job_id, _proof = await approve_publication(monkeypatch)
    enable_scenes(monkeypatch, "*")
    observed = await asyncio.to_thread(_observe_dispatched_execution, claim.execution_id)
    assert observed[0] == "completed"

    ((call,),) = [opens]
    assert (call["thread_id"], call["queue"]) == (str(thread_id), "agent-control")
    assert any(
        (review or {}).get("render_generation_id") == "synthetic-publication"
        for review in call["reviews"]
    ), "the open is enqueued after the review of this video is committed"

    scene_backend.register_backend(SceneSetBackend(client=chain.Replay()))
    with structlog.testing.capture_logs() as logs:
        assert open_server_set(thread_id) == "not_offered", "a guided story takes no scene"
    assert _scene_events(thread_id) == []
    assert not [entry for entry in logs if entry["log_level"] in ("warning", "error")]


@pytest.mark.asyncio
async def test_o1_switch_off_or_broker_down_never_touches_the_render(monkeypatch, opens):
    claim, _thread_id, _job_id, _proof = await approve_publication(monkeypatch)
    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    observed = await asyncio.to_thread(_observe_dispatched_execution, claim.execution_id)
    assert observed[0] == "completed" and opens == []

    claim, _thread_id, _job_id, _proof = await approve_publication(monkeypatch)
    enable_scenes(monkeypatch, "*")
    tried: list[dict] = []

    def broker_down(**kwargs):  # noqa: ANN003, ANN202
        tried.append(kwargs)
        raise ConnectionError("broker down")

    monkeypatch.setattr(scene_sets.open_server_scene_set, "apply_async", broker_down)
    observed = await asyncio.to_thread(_observe_dispatched_execution, claim.execution_id)
    assert observed[0] == "completed"
    assert len(tried) == 1, (
        "the enqueue reached the broker and its failure stayed out of the render"
    )


@pytest.fixture
def world(monkeypatch):  # noqa: ANN001, ANN201
    built = chain.seed(monkeypatch)
    yield built
    scene_backend.register_backend(None)
    clear_request_context()


def test_o3_a_reply_after_the_video_does_not_hide_it(world):
    chain.video_made(world)
    chain.video_made(world, generation="")
    assert open_server_set(world.thread_id) == "opened"
    set_id = str(scene_set.server_set_id(world.thread_id, chain.GENERATION))
    (event,) = _scene_events(world.thread_id)
    assert (event.payload["set_id"], event.payload["origin"]) == (set_id, "server")
    assert len(event.payload["scenes"]) == 4


def test_o5_a_database_error_writing_the_set_is_retried_and_offers_one_set(world, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.tasks import kria_runtime

    chain.video_made(world)
    real = kria_runtime._append_sync_event
    calls = []

    def lost_once(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("insert", {}, Exception("connection lost"))
        return real(*args, **kwargs)

    monkeypatch.setattr(kria_runtime, "_append_sync_event", lost_once)
    result = scene_sets.open_server_scene_set.apply(kwargs={"thread_id": str(world.thread_id)})
    assert result.get() == "opened" and len(calls) == 2
    assert len(_scene_events(world.thread_id)) == 1
    assert open_server_set(world.thread_id) == "exists"
    assert len(_scene_events(world.thread_id)) == 1


def test_o4_the_creator_speaks_while_the_ideas_are_proposed(world, monkeypatch):
    chain.video_made(world)
    real = world.replay.invoke

    def speaks_meanwhile(**kwargs):  # noqa: ANN003, ANN202
        answer = real(**kwargs)
        chain.creator_says(world, "make it shorter")
        return answer

    monkeypatch.setattr(world.replay, "invoke", speaks_meanwhile)
    assert open_server_set(world.thread_id) == "creator_moved_on"
    assert _scene_events(world.thread_id) == []
