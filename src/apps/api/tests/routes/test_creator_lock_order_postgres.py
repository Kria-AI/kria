"""Two requests of one creator never block each other (KRI-1865).

Every path that writes a creator's rows locks the creator first (``app.db_locks.lock_creator``),
then her media lock, then her posts. Each pair test runs two real requests on real Postgres. The
first is stopped just before one of its statements, holding the locks it took so far, while the
second runs until it waits for a lock (or ends); then the first goes on. Each pair runs in both
orders. Before KRI-1865 every pair here deadlocked (Postgres ended one side after a second),
except the story idea against the taste reset: that one shows why the photo-story routes had to
change with the routes.

The media lock is also taken by the database itself: a trigger takes it on every write to a post
row (migration 0103). So a path that takes the media lock before the creator deadlocks with every
path that locks the creator and then writes a post.

Ways this could fail, written before the fix (each names the tests that would see it):

F1  A route locks a post row (or the media lock) before the creator: the pair deadlocks.
    All pair tests.
F2  The creator lock is taken only on some branches (with learning on): the order depends on a
    flag. ``test_these_routes_lock_the_creator_first`` runs with learning off.
F3  The creator lock comes after an earlier lock in the route. Same test: it checks the first
    lock the route takes.
F4  One path takes the media lock before the creator and another after it. Account deletion and
    the photo-story routes against a chat message and against the routes above.
F5  The creator lock blocks foreign-key checks (FOR UPDATE instead of FOR NO KEY UPDATE).
    ``test_these_routes_lock_the_creator_first`` checks the mode.
F6  A route that locks the creator FOR UPDATE again later (learning) cannot upgrade its own lock
    while the other request waits for it. The learning pairs stop the route right there.
F7  The wait helper misses a request that waits for an advisory lock, so a pair never
    interleaves. ``_wait_until_blocked`` counts advisory waits, except the one tests take to
    have the database to themselves.
F8  The stop point is never reached, or the second request never waits for the first: the pair
    proves nothing. ``_interleave`` checks the first, each test the second.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.cli.verify_cutaways import DATABASE_LOCK
from app.config import settings
from app.database import engine, sync_engine
from app.models import CreationThread, MediaCollection, MediaCollectionStory, PlanItem, User
from tests.services import test_fal_video_jobs_postgres as fal

# The fal world: a creator with one post, a fake fal, no network, one test at a time on the
# database.
clip, no_real_network, own_database, world = (
    fal.clip,
    fal.no_real_network,
    fal.own_database,
    fal.world,
)

_ADVISORY_HI, _ADVISORY_LO = (DATABASE_LOCK >> 32) & 0xFFFFFFFF, DATABASE_LOCK & 0xFFFFFFFF


def _wait_until_blocked(*, or_ended: threading.Thread) -> bool:
    """Until a connection waits for a lock another one holds (True), or until ``or_ended`` is done
    (False). A wait for an advisory lock counts, except for the one tests take to have the
    database to themselves (``own_database``)."""
    query = text(
        "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
        "WHERE a.datname = current_database() AND NOT l.granted AND NOT ("
        "l.locktype = 'advisory' AND l.objsubid = 1 "
        "AND l.classid::bigint = :hi AND l.objid::bigint = :lo)"
    )
    with sync_engine.connect() as connection:
        for _ in range(1000):
            if not or_ended.is_alive():
                return False
            if connection.execute(query, {"hi": _ADVISORY_HI, "lo": _ADVISORY_LO}).scalar_one():
                return True
            connection.rollback()
            threading.Event().wait(0.01)
    raise AssertionError("nothing waits for a lock and the other request is still running")


def _interleave(first: Callable[[], object], stop_at: str, second: Callable[[], object]):
    """Run ``first`` until it is about to run a statement matching ``stop_at``; there, run
    ``second`` until it waits for a lock or ends, then let ``first`` go on. Returns what each one
    returned or raised, and whether ``second`` had to wait (F8: the two really overlapped).

    An account deletion stopped first holds only its account lock once fixed, so the other
    request runs to its end; every other order makes the second request wait for the first."""
    outcomes: dict[str, object] = {}
    parked, guard, waited = threading.Event(), threading.Lock(), []

    def capture(name, run):
        def target():
            try:
                outcomes[name] = run()
            except Exception as exc:  # noqa: BLE001 - the test reads it
                outcomes[name] = exc

        return threading.Thread(target=target, name=name)

    other = capture("second", second)

    def stop(_connection, _cursor, statement, *_rest):
        with guard:
            if parked.is_set() or not re.search(stop_at, statement, re.DOTALL):
                return
            parked.set()
        other.start()
        waited.append(_wait_until_blocked(or_ended=other))

    one = capture("first", first)
    engines = (engine.sync_engine, sync_engine)
    for each in engines:
        event.listen(each, "before_cursor_execute", stop)
    try:
        one.start()
        one.join(timeout=25)
        if other.ident is not None:
            other.join(timeout=25)
    finally:
        for each in engines:
            event.remove(each, "before_cursor_execute", stop)
    assert parked.is_set(), f"the first request never reached {stop_at!r}: {outcomes}"
    assert not one.is_alive() and not other.is_alive(), "a request is still waiting"
    return outcomes["first"], outcomes["second"], waited == [True]


def _answer(outcome) -> object:
    """A status code, or what a deadlock looks like from the side Postgres ended."""
    if isinstance(outcome, DBAPIError):
        return f"SQLSTATE {getattr(outcome.orig, 'sqlstate', None) or outcome.orig!r}"
    if isinstance(outcome, Exception):
        return f"{type(outcome).__name__}: {outcome}"
    if hasattr(outcome, "status_code"):
        if outcome.status_code == 409:
            return f"409 {outcome.text}"
        return outcome.status_code
    return outcome


@pytest.fixture
def her(world, monkeypatch):
    """Her requests, signed in, from the iPhone app. ``her.learning`` turns on edit learning,
    which makes the learning routes lock her row again late.

    Each request runs on its own event loop, and an asyncpg connection works only on the loop
    that opened it, so two requests at once must not share pooled connections."""
    from app.auth import get_current_user, is_native_client, kria_client_protocol
    from app.main import app

    pooled = engine.sync_engine.pool
    monkeypatch.setattr(
        engine.sync_engine,
        "pool",
        NullPool(
            pooled._creator,
            recycle=pooled._recycle,
            echo=pooled.echo,
            reset_on_return=pooled._reset_on_return,
            pre_ping=pooled._pre_ping,
            _dispatch=pooled.dispatch,
            dialect=pooled._dialect,
        ),
    )

    class Her:
        learning = False

        def __call__(self, method, path, **kwargs):
            return TestClient(app).request(method, path, **kwargs)

    creator = Her()

    def signed_in():
        return User(
            id=world.user_id,
            email="creator@example.test",
            creator_edit_learning_enabled=creator.learning,
        )

    app.dependency_overrides[get_current_user] = signed_in
    app.dependency_overrides[is_native_client] = lambda: True
    app.dependency_overrides[kria_client_protocol] = lambda: 99
    yield creator
    app.dependency_overrides.clear()


def _onboarding(world, status):
    world.db.execute(
        text("UPDATE users SET onboarding_status = :status WHERE id = :id"),
        {"status": status, "id": world.user_id},
    )
    world.db.commit()


def _thread(world) -> CreationThread:
    item = world.db.get_one(PlanItem, world.item.id)
    thread = CreationThread(
        creator_id=world.user_id,
        content_plan_id=item.content_plan_id,
        active_plan_item_id=item.id,
        title="Boot",
    )
    world.db.add(thread)
    world.db.commit()
    return thread


def _message(her, thread):
    body = {"message": "status?", "client_event_id": str(uuid.uuid4()), "expected_revision": 0}
    return lambda: her("POST", f"/creation-threads/{thread.id}/messages", json=body)


def _fal_submit(world):
    def submit():
        with Session(sync_engine, expire_on_commit=False) as db:
            return world.submit(db=db).state

    return submit


#: A submit commits its claim before it calls fal, so a delete that waited for her row can still
#: remove the post before the submit records fal's answer. Both are a submit that ended normally.
SUBMIT_ENDED = {"queued", "VideoJobRefused: The edit this take was for is gone"}


def _account_deletion(world, her, monkeypatch):
    from app.routes import me
    from app.tasks import account_lifecycle

    key = Fernet.generate_key()
    monkeypatch.setattr(settings, "token_encryption_key", key.decode())
    monkeypatch.setattr(me, "_delete_job_storage_after_commit", AsyncMock())
    monkeypatch.setattr(account_lifecycle.purge_user_storage, "delay", lambda *_args: None)
    body = {"token": Fernet(key).encrypt(str(world.user_id).encode()).decode()}
    return lambda: her("POST", "/me/account/delete-confirm", json=body)


def _persona_id(world) -> uuid.UUID:
    return world.db.get_one(PlanItem, world.item.id).content_plan.persona_id


# The statements a request is stopped at: each one comes after the locks that close the cycle.
FAL_LOCKS_THE_POST = r"FROM plan_items\b.*FOR NO KEY UPDATE"
LEARNING_LOCKS_HER = r"FROM users\b.*FOR UPDATE"  # not FOR NO KEY UPDATE
RESET_LOCKS_JOBS = r"FROM jobs\b.*FOR UPDATE"
RESET_DELETES_PERSONA = r"^DELETE FROM personas\b"
EDIT_WRITES_PERSONA = r"^UPDATE personas\b"
CHAT_TAKES_MEDIA_LOCK = r"pg_advisory_xact_lock"
DELETION_CHECKS_HER = r"^SELECT users\.id\s+FROM users\s+WHERE users\.id = \S+\s*$"
STORY_LOCKS_ROW = r"FROM media_collection_stories\b.*FOR UPDATE"


# Pair 1


@pytest.mark.parametrize("first", ["reset", "fal"])
def test_a_submit_never_deadlocks_with_a_taste_reset(world, her, first):
    _onboarding(world, "plan_ready")  # so the reset writes her row
    reset = lambda: her("POST", "/personas/reset")  # noqa: E731
    if first == "reset":
        answer, submitted, waited = _interleave(reset, RESET_LOCKS_JOBS, _fal_submit(world))
        expected = (200, "ValueError: Plan item not found")
    else:
        submitted, answer, waited = _interleave(_fal_submit(world), FAL_LOCKS_THE_POST, reset)
        expected = (200, _answer(submitted) if _answer(submitted) in SUBMIT_ENDED else "ended")
    assert (_answer(answer), _answer(submitted)) == expected
    assert waited or first == "deletion", "the second request never waited: no overlap"


# Pairs 2 and 3


@pytest.mark.parametrize("first", ["route", "fal"])
@pytest.mark.parametrize("route", ["post", "project"])
def test_a_submit_never_deadlocks_with_a_delete(world, her, route, first):
    """With edit learning on, deleting a post (or its project) locks her row again at the end."""
    her.learning = True
    world.db.execute(
        text("UPDATE users SET creator_edit_learning_enabled = true WHERE id = :id"),
        {"id": world.user_id},
    )
    world.db.commit()
    path = (
        f"/plan-items/{world.item.id}"
        if route == "post"
        else f"/creation-threads/{_thread(world).id}?expected_revision=0"
    )
    delete = lambda: her("DELETE", path)  # noqa: E731
    if first == "route":
        answer, submitted, waited = _interleave(delete, LEARNING_LOCKS_HER, _fal_submit(world))
        expected = (204, "ValueError: Plan item not found")
    else:
        submitted, answer, waited = _interleave(_fal_submit(world), FAL_LOCKS_THE_POST, delete)
        expected = (204, _answer(submitted) if _answer(submitted) in SUBMIT_ENDED else "ended")
    assert (_answer(answer), _answer(submitted)) == expected
    assert waited or first == "deletion", "the second request never waited: no overlap"


# Pair 6


@pytest.mark.parametrize("first", ["deletion", "message"])
def test_an_account_deletion_never_deadlocks_with_a_chat_message(world, her, monkeypatch, first):
    delete_account = _account_deletion(world, her, monkeypatch)
    message = _message(her, _thread(world))
    if first == "deletion":
        deleted, sent, waited = _interleave(delete_account, DELETION_CHECKS_HER, message)
    else:
        sent, deleted, waited = _interleave(message, CHAT_TAKES_MEDIA_LOCK, delete_account)
    assert (_answer(sent), _answer(deleted)) == (200, 204)
    assert waited or first == "deletion", "the second request never waited: no overlap"


# Pair 9


@pytest.mark.parametrize("first", ["deletion", "reset"])
def test_an_account_deletion_never_deadlocks_with_a_taste_reset(world, her, monkeypatch, first):
    _onboarding(world, "plan_ready")
    delete_account = _account_deletion(world, her, monkeypatch)
    reset = lambda: her("POST", "/personas/reset")  # noqa: E731
    if first == "deletion":
        deleted, answer, waited = _interleave(delete_account, DELETION_CHECKS_HER, reset)
    else:
        answer, deleted, waited = _interleave(reset, RESET_DELETES_PERSONA, delete_account)
    assert (_answer(answer), _answer(deleted)) == (200, 204)
    assert waited or first == "deletion", "the second request never waited: no overlap"


# Pair 10


@pytest.mark.parametrize("first", ["deletion", "edit"])
def test_an_account_deletion_never_deadlocks_with_a_persona_edit(world, her, monkeypatch, first):
    delete_account = _account_deletion(world, her, monkeypatch)
    path = f"/personas/{_persona_id(world)}"
    edit = lambda: her("PATCH", path, json={"tone": "warm"})  # noqa: E731
    if first == "deletion":
        deleted, answer, waited = _interleave(delete_account, DELETION_CHECKS_HER, edit)
    else:
        answer, deleted, waited = _interleave(edit, EDIT_WRITES_PERSONA, delete_account)
    assert (_answer(answer), _answer(deleted)) == (200, 204)
    assert waited or first == "deletion", "the second request never waited: no overlap"


# Pair 7


def _plan_build(world, monkeypatch):
    """The plan-build task, with a fixed one-idea answer in place of the model."""
    from app.agents._schemas.content_plan import ContentPlanOutput, PlanItemSpec
    from app.tasks import content_plan_build

    world.db.execute(
        text("UPDATE personas SET persona = CAST(:persona AS jsonb) WHERE user_id = :id"),
        {
            "persona": json.dumps(
                {
                    "summary": "you film football training",
                    "content_pillars": ["training"],
                    "tone": "warm",
                    "audience": "young players",
                    "posting_cadence": "3 posts/week",
                    "sample_topics": ["dribbling"],
                }
            ),
            "id": world.user_id,
        },
    )
    world.db.commit()
    answer = ContentPlanOutput(items=[PlanItemSpec(day_index=1, theme="training", idea="drill")])
    agent = MagicMock()
    agent.run.return_value = answer
    monkeypatch.setattr(content_plan_build, "default_client", MagicMock())
    monkeypatch.setattr(content_plan_build, "ContentPlanGeneratorAgent", lambda _client: agent)
    monkeypatch.setattr(content_plan_build, "_dedup_and_replace", lambda *_a, **_k: answer)
    plan_id = str(world.db.get_one(PlanItem, world.item.id).content_plan_id)
    return lambda: content_plan_build.generate_content_plan.run(plan_id, 0)


PLAN_BUILD_ADDS_IDEAS = r"^INSERT INTO plan_items\b"
DELETION_LOCKS_PLANS = r"FROM content_plans\b.*FOR NO KEY UPDATE"


@pytest.mark.parametrize("first", ["plan", "deletion"])
def test_an_account_deletion_never_deadlocks_with_a_plan_build(world, her, monkeypatch, first):
    """The task wrote the plan (a trigger then takes her media lock) and then her onboarding
    status. The deletion takes her row, then her media lock, then the plan."""
    _onboarding(world, "persona_ready")  # so the task writes her row
    delete_account = _account_deletion(world, her, monkeypatch)
    build = _plan_build(world, monkeypatch)
    if first == "plan":
        built, deleted, waited = _interleave(build, PLAN_BUILD_ADDS_IDEAS, delete_account)
    else:
        deleted, built, waited = _interleave(delete_account, DELETION_LOCKS_PLANS, build)
    assert (_answer(built), _answer(deleted)) == (None, 204)
    assert waited, "the second request never waited: no overlap"


# Pair 12, and why the photo-story routes change with the routes above


def _story_idea(world, monkeypatch):
    """Delete one photo-story idea of hers."""
    monkeypatch.setattr(settings, "media_library_enabled", True)
    monkeypatch.setattr(settings, "media_collection_proposals_enabled", True)
    collection = MediaCollection(user_id=world.user_id, name="Trip", revision=1)
    world.db.add(collection)
    world.db.flush()
    story = MediaCollectionStory(
        id=uuid.uuid4(),
        collection_id=collection.id,
        user_id=world.user_id,
        collection_revision=1,
        revision=1,
        story_json={"title": "Crossing", "hook": "Ferry", "payoff": "Arrival"},
        moments_json=[],
        events_json=[],
    )
    world.db.add(story)
    world.db.commit()
    return f"/me/media-collections/{collection.id}/stories/{story.id}"


@pytest.mark.parametrize("first", ["story", "message"])
def test_deleting_a_story_idea_never_deadlocks_with_a_chat_message(world, her, monkeypatch, first):
    """The photo-story routes took her media lock, the idea, then her row."""
    path = _story_idea(world, monkeypatch)
    message = _message(her, _thread(world))
    delete = lambda: her("DELETE", path)  # noqa: E731
    if first == "story":
        deleted, sent, waited = _interleave(delete, STORY_LOCKS_ROW, message)
    else:
        sent, deleted, waited = _interleave(message, CHAT_TAKES_MEDIA_LOCK, delete)
    assert (_answer(sent), _answer(deleted)) == (200, 200)
    assert waited or first == "deletion", "the second request never waited: no overlap"


@pytest.mark.parametrize("first", ["story", "reset"])
def test_deleting_a_story_idea_never_deadlocks_with_a_taste_reset(world, her, monkeypatch, first):
    """Fine before KRI-1865, when neither took her row first. Once the reset locks her row first,
    the photo-story routes must as well, or they deadlock: the reset's writes take her media
    lock, which the story route holds while it waits for her row."""
    _onboarding(world, "plan_ready")
    path = _story_idea(world, monkeypatch)
    delete = lambda: her("DELETE", path)  # noqa: E731
    reset = lambda: her("POST", "/personas/reset")  # noqa: E731
    if first == "story":
        deleted, answer, waited = _interleave(delete, STORY_LOCKS_ROW, reset)
    else:
        answer, deleted, waited = _interleave(reset, RESET_DELETES_PERSONA, delete)
    assert (_answer(answer), _answer(deleted)) == (200, 200)
    assert waited or first == "deletion", "the second request never waited: no overlap"


# The routes whose second creator lock is out of reach of a light fixture (editor save, phone
# export) are held to the same rule here: the creator is the first lock each route takes.

LOCKING = re.compile(
    r"\bFOR (NO KEY )?UPDATE\b|\bFOR (KEY )?SHARE\b|pg_advisory|^\s*(UPDATE|DELETE|INSERT)\b",
    re.DOTALL,
)


def _first_lock(request: Callable[[], object]) -> str:
    seen: list[str] = []

    def record(_connection, _cursor, statement, *_rest):
        if LOCKING.search(statement):
            seen.append(" ".join(statement.split()))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        request()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)
    assert seen, "the route took no lock"
    return seen[0]


ROUTES = {
    "delete a post": lambda w: ("DELETE", f"/plan-items/{w.item.id}", None),
    "editor save": lambda w: (
        "POST",
        f"/plan-items/{w.item.id}/variants/v/editor-commit",
        {"base_generation": ""},
    ),
    "delete a project": lambda w: (
        "DELETE",
        f"/creation-threads/{_thread(w).id}?expected_revision=0",
        None,
    ),
    "taste reset": lambda w: ("POST", "/personas/reset", None),
    "persona edit": lambda w: ("PATCH", f"/personas/{_persona_id(w)}", {"tone": "warm"}),
    "phone export done": lambda w: (
        "POST",
        f"/me/jobs/{(job := uuid.uuid4())}/device-render/complete",
        {
            "identity": {
                "job_id": str(job),
                "variant_id": "v",
                "recipe_revision": 1,
                "recipe_digest": "0" * 64,
            },
            "attempt_id": str(uuid.uuid4()),
        },
    ),
}


@pytest.mark.parametrize("route", ROUTES)
def test_these_routes_lock_the_creator_first(world, her, route):
    method, path, body = ROUTES[route](world)
    first = _first_lock(lambda: her(method, path, **({"json": body} if body else {})))
    assert re.match(r"SELECT users\.id FROM users WHERE users\.id = \S+ FOR NO KEY UPDATE$", first)
