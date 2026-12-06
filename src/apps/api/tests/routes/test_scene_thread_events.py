"""KRI-1709: generated scenes asked for, picked and made in the chat thread, through the real
routes on real Postgres.

Failure catalogue (written before the code; each row is a test below):

  F1  dark by default: flag off, creator not on the list, no maker registered, or a build below
      the protocol / without the `sceneSets` feature token: no route answers (404 or 426), nothing
      is written, the capability is false.
  F2  an old build never sees the event: it is left out of the thread read and the delta read
      even when another device caused it, and `scene_sets` is not public thread state.
  F3  nothing is spent before the creator picks: opening a set calls the proposer only, a
      generate on a row that was not picked is refused, a declined set makes nothing.
  F4  a double pick is one pick: the same answer again returns the set, a different answer after
      it is a 409 (also after the set is done), and a reordered answer is the same answer.
  F5  a duplicate open is one set: a second open of the same set id, racing or sequential, is the
      same ideas and does not call the proposer again; a racing duplicate that already proposed
      still writes one set.
  F6  a retry mid-making is the same attempt; a failed row retries alone with a NEW attempt id;
      a ready row, an unknown outcome and a row that is not failed are never made again.
  F7  a relaunch mid-making resumes: state read by fresh sessions is identical and repeating the
      generate route finds the same operation, with no second charge.
  F8  prompts: an empty edited prompt is the idea's own line, an oversized one is refused (422,
      never silently cut), an own prompt that is blank or too many rows is refused, and more
      scenes than the cap is refused.
  F9  an own prompt with no passage has no times and is made like any row (the maker places it).
  F10 a set whose proposer found nothing: the creator can still write their own, a server-opened
      set writes nothing.
  F11 undo: only a ready row can be undone, undoing twice undoes once, a failed undo leaves the
      row ready, and an undone row is never made again.
  F12 a creator's next turn is not rejected because scene progress moved the revision.
  F13 another creator's thread and unknown ids are a 404.
  F14 the server opens a set only in a quiet thread: no turn in flight, the creator has not
      spoken since the video, the video is still the newest, once per video.
  F15 a proposer that raises still writes the set, with no ideas, so the creator can describe
      her own, as a chat ask does (Emir, 2026-12-03); the same set id again returns that set and
      asks the proposer nothing. An item that cannot take a scene (``ScenesNotOffered``) is still
      a 502 and nothing is written. The server's own open still writes nothing (F14).
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import app.kria.scene_set as scene_set
import app.routes.creation_threads as threads_routes
import app.routes.scene_sets as routes
from app.auth import get_current_user
from app.config import settings
from app.database import AsyncSessionLocal, sync_session
from app.kria import scene_backend
from app.kria.runtime import read_delta
from app.kria.scene_backend import SceneMade
from app.main import app
from app.models import CreationThread, CreationThreadEvent, CreatorAgentTurn, User
from app.services.client_protocol import (
    SCENE_SETS_FEATURE,
    clear_request_context,
    set_client_features,
)
from app.services.creation_thread_titles import (
    conversation_revision_matches,
    conversation_revision_matches_sync,
)
from app.services.scene_ideas import SceneIdea, SceneIdeas
from app.services.scene_set_open import open_server_set
from tests.kria.test_runtime_postgres_integration import _seed_runtime_project
from tests.services.scene_harness import enable_scenes

PROTOCOL = settings.scene_set_min_client_protocol


def _idea(n: int, mode: str = "cover") -> SceneIdea:
    return SceneIdea(
        title=f"Scene {n}",
        shows=f"shows {n}",
        mode=mode,  # type: ignore[arg-type]
        quote=f"quote {n}",
        quote_start_s=10.0 + n,
        quote_end_s=11.0 + n,
        start_s=10.0 + n,
        length_s=3.0,
        sentence=n,
    )


FOUR = SceneIdeas(ideas=tuple(_idea(n, "segment" if n == 3 else "cover") for n in range(4)))


class Backend:
    """Stands in for the three real pieces behind the seam (proposer, scene asset, placement).

    Keyed on the event id like the real operation store: a second make with an id it has seen
    finds the first operation instead of making another."""

    def __init__(self) -> None:
        self.ideas = FOUR
        self.propose_calls: list[str] = []
        self.make_calls: list[dict] = []
        self.undo_calls: list[str] = []
        self.made: dict[uuid.UUID, str] = {}
        self.fail_first: set[str] = set()
        self.unknown: set[str] = set()
        self.stall_first: set[str] = set()
        self._stalled: set[uuid.UUID] = set()
        self.raise_on_propose = False
        self.not_offered = False
        self.undo_fails = False
        self.entered = threading.Event()
        self.release: threading.Event | None = None
        self.thread_id: uuid.UUID | None = None
        self.lock_probes = 0

    def propose_ideas(self, *, owner_id, item_id, request):  # noqa: ANN001, ANN201
        self.propose_calls.append(request)
        self.entered.set()
        if self.release is not None:
            assert self.release.wait(10), "the test never released the proposer"
        if self.not_offered:
            raise scene_backend.ScenesNotOffered("not_editable")
        if self.raise_on_propose:
            raise RuntimeError("proposer down")
        return self.ideas

    def _thread_is_unlocked(self) -> None:
        """A real backend edits the draft and reads the thread: it must not wait on a lock the
        route still holds, so the recorder takes the same lock without waiting."""
        if self.thread_id is None:
            return
        with sync_session() as db:
            db.execute(
                select(CreationThread.id)
                .where(CreationThread.id == self.thread_id)
                .with_for_update(nowait=True)
            )
            self.lock_probes += 1

    def make_scene(self, *, owner_id, item_id, spec, event_id):  # noqa: ANN001, ANN201
        self._thread_is_unlocked()
        self.make_calls.append({"spec": spec, "event_id": event_id})
        if event_id not in self.made:
            if spec.prompt in self.unknown:
                self.made[event_id] = "unknown"
            elif spec.prompt in self.fail_first:
                self.fail_first.discard(spec.prompt)
                self.made[event_id] = "failed"
            elif spec.prompt in self.stall_first:
                self.made[event_id] = "making"
            else:
                self.made[event_id] = "ready"
        elif self.made[event_id] == "making" and event_id not in self._stalled:
            self._stalled.add(event_id)
        elif self.made[event_id] == "making":
            self.made[event_id] = "ready"
        state = self.made[event_id]
        failure = {"failed": "provider_rejected", "unknown": "provider_outcome_unknown"}.get(state)
        placement = f"placement:{event_id}" if state == "ready" else None
        return SceneMade(state, event_id, placement, failure)  # type: ignore[arg-type]

    def choose_window(self, *, owner_id, item_id, taken, requested_s=None):  # noqa: ANN001, ANN201
        """Called under the route's thread lock by design (KRI-1731): it must not probe it. This
        fake has no take, so it books nothing and its make places own rows itself."""
        return None

    def undo_scene(self, *, owner_id, item_id, placement_id):  # noqa: ANN001, ANN201
        self._thread_is_unlocked()
        if self.undo_fails:
            raise RuntimeError("draft locked")
        self.undo_calls.append(placement_id)


@pytest.fixture(autouse=True)
def backend(monkeypatch):
    # Every account, and the full-screen video card a scene rides on (KRI-1731: the capability and
    # the routes read `generated_scenes_available`, not the account switch alone).
    enable_scenes(monkeypatch, "*")
    fake = Backend()
    scene_backend.register_backend(fake)
    set_client_features(SCENE_SETS_FEATURE)
    yield fake
    scene_backend.register_backend(None)
    clear_request_context()


@pytest.fixture
def seeded():
    user_id, thread_id, _session_id = _seed_runtime_project()
    with sync_session() as db:
        item_id = db.get(CreationThread, thread_id).active_plan_item_id
    scene_backend.backend().thread_id = thread_id
    return SimpleNamespace(user_id=user_id, thread_id=thread_id, item_id=item_id)


async def _call(seeded, handler, *args, protocol=PROTOCOL, user_id=None, thread_id=None):
    async with AsyncSessionLocal() as db:
        user = await db.get(User, user_id or seeded.user_id)
        return await handler(
            str(thread_id or seeded.thread_id),
            *args,
            user,
            db,
            native_client=True,
            client_protocol=protocol,
        )


async def _open(seeded, set_id, request="", **kw):
    body = routes.SceneSetOpen(set_id=set_id, request=request)
    return await _call(seeded, routes.open_scene_set, body, **kw)


async def _pick(seeded, set_id, picks=(), own=(), **kw):
    body = routes.ScenePickBody(
        picks=[routes.scene_set.ScenePick(scene_id=i, prompt=p) for i, p in picks],
        own=list(own),
    )
    return await _call(seeded, routes.pick_scenes, set_id, body, **kw)


async def _make(seeded, set_id, scene_id, **kw):
    return await _call(seeded, routes.make_scene, set_id, scene_id, **kw)


async def _undo(seeded, set_id, scene_id, **kw):
    return await _call(seeded, routes.undo_scene, set_id, scene_id, **kw)


def _ids(event) -> list[uuid.UUID]:
    return [uuid.UUID(s.id) for s in event.scenes]


def _events(seeded, *, set_id=None) -> list[CreationThreadEvent]:
    with sync_session() as db:
        rows = list(
            db.scalars(
                select(CreationThreadEvent)
                .where(
                    CreationThreadEvent.thread_id == seeded.thread_id,
                    CreationThreadEvent.event_type == scene_set.EVENT_TYPE,
                )
                .order_by(CreationThreadEvent.sequence)
            )
        )
        db.expunge_all()
    return [r for r in rows if set_id is None or r.payload["set_id"] == str(set_id)]


def _stored(seeded) -> dict:
    with sync_session() as db:
        return dict(db.get(CreationThread, seeded.thread_id).state or {}).get(
            scene_set.STATE_KEY, {}
        )


def _append(seeded, role, event_type, payload=None, content=None) -> None:
    with sync_session() as db:
        thread = db.get(CreationThread, seeded.thread_id)
        sequence = (
            db.scalar(
                select(func.max(CreationThreadEvent.sequence)).where(
                    CreationThreadEvent.thread_id == seeded.thread_id
                )
            )
            + 1
        )
        thread.revision = int(thread.revision) + 1
        db.add(
            CreationThreadEvent(
                thread_id=seeded.thread_id,
                sequence=sequence,
                revision=thread.revision,
                role=role,
                event_type=event_type,
                content=content,
                payload=payload,
            )
        )
        db.commit()


def _video_made(seeded, generation="gen-1") -> None:
    _append(seeded, "assistant", "assistant_review", {"render_generation_id": generation}, "Done")


async def _picked_set(seeded, backend, n=2):
    set_id = uuid.uuid4()
    opened = await _open(seeded, set_id)
    ids = _ids(opened)[:n]
    await _pick(seeded, set_id, picks=[(i, None) for i in ids])
    return set_id, ids


async def _read_events(seeded, protocol, features=frozenset({SCENE_SETS_FEATURE})):
    from app.services.client_protocol import set_client_protocol

    set_client_protocol(protocol)
    set_client_features(",".join(features))
    try:
        async with AsyncSessionLocal() as db:
            thread = await db.get(CreationThread, seeded.thread_id)
            out = await threads_routes._response(db, thread)
            delta = await read_delta(
                db,
                thread_id=seeded.thread_id,
                creator_id=seeded.user_id,
                after_sequence=-1,
                limit=200,
            )
        return (
            [e for e in out.events if e.event_type == scene_set.EVENT_TYPE],
            [e for e in delta.events if e.event_type == scene_set.EVENT_TYPE],
            out.state,
        )
    finally:
        clear_request_context()


# -- F1 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setup",
    ["flag_off", "not_on_list", "no_backend"],
)
async def test_f1_dark_means_no_route_answers_and_nothing_is_written(
    seeded, backend, monkeypatch, setup
):
    if setup == "flag_off":
        monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    elif setup == "not_on_list":
        monkeypatch.setattr(settings, "generated_scenes_user_ids", [str(uuid.uuid4())])
    else:
        scene_backend.register_backend(None)
    set_id, scene_id = uuid.uuid4(), uuid.uuid4()
    for call in (
        lambda: _open(seeded, set_id),
        lambda: _pick(seeded, set_id),
        lambda: _make(seeded, set_id, scene_id),
        lambda: _undo(seeded, set_id, scene_id),
    ):
        with pytest.raises(HTTPException) as refused:
            await call()
        assert refused.value.status_code == 404
    assert _events(seeded) == [] and _stored(seeded) == {}
    assert backend.propose_calls == [] and backend.make_calls == []
    assert scene_set.capability(seeded.user_id, True, PROTOCOL) is False


@pytest.mark.asyncio
async def test_f1_an_empty_allowlist_admits_nobody_and_a_listed_account_only_itself(
    seeded, backend, monkeypatch
):
    monkeypatch.setattr(settings, "generated_scenes_user_ids", [])
    assert scene_set.capability(seeded.user_id, True, PROTOCOL) is False
    monkeypatch.setattr(settings, "generated_scenes_user_ids", [str(seeded.user_id)])
    assert scene_set.capability(seeded.user_id, True, PROTOCOL) is True
    assert scene_set.capability(uuid.uuid4(), True, PROTOCOL) is False


@pytest.mark.asyncio
async def test_f1_a_build_below_the_protocol_or_without_the_card_is_told_to_update(seeded, backend):
    with pytest.raises(HTTPException) as low:
        await _open(seeded, uuid.uuid4(), protocol=PROTOCOL - 1)
    assert low.value.status_code == 426
    set_client_features("")
    with pytest.raises(HTTPException) as no_card:
        await _open(seeded, uuid.uuid4())
    assert no_card.value.status_code == 426
    assert _events(seeded) == [] and backend.propose_calls == []
    assert scene_set.capability(seeded.user_id, True, PROTOCOL) is False


# -- F2 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f2_an_old_build_never_sees_the_event_or_the_bookkeeping(seeded, backend):
    set_id, ids = await _picked_set(seeded, backend)
    for scene_id in ids:
        await _make(seeded, set_id, scene_id)
    assert _events(seeded, set_id=set_id)

    for protocol, features in (
        (PROTOCOL - 1, {SCENE_SETS_FEATURE}),
        (None, {SCENE_SETS_FEATURE}),
        (PROTOCOL, set()),
        (PROTOCOL, {"speakerSections"}),
    ):
        thread_events, delta_events, state = await _read_events(seeded, protocol, features)
        assert thread_events == [] and delta_events == []
        assert scene_set.STATE_KEY not in state
    thread_events, delta_events, state = await _read_events(seeded, PROTOCOL)
    assert len(thread_events) == len(delta_events) == len(_events(seeded))
    assert scene_set.STATE_KEY not in state, "server bookkeeping is not public thread state"


@pytest.mark.asyncio
async def test_f2_through_the_app_the_headers_decide(seeded, backend, monkeypatch):
    monkeypatch.setattr(settings, "mobile_jwt_secret", "offline")
    monkeypatch.setattr(settings, "kria_runtime_v2_enabled", True)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=seeded.user_id)

    def headers(protocol, features=SCENE_SETS_FEATURE):
        return {
            "Authorization": "Bearer offline",
            "X-Kria-Client-Protocol": str(protocol),
            "X-Kria-Client-Features": features,
        }

    base = f"/creation-threads/{seeded.thread_id}"
    try:
        with TestClient(app) as client:
            opened = client.post(
                f"{base}/scene-sets", json={"set_id": str(uuid.uuid4())}, headers=headers(PROTOCOL)
            )
            assert opened.status_code == 200 and opened.json()["phase"] == "ideas"
            for old in (headers(PROTOCOL - 1), headers(PROTOCOL, "")):
                refused = client.post(
                    f"{base}/scene-sets", json={"set_id": str(uuid.uuid4())}, headers=old
                )
                assert refused.status_code == 426

            def seen(request_headers):
                read = client.get(base, headers=request_headers)
                assert read.status_code == 200, read.text
                return [e for e in read.json()["events"] if e["event_type"] == "scene_set"]

            assert len(seen(headers(PROTOCOL))) == 1
            assert seen(headers(PROTOCOL - 1)) == []
            assert seen(headers(PROTOCOL, "")) == []
            caps = client.get("/creation-threads/capabilities", headers=headers(PROTOCOL)).json()
            assert caps["scene_sets"] is True
            old_caps = client.get(
                "/creation-threads/capabilities", headers=headers(PROTOCOL - 1)
            ).json()
            assert old_caps["scene_sets"] is False
    finally:
        app.dependency_overrides.clear()


# -- F3 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f3_nothing_is_made_before_the_creator_picks(seeded, backend):
    set_id = uuid.uuid4()
    opened = await _open(seeded, set_id, request="add a scene about the match")
    assert opened.phase == "ideas" and opened.origin == "creator"
    assert opened.request == "add a scene about the match"
    assert [s.state for s in opened.scenes] == ["idea"] * 4
    assert [s.prompt for s in opened.scenes] == [f"shows {n}" for n in range(4)]
    assert backend.propose_calls == ["add a scene about the match"]
    for scene_id in _ids(opened):
        with pytest.raises(HTTPException) as unpicked:
            await _make(seeded, set_id, scene_id)
        assert unpicked.value.status_code == 409
    assert backend.make_calls == []


@pytest.mark.asyncio
async def test_f3_not_now_is_an_answer_that_makes_nothing_and_survives(seeded, backend):
    set_id = uuid.uuid4()
    opened = await _open(seeded, set_id)
    declined = await _pick(seeded, set_id)
    assert declined.phase == "done" and declined.scene_ids == []
    assert [s.state for s in declined.scenes] == ["passed"] * 4
    assert (await _pick(seeded, set_id)) == declined
    with pytest.raises(HTTPException) as late:
        await _make(seeded, set_id, _ids(opened)[0])
    assert late.value.status_code == 409
    assert backend.make_calls == []


# -- F4 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f4_a_double_pick_is_one_pick_and_a_different_one_is_refused(seeded, backend):
    set_id = uuid.uuid4()
    opened = await _open(seeded, set_id)
    a, b, c, _d = _ids(opened)
    first = await _pick(seeded, set_id, picks=[(a, None), (b, "my edit")])
    again = await _pick(seeded, set_id, picks=[(b, "my edit"), (a, None)])
    assert again == first
    assert [s.state for s in first.scenes] == ["making", "making", "passed", "passed"]
    assert first.scenes[1].prompt == "my edit" and first.scenes[0].prompt == "shows 0"
    for different in ([(a, None)], [(a, None), (b, "other edit")], [(a, None), (c, None)]):
        with pytest.raises(HTTPException) as refused:
            await _pick(seeded, set_id, picks=different)
        assert refused.value.status_code == 409
    for scene_id in (a, b):
        await _make(seeded, set_id, scene_id)
    with pytest.raises(HTTPException) as after_done:
        await _pick(seeded, set_id, picks=[(c, None)])
    assert after_done.value.status_code == 409
    assert (await _pick(seeded, set_id, picks=[(a, None), (b, "my edit")])).phase == "done"
    assert len(backend.make_calls) == 2
    phases = [e.payload["phase"] for e in _events(seeded, set_id=set_id)]
    assert phases == ["ideas", "making", "making", "done"]


# -- F5 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f5_a_second_open_is_the_same_set_and_does_not_propose_again(seeded, backend):
    set_id = uuid.uuid4()
    first = await _open(seeded, set_id)
    backend.ideas = SceneIdeas(ideas=(_idea(9),))
    second = await _open(seeded, set_id, request="something else")
    assert second == first
    assert len(backend.propose_calls) == 1 and len(_events(seeded)) == 1


@pytest.mark.asyncio
async def test_f5_two_opens_racing_the_proposer_write_one_set_with_the_first_ideas(seeded, backend):
    set_id = uuid.uuid4()
    backend.release = threading.Event()
    one = asyncio.create_task(_open(seeded, set_id))
    two = asyncio.create_task(_open(seeded, set_id))
    await asyncio.get_running_loop().run_in_executor(None, backend.entered.wait, 10)
    await asyncio.sleep(0.3)
    backend.release.set()
    results = await asyncio.gather(one, two)
    assert results[0].scenes == results[1].scenes
    assert len(_events(seeded)) == 1 and len(_stored(seeded)) == 1


# -- F6 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f6_a_failed_scene_retries_alone_with_a_new_attempt(seeded, backend):
    backend.fail_first = {"shows 0"}
    set_id, (a, b) = await _picked_set(seeded, backend)
    failed = await _make(seeded, set_id, a)
    ready = await _make(seeded, set_id, b)
    assert [s.state for s in ready.scenes][:2] == ["failed", "ready"]
    assert ready.scenes[0].retryable is True and ready.scenes[0].error_code == "provider_rejected"
    assert failed.phase == "making" and ready.phase == "done", "a failed row keeps its retry"

    retried = await _make(seeded, set_id, a)
    assert retried.phase == "done" and retried.scene_ids == [str(a), str(b)]
    event_ids = [c["event_id"] for c in backend.make_calls]
    assert len(event_ids) == 3 and len(set(event_ids)) == 3, "the retry is a new attempt id"
    assert event_ids[2] == scene_set.attempt_event_id(str(set_id), str(a), 1)

    await _make(seeded, set_id, a)
    await _make(seeded, set_id, b)
    assert len(backend.make_calls) == 3, "a ready scene is never made again"


@pytest.mark.asyncio
async def test_f6_an_unknown_outcome_may_have_been_paid_and_is_never_retried(seeded, backend):
    backend.unknown = {"shows 0"}
    set_id, (a, _b) = await _picked_set(seeded, backend)
    unknown = await _make(seeded, set_id, a)
    assert unknown.scenes[0].state == "failed" and unknown.scenes[0].retryable is False
    with pytest.raises(HTTPException) as refused:
        await _make(seeded, set_id, a)
    assert refused.value.status_code == 409
    assert len(backend.make_calls) == 1


@pytest.mark.asyncio
async def test_f6_a_repeat_of_the_request_mid_making_is_the_same_attempt(seeded, backend):
    backend.stall_first = {"shows 0"}
    set_id, (a, _b) = await _picked_set(seeded, backend)
    first = await _make(seeded, set_id, a)
    repeat = await _make(seeded, set_id, a)
    assert first.scenes[0].state == repeat.scenes[0].state == "making"
    done = await _make(seeded, set_id, a)
    assert done.scenes[0].state == "ready"
    assert len({c["event_id"] for c in backend.make_calls}) == 1


# -- F7 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f7_a_relaunch_mid_making_reads_the_same_state_and_resumes_without_a_second_charge(
    seeded, backend
):
    backend.stall_first = {"shows 1"}
    set_id, (a, b) = await _picked_set(seeded, backend)
    await _make(seeded, set_id, a)
    await _make(seeded, set_id, b)
    before = _stored(seeded)
    after_relaunch = _stored(seeded)
    assert before == after_relaunch
    newest = _events(seeded, set_id=set_id)[-1].payload
    assert newest["phase"] == "making"
    assert [s["state"] for s in newest["scenes"][:2]] == ["ready", "making"]

    for scene in newest["scenes"]:
        if scene["state"] == "making":
            await _make(seeded, set_id, uuid.UUID(scene["id"]))
    final = _events(seeded, set_id=set_id)[-1].payload
    assert final["phase"] == "making", "the stalled operation settles on the next repeat"
    await _make(seeded, set_id, b)
    final = _events(seeded, set_id=set_id)[-1].payload
    assert final["phase"] == "done" and len(final["scene_ids"]) == 2
    assert len({c["event_id"] for c in backend.make_calls}) == 2, "no second operation was made"


# -- F8 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f8_prompts_are_cleaned_never_silently_cut_and_the_set_is_capped(seeded, backend):
    set_id = uuid.uuid4()
    opened = await _open(seeded, set_id)
    a, b, c, d = _ids(opened)
    with pytest.raises(ValueError):
        routes.ScenePickBody(picks=[routes.scene_set.ScenePick(scene_id=a, prompt="x" * 501)])
    with pytest.raises(ValueError):
        routes.ScenePickBody(own=["   "])
    with pytest.raises(ValueError):
        routes.ScenePickBody(own=["x" * 501])
    with pytest.raises(ValueError):
        routes.ScenePickBody(picks=[routes.scene_set.ScenePick(scene_id=a)] * 2)
    with pytest.raises(ValueError):
        routes.ScenePickBody(own=["one"] * 5)
    with pytest.raises(ValueError):
        routes.ScenePickBody(
            picks=[routes.scene_set.ScenePick(scene_id=i) for i in (a, b, c)], own=["one", "two"]
        )
    assert _events(seeded, set_id=set_id)[-1].payload["phase"] == "ideas"

    answered = await _pick(
        seeded, set_id, picks=[(a, "   "), (b, "  a   spaced\n prompt ")], own=[]
    )
    assert answered.scenes[0].prompt == "shows 0", "an emptied edit is the idea's own line"
    assert answered.scenes[1].prompt == "a spaced prompt"
    assert d == _ids(answered)[3] and answered.scenes[3].state == "passed"


@pytest.mark.asyncio
async def test_f8_the_biggest_allowed_answer_is_four_scenes_of_500_characters(seeded, backend):
    set_id = uuid.uuid4()
    await _open(seeded, set_id)
    answered = await _pick(seeded, set_id, own=["a" * 500] * 4)
    assert len(answered.scenes) == 8 and answered.scenes[-1].prompt == "a" * 500


# -- F9 ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f9_an_own_prompt_has_no_passage_and_is_made_like_any_scene(seeded, backend):
    set_id = uuid.uuid4()
    await _open(seeded, set_id)
    answered = await _pick(seeded, set_id, own=["the formation, 4-3-3, as a diagram"])
    own = answered.scenes[-1]
    assert own.own and own.state == "making" and own.mode == "cover"
    assert (own.quote, own.start_s, own.length_s) == ("", None, None)
    assert [s.state for s in answered.scenes[:4]] == ["passed"] * 4
    again = await _pick(seeded, set_id, own=["the formation, 4-3-3, as a diagram"])
    assert again == answered, "the own row id is derived, so the same answer is the same set"
    done = await _make(seeded, set_id, uuid.UUID(own.id))
    assert done.phase == "done" and done.scene_ids == [own.id]
    spec = backend.make_calls[0]["spec"]
    assert spec.own and spec.start_s is None and spec.prompt == own.prompt


# -- F10 -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f10_no_ideas_still_lets_the_creator_write_their_own(seeded, backend):
    backend.ideas = SceneIdeas(skipped="too_short")
    set_id = uuid.uuid4()
    opened = await _open(seeded, set_id)
    assert opened.phase == "ideas" and opened.scenes == [] and opened.skipped == "too_short"
    answered = await _pick(seeded, set_id, own=["a map of the route"])
    assert [s.state for s in answered.scenes] == ["making"]


@pytest.mark.asyncio
async def test_f15_a_proposer_that_raises_still_opens_a_set_she_can_describe_her_own_in(
    seeded, backend
):
    backend.raise_on_propose = True
    set_id = uuid.uuid4()
    opened = await _open(seeded, set_id, request="a map of our route")
    assert (opened.phase, opened.origin, opened.scenes) == ("ideas", "creator", [])
    assert opened.request == "a map of our route"
    assert [e.payload for e in _events(seeded, set_id=set_id)] == [opened.model_dump(mode="json")]
    backend.raise_on_propose = False
    assert await _open(seeded, set_id) == opened, "the same set id is that set"
    assert len(backend.propose_calls) == 1
    answered = await _pick(seeded, set_id, own=["a map of the route"])
    assert [(s.own, s.state) for s in answered.scenes] == [(True, "making")]


@pytest.mark.asyncio
async def test_f15_an_item_that_cannot_take_a_scene_is_still_refused(seeded, backend):
    backend.not_offered = True
    set_id = uuid.uuid4()
    with pytest.raises(HTTPException) as refused:
        await _open(seeded, set_id)
    assert refused.value.status_code == 502
    assert _events(seeded) == [] and _stored(seeded) == {}


# -- F11 -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f11_undo_takes_a_placed_scene_back_once(seeded, backend):
    set_id, (a, b) = await _picked_set(seeded, backend)
    with pytest.raises(HTTPException) as early:
        await _undo(seeded, set_id, a)
    assert early.value.status_code == 409
    done = await _make(seeded, set_id, a)
    await _make(seeded, set_id, b)
    placements = [s.placement_id for s in done.scenes[:2]]
    assert placements[0] and placements[0].startswith("placement:")

    undone = await _undo(seeded, set_id, a)
    assert [s.state for s in undone.scenes[:2]] == ["undone", "ready"]
    assert undone.scene_ids == [str(b)] and undone.phase == "done"
    assert (await _undo(seeded, set_id, a)) == undone
    assert backend.undo_calls == [placements[0]]

    assert (await _make(seeded, set_id, a)) == undone
    assert len(backend.make_calls) == 2, "an undone scene is never made again"


@pytest.mark.asyncio
async def test_f11_a_failed_undo_leaves_the_scene_ready_and_can_be_repeated(seeded, backend):
    set_id, (a, _b) = await _picked_set(seeded, backend)
    await _make(seeded, set_id, a)
    backend.undo_fails = True
    with pytest.raises(HTTPException) as down:
        await _undo(seeded, set_id, a)
    assert down.value.status_code == 502
    assert _events(seeded, set_id=set_id)[-1].payload["scenes"][0]["state"] == "ready"
    backend.undo_fails = False
    assert (await _undo(seeded, set_id, a)).scenes[0].state == "undone"


@pytest.mark.asyncio
async def test_f11_the_backend_runs_with_no_lock_held_on_the_thread(seeded, backend):
    backend.stall_first = {"shows 0"}
    set_id, (a, b) = await _picked_set(seeded, backend)
    await _make(seeded, set_id, a)
    await _make(seeded, set_id, a)
    await _make(seeded, set_id, b)
    await _undo(seeded, set_id, b)
    assert backend.lock_probes == 4


def test_f11_the_worker_task_module_imports_and_stays_dark_with_the_flag_off(monkeypatch):
    from app.tasks.scene_sets import enqueue_server_scene_set

    monkeypatch.setattr(settings, "generated_scenes_enabled", False)
    assert enqueue_server_scene_set(uuid.uuid4(), creator_id=uuid.uuid4()) is False


# -- F12 -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f12_scene_progress_does_not_reject_the_creators_next_turn(seeded, backend):
    async with AsyncSessionLocal() as db:
        expected = int((await db.get(CreationThread, seeded.thread_id)).revision)
    set_id, ids = await _picked_set(seeded, backend)
    for scene_id in ids:
        await _make(seeded, set_id, scene_id)
    async with AsyncSessionLocal() as db:
        thread = await db.get(CreationThread, seeded.thread_id)
        assert int(thread.revision) > expected + 1
        assert await conversation_revision_matches(db, thread, expected)
    with sync_session() as db:
        assert conversation_revision_matches_sync(
            db, db.get(CreationThread, seeded.thread_id), expected
        )
    _append(seeded, "user", "user_message", content="hello")
    async with AsyncSessionLocal() as db:
        assert not await conversation_revision_matches(
            db, await db.get(CreationThread, seeded.thread_id), expected
        )


# -- F13 -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f13_another_creators_thread_and_unknown_ids_are_not_found(seeded, backend):
    other_user, _other_thread, _ = _seed_runtime_project()
    set_id = uuid.uuid4()
    with pytest.raises(HTTPException) as foreign:
        await _open(seeded, set_id, user_id=other_user)
    assert foreign.value.status_code == 404 and backend.propose_calls == []

    opened = await _open(seeded, set_id)
    for call in (
        lambda: _pick(seeded, uuid.uuid4()),
        lambda: _make(seeded, uuid.uuid4(), uuid.uuid4()),
        lambda: _undo(seeded, uuid.uuid4(), uuid.uuid4()),
        lambda: _pick(seeded, set_id, picks=[(uuid.uuid4(), None)]),
        lambda: _make(seeded, set_id, uuid.uuid4()),
        lambda: _pick(seeded, set_id, user_id=other_user),
    ):
        with pytest.raises(HTTPException) as missing:
            await call()
        assert missing.value.status_code == 404
    assert (await _pick(seeded, set_id, picks=[(_ids(opened)[0], None)])).phase == "making"
    assert backend.make_calls == []


# -- F14 -----------------------------------------------------------------------------------


def test_f14_the_server_opens_one_set_per_video_in_a_quiet_thread(seeded, backend):
    assert open_server_set(seeded.thread_id) == "no_video"
    _video_made(seeded)
    assert open_server_set(seeded.thread_id) == "opened"
    assert open_server_set(seeded.thread_id) == "exists"
    assert backend.propose_calls == [""]
    [event] = _events(seeded)
    assert event.role == "assistant"
    assert event.payload["origin"] == "server" and event.payload["phase"] == "ideas"
    assert [s["state"] for s in event.payload["scenes"]] == ["idea"] * 4
    assert list(_stored(seeded)) == [event.payload["set_id"]]
    assert event.payload["set_id"] == str(scene_set.server_set_id(seeded.thread_id, "gen-1"))
    assert backend.make_calls == []

    _video_made(seeded, "gen-2")
    assert open_server_set(seeded.thread_id) == "opened"
    assert len(_events(seeded)) == 2


def test_f14_the_server_writes_nothing_when_the_creator_moved_on_or_a_turn_is_running(
    seeded, backend
):
    _video_made(seeded)
    _append(seeded, "user", "user_message", content="make it shorter")
    assert open_server_set(seeded.thread_id) == "creator_moved_on"
    assert backend.propose_calls == []

    _video_made(seeded, "gen-2")
    with sync_session() as db:
        source = db.scalar(
            select(CreationThreadEvent.id).where(
                CreationThreadEvent.thread_id == seeded.thread_id,
                CreationThreadEvent.event_type == "user_message",
            )
        )
        db.add(
            CreatorAgentTurn(
                thread_id=seeded.thread_id,
                source_event_id=source,
                client_event_id="turn-1",
                request_digest="d",
                status="planning",
            )
        )
        db.commit()
    assert open_server_set(seeded.thread_id) == "busy"
    assert _events(seeded) == [] and backend.propose_calls == []


def test_f14_the_server_stays_dark_with_the_flag_the_list_or_no_backend(
    seeded, backend, monkeypatch
):
    _video_made(seeded)
    monkeypatch.setattr(settings, "generated_scenes_user_ids", [])
    assert open_server_set(seeded.thread_id) == "off"
    monkeypatch.setattr(settings, "generated_scenes_user_ids", ["*"])
    scene_backend.register_backend(None)
    assert open_server_set(seeded.thread_id) == "off"
    assert _events(seeded) == []


def test_f14_a_set_with_no_ideas_is_not_written_by_the_server_and_a_proposer_error_is_quiet(
    seeded, backend
):
    _video_made(seeded)
    backend.ideas = SceneIdeas(skipped="no_speech")
    assert open_server_set(seeded.thread_id) == "no_ideas"
    backend.raise_on_propose = True
    assert open_server_set(seeded.thread_id) == "propose_failed"
    assert _events(seeded) == []
    backend.raise_on_propose = False
    backend.ideas = FOUR
    assert open_server_set(seeded.thread_id) == "opened"


def test_f14_a_creator_who_speaks_while_the_server_proposes_gets_no_set(seeded, backend):
    _video_made(seeded)
    original = backend.propose_ideas

    def speaking(**kw):  # noqa: ANN003
        result = original(**kw)
        _append(seeded, "user", "user_message", content="actually, redo it")
        return result

    backend.propose_ideas = speaking  # type: ignore[method-assign]
    assert open_server_set(seeded.thread_id) == "creator_moved_on"
    assert _events(seeded) == []


@pytest.mark.asyncio
async def test_f14_a_server_opened_set_is_picked_made_and_undone_like_any_other(seeded, backend):
    _video_made(seeded)
    assert open_server_set(seeded.thread_id) == "opened"
    [event] = _events(seeded)
    set_id = uuid.UUID(event.payload["set_id"])
    ids = [uuid.UUID(s["id"]) for s in event.payload["scenes"]]
    answered = await _pick(seeded, set_id, picks=[(ids[0], None), (ids[2], "my edit")])
    for scene_id in (ids[0], ids[2]):
        done = await _make(seeded, set_id, scene_id)
    assert done.phase == "done" and done.scene_ids == [str(ids[0]), str(ids[2])]
    assert answered.origin == "server"
    final = await _undo(seeded, set_id, ids[0])
    await _undo(seeded, set_id, ids[2])
    assert len(backend.undo_calls) == 2 and final.scene_ids == [str(ids[2])]
    assert [e.payload["phase"] for e in _events(seeded, set_id=set_id)] == [
        "ideas",
        "making",
        "making",
        "done",
        "done",
        "done",
    ]
